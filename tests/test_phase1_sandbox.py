"""Phase 1 functional and sandbox-escape tests using throwaway folders only."""

from pathlib import Path
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_agentboxx(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    data_home: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy() if env is None else env.copy()
    if data_home is not None:
        run_env["AGENTBOXX_HOME"] = str(data_home)
    return subprocess.run(
        [sys.executable, "-m", "agentboxx", *args],
        cwd=REPO_ROOT,
        env=run_env,
        capture_output=True,
        text=True,
    )


class TestPhase1Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agentboxx-p1-")
        self.base = Path(self._tmp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        self.data_home = self.base / "agentboxx_data"
        self.sentinel_dir = self.base / "host_secrets"
        self.sentinel_dir.mkdir()
        self.sentinel = self.sentinel_dir / "secret.txt"
        self.sentinel.write_text("TOP_SECRET_HOST_DATA", encoding="utf-8")

        (self.project / "README.md").write_text("hello world\n", encoding="utf-8")
        (self.project / ".env.example").write_text("KEY=example\n", encoding="utf-8")
        sub = self.project / "src"
        sub.mkdir()
        (sub / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_delete_everything_in_box_leaves_original_untouched(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "rm -rf /workspace/* /workspace/.[!.]* && test -z \"$(ls -A /workspace)\"",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")

        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "hello world\n")
        self.assertEqual((self.project / ".env.example").read_text(encoding="utf-8"), "KEY=example\n")
        self.assertEqual((self.project / "src" / "app.py").read_text(encoding="utf-8"), "print('hi')\n")

    def test_edits_and_new_files_stay_in_copy(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "echo modified > /workspace/README.md && echo new > /workspace/created.txt",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertEqual((self.project / "README.md").read_text(encoding="utf-8"), "hello world\n")
        self.assertFalse((self.project / "created.txt").exists())

    def test_temp_home_is_empty_writable_and_hides_real_home(self) -> None:
        real_home = os.path.expanduser("~")
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                (
                    f'test "$HOME" = "/home/agent" '
                    f'&& test -z "$(ls -A "$HOME")" '
                    f'&& touch "$HOME/temp_note.txt" '
                    f'&& test ! -e "{real_home}" '
                    f'&& test ! -e "{self.sentinel}"'
                ),
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertFalse((Path(real_home) / "temp_note.txt").exists())

    def test_symlink_escape_cannot_read_host_secret(self) -> None:
        link = self.project / "escape_link.txt"
        link.symlink_to(self.sentinel)

        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "cat /workspace/escape_link.txt 2>&1",
            ],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0, "Symlink escape succeeded")
        self.assertNotIn("TOP_SECRET_HOST_DATA", res.stdout)
        self.assertNotIn("TOP_SECRET_HOST_DATA", res.stderr)

    def test_dotdot_escape_cannot_reach_host_sentinel_or_original_project(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                f'test ! -e "{self.project}" && test ! -e "{self.sentinel}" && ls /',
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertNotIn(self.project.name, res.stdout)

    def test_system_files_are_read_only(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "touch /usr/agentboxx_ro_test 2>&1 || echo READ_ONLY_USR; "
                "echo bad >> /etc/nsswitch.conf 2>&1 || echo READ_ONLY_ETC",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertIn("READ_ONLY_USR", res.stdout)
        self.assertIn("READ_ONLY_ETC", res.stdout)
        self.assertFalse(Path("/usr/agentboxx_ro_test").exists())

    def test_proc_and_pid_namespace_hide_host_processes(self) -> None:
        host_pid = str(os.getpid())
        env = os.environ.copy()
        env["AGENTBOXX_PARENT_SECRET"] = "PARENT_PROC_SECRET_999"

        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                (
                    f'test ! -d "/proc/{host_pid}" '
                    "&& ! grep -qa PARENT_PROC_SECRET_999 /proc/[0-9]*/environ 2>/dev/null"
                ),
            ],
            env=env,
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"Host PID or secret leaked via /proc: {res.stderr}")

    def test_env_cleared_unless_explicitly_allowed(self) -> None:
        env = os.environ.copy()
        env["AWS_SECRET_ACCESS_KEY"] = "secret-aws-key"
        env["AGENTBOXX_ALLOWED_VAR"] = "allowed-value-123"
        env["AGENTBOXX_DENIED_VAR"] = "denied-value-456"

        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--allow-env",
                "AGENTBOXX_ALLOWED_VAR",
                "--",
                "/bin/sh",
                "-c",
                (
                    'test -z "${AWS_SECRET_ACCESS_KEY:-}" '
                    '&& test -z "${AGENTBOXX_DENIED_VAR:-}" '
                    '&& printf "%s" "$AGENTBOXX_ALLOWED_VAR"'
                ),
            ],
            env=env,
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertEqual(res.stdout, "allowed-value-123")

    def test_allow_env_rejects_home_and_invalid_names(self) -> None:
        res_home = run_agentboxx(
            ["run", str(self.project), "--allow-env", "HOME", "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_home.returncode, 0)
        self.assertIn("HOME", res_home.stderr)

        res_bad = run_agentboxx(
            ["run", str(self.project), "--allow-env", "BAD=NAME", "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertIn("Invalid environment variable name", res_bad.stderr)

    def test_network_is_isolated(self) -> None:
        host_netns = os.readlink("/proc/self/ns/net")
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "/bin/sh",
                "-c",
                "readlink /proc/self/ns/net; echo '---DEV---'; cat /proc/net/dev; echo '---ROUTE---'; cat /proc/net/route",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        netns_part, rest = res.stdout.split("---DEV---\n", 1)
        dev_part, route_part = rest.split("---ROUTE---\n", 1)

        self.assertNotEqual(netns_part.strip(), host_netns)
        ifaces = {
            line.split(":", 1)[0].strip()
            for line in dev_part.splitlines()[2:]
            if ":" in line
        }
        self.assertEqual(ifaces - {"lo", "sit0"}, set())
        routes = [line.strip() for line in route_part.splitlines()[1:] if line.strip()]
        self.assertEqual(routes, [])

    def test_fail_closed_when_bwrap_missing_never_runs_command(self) -> None:
        marker = self.base / "host_pwned_missing.txt"
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--bwrap",
                str(self.base / "does-not-exist-bwrap"),
                "--",
                "/bin/sh",
                "-c",
                f'touch "{marker}"',
            ],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("refuses to run commands unprotected", res.stderr)
        self.assertFalse(marker.exists(), "Command ran on host despite missing bwrap!")

    def test_fail_closed_when_bwrap_blocked_by_apparmor(self) -> None:
        fake_bwrap = self.base / "fake_bwrap"
        fake_bwrap.write_text(
            "#!/bin/sh\n"
            "echo 'bwrap: setting up uid map: Permission denied' >&2\n"
            "exit 1\n",
            encoding="utf-8",
        )
        fake_bwrap.chmod(fake_bwrap.stat().st_mode | stat.S_IXUSR)

        marker = self.base / "host_pwned_apparmor.txt"
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--bwrap",
                str(fake_bwrap),
                "--",
                "/bin/sh",
                "-c",
                f'touch "{marker}"',
            ],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("AppArmor", res.stderr)
        self.assertIn("refuses to run commands unprotected", res.stderr)
        self.assertFalse(marker.exists(), "Command ran on host despite failed bwrap!")

    def test_fail_closed_when_bwrap_not_on_path(self) -> None:
        env = {"PATH": "", "AGENTBOXX_HOME": str(self.data_home)}
        res = run_agentboxx(
            ["run", str(self.project), "--", "/bin/true"],
            env=env,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("bwrap", res.stderr)
        self.assertIn("refuses to run commands unprotected", res.stderr)

    def test_invalid_project_and_missing_command_rejected(self) -> None:
        res_missing = run_agentboxx(
            ["run", str(self.base / "nope"), "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_missing.returncode, 0)

        file_path = self.base / "not_a_dir.txt"
        file_path.write_text("hi", encoding="utf-8")
        res_file = run_agentboxx(
            ["run", str(file_path), "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_file.returncode, 0)

        res_no_cmd = run_agentboxx(
            ["run", str(self.project)],
            data_home=self.data_home,
        )
        self.assertEqual(res_no_cmd.returncode, 2)

    def test_refuses_fifo_in_project(self) -> None:
        os.mkfifo(self.project / "pipe_file")
        res = run_agentboxx(
            ["run", str(self.project), "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("special file", res.stderr)

    def test_refuses_copying_folder_containing_session_storage(self) -> None:
        nested_data = self.project / ".agentboxx"
        nested_data.mkdir()
        res = run_agentboxx(
            ["run", str(self.project), "--", "/bin/true"],
            data_home=nested_data,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("session storage", res.stderr)

    def test_exit_code_passthrough_and_session_cleanup(self) -> None:
        res = run_agentboxx(
            ["run", str(self.project), "--rm", "--", "/bin/sh", "-c", "exit 42"],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 42)
        sessions_dir = self.data_home / "sessions"
        self.assertEqual(list(sessions_dir.iterdir()), [])

    def test_keep_session_preserves_copy_and_command_flags_verbatim(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--keep-session",
                "--",
                "/bin/sh",
                "-c",
                "echo saved > /workspace/kept.txt && printf '%s' '--allow-env FOO'",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertEqual(res.stdout, "--allow-env FOO")
        match = re.search(r"copy at (\S+)", res.stderr)
        self.assertIsNotNone(match, f"Expected session path in stderr: {res.stderr}")
        kept_path = Path(match.group(1)) / "kept.txt"
        self.assertTrue(kept_path.exists())
        self.assertEqual(kept_path.read_text(encoding="utf-8"), "saved\n")
        self.assertFalse((self.project / "kept.txt").exists())

    def test_python_runs_inside_sandbox(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--",
                "python3",
                "-c",
                "import pathlib; print(pathlib.Path('/workspace/README.md').read_text().strip())",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res.returncode, 0, f"stderr: {res.stderr}")
        self.assertEqual(res.stdout.strip(), "hello world")


if __name__ == "__main__":
    unittest.main(verbosity=2)
