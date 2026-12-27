"""Phase 5 automated tests for the lightweight tkinter desktop app."""

from pathlib import Path
import os
import sys
import tempfile
import time
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentboxx import cli, core, gui  # noqa: E402
from agentboxx.agents import ensure_agent_home  # noqa: E402
from agentboxx.changes import take_snapshot  # noqa: E402


class TestPhase5GUI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="agentboxx-p5-")
        self.base = Path(self._tmp.name)
        self.data_home = self.base / "agentboxx_data"
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "note.txt").write_text("original\n", encoding="utf-8")
        self.outside_secret = self.base / "outside_secret.txt"
        self.outside_secret.write_text("KEEP_OUTSIDE", encoding="utf-8")

        self.errors: list[tuple[str, str]] = []
        self.confirm_answer = True
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._tmp.cleanup()

    def _make_app(self, *, bwrap_path: str | None = None, async_run: bool = False) -> gui.AgentBoxxApp:
        return gui.AgentBoxxApp(
            self.root,
            data_root=self.data_home,
            bwrap_path=bwrap_path,
            confirm_fn=lambda _t, _m: self.confirm_answer,
            error_fn=lambda t, m: self.errors.append((t, m)),
            async_run=async_run,
        )

    def test_cli_and_gui_share_same_core_functions(self) -> None:
        for fn_name in (
            "run_session",
            "launch_agent_session",
            "diff_session",
            "apply_session",
            "discard_session",
            "undo_session",
        ):
            self.assertIs(getattr(cli, fn_name), getattr(core, fn_name))
            self.assertIs(getattr(gui, fn_name), getattr(core, fn_name))

    def test_full_beginner_flow_start_diff_apply_undo(self) -> None:
        before = take_snapshot(self.project)
        app = self._make_app()

        # Initially nothing to review or undo.
        self.assertEqual(str(app.diff_btn["state"]), "disabled")
        self.assertEqual(str(app.apply_btn["state"]), "disabled")
        self.assertEqual(str(app.discard_btn["state"]), "disabled")
        self.assertEqual(str(app.undo_btn["state"]), "disabled")

        app.folder_var.set(str(self.project))
        app.command_var.set("/bin/sh -c 'echo edited > note.txt && echo added > new.txt'")
        app.start_btn.invoke()

        self.assertEqual(self.errors, [])
        self.assertIsNotNone(app.open_session_id)
        self.assertEqual(str(app.diff_btn["state"]), "normal")
        self.assertEqual(str(app.apply_btn["state"]), "normal")
        self.assertEqual(str(app.discard_btn["state"]), "normal")
        # Original untouched before Apply.
        self.assertEqual(take_snapshot(self.project), before)

        # See changes.
        app.diff_btn.invoke()
        diff_text = app.get_output_text()
        self.assertIn("M  note.txt", diff_text)
        self.assertIn("A  new.txt", diff_text)

        # Apply.
        app.apply_btn.invoke()
        self.assertEqual(self.errors, [])
        self.assertEqual((self.project / "note.txt").read_text(encoding="utf-8"), "edited\n")
        self.assertEqual((self.project / "new.txt").read_text(encoding="utf-8"), "added\n")
        self.assertEqual(str(app.undo_btn["state"]), "normal")
        self.assertEqual(str(app.apply_btn["state"]), "disabled")

        # Undo restores exact snapshot.
        app.undo_btn.invoke()
        self.assertEqual(self.errors, [])
        self.assertEqual(take_snapshot(self.project), before)
        self.assertEqual(str(app.undo_btn["state"]), "disabled")

    def test_discard_flow_leaves_original_untouched(self) -> None:
        before = take_snapshot(self.project)
        app = self._make_app()
        app.folder_var.set(str(self.project))
        app.command_var.set("/bin/sh -c 'rm -rf * && echo gone > x.txt'")
        app.start_btn.invoke()

        sid = app.open_session_id
        self.assertIsNotNone(sid)
        app.discard_btn.invoke()
        self.assertEqual(self.errors, [])
        self.assertIsNone(app.open_session_id)
        self.assertFalse((self.data_home / "sessions" / sid).exists())
        self.assertEqual(take_snapshot(self.project), before)

    def test_agent_mode_warns_and_runs_stub_agent(self) -> None:
        before = take_snapshot(self.project)
        agent_home = ensure_agent_home("claude", data_root=self.data_home)
        stub = agent_home / ".local" / "bin" / "claude"
        stub.write_text(
            "#!/bin/sh\necho from_gui_agent > /workspace/note.txt\necho AGENT_RAN\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)

        app = self._make_app()
        app.folder_var.set(str(self.project))
        app.mode_var.set("agent")
        app.agent_var.set("claude")
        app._on_mode_change()

        self.assertTrue(app.network_var.get())
        self.assertIn("Cloud agents need the network", app.network_note_label["text"])
        self.assertIn("Installed", app.agent_status_label["text"])

        app.start_btn.invoke()
        self.assertEqual(self.errors, [])
        output = app.get_output_text()
        self.assertIn("AGENT_RAN", output)
        self.assertIn("CAN READ that login", output)
        self.assertIn("Cloud agents need the network", output)
        self.assertEqual(take_snapshot(self.project), before)

        app.apply_btn.invoke()
        self.assertEqual((self.project / "note.txt").read_text(encoding="utf-8"), "from_gui_agent\n")
        app.undo_btn.invoke()
        self.assertEqual(take_snapshot(self.project), before)

    def test_fail_closed_missing_bwrap_shows_error_and_never_runs_command(self) -> None:
        marker = self.base / "host_pwned_gui.txt"
        app = self._make_app(bwrap_path=str(self.base / "no-such-bwrap"))
        app.folder_var.set(str(self.project))
        app.command_var.set(f"/bin/sh -c 'touch {marker}'")
        app.start_btn.invoke()

        self.assertFalse(marker.exists())
        self.assertEqual(len(self.errors), 1)
        self.assertIn("refuses to run commands unprotected", self.errors[0][1])
        self.assertEqual(str(app.start_btn["state"]), "normal")

    def test_apply_blocks_symlink_escape_in_gui(self) -> None:
        app = self._make_app()
        app.folder_var.set(str(self.project))
        app.command_var.set(f"/bin/sh -c 'ln -s {self.outside_secret} evil && echo x > safe.txt'")
        app.start_btn.invoke()

        app.apply_btn.invoke()
        self.assertEqual(len(self.errors), 1)
        self.assertIn("unsafe symlink", self.errors[0][1].lower())
        self.assertFalse((self.project / "evil").exists())
        self.assertFalse((self.project / "safe.txt").exists())
        self.assertEqual(self.outside_secret.read_text(encoding="utf-8"), "KEEP_OUTSIDE")

    def test_async_start_updates_ui_via_main_loop(self) -> None:
        app = self._make_app(async_run=True)
        app.folder_var.set(str(self.project))
        app.command_var.set("/bin/sh -c 'echo async_done > note.txt && echo HI_ASYNC'")
        app.start_btn.invoke()

        deadline = time.monotonic() + 5.0
        while app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.02)

        self.assertFalse(app.busy, "GUI stayed busy past timeout")
        self.assertEqual(self.errors, [])
        self.assertIsNotNone(app.open_session_id)
        self.assertIn("HI_ASYNC", app.get_output_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
