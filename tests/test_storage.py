"""Verify publication against real subprocesses and the local filesystem."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from select import select

import pytest

from viewtrace.storage import atomic_output

_LEGACY_FIXTURE = Path(__file__).parent / "fixtures" / "legacy" / "checkout-contract.json"
_PAUSE_DURING_IMPORT = """
import sys
from pathlib import Path

from viewtrace.cli import main

def pause_at_staged_contract(event, args):
    if event == "open" and isinstance(args[0], str):
        destination = Path(args[0])
        if destination.name == "semantic-tree.json" and destination.parent.name == "result":
            # The preceding staged contract is already closed and the result is still private.
            if not (destination.parent / "usage-contract.json").is_file():
                raise RuntimeError("The expected staged contract is missing")
            print("staged", flush=True)
            sys.stdin.read()

sys.addaudithook(pause_at_staged_contract)
raise SystemExit(main())
"""


@pytest.mark.timeout(10)
def test_sigterm_leaves_destination_retryable_and_concurrent_writes_are_refused(
    tmp_path: Path,
) -> None:
    out = tmp_path / "imported"
    args = ["import", "penflow-v2", "--source", str(_LEGACY_FIXTURE), "--out", str(out), "--json"]
    cli = [sys.executable, "-m", "viewtrace.cli"]
    with subprocess.Popen(
        [sys.executable, "-c", _PAUSE_DURING_IMPORT, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as paused:
        try:
            assert paused.stdout is not None
            readable, _, _ = select([paused.stdout], [], [], 3)
            assert readable and paused.stdout.readline().strip() == "staged"
            assert not out.exists()
            competing = subprocess.run(
                [*cli, *args], capture_output=True, text=True, timeout=3, check=False
            )
            assert competing.returncode == 2, competing
            assert "Another ViewTrace writer is publishing" in competing.stderr
            assert not out.exists()
            other_out = tmp_path / "independent"
            independent_args = [*args[: args.index("--out") + 1], str(other_out), "--json"]
            independent = subprocess.run(
                [*cli, *independent_args], capture_output=True, text=True, timeout=3, check=False
            )
            assert independent.returncode == 0, independent.stderr
            paused.terminate()
            assert paused.wait(timeout=2) == -signal.SIGTERM
        finally:
            if paused.poll() is None:
                paused.kill()

    retry = subprocess.run([*cli, *args], capture_output=True, text=True, timeout=3, check=False)
    assert retry.returncode == 0, retry.stderr
    receipt = json.loads(retry.stdout)
    assert receipt == json.loads((out / "import.json").read_bytes())
    assert {path.name for path in out.iterdir()} == {
        "import.json",
        "semantic-tree.json",
        "usage-contract.json",
    }


def test_never_replaces_empty_directory_created_by_an_independent_writer(tmp_path: Path) -> None:
    out = tmp_path / "reference"
    with pytest.raises(FileExistsError, match="already exists"), atomic_output(out) as staged:
        (staged / "ready").write_text("staged bytes", encoding="utf-8")
        out.mkdir()
        original_inode = out.stat().st_ino
    assert out.stat().st_ino == original_inode
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "public", "fifo"])
def test_rejects_untrusted_publisher_lock_without_touching_sibling(
    tmp_path: Path, kind: str
) -> None:
    out = tmp_path / "reference"
    with atomic_output(out) as staged:
        (lock,) = tmp_path.glob(".*.viewtrace.lock")
        original_lock = lock.stat()
        assert original_lock.st_mode & 0o777 == 0o600
        assert staged.is_dir()
    out.rmdir()
    lock.unlink()
    sibling = tmp_path / "sibling"
    sibling.write_bytes(b"untouched")
    sibling.chmod(0o600)
    if kind == "symlink":
        lock.symlink_to(sibling)
    elif kind == "hardlink":
        lock.hardlink_to(sibling)
    elif kind == "fifo":
        os.mkfifo(lock, 0o600)
    else:
        lock.touch(mode=0o644)
    with pytest.raises(OSError), atomic_output(out):
        pytest.fail("The publisher admitted an untrusted lock")
    assert sibling.read_bytes() == b"untouched"
    assert not out.exists()
