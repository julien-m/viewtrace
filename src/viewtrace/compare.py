"""Reconcile trusted case selection with separate reference and product observations."""

import json
import string
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from .contracts.cases import Capability, Case, PreparedCases
from .observations import axes
from .observations.inputs import (
    MAX_IMAGE_BYTES,
    Manifest,
    ObservationInputError,
    load_manifest,
    parse_json,
    read_link,
    read_manifest_bytes,
    sha256,
)
from .observations.models import (
    Artifact,
    AxisResult,
    Capture,
    Finding,
    Observation,
    ProductCapture,
    ProductObservation,
    ReferenceCapture,
)
from .observations.raster import ArtifactSink, raster
from .storage import atomic_output

REQUIRED_AXES: tuple[Capability, ...] = ("behavior", "structure", "geometry", "image")
DOM_AXES: tuple[Capability, ...] = ("structure", "geometry")
PAIRED_AXES: tuple[Capability, ...] = (*DOM_AXES, "image")
REPORT_JSON = "report.json"
REPORT_MARKDOWN = "report.md"
LEGACY_REPORT_VERSION = 1
REPORT_VERSION = 2

# The published Python interface returns JSON-ready dictionaries with heterogeneous fields.
type Payload = dict[str, Any]


@dataclass(frozen=True)
class _ReportOutput:
    sink: ArtifactSink
    schema_version: int = REPORT_VERSION


@dataclass(frozen=True)
class _CaseResult:
    case: Case
    axes: dict[Capability, AxisResult]
    findings: list[Finding]

    def to_payload(self) -> Payload:
        return {
            **self.case.model_dump(exclude={"expected_events"}),
            "axes": {name: asdict(value) for name, value in self.axes.items()},
            "findings": [asdict(finding) for finding in self.findings],
        }


def _observation[Row: Observation](
    case: Case,
    capture: Capture | None,
    case_lookup: Mapping[str, Row],
    side: str,
) -> tuple[Row | None, list[Finding]]:
    if capture is None:
        return None, []
    if (capture.profile, capture.profile_sha256) != (case.profile, case.profile_sha256):
        return None, [Finding("profile_mismatch", field=side)]
    row = case_lookup.get(case.id)
    if row is None:
        return None, []
    if (row.screen, row.state, row.variant) != (case.screen, case.state, case.variant):
        return None, [Finding("case_identity_mismatch", field=side)]
    return row, []


def _compare_case(
    case: Case,
    observations: tuple[Observation | None, ProductObservation | None],
    roots: tuple[Path, Path],
    findings: list[Finding],
    pair_allowed: bool,
    output: _ReportOutput,
) -> _CaseResult:
    # Behavior is grounded only in the product. The other axes need a comparable pair.
    left, right = observations
    results: dict[Capability, AxisResult] = {
        "behavior": axes.behavior(
            case.expected_events, right.events if right else None, "behavior" in case.required
        )
    }
    if not pair_allowed or left is None or right is None:
        missing = [
            Finding("case_unobserved", field=side)
            for side, row in (("reference", left), ("product", right))
            if row is None
        ]
        for axis in PAIRED_AXES:
            results[axis] = axes.unobserved(axis in case.required, findings + missing)
        return _CaseResult(case, results, findings)

    if left.nodes is None or right.nodes is None:
        missing = [
            Finding("nodes_unobserved", field=side)
            for side, row in (("reference", left), ("product", right))
            if row.nodes is None
        ]
        for axis in DOM_AXES:
            results[axis] = axes.unobserved(axis in case.required, missing)
    else:
        results["structure"] = axes.structure(
            case.nodes, left.nodes, right.nodes, "structure" in case.required
        )
        results["geometry"] = axes.geometry(
            case.nodes,
            left.nodes,
            right.nodes,
            case.tolerances.geometry_px,
            "geometry" in case.required,
        )
    # Paths use the case digest so user-chosen case IDs never name output directories directly.
    results["image"] = raster(
        (roots[0], left.image),
        (roots[1], right.image),
        case.tolerances.image_percent,
        "image" in case.required,
        f"images/{sha256(case.id.encode('utf-8'))}",
        output.sink,
        include_side_by_side=output.schema_version == REPORT_VERSION,
    )
    return _CaseResult(case, results, findings)


def _report_code(cases: list[_CaseResult], findings: list[Finding]) -> int:
    statuses = {result.status for case in cases for result in case.axes.values()}
    # Missing/invalid proof has precedence, but each observed divergence stays in its own axis.
    if findings or any(case.findings for case in cases) or "incomplete" in statuses:
        return 2
    return 1 if "divergent" in statuses else 0


def _compute(
    prepared: Path, reference: Path, actual: Path, output: _ReportOutput
) -> tuple[Payload, int]:
    selection = load_manifest(prepared, "prepared.json", PreparedCases, "prepared")
    left = load_manifest(reference, "rendered.json", ReferenceCapture, "reference")
    right = load_manifest(actual, "actual.json", ProductCapture, "product")
    findings = [item for item in (selection, left, right) if isinstance(item, Finding)]
    inputs: Payload = {
        name: {"sha256": item.sha256}
        for name, item in (("prepared", selection), ("reference", left), ("actual", right))
        if isinstance(item, Manifest)
    }
    if isinstance(left, Manifest):
        inputs["reference"].update(
            source_sha256=left.data.source_sha256,
            reference_revision=left.data.reference_revision,
            profile=left.data.profile,
            profile_sha256=left.data.profile_sha256,
        )
    if isinstance(right, Manifest):
        inputs["actual"].update(
            build=right.data.build,
            scenario_sha256=right.data.scenario_sha256,
            profile=right.data.profile,
            profile_sha256=right.data.profile_sha256,
        )

    cases: list[_CaseResult] = []
    if isinstance(selection, Manifest):
        inputs["prepared"].update(
            project=selection.data.project,
            scope=selection.data.scope,
            reference_revision=selection.data.reference_revision,
            contract_sha256=selection.data.contract_sha256,
        )
        cases = _compare_selection(selection.data, left, right, findings, output)
    code = _report_code(cases, findings)
    return {
        "schema_version": output.schema_version,
        "status": ("pass", "divergent", "incomplete")[code],
        "inputs": inputs,
        "cases": [case.to_payload() for case in cases],
        "findings": [asdict(finding) for finding in findings],
    }, code


def _compare_selection(
    selection: PreparedCases,
    reference: Manifest[ReferenceCapture] | Finding,
    product: Manifest[ProductCapture] | Finding,
    findings: list[Finding],
    output: _ReportOutput,
) -> list[_CaseResult]:
    left = reference.data if isinstance(reference, Manifest) else None
    right = product.data if isinstance(product, Manifest) else None
    left_cases = {case.id: case for case in left.cases} if left else {}
    right_cases = {case.id: case for case in right.cases} if right else {}
    roots = (
        reference.root if isinstance(reference, Manifest) else Path(),
        product.root if isinstance(product, Manifest) else Path(),
    )
    pair_findings: list[Finding] = []
    if left and left.reference_revision != selection.reference_revision:
        pair_findings.append(Finding("reference_revision_mismatch", field="reference"))
    if left and right and left.environment != right.environment:
        names: list[JsonValue] = [
            name
            for name in type(left.environment).model_fields
            if getattr(left.environment, name) != getattr(right.environment, name)
        ]
        pair_findings.append(Finding("capture_environment_mismatch", details={"fields": names}))
    findings.extend(pair_findings)

    results = []
    for case in selection.cases:
        left_row, left_findings = _observation(case, left, left_cases, "reference")
        right_row, right_findings = _observation(case, right, right_cases, "actual")
        results.append(
            _compare_case(
                case,
                (left_row, right_row),
                roots,
                pair_findings + left_findings + right_findings,
                not pair_findings,
                output,
            )
        )
    return results


def _encode(payload: object) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def _escape_label(label: str) -> str:
    return "".join(
        f"\\{char}" if char in string.punctuation else char for char in " ".join(label.split())
    )


def _format_finding(finding: Payload) -> str:
    location = [value for value in (finding["node"], finding["field"]) if value]
    label = _escape_label(finding["code"].replace("_", " "))
    if location:
        label += f" ({_escape_label(' · '.join(location))})"
    if finding["code"] == "bounds_outside_tolerance":
        details = finding["details"]
        label += f" · reference {details['reference_px']} px, product {details['product_px']} px"
    if finding["code"] == "side_by_side_unavailable":
        label += f" · {_escape_label(finding['details']['reason'])}"
    return label


def _markdown(payload: Payload) -> bytes:
    # Report cases in prepared order and link the exact PNGs shipped alongside the report.
    lines = ["# ViewTrace report", "", f"Result **{payload['status']}**", ""]
    for finding in payload["findings"]:
        lines.append(f"- {_format_finding(finding)}")
    for case in payload["cases"]:
        lines.extend(("", f"## {_escape_label(case['id'])}", ""))
        for finding in case["findings"]:
            if finding not in payload["findings"]:
                lines.append(f"- {_format_finding(finding)}")
        for name in REQUIRED_AXES:
            axis = case["axes"][name]
            lines.append(f"- **{name}** · {axis['status'].replace('_', ' ')}")
            for finding in axis["findings"]:
                if finding not in case["findings"]:
                    lines.append(f"  - {_format_finding(finding)}")
            if name == "image" and "changed_percent" in axis["metrics"]:
                metrics = axis["metrics"]
                lines.append(
                    f"  - {metrics['changed_percent']:.4g}% changed · "
                    f"{metrics['changed_pixels']} of {metrics['compared_pixels']} pixels"
                )
            for label, artifact in axis["evidence"].items():
                if label == "side_by_side":
                    width, height = axis["metrics"]["side_by_side_size_px"]
                    label = f"Reference and product side by side ({width} × {height} px)"
                lines.append(f"  - [{label}]({artifact['path']})")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def compare(prepared: Path, reference: Path, actual: Path, out: Path) -> tuple[Payload, int]:
    """Compare local manifests and atomically publish a report to a new directory.

    Args:
        prepared: Prepared case selection, or the directory containing it.
        reference: Measured reference manifest, or its capture directory.
        actual: Independent product manifest, or its capture directory.
        out: New output directory placed alongside any prior evidence.

    Returns:
        JSON-ready report and exit code 0, 1 or 2.
    """
    with atomic_output(out) as staging:

        def persist(artifact: Artifact, raw: bytes) -> None:
            target = staging / artifact.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)

        payload, code = _compute(prepared, reference, actual, _ReportOutput(persist))
        (staging / REPORT_JSON).write_bytes(_encode(payload))
        (staging / REPORT_MARKDOWN).write_bytes(_markdown(payload))
    return payload, code


def verify(report: Path, prepared: Path, reference: Path, actual: Path) -> tuple[Payload, int]:
    """Recompute a report and confirm its content and linked evidence without writing.

    Args:
        report: The prior report JSON or its containing directory.
        prepared: Prepared case selection used for the replay.
        reference: Measured reference manifest used for the replay.
        actual: Product manifest used for the replay.

    Returns:
        Recomputed report plus verification status and exit code 0, 1 or 2.
    """
    errors: list[Finding] = []
    try:
        raw_report, root = read_manifest_bytes(report, REPORT_JSON)
        original = parse_json(raw_report)
    except ObservationInputError:
        root = None
        original = None
        errors.append(Finding("report_unreadable"))

    def check_evidence(artifact: Artifact, _raw: bytes) -> None:
        if root is None:
            return
        try:
            current = read_link(root, artifact.path, MAX_IMAGE_BYTES)
        except ObservationInputError:
            errors.append(Finding("report_artifact_unreadable", field=artifact.path))
            return
        if sha256(current) != artifact.sha256:
            errors.append(Finding("report_artifact_mismatch", field=artifact.path))

    version = REPORT_VERSION
    if isinstance(original, dict):
        stored_version = original.get("schema_version")
        if type(stored_version) is int and stored_version == LEGACY_REPORT_VERSION:
            # Reports produced before this derivative had no side-by-side file to verify.
            version = LEGACY_REPORT_VERSION
    payload, code = _compute(prepared, reference, actual, _ReportOutput(check_evidence, version))
    if root is not None:
        try:
            if _encode(original) != _encode(payload):
                errors.append(Finding("report_replay_mismatch"))
        except (UnicodeError, RecursionError, ValueError):
            errors.append(Finding("report_invalid"))
        try:
            markdown, _ = read_manifest_bytes(root / REPORT_MARKDOWN, REPORT_MARKDOWN)
            if markdown != _markdown(payload):
                errors.append(Finding("report_markdown_mismatch"))
        except ObservationInputError:
            errors.append(Finding("report_markdown_unreadable"))
    payload["verified"] = not errors and code != 2
    if errors:
        payload["findings"].extend(asdict(error) for error in errors)
        payload["status"] = "incomplete"
        return payload, 2
    return payload, code
