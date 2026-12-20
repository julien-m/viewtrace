"""Publish a complete result once to a new local directory."""

import ctypes
import errno
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def _publisher_lock(lock: Path) -> Iterator[None]:
    import fcntl

    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise PermissionError("ViewTrace output lock must be a private, owned regular file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BlockingIOError(
                "Another ViewTrace writer is publishing to this output"
            ) from error
        if not os.path.samestat(info, lock.lstat()):
            raise PermissionError("ViewTrace output lock changed during acquisition")
        yield
    finally:
        # Closing releases the kernel lock even after termination. Retaining the
        # file keeps later publishers on the same inode while anyone holds it open.
        os.close(descriptor)


def _publish_directory(staging: Path, target: Path) -> None:
    # POSIX rename can overwrite an empty directory created by a nonparticipating
    # writer. Use the OS's exclusive rename so that no creation can be lost.
    libc = ctypes.CDLL(None, use_errno=True)
    source_name, target_name = os.fsencode(staging), os.fsencode(target)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rename_exclusive = libc.renamex_np
        rename_exclusive.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = rename_exclusive(source_name, target_name, 0x4)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rename_exclusive = libc.renameat2
        rename_exclusive.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        at_fdcwd = -100  # Absolute paths ignore this directory descriptor.
        rename_noreplace = 1  # RENAME_NOREPLACE from the Linux ABI.
        result = rename_exclusive(at_fdcwd, source_name, at_fdcwd, target_name, rename_noreplace)
    else:
        raise OSError("ViewTrace requires filesystem support for exclusive directory rename")
    if result != 0:
        code = ctypes.get_errno()
        if code in {errno.EEXIST, errno.ENOTEMPTY}:
            raise FileExistsError("Output directory already exists")
        raise OSError(code, os.strerror(code), target)


@contextmanager
def atomic_output(out: Path) -> Iterator[Path]:
    """Stage adjacent to a new destination and publish without replacing any existing path.

    Args:
        out: A new result directory in an existing local parent directory.

    Yields:
        A private staging directory on the destination filesystem.

    Raises:
        OSError: The destination exists, a writer holds its lock, or publishing fails.
    """
    if sys.platform not in {"darwin", "linux"}:
        raise OSError("ViewTrace directory publication requires macOS or Linux")
    parent = out.parent.resolve(strict=True)
    target = parent / out.name
    if target.exists() or target.is_symlink():
        raise FileExistsError("Output directory already exists")
    lock = parent / f".{out.name}.viewtrace.lock"
    with _publisher_lock(lock):
        if target.exists() or target.is_symlink():
            raise FileExistsError("Output directory already exists")
        with TemporaryDirectory(prefix=f".{out.name}-", dir=parent) as scratch:
            staging = Path(scratch) / "result"
            staging.mkdir(mode=0o700)
            yield staging
            _publish_directory(staging, target)
