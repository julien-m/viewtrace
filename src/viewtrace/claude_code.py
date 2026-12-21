"""Install and dispatch the optional project-local Claude Code visual check."""

import hashlib
import json
import os
import selectors
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from . import compare
from .livespec_approval import approved_capture
from .observations.inputs import MAX_MANIFEST_BYTES, parse_json, read_link, sha256
from .storage import _publisher_lock

_SETTINGS = ".claude/settings.local.json"
_LIVESPEC = ".specs/spec-system.md"
_STATE_KEY = "# viewtrace-claude-code"
_MATCHER = "Edit|Write|Bash"
_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
_HOOK_TIMEOUT = 100
_RUNNER_TIMEOUT = 70
_STARTUP_TIMEOUT = 12
_SNAPSHOT_AGE = 86400
_PROJECT_PATH = '"$CLAUDE_PROJECT_DIR"'
_Text = Annotated[str, Field(min_length=1)]
_Argv = Annotated[list[_Text], Field(min_length=1, max_length=50)]


class _Config(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    schema_version: Literal[1]
    spec: _Text
    watch: Annotated[list[_Text], Field(min_length=1, max_length=50)]
    server: _Argv
    browser: _Argv
    prepared: _Text
    rendered: _Text
    scenario: _Text
    profile: _Text


class _Event(BaseModel):
    hook_event_name: Literal["PreToolUse", "PostToolUse", "PostToolUseFailure"]
    tool_name: Literal["Edit", "Write", "Bash"]
    tool_use_id: _Text
    session_id: _Text


class _ServerIdentity(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    url: _Text
    build: _Text


def _project_path(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("Expected a project-relative path.")
    resolved = root / path
    if resolved.resolve() != resolved:
        raise ValueError("Project paths must not traverse symbolic links.")
    return resolved


def _state(root: Path) -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    folder = base / "viewtrace/claude-code" / sha256(os.fsencode(root))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _load_config(root: Path, config_file: str, expected_digest: str | None) -> tuple[_Config, str]:
    raw = read_link(root, config_file, MAX_MANIFEST_BYTES)
    digest = sha256(raw)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("The ViewTrace configuration changed. Review it and reinstall the hook.")
    parse_json(raw)
    config = _Config.model_validate_json(raw)
    spec = _project_path(root, config.spec)
    if not spec.is_relative_to(root / ".specs") or spec.suffix != ".md":
        raise ValueError("spec must identify a LiveSpec Markdown file inside .specs.")
    for value in (config.prepared, config.rendered, config.scenario, config.profile, *config.watch):
        _project_path(root, value)
    return config, digest


def _settings(root: Path) -> dict[str, JsonValue]:
    path = _project_path(root, _SETTINGS)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    return TypeAdapter(dict[str, JsonValue]).validate_python(parse_json(raw), strict=True)


def _merged_hooks(settings: dict[str, JsonValue], command: str | None) -> None:
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise TypeError("Claude Code settings hooks must be an object.")
    for event in _EVENTS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise TypeError("Claude Code hook event must contain an array.")
        retained: list[JsonValue] = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise TypeError("Claude Code hook matcher must contain a hooks array.")
            handlers = group["hooks"]
            assert isinstance(handlers, list)
            remaining = [
                item
                for item in handlers
                if not (
                    isinstance(item, dict)
                    and isinstance(value := item.get("command"), str)
                    and value.endswith(_STATE_KEY)
                )
            ]
            if remaining or handlers == remaining:
                retained.append({**group, "hooks": remaining})
        if command is not None:
            retained.append(
                {
                    "matcher": _MATCHER,
                    "hooks": [{"type": "command", "command": command, "timeout": _HOOK_TIMEOUT}],
                }
            )
        if retained:
            hooks[event] = retained
        else:
            hooks.pop(event, None)
    if hooks:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)


def configure(root: Path, config_file: Path | None) -> tuple[dict[str, object], int]:
    """Install or remove ViewTrace's own entries in Claude Code project settings."""
    root = root.resolve(strict=True)
    if not (root / _LIVESPEC).is_file():
        raise ValueError("Run this command at a LiveSpec project root.")
    command = None
    if config_file is not None:
        relative = (
            config_file.relative_to(root) if config_file.is_absolute() else config_file
        ).as_posix()
        config, digest = _load_config(root, relative, None)
        if _approval(root, config) is None:
            raise ValueError("Approve the reference for every rendered case in LiveSpec first.")
        command = (
            shlex.join([sys.executable, "-m", "viewtrace.cli", "claude-code", "dispatch"])
            + f" --project {_PROJECT_PATH} "
            + shlex.join(["--config", relative, "--digest", digest])
            + f" {_STATE_KEY}"
        )
    with _publisher_lock(_state(root) / "settings.lock"):
        settings = _settings(root)
        if command is not None and settings.get("disableAllHooks") is True:
            raise ValueError("Claude Code hooks are disabled in this project's settings.")
        before = json.dumps(settings, sort_keys=True)
        _merged_hooks(settings, command)
        path = _project_path(root, _SETTINGS)
        changed = before != json.dumps(settings, sort_keys=True)
        if changed:
            path.parent.mkdir(exist_ok=True)
            # Atomic replacement keeps Claude Code from reading a partially written document.
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write((json.dumps(settings, indent=2) + "\n").encode())
                    stream.flush()
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
    return {"settings": str(path), "installed": command is not None, "changed": changed}, 0


def _source_key(root: Path, patterns: list[str]) -> str:
    paths = sorted(
        {
            file
            for pattern in patterns
            for file in root.glob(pattern)
            if file.is_file() and not file.is_symlink() and file.resolve() == file
        }
    )
    digest = hashlib.sha256()
    for path in paths:
        digest.update(os.fsencode(path.relative_to(root)) + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _approval(root: Path, config: _Config) -> str | None:
    spec = _project_path(root, config.spec)
    if not spec.is_file():
        return None
    return approved_capture(root, spec, _project_path(root, config.rendered))


def _server_ready(server: subprocess.Popen[bytes]) -> _ServerIdentity:
    assert server.stdout is not None
    deadline = time.monotonic() + _STARTUP_TIMEOUT
    data = b""
    with selectors.DefaultSelector() as selector:
        selector.register(server.stdout, selectors.EVENT_READ)
        while time.monotonic() < deadline and selector.select(max(0, deadline - time.monotonic())):
            chunk = os.read(server.stdout.fileno(), 4096)
            if not chunk or len(data) + len(chunk) > 16384:
                break
            data += chunk
            if b"\n" in data:
                return _ServerIdentity.model_validate_json(data.split(b"\n", 1)[0])
    raise ValueError("The server did not announce its URL and build as a JSON line.")


@contextmanager
def _owned_process(
    argv: list[str], cwd: Path, *, stdout: int = subprocess.DEVNULL
) -> Iterator[subprocess.Popen[bytes]]:
    # Keep wrappers and their descendants in one group, including on launcher exit.
    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=stdout,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=3)
            # A wrapper can exit before descendants that did not respond to SIGTERM.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)


def _capture(root: Path, config: _Config, actual: Path) -> None:
    with _owned_process(config.server, root, stdout=subprocess.PIPE) as server:
        identity = _server_ready(server)
        args = [
            *config.browser,
            "capture-product",
            "--url",
            identity.url,
            "--build",
            identity.build,
            "--scenario",
            config.scenario,
            "--profile",
            config.profile,
            "--out",
            str(actual),
        ]
        assert server.stdout is not None
        with _owned_process(args, root) as runner, selectors.DefaultSelector() as selector:
            selector.register(server.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + _RUNNER_TIMEOUT
            while runner.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(config.browser[0], _RUNNER_TIMEOUT)
                # Drain startup server logs while Chromium is active so the app never blocks on stdout.
                if selector.select(min(0.2, remaining)) and not os.read(
                    server.stdout.fileno(), 8192
                ):
                    selector.unregister(server.stdout)
            if runner.returncode:
                raise ValueError(f"ViewTrace web capture failed with exit {runner.returncode}.")


def _check(root: Path, config: _Config, event: _Event) -> str | None:
    state = _state(root)
    pending = state / "pending"
    token = sha256(f"{event.session_id}\0{event.tool_use_id}".encode())
    snapshot = pending / token
    if event.hook_event_name == "PreToolUse":
        pending.mkdir(mode=0o700, exist_ok=True)
        # Permission denials and interrupted Claude sessions can omit the matching post event.
        cutoff = time.time() - _SNAPSHOT_AGE
        for stale in pending.iterdir():
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
        snapshot.write_text(_source_key(root, config.watch), encoding="ascii")
        return None
    try:
        before = snapshot.read_text(encoding="ascii")
    except FileNotFoundError as error:
        raise ValueError("The before-tool source snapshot is missing.") from error
    snapshot.unlink(missing_ok=True)
    after = _source_key(root, config.watch)
    if after == before:
        return None
    with _publisher_lock(state / "capture.lock"):
        approved = _approval(root, config)
        if approved is None:
            return None
        run = Path(mkdtemp(prefix="capture-", dir=state))
        prepared = _project_path(root, config.prepared)
        rendered = _project_path(root, config.rendered)
        report, actual = run / "report", run / "actual"
        _capture(root, config, actual)
        _, code = compare.compare(prepared, rendered, actual, report)
        replay, verified = compare.verify(report, prepared, rendered, actual)
        if not replay["verified"] or verified != code:
            return f"ViewTrace INCOMPLETE · {report / 'report.md'}"
        if _source_key(root, config.watch) != after or _approval(root, config) != approved:
            raise ValueError("The source or approval changed during capture.")
        verdict = "PASS" if code == 0 else "DIVERGENT"
        return f"ViewTrace {verdict} · {report / 'report.md'}"


def dispatch(root: Path, config_path: Path, digest: str) -> int:
    """Read Claude Code's event and return model context without changing tool permissions."""
    try:
        event = _Event.model_validate_json(sys.stdin.buffer.read(MAX_MANIFEST_BYTES + 1))
    except ValidationError:
        print("ViewTrace: invalid Claude Code hook event", file=sys.stderr)
        return 1
    try:
        root = root.resolve(strict=True)
        config, _ = _load_config(root, config_path.as_posix(), digest)
        message = _check(root, config, event)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        message = f"ViewTrace UNAVAILABLE · {error}"
    if message:
        output = {"systemMessage": message}
        hook_output: dict[str, str] = {"hookEventName": event.hook_event_name}
        if event.hook_event_name != "PreToolUse":
            hook_output["additionalContext"] = message
        print(json.dumps({**output, "hookSpecificOutput": hook_output}))
    return 0
