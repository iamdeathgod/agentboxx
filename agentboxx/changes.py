"""Snapshot, diff, safety validation, backup, apply, and undo for AgentBoxx."""

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
import difflib
import hashlib
import json
import os
import shutil
import stat
import tempfile

BINARY_SNIFF_BYTES = 8192
MAX_SYMLINK_HOPS = 40
BACKUP_DIR_NAME = "backup"
BACKUP_FILES_NAME = "files"
BACKUP_MANIFEST_NAME = "backup_manifest.json"


class ChangeError(RuntimeError):
    """Raised when diff, apply, or undo fails or is blocked for safety."""


def is_git_path(rel_path: str) -> bool:
    """Return True for .git itself or anything under any .git directory."""
    parts = PurePosixPath(rel_path).parts
    return any(part == ".git" for part in parts)


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _is_binary(path: Path) -> bool:
    with path.open("rb") as fh:
        chunk = fh.read(BINARY_SNIFF_BYTES)
    return b"\x00" in chunk


def _read_entry(path: Path, rel_path: str) -> dict[str, Any]:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ChangeError(f"Cannot inspect {rel_path}: {exc}") from exc

    mode = stat.S_IMODE(st.st_mode)
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(path)
        except OSError as exc:
            raise ChangeError(f"Cannot read symlink {rel_path}: {exc}") from exc
        return {"kind": "symlink", "mode": mode, "target": target}
    if stat.S_ISDIR(st.st_mode):
        return {"kind": "dir", "mode": mode}
    if stat.S_ISREG(st.st_mode):
        sha256, size = _sha256_file(path)
        return {"kind": "file", "mode": mode, "sha256": sha256, "size": size}
    raise ChangeError(f"Refusing special file: {rel_path}")


def take_snapshot(root: Path) -> dict[str, dict[str, Any]]:
    """Record every file, directory, symlink, and mode bit under root."""
    if not root.exists() or not root.is_dir():
        raise ChangeError(f"Folder does not exist or is not a directory: {root}")

    snapshot: dict[str, dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in (*dirnames, *filenames):
            full = base / name
            rel = full.relative_to(root).as_posix()
            snapshot[rel] = _read_entry(full, rel)
    return snapshot


def entries_equal(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    if a is None or b is None:
        return a is b
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "file":
        return a["sha256"] == b["sha256"] and a["mode"] == b["mode"]
    if a["kind"] == "symlink":
        return a["target"] == b["target"]
    if a["kind"] == "dir":
        return a["mode"] == b["mode"]
    return a == b


def _validate_rel_path(rel_path: str) -> None:
    if not rel_path or "\x00" in rel_path or rel_path.startswith("/"):
        raise ChangeError(f"Unsafe relative path: {rel_path!r}")
    parts = PurePosixPath(rel_path).parts
    if any(part in ("", ".", "..") for part in parts):
        raise ChangeError(f"Unsafe relative path traversal: {rel_path!r}")


def _resolve_virtual_path(
    rel_path: str,
    virtual_fs: dict[str, dict[str, Any]],
) -> tuple[bool, str | None]:
    """Resolve a path lexically inside virtual_fs, following chained symlinks.

    Returns (is_safe, reason_if_unsafe). Rejects absolute symlink targets,
    escaping '..' traversal at any hop, and symlink loops.
    """
    _validate_rel_path(rel_path)

    queue = list(PurePosixPath(rel_path).parts)
    resolved: list[str] = []
    hops = 0

    while queue:
        part = queue.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                return False, f"escapes project root via '..' while resolving {rel_path!r}"
            resolved.pop()
            continue

        resolved.append(part)
        current = "/".join(resolved)
        entry = virtual_fs.get(current)
        if entry is not None and entry["kind"] == "symlink":
            hops += 1
            if hops > MAX_SYMLINK_HOPS:
                return False, f"symlink loop detected while resolving {rel_path!r}"
            target = entry["target"]
            if "\x00" in target:
                return False, f"symlink {current!r} contains null byte"
            if os.path.isabs(target):
                return False, f"symlink {current!r} uses absolute target {target!r}"
            # Continue resolving from the symlink's parent directory.
            resolved.pop()
            target_parts = [p for p in target.split("/") if p != ""]
            queue = target_parts + queue

    return True, None


def _check_host_parents_not_symlinks(root: Path, rel_path: str) -> str | None:
    """Return an error message if any existing parent of rel_path in root is a symlink."""
    parts = PurePosixPath(rel_path).parts
    if len(parts) <= 1:
        return None
    cursor = root
    for part in parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink():
            target = os.readlink(cursor)
            return (
                f"refusing to write through symlinked parent directory "
                f"{cursor.relative_to(root).as_posix()!r} -> {target!r}"
            )
    return None


@dataclass
class ChangePlan:
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    git_skipped: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    git_conflicts: list[str] = field(default_factory=list)
    blocked_symlinks: list[tuple[str, str]] = field(default_factory=list)
    work_snapshot: dict[str, dict[str, Any]] = field(default_factory=dict)
    live_snapshot: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def applicable_paths(self) -> list[str]:
        return sorted(set(self.added) | set(self.modified) | set(self.deleted))


def build_change_plan(
    base_snapshot: dict[str, dict[str, Any]],
    work_dir: Path,
    source_dir: Path,
) -> ChangePlan:
    """Compare base_snapshot, work_dir, and live source_dir with safety checks."""
    work_snapshot = take_snapshot(work_dir)
    live_snapshot = take_snapshot(source_dir)
    plan = ChangePlan(work_snapshot=work_snapshot, live_snapshot=live_snapshot)

    all_paths = sorted(set(base_snapshot) | set(work_snapshot))
    virtual_fs: dict[str, dict[str, Any]] = dict(base_snapshot)

    for rel in all_paths:
        base_entry = base_snapshot.get(rel)
        work_entry = work_snapshot.get(rel)
        if entries_equal(base_entry, work_entry):
            continue

        if is_git_path(rel):
            plan.git_skipped.append(rel)
            continue

        _validate_rel_path(rel)
        if base_entry is None and work_entry is not None:
            plan.added.append(rel)
            virtual_fs[rel] = work_entry
        elif base_entry is not None and work_entry is None:
            plan.deleted.append(rel)
            virtual_fs.pop(rel, None)
        else:
            plan.modified.append(rel)
            if work_entry is not None:
                virtual_fs[rel] = work_entry

    # Detect drift in the live original folder during the session.
    for rel in sorted(set(base_snapshot) | set(live_snapshot)):
        if entries_equal(base_snapshot.get(rel), live_snapshot.get(rel)):
            continue
        if is_git_path(rel):
            plan.git_conflicts.append(rel)
        else:
            plan.conflicts.append(rel)

    # Validate symlink targets and host parent paths for every applicable change.
    for rel in plan.applicable_paths:
        parent_err = _check_host_parents_not_symlinks(source_dir, rel)
        if parent_err is not None:
            plan.blocked_symlinks.append((rel, parent_err))
            continue

        work_entry = work_snapshot.get(rel)
        if work_entry is not None and work_entry["kind"] == "symlink":
            ok, reason = _resolve_virtual_path(rel, virtual_fs)
            if not ok:
                plan.blocked_symlinks.append((rel, reason or "unsafe symlink target"))
                continue

        # Also validate parent traversal in the live original if a parent is somehow unsafe.
        if work_entry is not None:
            parent_rel = PurePosixPath(rel).parent.as_posix()
            if parent_rel != ".":
                ok, reason = _resolve_virtual_path(parent_rel, virtual_fs)
                if not ok:
                    plan.blocked_symlinks.append((rel, reason or "unsafe parent symlink"))

    return plan


def _format_file_diff(
    rel: str,
    before_path: Path | None,
    after_path: Path | None,
) -> str:
    if before_path is not None and _is_binary(before_path):
        return f"Binary file changed: {rel} (contents omitted)"
    if after_path is not None and _is_binary(after_path):
        return f"Binary file changed: {rel} (contents omitted)"

    before_lines = (
        before_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        if before_path is not None
        else []
    )
    after_lines = (
        after_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        if after_path is not None
        else []
    )
    from_label = f"a/{rel}" if before_path is not None else "/dev/null"
    to_label = f"b/{rel}" if after_path is not None else "/dev/null"
    diff_lines = list(
        difflib.unified_diff(before_lines, after_lines, fromfile=from_label, tofile=to_label)
    )
    return "".join(diff_lines).rstrip("\n")


def format_diff(
    base_snapshot: dict[str, dict[str, Any]],
    work_dir: Path,
    source_dir: Path,
) -> str:
    """Return a human-readable summary and unified diff for a session."""
    plan = build_change_plan(base_snapshot, work_dir, source_dir)
    lines: list[str] = []

    if plan.conflicts:
        lines.append("WARNING: Original project changed during this session:")
        for rel in plan.conflicts:
            lines.append(f"  ! {rel}")
        lines.append("")

    if plan.git_conflicts:
        lines.append("Note: .git metadata changed in original during this session:")
        for rel in plan.git_conflicts:
            lines.append(f"  ! {rel}")
        lines.append("")

    if plan.blocked_symlinks:
        lines.append("BLOCKED: Unsafe symlinks detected (apply will refuse until removed):")
        for rel, reason in plan.blocked_symlinks:
            lines.append(f"  x {rel}: {reason}")
        lines.append("")

    if plan.git_skipped:
        lines.append("Skipped (.git changes are never applied automatically):")
        for rel in plan.git_skipped:
            lines.append(f"  ~ {rel}")
        lines.append("")

    if not plan.applicable_paths:
        lines.append("No applicable changes.")
        return "\n".join(lines)

    for rel in plan.added:
        entry = plan.work_snapshot[rel]
        if entry["kind"] == "dir":
            lines.append(f"A  {rel}/ (dir, mode {oct(entry['mode'])})")
        elif entry["kind"] == "symlink":
            lines.append(f"A  {rel} -> {entry['target']} (symlink)")
        else:
            lines.append(f"A  {rel} (file, mode {oct(entry['mode'])})")
            snippet = _format_file_diff(rel, None, work_dir / rel)
            if snippet:
                lines.append(snippet)

    for rel in plan.deleted:
        entry = base_snapshot[rel]
        if entry["kind"] == "dir":
            lines.append(f"D  {rel}/ (dir)")
        elif entry["kind"] == "symlink":
            lines.append(f"D  {rel} -> {entry['target']} (symlink)")
        else:
            lines.append(f"D  {rel} (file)")
            orig_path = source_dir / rel
            if orig_path.exists() and not orig_path.is_symlink() and orig_path.is_file():
                snippet = _format_file_diff(rel, orig_path, None)
                if snippet:
                    lines.append(snippet)

    for rel in plan.modified:
        before = base_snapshot[rel]
        after = plan.work_snapshot[rel]
        if before["kind"] != after["kind"]:
            lines.append(f"T  {rel} ({before['kind']} -> {after['kind']})")
        elif after["kind"] == "symlink":
            lines.append(f"M  {rel} (symlink: {before['target']} -> {after['target']})")
        elif after["kind"] == "dir":
            lines.append(f"M  {rel}/ (mode {oct(before['mode'])} -> {oct(after['mode'])})")
        else:
            mode_note = (
                f", mode {oct(before['mode'])} -> {oct(after['mode'])}"
                if before["mode"] != after["mode"]
                else ""
            )
            lines.append(f"M  {rel}{mode_note}")
            if before["sha256"] != after["sha256"]:
                orig_path = source_dir / rel
                if orig_path.exists() and not orig_path.is_symlink() and orig_path.is_file():
                    snippet = _format_file_diff(rel, orig_path, work_dir / rel)
                    if snippet:
                        lines.append(snippet)
                else:
                    lines.append(f"  (original file unavailable for text diff: {rel})")

    return "\n".join(lines)


def _depth(rel_path: str) -> int:
    return len(PurePosixPath(rel_path).parts)


def _ensure_parent_writable(
    path: Path,
    stop_at: Path,
    saved_modes: dict[Path, int],
) -> None:
    parent = path.parent
    if parent == stop_at or not parent.exists() or parent.is_symlink():
        return
    try:
        mode = stat.S_IMODE(os.lstat(parent).st_mode)
        if not (mode & stat.S_IWUSR):
            saved_modes.setdefault(parent, mode)
            os.chmod(parent, mode | stat.S_IWUSR | stat.S_IXUSR)
    except OSError:
        pass


def _restore_saved_modes(saved_modes: dict[Path, int], skip_paths: set[Path]) -> None:
    for path, mode in sorted(saved_modes.items(), key=lambda item: -len(item[0].parts)):
        if path in skip_paths:
            continue
        if path.exists() and not path.is_symlink():
            try:
                os.chmod(path, mode)
            except OSError:
                pass


def _write_file_atomic(src: Path, dst: Path, mode: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".agentboxx-tmp-", dir=dst.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_fh, src.open("rb") as in_fh:
            shutil.copyfileobj(in_fh, out_fh)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _remove_path(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
        path.rmdir()
    else:
        path.unlink()


def apply_changes(
    base_snapshot: dict[str, dict[str, Any]],
    work_dir: Path,
    source_dir: Path,
    session_root: Path,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Validate, back up every affected original entry, and apply changes."""
    plan = build_change_plan(base_snapshot, work_dir, source_dir)

    if plan.blocked_symlinks:
        details = "; ".join(f"{rel} ({reason})" for rel, reason in plan.blocked_symlinks)
        raise ChangeError(
            f"Refusing to apply because of unsafe symlink(s): {details}"
        )

    if plan.conflicts and not force:
        details = ", ".join(plan.conflicts)
        raise ChangeError(
            "Original project changed during this session "
            f"({details}). Review your files, or re-run with --force to override."
        )

    affected = plan.applicable_paths
    backup_dir = session_root / BACKUP_DIR_NAME
    backup_files_dir = backup_dir / BACKUP_FILES_NAME
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    backup_files_dir.mkdir(mode=0o700, exist_ok=True)

    # Back up the LIVE original state for every affected path before touching anything.
    backup_entries: dict[str, dict[str, Any] | None] = {}
    applied_entries: dict[str, dict[str, Any] | None] = {}

    for rel in affected:
        live_entry = plan.live_snapshot.get(rel)
        work_entry = plan.work_snapshot.get(rel)
        backup_entries[rel] = live_entry
        applied_entries[rel] = work_entry

        if live_entry is not None and live_entry["kind"] == "file":
            dst_backup = backup_files_dir / rel
            dst_backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_dir / rel, dst_backup)

    backup_manifest = {
        "source_dir": str(source_dir),
        "entries": backup_entries,
        "applied_snapshot": applied_entries,
        "git_skipped": plan.git_skipped,
        "conflicts_overridden": plan.conflicts if force else [],
    }
    (backup_dir / BACKUP_MANIFEST_NAME).write_text(
        json.dumps(backup_manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    if not affected:
        return backup_manifest

    # Ensure read-only directories we need to edit are temporarily writable.
    saved_modes: dict[Path, int] = {}
    dir_modes: list[tuple[str, int]] = []
    try:
        for rel in affected:
            _ensure_parent_writable(source_dir / rel, source_dir, saved_modes)
            live_entry = plan.live_snapshot.get(rel)
            if live_entry is not None and live_entry["kind"] == "dir":
                _ensure_parent_writable((source_dir / rel) / "_child", source_dir, saved_modes)

        # Phase A: remove deleted entries and entries whose type changed (deepest first).
        to_remove: list[str] = []
        for rel in affected:
            live_entry = plan.live_snapshot.get(rel)
            work_entry = plan.work_snapshot.get(rel)
            if live_entry is None:
                continue
            if work_entry is None or live_entry["kind"] != work_entry["kind"]:
                to_remove.append(rel)

        for rel in sorted(to_remove, key=lambda p: (-_depth(p), p)):
            _remove_path(source_dir / rel)

        # Phase B: create/update directories, files, and symlinks (shallowest first).
        for rel in sorted(affected, key=lambda p: (_depth(p), p)):
            work_entry = plan.work_snapshot.get(rel)
            if work_entry is None:
                continue
            target = source_dir / rel
            if work_entry["kind"] == "dir":
                target.mkdir(parents=True, exist_ok=True)
                dir_modes.append((rel, work_entry["mode"]))
            elif work_entry["kind"] == "file":
                _write_file_atomic(work_dir / rel, target, work_entry["mode"])
            elif work_entry["kind"] == "symlink":
                if target.is_symlink() or target.exists():
                    target.unlink()
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(work_entry["target"], target)

        # Apply directory modes deepest-first so restrictive modes don't block children.
        for rel, mode in sorted(dir_modes, key=lambda item: (-_depth(item[0]), item[0])):
            os.chmod(source_dir / rel, mode)
    finally:
        _restore_saved_modes(saved_modes, {source_dir / rel for rel, _ in dir_modes})

    return backup_manifest


def undo_changes(
    source_dir: Path,
    session_root: Path,
    *,
    force: bool = False,
) -> list[str]:
    """Restore the original project exactly as recorded in backup_manifest.json."""
    backup_dir = session_root / BACKUP_DIR_NAME
    backup_files_dir = backup_dir / BACKUP_FILES_NAME
    manifest_path = backup_dir / BACKUP_MANIFEST_NAME

    if not manifest_path.exists():
        raise ChangeError(f"Backup manifest missing: {manifest_path}")

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries: dict[str, dict[str, Any] | None] = data["entries"]
    applied_snapshot: dict[str, dict[str, Any] | None] = data["applied_snapshot"]

    # Safety check: refuse to follow symlinked parents in the project root.
    for rel in sorted(entries):
        _validate_rel_path(rel)
        parent_err = _check_host_parents_not_symlinks(source_dir, rel)
        if parent_err is not None:
            raise ChangeError(f"Cannot safely undo {rel}: {parent_err}")

    # Warn if files changed again after apply.
    post_apply_edits: list[str] = []
    for rel, expected in sorted(applied_snapshot.items()):
        path = source_dir / rel
        actual = _read_entry(path, rel) if (path.exists() or path.is_symlink()) else None
        if not entries_equal(expected, actual):
            post_apply_edits.append(rel)

    if post_apply_edits and not force:
        details = ", ".join(post_apply_edits)
        raise ChangeError(
            "Project changed after apply "
            f"({details}). Re-run undo with --force to overwrite those edits."
        )

    affected = sorted(entries)
    saved_modes: dict[Path, int] = {}
    dir_modes: list[tuple[str, int]] = []
    try:
        # Ensure parents and dirs we touch are writable before removing/restoring.
        for rel in affected:
            _ensure_parent_writable(source_dir / rel, source_dir, saved_modes)
            target = source_dir / rel
            if target.exists() and not target.is_symlink() and target.is_dir():
                _ensure_parent_writable(target / "_child", source_dir, saved_modes)

        # Phase A: remove entries created or type-changed by apply (deepest first).
        to_remove: list[str] = []
        for rel in affected:
            original = entries[rel]
            target = source_dir / rel
            exists_now = target.exists() or target.is_symlink()
            if not exists_now:
                continue
            if original is None:
                to_remove.append(rel)
            else:
                current = _read_entry(target, rel)
                if current["kind"] != original["kind"]:
                    to_remove.append(rel)

        for rel in sorted(to_remove, key=lambda p: (-_depth(p), p)):
            _remove_path(source_dir / rel)

        # Phase B: restore original dirs, files, and symlinks (shallowest first).
        for rel in sorted(affected, key=lambda p: (_depth(p), p)):
            original = entries[rel]
            if original is None:
                continue
            target = source_dir / rel
            if original["kind"] == "dir":
                target.mkdir(parents=True, exist_ok=True)
                dir_modes.append((rel, original["mode"]))
            elif original["kind"] == "file":
                backup_file = backup_files_dir / rel
                if not backup_file.is_file():
                    raise ChangeError(f"Missing backup file for {rel}: {backup_file}")
                _write_file_atomic(backup_file, target, original["mode"])
            elif original["kind"] == "symlink":
                if target.is_symlink() or target.exists():
                    target.unlink()
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(original["target"], target)

        # Restore exact directory permissions deepest-first.
        for rel, mode in sorted(dir_modes, key=lambda item: (-_depth(item[0]), item[0])):
            os.chmod(source_dir / rel, mode)
    finally:
        _restore_saved_modes(saved_modes, {source_dir / rel for rel, _ in dir_modes})

    return affected
