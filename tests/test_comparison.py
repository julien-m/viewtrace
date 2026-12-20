"""Verify independent comparison outcomes and deterministic evidence replay."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from viewtrace.compare import compare, verify
from viewtrace.observations import raster as raster_module


@dataclass(frozen=True)
class Run:
    root: Path
    prepared: Path
    reference: Path
    actual: Path

    def compare(self, name: str = "report") -> tuple[dict[str, Any], int]:
        return compare(self.prepared, self.reference, self.actual, self.root / name)

    def verify(self, name: str = "report") -> tuple[dict[str, Any], int]:
        return verify(self.root / name / "report.json", self.prepared, self.reference, self.actual)


def _read(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _write(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def capture(tmp_path: Path) -> Run:
    reference = tmp_path / "rendered.json"
    actual = tmp_path / "actual.json"
    prepared = tmp_path / "prepared.json"
    profile, revision = "test-web", "fixture-r1"
    environment = {
        "browser_version": "test-browser",
        "viewport": {"width": 4, "height": 3},
        "dpr": 1,
        "locale": "fr-FR",
        "color_scheme": "light",
        "fonts": ["sans-serif"],
        "dataset": "known-app-state",
    }
    profile_digest = _digest(json.dumps(environment).encode())
    manifest = {
        "schema_version": 1,
        "profile": profile,
        "profile_sha256": profile_digest,
        "environment": environment,
    }
    events = [
        {"type": "response", "id": "submit", "status": 201, "values": {"confirmed": True}},
        {"type": "readback", "id": "receipt", "status": 200, "values": {"count": 1}},
    ]
    identity = {"id": "submitted", "screen": "settings", "state": "success", "variant": "default"}
    case = {
        **identity,
        "journey": "change-settings",
        "step": "submit-settings",
        "profile": profile,
        "profile_sha256": profile_digest,
        "requirements": ["settings-are-persisted"],
        "required": ["behavior", "structure", "geometry", "image"],
        "nodes": ["confirmation"],
        "expected_events": events,
        "tolerances": {"geometry_px": 0.5, "image_percent": 0},
    }
    _write(
        prepared,
        {
            "schema_version": 1,
            "project": "test-project",
            "scope": "test-scope",
            "reference_revision": revision,
            "contract_sha256": _digest(b"test contract"),
            "cases": [case],
        },
    )
    nodes = {
        "confirmation": {
            "role": "status",
            "text": "Stored",
            "bounds": {"x": 0, "y": 1, "width": 3, "height": 2},
            "styles": {"font-size": "12px", "color": "rgb(0, 0, 0)"},
        }
    }
    for path in (reference, actual):
        image_path = path.with_suffix(".png")
        author = (
            {
                "kind": "reference",
                "source_sha256": _digest(b"reference"),
                "reference_revision": revision,
            }
            if path == reference
            else {"kind": "product", "build": "build-01", "scenario_sha256": _digest(b"scenario")}
        )
        Image.new("RGB", (4, 3), "white").save(image_path)
        observation: dict[str, Any] = {
            **identity,
            "nodes": nodes,
            "image": {"path": image_path.name, "sha256": _digest(image_path.read_bytes())},
        }
        if path == actual:
            observation["events"] = events
        _write(path, {**manifest, **author, "cases": [observation]})
    return Run(tmp_path, prepared, reference, actual)


def _statuses(cases: list[dict[str, Any]], index: int = 0) -> dict[str, str]:
    return {name: result["status"] for name, result in cases[index]["axes"].items()}


def test_missing_product_effect_preserves_passing_visual_axes(capture: Run) -> None:
    actual = _read(capture.actual)
    actual["cases"][0]["events"].pop()
    _write(capture.actual, actual)

    report, status = capture.compare()

    assert status == 1
    assert _statuses(report["cases"]) == {
        "behavior": "divergent",
        "structure": "pass",
        "geometry": "pass",
        "image": "pass",
    }
    behavior = report["cases"][0]["axes"]["behavior"]
    assert behavior["findings"][0]["code"] == "event_count_mismatch"
    assert behavior["metrics"]["observed_count"] == 1
    checked, verified_status = capture.verify()
    assert verified_status == 1
    assert checked["verified"]


def test_ordered_service_evidence_distinguishes_reversed_causality(capture: Run) -> None:
    actual = _read(capture.actual)
    actual["cases"][0]["events"].reverse()
    _write(capture.actual, actual)

    report, status = capture.compare()

    assert status == 1
    axis = report["cases"][0]["axes"]["behavior"]
    assert axis["metrics"]["expected_count"] == axis["metrics"]["observed_count"]
    assert [finding["code"] for finding in axis["findings"]] == ["event_mismatch", "event_mismatch"]


def test_changed_pixel_writes_delta_with_passing_product_behavior(capture: Run) -> None:
    actual = _read(capture.actual)
    image_path = capture.root / actual["cases"][0]["image"]["path"]
    with Image.open(image_path) as source:
        image = source.copy()
    location = (image.width - 1, image.height - 1)
    image.putpixel(location, (0, 0, 0))
    image.save(image_path)
    actual["cases"][0]["image"]["sha256"] = _digest(image_path.read_bytes())
    _write(capture.actual, actual)

    report, status = capture.compare()

    assert status == 1
    assert _statuses(report["cases"]) == {
        "behavior": "pass",
        "structure": "pass",
        "geometry": "pass",
        "image": "divergent",
    }
    axis = report["cases"][0]["axes"]["image"]
    assert axis["metrics"]["changed_pixels"] == 1
    assert axis["metrics"]["changed_percent"] == pytest.approx(100 / (image.width * image.height))
    assert axis["metrics"]["changed_bounds_px"] == [*location, image.width, image.height]
    for artifact in axis["evidence"].values():
        file = capture.root / "report" / artifact["path"]
        assert _digest(file.read_bytes()) == artifact["sha256"]
    with Image.open(capture.root / "report" / axis["evidence"]["delta"]["path"]) as mask:
        assert mask.getpixel(location) == 255
        assert mask.getpixel((0, 0)) == 0


def test_side_by_side_preserves_original_pixels_and_shape(capture: Run) -> None:
    actual = _read(capture.actual)
    link = actual["cases"][0]["image"]
    product = capture.root / link["path"]
    reference = capture.reference.with_suffix(".png")
    with Image.open(reference) as source:
        expected = source.convert("RGBA")
    observed = Image.new("RGBA", (expected.width + 2, expected.height - 1), (12, 31, 48, 96))
    observed.save(product)
    link.update(sha256=_digest(product.read_bytes()), width=observed.width, height=observed.height)
    _write(capture.actual, actual)

    report, status = capture.compare()

    axis = report["cases"][0]["axes"]["image"]
    assert status == 1
    assert _statuses(report["cases"])["behavior"] == "pass"
    evidence = axis["evidence"]
    assert evidence["reference"]["sha256"] == _digest(reference.read_bytes())
    assert evidence["product"]["sha256"] == link["sha256"]
    pair_path = capture.root / "report" / evidence["side_by_side"]["path"]
    assert _digest(pair_path.read_bytes()) == evidence["side_by_side"]["sha256"]
    size = (expected.width + observed.width, max(expected.height, observed.height))
    assert axis["metrics"]["side_by_side_size_px"] == list(size)
    with Image.open(pair_path) as pair:
        assert pair.size == size
        assert pair.crop((0, 0, expected.width, expected.height)).tobytes() == expected.tobytes()
        assert (
            pair.crop((expected.width, 0, pair.width, observed.height)).tobytes()
            == observed.tobytes()
        )
        assert pair.getpixel((expected.width, observed.height)) == (0, 0, 0, 0)
    assert capture.verify()[1] == 1


def test_oversized_side_by_side_preserves_raster_verdict(
    capture: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Image.open(capture.reference.with_suffix(".png")) as source:
        monkeypatch.setattr(raster_module, "MAX_RASTER_PIXELS", source.width * source.height)

    report, code = capture.compare()

    assert code == 0
    image = report["cases"][0]["axes"]["image"]
    assert image["status"] == "pass"
    assert set(image["evidence"]) == {"reference", "product", "delta"}
    assert image["findings"][0]["code"] == "side_by_side_unavailable"
    assert capture.verify()[1] == 0


@pytest.mark.parametrize("damage", ["wrong_size", "missing_height"])
def test_scoped_image_dimensions_must_match_png(capture: Run, damage: str) -> None:
    actual = _read(capture.actual)
    link = actual["cases"][0]["image"]
    with Image.open(capture.root / link["path"]) as source:
        link["width"] = source.width + 1
        if damage == "wrong_size":
            link["height"] = source.height
    _write(capture.actual, actual)

    report, status = capture.compare()

    assert status == 2
    axis = report["cases"][0]["axes"]["image"]
    assert axis["status"] == "incomplete"
    assert "side_by_side" not in axis["evidence"]
    if damage == "wrong_size":
        assert axis["findings"][0]["details"]["reason"] == "PNG dimensions do not match the capture"
    else:
        assert report["findings"][0]["code"] == "manifest_invalid"


def test_layout_and_styles_diverge_independently_of_structure(capture: Run) -> None:
    actual = _read(capture.actual)
    node = actual["cases"][0]["nodes"]["confirmation"]
    node["bounds"]["x"] += 1
    node["styles"]["font-size"] = "16px"
    _write(capture.actual, actual)

    report, code = capture.compare()

    assert code == 1
    assert _statuses(report["cases"])["structure"] == "pass"
    geometry = report["cases"][0]["axes"]["geometry"]
    assert {finding["code"] for finding in geometry["findings"]} == {
        "bounds_outside_tolerance",
        "style_mismatch",
    }
    assert geometry["findings"][0]["details"]["delta_px"] == 1


def test_reports_expected_missing_case_with_incomplete_precedence(capture: Run) -> None:
    prepared, actual = _read(capture.prepared), _read(capture.actual)
    existing = prepared["cases"][0]
    missing = {**existing, "id": "rejected", "state": "invalid", "step": "reject-settings"}
    prepared["cases"].append(missing)
    actual["cases"][0]["events"].clear()
    _write(capture.prepared, prepared)
    _write(capture.actual, actual)

    report, status = capture.compare()

    assert status == 2
    assert [case["id"] for case in report["cases"]] == [existing["id"], missing["id"]]
    assert _statuses(report["cases"])["behavior"] == "divergent"
    assert set(_statuses(report["cases"], index=1).values()) == {"incomplete"}


def test_raster_only_reference_reports_optional_dom_capabilities(capture: Run) -> None:
    prepared, reference = _read(capture.prepared), _read(capture.reference)
    prepared["cases"][0]["required"] = ["behavior", "image"]
    del reference["cases"][0]["nodes"]
    _write(capture.prepared, prepared)
    _write(capture.reference, reference)

    report, code = capture.compare()

    assert code == 0
    assert _statuses(report["cases"]) == {
        "behavior": "pass",
        "structure": "not_observed",
        "geometry": "not_observed",
        "image": "pass",
    }


@pytest.mark.parametrize(
    ("side", "field", "value", "finding", "behavior_status"),
    [
        ("reference", "reference_revision", "old-r1", "reference_revision_mismatch", "pass"),
        ("reference", "profile", "other-web", "profile_mismatch", "pass"),
        ("reference", "environment.locale", "en-US", "capture_environment_mismatch", "pass"),
        ("actual", "cases.variant", "other-variant", "case_identity_mismatch", "incomplete"),
    ],
)
def test_stale_or_mismatched_captures_are_incomplete(
    capture: Run, side: str, field: str, value: str, finding: str, behavior_status: str
) -> None:
    target = capture.reference if side == "reference" else capture.actual
    manifest = _read(target)
    if field == "environment.locale":
        manifest["environment"]["locale"] = value
    elif field == "cases.variant":
        manifest["cases"][0]["variant"] = value
    else:
        manifest[field] = value
    _write(target, manifest)

    report, code = capture.compare()

    assert code == 2
    assert finding in [item["code"] for item in report["cases"][0]["findings"]]
    assert _statuses(report["cases"])["behavior"] == behavior_status
    assert _statuses(report["cases"])["image"] == "incomplete"


@pytest.mark.parametrize("damage", ["digest", "symlink", "unsafe_relative", "missing"])
def test_invalid_image_evidence_keeps_other_axes_measured(capture: Run, damage: str) -> None:
    actual = _read(capture.actual)
    image_link = actual["cases"][0]["image"]
    image = capture.root / image_link["path"]
    if damage == "digest":
        image_link["sha256"] = _digest(b"different bytes")
    elif damage == "unsafe_relative":
        image_link["path"] = f"../{capture.root.name}/{image.name}"
    else:
        image.unlink()
        if damage == "symlink":
            image.symlink_to(capture.reference.with_suffix(".png"))
    _write(capture.actual, actual)

    report, code = capture.compare()

    assert code == 2
    assert _statuses(report["cases"]) == {
        "behavior": "pass",
        "structure": "pass",
        "geometry": "pass",
        "image": "incomplete",
    }
    image_findings = report["cases"][0]["axes"]["image"]["findings"]
    assert any(item["code"] == "image_invalid" for item in image_findings)


@pytest.mark.parametrize("field", ["build", "source_sha256", "scenario_sha256"])
def test_verify_rejects_replayed_report_with_changed_provenance(capture: Run, field: str) -> None:
    assert capture.compare()[1] == 0
    target = capture.reference if field == "source_sha256" else capture.actual
    data = _read(target)
    data[field] = "build-02" if field == "build" else _digest(b"new provenance")
    _write(target, data)

    checked, code = capture.verify()

    assert code == 2
    assert not checked["verified"]
    assert "report_replay_mismatch" in {item["code"] for item in checked["findings"]}


@pytest.mark.parametrize("artifact", ["delta", "side_by_side"])
def test_verify_recomputes_fresh_report_and_detects_tampered_raster(
    capture: Run, artifact: str
) -> None:
    first, first_status = capture.compare()
    second, second_status = capture.compare("replay")
    assert first_status == second_status == 0
    assert first == second
    checked, code = capture.verify()
    assert code == 0
    assert checked["verified"]
    raster = first["cases"][0]["axes"]["image"]["evidence"][artifact]["path"]
    (capture.root / "report" / raster).write_bytes(b"altered")

    rejected, status = capture.verify()

    assert status == 2
    assert not rejected["verified"]
    assert ("report_artifact_mismatch", raster) in {
        (item["code"], item["field"]) for item in rejected["findings"]
    }
    assert capture.verify("replay")[1] == 0


def test_verify_rejects_an_edited_report_with_unchanged_inputs(capture: Run) -> None:
    assert capture.compare()[1] == 0
    report_path = capture.root / "report" / "report.json"
    original = _read(report_path)
    original["cases"][0]["axes"]["behavior"]["status"] = "divergent"
    _write(report_path, original)

    checked, code = capture.verify()

    assert code == 2
    assert not checked["verified"]
    assert "report_replay_mismatch" in {item["code"] for item in checked["findings"]}


def test_compare_refuses_existing_destination_without_mutation(capture: Run) -> None:
    report, status = capture.compare()
    assert status == 0

    with pytest.raises(FileExistsError):
        capture.compare()

    assert _read(capture.root / "report" / "report.json") == report


def test_invalid_measurement_does_not_leak_input_value(capture: Run) -> None:
    data = _read(capture.actual)
    data["cases"][0]["nodes"]["confirmation"]["bounds"]["width"] = "unrecognized unit"
    _write(capture.actual, data)

    report, code = capture.compare()

    assert code == 2
    assert report["findings"][0]["code"] == "manifest_invalid"
    assert "unrecognized unit" not in json.dumps(report)
