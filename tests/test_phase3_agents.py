"""Phase 3 functional and isolation tests for agent install, login, and launch."""

from pathlib import Path
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentboxx.agents import (  # noqa: E402
    AGENT_REGISTRY,
    AgentError,
    build_install_command,
    ensure_agent_home,
    validate_installer_url,
)
from agentboxx.changes import take_snapshot  # noqa: E402
from agentboxx.sandbox import build_bwrap_command, run_in_sandbox  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_agentboxx(
    args: list[str],
    *,
    data_home: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy() if env is None else env.copy()
    run_env["AGENTBOXX_HOME"] = str(data_home)
    return subprocess.run(
        [sys.executable, "-m", "agentboxx", *args],
        cwd=REPO_ROOT,
        env=run_env,
        capture_output=True,
        text=True,
    )


def extract_session_id(stderr: str) -> str:
    match = re.search(r"session ([0-9a-f]{12})", stderr)
    assert match is not None, f"Could not find session ID in stderr: {stderr!r}"
    return match.group(1)


def install_stub_agent(data_home: Path, agent_name: str, binary_name: str, script: str) -> Path:
    agent_home = ensure_agent_home(agent_name, data_root=data_home)
    bin_path = agent_home / ".local" / "bin" / binary_name
    bin_path.write_text(script, encoding="utf-8")
    bin_path.chmod(0o755)
    return agent_home


class TestPhase3Agents(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agentboxx-p3-")
        self.base = Path(self._tmp.name)
        self.data_home = self.base / "agentboxx_data"
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "note.txt").write_text("before\n", encoding="utf-8")
        self.sentinel = self.base / "host_secret.txt"
        self.sentinel.write_text("TOP_SECRET_HOST", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_official_registry_uses_verified_https_installers(self) -> None:
        self.assertIn("claude", AGENT_REGISTRY)
        self.assertIn("agy", AGENT_REGISTRY)
        self.assertEqual(AGENT_REGISTRY["claude"].installer_url, "https://claude.ai/install.sh")
        self.assertEqual(
            AGENT_REGISTRY["agy"].installer_url,
            "https://antigravity.google/cli/install.sh",
        )
        for spec in AGENT_REGISTRY.values():
            validate_installer_url(spec.installer_url)
            validate_installer_url(spec.docs_url)

        for bad_url in ("http://claude.ai/install.sh", "file:///etc/passwd", "https:///no-host"):
            with self.assertRaises(AgentError):
                validate_installer_url(bad_url)

    def test_agents_list_command(self) -> None:
        res = run_agentboxx(["agents"], data_home=self.data_home)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("claude (Claude Code) — not installed", res.stdout)
        self.assertIn("agy (Antigravity CLI) — not installed", res.stdout)
        self.assertIn("https://claude.ai/install.sh", res.stdout)
        self.assertIn("https://antigravity.google/cli/install.sh", res.stdout)
        self.assertIn(str(self.data_home / "agents" / "claude" / "home"), res.stdout)

    def test_install_runs_inside_bwrap_and_isolates_real_home(self) -> None:
        agent_home = ensure_agent_home("claude", data_root=self.data_home)
        self.assertEqual(stat.S_IMODE(agent_home.lstat().st_mode), 0o700)

        # Put a stub `curl` inside agent_home/.local/bin so the real sandboxed
        # build_install_command executes end-to-end without hitting the internet.
        stub_curl = agent_home / ".local" / "bin" / "curl"
        stub_curl.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "while [ $# -gt 0 ]; do\n"
            '  if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi\n'
            "done\n"
            "cat <<'EOF' > \"$out\"\n"
            "#!/bin/sh\n"
            'mkdir -p "$HOME/.local/bin"\n'
            'printf "#!/bin/sh\\necho stub-claude\\n" > "$HOME/.local/bin/claude"\n'
            'chmod +x "$HOME/.local/bin/claude"\n'
            "EOF\n",
            encoding="utf-8",
        )
        stub_curl.chmod(0o755)

        spec = AGENT_REGISTRY["claude"]
        cmd = build_install_command(spec)
        rc = run_in_sandbox(
            None,
            cmd,
            share_net=False,
            home_dir_override=agent_home,
            extra_env=dict(spec.extra_env),
            include_agent_bin=True,
        )
        self.assertEqual(rc, 0)
        installed_bin = agent_home / ".local" / "bin" / "claude"
        self.assertTrue(installed_bin.is_file())
        self.assertFalse((Path.home() / ".local" / "bin" / "claude").exists() and str(self.base) in str(Path.home()))

    def test_login_warns_stores_token_in_agentboxx_and_mounts_no_project(self) -> None:
        agent_home = install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            (
                "#!/bin/sh\n"
                'test ! -e /workspace || { echo "WORKSPACE_SHOULD_NOT_EXIST" >&2; exit 9; }\n'
                'test "$1" = "auth" && test "$2" = "login" || exit 8\n'
                'mkdir -p "$HOME/.claude"\n'
                'printf "fake-claude-token" > "$HOME/.claude/token"\n'
                "echo LOGIN_OK\n"
            ),
        )

        res = run_agentboxx(["login", "claude"], data_home=self.data_home)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("LOGIN_OK", res.stdout)
        self.assertIn("CAN READ that login", res.stderr)
        self.assertIn("network", res.stderr.lower())
        self.assertIn(str(agent_home), res.stderr)
        self.assertEqual((agent_home / ".claude" / "token").read_text(encoding="utf-8"), "fake-claude-token")

    def test_cross_agent_login_isolation(self) -> None:
        claude_home = install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            "#!/bin/sh\necho claude\n",
        )
        (claude_home / ".claude").mkdir(exist_ok=True)
        (claude_home / ".claude" / "token").write_text("CLAUDE_ONLY_TOKEN", encoding="utf-8")

        agy_home = install_stub_agent(
            self.data_home,
            "agy",
            "agy",
            (
                "#!/bin/sh\n"
                'test ! -e "$HOME/.claude/token" '
                f'&& test ! -e "{claude_home / ".claude" / "token"}" '
                "&& echo ISOLATED\n"
            ),
        )
        self.assertNotEqual(claude_home, agy_home)

        res = run_agentboxx(["launch", "agy", str(self.project), "--rm"], data_home=self.data_home)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("ISOLATED", res.stdout)

    def test_launch_end_to_end_diff_apply_undo_and_args_passthrough(self) -> None:
        before = take_snapshot(self.project)
        install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            (
                "#!/bin/sh\n"
                'printf "args:%s\\n" "$*"\n'
                'echo "from agent" > /workspace/note.txt\n'
                'echo "created" > /workspace/agent_out.txt\n'
            ),
        )

        res_launch = run_agentboxx(
            ["launch", "claude", str(self.project), "--", "--print", "fix bug"],
            data_home=self.data_home,
        )
        self.assertEqual(res_launch.returncode, 0, res_launch.stderr)
        self.assertIn("args:--print fix bug", res_launch.stdout)
        self.assertIn("CAN READ that login", res_launch.stderr)
        sid = extract_session_id(res_launch.stderr)

        # Original folder is untouched before apply.
        self.assertEqual(take_snapshot(self.project), before)

        res_diff = run_agentboxx(["diff", sid], data_home=self.data_home)
        self.assertEqual(res_diff.returncode, 0, res_diff.stderr)
        self.assertIn("M  note.txt", res_diff.stdout)
        self.assertIn("A  agent_out.txt", res_diff.stdout)

        res_apply = run_agentboxx(["apply", sid], data_home=self.data_home)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertEqual((self.project / "note.txt").read_text(encoding="utf-8"), "from agent\n")
        self.assertEqual((self.project / "agent_out.txt").read_text(encoding="utf-8"), "created\n")

        res_undo = run_agentboxx(["undo", sid], data_home=self.data_home)
        self.assertEqual(res_undo.returncode, 0, res_undo.stderr)
        self.assertEqual(take_snapshot(self.project), before)

    def test_launch_with_network_still_isolates_home_proc_usr_and_env(self) -> None:
        real_home = os.path.expanduser("~")
        host_pid = str(os.getpid())
        install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            (
                "#!/bin/sh\n"
                "set -e\n"
                f'test ! -e "{real_home}"\n'
                f'test ! -e "{self.sentinel}"\n'
                f'test ! -e "{self.project}"\n'
                f'test ! -d "/proc/{host_pid}"\n'
                'test -z "${AWS_SECRET_ACCESS_KEY:-}"\n'
                '! grep -qa SECRET_LAUNCH_VAL /proc/[0-9]*/environ 2>/dev/null\n'
                '! touch /usr/agentboxx_agent_ro 2>/dev/null\n'
                '! (echo bad >> /etc/resolv.conf) 2>/dev/null\n'
                'test -r /etc/resolv.conf\n'
                'echo SANDBOX_OK\n'
            ),
        )

        env = os.environ.copy()
        env["AWS_SECRET_ACCESS_KEY"] = "SECRET_LAUNCH_VAL"
        res = run_agentboxx(
            ["launch", "claude", str(self.project), "--rm"],
            data_home=self.data_home,
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("SANDBOX_OK", res.stdout)
        self.assertFalse(Path("/usr/agentboxx_agent_ro").exists())

    def test_run_stays_offline_while_launch_shares_net(self) -> None:
        host_netns = os.readlink("/proc/self/ns/net")
        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--rm",
                "--",
                "/bin/sh",
                "-c",
                "readlink /proc/self/ns/net; test ! -e /etc/resolv.conf",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        self.assertNotEqual(res_run.stdout.strip(), host_netns)

        install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            "#!/bin/sh\nreadlink /proc/self/ns/net\n",
        )
        res_launch = run_agentboxx(
            ["launch", "claude", str(self.project), "--rm"],
            data_home=self.data_home,
        )
        self.assertEqual(res_launch.returncode, 0, res_launch.stderr)
        self.assertEqual(res_launch.stdout.strip(), host_netns)

    def test_uninstalled_agent_and_missing_bwrap_fail_closed(self) -> None:
        res_login = run_agentboxx(["login", "claude"], data_home=self.data_home)
        self.assertNotEqual(res_login.returncode, 0)
        self.assertIn("agentboxx install claude", res_login.stderr)

        res_launch = run_agentboxx(["launch", "agy", str(self.project)], data_home=self.data_home)
        self.assertNotEqual(res_launch.returncode, 0)
        self.assertIn("agentboxx install agy", res_launch.stderr)

        marker = self.base / "host_pwned.txt"
        install_stub_agent(
            self.data_home,
            "claude",
            "claude",
            f'#!/bin/sh\ntouch "{marker}"\n',
        )
        for subcmd in (
            ["install", "claude", "--bwrap", str(self.base / "missing-bwrap")],
            ["login", "claude", "--bwrap", str(self.base / "missing-bwrap")],
            ["launch", "claude", str(self.project), "--bwrap", str(self.base / "missing-bwrap")],
        ):
            res = run_agentboxx(subcmd, data_home=self.data_home)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("refuses to run commands unprotected", res.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
