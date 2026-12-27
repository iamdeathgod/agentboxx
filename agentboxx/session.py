"""Session workspace, snapshot manifest, and temporary home management."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import json
import os
import shutil
import time
import uuid

from .changes import BACKUP_DIR_NAME, ChangeError, take_snapshot

MANIFEST_NAME = "manifest.json"
LOG_NAME = "session.log"
STATUS_OPEN = "open"
STATUS_APPLIED = "applied"
STATUS_UNDONE = "undone"


class SessionError(RuntimeError):
    """Raised when a session cannot be created, loaded, or updated safely."""


def _rmtree_writable(path: Path) -> None:
    """Remove a directory tree even if it contains read-only subdirectories."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        path.unlink()
        return
    for dirpath, dirnames, _ in os.walk(path, topdown=True, followlinks=False):
        base = Path(dirpath)
        try:
            mode = os.lstat(base).st_mode
            if not (mode & 0o300 == 0o300):
                os.chmod(base, (mode & 0o7777) | 0o700)
        except OSError:
            pass
        for name in dirnames:
            child = base / name
            if child.is_symlink():
                continue
            try:
                mode = os.lstat(child).st_mode
                if not (mode & 0o300 == 0o300):
                    os.chmod(child, (mode & 0o7777) | 0o700)
            except OSError:
                pass
    shutil.rmtree(path)


@dataclass
class Session:
    """Paths and metadata belonging to one AgentBoxx session."""

    session_id: str
    source_dir: Path
    root_dir: Path
    work_dir: Path
    home_dir: Path
    status: str = STATUS_OPEN
    created_at: str = ""
    created_ns: int = 0
    base_snapshot: dict[str, dict[str, Any]] | None = None

    @property
    def manifest_path(self) -> Path:
        return self.root_dir / MANIFEST_NAME

    @property
    def backup_dir(self) -> Path:
        return self.root_dir / BACKUP_DIR_NAME

    @property
    def log_path(self) -> Path:
        return self.root_dir / LOG_NAME

    def log_event(self, event: str, **fields: Any) -> None:
        """Append a structured JSONL event to session.log with 0o600 permissions."""
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **fields,
        }
        line = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)

    def read_events(self) -> list[dict[str, Any]]:
        """Read all recorded events from session.log."""
        if not self.log_path.is_file():
            return []
        events: list[dict[str, Any]] = []
        for raw_line in self.log_path.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            try:
                events.append(json.loads(raw_line))
            except json.JSONDecodeError:
                events.append({"ts": "", "event": "corrupt_line", "raw": raw_line})
        return events

    def save_manifest(self) -> None:
        payload = {
            "session_id": self.session_id,
            "source_dir": str(self.source_dir),
            "status": self.status,
            "created_at": self.created_at,
            "created_ns": self.created_ns,
            "base_snapshot": self.base_snapshot or {},
        }
        tmp_path = self.root_dir / f".{MANIFEST_NAME}.tmp"
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, self.manifest_path)

    def remove_home(self) -> None:
        _rmtree_writable(self.home_dir)

    def remove_work(self) -> None:
        _rmtree_writable(self.work_dir)

    def remove_backup(self) -> None:
        _rmtree_writable(self.backup_dir)

    def cleanup(self) -> None:
        """Delete the entire session directory (working copy, temp home, backup)."""
        _rmtree_writable(self.root_dir)


def format_session_log(events: list[dict[str, Any]], *, as_json: bool = False) -> str:
    """Format session log events as plain text or JSON Lines."""
    if as_json:
        return "\n".join(json.dumps(ev, sort_keys=True) for ev in events)
    if not events:
        return "No events recorded."
    lines: list[str] = []
    for ev in events:
        ts = ev.get("ts", "")
        name = ev.get("event", "unknown")
        details = ", ".join(
            f"{k}={v}" for k, v in sorted(ev.items()) if k not in ("ts", "event")
        )
        lines.append(f"[{ts}] {name}" + (f" ({details})" if details else ""))
    return "\n".join(lines)


def get_data_root(env: dict[str, str] | None = None) -> Path:
    """Return AgentBoxx's data directory."""
    source_env = os.environ if env is None else env
    override = source_env.get("AGENTBOXX_HOME")
    if override:
        return Path(override).expanduser().resolve()
    xdg = source_env.get("XDG_DATA_HOME")
    if xdg:
        return (Path(xdg).expanduser() / "agentboxx").resolve()
    return (Path.home() / ".local" / "share" / "agentboxx").resolve()


def _sessions_root(data_root: Path | None = None) -> Path:
    base_root = get_data_root() if data_root is None else data_root.resolve()
    return base_root / "sessions"


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def create_session(project_dir: str | Path, data_root: Path | None = None) -> Session:
    """Validate project_dir, snapshot it, and copy it into a session workspace.

    Symlinks are copied as symlinks and never followed outside the project.
    """
    source = Path(project_dir).expanduser()
    if not source.exists():
        raise SessionError(f"Project folder does not exist: {source}")
    if not source.is_dir():
        raise SessionError(f"Project path is not a folder: {source}")

    source_resolved = source.resolve()
    base_root = get_data_root() if data_root is None else data_root.resolve()
    sessions_root = base_root / "sessions"

    if _is_within(sessions_root, source_resolved) or source_resolved == sessions_root:
        raise SessionError(
            "Refusing to copy a folder that contains AgentBoxx's session storage "
            f"({sessions_root})."
        )

    try:
        base_snapshot = take_snapshot(source_resolved)
    except ChangeError as exc:
        raise SessionError(str(exc)) from exc

    sessions_root.mkdir(parents=True, exist_ok=True)
    os.chmod(base_root, 0o700)
    os.chmod(sessions_root, 0o700)

    session_id = uuid.uuid4().hex[:12]
    root_dir = sessions_root / session_id
    work_dir = root_dir / "work"
    home_dir = root_dir / "home"
    created_at = datetime.now(timezone.utc).isoformat()
    created_ns = time.time_ns()

    root_dir.mkdir(mode=0o700, exist_ok=False)
    try:
        home_dir.mkdir(mode=0o700, exist_ok=False)
        shutil.copytree(source_resolved, work_dir, symlinks=True)
        session = Session(
            session_id=session_id,
            source_dir=source_resolved,
            root_dir=root_dir,
            work_dir=work_dir,
            home_dir=home_dir,
            status=STATUS_OPEN,
            created_at=created_at,
            created_ns=created_ns,
            base_snapshot=base_snapshot,
        )
        session.save_manifest()
        session.log_event(
            "session_created",
            session_id=session.session_id,
            source_dir=str(session.source_dir),
        )
    except Exception as exc:
        if root_dir.exists():
            shutil.rmtree(root_dir)
        if isinstance(exc, SessionError):
            raise
        raise SessionError(f"Failed to prepare session copy: {exc}") from exc

    return session


def _load_session_from_dir(root_dir: Path) -> Session:
    manifest_path = root_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise SessionError(f"Session metadata not found: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SessionError(f"Could not read session metadata ({manifest_path}): {exc}") from exc

    return Session(
        session_id=data["session_id"],
        source_dir=Path(data["source_dir"]),
        root_dir=root_dir,
        work_dir=root_dir / "work",
        home_dir=root_dir / "home",
        status=data.get("status", STATUS_OPEN),
        created_at=data.get("created_at", ""),
        created_ns=int(data.get("created_ns", 0)),
        base_snapshot=data.get("base_snapshot", {}),
    )


def load_session(
    session_id: str | None = None,
    *,
    status: str | None = None,
    data_root: Path | None = None,
) -> Session:
    """Load a specific session by ID, or the latest session matching status."""
    sessions_root = _sessions_root(data_root)
    if not sessions_root.exists():
        raise SessionError("No AgentBoxx sessions found.")

    if session_id is not None:
        if "/" in session_id or ".." in session_id or not session_id:
            raise SessionError(f"Invalid session ID: {session_id!r}")
        root_dir = sessions_root / session_id
        if not root_dir.is_dir():
            raise SessionError(f"Session not found: {session_id}")
        session = _load_session_from_dir(root_dir)
        if status is not None and session.status != status:
            raise SessionError(
                f"Session {session_id} has status {session.status!r} (expected {status!r})."
            )
        return session

    candidates: list[Session] = []
    for child in sessions_root.iterdir():
        if not child.is_dir() or not (child / MANIFEST_NAME).is_file():
            continue
        s = _load_session_from_dir(child)
        if status is None or s.status == status:
            candidates.append(s)

    if not candidates:
        if status is not None:
            raise SessionError(f"No {status!r} AgentBoxx sessions found.")
        raise SessionError("No AgentBoxx sessions found.")

    candidates.sort(key=lambda s: (s.created_ns, s.created_at, s.session_id), reverse=True)
    return candidates[0]
