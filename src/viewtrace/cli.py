"""Command line entry point for ViewTrace."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .file_import import import_files


def _add_path_flags(parser: argparse.ArgumentParser, *names: str) -> None:
    for name in names:
        parser.add_argument(f"--{name}", type=Path, required=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review local UI contracts and observations.")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Validate a usage contract.")
    _add_path_flags(validate, "contract")
    prepare = commands.add_parser("prepare", help="Prepare approved cases from a usage contract.")
    _add_path_flags(prepare, "contract", "cases", "out")
    import_command = commands.add_parser("import", help="Stage a reference or legacy contract.")
    adapters = import_command.add_subparsers(dest="adapter", required=True)
    files = adapters.add_parser("files", help="Import local HTML or PNG.")
    _add_path_flags(files, "source", "map", "out")
    claude = adapters.add_parser("claude-design", help="Import a saved Claude Design export.")
    _add_path_flags(claude, "source", "map", "out")
    penflow = adapters.add_parser("penflow-v2", help="Read a historical contract.")
    _add_path_flags(penflow, "source", "out")
    compare = commands.add_parser("compare", help="Compare independently collected observations.")
    _add_path_flags(compare, "prepared", "reference", "actual", "out")
    verify = commands.add_parser("verify", help="Recompute a report from its inputs.")
    _add_path_flags(verify, "report", "prepared", "reference", "actual")
    claude_code = commands.add_parser(
        "claude-code", help="Manage global visual checks and project registrations."
    )
    hook_actions = claude_code.add_subparsers(dest="action", required=True)
    install = hook_actions.add_parser("install", help="Install or update the project hook.")
    uninstall = hook_actions.add_parser("uninstall", help="Remove only ViewTrace's hook entries.")
    dispatch = hook_actions.add_parser("dispatch", help="Handle a Claude Code event on stdin.")
    install_global = hook_actions.add_parser("install-global", help="Install one user-wide hook.")
    uninstall_global = hook_actions.add_parser("uninstall-global", help="Remove the user-wide hook.")
    register = hook_actions.add_parser("register", help="Authorize a project's visual configuration.")
    unregister = hook_actions.add_parser("unregister", help="Remove a project's authorization.")
    dispatch_global = hook_actions.add_parser("dispatch-global", help="Route a global hook event.")
    for action in (install, uninstall, dispatch, register, unregister, dispatch_global):
        action.add_argument("--project", type=Path, default=Path.cwd())
    _add_path_flags(install, "config")
    _add_path_flags(register, "config")
    _add_path_flags(dispatch, "config")
    _add_path_flags(dispatch_global, "registry-home")
    dispatch.add_argument("--digest", required=True)
    for command in (
        validate, prepare, files, claude, penflow, compare, verify, install, uninstall,
        install_global, uninstall_global, register, unregister,
    ):
        command.add_argument("--json", action="store_true", help="Print JSON on standard output.")
    return parser


def _run(args: argparse.Namespace) -> tuple[dict[str, object], int]:
    if args.command == "claude-code":
        from .claude_code import configure, configure_global, register

        try:
            if args.action in {"install-global", "uninstall-global"}:
                return configure_global(args.action == "install-global")
            if args.action in {"register", "unregister"}:
                return register(args.project, args.config if args.action == "register" else None)
            return configure(args.project, args.config if args.action == "install" else None)
        except TypeError as error:
            raise ValueError(str(error)) from error
    if args.command == "import" and args.adapter == "files":
        return import_files(args.source, args.map, args.out), 0
    if args.command == "import" and args.adapter == "claude-design":
        from .adapters.claude_design import import_claude_design

        return import_claude_design(args.source, args.map, args.out), 0
    if args.command in {"compare", "verify"}:
        from . import compare

        if args.command == "compare":
            return compare.compare(args.prepared, args.reference, args.actual, args.out)
        return compare.verify(args.report, args.prepared, args.reference, args.actual)

    from . import contracts

    if args.command == "validate":
        return contracts.validate_contract(args.contract), 0
    if args.command == "prepare":
        return contracts.prepare(args.contract, args.cases, args.out), 0
    return contracts.import_penflow_v2(args.source, args.out), 0


def main() -> int:
    args = _parser().parse_args()
    if args.command == "claude-code" and args.action == "dispatch":
        from .claude_code import dispatch

        return dispatch(args.project, args.config, args.digest)
    if args.command == "claude-code" and args.action == "dispatch-global":
        from .claude_code import dispatch_global

        return dispatch_global(args.project, args.registry_home)
    try:
        payload, status = _run(args)
    except ValidationError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (ValueError, OSError) as error:
        message = error.strerror if isinstance(error, OSError) and error.strerror else str(error)
        print(f"Invalid or unavailable input: {message}", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 - command boundary reserves exit 3
        print(f"Internal error: {type(error).__name__}", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        status_label = {0: "OK", 1: "Different", 2: "Incomplete"}[status]
        print(f"{args.command} · {status_label}")
        if getattr(args, "out", None):
            print(args.out)
        if args.command == "claude-code":
            print(payload["settings"])
    return status


if __name__ == "__main__":
    raise SystemExit(main())
