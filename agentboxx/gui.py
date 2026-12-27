"""Lightweight tkinter desktop window for AgentBoxx (uses agentboxx.core)."""

from pathlib import Path
from typing import Any, Callable
import queue
import shlex
import sys
import threading

from . import __version__
from .agents import AGENT_REGISTRY, AgentError, is_agent_installed
from .changes import ChangeError
from .core import (
    RunResult,
    apply_session,
    diff_session,
    discard_session,
    launch_agent_session,
    run_session,
    undo_session,
)
from .limits import LimitError
from .sandbox import SandboxError
from .session import STATUS_APPLIED, STATUS_OPEN, SessionError, load_session

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk
except ImportError as exc:  # pragma: no cover - depends on OS package python3-tk
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    scrolledtext = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = exc
else:
    _TK_IMPORT_ERROR = None


class AgentBoxxApp:
    """Beginner-friendly desktop UI calling the exact same core code as the CLI."""

    def __init__(
        self,
        root: "tk.Tk",
        *,
        data_root: Path | None = None,
        bwrap_path: str | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        error_fn: Callable[[str, str], None] | None = None,
        async_run: bool = True,
    ) -> None:
        self.root = root
        self.data_root = data_root
        self.bwrap_path = bwrap_path
        self.confirm_fn = confirm_fn or (lambda title, msg: messagebox.askyesno(title, msg))
        self.error_fn = error_fn or (lambda title, msg: messagebox.showerror(title, msg))
        self.async_run = async_run

        self.open_session_id: str | None = None
        self.applied_session_id: str | None = None
        self.busy = False
        self._result_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._poll_job: str | None = None

        self.root.title(f"AgentBoxx {__version__} — Safe Coding Sandbox")
        self.root.minsize(720, 500)

        self.folder_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="command")
        self.command_var = tk.StringVar()
        self.agent_var = tk.StringVar(value=sorted(AGENT_REGISTRY)[0])
        self.network_var = tk.BooleanVar(value=False)
        self.memory_var = tk.StringVar(value="")
        self.cpu_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="Ready — pick a project folder and click Start.")

        self._build_ui()
        self._refresh_existing_sessions()
        self._on_mode_change()

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        # Project folder row
        folder_frame = ttk.LabelFrame(outer, text="1. Project folder", padding=8)
        folder_frame.pack(fill=tk.X, pady=(0, 8))
        ttk.Entry(folder_frame, textvariable=self.folder_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
        )
        self.browse_btn = ttk.Button(folder_frame, text="Browse…", command=self._browse_folder)
        self.browse_btn.pack(side=tk.RIGHT)

        # Run target row
        target_frame = ttk.LabelFrame(outer, text="2. What to run", padding=8)
        target_frame.pack(fill=tk.X, pady=(0, 8))

        mode_row = ttk.Frame(target_frame)
        mode_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Radiobutton(
            mode_row,
            text="Command",
            value="command",
            variable=self.mode_var,
            command=self._on_mode_change,
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            mode_row,
            text="Installed Agent",
            value="agent",
            variable=self.mode_var,
            command=self._on_mode_change,
        ).pack(side=tk.LEFT)

        cmd_row = ttk.Frame(target_frame)
        cmd_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(cmd_row, text="Command:", width=10).pack(side=tk.LEFT)
        self.command_entry = ttk.Entry(cmd_row, textvariable=self.command_var)
        self.command_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

        agent_row = ttk.Frame(target_frame)
        agent_row.pack(fill=tk.X)
        ttk.Label(agent_row, text="Agent:", width=10).pack(side=tk.LEFT)
        self.agent_combo = ttk.Combobox(
            agent_row,
            textvariable=self.agent_var,
            values=sorted(AGENT_REGISTRY),
            state="readonly",
            width=12,
        )
        self.agent_combo.pack(side=tk.LEFT, padx=(0, 8))
        self.agent_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_agent_status())
        self.agent_status_label = ttk.Label(agent_row, text="")
        self.agent_status_label.pack(side=tk.LEFT)

        # Safety & limits row
        limits_frame = ttk.LabelFrame(outer, text="3. Safety & limits", padding=8)
        limits_frame.pack(fill=tk.X, pady=(0, 8))

        controls_row = ttk.Frame(limits_frame)
        controls_row.pack(fill=tk.X, pady=(0, 4))
        self.network_chk = ttk.Checkbutton(
            controls_row,
            text="Allow network",
            variable=self.network_var,
            command=self._update_network_note,
        )
        self.network_chk.pack(side=tk.LEFT, padx=(0, 16))
        ttk.Label(controls_row, text="Memory limit:").pack(side=tk.LEFT)
        ttk.Entry(controls_row, textvariable=self.memory_var, width=8).pack(
            side=tk.LEFT, padx=(4, 14)
        )
        ttk.Label(controls_row, text="CPU limit (sec):").pack(side=tk.LEFT)
        ttk.Entry(controls_row, textvariable=self.cpu_var, width=6).pack(
            side=tk.LEFT, padx=(4, 0)
        )

        self.network_note_label = ttk.Label(
            limits_frame,
            text="",
            foreground="#8a4b00",
            wraplength=680,
        )
        self.network_note_label.pack(fill=tk.X)

        # Action buttons row
        btn_frame = ttk.Frame(outer)
        btn_frame.pack(fill=tk.X, pady=(0, 8))
        self.start_btn = ttk.Button(btn_frame, text="Start", command=self.on_start)
        self.start_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.diff_btn = ttk.Button(btn_frame, text="See changes", command=self.on_see_changes)
        self.diff_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.apply_btn = ttk.Button(btn_frame, text="Apply", command=self.on_apply)
        self.apply_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.discard_btn = ttk.Button(btn_frame, text="Discard", command=self.on_discard)
        self.discard_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.undo_btn = ttk.Button(btn_frame, text="Undo", command=self.on_undo)
        self.undo_btn.pack(side=tk.LEFT)

        # Status line
        ttk.Label(outer, textvariable=self.status_var, relief=tk.SUNKEN, padding=(6, 3)).pack(
            fill=tk.X, pady=(0, 6)
        )

        # Output / Diff panel
        self.output_text = scrolledtext.ScrolledText(
            outer,
            wrap=tk.NONE,
            height=14,
            font=("TkFixedFont", 10),
            state=tk.DISABLED,
        )
        self.output_text.pack(fill=tk.BOTH, expand=True)

        self._update_network_note()
        self._update_agent_status()
        self._update_buttons()

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(title="Select a project folder")
        if chosen:
            self.folder_var.set(chosen)

    def _on_mode_change(self) -> None:
        is_agent = self.mode_var.get() == "agent"
        self.command_entry.configure(state=tk.DISABLED if is_agent else tk.NORMAL)
        self.agent_combo.configure(state="readonly" if is_agent else tk.DISABLED)
        if is_agent:
            self.network_var.set(True)
        self._update_network_note()
        self._update_agent_status()

    def _update_agent_status(self) -> None:
        name = self.agent_var.get()
        if name not in AGENT_REGISTRY:
            self.agent_status_label.configure(text="")
            return
        if is_agent_installed(name, data_root=self.data_root):
            self.agent_status_label.configure(text="Installed in AgentBoxx storage.")
        else:
            self.agent_status_label.configure(
                text=f"Not installed yet — run 'agentboxx install {name}' first."
            )

    def _update_network_note(self) -> None:
        if self.network_var.get():
            self.network_note_label.configure(
                text=(
                    "Warning: Network is ON. Cloud agents need the network, and with it on, "
                    "files in the working copy can be sent out."
                )
            )
        else:
            if self.mode_var.get() == "agent":
                self.network_note_label.configure(
                    text=(
                        "Network is OFF. Cloud agents need the network to reach their API, "
                        "so tasks may fail while offline."
                    )
                )
            else:
                self.network_note_label.configure(
                    text="Network is OFF (default). Your project copy cannot reach the internet."
                )

    def _refresh_existing_sessions(self) -> None:
        try:
            self.open_session_id = load_session(
                None, status=STATUS_OPEN, data_root=self.data_root
            ).session_id
        except SessionError:
            self.open_session_id = None
        try:
            self.applied_session_id = load_session(
                None, status=STATUS_APPLIED, data_root=self.data_root
            ).session_id
        except SessionError:
            self.applied_session_id = None

        if self.open_session_id:
            self.status_var.set(f"Open session ready to review: {self.open_session_id}")
        elif self.applied_session_id:
            self.status_var.set(f"Applied session ready to undo: {self.applied_session_id}")

    def _update_buttons(self) -> None:
        if self.busy:
            for btn in (
                self.start_btn,
                self.diff_btn,
                self.apply_btn,
                self.discard_btn,
                self.undo_btn,
                self.browse_btn,
            ):
                btn.configure(state=tk.DISABLED)
            return

        self.start_btn.configure(state=tk.NORMAL)
        self.browse_btn.configure(state=tk.NORMAL)
        has_open = self.open_session_id is not None
        has_applied = self.applied_session_id is not None
        self.diff_btn.configure(state=tk.NORMAL if has_open else tk.DISABLED)
        self.apply_btn.configure(state=tk.NORMAL if has_open else tk.DISABLED)
        self.discard_btn.configure(state=tk.NORMAL if has_open else tk.DISABLED)
        self.undo_btn.configure(state=tk.NORMAL if has_applied else tk.DISABLED)

    def get_output_text(self) -> str:
        return self.output_text.get("1.0", tk.END).rstrip("\n")

    def _set_output(self, text: str) -> None:
        self.output_text.configure(state=tk.NORMAL)
        self.output_text.delete("1.0", tk.END)
        self.output_text.insert(tk.END, text)
        self.output_text.configure(state=tk.DISABLED)

    def _show_error(self, title: str, message: str) -> None:
        self._set_output(f"ERROR: {message}")
        self.status_var.set(f"Error — {title}")
        self.error_fn(title, message)

    def on_start(self) -> None:
        folder = self.folder_var.get().strip()
        if not folder:
            self._show_error("Missing folder", "Please choose a project folder first.")
            return

        mode = self.mode_var.get()
        network = "on" if self.network_var.get() else "off"
        memory = self.memory_var.get().strip() or None
        cpu_seconds = self.cpu_var.get().strip() or None

        if mode == "command":
            raw_cmd = self.command_var.get().strip()
            if not raw_cmd:
                self._show_error("Missing command", "Enter a command to run inside the sandbox.")
                return
            try:
                cmd_parts = shlex.split(raw_cmd)
            except ValueError as exc:
                self._show_error("Invalid command", f"Could not parse command: {exc}")
                return
            if not cmd_parts:
                self._show_error("Missing command", "Enter a command to run inside the sandbox.")
                return
            worker = lambda: run_session(  # noqa: E731
                folder,
                cmd_parts,
                network=network,
                memory=memory,
                cpu_seconds=cpu_seconds,
                bwrap_path=self.bwrap_path,
                capture_output=True,
                data_root=self.data_root,
            )
        else:
            agent_name = self.agent_var.get()
            worker = lambda: launch_agent_session(  # noqa: E731
                agent_name,
                folder,
                network=network,
                memory=memory,
                cpu_seconds=cpu_seconds,
                bwrap_path=self.bwrap_path,
                capture_output=True,
                data_root=self.data_root,
            )

        self.busy = True
        self.status_var.set("Running inside bubblewrap sandbox…")
        self._set_output("Starting isolated sandbox…\n")
        self._update_buttons()

        if self.async_run:
            thread = threading.Thread(target=self._run_worker, args=(worker,), daemon=True)
            thread.start()
            self._poll_job = self.root.after(25, self._poll_worker_queue)
        else:
            self._run_worker(worker, sync=True)

    def _poll_worker_queue(self) -> None:
        self._poll_job = None
        try:
            kind, payload = self._result_queue.get_nowait()
        except queue.Empty:
            if self.busy:
                self._poll_job = self.root.after(25, self._poll_worker_queue)
            return

        if kind == "error":
            self._finish_start_error(payload)
        else:
            self._finish_start_ok(payload)

    def _run_worker(
        self,
        worker: Callable[[], RunResult],
        *,
        sync: bool = False,
    ) -> None:
        try:
            result = worker()
        except (AgentError, ChangeError, LimitError, SandboxError, SessionError) as exc:
            err_msg = str(exc)
            if sync:
                self._finish_start_error(err_msg)
            else:
                self._result_queue.put(("error", err_msg))
            return

        if sync:
            self._finish_start_ok(result)
        else:
            self._result_queue.put(("ok", result))

    def _finish_start_error(self, message: str) -> None:
        self.busy = False
        self._update_buttons()
        self._show_error("Sandbox could not start", message)

    def _finish_start_ok(self, result: RunResult) -> None:
        self.busy = False
        if result.session is not None:
            self.open_session_id = result.session.session_id
            self.status_var.set(
                f"Session {result.session.session_id} finished (exit {result.exit_code}). "
                "Click 'See changes' to review."
            )
        else:
            self.status_var.set(f"Finished (exit {result.exit_code}).")

        parts: list[str] = []
        if result.warnings:
            parts.extend(result.warnings)
            parts.append("")
        if result.output:
            parts.append(result.output.rstrip("\n"))
        else:
            parts.append("(no output)")
        if result.limit_hit:
            parts.append("")
            parts.append(f"Limit hit: {result.limit_hit}")
        parts.append("")
        parts.append(f"Exit code: {result.exit_code}")
        self._set_output("\n".join(parts))
        self._update_buttons()

    def on_see_changes(self) -> None:
        try:
            result = diff_session(self.open_session_id, data_root=self.data_root)
        except (ChangeError, SessionError) as exc:
            self._show_error("Could not load changes", str(exc))
            return
        self.open_session_id = result.session.session_id
        self.status_var.set(
            f"Showing changes for session {result.session.session_id} "
            f"({result.session.source_dir})"
        )
        self._set_output(f"Session: {result.session.session_id} ({result.session.source_dir})\n\n{result.text}")
        self._update_buttons()

    def on_apply(self) -> None:
        if not self.open_session_id:
            self._show_error("No open session", "Start a session first.")
            return
        confirmed = self.confirm_fn(
            "Apply changes",
            f"Back up affected files and apply session {self.open_session_id} to your project?",
        )
        if not confirmed:
            return
        try:
            result = apply_session(self.open_session_id, force=False, data_root=self.data_root)
        except (ChangeError, SessionError) as exc:
            self._show_error("Apply blocked", str(exc))
            return

        sid = result.session.session_id
        self.open_session_id = None
        self.applied_session_id = sid
        count = len(result.manifest["entries"])
        msg_lines = [
            f"Applied {count} change(s) from session {sid} to {result.session.source_dir}.",
        ]
        if result.manifest["git_skipped"]:
            msg_lines.append(
                "Skipped .git change(s): " + ", ".join(result.manifest["git_skipped"])
            )
        msg_lines.append("You can click Undo anytime to restore the exact original folder.")
        self._set_output("\n".join(msg_lines))
        self.status_var.set(f"Applied session {sid}. Click Undo to revert.")
        self._update_buttons()

    def on_discard(self) -> None:
        if not self.open_session_id:
            self._show_error("No open session", "Start a session first.")
            return
        confirmed = self.confirm_fn(
            "Discard changes",
            f"Delete session {self.open_session_id} without touching your original project?",
        )
        if not confirmed:
            return
        try:
            sid = discard_session(self.open_session_id, data_root=self.data_root)
        except (ChangeError, SessionError) as exc:
            self._show_error("Could not discard", str(exc))
            return

        self._refresh_existing_sessions()
        self._set_output(f"Discarded session {sid}. Your original folder was not touched.")
        self.status_var.set(f"Discarded session {sid}.")
        self._update_buttons()

    def on_undo(self) -> None:
        if not self.applied_session_id:
            self._show_error("Nothing to undo", "No applied session is available to undo.")
            return
        confirmed = self.confirm_fn(
            "Undo applied changes",
            f"Restore your project to how it was before session {self.applied_session_id}?",
        )
        if not confirmed:
            return
        try:
            result = undo_session(self.applied_session_id, force=False, data_root=self.data_root)
        except (ChangeError, SessionError) as exc:
            self._show_error("Undo blocked", str(exc))
            return

        sid = result.session.session_id
        self.applied_session_id = None
        self._refresh_existing_sessions()
        self._set_output(
            f"Undid session {sid}; restored {len(result.restored_paths)} path(s) in "
            f"{result.session.source_dir}."
        )
        self.status_var.set(f"Undid session {sid}. Project restored.")
        self._update_buttons()


def main() -> int:
    if tk is None:
        print(
            "agentboxx error: tkinter is not available. On Ubuntu/Debian install it with: "
            f"sudo apt install python3-tk ({_TK_IMPORT_ERROR})",
            file=sys.stderr,
        )
        return 1

    root = tk.Tk()
    AgentBoxxApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
