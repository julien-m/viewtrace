"""Offline adapter tests using synthetic exports generated within each test."""

import hashlib
import json
import stat
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from PIL import Image

from viewtrace.adapters.claude_design import archive, import_claude_design


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _case(entry: str, *, state: str = "ready", raster: bool = False) -> dict[str, object]:
    case: dict[str, object] = {
        "id": f"folder-{state}",
        "screen": "folder",
        "state": state,
        "variant": "default",
        "profile": "local",
        "entry": entry,
    }
    if raster:
        profile = {
            "viewport": {"width": 4, "height": 3},
            "dpr": 2,
            "locale": "en",
            "color_scheme": "light",
            "fonts": [],
            "dataset": "example",
        }
        case["profile_sha256"] = _sha(json.dumps(profile).encode())
        case["environment"] = {"browser_version": "synthetic-tests", **profile}
    return case


def _map(
    path: Path,
    *cases: dict[str, object],
    revision: str = "local-a",
    approval: str | None = "synthetic-approval-a",
    offline_resources: list[dict[str, str]] | None = None,
) -> Path:
    data: dict[str, object] = {"schema_version": 1, "reference_revision": revision, "cases": cases}
    if approval is not None:
        data["approval"] = approval
    if offline_resources is not None:
        data["offline_resources"] = offline_resources
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _zip(path: Path, members: dict[str, bytes], *, year: int = 2025) -> Path:
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as bundle:
        for name, body in members.items():
            entry = ZipInfo(name, (year, 1, 1, 0, 0, 0))
            bundle.writestr(entry, body, compress_type=ZIP_DEFLATED)
    return path


def _png(size: tuple[int, int] = (8, 6)) -> bytes:
    with BytesIO() as data:
        Image.new("RGB", size).save(data, format="PNG")
        return data.getvalue()


def _receipt(out: Path) -> dict[str, object]:
    value: dict[str, object] = json.loads((out / "claude-design.json").read_bytes())
    return value


def test_standalone_html_uses_neutral_reference_and_verified_retry(tmp_path: Path) -> None:
    source = tmp_path / "view.html"
    source.write_text("<main>Synthetic view</main>", encoding="utf-8")
    mapping = _map(tmp_path / "map.json", _case(source.name))
    out = tmp_path / "imported"
    reference = import_claude_design(source, mapping, out)
    assert reference == json.loads((out / "reference.json").read_bytes())
    receipt_path = out / "claude-design.json"
    initial = receipt_path.read_bytes()
    receipt = _receipt(out)
    assert receipt["format"] == "html"
    assert receipt["source_sha256"] == _sha(source.read_bytes())
    assert receipt["mapping_sha256"] == _sha(mapping.read_bytes())
    assert receipt["reference_sha256"] == _sha((out / "reference.json").read_bytes())
    assert receipt["rendered_sha256"] is None
    stored_source = out / "private/source"
    assert stored_source.read_bytes() == source.read_bytes()
    assert not stored_source.stat().st_mode & 0o077
    assert not stored_source.parent.stat().st_mode & 0o077
    assert (out / "private/mapping.json").read_bytes() == mapping.read_bytes()
    assert import_claude_design(source, mapping, out) == reference
    assert receipt_path.read_bytes() == initial
    (out / "files/view.html").write_text("<p>Altered output</p>", encoding="utf-8")
    with pytest.raises(ValueError, match="integrity verification"):
        import_claude_design(source, mapping, out)


def test_archive_repack_deduplicates_but_design_change_requires_separate_approval(
    tmp_path: Path,
) -> None:
    members = {
        "views/ready.html": b'<link rel="stylesheet" href="../styles/main.css"><h1>Ready</h1>',
        "styles/main.css": b"main { gap: 1rem }",
    }
    source = _zip(tmp_path / "first.zip", members)
    repacked = _zip(tmp_path / "repacked.zip", dict(reversed(list(members.items()))), year=2026)
    assert source.read_bytes() != repacked.read_bytes()
    mapping = _map(tmp_path / "map.json", _case("views/ready.html"))
    out = tmp_path / "approved-a"
    imported = import_claude_design(source, mapping, out)
    assert _receipt(out)["format"] == "html-zip"
    assert import_claude_design(repacked, mapping, out) == imported
    assert (out / "private/source").read_bytes() == source.read_bytes()
    assert tuple(path.name for path in tmp_path.glob("approved-*")) == ("approved-a",)

    changed = _zip(tmp_path / "second.zip", {**members, "styles/main.css": b"main { gap: 2rem }"})
    with pytest.raises(FileExistsError, match="different source or approval map"):
        import_claude_design(changed, mapping, out)
    candidate = _map(
        tmp_path / "map-b.json", _case("views/ready.html"), revision="local-b", approval=None
    )
    out_b = tmp_path / "approved-b"
    with pytest.raises(ValueError, match="approval"):
        import_claude_design(changed, candidate, out_b)
    assert not out_b.exists()

    approved = _map(
        candidate,
        _case("views/ready.html"),
        revision="local-b",
        approval="synthetic-approval-b",
    )
    with pytest.raises(FileExistsError, match="different source or approval map"):
        import_claude_design(source, approved, out)
    assert import_claude_design(changed, approved, out_b)["reference_revision"] == "local-b"
    assert _receipt(out)["normalized_sha256"] != _receipt(out_b)["normalized_sha256"]
    assert (out / "private/source").read_bytes() == source.read_bytes()


def test_project_zip_copies_only_selected_views_and_their_static_dependencies(
    tmp_path: Path,
) -> None:
    source = _zip(
        tmp_path / "project.zip",
        {
            "build/ready.html": (
                b'<link rel="stylesheet" href="style.css"><script src="bundle.js"></script>'
                b'<img srcset="data:image/png;base64,abc 1x, alternate.png 2x">'
            ),
            "build/other.html": b'<img src="unavailable.png">',
            "build/style.css": b'@import "layout.css";',
            "build/layout.css": b'main { background-image: url("bg.png") }',
            "build/bg.png": _png(),
            "build/alternate.png": _png(),
            "build/bundle.js": b'import "./helper.js";',
            "build/helper.js": b"window.synthetic = true;",
            "src/component.tsx": b"export const Example = () => <main />",
            "package.json": b'{"scripts": {"build": "exit 17"}}',
            "attachment.txt": b"synthetic attachment",
        },
    )
    mapping = _map(tmp_path / "map.json", _case("build/ready.html"))
    out = tmp_path / "reference"
    reference = import_claude_design(source, mapping, out)
    assert _receipt(out)["format"] == "project-zip"
    assert reference["files"] == [
        {"path": path.relative_to(out).as_posix(), "sha256": _sha(path.read_bytes())}
        for path in sorted((out / "files").rglob("*"))
        if path.is_file()
    ]
    assert {path.name for path in (out / "files/build").iterdir()} == {
        "ready.html",
        "style.css",
        "layout.css",
        "bg.png",
        "alternate.png",
        "bundle.js",
        "helper.js",
    }
    assert (out / "private/source").read_bytes() == source.read_bytes()


@pytest.mark.parametrize(
    ("import_clause", "reexport_clause"),
    [
        (b'import{title}from"./chunk.js"', b'export*from"./title.mjs"'),
        (
            b"import /* load */ label, {title} /* separator */ from './chunk.js'",
            b"export {title as default, title} /* separator */ from './title.mjs'",
        ),
        (
            b'import * as labels from "./chunk.js"',
            b'export*as labels from"./title.mjs"',
        ),
    ],
)
def test_built_zip_copies_static_imports_and_reexports(
    tmp_path: Path, import_clause: bytes, reexport_clause: bytes
) -> None:
    included = {
        "build/ready.html": b'<script type="module" src="bundle.js"></script>',
        "build/bundle.js": (
            b'const note = `\nimport ghost from "./quoted.js"\n`;'
            b'const attribute = /["]([^"]*)["]/g;'
            b'const tags = "widget-import".split(" ");'
            b"const metrics = { return: 10 };"
            b'const ratio = metrics. /* annualized */ return / "items/count".length;'
            b'/*\nexport { ghost } from "./comment.js"\n*/' + import_clause
        ),
        "build/chunk.js": reexport_clause,
        "build/title.mjs": b'export const title = "Ready";',
    }
    source = _zip(tmp_path / "built.zip", included)
    mapping = _map(tmp_path / "map.json", _case("build/ready.html"))
    out = tmp_path / "reference"
    reference = import_claude_design(source, mapping, out)
    assert reference["files"] == [
        {"path": f"files/{name}", "sha256": _sha(body)} for name, body in sorted(included.items())
    ]

    for missing in ("build/chunk.js", "build/title.mjs"):
        _zip(source, {name: body for name, body in included.items() if name != missing})
        unavailable = tmp_path / "missing-chunk"
        with pytest.raises(ValueError, match=f"resource is unavailable: {missing}"):
            import_claude_design(source, mapping, unavailable)
        assert not unavailable.exists()


@pytest.mark.parametrize(
    ("root_import", "nested_import"),
    [
        (b'@import"./theme.css";', b"@import URL(leaf.css);"),
        (b"@ImPoRt/* theme */'./theme.css';", b'@import url("leaf.css");'),
        (b"@import './theme.css';", b"@IMPORT url('leaf.css');"),
    ],
)
def test_built_zip_copies_chained_css_imports(
    tmp_path: Path, root_import: bytes, nested_import: bytes
) -> None:
    included = {
        "build/ready.html": b'<link rel="stylesheet" href="css/bundle.css"><main>Ready</main>',
        "build/css/bundle.css": root_import,
        "build/css/theme.css": nested_import,
        "build/css/leaf.css": (
            b"main{display:grid;gap:37px}"
            b"""aside::before{content:'@import"example.css"';}"""
            b'/* @import "ignored.css"; */'
        ),
    }
    source = _zip(tmp_path / "built.zip", included)
    mapping = _map(tmp_path / "map.json", _case("build/ready.html"))
    out = tmp_path / "reference"
    reference = import_claude_design(source, mapping, out)
    assert reference["files"] == [
        {"path": f"files/{name}", "sha256": _sha(body)} for name, body in sorted(included.items())
    ]

    del included["build/css/leaf.css"]
    _zip(source, included)
    unavailable = tmp_path / "missing-sheet"
    with pytest.raises(ValueError, match=r"resource is unavailable: build/css/leaf\.css"):
        import_claude_design(source, mapping, unavailable)
    assert not unavailable.exists()


def test_pins_explicit_offline_css_and_its_relative_font_without_rewriting_export(
    tmp_path: Path,
) -> None:
    stylesheet = "https://assets.example.invalid/css/font.css?family=Example"
    font = "https://assets.example.invalid/fonts/font.woff2?format=woff2"
    html = f'<link rel="stylesheet" href="{stylesheet}"><h1>Ready</h1>'.encode()
    source = _zip(
        tmp_path / "offline.zip",
        {
            "ready.html": html,
            "pinned/style.css": b"@font-face { src: url('../fonts/font.woff2?format=woff2') }",
            "pinned/font.woff2": b"synthetic bytes, not a renderable font",
        },
    )
    resources = [
        {"url": stylesheet, "path": "pinned/style.css"},
        {"url": font, "path": "pinned/font.woff2"},
    ]
    mapping = _map(tmp_path / "map.json", _case("ready.html"), offline_resources=resources)
    out = tmp_path / "reference"
    reference = import_claude_design(source, mapping, out)
    assert (out / "files/ready.html").read_bytes() == html
    assert reference["offline_resources"] == [
        {"url": item["url"], "path": f"files/{item['path']}"} for item in resources
    ]
    _map(mapping, _case("ready.html"), offline_resources=resources[:1])
    with pytest.raises(ValueError, match="unavailable external asset"):
        import_claude_design(source, mapping, tmp_path / "missing-offline-font")


@pytest.mark.parametrize("inline", [False, True])
def test_built_zip_copies_literal_dynamic_module_graph(tmp_path: Path, inline: bool) -> None:
    script = (
        b"""// import("./comment.js");\n"""
        b"""const label = 'import("./example.js")';"""
        b"""const open = () => import(/* chunk */ "./chunks/extra.js?v=1");"""
    )
    entry = (
        b"<script>" + script + b"</script>"
        if inline
        else b'<script type="module" src="bundle.js"></script>'
    )
    included = {
        "build/ready.html": entry,
        "build/chunks/extra.js": b"""export const open = () => import('../widget.mjs')""",
        "build/widget.mjs": b"export const Widget = 'Selected widget';",
    }
    if not inline:
        included["build/bundle.js"] = script
    source = _zip(tmp_path / "built.zip", {**included, "build/unused.js": b"export default 0"})
    mapping = _map(tmp_path / "map.json", _case("build/ready.html"))
    out = tmp_path / "reference"
    reference = import_claude_design(source, mapping, out)
    assert reference["files"] == [
        {"path": f"files/{name}", "sha256": _sha(body)} for name, body in sorted(included.items())
    ]
    assert not (out / "files/build/unused.js").exists()

    del included["build/widget.mjs"]
    _zip(source, included)
    with pytest.raises(ValueError, match="resource is unavailable: build/widget.mjs"):
        import_claude_design(source, mapping, tmp_path / "missing-chunk")


def test_dynamic_external_module_remains_outside_offline_asset_policy(tmp_path: Path) -> None:
    url = "https://assets.example.invalid/script.mjs?rev=2"
    local_script = "pinned/script.mjs"
    source = _zip(
        tmp_path / "built.zip",
        {
            "ready.html": f'<script type="module">import("{url}")</script>'.encode(),
            local_script: b"export default 'offline';",
        },
    )
    mapping = _map(
        tmp_path / "map.json",
        _case("ready.html"),
        offline_resources=[{"url": url.replace("rev=2", "rev=1"), "path": local_script}],
    )
    out = tmp_path / "reference"
    with pytest.raises(ValueError, match="unavailable external asset"):
        import_claude_design(source, mapping, out)
    assert not out.exists()
    _map(mapping, _case("ready.html"), offline_resources=[{"url": url, "path": local_script}])
    with pytest.raises(ValueError, match="Offline resource must point to an existing static asset"):
        import_claude_design(source, mapping, out)
    assert not out.exists()


@pytest.mark.parametrize("as_zip", [False, True])
def test_png_references_emit_observations_without_dom_or_interactions(
    tmp_path: Path, as_zip: bool
) -> None:
    entry = "ready.png"
    cases = [_case(entry, raster=True)]
    source = tmp_path / entry
    source.write_bytes(_png())
    if as_zip:
        cases.append(_case("error.png", state="error", raster=True))
        source = _zip(tmp_path / "raster.zip", {entry: _png(), "error.png": _png()})
    mapping = _map(tmp_path / "map.json", *cases)
    out = tmp_path / "reference"
    import_claude_design(source, mapping, out)
    observation = json.loads((out / "rendered.json").read_bytes())
    expected_format = "png-zip" if as_zip else "png"
    assert _receipt(out)["format"] == expected_format
    assert _receipt(out)["rendered_sha256"] == _sha((out / "rendered.json").read_bytes())
    assert len(observation["cases"]) == len(cases)
    assert observation["environment"]["dpr"] == 2
    assert all("nodes" not in case and "events" not in case for case in observation["cases"])
    assert import_claude_design(source, mapping, out)["reference_revision"] == "local-a"


def test_rejects_raster_dimensions_at_the_declared_device_scale(tmp_path: Path) -> None:
    source = tmp_path / "ready.png"
    source.write_bytes(_png((4, 3)))
    mapping = _map(tmp_path / "map.json", _case(source.name, raster=True))
    out = tmp_path / "reference"
    with pytest.raises(ValueError, match="dimensions"):
        import_claude_design(source, mapping, out)
    assert not out.exists()


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ({"../outside.html": b"unsafe"}, "unsafe path"),
        ({"/absolute.html": b"unsafe"}, "unsafe path"),
        ({"folder\\ambiguous.html": b"unsafe"}, "unsafe path"),
        ({"A/view.html": b"first", "a/view.html": b"second"}, "colliding paths"),
        ({"folder": b"file", "folder/view.html": b"nested"}, "colliding paths"),
        ({"/".join(["nested"] * 17 + ["view.html"]): b"deep"}, "unsafe path"),
    ],
)
def test_rejects_nonportable_archive_paths_without_publishing(
    tmp_path: Path, entries: dict[str, bytes], message: str
) -> None:
    source = _zip(tmp_path / "source.zip", entries)
    mapping = _map(tmp_path / "map.json", _case("view.html"))
    out = tmp_path / "reference"
    before = set(tmp_path.iterdir())
    with pytest.raises(ValueError, match=message):
        import_claude_design(source, mapping, out)
    assert set(tmp_path.iterdir()) == before


def test_rejects_archive_link_members_and_over_budget_inflation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "archive.zip"
    mapping = _map(tmp_path / "map.json", _case("view.html"))
    out = tmp_path / "reference"
    with ZipFile(source, "w") as bundle:
        entry = ZipInfo("view.html")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        bundle.writestr(entry, "external.html")
    with pytest.raises(ValueError, match="unsupported member"):
        import_claude_design(source, mapping, out)
    _zip(source, {"view.html": b"a" * 2048})
    monkeypatch.setattr(archive, "MAX_BYTES", 1024)
    with pytest.raises(ValueError, match="expanded size limit"):
        import_claude_design(source, mapping, out)
    assert not out.exists()


@pytest.mark.parametrize(
    ("source_name", "message"),
    [("project.tsx", "editable source"), ("context.pdf", "PDF"), ("export.url", "link-only")],
)
def test_reports_source_formats_that_cannot_supply_a_reference(
    tmp_path: Path, source_name: str, message: str
) -> None:
    source = tmp_path / source_name
    source.write_bytes(b"synthetic file")
    mapping = _map(tmp_path / "map.json", _case("ready.html"))
    with pytest.raises(ValueError, match=message):
        import_claude_design(source, mapping, tmp_path / "reference")


@pytest.mark.parametrize(
    ("html", "message"),
    [
        (b'<img src="unavailable.png">', "resource is unavailable"),
        (b'<img src="https://assets.example.invalid/image.png">', "unavailable external asset"),
        (b'<script type="module" src="/src/component.tsx"></script>', "editable source"),
    ],
)
def test_reports_missing_assets_and_unbuilt_entry_before_capture(
    tmp_path: Path, html: bytes, message: str
) -> None:
    source = _zip(tmp_path / "source.zip", {"ready.html": html})
    mapping = _map(tmp_path / "map.json", _case("ready.html"))
    out = tmp_path / "reference"
    with pytest.raises(ValueError, match=message):
        import_claude_design(source, mapping, out)
    assert not out.exists()
