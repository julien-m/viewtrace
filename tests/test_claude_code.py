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
