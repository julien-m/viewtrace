"""Produce the synthetic case selection, browser scenarios, and neutral static references."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from typing import Final

ROOT = Path(__file__).parent
PROFILE: Final = {
    "schema_version": 1,
    "id": "chromium-768-light",
    "viewport": {"width": 768, "height": 520},
    "dpr": 1,
    "locale": "en-US",
    "color_scheme": "light",
    "fonts": [],
    "dataset": "folders-fixture-v1",
}
STATES: Final = {
    "empty": "empty",
    "ready": "ready",
    "submitting": "submitting",
    "error": "error",
    "confirmation": "confirmation",
    "guard": "empty",
    "double-click": "confirmation",
    "details": "details",
}
FOLDER: Final = "Quarterly statements"
NODES: Final = ["folder.title", "folder.name", "folder.submit"]
REVISION: Final = "local-prototype-r1"


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def scenario(name: str, state: str) -> dict[str, object]:
    actions = []
    if state in {"ready", "submitting", "error", "confirmation"}:
        actions.append({"type": "fill", "selector": "#folder", "value": FOLDER})
    if state in {"submitting", "error", "confirmation"}:
        actions.append(
            {
                "type": "double_click" if name == "double-click" else "click",
                "selector": "button[type=submit]",
            }
        )
    if name == "guard":
        actions.append({"type": "press", "selector": "#folder", "key": "Enter"})
    if name == "details":
        actions.append({"type": "click", "selector": "#review"})
    return {
        "id": name,
        "screen": "folder",
        "state": state,
        "variant": "default",
        "url": f"/?case={name}",
        "ready": "body[data-state=empty]",
        "settled": f"body[data-state={state}]",
        "selectors": dict(zip(NODES, ("h1", "#folder", "button[type=submit]"), strict=True)),
        "actions": actions,
        "observe": {
            "responses": [
                {
                    "id": "submission",
                    "method": "POST",
                    "path": "/api/folders",
                    "fields": {"effect": "/effect"},
                }
            ]
            if state in {"empty", "error", "confirmation"}
            else [],
            "readbacks": [
                {
                    "id": "store",
                    "path": "/api/observations",
                    "fields": {"count": "/count", "folders": "/folders"},
                }
            ],
        },
    }


def _events(state: str) -> list[dict[str, object]]:
    created = state == "confirmation"
    result: list[dict[str, object]] = []
    if state in {"confirmation", "error"}:
        result.append(
            {
                "type": "response",
                "id": "submission",
                "status": 201 if created else 503,
                "values": {"effect": "accepted" if created else "none"},
            }
        )
    result.append(
        {
            "type": "readback",
            "id": "store",
            "status": 200,
            "values": {"count": 1 if created else 0, "folders": [FOLDER] if created else []},
        }
    )
    return result


def _reference(state: str) -> str:
    name = FOLDER if state in {"ready", "submitting", "error", "confirmation"} else ""
    disabled = "disabled" if state in {"empty", "submitting", "confirmation", "details"} else ""
    status = {
        "submitting": "Submitting…",
        "error": "Could not submit the folder.",
        "confirmation": "Folder submitted.",
    }.get(state, "")
    details = state == "details"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Folder prototype</title>
  <link rel="stylesheet" href="./theme.css">
</head>
<body>
  <main class="panel">
    <h1 class="title">Submit a folder</h1>
    <div class="fields">
      <label for="draft-name">Folder name</label>
      <input id="draft-name" value="{name}">
      <button class="send" {disabled}>Submit</button>
    </div>
    <p class="status" role="status">{status}</p>
    <button aria-expanded="{str(details).lower()}" aria-controls="help">Details</button>
    <p id="help" {"" if details else "hidden"}>Choose a useful folder name.</p>
  </main>
</body>
</html>
"""


def generate(out: Path) -> None:
    out.mkdir()
    references = out / "reference"
    references.mkdir()
    shutil.copyfile(ROOT / "reference/theme.css", references / "theme.css")
    profile_path = out / "profile.json"
    write_json(profile_path, PROFILE)
    profile_sha256 = hashlib.sha256(profile_path.read_bytes()).hexdigest()
    reference_cases = []
    prepared_cases = []
    scenarios = []
    for name, state in STATES.items():
        identifying = {"id": name, "screen": "folder", "state": state, "variant": "default"}
        path = references / f"{state}.html"
        path.write_text(_reference(state), encoding="utf-8")
        reference_cases.append(
            {
                **identifying,
                "entry": path.name,
                "profile": PROFILE["id"],
                "selectors": dict(zip(NODES, (".title", "#draft-name", ".send"), strict=True)),
            }
        )
        prepared_cases.append(
            {
                **identifying,
                "journey": "submit-folder",
                "step": name,
                "profile": PROFILE["id"],
                "profile_sha256": profile_sha256,
                "requirements": ["FR-001", "AC-001"],
                "required": ["behavior", "structure", "geometry", "image"],
                "nodes": NODES,
                "expected_events": _events(state),
                "tolerances": {"geometry_px": 0.5, "image_percent": 0.05},
            }
        )
        scenarios.append(scenario(name, state))
    write_json(
        out / "reference-map.json",
        {
            "schema_version": 1,
            "reference_revision": REVISION,
            "approval": "Synthetic example maintained with the fixture",
            "cases": reference_cases,
        },
    )
    write_json(
        out / "cases.json",
        {
            "schema_version": 1,
            "project": "demo-folders",
            "scope": "local-folder-fixture",
            "reference_revision": REVISION,
            "cases": prepared_cases,
        },
    )
    write_json(out / "scenario.json", {"schema_version": 1, "cases": scenarios})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    generate(parser.parse_args().out)


if __name__ == "__main__":
    main()
