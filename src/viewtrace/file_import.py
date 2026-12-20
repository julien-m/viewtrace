"""Stage portable design references from local PNG and HTML exports."""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .observations.models import Environment
from .storage import atomic_output

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, Field(min_length=1, max_length=200)]
ASSET_FORMATS = frozenset(
    {
        ".html",
        ".htm",
        ".css",
        ".js",
        ".mjs",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".svg",
        ".woff",
        ".woff2",
        ".ttf",
        ".json",
        ".gif",
    }
)
ENTRY_FORMATS = frozenset({".html", ".htm", ".png"})
OFFLINE_ASSET_FORMATS = frozenset(
    {".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".woff", ".woff2", ".ttf", ".gif"}
)
MAX_FILES = 2_000
MAX_BYTES = 100 * 1024 * 1024


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class ReferenceCase(StrictModel):
    id: Label
    screen: Label
    state: Label
    variant: Label
    profile: Label
    entry: Label
    selectors: dict[Label, Label] = Field(default_factory=dict)
    profile_sha256: Digest | None = None
    environment: Environment | None = None
    full_page: bool | None = None
    capture_selector: Label | None = None

    @model_validator(mode="after")
    def check_capture_scope(self) -> "ReferenceCase":
        if self.capture_selector and self.full_page:
            raise ValueError("Choose either a capture selector or a full page")
        if Path(self.entry).suffix.lower() == ".png" and (self.capture_selector or self.full_page):
            raise ValueError("HTML capture options require an HTML entry")
        return self


class OfflineAsset(StrictModel):
    url: Annotated[str, Field(min_length=8, max_length=2048)]
    path: Label


class Mapping(StrictModel):
    schema_version: Literal[1]
    reference_revision: Label
    approval: Label
    cases: Annotated[list[ReferenceCase], Field(min_length=1)]
    offline_resources: list[OfflineAsset] | None = None


def _digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _entries(source: Path) -> tuple[Path, dict[str, Path]]:
    if source.is_symlink():
        raise ValueError("Reference source must be a regular file or directory")
    if source.is_file():
        return source.parent, {source.name: source}
    if not source.is_dir():
        raise ValueError("Reference source does not exist")
    entries: dict[str, Path] = {}
    total = 0
    visited = 0
    for candidate in source.rglob("*"):
        visited += 1
        if visited > MAX_FILES:
            raise ValueError("Reference source contains too many entries")
        if candidate.is_symlink():
            raise ValueError("Reference source contains a symbolic link")
        if candidate.is_dir():
            continue
        if not candidate.is_file() or candidate.suffix.lower() not in ASSET_FORMATS:
            raise ValueError("Reference source contains an unsupported file")
        total += candidate.stat().st_size
        if total > MAX_BYTES:
            raise ValueError("Reference source exceeds the size limit")
        entries[candidate.relative_to(source).as_posix()] = candidate
    return source, entries


def _validate_reference(case: ReferenceCase, entries: dict[str, Path]) -> Path:
    entry = Path(case.entry)
    if (
        entry.is_absolute()
        or ".." in entry.parts
        or "\\" in case.entry
        or entry.as_posix() != case.entry
    ):
        raise ValueError("Reference entry must be a canonical relative path")
    candidate = entries.get(case.entry)
    if candidate is None or entry.suffix.lower() not in ENTRY_FORMATS:
        raise ValueError("Each case must point to an existing HTML or PNG entry")
    if candidate.stat().st_size > MAX_BYTES:
        raise ValueError("Reference entry exceeds the size limit")
    if entry.suffix.lower() == ".png":
        if case.profile_sha256 is None or case.environment is None:
            raise ValueError("PNG references require an observed profile digest and environment")
        environment = case.environment
        expected_size = (
            round(environment.viewport.width * environment.dpr),
            round(environment.viewport.height * environment.dpr),
        )
        try:
            with Image.open(candidate, formats=["PNG"]) as image:
                if image.size != expected_size:
                    raise ValueError("PNG dimensions do not match its observed profile")
                image.verify()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
            raise ValueError("Reference image is not a readable PNG") from error
    return candidate


def _offline_resources(
    resources: list[OfflineAsset], entries: dict[str, Path]
) -> list[dict[str, str]]:
    bindings: dict[str, str] = {}
    for resource in resources:
        url = urlsplit(resource.url)
        path = entries.get(resource.path)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or "#" in resource.url
            or any(character.isspace() for character in resource.url)
            or url.port not in (None, 443)
        ):
            raise ValueError("Offline resource identity requires a canonical HTTPS URL")
        if not path or path.suffix.lower() not in OFFLINE_ASSET_FORMATS:
            raise ValueError("Offline resource must point to an existing static asset")
        if resource.url in bindings:
            raise ValueError("Duplicate offline resource URL")
        bindings[resource.url] = f"files/{resource.path}"
    return [{"url": url, "path": path} for url, path in sorted(bindings.items())]


def import_files(source: Path, mapping: Path, out: Path) -> dict[str, object]:
    manifest = Mapping.model_validate_json(mapping.read_bytes())
    root, entries = _entries(source)
    if source.is_dir() and out.resolve().is_relative_to(root.resolve()):
        raise ValueError("Output must be outside the reference source")
    offline_resources = _offline_resources(manifest.offline_resources or [], entries)
    for case in manifest.cases:
        _validate_reference(case, entries)
    if len({case.id for case in manifest.cases}) != len(manifest.cases):
        raise ValueError("Reference map contains duplicate case IDs")

    with atomic_output(out) as staging:
        payload = staging / "files"
        payload.mkdir()
        inventory: dict[str, str] = {}
        for name, file in sorted(entries.items()):
            relative = f"files/{name}"
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination)
            inventory[relative] = _digest(destination)
        reference = manifest.model_dump(mode="json", exclude_none=True)
        if offline_resources:
            reference["offline_resources"] = offline_resources
        reference["files"] = [
            {"path": name, "sha256": digest} for name, digest in inventory.items()
        ]
        reference_path = staging / "reference.json"
        _write_json(reference_path, reference)
        if all(Path(case.entry).suffix.lower() == ".png" for case in manifest.cases):
            _write_raster_observations(staging, manifest, inventory, _digest(reference_path))
        return reference


def _write_raster_observations(
    staging: Path, manifest: Mapping, inventory: dict[str, str], source_digest: str
) -> None:
    first = manifest.cases[0]
    if any(
        (case.profile, case.profile_sha256, case.environment)
        != (first.profile, first.profile_sha256, first.environment)
        for case in manifest.cases
    ):
        raise ValueError("A raster run requires one observed profile")
    cases = []
    for case in manifest.cases:
        relative = f"files/{case.entry}"
        cases.append(
            {
                **case.model_dump(include={"id", "screen", "state", "variant"}),
                "image": {"path": relative, "sha256": inventory[relative]},
            }
        )
    _write_json(
        staging / "rendered.json",
        {
            "schema_version": 1,
            "kind": "reference",
            "profile": first.profile,
            "profile_sha256": first.profile_sha256,
            "environment": first.environment.model_dump(mode="json") if first.environment else None,
            "reference_revision": manifest.reference_revision,
            "source_sha256": source_digest,
            "cases": cases,
        },
    )
