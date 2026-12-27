"""Phase 6 tests for release files, one-line installer, demo script, and CI config."""

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPhase6Release(unittest.TestCase):
    def test_required_release_files_exist_and_contain_key_content(self) -> None:
        required = (
            "README.md",
            "LICENSE",
            "SECURITY.md",
            "CONTRIBUTING.md",
            ".gitignore",
            "install.sh",
            "scripts/record_demo.sh",
            ".github/workflows/ci.yml",
        )
        for rel in required:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing release file: {rel}")

        license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Honest Limits", readme_text)
        self.assertIn("Shared Linux kernel", readme_text)
        self.assertIn("install.sh", readme_text)
        self.assertIn("record_demo.sh", readme_text)

        security_text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("GitHub Security Advisories", security_text)
        self.assertIn("does NOT", security_text)

        ci_text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("bubblewrap", ci_text)
        self.assertIn("unittest discover", ci_text)

    def test_shell_scripts_syntax_valid(self) -> None:
        for script in ("install.sh", "scripts/record_demo.sh"):
            res = subprocess.run(
                ["bash", "-n", str(REPO_ROOT / script)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"{script} syntax error: {res.stderr}")

    def test_installer_clean_machine_simulation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentboxx-clean-") as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            project = base / "project"
            project.mkdir()
            (project / "keep.txt").write_text("safe\n", encoding="utf-8")

            env = os.environ.copy()
            env["HOME"] = str(fake_home)
            env["XDG_DATA_HOME"] = str(fake_home / ".local" / "share")
            env["AGENTBOXX_SRC"] = str(REPO_ROOT)

            res = subprocess.run(
                ["bash", str(REPO_ROOT / "install.sh")],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")

            launcher = fake_home / ".local" / "bin" / "agentboxx"
            self.assertTrue(launcher.is_file())
            self.assertTrue(os.access(launcher, os.X_OK))

            # Run installed CLI from outside the repo with NO PYTHONPATH set!
            run_env = {
                "HOME": str(fake_home),
                "XDG_DATA_HOME": str(fake_home / ".local" / "share"),
                "PATH": f"{fake_home / '.local' / 'bin'}:/usr/bin:/bin",
            }
            ver = subprocess.run([str(launcher), "--version"], cwd=base, env=run_env, capture_output=True, text=True)
            self.assertEqual(ver.returncode, 0, ver.stderr)
            self.assertIn("agentboxx 0.1.0", ver.stdout)

            agents = subprocess.run([str(launcher), "agents"], cwd=base, env=run_env, capture_output=True, text=True)
            self.assertEqual(agents.returncode, 0, agents.stderr)
            self.assertIn("claude", agents.stdout)
            self.assertIn("agy", agents.stdout)

            box = subprocess.run(
                [str(launcher), "run", str(project), "--rm", "--", "/bin/sh", "-c", "rm -rf /workspace/*"],
                cwd=base,
                env=run_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(box.returncode, 0, box.stderr)
            self.assertEqual((project / "keep.txt").read_text(encoding="utf-8"), "safe\n")

    def test_installer_fails_closed_without_bwrap(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentboxx-nobwrap-") as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            fake_bin = base / "bin"
            fake_bin.mkdir()
            # Provide python3 and basic POSIX tools, intentionally omit bwrap.
            for tool in ("bash", "uname", "python3", "dirname", "mktemp", "rm", "cp", "mv", "mkdir", "chmod"):
                found = shutil.which(tool)
                if found:
                    (fake_bin / tool).symlink_to(found)

            env = {
                "HOME": str(fake_home),
                "PATH": str(fake_bin),
                "AGENTBOXX_SRC": str(REPO_ROOT),
            }
            res = subprocess.run(
                [str(fake_bin / "bash"), str(REPO_ROOT / "install.sh")],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("bubblewrap (bwrap) is not installed", res.stderr)
            self.assertFalse((fake_home / ".local" / "bin" / "agentboxx").exists())

    def test_demo_script_inner_runs_cleanly_on_throwaway_folder(self) -> None:
        res = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "record_demo.sh"), "--run-inner"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("box wiped", res.stdout)
        self.assertIn("hello world", res.stdout)
        self.assertIn("hello agentboxx", res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
