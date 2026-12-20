"""Import local Claude Design exports using ViewTrace's neutral reference format."""

import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import BinaryIO, Literal

from ...file_import import (
    ENTRY_FORMATS,
    MAX_BYTES,
    MAX_FILES,
    Digest,
    Mapping,
    StrictModel,
    import_files,
)
from ...storage import atomic_output
from .archive import check_deadline, chunks, extract, safe_parts
from .assets import selected_assets

_RECEIPT = "claude-design.json"
_MAP_BYTES = 2 * 1024 * 1024
_RECEIPT_BYTES = 8 * 1024
_PROCESSING_SECONDS = 30
_EDITABLE = {".css", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".svelte", ".vue"}
Format = Literal["html", "png", "html-zip", "png-zip", "project-zip"]


class _Receipt(StrictModel):
    schema_version: Literal[1] = 1
    provider: Literal["claude-design"] = "claude-design"
    format: Format
    source_name: str
    source_sha256: Digest
    normalized_sha256: Digest
    mapping_sha256: Digest
    reference_sha256: Digest
    rendered_sha256: Digest | None


@contextmanager
def _regular_reader(path: Path) -> Iterator[BinaryIO]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Claude Design input must be a regular local file")
        yield stream


def _snapshot(source: Path, destination: Path, limit: int, deadline: float) -> str:
    digest = hashlib.sha256()
    with _regular_reader(source) as stream, destination.open("xb") as snapshot:
        for block in chunks(stream, limit, deadline):
            snapshot.write(block)
            digest.update(block)
    destination.chmod(0o600)
    return digest.hexdigest()


def _digest(file: Path, limit: int, deadline: float) -> str:
    digest = hashlib.sha256()
    with _regular_reader(file) as stream:
        for block in chunks(stream, limit, deadline):
            digest.update(block)
    return digest.hexdigest()


def _normalized_digest(inventory: dict[str, str]) -> str:
    # Sorting by logical member name excludes ZIP member order, options, and timestamps.
    contents = {
        "schema_version": 1,
        "files": [{"path": name, "sha256": digest} for name, digest in sorted(inventory.items())],
    }
    encoded = json.dumps(contents, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _archive_format(inventory: dict[str, str]) -> Format:
    if inventory and all(Path(name).suffix.lower() == ".png" for name in inventory):
        return "png-zip"
    html_count = sum(Path(name).suffix.lower() in {".htm", ".html"} for name in inventory)
    has_project_files = any(
        Path(name).name == "package.json"
        or Path(name).suffix.lower() in _EDITABLE - {".js", ".mjs", ".css"}
        for name in inventory
    )
    if html_count == 1 and not has_project_files:
        return "html-zip"
    return "project-zip"


def _source_suffix(source: Path) -> str:
    suffix = source.suffix.lower()
    if str(source).lower().startswith(("http:/", "https:/")) or suffix in {".url", ".webloc"}:
        raise ValueError("Claude Design link-only reference is unavailable; obtain a local export")
    if suffix == ".pdf":
        raise ValueError("Claude Design PDF is unavailable as a reference; supply HTML or PNG")
    if suffix in _EDITABLE or source.is_dir():
        raise ValueError("Claude Design editable source requires a self-contained built export")
    if suffix not in ENTRY_FORMATS | {".zip"}:
        raise ValueError("Claude Design source format is unavailable; supply HTML, ZIP or PNG")
    safe_parts(source.name)
    return suffix


def _inventory(
    raw: Path, source_name: str, suffix: str, digest: str, extracted: Path, deadline: float
) -> tuple[Format, dict[str, str]]:
    extracted.mkdir()
    if suffix == ".zip":
        inventory = extract(raw, extracted, deadline)
        return _archive_format(inventory), inventory
    # The neutral map uses the original standalone file name as its canonical entry.
    os.link(raw, extracted / source_name)
    return ("png" if suffix == ".png" else "html"), {source_name: digest}


def _verify_tree(current: Path, expected: Path, deadline: float) -> None:
    if current.is_symlink() or not current.is_dir():
        raise ValueError("Existing Claude Design reference failed integrity verification")
    expected_names = {item.name for item in expected.iterdir()}
    found_names = set()
    for item in current.iterdir():
        if item.name not in expected_names:
            raise ValueError("Existing Claude Design reference failed integrity verification")
        found_names.add(item.name)
        comparable = expected / item.name
        if comparable.is_dir():
            _verify_tree(item, comparable, deadline)
        elif _digest(item, MAX_BYTES, deadline) != _digest(comparable, MAX_BYTES, deadline):
            raise ValueError("Existing Claude Design reference failed integrity verification")
    if found_names != expected_names:
        raise ValueError("Existing Claude Design reference failed integrity verification")


def _verify_existing(
    out: Path, portable: Path, expected: _Receipt, scratch: Path, deadline: float
) -> None:
    existing_message = "Existing Claude Design reference failed integrity verification"
    if out.is_symlink() or not out.is_dir():
        raise FileExistsError("Output already exists and is not a Claude Design reference")
    names = {path.name for path in portable.iterdir()} | {"private", _RECEIPT}
    # Stop on the first extra member instead of enumerating an unrelated large directory.
    remaining = set(names)
    for path in out.iterdir():
        if path.name not in remaining:
            raise FileExistsError(
                "Output already exists and differs from the Claude Design reference"
            )
        remaining.remove(path.name)
    if remaining:
        raise FileExistsError(
            "Output already exists and is missing part of the Claude Design reference"
        )
    private = out / "private"
    if private.is_symlink() or not private.is_dir() or private.stat().st_mode & 0o077:
        raise ValueError(existing_message)
    try:
        private_remaining = {"source", "mapping.json"}
        for path in private.iterdir():
            if path.name not in private_remaining:
                raise ValueError(existing_message)
            private_remaining.remove(path.name)
        if private_remaining:
            raise ValueError(existing_message)
        with _regular_reader(out / _RECEIPT) as stream:
            receipt = _Receipt.model_validate_json(
                b"".join(chunks(stream, _RECEIPT_BYTES, deadline))
            )
        comparison = {"source_sha256", "source_name"}
        if (
            receipt.normalized_sha256 != expected.normalized_sha256
            or receipt.mapping_sha256 != expected.mapping_sha256
        ):
            raise FileExistsError("Output already exists for a different source or approval map")
        if receipt.model_dump(exclude=comparison) != expected.model_dump(exclude=comparison):
            raise ValueError(existing_message)
        previous_raw = private / "source"
        if (
            _digest(previous_raw, MAX_BYTES, deadline) != receipt.source_sha256
            or _digest(private / "mapping.json", _MAP_BYTES, deadline) != expected.mapping_sha256
        ):
            raise ValueError(existing_message)
        if receipt.source_sha256 != expected.source_sha256:
            if not receipt.format.endswith("-zip"):
                raise ValueError(existing_message)
            archived = extract(previous_raw, scratch / "previous", deadline)
            if _normalized_digest(archived) != expected.normalized_sha256:
                raise ValueError(existing_message)
        for path in portable.iterdir():
            if path.is_dir():
                _verify_tree(out / path.name, path, deadline)
            elif _digest(out / path.name, MAX_BYTES, deadline) != _digest(
                path, MAX_BYTES, deadline
            ):
                raise ValueError(existing_message)
    except FileExistsError:
        raise
    except (ValueError, OSError) as error:
        raise ValueError(existing_message) from error


def _publish(
    out: Path, portable: Path, private: Path, receipt: _Receipt, scratch: Path, deadline: float
) -> None:
    if out.exists() or out.is_symlink():
        _verify_existing(out, portable, receipt, scratch, deadline)
        return
    started_staging = False
    try:
        with atomic_output(out) as staging:
            started_staging = True
            for path in portable.iterdir():
                path.rename(staging / path.name)
            private.rename(staging / "private")
            (staging / _RECEIPT).write_text(
                receipt.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
    except FileExistsError:
        # The portable tree is available to verify a concurrent result only
        # before its files have been moved into staging.
        if started_staging:
            raise
        _verify_existing(out, portable, receipt, scratch, deadline)


def import_claude_design(source: Path, mapping: Path, out: Path) -> dict[str, object]:
    """Stage an approved, already exported Claude Design reference for offline replay.

    Args:
        source: Local HTML, PNG, or ZIP export.
        mapping: Neutral ViewTrace case map with explicit entry paths and approval.
        out: New output directory or the destination of an identical previous import.

    Returns:
        The neutral reference manifest. Provider receipts and raw bytes are stored
        separately from the resources made available to the web runner.

    Raises:
        ValueError: The input cannot yield a portable, approved reference.
        OSError: The input cannot be read, or the destination collides.
    """
    suffix = _source_suffix(source)
    deadline = monotonic() + _PROCESSING_SECONDS
    with TemporaryDirectory(
        prefix=".viewtrace-claude-", dir=out.parent.resolve(strict=True)
    ) as work:
        scratch = Path(work)
        private = scratch / "private"
        private.mkdir(mode=0o700)
        raw = private / "source"
        map_snapshot = private / "mapping.json"
        source_digest = _snapshot(source, raw, MAX_BYTES, deadline)
        mapping_digest = _snapshot(mapping, map_snapshot, _MAP_BYTES, deadline)
        manifest = Mapping.model_validate_json(map_snapshot.read_bytes())
        if not manifest.approval.strip() or not manifest.reference_revision.strip():
            raise ValueError("Claude Design import requires a revision and explicit approval")
        if len(manifest.cases) > 64:
            raise ValueError("Claude Design map contains too many cases for the web runner")
        if len(manifest.offline_resources or []) > MAX_FILES:
            raise ValueError("Claude Design map contains too many offline resources")
        extracted = scratch / "extracted"
        export_format, inventory = _inventory(
            raw, source.name, suffix, source_digest, extracted, deadline
        )
        selected = scratch / "selected"
        selected_assets(extracted, inventory, manifest, selected, deadline)
        portable = scratch / "portable"
        reference = import_files(selected, map_snapshot, portable)
        rendered = portable / "rendered.json"
        receipt = _Receipt(
            format=export_format,
            source_name=source.name,
            source_sha256=source_digest,
            normalized_sha256=_normalized_digest(inventory),
            mapping_sha256=mapping_digest,
            reference_sha256=_digest(portable / "reference.json", MAX_BYTES, deadline),
            rendered_sha256=_digest(rendered, MAX_BYTES, deadline) if rendered.is_file() else None,
        )
        check_deadline(deadline)
        _publish(out, portable, private, receipt, scratch, deadline)
        return reference
