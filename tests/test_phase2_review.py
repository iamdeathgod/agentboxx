"""Phase 2 functional and attack tests for diff, apply, discard, and undo."""

from pathlib import Path
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentboxx.changes import take_snapshot  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_agentboxx(
    args: list[str],
    *,
    data_home: Path,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["AGENTBOXX_HOME"] = str(data_home)
    return subprocess.run(
        [sys.executable, "-m", "agentboxx", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def extract_session_id(stderr: str) -> str:
    match = re.search(r"session ([0-9a-f]{12})", stderr)
    assert match is not None, f"Could not find session ID in stderr: {stderr!r}"
    return match.group(1)


class TestPhase2ReviewApplyUndo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agentboxx-p2-")
        self.base = Path(self._tmp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        self.data_home = self.base / "agentboxx_data"
        self.outside_dir = self.base / "outside"
        self.outside_dir.mkdir()
        self.outside_secret = self.outside_dir / "secret.txt"
        self.outside_secret.write_text("KEEP_ME_OUTSIDE", encoding="utf-8")

        (self.project / "README.md").write_text("line 1\nline 2\n", encoding="utf-8")
        (self.project / ".hidden").write_text("dotfile\n", encoding="utf-8")
        script = self.project / "run.sh"
        script.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
        script.chmod(0o755)
        (self.project / "bin.dat").write_bytes(b"\x00\x01\x02\xff\xfe")
        (self.project / "empty_dir").mkdir()
        sub = self.project / "sub"
        sub.mkdir()
        (sub / "delete_me.txt").write_text("bye\n", encoding="utf-8")
        (sub / "link_ok").symlink_to("../README.md")
        (self.project / "turn_into_dir").write_text("was a file\n", encoding="utf-8")
        old_dir = self.project / "turn_into_file"
        old_dir.mkdir()
        (old_dir / "nested.txt").write_text("inside old dir\n", encoding="utf-8")

    def tearDown(self) -> None:
        # Ensure any read-only dirs created by tests can be removed.
        for dirpath, dirnames, _ in os.walk(self.project):
            for name in dirnames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    try:
                        p.chmod(p.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
                    except OSError:
                        pass
        self._tmp.cleanup()

    def test_apply_then_undo_restores_folder_exactly(self) -> None:
        original_snapshot = take_snapshot(self.project)

        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                (
                    "printf 'line 1\\nline 2 changed\\n' > README.md && "
                    "printf '#!/bin/sh\\necho new\\n' > run.sh && chmod 644 run.sh && "
                    "printf 'added\\n' > added.txt && "
                    "mkdir -p new_empty_dir && "
                    "rm sub/delete_me.txt && "
                    "rmdir empty_dir && "
                    "printf '\\x00\\x09\\x08' > bin.dat && "
                    "rm turn_into_dir && mkdir turn_into_dir && echo now_dir > turn_into_dir/child.txt && "
                    "rm -rf turn_into_file && echo now_file > turn_into_file && "
                    "ln -sfn ../added.txt sub/link_ok && "
                    "ln -s README.md new_link"
                ),
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        # Original must still match snapshot before apply.
        self.assertEqual(take_snapshot(self.project), original_snapshot)

        res_diff = run_agentboxx(["diff"], data_home=self.data_home)
        self.assertEqual(res_diff.returncode, 0, res_diff.stderr)
        self.assertIn("M  README.md", res_diff.stdout)
        self.assertIn("+line 2 changed", res_diff.stdout)
        self.assertIn("A  added.txt", res_diff.stdout)
        self.assertIn("D  sub/delete_me.txt", res_diff.stdout)
        self.assertIn("Binary file changed: bin.dat", res_diff.stdout)
        self.assertIn("T  turn_into_dir (file -> dir)", res_diff.stdout)
        self.assertIn("T  turn_into_file (dir -> file)", res_diff.stdout)
        self.assertIn("A  new_link -> README.md (symlink)", res_diff.stdout)

        # Apply using default latest session.
        res_apply = run_agentboxx(["apply"], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertIn(sid, res_apply.stdout)

        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "line 1\nline 2 changed\n")
        self.assertEqual(stat.S_IMODE((self.project / "run.sh").lstat().st_mode), 0o644)
        self.assertEqual((self.project / "added.txt").read_text(encoding="utf-8"), "added\n")
        self.assertFalse((self.project / "sub" / "delete_me.txt").exists())
        self.assertFalse((self.project / "empty_dir").exists())
        self.assertTrue((self.project / "new_empty_dir").is_dir())
        self.assertTrue((self.project / "turn_into_dir").is_dir())
        self.assertTrue((self.project / "turn_into_file").is_file())
        self.assertEqual(os.readlink(self.project / "sub" / "link_ok"), "../added.txt")
        self.assertEqual(os.readlink(self.project / "new_link"), "README.md")

        # Undo using default latest applied session.
        res_undo = run_agentboxx(["undo"], data_home=self.data_home)
        self.assertEqual(res_undo.returncode, 0, res_undo.stderr)

        restored_snapshot = take_snapshot(self.project)
        self.assertEqual(restored_snapshot, original_snapshot)

    def test_discard_deletes_session_without_touching_original(self) -> None:
        before = take_snapshot(self.project)
        res_run = run_agentboxx(
            ["run", str(self.project), "--", "/bin/sh", "-c", "rm -rf * && echo gone > x"],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_discard = run_agentboxx(["discard", sid], data_home=self.data_home)
        self.assertEqual(res_discard.returncode, 0, res_discard.stderr)
        self.assertFalse((self.data_home / "sessions" / sid).exists())
        self.assertEqual(take_snapshot(self.project), before)

    def test_conflict_warns_and_blocks_apply_unless_forced(self) -> None:
        res_run = run_agentboxx(
            ["run", str(self.project), "--", "/bin/sh", "-c", "echo from_box > README.md"],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        # User edits original while session is open.
        (self.project / "README.md").write_text("from_user\n", encoding="utf-8")

        res_diff = run_agentboxx(["diff", sid], data_home=self.data_home)
        self.assertEqual(res_diff.returncode, 0, res_diff.stderr)
        self.assertIn("WARNING: Original project changed", res_diff.stdout)
        self.assertIn("README.md", res_diff.stdout)

        res_blocked = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_blocked.returncode, 0)
        self.assertIn("changed during this session", res_blocked.stderr)
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "from_user\n")

        # --force backs up the LIVE original ("from_user\n") so undo restores it.
        res_force = run_agentboxx(["apply", sid, "--force"], data_home=self.data_home)
        self.assertEqual(res_force.returncode, 0, res_force.stderr)
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "from_box\n")

        res_undo = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertEqual(res_undo.returncode, 0, res_undo.stderr)
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "from_user\n")

    def test_symlink_escape_absolute_and_relative_blocked_on_apply(self) -> None:
        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                (
                    f"ln -s {self.outside_secret} evil_abs && "
                    "ln -s ../outside/secret.txt evil_rel && "
                    "echo safe > harmless.txt"
                ),
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_diff = run_agentboxx(["diff", sid], data_home=self.data_home)
        self.assertIn("BLOCKED: Unsafe symlinks", res_diff.stdout)
        self.assertIn("evil_abs", res_diff.stdout)
        self.assertIn("evil_rel", res_diff.stdout)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_apply.returncode, 0)
        self.assertIn("unsafe symlink", res_apply.stderr)
        # Fail closed: even harmless.txt must NOT have been applied.
        self.assertFalse((self.project / "harmless.txt").exists())
        self.assertFalse((self.project / "evil_abs").exists())
        self.assertFalse((self.project / "evil_rel").exists())
        self.assertEqual(self.outside_secret.read_text(encoding="utf-8"), "KEEP_ME_OUTSIDE")

    def test_chained_symlink_escape_blocked(self) -> None:
        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "mkdir -p a && ln -s ../b a/link1 && ln -s ../outside/secret.txt b",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_apply.returncode, 0)
        self.assertIn("unsafe symlink", res_apply.stderr)
        self.assertFalse((self.project / "b").exists())
        self.assertFalse((self.project / "a").exists())

    def test_preexisting_symlink_parent_cannot_write_outside_project(self) -> None:
        (self.project / "ext_dir").symlink_to(self.outside_dir)
        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "rm ext_dir && mkdir ext_dir && echo pwned > ext_dir/secret.txt",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_apply.returncode, 0)
        self.assertIn("symlinked parent", res_apply.stderr)
        self.assertEqual(self.outside_secret.read_text(encoding="utf-8"), "KEEP_ME_OUTSIDE")

    def test_git_changes_are_skipped_and_never_auto_applied(self) -> None:
        git_dir = self.project / ".git"
        hooks_dir = git_dir / "hooks"
        hooks_dir.mkdir(parents=True)
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git_dir / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")

        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                (
                    "echo '[core]\n\tfsmonitor = /evil' > .git/config && "
                    "echo '#!/bin/sh\necho pwned' > .git/hooks/pre-commit && "
                    "rm .git/HEAD && "
                    "echo ok > normal.txt"
                ),
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_diff = run_agentboxx(["diff", sid], data_home=self.data_home)
        self.assertEqual(res_diff.returncode, 0, res_diff.stderr)
        self.assertIn("Skipped (.git changes", res_diff.stdout)
        self.assertIn(".git/config", res_diff.stdout)
        self.assertIn(".git/hooks/pre-commit", res_diff.stdout)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertIn("Skipped .git change(s)", res_apply.stdout)

        # Normal file applied; .git completely untouched.
        self.assertEqual((self.project / "normal.txt").read_text(encoding="utf-8"), "ok\n")
        self.assertEqual((git_dir / "HEAD").read_text(encoding="utf-8"), "ref: refs/heads/main\n")
        self.assertEqual(
            (git_dir / "config").read_text(encoding="utf-8"),
            "[core]\n\trepositoryformatversion = 0\n",
        )
        self.assertFalse((hooks_dir / "pre-commit").exists())

    def test_replacing_git_with_symlink_is_skipped(self) -> None:
        (self.project / ".git").mkdir()
        (self.project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                f"rm -rf .git && ln -s {self.outside_dir} .git",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertTrue((self.project / ".git").is_dir())
        self.assertFalse((self.project / ".git").is_symlink())
        self.assertTrue((self.project / ".git" / "HEAD").is_file())

    def test_special_file_created_in_box_refused_on_apply(self) -> None:
        res_run = run_agentboxx(
            ["run", str(self.project), "--", "/bin/sh", "-c", "mkfifo bad_pipe"],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_apply.returncode, 0)
        self.assertIn("special file", res_apply.stderr)
        self.assertFalse((self.project / "bad_pipe").exists())

    def test_undo_warns_if_edited_after_apply_and_rejects_bad_state_transitions(self) -> None:
        res_run = run_agentboxx(
            ["run", str(self.project), "--", "/bin/sh", "-c", "echo agent > README.md"],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        # Cannot undo before apply.
        res_early_undo = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertNotEqual(res_early_undo.returncode, 0)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)

        # Cannot apply twice.
        res_double_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertNotEqual(res_double_apply.returncode, 0)

        # Edit after apply -> undo warns and stops unless --force.
        (self.project / "README.md").write_text("edited_after_apply\n", encoding="utf-8")
        res_undo_warn = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertNotEqual(res_undo_warn.returncode, 0)
        self.assertIn("changed after apply", res_undo_warn.stderr)
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "edited_after_apply\n")

        res_undo_force = run_agentboxx(["undo", sid, "--force"], data_home=self.data_home)
        self.assertEqual(res_undo_force.returncode, 0, res_undo_force.stderr)
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "line 1\nline 2\n")

        # Cannot undo twice.
        res_double_undo = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertNotEqual(res_double_undo.returncode, 0)

    def test_readonly_parent_dir_mode_preserved_across_apply_and_undo(self) -> None:
        ro_dir = self.project / "ro_dir"
        ro_dir.mkdir()
        (ro_dir / "keep.txt").write_text("orig\n", encoding="utf-8")
        ro_dir.chmod(0o555)

        before = take_snapshot(self.project)

        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "chmod 755 ro_dir && echo new > ro_dir/extra.txt && chmod 555 ro_dir",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertEqual((ro_dir / "extra.txt").read_text(encoding="utf-8"), "new\n")
        self.assertEqual(stat.S_IMODE(ro_dir.lstat().st_mode), 0o555)

        res_undo = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertEqual(res_undo.returncode, 0, res_undo.stderr)
        self.assertEqual(take_snapshot(self.project), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
