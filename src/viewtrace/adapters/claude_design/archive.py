"""Read bounded ZIP members into a private workspace without trusting archive paths."""

import hashlib
import stat
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from time import monotonic
from typing import IO
from unicodedata import normalize
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from ...file_import import MAX_BYTES, MAX_FILES

BLOCK_SIZE = 64 * 1024
MAX_HEADER_BYTES = 4 * 1024 * 1024
MAX_PATH_DEPTH = 16


def check_deadline(deadline: float) -> None:
    """Fail when the private import work has exhausted its time budget."""
    if monotonic() > deadline:
        raise ValueError("Claude Design import exceeded its processing time limit")


def chunks(stream: IO[bytes], limit: int, deadline: float) -> Iterator[bytes]:
    """Read binary chunks within a byte budget and check the deadline between reads."""
    total = 0
    while True:
        check_deadline(deadline)
        block = stream.read(min(BLOCK_SIZE, limit - total + 1))
        if not block:
            return
        total += len(block)
        if total > limit:
            raise ValueError("Claude Design input exceeded its size limit")
        yield block


def safe_parts(name: str) -> list[str]:
    """Validate a portable, unambiguous archive or asset path."""
    parts = name.split("/")
    if (
        len(name) > 768
        or len(parts) > MAX_PATH_DEPTH
        or name != normalize("NFC", name)
        or any(char in name for char in "\\:?#")
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
        or any(
            part in {"", ".", ".."} or len(part.encode("utf-8")) > 255 or part.endswith((".", " "))
            for part in parts
        )
    ):
        raise ValueError("Claude Design archive or asset contains an unsafe path")
    return parts


def _check_end_record(source: Path) -> int:
    # Inspect the directory bounds before ZipFile constructs an object for every entry.
    # An empty/multi-disk/ZIP64 archive can't contribute a bounded local reference.
    end = struct.Struct("<4s4H2LH")
    start = max(0, source.stat().st_size - end.size - 65535)
    with source.open("rb") as stream:
        stream.seek(start)
        tail = stream.read()
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < end.size:
        raise ValueError("Claude Design ZIP is unreadable")
    (
        _,
        disk,
        directory_disk,
        disk_count,
        count,
        directory_size,
        directory_offset,
        comment_size,
    ) = end.unpack_from(tail, offset)
    if (
        disk
        or directory_disk
        or disk_count != count
        or not 1 <= count <= MAX_FILES
        or directory_size > MAX_HEADER_BYTES
        or directory_offset + directory_size != start + offset
        or offset + end.size + comment_size != len(tail)
    ):
        raise ValueError("Claude Design ZIP has an invalid or oversized directory")
    return int(count)


def _inspect_members(archive: ZipFile, expected_count: int) -> list[tuple[str, ZipInfo]]:
    if len(archive.infolist()) != expected_count:
        raise ValueError("Claude Design ZIP directory entry count does not match")
    members = []
    paths: dict[str, tuple[str, bool]] = {}
    seen: set[str] = set()
    total = 0
    for member in archive.infolist():
        name = member.orig_filename.removesuffix("/")
        parts = safe_parts(name)
        mode = stat.S_IFMT(member.external_attr >> 16)
        is_directory = member.is_dir()
        if (
            mode not in {0, stat.S_IFDIR if is_directory else stat.S_IFREG}
            or member.flag_bits & 0x1
            or member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
            or (is_directory and member.file_size)
        ):
            raise ValueError("Claude Design ZIP contains an unsupported member")
        if name in seen:
            raise ValueError("Claude Design ZIP contains colliding paths")
        seen.add(name)
        for end in range(1, len(parts) + 1):
            partial = "/".join(parts[:end])
            identity = (partial, end < len(parts) or is_directory)
            key = partial.casefold()
            if paths.setdefault(key, identity) != identity:
                raise ValueError("Claude Design ZIP contains colliding paths")
        if is_directory:
            continue
        total += member.file_size
        if total > MAX_BYTES:
            raise ValueError("Claude Design ZIP exceeds its expanded size limit")
        members.append((name, member))
    return members


def extract(source: Path, destination: Path, deadline: float) -> dict[str, str]:
    """Extract admissible regular members and return digests keyed by canonical member path."""
    count = _check_end_record(source)
    inventory: dict[str, str] = {}
    try:
        with ZipFile(source) as archive:
            for name, member in _inspect_members(archive, count):
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with archive.open(member) as stream, target.open("xb") as output:
                    for block in chunks(stream, member.file_size, deadline):
                        output.write(block)
                        digest.update(block)
                    if output.tell() != member.file_size:
                        raise ValueError("Claude Design ZIP member size does not match")
                inventory[name] = digest.hexdigest()
    except (BadZipFile, UnicodeError, EOFError, zlib.error, NotImplementedError) as error:
        raise ValueError("Claude Design ZIP is unreadable or corrupt") from error
    return inventory
