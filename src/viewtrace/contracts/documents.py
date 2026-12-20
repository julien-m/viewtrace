"""Strict UTF-8 reads and deterministic serialization for contract documents."""

import json
from math import isfinite
from pathlib import Path
from typing import Any

from pydantic import ValidationError


class ContractError(ValueError):
    """The contract or case selection is invalid or cannot be prepared."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # Schema-specific values are validated after the decoder has checked every object.
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("JSON object contains duplicate properties")
        result[key] = value
    return result


def _finite_number(token: str) -> float:
    value = float(token)
    if not isfinite(value):
        raise ContractError("JSON number must be finite")
    return value


def read_document(path: Path) -> tuple[dict[str, Any], bytes]:
    """Parse and return the same byte snapshot that callers hash."""
    raw = path.read_bytes()
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_float=_finite_number,
            parse_constant=_finite_number,
        )
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ContractError("Expected a UTF-8 JSON object") from error
    if not isinstance(value, dict):
        raise ContractError("$: expected a JSON object")
    return value, raw


def document_bytes(value: dict[str, Any]) -> bytes:
    """Serialize stable bytes while preserving JSON scalar types and list ordering."""
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def case_error(error: ValidationError) -> ContractError:
    """Format case diagnostics without printing the input event payloads."""
    details = []
    for item in error.errors(include_url=False, include_input=False, include_context=False):
        # Unknown object keys may contain arbitrary user content and are omitted from errors.
        location = item["loc"][:-1] if item["type"] == "extra_forbidden" else item["loc"]
        path = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}" for part in location
        )
        details.append(f"{path}: {item['msg']}")
    return ContractError("; ".join(details))
