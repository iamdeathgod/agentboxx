"""Official agent registry, isolated per-agent storage, and Phase 3 warnings."""

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse
import os

from .session import get_data_root

SANDBOX_AGENT_BIN_DIR = "/home/agent/.local/bin"


class AgentError(RuntimeError):
    """Raised when an agent name is unknown, not installed, or misconfigured."""


@dataclass(frozen=True)
class AgentSpec:
    """Official installation and launch metadata for a supported coding agent."""

    name: str
    display_name: str
    binary_name: str
    installer_url: str
    docs_url: str
    login_args: tuple[str, ...]
    login_paths: tuple[str, ...]
    extra_env: tuple[tuple[str, str], ...] = ()
    notes: str = ""

    @property
    def sandbox_binary(self) -> str:
        return f"{SANDBOX_AGENT_BIN_DIR}/{self.binary_name}"


AGENT_REGISTRY: dict[str, AgentSpec] = {
    "claude": AgentSpec(
        name="claude",
        display_name="Claude Code",
        binary_name="claude",
        installer_url="https://claude.ai/install.sh",
        docs_url="https://code.claude.com/docs/en/setup",
        login_args=("auth", "login"),
        login_paths=("~/.claude/", "~/.claude.json"),
        extra_env=(("DISABLE_AUTOUPDATER", "1"),),
        notes="Requires a paid Claude plan or Anthropic Console account.",
    ),
    "agy": AgentSpec(
        name="agy",
        display_name="Antigravity CLI",
        binary_name="agy",
        installer_url="https://antigravity.google/cli/install.sh",
        docs_url="https://antigravity.google/docs/getting-started/",
        login_args=("login",),
        login_paths=("~/.gemini/",),
        extra_env=(("AGY_CLI_DISABLE_AUTO_UPDATE", "true"),),
        notes=(
            "Uses the OS keyring when available, falling back to ~/.gemini/ inside "
            "AgentBoxx's isolated agent home when D-Bus is not mounted."
        ),
    ),
}


def get_agent_spec(name: str) -> AgentSpec:
    """Return the official AgentSpec for name or raise AgentError."""
    spec = AGENT_REGISTRY.get(name)
    if spec is None:
        supported = ", ".join(sorted(AGENT_REGISTRY))
        raise AgentError(f"Unknown agent {name!r}. Supported agents: {supported}.")
    return spec


def get_agent_home(name: str, data_root: Path | None = None) -> Path:
    """Return the dedicated AgentBoxx storage directory used as HOME for this agent."""
    spec = get_agent_spec(name)
    base_root = get_data_root() if data_root is None else data_root.resolve()
    return base_root / "agents" / spec.name / "home"


def ensure_agent_home(name: str, data_root: Path | None = None) -> Path:
    """Create and harden permissions on the agent's isolated home directory."""
    home = get_agent_home(name, data_root=data_root)
    base_root = get_data_root() if data_root is None else data_root.resolve()
    agents_root = base_root / "agents"
    agent_dir = agents_root / name
    home.mkdir(parents=True, exist_ok=True)
    (home / ".local" / "bin").mkdir(parents=True, exist_ok=True)
    os.chmod(base_root, 0o700)
    os.chmod(agents_root, 0o700)
    os.chmod(agent_dir, 0o700)
    os.chmod(home, 0o700)
    return home


def get_agent_host_binary(name: str, data_root: Path | None = None) -> Path:
    spec = get_agent_spec(name)
    return get_agent_home(spec.name, data_root=data_root) / ".local" / "bin" / spec.binary_name


def is_agent_installed(name: str, data_root: Path | None = None) -> bool:
    binary = get_agent_host_binary(name, data_root=data_root)
    return (binary.is_file() or binary.is_symlink()) and os.access(binary, os.X_OK)


def validate_installer_url(url: str) -> None:
    """Ensure installer URLs use HTTPS and include a host."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise AgentError(f"Refusing non-HTTPS installer URL: {url!r}")


def build_install_command(spec: AgentSpec) -> list[str]:
    """Build the sandboxed shell command that downloads and runs the official installer."""
    validate_installer_url(spec.installer_url)
    script = (
        "set -eu; "
        'if ! command -v curl >/dev/null 2>&1; then '
        'echo "curl is required inside the sandbox to download the official installer." >&2; exit 1; '
        "fi; "
        'if ! command -v bash >/dev/null 2>&1; then '
        'echo "bash is required inside the sandbox to run the official installer." >&2; exit 1; '
        "fi; "
        'tmp_script="$(mktemp "$TMPDIR/agentboxx-installer.XXXXXX")"; '
        'trap \'rm -f "$tmp_script"\' EXIT; '
        f'curl --proto "=https" --tlsv1.2 -fsSL "{spec.installer_url}" -o "$tmp_script"; '
        'if [ ! -s "$tmp_script" ]; then '
        'echo "Downloaded installer script is empty." >&2; exit 1; '
        "fi; "
        'bash "$tmp_script"; '
        f'if [ ! -x "{spec.sandbox_binary}" ]; then '
        f'echo "Installer finished, but {spec.sandbox_binary} was not found or is not executable." >&2; exit 1; '
        "fi"
    )
    return ["/bin/sh", "-c", script]


def format_security_warning(
    spec: AgentSpec,
    agent_home: Path,
    *,
    action: str,
) -> str:
    """Plain-language warning required before install, login, or launch."""
    paths = ", ".join(spec.login_paths)
    lines = [
        f"WARNING ({spec.display_name} — {action}):",
        f"  - Agent storage & login live in AgentBoxx storage: {agent_home}",
        f"    ({paths} inside this isolated home, separate from your real $HOME).",
        f"  - The {spec.display_name} process running inside the sandbox CAN READ that login.",
        "  - Cloud agents need network access to talk to their API.",
        "  - With network enabled, files in the working copy (and the agent's own login) can be sent out.",
    ]
    return "\n".join(lines)


def format_agents_table(
    data_root: Path | None = None,
    registry: Mapping[str, AgentSpec] = AGENT_REGISTRY,
) -> str:
    lines: list[str] = []
    for name in sorted(registry):
        spec = registry[name]
        home = get_agent_home(name, data_root=data_root)
        status = "installed" if is_agent_installed(name, data_root=data_root) else "not installed"
        lines.append(f"{spec.name} ({spec.display_name}) — {status}")
        lines.append(f"  Installer: {spec.installer_url}")
        lines.append(f"  Docs:      {spec.docs_url}")
        lines.append(f"  Storage:   {home}")
        if spec.notes:
            lines.append(f"  Note:      {spec.notes}")
    return "\n".join(lines)
