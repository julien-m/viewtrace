"""Protect local hook settings and verify the checksum gate at the install boundary."""

import json
from pathlib import Path

import pytest
from PIL import Image

from viewtrace.claude_code import configure
from viewtrace.observations.inputs import sha256


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    root = tmp_path / "project"
    feature = root / ".specs/features/001-checkout"
    feature.mkdir(parents=True)
    (root / ".specs/spec-system.md").touch()
    spec = feature / "spec.md"
    ref = root / "visual"
    ref.mkdir()
    image = ref / "design.png"
    Image.new("RGB", (4, 3)).save(image)
    digest = sha256(image.read_bytes())
    spec.write_text(
        "## Screens\n\n"
        "| State | Screen | Profile | Reference | Approval | Revision |\n"
        "|---|---|---|---|---|---|\n"
        f"| done | checkout | desktop | [Approved](../../../visual/design.png) | "
        f"Accepted fixture | sha256:{digest} |\n",
        encoding="utf-8",
    )
    capture = {
        "schema_version": 1,
        "kind": "reference",
        "profile": "desktop",
        "profile_sha256": digest,
        "reference_revision": "example",
        "source_sha256": digest,
        "environment": {
            "browser_version": "test-browser",
            "viewport": {"width": 4, "height": 3},
            "dpr": 1,
            "locale": "en-US",
            "color_scheme": "light",
            "fonts": [],
            "dataset": "example",
        },
        "cases": [
            {
                "id": "confirmation",
                "screen": "checkout",
                "state": "done",
                "variant": "default",
                "image": {"path": image.name, "sha256": digest},
            }
        ],
    }
    (ref / "rendered.json").write_text(json.dumps(capture), encoding="utf-8")
    config = root / "hook.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "spec": str(spec.relative_to(root)),
                "watch": ["src/*.css"],
                "server": ["python3", "server.py"],
                "browser": ["viewtrace-web"],
                "rendered": "visual",
                "prepared": "visual/prepared",
                "scenario": "visual/scenario.json",
                "profile": "visual/profile.json",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return root, config, image


def test_install_and_remove_preserve_other_hooks(project: tuple[Path, Path, Path]) -> None:
    root, config, _ = project
    settings = root / ".claude/settings.local.json"
    settings.parent.mkdir()
    original = {
        "hooks": {
            "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "true"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "true"}]}],
        },
        "env": {"FIXTURE": "existing"},
    }
    settings.write_text(json.dumps(original), encoding="utf-8")
    assert configure(root, config)[0]["changed"] is True
    assert configure(root, config)[0]["changed"] is False
    assert configure(root, None)[0]["changed"] is True
    assert json.loads(settings.read_text(encoding="utf-8")) == original
    assert configure(root, None)[0]["changed"] is False


def test_install_rejects_changed_approved_image(project: tuple[Path, Path, Path]) -> None:
    root, config, image = project
    Image.new("RGB", (4, 3), "white").save(image)
    with pytest.raises(ValueError, match="rendered image bytes differ"):
        configure(root, config)
    assert not (root / ".claude/settings.local.json").exists()


@pytest.mark.parametrize("placeholder", ["not approved", "proposed", "sans objet"])
def test_install_rejects_livespec_unapproved_placeholders(
    project: tuple[Path, Path, Path], placeholder: str
) -> None:
    root, config, _ = project
    spec = root / ".specs/features/001-checkout/spec.md"
    content = spec.read_text(encoding="utf-8").replace("Accepted fixture", placeholder)
    spec.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Approve the reference"):
        configure(root, config)


def test_install_ignores_fenced_screen_examples(project: tuple[Path, Path, Path]) -> None:
    root, config, _ = project
    spec = root / ".specs/features/001-checkout/spec.md"
    spec.write_text(f"````markdown\n{spec.read_text(encoding='utf-8')}````\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Approve the reference"):
        configure(root, config)


def test_install_rejects_ambiguous_screen_approval(project: tuple[Path, Path, Path]) -> None:
    root, config, _ = project
    spec = root / ".specs/features/001-checkout/spec.md"
    content = spec.read_text(encoding="utf-8")
    other = content.splitlines()[-1].replace("Accepted fixture", "pending")
    spec.write_text(content + other + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Multiple LiveSpec rows"):
        configure(root, config)


def _multi_config(root: Path, config: Path) -> Path:
    original = json.loads(config.read_text(encoding="utf-8"))
    original.pop("schema_version")
    original["watch"] = ["src/checkout/*.css"]
    second = {**original, "watch": ["src/settings/*.css"]}
    result = root / "visual-project.json"
    result.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "watch": ["src/shared/*.css"],
                "checks": [
                    {"id": "checkout", **original},
                    {"id": "settings", **second},
                ],
            }
        ),
        encoding="utf-8",
    )
    return result


def test_project_hook_selects_affected_checks(
    project: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from viewtrace import claude_code

    root, config, _ = project
    multi = _multi_config(root, config)
    loaded, _ = claude_code._load_config(root, multi.name, None)
    assert configure(root, multi)[0]["changed"] is True
    assert configure(root, multi)[0]["changed"] is False
    events = {
        event: claude_code._Event(
            hook_event_name=event, tool_name="Bash", tool_use_id="tool-test", session_id="test"
        )
        for event in ("PreToolUse", "PostToolUse")
    }
    source = root / "src"
    for folder in ("checkout", "settings", "shared", "other"):
        (source / folder).mkdir(parents=True)
    observed = []

    def observe(root, state, target, expected):
        observed.append(target.id)
        return "ViewTrace PASS"

    monkeypatch.setattr(claude_code, "_run_target", observe)

    def change(folder: str, *, remove: bool = False) -> str | None:
        assert claude_code._check(root, loaded, events["PreToolUse"]) is None
        file = source / folder / "test.css"
        if remove:
            file.unlink()
        else:
            file.write_text("body {}", encoding="utf-8")
        return claude_code._check(root, loaded, events["PostToolUse"])

    assert change("other") is None
    assert observed == []
    assert change("checkout") == "[checkout] ViewTrace PASS"
    assert change("checkout", remove=True) == "[checkout] ViewTrace PASS"
    assert change("settings") == "[settings] ViewTrace PASS"
    assert change("shared") == "[checkout] ViewTrace PASS\n[settings] ViewTrace PASS"
    assert observed == ["checkout", "checkout", "settings", "checkout", "settings"]


def test_project_configuration_rejects_duplicate_ids(project: tuple[Path, Path, Path]) -> None:
    root, config, _ = project
    multi = _multi_config(root, config)
    body = json.loads(multi.read_text(encoding="utf-8"))
    body["checks"][1]["id"] = body["checks"][0]["id"]
    multi.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(ValueError, match="Check IDs must be unique"):
        configure(root, multi)


def test_version_two_supports_a_project_without_livespec(project: tuple[Path, Path, Path]) -> None:
    root, config, _ = project
    multi = _multi_config(root, config)
    config_payload = json.loads(multi.read_text(encoding="utf-8"))
    spec = root / config_payload["checks"][0]["spec"]
    outside = root / "approved-screens.md"
    outside.write_text(
        spec.read_text(encoding="utf-8").replace("../../../visual/", "visual/"),
        encoding="utf-8",
    )
    (root / ".specs/spec-system.md").unlink()
    for check in config_payload["checks"]:
        check["spec"] = outside.name
    multi.write_text(json.dumps(config_payload), encoding="utf-8")
    assert configure(root, multi)[0]["changed"] is True
    assert configure(root, None)[0]["changed"] is True


@pytest.mark.parametrize("version", [None, 3])
def test_invalid_config_version_does_not_expose_input(
    project: tuple[Path, Path, Path], version: int | None
) -> None:
    root, config, _ = project
    data = {"server": ["DUMMY_SECRET=abc123"]}
    if version is not None:
        data["schema_version"] = version
    config.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(
        ValueError, match="Unsupported ViewTrace hook configuration version"
    ) as error:
        configure(root, config)
    assert "DUMMY_SECRET" not in str(error.value)


def test_project_hook_continues_after_one_failed_check(
    project: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from viewtrace import claude_code

    root, config, _ = project
    multi = _multi_config(root, config)
    loaded, _ = claude_code._load_config(root, multi.name, None)
    source = root / "src/shared"
    source.mkdir(parents=True)
    before = claude_code._Event(
        hook_event_name="PreToolUse", tool_name="Bash", tool_use_id="tool-test", session_id="test"
    )
    after = before.model_copy(update={"hook_event_name": "PostToolUse"})

    def observe(root, state, target, expected):
        if target.id == "checkout":
            raise ValueError("Reference unavailable")
        return "ViewTrace PASS"

    monkeypatch.setattr(claude_code, "_run_target", observe)
    assert claude_code._check(root, loaded, before) is None
    (source / "tokens.css").write_text("body {}", encoding="utf-8")
    assert claude_code._check(root, loaded, after) == (
        "[checkout] ViewTrace UNAVAILABLE · Reference unavailable\n[settings] ViewTrace PASS"
    )


def test_global_hook_routes_registered_projects(
    project: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import io
    import os
    import shutil
    import subprocess
    import sys

    from viewtrace import claude_code

    root, config, _ = project
    other = tmp_path / "other"
    shutil.copytree(root, other)
    unknown = tmp_path / "unknown"
    unknown.mkdir()
    home = tmp_path / "claude"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    settings = home / "settings.json"
    original = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    settings.write_text(json.dumps(original))
    configure(root, config)
    assert claude_code.configure_global(True)[0]["changed"] is True
    assert claude_code.configure_global(True)[0]["changed"] is False
    installed = settings.read_bytes()
    assert claude_code.register(root, config)[0]["registered"] is True
    assert claude_code.register(root, config)[0]["changed"] is False
    claude_code.register(other, other / config.name)
    assert settings.read_bytes() == installed
    command = json.loads(installed)["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    shadow = unknown / "viewtrace"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("from pathlib import Path; Path('executed').touch()")
    (shadow / "cli.py").touch()
    result = subprocess.run(
        command, shell=True, cwd=unknown,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(unknown),
             "CLAUDE_CONFIG_DIR": str(unknown)},
        input=b"{}", capture_output=True, check=True,
    )
    assert result.stdout == b""
    assert result.stderr == b""
    assert not (unknown / "executed").exists()
    assert not (other / ".claude/settings.local.json").exists()
    assert "viewtrace-claude-code" not in (root / ".claude/settings.local.json").read_text()
    visited: list[Path] = []

    def check(root: Path, config: object, event: object) -> str:
        visited.append(root)
        return "ViewTrace PASS"

    monkeypatch.setattr(claude_code, "_check", check)
    event = json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "Edit",
        "tool_use_id": "tool", "session_id": "session",
    }).encode()

    def dispatch(project_root: Path) -> str:
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(event)))
        assert claude_code.dispatch_global(project_root) == 0
        return capsys.readouterr().out

    assert "ViewTrace PASS" in dispatch(root)
    assert "ViewTrace PASS" in dispatch(other)
    assert dispatch(unknown) == ""
    config.write_text(config.read_text() + "\n")
    assert "configuration changed" in dispatch(root)
    assert visited == [root, other]
    claude_code.register(other, None)
    assert dispatch(other) == ""
    claude_code.configure_global(False)
    assert json.loads(settings.read_text()) == original
