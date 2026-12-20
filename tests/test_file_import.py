import json
from pathlib import Path

import pytest
from PIL import Image

from viewtrace.file_import import import_files


def _case_map(path: Path, entry: str, *, is_raster: bool = False) -> Path:
    case: dict[str, object] = {
        "id": "folder-ready",
        "screen": "folder",
        "state": "ready",
        "variant": "default",
        "profile": "local",
        "entry": entry,
    }
    if is_raster:
        case["profile_sha256"] = "0" * 64
        case["environment"] = {
            "browser_version": "test-version",
            "viewport": {"width": 4, "height": 3},
            "dpr": 1,
            "locale": "en",
            "color_scheme": "light",
            "fonts": [],
            "dataset": "example",
        }
    mapping = path / "mapping.json"
    mapping.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "reference_revision": "demo-r1",
                "approval": "demo-review",
                "cases": [case],
            }
        ),
        encoding="utf-8",
    )
    return mapping


def test_imports_independent_html_files_once(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "ready.html").write_text("<h1>Ready</h1>", encoding="utf-8")
    out = tmp_path / "imported"
    mapping = _case_map(tmp_path, "ready.html")
    import_files(source, mapping, out)
    assert (out / "files/ready.html").read_bytes() == (source / "ready.html").read_bytes()
    receipt_before = (out / "reference.json").read_bytes()
    with pytest.raises(FileExistsError):
        import_files(source, mapping, out)
    assert (out / "reference.json").read_bytes() == receipt_before


def test_imports_verified_png_without_claiming_dom(tmp_path: Path) -> None:
    source = tmp_path / "ready.png"
    Image.new("RGB", (4, 3)).save(source)
    out = tmp_path / "imported"
    import_files(source, _case_map(tmp_path, source.name, is_raster=True), out)
    observation = json.loads((out / "rendered.json").read_bytes())
    assert observation["cases"][0]["image"]["path"] == f"files/{source.name}"
    assert "nodes" not in observation["cases"][0]
    assert "events" not in observation["cases"][0]


def test_rejects_noncanonical_entries_and_links(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "ready.html"
    entry.write_text("<h1>Ready</h1>", encoding="utf-8")
    out = tmp_path / "imported"
    with pytest.raises(ValueError, match="canonical relative"):
        import_files(source, _case_map(tmp_path, "../ready.html"), out)
    (source / "outside.html").symlink_to(tmp_path / "outside.html")
    with pytest.raises(ValueError, match="symbolic link"):
        import_files(source, _case_map(tmp_path, "ready.html"), out)
    assert not out.exists()
