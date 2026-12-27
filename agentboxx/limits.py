"""Resource limits (memory, CPU) and network warning helpers for AgentBoxx."""

from dataclasses import dataclass
from typing import Callable
import re
import resource
import shutil
import signal
import subprocess

MEMORY_RE = re.compile(r"^\s*(\d+)\s*([kKmMgG](?:[iI]?[bB])?)?\s*$")
QUOTA_RE = re.compile(r"^\s*(\d+)\s*%?\s*$")

_UNIT_MULTIPLIERS = {
    "": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
}


class LimitError(RuntimeError):
    """Raised when a requested resource limit is invalid or cannot be enforced."""


@dataclass(frozen=True)
class ResourceLimits:
    """User-requested resource limits for a sandbox run."""

    memory_bytes: int | None = None
    cpu_seconds: int | None = None
    cpu_quota_percent: int | None = None

    @property
    def is_empty(self) -> bool:
        return (
            self.memory_bytes is None
            and self.cpu_seconds is None
            and self.cpu_quota_percent is None
        )


@dataclass(frozen=True)
class LimitPlan:
    """Resolved enforcement plan for a ResourceLimits request."""

    use_systemd_scope: bool
    memory_backend: str | None
    cpu_seconds_backend: str | None
    cpu_quota_backend: str | None

    def to_log_dict(self) -> dict[str, str | None]:
        return {
            "memory_backend": self.memory_backend,
            "cpu_seconds_backend": self.cpu_seconds_backend,
            "cpu_quota_backend": self.cpu_quota_backend,
        }


def parse_memory_limit(raw: str | None) -> int | None:
    """Parse values such as '64M', '2G', '512K', or raw byte counts."""
    if raw is None:
        return None
    match = MEMORY_RE.match(raw)
    if not match:
        raise LimitError(
            f"Invalid memory limit {raw!r}. Examples: 64M, 512M, 2G, or bytes."
        )
    amount = int(match.group(1))
    unit = (match.group(2) or "").lower()
    if amount <= 0:
        raise LimitError(f"Memory limit must be greater than zero (got {raw!r}).")
    return amount * _UNIT_MULTIPLIERS[unit]


def parse_cpu_seconds(raw: int | str | None) -> int | None:
    """Parse a positive integer CPU time limit in seconds."""
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise LimitError(f"Invalid --cpu-seconds value: {raw!r}") from exc
    if value <= 0:
        raise LimitError(f"--cpu-seconds must be a positive integer (got {raw!r}).")
    return value


def parse_cpu_quota(raw: str | None) -> int | None:
    """Parse a positive CPU percentage quota such as '50%' or '100%'."""
    if raw is None:
        return None
    match = QUOTA_RE.match(raw)
    if not match:
        raise LimitError(
            f"Invalid --cpu-quota value {raw!r}. Example: 50% or 100%."
        )
    value = int(match.group(1))
    if value <= 0:
        raise LimitError(f"--cpu-quota must be greater than 0% (got {raw!r}).")
    return value


def format_bytes_human(num_bytes: int | None) -> str | None:
    if num_bytes is None:
        return None
    if num_bytes % (1024**3) == 0:
        return f"{num_bytes // (1024**3)} GiB"
    if num_bytes % (1024**2) == 0:
        return f"{num_bytes // (1024**2)} MiB"
    if num_bytes % 1024 == 0:
        return f"{num_bytes // 1024} KiB"
    return f"{num_bytes} B"


def systemd_user_available() -> bool:
    """Return True if systemd-run --user --scope can run in this session."""
    if shutil.which("systemd-run") is None:
        return False
    true_bin = shutil.which("true") or "/bin/true"
    try:
        res = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", true_bin],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def resolve_limit_plan(
    limits: ResourceLimits,
    *,
    has_systemd_user: bool | None = None,
) -> LimitPlan:
    """Choose how each requested limit will be enforced, or fail closed."""
    if limits.is_empty:
        return LimitPlan(
            use_systemd_scope=False,
            memory_backend=None,
            cpu_seconds_backend=None,
            cpu_quota_backend=None,
        )

    use_systemd = (
        systemd_user_available()
        if (has_systemd_user is None and (limits.memory_bytes is not None or limits.cpu_quota_percent is not None))
        else bool(has_systemd_user)
    )

    if limits.cpu_quota_percent is not None and not use_systemd:
        raise LimitError(
            "--cpu-quota requires an active 'systemd --user' session (cgroup v2), "
            "which is not available in this environment. "
            "AgentBoxx will not silently ignore a requested limit. "
            "Use --cpu-seconds N for a portable CPU time limit instead."
        )

    memory_backend: str | None = None
    if limits.memory_bytes is not None:
        memory_backend = "cgroup-v2" if use_systemd else "rlimit-as"

    cpu_seconds_backend = "rlimit-cpu" if limits.cpu_seconds is not None else None
    cpu_quota_backend = "cgroup-v2" if limits.cpu_quota_percent is not None else None

    return LimitPlan(
        use_systemd_scope=use_systemd and (
            memory_backend == "cgroup-v2" or cpu_quota_backend == "cgroup-v2"
        ),
        memory_backend=memory_backend,
        cpu_seconds_backend=cpu_seconds_backend,
        cpu_quota_backend=cpu_quota_backend,
    )


def wrap_with_systemd_scope(
    cmd: list[str],
    limits: ResourceLimits,
    plan: LimitPlan,
    sandbox_env: dict[str, str] | None = None,
) -> list[str]:
    """Wrap command in systemd-run --user --scope when cgroup v2 is selected.

    Uses `env -i` before bwrap so systemd-run can receive host D-Bus env vars
    while bwrap (PID 1 inside the sandbox) only inherits allowlisted variables.
    """
    if not plan.use_systemd_scope:
        return cmd
    wrapper = ["systemd-run", "--user", "--scope", "--quiet"]
    if plan.memory_backend == "cgroup-v2" and limits.memory_bytes is not None:
        wrapper.extend(
            [
                "-p",
                f"MemoryMax={limits.memory_bytes}",
                "-p",
                "MemorySwapMax=0",
            ]
        )
    if plan.cpu_quota_backend == "cgroup-v2" and limits.cpu_quota_percent is not None:
        wrapper.extend(["-p", f"CPUQuota={limits.cpu_quota_percent}%"])
    wrapper.append("--")
    if sandbox_env is not None:
        env_bin = shutil.which("env") or "/usr/bin/env"
        wrapper.extend([env_bin, "-i"])
        for name, value in sandbox_env.items():
            wrapper.append(f"{name}={value}")
    wrapper.extend(cmd)
    return wrapper


def _clamp_limit(kind: int, value: int) -> tuple[int, int]:
    _, hard = resource.getrlimit(kind)
    if hard != resource.RLIM_INFINITY and value > hard:
        return (hard, hard)
    return (value, value)


def _clamp_cpu_limit(value: int) -> tuple[int, int]:
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    soft = value if (hard == resource.RLIM_INFINITY or value <= hard) else hard
    target_hard = soft + 1
    if hard != resource.RLIM_INFINITY and target_hard > hard:
        target_hard = hard
    return (soft, target_hard)


def make_rlimit_preexec(
    limits: ResourceLimits,
    plan: LimitPlan,
) -> Callable[[], None] | None:
    """Return a subprocess preexec_fn applying configured POSIX rlimits."""
    rlimit_as = (
        limits.memory_bytes
        if plan.memory_backend == "rlimit-as" and limits.memory_bytes is not None
        else None
    )
    rlimit_cpu = (
        limits.cpu_seconds
        if plan.cpu_seconds_backend == "rlimit-cpu" and limits.cpu_seconds is not None
        else None
    )
    if rlimit_as is None and rlimit_cpu is None:
        return None

    def _apply() -> None:
        if rlimit_as is not None:
            resource.setrlimit(resource.RLIMIT_AS, _clamp_limit(resource.RLIMIT_AS, rlimit_as))
        if rlimit_cpu is not None:
            # Give a 1s gap between soft and hard so the kernel sends SIGXCPU
            # (identifying CPU exhaustion clearly) before escalating to SIGKILL.
            resource.setrlimit(resource.RLIMIT_CPU, _clamp_cpu_limit(rlimit_cpu))

    return _apply


def format_network_warning(*, network_on: bool, is_agent: bool) -> str | None:
    """Return plain-language warnings for network state."""
    if network_on:
        target = (
            "files in the working copy (and the agent's own login) can be sent out"
            if is_agent
            else "files in the working copy can be sent out"
        )
        return (
            "WARNING: Network is ON. Cloud agents need the network, and with it on, "
            f"{target}."
        )
    if is_agent:
        return (
            "Note: Network is OFF. Cloud agents need the network to reach their API, "
            "so sign-in or requests will likely fail while offline."
        )
    return None


def format_limit_hit_hint(exit_code: int) -> str | None:
    """Return a hint when a command exited due to a CPU or memory kill signal."""
    if exit_code in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
        return "CPU time limit reached (SIGXCPU)"
    if exit_code in (-signal.SIGKILL, 128 + signal.SIGKILL):
        return "Process killed (SIGKILL — possibly hit memory limit)"
    if exit_code in (-signal.SIGABRT, 128 + signal.SIGABRT):
        return "Process aborted (SIGABRT — possibly hit memory limit)"
    return None
