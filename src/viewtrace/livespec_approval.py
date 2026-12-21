"""Read checksum-pinned local Screens references from a LiveSpec feature."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict, cast
from urllib.parse import unquote, urlsplit

import mistune

from .observations.inputs import (
    MAX_IMAGE_BYTES,
    MAX_MANIFEST_BYTES,
    Manifest,
    load_manifest,
    read_link,
    sha256,
)
from .observations.models import ReferenceCapture

_FIELDS = {"screen", "state", "profile", "reference", "approval"}
_DIGEST = re.compile(r"(?:sha256:)?([a-fA-F0-9]{64})", re.IGNORECASE)
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_UNAPPROVED = {
    "",
    "-",
    "—",
    "none",
    "pending",
    "proposed",
    "unapproved",
    "not approved",
    "n/a",
    "not applicable",
    "sans objet",
    "tbd",
}


class _Node(TypedDict, total=False):
    type: str
    raw: str
    attrs: dict[str, object]
    children: list[_Node]


def _text(node: _Node) -> str:
    return node.get("raw", "".join(_text(child) for child in node.get("children", [])))


def _links(node: _Node) -> Iterator[str]:
    url = node.get("attrs", {}).get("url")
    if node.get("type") == "link" and isinstance(url, str):
        yield url
    for child in node.get("children", []):
        yield from _links(child)


def _screen_rows(text: str) -> Iterator[tuple[dict[str, str], tuple[str, ...]]]:
    # Use real Markdown tables, so fenced examples and HTML comments cannot activate a check.
    parser = mistune.create_markdown(renderer="ast", plugins=["table"])
    nodes = cast(list[_Node], parser(_FRONTMATTER.sub("", text, count=1)))
    active = False
    for node in nodes:
        level = node.get("attrs", {}).get("level")
        if node.get("type") == "heading" and level in (1, 2):
            active = level == 2 and _text(node).strip().casefold() == "screens"
        if not active or node.get("type") != "table":
            continue
        header, body = node.get("children", [])
        columns = [_text(cell).strip().casefold() for cell in header.get("children", [])]
        if not _FIELDS <= set(columns) or len(columns) != len(set(columns)):
            continue
        for row in body.get("children", []):
            cells = dict(zip(columns, row.get("children", []), strict=True))
            values = {column: _text(cell).strip() for column, cell in cells.items()}
            yield values, tuple(_links(cells["reference"]))


def _reference_file(root: Path, spec: Path, link: str) -> bytes:
    url = urlsplit(link)
    if url.scheme or url.netloc or url.query or url.fragment or not url.path:
        raise ValueError("The approved screen must link to a local image.")
    path = Path(unquote(url.path))
    if path.is_absolute():
        raise ValueError("The approved screen path must be relative to its spec.")
    relative = (spec.parent / path).resolve().relative_to(root)
    return read_link(root, relative.as_posix(), MAX_IMAGE_BYTES)


def approved_capture(root: Path, spec: Path, rendered: Path) -> str | None:
    """Bind every rendered case to a uniquely approved LiveSpec screen.

    Returns the rendered manifest digest, or None when a case awaits approval.
    Changed or ambiguous approved inputs raise an error.
    """
    text = read_link(root, spec.relative_to(root).as_posix(), MAX_MANIFEST_BYTES).decode()
    rows = list(_screen_rows(text))
    if not any(row["approval"].casefold() not in _UNAPPROVED for row, _ in rows):
        return None
    capture = load_manifest(rendered, "rendered.json", ReferenceCapture, "reference")
    if not isinstance(capture, Manifest):
        raise TypeError("The rendered reference manifest is missing or invalid.")
    if not capture.data.cases:
        raise ValueError("The rendered reference contains no cases.")
    for case in capture.data.cases:
        candidates = [
            (row, links)
            for row, links in rows
            if (row["screen"], row["state"], row["profile"])
            == (case.screen, case.state, capture.data.profile)
            and (row.get("variant") or "default") == case.variant
        ]
        if not candidates:
            return None
        if len(candidates) != 1:
            raise ValueError("Multiple LiveSpec rows match the same screen, state and profile.")
        row, links = candidates[0]
        if row["approval"].casefold() in _UNAPPROVED:
            return None
        if len(links) != 1:
            raise ValueError("An approved screen requires one spec-relative Markdown image link.")
        revision = _DIGEST.fullmatch(row.get("revision", ""))
        if revision is None:
            raise ValueError("An approved screen requires a SHA-256 revision.")
        digest = revision[1].lower()
        if case.image is None or case.image.sha256 != digest:
            raise ValueError("The rendered case differs from the approved screen revision.")
        if sha256(read_link(capture.root, case.image.path, MAX_IMAGE_BYTES)) != digest:
            raise ValueError("The rendered image bytes differ from the approved screen revision.")
        if sha256(_reference_file(root, spec, links[0])) != digest:
            raise ValueError("The approved screen image has changed.")
    return capture.sha256
