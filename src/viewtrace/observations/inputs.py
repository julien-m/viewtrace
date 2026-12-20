"""Read confined evidence and validate capture manifests at the boundary."""

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from pydantic import BaseModel, JsonValue, ValidationError

from .models import Finding

# These bounds keep malformed local evidence from exhausting the comparison process.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 100 * 1024 * 1024


class ObservationInputError(ValueError):
    """Unreadable, unsafe or malformed observation evidence."""


@dataclass(frozen=True)
class Manifest[Model: BaseModel]:
    """Validated data, its original digest and the directory for evidence links."""

    data: Model
    sha256: str
    root: Path


def sha256(data: bytes) -> str:
    """Return a lowercase SHA-256 digest of the supplied bytes."""
    return hashlib.sha256(data).hexdigest()


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ObservationInputError("Duplicate JSON member")
        values[key] = value
    return values


def _reject_constant(_value: str) -> object:
    raise ObservationInputError("Non-finite JSON number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ObservationInputError("Non-finite JSON number")
    return number


def parse_json(raw: bytes) -> object:
    """Decode UTF-8 JSON with unique member names and finite number tokens."""
    try:
        value: object = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (UnicodeError, RecursionError, ValueError) as error:
        raise ObservationInputError("Invalid UTF-8 JSON document") from error
    return value


def read_link(root: Path, relative: str, limit: int) -> bytes:
    """Read a regular file linked by a safe relative path within its evidence root."""
    if (
        not relative
        or "\\" in relative
        or PureWindowsPath(relative).drive
        or any(part in {"", ".", ".."} for part in relative.split("/"))
    ):
        raise ObservationInputError("Unsafe evidence path")

    path = root
    try:
        for component in relative.split("/"):
            path = path / component
            if path.is_symlink():
                raise ObservationInputError("Evidence path contains a symbolic link")
        if not path.is_file():
            raise ObservationInputError("Evidence file is missing or is not a regular file")
        with path.open("rb") as stream:
            value = stream.read(limit + 1)
    except OSError as error:
        raise ObservationInputError("Evidence file cannot be read") from error
    if len(value) > limit:
        raise ObservationInputError("Evidence exceeds its input size limit")
    return value


def read_manifest_bytes(path: Path, filename: str) -> tuple[bytes, Path]:
    """Read a manifest from a caller-selected file or its enclosing directory."""
    if path.is_symlink():
        raise ObservationInputError("Manifest path is a symbolic link")
    member = filename if path.is_dir() else path.name
    root = path if path.is_dir() else path.parent
    return read_link(root, member, MAX_MANIFEST_BYTES), root


def load_manifest[Model: BaseModel](
    path: Path, filename: str, model: type[Model], side: str
) -> Manifest[Model] | Finding:
    """Load an input with safe field-level diagnostics instead of its raw values."""
    try:
        raw, root = read_manifest_bytes(path, filename)
        parse_json(raw)
        data = model.model_validate_json(raw)
    except ObservationInputError as error:
        return Finding("manifest_unreadable", field=side, details={"reason": str(error)})
    except ValidationError as error:
        # Dictionary field names can be user data. Report only fixed locations and kinds.
        allowed = {*model.model_fields, "screen", "state", "variant", "bounds", "nodes", "events"}
        fields: list[JsonValue] = [
            {
                "field": ".".join(str(part) for part in item["loc"] if part in allowed),
                "type": item["type"],
            }
            for item in error.errors(include_context=False, include_input=False, include_url=False)
        ]
        return Finding("manifest_invalid", field=side, details={"errors": fields})
    return Manifest(data, sha256(raw), root)
