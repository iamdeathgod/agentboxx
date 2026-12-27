"""Bubblewrap sandbox builder, fail-closed preflight, and command runner."""

from pathlib import Path
from typing import Mapping, Sequence
import os
import re
import shutil
import subprocess

from .limits import (
    LimitPlan,
    ResourceLimits,
    make_rlimit_preexec,
    resolve_limit_plan,
    wrap_with_systemd_scope,
)
from .session import Session

SANDBOX_WORKSPACE = "/workspace"
SANDBOX_HOME = "/home/agent"
DEFAULT_PATH = "/usr/bin:/bin"
AGENT_PATH = "/home/agent/.local/bin:/usr/bin:/bin"
DEFAULT_LANG = "C.UTF-8"
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
BLOCKED_ALLOW_ENV = frozenset({"HOME"})

# Minimal read-only system entries mounted when present on the host.
SYSTEM_ROOT_ENTRIES = ("/bin", "/sbin", "/lib", "/lib64")
MINIMAL_ETC_ENTRIES = (
    "/etc/ld.so.cache",
    "/etc/nsswitch.conf",
    "/etc/alternatives",
    "/etc/ssl/certs",
    "/etc/localtime",
)
NETWORK_ETC_ENTRIES = (
    "/etc/resolv.conf",
    "/etc/hosts",
)


class SandboxError(RuntimeError):
    """Raised when bubblewrap is missing, blocked, or fails to start."""


def _read_sysctl(path: str) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def diagnose_userns_failure(stderr: str) -> str:
    """Build a plain-language hint for common bubblewrap startup failures."""
    hints: list[str] = []
    lower = stderr.lower()

    apparmor_restrict = _read_sysctl(
        "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
    )
    unprivileged_clone = _read_sysctl("/proc/sys/kernel/unprivileged_userns_clone")
    max_userns = _read_sysctl("/proc/sys/user/max_user_namespaces")

    if apparmor_restrict == "1" or "apparmor" in lower or "setting up uid map" in lower:
        hints.append(
            "Ubuntu's AppArmor restriction on unprivileged user namespaces may be "
            "blocking bubblewrap. Install/enable the bubblewrap AppArmor profile "
            "(for example bwrap-userns-restrict) instead of making bwrap setuid root."
        )
    if unprivileged_clone == "0":
        hints.append(
            "kernel.unprivileged_userns_clone is 0 on this system; unprivileged "
            "bubblewrap requires it to be 1."
        )
    if max_userns == "0":
        hints.append(
            "user.max_user_namespaces is 0; unprivileged bubblewrap cannot create "
            "a sandbox."
        )
    if not hints:
        hints.append(
            "Check that bubblewrap (bwrap) works and that unprivileged user "
            "namespaces are enabled on your Linux kernel."
        )
    return " ".join(hints)


def resolve_bwrap(bwrap_path: str | None = None) -> str:
    """Return a usable bwrap executable path or fail closed with SandboxError."""
    if bwrap_path is not None:
        candidate = Path(bwrap_path)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise SandboxError(
                f"Specified bubblewrap binary is not executable: {bwrap_path}. "
                "AgentBoxx refuses to run commands unprotected."
            )
        return str(candidate)

    found = shutil.which("bwrap")
    if not found:
        raise SandboxError(
            "bubblewrap (bwrap) was not found. On Ubuntu/Debian install it with: "
            "sudo apt install bubblewrap. "
            "AgentBoxx refuses to run commands unprotected."
        )
    return found


def validate_allow_env(allow_env: Sequence[str]) -> list[str]:
    """Validate environment variable names explicitly allowed into the box."""
    validated: list[str] = []
    seen: set[str] = set()
    for name in allow_env:
        if not ENV_NAME_RE.match(name):
            raise SandboxError(f"Invalid environment variable name: {name!r}")
        if name in BLOCKED_ALLOW_ENV:
            raise SandboxError(
                f"Environment variable {name!r} cannot be overridden; "
                f"AgentBoxx keeps {name}={SANDBOX_HOME}."
            )
        if name not in seen:
            seen.add(name)
            validated.append(name)
    return validated


def _append_host_path_ro(args: list[str], path: str) -> None:
    """Mount a host path read-only, or recreate it as a symlink if it is one."""
    if os.path.islink(path):
        target = os.readlink(path)
        args.extend(["--symlink", target, path])
    elif os.path.exists(path):
        args.extend(["--ro-bind", path, path])


def _append_resolved_file_ro(args: list[str], path: str) -> None:
    """Bind the resolved target of a host file read-only at path.

    Handles systemd-resolved symlinks such as /etc/resolv.conf -> /run/...
    without exposing the rest of /run inside the sandbox.
    """
    if not os.path.exists(path):
        return
    resolved = os.path.realpath(path)
    if os.path.isfile(resolved):
        args.extend(["--ro-bind", resolved, path])


def _system_mount_args(include_etc: bool = True, share_net: bool = False) -> list[str]:
    args: list[str] = ["--ro-bind", "/usr", "/usr"]
    for entry in SYSTEM_ROOT_ENTRIES:
        _append_host_path_ro(args, entry)
    if include_etc:
        for entry in MINIMAL_ETC_ENTRIES:
            _append_host_path_ro(args, entry)
        if share_net:
            for entry in NETWORK_ETC_ENTRIES:
                _append_resolved_file_ro(args, entry)
    return args


def preflight_bwrap(bwrap_bin: str) -> None:
    """Verify bubblewrap can start a minimal isolated sandbox before running anything."""
    probe_cmd = [
        bwrap_bin,
        *_system_mount_args(include_etc=False, share_net=False),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--",
        "/usr/bin/true" if os.path.exists("/usr/bin/true") else "/bin/true",
    ]
    try:
        res = subprocess.run(
            probe_cmd,
            env={},
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise SandboxError(
            f"bubblewrap binary disappeared ({bwrap_bin}). "
            "AgentBoxx refuses to run commands unprotected."
        ) from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxError(
            f"Failed to run bubblewrap preflight ({exc}). "
            "AgentBoxx refuses to run commands unprotected."
        ) from exc

    if res.returncode != 0:
        detail = res.stderr.strip() or f"exit code {res.returncode}"
        hint = diagnose_userns_failure(detail)
        raise SandboxError(
            f"bubblewrap sandbox failed to start: {detail}\n"
            f"Hint: {hint}\n"
            "AgentBoxx refuses to run commands unprotected."
        )


def build_sandbox_env(
    allow_env: Sequence[str] = (),
    host_env: Mapping[str, str] | None = None,
    *,
    extra_env: Mapping[str, str] | None = None,
    include_agent_bin: bool = False,
) -> dict[str, str]:
    """Return the exact allowlisted environment dict for bwrap and its child."""
    env_map = os.environ if host_env is None else host_env
    allowed = validate_allow_env(allow_env)

    sandbox_env: dict[str, str] = {
        "PATH": AGENT_PATH if include_agent_bin else DEFAULT_PATH,
        "HOME": SANDBOX_HOME,
        "TMPDIR": "/tmp",
        "LANG": DEFAULT_LANG,
    }
    if "TERM" in env_map and "TERM" not in allowed:
        sandbox_env["TERM"] = env_map["TERM"]
    if extra_env:
        for name, value in extra_env.items():
            validate_allow_env([name])
            sandbox_env[name] = value
    for name in allowed:
        if name in env_map:
            sandbox_env[name] = env_map[name]
    return sandbox_env


def build_bwrap_command(
    bwrap_bin: str,
    session: Session | None,
    command: Sequence[str],
    allow_env: Sequence[str] = (),
    host_env: Mapping[str, str] | None = None,
    *,
    share_net: bool = False,
    home_dir_override: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    include_agent_bin: bool = False,
) -> list[str]:
    """Construct the full bubblewrap command line for a sandboxed run."""
    if not command:
        raise SandboxError("No command provided to run inside the sandbox.")

    if home_dir_override is not None:
        home_mount = home_dir_override
    elif session is not None:
        home_mount = session.home_dir
    else:
        raise SandboxError("Sandbox requires either a session or a home directory.")

    sandbox_env = build_sandbox_env(
        allow_env=allow_env,
        host_env=host_env,
        extra_env=extra_env,
        include_agent_bin=include_agent_bin,
    )

    cmd: list[str] = [
        bwrap_bin,
        *_system_mount_args(include_etc=True, share_net=share_net),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(home_mount),
        SANDBOX_HOME,
    ]

    if session is not None:
        cmd.extend(
            [
                "--bind",
                str(session.work_dir),
                SANDBOX_WORKSPACE,
                "--chdir",
                SANDBOX_WORKSPACE,
            ]
        )
    else:
        cmd.extend(["--chdir", SANDBOX_HOME])

    cmd.append("--unshare-all")
    if share_net:
        cmd.append("--share-net")

    cmd.extend(
        [
            "--die-with-parent",
            "--new-session",
            "--clearenv",
        ]
    )

    for name, value in sandbox_env.items():
        cmd.extend(["--setenv", name, value])

    cmd.append("--")
    cmd.extend(command)
    return cmd


def _prepare_bwrap_invocation(
    session: Session | None,
    command: Sequence[str],
    *,
    allow_env: Sequence[str] = (),
    bwrap_path: str | None = None,
    host_env: Mapping[str, str] | None = None,
    share_net: bool = False,
    home_dir_override: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    include_agent_bin: bool = False,
    limits: ResourceLimits | None = None,
    limit_plan: LimitPlan | None = None,
) -> tuple[list[str], dict[str, str], object]:
    bwrap_bin = resolve_bwrap(bwrap_path)
    preflight_bwrap(bwrap_bin)
    active_limits = ResourceLimits() if limits is None else limits
    active_plan = resolve_limit_plan(active_limits) if limit_plan is None else limit_plan

    sandbox_env = build_sandbox_env(
        allow_env=allow_env,
        host_env=host_env,
        extra_env=extra_env,
        include_agent_bin=include_agent_bin,
    )
    cmd = build_bwrap_command(
        bwrap_bin,
        session,
        command,
        allow_env=allow_env,
        host_env=host_env,
        share_net=share_net,
        home_dir_override=home_dir_override,
        extra_env=extra_env,
        include_agent_bin=include_agent_bin,
    )
    cmd = wrap_with_systemd_scope(cmd, active_limits, active_plan, sandbox_env=sandbox_env)
    preexec_fn = make_rlimit_preexec(active_limits, active_plan)
    if active_plan.use_systemd_scope:
        # systemd-run --user needs XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS;
        # `env -i` inside wrap_with_systemd_scope strips them before bwrap runs.
        proc_env = os.environ.copy() if host_env is None else dict(host_env)
    else:
        proc_env = sandbox_env
    return cmd, proc_env, preexec_fn


def run_in_sandbox(
    session: Session | None,
    command: Sequence[str],
    *,
    allow_env: Sequence[str] = (),
    bwrap_path: str | None = None,
    host_env: Mapping[str, str] | None = None,
    share_net: bool = False,
    home_dir_override: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    include_agent_bin: bool = False,
    limits: ResourceLimits | None = None,
    limit_plan: LimitPlan | None = None,
) -> int:
    """Run command inside bubblewrap inheriting stdio (for interactive CLI).

    Defaults to offline (--unshare-all). Fails closed with SandboxError if
    bwrap is unavailable or cannot start, and with LimitError if a requested
    resource limit cannot be enforced.
    """
    cmd, sandbox_env, preexec_fn = _prepare_bwrap_invocation(
        session,
        command,
        allow_env=allow_env,
        bwrap_path=bwrap_path,
        host_env=host_env,
        share_net=share_net,
        home_dir_override=home_dir_override,
        extra_env=extra_env,
        include_agent_bin=include_agent_bin,
        limits=limits,
        limit_plan=limit_plan,
    )
    try:
        # Pass the cleared env to bwrap itself so PID 1's /proc/1/environ
        # inside the sandbox cannot leak unapproved host secrets.
        completed = subprocess.run(cmd, env=sandbox_env, preexec_fn=preexec_fn)
    except OSError as exc:
        raise SandboxError(
            f"Failed to launch bubblewrap ({exc}). "
            "AgentBoxx refuses to run commands unprotected."
        ) from exc
    return completed.returncode


def run_in_sandbox_captured(
    session: Session | None,
    command: Sequence[str],
    *,
    allow_env: Sequence[str] = (),
    bwrap_path: str | None = None,
    host_env: Mapping[str, str] | None = None,
    share_net: bool = False,
    home_dir_override: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    include_agent_bin: bool = False,
    limits: ResourceLimits | None = None,
    limit_plan: LimitPlan | None = None,
) -> tuple[int, str]:
    """Run command inside bubblewrap and capture combined stdout/stderr (for GUI)."""
    cmd, sandbox_env, preexec_fn = _prepare_bwrap_invocation(
        session,
        command,
        allow_env=allow_env,
        bwrap_path=bwrap_path,
        host_env=host_env,
        share_net=share_net,
        home_dir_override=home_dir_override,
        extra_env=extra_env,
        include_agent_bin=include_agent_bin,
        limits=limits,
        limit_plan=limit_plan,
    )
    try:
        completed = subprocess.run(
            cmd,
            env=sandbox_env,
            preexec_fn=preexec_fn,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    except OSError as exc:
        raise SandboxError(
            f"Failed to launch bubblewrap ({exc}). "
            "AgentBoxx refuses to run commands unprotected."
        ) from exc
    return completed.returncode, completed.stdout or ""
