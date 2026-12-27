"""Phase 0 automated checks for bubblewrap, user namespaces, and AppArmor."""

from pathlib import Path
import os
import shutil
import stat
import subprocess
import tempfile
import unittest


def base_bwrap_cmd(bwrap_bin: str) -> list[str]:
    return [
        bwrap_bin,
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
    ]


def read_sysctl(path: str) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return f"unreadable ({exc})"


class TestBubblewrapEnvironment(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bwrap = shutil.which("bwrap")

    def test_bwrap_installed(self) -> None:
        self.assertIsNotNone(
            self.bwrap,
            "bubblewrap (bwrap) is not installed; AgentBoxx must refuse to run without it.",
        )

    def test_bwrap_is_not_setuid_root(self) -> None:
        self.assertIsNotNone(self.bwrap)
        mode = os.stat(self.bwrap).st_mode
        self.assertEqual(
            mode & stat.S_ISUID,
            0,
            f"{self.bwrap} is setuid root; prefer unprivileged user namespaces.",
        )

    def test_user_namespaces_available(self) -> None:
        max_userns = read_sysctl("/proc/sys/user/max_user_namespaces")
        apparmor_restrict = read_sysctl(
            "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
        )
        unprivileged_clone = read_sysctl("/proc/sys/kernel/unprivileged_userns_clone")

        if max_userns is not None and max_userns.isdigit():
            self.assertGreater(
                int(max_userns),
                0,
                "user.max_user_namespaces is 0; unprivileged bwrap cannot start.",
            )

        if apparmor_restrict == "1":
            # On Ubuntu 24.04+, AppArmor intentionally blocks raw `unshare`
            # while allowing profiled /usr/bin/bwrap to create user namespaces.
            self.assertIsNotNone(self.bwrap)
            res = subprocess.run(
                base_bwrap_cmd(self.bwrap) + ["/usr/bin/true"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                res.returncode,
                0,
                (
                    "bwrap failed under Ubuntu AppArmor restriction "
                    f"(apparmor_restrict={apparmor_restrict}): {res.stderr.strip()}"
                ),
            )
            return

        res = subprocess.run(
            ["unshare", "--user", "--pid", "--fork", "--mount-proc", "true"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            res.returncode,
            0,
            (
                "Unprivileged user namespace creation failed "
                f"(apparmor_restrict={apparmor_restrict}, "
                f"unprivileged_userns_clone={unprivileged_clone}): {res.stderr.strip()}"
            ),
        )

    def test_smoke_sandbox_blocks_host_home_and_sentinel(self) -> None:
        self.assertIsNotNone(self.bwrap)
        real_home = os.path.expanduser("~")
        with tempfile.TemporaryDirectory(prefix="agentboxx-p0-") as tmp:
            sentinel = Path(tmp) / "host_secret.txt"
            sentinel.write_text("do-not-read", encoding="utf-8")

            cmd = base_bwrap_cmd(self.bwrap) + [
                "/bin/sh",
                "-c",
                f'test ! -e "{real_home}" && test ! -e "{sentinel}"',
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(
                res.returncode,
                0,
                f"Host home or sentinel leaked into sandbox: {res.stderr}",
            )

    def test_smoke_sandbox_usr_is_read_only(self) -> None:
        self.assertIsNotNone(self.bwrap)
        cmd = base_bwrap_cmd(self.bwrap) + [
            "/bin/sh",
            "-c",
            "touch /usr/agentboxx_escape_test 2>&1",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0, "Expected /usr to be read-only inside bwrap")
        self.assertFalse(Path("/usr/agentboxx_escape_test").exists())

    def test_smoke_sandbox_clears_env_secrets(self) -> None:
        self.assertIsNotNone(self.bwrap)
        env = os.environ.copy()
        env["AGENTBOXX_TEST_SECRET"] = "top-secret-value"

        cmd = base_bwrap_cmd(self.bwrap) + [
            "/bin/sh",
            "-c",
            'test -z "${AGENTBOXX_TEST_SECRET:-}"',
        ]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertEqual(
            res.returncode,
            0,
            f"Secret environment variable leaked into sandbox: {res.stderr}",
        )

    def test_smoke_sandbox_unshares_network(self) -> None:
        self.assertIsNotNone(self.bwrap)
        host_netns = os.readlink("/proc/self/ns/net")
        cmd = base_bwrap_cmd(self.bwrap) + [
            "/bin/sh",
            "-c",
            "readlink /proc/self/ns/net; echo '---DEV---'; cat /proc/net/dev; echo '---ROUTE---'; cat /proc/net/route",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Could not inspect network state: {res.stderr}")
        netns_part, rest = res.stdout.split("---DEV---\n", 1)
        dev_part, route_part = rest.split("---ROUTE---\n", 1)

        sandbox_netns = netns_part.strip()
        self.assertNotEqual(
            sandbox_netns,
            host_netns,
            f"Sandbox shares host network namespace: {sandbox_netns}",
        )

        interfaces = {
            line.split(":", 1)[0].strip()
            for line in dev_part.splitlines()[2:]
            if ":" in line
        }
        # Some kernels auto-create the inactive IPv6-in-IPv4 sit0 tunnel in every new netns.
        unexpected = interfaces - {"lo", "sit0"}
        self.assertEqual(
            unexpected,
            set(),
            f"Unexpected network interfaces visible inside sandbox: {sorted(unexpected)}",
        )

        routes = [line.strip() for line in route_part.splitlines()[1:] if line.strip()]
        self.assertEqual(
            routes,
            [],
            f"Unexpected routes present inside isolated sandbox: {routes}",
        )

    def test_missing_bwrap_fails_closed(self) -> None:
        with self.assertRaises(FileNotFoundError):
            subprocess.run(base_bwrap_cmd("/nonexistent/bwrap") + ["/bin/true"], check=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
