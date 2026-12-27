"""Phase 4 tests for network on/off switch, memory/CPU limits, and session logging."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentboxx.agents import ensure_agent_home  # noqa: E402
from agentboxx.limits import (  # noqa: E402
    LimitError,
    ResourceLimits,
    parse_cpu_quota,
    parse_cpu_seconds,
    parse_memory_limit,
    resolve_limit_plan,
    wrap_with_systemd_scope,
)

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


class _PingHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = b"PONG_FROM_HOST"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class TestPhase4Limits(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agentboxx-p4-")
        self.base = Path(self._tmp.name)
        self.data_home = self.base / "agentboxx_data"
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "hello.txt").write_text("hi\n", encoding="utf-8")
        self.sentinel = self.base / "host_secret.txt"
        self.sentinel.write_text("SECRET_OUTSIDE", encoding="utf-8")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _PingHandler)
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_network_off_blocks_host_loopback_http(self) -> None:
        probe = (
            "import urllib.request; "
            f"urllib.request.urlopen('http://127.0.0.1:{self.port}/', timeout=2).read()"
        )
        res = run_agentboxx(
            ["run", str(self.project), "--network", "off", "--rm", "--", "python3", "-c", probe],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0, "Expected network off to block HTTP request")

    def test_network_on_warns_reaches_host_http_and_keeps_isolation(self) -> None:
        real_home = os.path.expanduser("~")
        host_pid = str(os.getpid())
        probe = (
            "import os, pathlib, urllib.request; "
            f"assert not pathlib.Path({real_home!r}).exists(); "
            f"assert not pathlib.Path({str(self.sentinel)!r}).exists(); "
            f"assert not pathlib.Path('/proc/{host_pid}').exists(); "
            "assert 'AWS_SECRET_ACCESS_KEY' not in os.environ; "
            f"print(urllib.request.urlopen('http://127.0.0.1:{self.port}/', timeout=2).read().decode())"
        )
        env = os.environ.copy()
        env["AWS_SECRET_ACCESS_KEY"] = "DO_NOT_LEAK_ENV"
        res = run_agentboxx(
            ["run", str(self.project), "--network", "on", "--rm", "--", "python3", "-c", probe],
            data_home=self.data_home,
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "PONG_FROM_HOST")
        self.assertIn("Cloud agents need the network", res.stderr)
        self.assertIn("can be sent out", res.stderr)

    def test_launch_with_network_off_warns_and_blocks_http(self) -> None:
        agent_home = ensure_agent_home("claude", data_root=self.data_home)
        stub = agent_home / ".local" / "bin" / "claude"
        stub.write_text(
            "#!/bin/sh\n"
            f"python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{self.port}/', timeout=2)\"\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)

        res = run_agentboxx(
            ["launch", "claude", str(self.project), "--network", "off", "--rm"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Network is OFF", res.stderr)
        self.assertIn("need the network", res.stderr)

    def test_memory_limit_allows_small_alloc_and_blocks_large_alloc(self) -> None:
        res_small = run_agentboxx(
            [
                "run",
                str(self.project),
                "--memory",
                "64M",
                "--rm",
                "--",
                "python3",
                "-c",
                "b = bytearray(1 * 1024 * 1024); print('SMALL_OK', len(b))",
            ],
            data_home=self.data_home,
        )
        self.assertEqual(res_small.returncode, 0, res_small.stderr)
        self.assertIn("SMALL_OK", res_small.stdout)

        res_big = run_agentboxx(
            [
                "run",
                str(self.project),
                "--memory",
                "64M",
                "--rm",
                "--",
                "python3",
                "-c",
                "b = bytearray(200 * 1024 * 1024); print('BIG_OK', len(b))",
            ],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_big.returncode, 0, "Expected 200 MB alloc to fail under 64M limit")
        self.assertNotIn("BIG_OK", res_big.stdout)

    def test_cpu_seconds_limit_stops_busy_loop(self) -> None:
        res = run_agentboxx(
            [
                "run",
                str(self.project),
                "--cpu-seconds",
                "1",
                "--rm",
                "--",
                "python3",
                "-c",
                "x = 0\nwhile True:\n    x += 1\n",
            ],
            data_home=self.data_home,
        )
        self.assertNotEqual(res.returncode, 0, "Expected busy loop to be killed by CPU limit")
        self.assertIn(res.returncode, (-24, 152, -9, 137))
        self.assertIn("CPU time limit reached", res.stderr)

    def test_limit_parsing_and_cpu_quota_fail_closed(self) -> None:
        self.assertEqual(parse_memory_limit("64M"), 64 * 1024**2)
        self.assertEqual(parse_memory_limit("1G"), 1024**3)
        self.assertEqual(parse_memory_limit("512K"), 512 * 1024)
        self.assertEqual(parse_cpu_seconds("3"), 3)
        self.assertEqual(parse_cpu_quota("50%"), 50)
        self.assertEqual(parse_cpu_quota("200%"), 200)

        for bad_mem in ("0", "-10M", "abc", "1.5G", ""):
            with self.assertRaises(LimitError):
                parse_memory_limit(bad_mem)
        for bad_cpu in ("0", "-1", "fast"):
            with self.assertRaises(LimitError):
                parse_cpu_seconds(bad_cpu)
        for bad_quota in ("0%", "-5%", "half"):
            with self.assertRaises(LimitError):
                parse_cpu_quota(bad_quota)

        with self.assertRaises(LimitError) as ctx:
            resolve_limit_plan(ResourceLimits(cpu_quota_percent=50), has_systemd_user=False)
        self.assertIn("will not silently ignore", str(ctx.exception))

        limits = ResourceLimits(memory_bytes=128 * 1024**2, cpu_quota_percent=50)
        plan = resolve_limit_plan(limits, has_systemd_user=True)
        wrapped = wrap_with_systemd_scope(
            ["/usr/bin/bwrap", "--", "/bin/true"],
            limits,
            plan,
            sandbox_env={"HOME": "/home/agent", "PATH": "/usr/bin:/bin"},
        )
        self.assertEqual(wrapped[0], "systemd-run")
        self.assertIn("MemoryMax=134217728", wrapped)
        self.assertIn("CPUQuota=50%", wrapped)
        self.assertIn("-i", wrapped)
        self.assertIn("HOME=/home/agent", wrapped)
        self.assertEqual(wrapped[-3:], ["/usr/bin/bwrap", "--", "/bin/true"])

        # Also verify CLI rejects invalid limits cleanly.
        res_bad = run_agentboxx(
            ["run", str(self.project), "--memory", "not-a-size", "--", "/bin/true"],
            data_home=self.data_home,
        )
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertIn("Invalid memory limit", res_bad.stderr)

    def test_session_log_records_lifecycle_with_0600_and_no_secret_values(self) -> None:
        secret_value = "SUPER_SECRET_TOKEN_XYZ_987"
        env = os.environ.copy()
        env["MY_API_TOKEN"] = secret_value

        res_run = run_agentboxx(
            [
                "run",
                str(self.project),
                "--memory",
                "128M",
                "--cpu-seconds",
                "5",
                "--allow-env",
                "MY_API_TOKEN",
                "--",
                "/bin/sh",
                "-c",
                "echo updated > hello.txt",
            ],
            data_home=self.data_home,
            env=env,
        )
        self.assertEqual(res_run.returncode, 0, res_run.stderr)
        sid = extract_session_id(res_run.stderr)

        log_file = self.data_home / "sessions" / sid / "session.log"
        self.assertTrue(log_file.is_file())
        self.assertEqual(stat.S_IMODE(log_file.lstat().st_mode), 0o600)

        self.assertEqual(run_agentboxx(["diff", sid], data_home=self.data_home).returncode, 0)
        self.assertEqual(run_agentboxx(["apply", sid], data_home=self.data_home).returncode, 0)
        self.assertEqual(run_agentboxx(["undo", sid], data_home=self.data_home).returncode, 0)

        res_log_json = run_agentboxx(["log", sid, "--json"], data_home=self.data_home)
        self.assertEqual(res_log_json.returncode, 0, res_log_json.stderr)
        self.assertNotIn(secret_value, res_log_json.stdout)
        self.assertIn("MY_API_TOKEN", res_log_json.stdout)

        events = [json.loads(line) for line in res_log_json.stdout.splitlines() if line.strip()]
        event_names = [e["event"] for e in events]
        self.assertEqual(
            event_names,
            ["session_created", "run_started", "run_finished", "diff_viewed", "applied", "undone"],
        )
        run_started = events[1]
        self.assertEqual(run_started["network"], "off")
        self.assertEqual(run_started["memory_bytes"], 128 * 1024**2)
        self.assertEqual(run_started["cpu_seconds"], 5)
        self.assertEqual(run_started["cpu_seconds_backend"], "rlimit-cpu")
        self.assertIn(run_started["memory_backend"], ("cgroup-v2", "rlimit-as"))

        res_log_text = run_agentboxx(["log", sid], data_home=self.data_home)
        self.assertEqual(res_log_text.returncode, 0, res_log_text.stderr)
        self.assertIn("run_started", res_log_text.stdout)
        self.assertIn("undone", res_log_text.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
