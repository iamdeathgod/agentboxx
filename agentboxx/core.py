"""Shared AgentBoxx workflow functions used by both the CLI and desktop GUI."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence
import time

from .agents import (
    ensure_agent_home,
    format_security_warning,
    get_agent_spec,
    is_agent_installed,
    AgentError,
)
from .changes import apply_changes, format_diff, undo_changes
from .limits import (
    ResourceLimits,
    format_bytes_human,
    format_limit_hit_hint,
    format_network_warning,
    parse_cpu_quota,
    parse_cpu_seconds,
    parse_memory_limit,
    resolve_limit_plan,
)
from .sandbox import (
    preflight_bwrap,
    resolve_bwrap,
    run_in_sandbox,
    run_in_sandbox_captured,
    validate_allow_env,
)
from .session import (
    STATUS_APPLIED,
    STATUS_OPEN,
    STATUS_UNDONE,
    Session,
    create_session,
    format_session_log,
    load_session,
)


@dataclass(frozen=True)
class RunResult:
    session: Session | None
    exit_code: int
    warnings: list[str] = field(default_factory=list)
    output: str = ""
    limit_hit: str | None = None
    removed: bool = False


@dataclass(frozen=True)
class DiffResult:
    session: Session
    text: str


@dataclass(frozen=True)
class ApplyResult:
    session: Session
    manifest: dict[str, Any]


@dataclass(frozen=True)
class UndoResult:
    session: Session
    restored_paths: list[str]


def build_limits(
    *,
    memory: str | None = None,
    cpu_seconds: int | str | None = None,
    cpu_quota: str | None = None,
) -> ResourceLimits:
    return ResourceLimits(
        memory_bytes=parse_memory_limit(memory or None),
        cpu_seconds=parse_cpu_seconds(cpu_seconds if cpu_seconds not in (None, "") else None),
        cpu_quota_percent=parse_cpu_quota(cpu_quota or None),
    )


def run_session(
    folder: str | Path,
    command: Sequence[str],
    *,
    network: str = "off",
    memory: str | None = None,
    cpu_seconds: int | str | None = None,
    cpu_quota: str | None = None,
    allow_env: Sequence[str] = (),
    rm: bool = False,
    bwrap_path: str | None = None,
    capture_output: bool = False,
    on_warning: Callable[[str], None] | None = None,
    on_session_created: Callable[[Session], None] | None = None,
    data_root: Path | None = None,
) -> RunResult:
    """Run a command inside bubblewrap on a copy of folder."""
    allowed_env = validate_allow_env(allow_env)
    limits = build_limits(memory=memory, cpu_seconds=cpu_seconds, cpu_quota=cpu_quota)
    limit_plan = resolve_limit_plan(limits)
    bwrap_bin = resolve_bwrap(bwrap_path)
    preflight_bwrap(bwrap_bin)

    share_net = network == "on"
    warnings: list[str] = []
    net_warning = format_network_warning(network_on=share_net, is_agent=False)
    if net_warning:
        warnings.append(net_warning)
        if on_warning:
            on_warning(net_warning)

    session: Session | None = None
    try:
        session = create_session(folder, data_root=data_root)
        if on_session_created:
            on_session_created(session)

        session.log_event(
            "run_started",
            command=list(command),
            network=network,
            allow_env=allowed_env,
            memory_limit=format_bytes_human(limits.memory_bytes),
            memory_bytes=limits.memory_bytes,
            cpu_seconds=limits.cpu_seconds,
            cpu_quota_percent=limits.cpu_quota_percent,
            **limit_plan.to_log_dict(),
        )
        started = time.monotonic()
        output = ""
        if capture_output:
            exit_code, output = run_in_sandbox_captured(
                session,
                command,
                allow_env=allowed_env,
                bwrap_path=bwrap_bin,
                share_net=share_net,
                limits=limits,
                limit_plan=limit_plan,
            )
        else:
            exit_code = run_in_sandbox(
                session,
                command,
                allow_env=allowed_env,
                bwrap_path=bwrap_bin,
                share_net=share_net,
                limits=limits,
                limit_plan=limit_plan,
            )
        duration = round(time.monotonic() - started, 3)
        limit_hit = format_limit_hit_hint(exit_code)
        session.log_event(
            "run_finished",
            exit_code=exit_code,
            duration_seconds=duration,
            limit_hit=limit_hit,
        )
        return RunResult(
            session=None if rm else session,
            exit_code=exit_code,
            warnings=warnings,
            output=output,
            limit_hit=limit_hit,
            removed=rm,
        )
    finally:
        if session is not None and rm:
            session.cleanup()


def launch_agent_session(
    agent_name: str,
    folder: str | Path,
    extra_agent_args: Sequence[str] = (),
    *,
    network: str = "on",
    memory: str | None = None,
    cpu_seconds: int | str | None = None,
    cpu_quota: str | None = None,
    allow_env: Sequence[str] = (),
    rm: bool = False,
    bwrap_path: str | None = None,
    capture_output: bool = False,
    on_warning: Callable[[str], None] | None = None,
    data_root: Path | None = None,
) -> RunResult:
    """Launch an installed agent inside bubblewrap on a copy of folder."""
    spec = get_agent_spec(agent_name)
    allowed_env = validate_allow_env(allow_env)
    limits = build_limits(memory=memory, cpu_seconds=cpu_seconds, cpu_quota=cpu_quota)
    limit_plan = resolve_limit_plan(limits)
    bwrap_bin = resolve_bwrap(bwrap_path)
    preflight_bwrap(bwrap_bin)

    if not is_agent_installed(spec.name, data_root=data_root):
        raise AgentError(
            f"{spec.display_name} is not installed yet. "
            f"Install it first with: agentboxx install {spec.name}"
        )

    share_net = network == "on"
    agent_home = ensure_agent_home(spec.name, data_root=data_root)
    warnings: list[str] = [format_security_warning(spec, agent_home, action="launch")]
    net_warning = format_network_warning(network_on=share_net, is_agent=True)
    if net_warning:
        warnings.append(net_warning)
    if on_warning:
        for msg in warnings:
            on_warning(msg)

    session: Session | None = None
    try:
        session = create_session(folder, data_root=data_root)
        session.remove_home()
        session.log_event(
            "launch_started",
            agent=spec.name,
            args=list(extra_agent_args),
            network=network,
            allow_env=allowed_env,
            memory_limit=format_bytes_human(limits.memory_bytes),
            memory_bytes=limits.memory_bytes,
            cpu_seconds=limits.cpu_seconds,
            cpu_quota_percent=limits.cpu_quota_percent,
            **limit_plan.to_log_dict(),
        )
        started = time.monotonic()
        output = ""
        if capture_output:
            exit_code, output = run_in_sandbox_captured(
                session,
                [spec.sandbox_binary, *extra_agent_args],
                allow_env=allowed_env,
                bwrap_path=bwrap_bin,
                share_net=share_net,
                home_dir_override=agent_home,
                extra_env=dict(spec.extra_env),
                include_agent_bin=True,
                limits=limits,
                limit_plan=limit_plan,
            )
        else:
            exit_code = run_in_sandbox(
                session,
                [spec.sandbox_binary, *extra_agent_args],
                allow_env=allowed_env,
                bwrap_path=bwrap_bin,
                share_net=share_net,
                home_dir_override=agent_home,
                extra_env=dict(spec.extra_env),
                include_agent_bin=True,
                limits=limits,
                limit_plan=limit_plan,
            )
        duration = round(time.monotonic() - started, 3)
        limit_hit = format_limit_hit_hint(exit_code)
        session.log_event(
            "launch_finished",
            exit_code=exit_code,
            duration_seconds=duration,
            limit_hit=limit_hit,
        )
        return RunResult(
            session=None if rm else session,
            exit_code=exit_code,
            warnings=warnings,
            output=output,
            limit_hit=limit_hit,
            removed=rm,
        )
    finally:
        if session is not None and rm:
            session.cleanup()


def diff_session(
    session_id: str | None = None,
    *,
    data_root: Path | None = None,
) -> DiffResult:
    session = load_session(session_id, status=STATUS_OPEN, data_root=data_root)
    text = format_diff(session.base_snapshot or {}, session.work_dir, session.source_dir)
    session.log_event("diff_viewed")
    return DiffResult(session=session, text=text)


def apply_session(
    session_id: str | None = None,
    *,
    force: bool = False,
    data_root: Path | None = None,
) -> ApplyResult:
    session = load_session(session_id, status=STATUS_OPEN, data_root=data_root)
    manifest = apply_changes(
        session.base_snapshot or {},
        session.work_dir,
        session.source_dir,
        session.root_dir,
        force=force,
    )
    session.status = STATUS_APPLIED
    session.save_manifest()
    session.remove_home()
    session.remove_work()
    session.log_event(
        "applied",
        changed_count=len(manifest["entries"]),
        git_skipped_count=len(manifest["git_skipped"]),
        force=force,
    )
    return ApplyResult(session=session, manifest=manifest)


def discard_session(
    session_id: str | None = None,
    *,
    data_root: Path | None = None,
) -> str:
    session = load_session(session_id, status=STATUS_OPEN, data_root=data_root)
    sid = session.session_id
    session.cleanup()
    return sid


def undo_session(
    session_id: str | None = None,
    *,
    force: bool = False,
    data_root: Path | None = None,
) -> UndoResult:
    session = load_session(session_id, status=STATUS_APPLIED, data_root=data_root)
    restored = undo_changes(session.source_dir, session.root_dir, force=force)
    session.status = STATUS_UNDONE
    session.save_manifest()
    session.remove_backup()
    session.log_event(
        "undone",
        restored_count=len(restored),
        force=force,
    )
    return UndoResult(session=session, restored_paths=restored)


def read_session_log(
    session_id: str | None = None,
    *,
    as_json: bool = False,
    data_root: Path | None = None,
) -> tuple[Session, str]:
    session = load_session(session_id, status=None, data_root=data_root)
    return session, format_session_log(session.read_events(), as_json=as_json)
