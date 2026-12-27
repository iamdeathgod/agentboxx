"""Command-line interface for AgentBoxx (Phases 1-5)."""

from typing import Sequence
import argparse
import sys

from . import __version__
from .agents import (
    AGENT_REGISTRY,
    AgentError,
    build_install_command,
    ensure_agent_home,
    format_agents_table,
    format_security_warning,
    get_agent_spec,
    is_agent_installed,
)
from .changes import ChangeError
from .core import (
    apply_session,
    diff_session,
    discard_session,
    launch_agent_session,
    read_session_log,
    run_session,
    undo_session,
)
from .limits import LimitError
from .sandbox import SandboxError, preflight_bwrap, resolve_bwrap, run_in_sandbox
from .session import Session, SessionError


def _split_argv(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    args = list(argv)
    if "--" in args:
        idx = args.index("--")
        return args[:idx], args[idx + 1 :]
    return args, []


def _add_limit_args(parser: argparse.ArgumentParser, *, default_network: str) -> None:
    parser.add_argument(
        "--network",
        choices=("on", "off"),
        default=default_network,
        help=f"Turn network access on or off inside the sandbox (default: {default_network}).",
    )
    parser.add_argument(
        "--memory",
        default=None,
        metavar="SIZE",
        help="Memory limit such as 64M, 512M, or 2G (cgroup v2 when available, else RLIMIT_AS).",
    )
    parser.add_argument(
        "--cpu-seconds",
        default=None,
        metavar="N",
        help="CPU time limit in seconds (enforced via RLIMIT_CPU).",
    )
    parser.add_argument(
        "--cpu-quota",
        default=None,
        metavar="PERCENT",
        help="CPU quota such as 50%% (requires active systemd --user / cgroup v2).",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentboxx",
        description="Run commands and AI coding agents inside a bubblewrap sandbox.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="Run a command on a copy of a project folder inside the sandbox.",
        usage=(
            "agentboxx run <folder> [--network on|off] [--memory SIZE] "
            "[--cpu-seconds N] [--cpu-quota PCT] [--allow-env VAR ...] [--rm] "
            "[--bwrap PATH] -- <command...>"
        ),
    )
    run_parser.add_argument("folder", help="Project folder to copy into the sandbox.")
    run_parser.add_argument(
        "--allow-env",
        action="append",
        default=[],
        metavar="VAR",
        help="Allow an environment variable from the host into the sandbox (repeatable).",
    )
    run_parser.add_argument(
        "--rm",
        action="store_true",
        help="Delete the session immediately when the command exits.",
    )
    run_parser.add_argument(
        "--keep-session",
        action="store_true",
        help="Keep the session after exit (default).",
    )
    run_parser.add_argument(
        "--bwrap",
        default=None,
        metavar="PATH",
        help="Path to the bubblewrap (bwrap) binary.",
    )
    _add_limit_args(run_parser, default_network="off")

    diff_parser = subparsers.add_parser(
        "diff",
        help="Show changes made in a session compared to the original snapshot.",
    )
    diff_parser.add_argument(
        "session_id",
        nargs="?",
        default=None,
        help="Session ID (defaults to the latest open session).",
    )

    apply_parser = subparsers.add_parser(
        "apply",
        help="Back up affected files and apply session changes to the original folder.",
    )
    apply_parser.add_argument(
        "session_id",
        nargs="?",
        default=None,
        help="Session ID (defaults to the latest open session).",
    )
    apply_parser.add_argument(
        "--force",
        action="store_true",
        help="Apply even if the original project changed during the session.",
    )

    discard_parser = subparsers.add_parser(
        "discard",
        help="Delete an open session without modifying the original folder.",
    )
    discard_parser.add_argument(
        "session_id",
        nargs="?",
        default=None,
        help="Session ID (defaults to the latest open session).",
    )

    undo_parser = subparsers.add_parser(
        "undo",
        help="Restore the original folder from a session's pre-apply backup.",
    )
    undo_parser.add_argument(
        "session_id",
        nargs="?",
        default=None,
        help="Session ID (defaults to the latest applied session).",
    )
    undo_parser.add_argument(
        "--force",
        action="store_true",
        help="Undo even if applied files were edited afterwards.",
    )

    log_parser = subparsers.add_parser(
        "log",
        help="Show the recorded event log for a session.",
    )
    log_parser.add_argument(
        "session_id",
        nargs="?",
        default=None,
        help="Session ID (defaults to the latest session of any status).",
    )
    log_parser.add_argument(
        "--json",
        action="store_true",
        help="Print raw JSON Lines instead of formatted text.",
    )

    subparsers.add_parser(
        "agents",
        help="List supported AI coding agents, official installers, and status.",
    )

    install_parser = subparsers.add_parser(
        "install",
        help="Install a supported agent using its official installer inside bubblewrap.",
    )
    install_parser.add_argument(
        "agent",
        choices=sorted(AGENT_REGISTRY),
        help="Agent to install (claude or agy).",
    )
    install_parser.add_argument(
        "--bwrap",
        default=None,
        metavar="PATH",
        help="Path to the bubblewrap (bwrap) binary.",
    )

    login_parser = subparsers.add_parser(
        "login",
        help="Sign in to an installed agent inside bubblewrap (no project mounted).",
    )
    login_parser.add_argument(
        "agent",
        choices=sorted(AGENT_REGISTRY),
        help="Agent to sign in to (claude or agy).",
    )
    login_parser.add_argument(
        "--bwrap",
        default=None,
        metavar="PATH",
        help="Path to the bubblewrap (bwrap) binary.",
    )

    launch_parser = subparsers.add_parser(
        "launch",
        help="Launch an installed agent on a copy of a project folder inside bubblewrap.",
        usage=(
            "agentboxx launch <agent> <folder> [--network on|off] [--memory SIZE] "
            "[--cpu-seconds N] [--cpu-quota PCT] [--allow-env VAR ...] [--rm] "
            "[--bwrap PATH] -- [agent-args...]"
        ),
    )
    launch_parser.add_argument(
        "agent",
        choices=sorted(AGENT_REGISTRY),
        help="Agent to launch (claude or agy).",
    )
    launch_parser.add_argument("folder", help="Project folder to copy into the sandbox.")
    launch_parser.add_argument(
        "--allow-env",
        action="append",
        default=[],
        metavar="VAR",
        help="Allow an environment variable from the host into the sandbox (repeatable).",
    )
    launch_parser.add_argument(
        "--rm",
        action="store_true",
        help="Delete the session immediately when the agent exits.",
    )
    launch_parser.add_argument(
        "--bwrap",
        default=None,
        metavar="PATH",
        help="Path to the bubblewrap (bwrap) binary.",
    )
    _add_limit_args(launch_parser, default_network="on")

    subparsers.add_parser(
        "gui",
        help="Open the lightweight AgentBoxx desktop window.",
    )

    return parser


def _print_stderr(msg: str) -> None:
    print(msg, file=sys.stderr)


def _cmd_run(args: argparse.Namespace, command: list[str]) -> int:
    if args.rm and args.keep_session:
        _print_stderr("agentboxx error: cannot combine --rm and --keep-session.")
        return 2

    if not command:
        _print_stderr(
            "agentboxx error: missing command after '--'. "
            "Example: agentboxx run ./my-project -- ls -la"
        )
        return 2

    def _on_created(session: Session) -> None:
        if args.keep_session:
            _print_stderr(f"agentboxx: session {session.session_id} copy at {session.work_dir}")

    try:
        result = run_session(
            args.folder,
            command,
            network=args.network,
            memory=args.memory,
            cpu_seconds=args.cpu_seconds,
            cpu_quota=args.cpu_quota,
            allow_env=args.allow_env,
            rm=args.rm,
            bwrap_path=args.bwrap,
            capture_output=False,
            on_warning=_print_stderr,
            on_session_created=_on_created,
        )
    except (LimitError, SandboxError, SessionError) as exc:
        _print_stderr(f"agentboxx error: {exc}")
        return 1

    if result.limit_hit:
        _print_stderr(f"agentboxx: {result.limit_hit}")
    if result.session is not None:
        _print_stderr(
            f"agentboxx: session {result.session.session_id} saved "
            f"(review with: agentboxx diff {result.session.session_id})"
        )
    return result.exit_code


def _cmd_diff(args: argparse.Namespace) -> int:
    result = diff_session(args.session_id)
    print(f"Session: {result.session.session_id} ({result.session.source_dir})")
    print(result.text)
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    result = apply_session(args.session_id, force=args.force)
    manifest = result.manifest
    sid = result.session.session_id
    count = len(manifest["entries"])
    print(f"Applied {count} change(s) from session {sid} to {result.session.source_dir}.")
    if manifest["git_skipped"]:
        print(
            "Skipped .git change(s) (never auto-applied): "
            + ", ".join(manifest["git_skipped"])
        )
    if manifest["conflicts_overridden"]:
        print(
            "WARNING: Overrode original conflict(s): "
            + ", ".join(manifest["conflicts_overridden"])
        )
    print(f"Undo anytime with: agentboxx undo {sid}")
    return 0


def _cmd_discard(args: argparse.Namespace) -> int:
    sid = discard_session(args.session_id)
    print(f"Discarded session {sid}. Original folder was not touched.")
    return 0


def _cmd_undo(args: argparse.Namespace) -> int:
    result = undo_session(args.session_id, force=args.force)
    print(
        f"Undid session {result.session.session_id}; restored {len(result.restored_paths)} "
        f"path(s) in {result.session.source_dir}."
    )
    return 0


def _cmd_log(args: argparse.Namespace) -> int:
    _, text = read_session_log(args.session_id, as_json=args.json)
    print(text)
    return 0


def _cmd_agents() -> int:
    print(format_agents_table())
    return 0


def _cmd_install(args: argparse.Namespace) -> int:
    spec = get_agent_spec(args.agent)
    bwrap_bin = resolve_bwrap(args.bwrap)
    preflight_bwrap(bwrap_bin)

    agent_home = ensure_agent_home(spec.name)
    _print_stderr(format_security_warning(spec, agent_home, action="install"))
    _print_stderr(
        f"agentboxx: installing {spec.display_name} from official installer "
        f"{spec.installer_url} (docs: {spec.docs_url})"
    )
    install_cmd = build_install_command(spec)
    rc = run_in_sandbox(
        None,
        install_cmd,
        bwrap_path=bwrap_bin,
        share_net=True,
        home_dir_override=agent_home,
        extra_env=dict(spec.extra_env),
        include_agent_bin=True,
    )
    if rc == 0:
        _print_stderr(
            f"agentboxx: {spec.display_name} installed. "
            f"Next step: agentboxx login {spec.name}"
        )
    return rc


def _cmd_login(args: argparse.Namespace) -> int:
    spec = get_agent_spec(args.agent)
    bwrap_bin = resolve_bwrap(args.bwrap)
    preflight_bwrap(bwrap_bin)

    if not is_agent_installed(spec.name):
        raise AgentError(
            f"{spec.display_name} is not installed yet. "
            f"Install it first with: agentboxx install {spec.name}"
        )

    agent_home = ensure_agent_home(spec.name)
    _print_stderr(format_security_warning(spec, agent_home, action="login"))
    return run_in_sandbox(
        None,
        [spec.sandbox_binary, *spec.login_args],
        bwrap_path=bwrap_bin,
        share_net=True,
        home_dir_override=agent_home,
        extra_env=dict(spec.extra_env),
        include_agent_bin=True,
    )


def _cmd_launch(args: argparse.Namespace, extra_agent_args: list[str]) -> int:
    result = launch_agent_session(
        args.agent,
        args.folder,
        extra_agent_args,
        network=args.network,
        memory=args.memory,
        cpu_seconds=args.cpu_seconds,
        cpu_quota=args.cpu_quota,
        allow_env=args.allow_env,
        rm=args.rm,
        bwrap_path=args.bwrap,
        capture_output=False,
        on_warning=_print_stderr,
    )
    if result.limit_hit:
        _print_stderr(f"agentboxx: {result.limit_hit}")
    if result.session is not None:
        _print_stderr(
            f"agentboxx: session {result.session.session_id} saved "
            f"(review with: agentboxx diff {result.session.session_id})"
        )
    return result.exit_code


def _cmd_gui() -> int:
    from .gui import main as gui_main

    return gui_main()


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cli_args, tail = _split_argv(raw_argv)

    parser = _build_parser()
    args = parser.parse_args(cli_args)

    if args.subcommand == "run":
        return _cmd_run(args, tail)

    try:
        if args.subcommand == "diff":
            return _cmd_diff(args)
        if args.subcommand == "apply":
            return _cmd_apply(args)
        if args.subcommand == "discard":
            return _cmd_discard(args)
        if args.subcommand == "undo":
            return _cmd_undo(args)
        if args.subcommand == "log":
            return _cmd_log(args)
        if args.subcommand == "agents":
            return _cmd_agents()
        if args.subcommand == "install":
            return _cmd_install(args)
        if args.subcommand == "login":
            return _cmd_login(args)
        if args.subcommand == "launch":
            return _cmd_launch(args, tail)
        if args.subcommand == "gui":
            return _cmd_gui()
    except (AgentError, ChangeError, LimitError, SandboxError, SessionError) as exc:
        _print_stderr(f"agentboxx error: {exc}")
        return 1

    parser.error(f"Unknown subcommand: {args.subcommand}")
    return 2
