"""Compare grounded behavior, DOM semantics and layout measurements."""

import math
from collections.abc import Iterator

from pydantic import JsonValue

from .models import AxisResult, Event, Finding, Node


def unobserved(required: bool, findings: list[Finding]) -> AxisResult:
    """Distinguish a missing optional capability from a required missing proof."""
    return AxisResult("incomplete" if required else "not_observed", findings)


def _same_value(expected: JsonValue, actual: JsonValue) -> bool:
    # Treat JSON numbers as numbers while keeping booleans distinct from 0 and 1.
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(
            _same_value(value, actual[key]) for key, value in expected.items()
        )
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(
            _same_value(left, right) for left, right in zip(expected, actual, strict=True)
        )
    return expected == actual


def behavior(expected: list[Event], actual: list[Event] | None, required: bool) -> AxisResult:
    """Compare the complete ordered traces while omitting event contents from findings."""
    if actual is None:
        return unobserved(required, [Finding("events_unobserved")])
    metrics: dict[str, JsonValue] = {"expected_count": len(expected), "observed_count": len(actual)}
    findings = [
        Finding("event_mismatch", details={"index": index})
        for index, (left, right) in enumerate(zip(expected, actual))
        if not _same_value(left, right)
    ]
    if len(expected) != len(actual):
        findings.append(Finding("event_count_mismatch", details=metrics))
    return AxisResult("divergent" if findings else "pass", findings, metrics=metrics)


def structure(
    node_ids: list[str], reference: dict[str, Node], actual: dict[str, Node], required: bool
) -> AxisResult:
    """Compare visible required semantic IDs, roles and rendered text."""
    missing = [
        Finding("reference_node_unobserved", node) for node in node_ids if node not in reference
    ]
    differences = [
        Finding("product_node_missing", node)
        for node in node_ids
        if node in reference and node not in actual
    ]
    for node in node_ids:
        if node in reference and node in actual:
            for name in ("role", "text"):
                if getattr(reference[node], name) != getattr(actual[node], name):
                    differences.append(Finding("node_semantics_mismatch", node, name))
    return _node_result(missing, differences, required)


def _bounds_differences(
    node: str, reference: Node, actual: Node, tolerance: float
) -> Iterator[Finding]:
    # Compare independently measured CSS-pixel coordinates and dimensions.
    for name in ("x", "y", "width", "height"):
        expected: float = getattr(reference.bounds, name)
        observed: float = getattr(actual.bounds, name)
        delta = abs(observed - expected)
        if delta > tolerance:
            yield Finding(
                "bounds_outside_tolerance",
                node,
                name,
                {
                    "reference_px": expected,
                    "product_px": observed,
                    "delta_px": delta if math.isfinite(delta) else None,
                    "tolerance_px": tolerance,
                },
            )


def _node_result(missing: list[Finding], differences: list[Finding], required: bool) -> AxisResult:
    if missing and required:
        return AxisResult("incomplete", missing + differences)
    if differences:
        return AxisResult("divergent", missing + differences)
    return unobserved(required, missing) if missing else AxisResult("pass")


def geometry(
    node_ids: list[str],
    reference: dict[str, Node],
    actual: dict[str, Node],
    tolerance: float,
    required: bool,
) -> AxisResult:
    """Compare CSS-pixel bounds with tolerance and exact computed style properties."""
    missing: list[Finding] = []
    differences: list[Finding] = []
    for node in node_ids:
        if node not in reference or node not in actual:
            missing.append(Finding("node_measurements_unobserved", node))
            continue
        left, right = reference[node], actual[node]
        differences.extend(_bounds_differences(node, left, right, tolerance))
        for name in sorted(left.styles.keys() | right.styles.keys()):
            if name not in left.styles or name not in right.styles:
                missing.append(Finding("style_unobserved", node, name))
            elif left.styles[name] != right.styles[name]:
                differences.append(Finding("style_mismatch", node, name))
    return _node_result(missing, differences, required)
