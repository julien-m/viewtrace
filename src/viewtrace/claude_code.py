"""Install and dispatch the optional Claude Code visual checks."""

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

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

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


class _Target(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    spec: _Text
    watch: Annotated[list[_Text], Field(min_length=1, max_length=50)]
    server: _Argv
    browser: _Argv
    prepared: _Text
    rendered: _Text
    scenario: _Text
    profile: _Text


class _Config(_Target):
    """The original single-target format remains supported."""

    schema_version: Literal[1]


class _Check(_Target):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]


class _ProjectConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    schema_version: Literal[2]
    watch: Annotated[list[_Text], Field(max_length=50)] = Field(default_factory=list)
    checks: Annotated[list[_Check], Field(min_length=1, max_length=50)]

    @model_validator(mode="after")
    def unique_checks(self) -> "_ProjectConfig":
        if len({check.id for check in self.checks}) != len(self.checks):
            raise ValueError("Check IDs must be unique.")
        return self


_ConfigInput = _Config | _ProjectConfig


def _targets(config: _ConfigInput) -> dict[str, _Target]:
    if isinstance(config, _Config):
        return {"": config}
    # Shared paths affect every group; per-group paths select only their consumers.
    return {
        check.id: check.model_copy(update={"watch": [*config.watch, *check.watch]})
        for check in config.checks
    }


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


def _load_config(
    root: Path, config_file: str, expected_digest: str | None
) -> tuple[_ConfigInput, str]:
    raw = read_link(root, config_file, MAX_MANIFEST_BYTES)
    digest = sha256(raw)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("The ViewTrace configuration changed. Review and authorize it again.")
    document = parse_json(raw)
    version = document.get("schema_version") if isinstance(document, dict) else None
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Unsupported ViewTrace hook configuration version.")
    # Validate through the selected model so errors never display its input values.
    config: _ConfigInput = (
        _Config.model_validate_json(raw)
        if version == 1
        else _ProjectConfig.model_validate_json(raw)
    )
    livespec = (root / _LIVESPEC).is_file()
    if isinstance(config, _Config) and not livespec:
        raise ValueError("Version 1 requires a LiveSpec project root.")
    for target in _targets(config).values():
        spec = _project_path(root, target.spec)
        if spec.suffix != ".md":
            raise ValueError("spec must identify a Markdown approval document.")
        if livespec and not spec.is_relative_to(root / ".specs"):
            raise ValueError("spec must identify a LiveSpec Markdown file inside .specs.")
        for value in (
            target.prepared,
            target.rendered,
            target.scenario,
            target.profile,
            *target.watch,
        ):
            _project_path(root, value)
    return config, digest


def _settings(path: Path) -> dict[str, JsonValue]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    return TypeAdapter(dict[str, JsonValue]).validate_python(parse_json(raw), strict=True)


def _merged_hooks(settings: dict[str, JsonValue], command: str | None, timeout: int) -> None:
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
                    "hooks": [{"type": "command", "command": command, "timeout": timeout}],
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
    command = None
    timeout = _HOOK_TIMEOUT
    if config_file is not None:
        if _registry_path(root).exists():
            raise ValueError("Unregister this project before installing a project-local hook.")
        relative = (
            config_file.relative_to(root) if config_file.is_absolute() else config_file
        ).as_posix()
        config, digest = _load_config(root, relative, None)
        targets = _targets(config)
        for target in targets.values():
            if _approval(root, target) is None:
                raise ValueError("Approve the reference for every rendered case first.")
        # Each independent runner has the original finite deadline, including its cleanup.
        timeout = _HOOK_TIMEOUT * len(targets)
        command = (
            shlex.join([sys.executable, "-I", "-m", "viewtrace.cli", "claude-code", "dispatch"])
            + f" --project {_PROJECT_PATH} "
            + shlex.join(["--config", relative, "--digest", digest])
            + f" {_STATE_KEY}"
        )
    path = _project_path(root, _SETTINGS)
    return _configure_settings(path, _state(root) / "settings.lock", command, timeout)


def _write_json(path: Path, document: dict[str, JsonValue]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write((json.dumps(document, indent=2) + "\n").encode())
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _configure_settings(
    path: Path, lock: Path, command: str | None, timeout: int
) -> tuple[dict[str, object], int]:
    with _publisher_lock(lock):
        settings = _settings(path)
        if command is not None and settings.get("disableAllHooks") is True:
            raise ValueError("Claude Code hooks are disabled in these settings.")
        before = json.dumps(settings, sort_keys=True)
        _merged_hooks(settings, command, timeout)
        changed = before != json.dumps(settings, sort_keys=True)
        if changed:
            _write_json(path, settings)
    return {"settings": str(path), "installed": command is not None, "changed": changed}, 0


def _claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").resolve()


def _registry_path(root: Path, home: Path | None = None) -> Path:
    return (home or _claude_home()) / "viewtrace/projects" / (sha256(os.fsencode(root)) + ".json")


class _Registration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    config: _Text
    digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def configure_global(install: bool) -> tuple[dict[str, object], int]:
    home = _claude_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    command = None
    if install:
        command = (
            shlex.join([sys.executable, "-I", "-m", "viewtrace.cli", "claude-code", "dispatch-global"])
            + f" --project {_PROJECT_PATH} "
            + shlex.join(["--registry-home", str(home)])
            + f" {_STATE_KEY}"
        )
    return _configure_settings(
        home / "settings.json", home / "viewtrace-settings.lock", command, _HOOK_TIMEOUT * 50
    )


def register(root: Path, config_file: Path | None) -> tuple[dict[str, object], int]:
    """Authorize project-specific inputs without adding a project hook."""
    root = root.resolve(strict=True)
    path = _registry_path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _publisher_lock(path.with_suffix(".lock")):
        if config_file is None:
            changed = path.exists()
            path.unlink(missing_ok=True)
        else:
            relative = (
                config_file.relative_to(root) if config_file.is_absolute() else config_file
            ).as_posix()
            config, digest = _load_config(root, relative, None)
            for target in _targets(config).values():
                if _approval(root, target) is None:
                    raise ValueError("Approve the reference for every rendered case first.")
            document: dict[str, JsonValue] = {"config": relative, "digest": digest}
            changed = _settings(path) != document
            # Remove the legacy hook before activating the global registration.
            configure(root, None)
            if changed:
                _write_json(path, document)
    return {"settings": str(path), "registered": config_file is not None, "changed": changed}, 0


def dispatch_global(root: Path, home: Path | None = None) -> int:
    """Select the authorized recipe for Claude Code's current project."""
    root = root.resolve()
    path = _registry_path(root, home)
    try:
        registration = _Registration.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return 0
    except (OSError, ValidationError):
        print("ViewTrace: invalid project registration", file=sys.stderr)
        return 1
    return dispatch(root, Path(registration.config), registration.digest)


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


def _approval(root: Path, config: _Target) -> str | None:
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


def _capture(root: Path, config: _Target, actual: Path) -> None:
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


def _source_keys(root: Path, targets: dict[str, _Target]) -> dict[str, str]:
    return {name: _source_key(root, target.watch) for name, target in targets.items()}


def _run_target(root: Path, state: Path, target: _Target, expected: str) -> str | None:
    approved = _approval(root, target)
    if approved is None:
        return None
    run = Path(mkdtemp(prefix="capture-", dir=state))
    prepared = _project_path(root, target.prepared)
    rendered = _project_path(root, target.rendered)
    report, actual = run / "report", run / "actual"
    _capture(root, target, actual)
    _, code = compare.compare(prepared, rendered, actual, report)
    replay, verified = compare.verify(report, prepared, rendered, actual)
    if _source_key(root, target.watch) != expected or _approval(root, target) != approved:
        raise ValueError("The source or approval changed during capture.")
    verdict = "INCOMPLETE"
    if replay["verified"] and verified == code:
        verdict = {0: "PASS", 1: "DIVERGENT", 2: "INCOMPLETE"}[code]
    return f"ViewTrace {verdict} · {report / 'report.md'}"


def _snapshot_path(state: Path, event: _Event) -> Path:
    return state / "pending" / sha256(f"{event.session_id}\0{event.tool_use_id}".encode())


def _save_snapshot(snapshot: Path, keys: dict[str, str]) -> None:
    pending = snapshot.parent
    pending.mkdir(mode=0o700, exist_ok=True)
    # Permission denials and interrupted Claude sessions can omit the matching post event.
    cutoff = time.time() - _SNAPSHOT_AGE
    for stale in pending.iterdir():
        try:
            if stale.stat().st_mtime < cutoff:
                stale.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
    snapshot.write_text(json.dumps(keys), encoding="ascii")


def _check(root: Path, config: _ConfigInput, event: _Event) -> str | None:
    state = _state(root)
    targets = _targets(config)
    snapshot = _snapshot_path(state, event)
    after = _source_keys(root, targets)
    if event.hook_event_name == "PreToolUse":
        _save_snapshot(snapshot, after)
        return None
    try:
        before = TypeAdapter(dict[str, str]).validate_json(snapshot.read_bytes())
    except FileNotFoundError as error:
        raise ValueError("The before-tool source snapshot is missing.") from error
    finally:
        snapshot.unlink(missing_ok=True)
    if before.keys() != after.keys():
        raise ValueError("The before-tool snapshot belongs to a different configuration.")
    selected = [name for name, digest in after.items() if before[name] != digest]
    if not selected:
        return None
    messages = []
    with _publisher_lock(state / "capture.lock"):
        for name in selected:
            try:
                result = _run_target(root, state, targets[name], after[name])
            except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
                result = f"ViewTrace UNAVAILABLE · {error}"
            if name:
                messages.append(
                    f"[{name}] {result or 'ViewTrace UNAVAILABLE · Reference not approved.'}"
                )
            elif result:
                messages.append(result)
    if _source_keys(root, targets) != after:
        return "ViewTrace INCOMPLETE · Sources changed during the checks."
    return "\n".join(messages) or None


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
