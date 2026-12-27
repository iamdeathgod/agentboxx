# AgentBoxx

Run AI coding agents in a safe Linux sandbox — with **review, apply, discard, and undo**.

AI coding agents run real commands on your computer. A mistake, prompt injection, or buggy script can delete, overwrite, or leak files outside your project. **AgentBoxx** runs the agent on a **copy** of your project inside [bubblewrap](https://github.com/containers/bubblewrap), hides your real home folder, clears environment secrets, and lets you inspect every change before touching the original.

- **Lightweight:** Uses Linux namespaces via `bubblewrap` — no virtual machines or Docker. Runs comfortably on an i3 laptop with 8 GB RAM and an HDD.
- **Minimal dependencies:** Python 3.10+ standard library (plus built-in `tkinter` for the optional desktop window).
- **Fail closed:** If `bubblewrap` is missing or blocked, AgentBoxx stops with a clear error. It never runs commands unprotected.

---

## Install

On Ubuntu / Debian, install `bubblewrap` (and optionally `python3-tk` for the desktop window):

```bash
sudo apt install bubblewrap python3-tk
```

On stock **Ubuntu 24.04+**, AppArmor restricts unprivileged user namespaces by default (`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`). Allow `/usr/bin/bwrap` specifically (instead of disabling AppArmor globally or making `bwrap` setuid root):

```bash
sudo tee /etc/apparmor.d/bwrap >/dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
EOF
sudo apparmor_parser -r /etc/apparmor.d/bwrap
```

Then install AgentBoxx with one command (no `sudo` required):

```bash
curl -fsSL https://raw.githubusercontent.com/iamdeathgod/agentboxx/main/install.sh | bash
```

If `~/.local/bin` isn't on your `PATH`, add:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

---

## Quick Start (CLI)

```bash
# 1. Run a command on a copy of your project (network off by default)
agentboxx run ./my-project -- /bin/sh -c 'echo "hello" > note.txt'

# 2. See what changed (original folder is still untouched)
agentboxx diff

# 3. Apply changes (backs up every affected file first) — or run `agentboxx discard`
agentboxx apply

# 4. Changed your mind? Restore the exact original folder
agentboxx undo

# View the session log (mode 0600, never logs secret env values)
agentboxx log
```

### Resource Limits & Network Switch

```bash
agentboxx run ./my-project --network off --memory 512M --cpu-seconds 30 -- python3 script.py
```

- `--network {on,off}` — defaults to `off` for `run`, `on` for `launch` (with warning).
- `--memory SIZE` — uses `systemd-run --user --scope` (cgroup v2 `MemoryMax`) when active, falling back to `RLIMIT_AS` otherwise.
- `--cpu-seconds N` — portable CPU time limit via `RLIMIT_CPU` (sends `SIGXCPU`, then `SIGKILL` 1s later).
- `--cpu-quota PCT` — CPU percentage quota via `systemd --user` (fails closed if unavailable).

---

## Supported Agents

Install and sign in inside AgentBoxx's isolated storage (`~/.local/share/agentboxx/agents/<agent>/home`), separate from your real `$HOME` and separate per agent:

```bash
agentboxx agents                      # list supported agents & official installer URLs
agentboxx install claude              # or: agy (runs official installer inside bwrap)
agentboxx login claude                # signs in with NO project folder mounted
agentboxx launch claude ./my-project  # launches on a copy; then diff / apply / undo
```

- **Claude Code (`claude`):** [code.claude.com/docs/en/setup](https://code.claude.com/docs/en/setup)
- **Antigravity CLI (`agy`):** [antigravity.google/docs/getting-started/](https://antigravity.google/docs/getting-started/)

> **Important:** The agent running inside the sandbox **can read its own login** stored in AgentBoxx storage. Cloud agents also **need network access** — with network on, files in the working copy (and the agent's own login) can be sent out.

---

## Simple Desktop App

No terminal workflow needed after launching:

```bash
agentboxx gui
```

Includes **Start**, **See changes**, **Apply**, **Discard**, and **Undo**, calling the exact same `agentboxx.core` code as the CLI.

---

## Demo GIF Script

Generate a demo GIF using a throwaway folder (requires `vhs` or `asciinema` + `agg`):

```bash
./scripts/record_demo.sh demo.gif
```

Or run the demo live in your terminal:

```bash
./scripts/record_demo.sh --run-inner
```

---

## Honest Limits

AgentBoxx reduces blast radius; it is **not** a bulletproof boundary against every attack:

- **Shared Linux kernel (no VM):** A Linux kernel or `bubblewrap` vulnerability can escape any namespace sandbox.
- **Network exfiltration when `--network on`:** Cloud agents require network access. With it on, any file in the working copy (and the agent's own login) can be sent out. There is no domain allowlist/firewall yet.
- **Agent reads its own login:** Stored in isolated AgentBoxx storage (`0o700`), separate from your real `$HOME` and other agents, but readable by that agent process while running.
- **Changes you apply run on your host:** AgentBoxx cannot stop you from approving malicious code after reviewing `diff` and running it later outside the box.
- **No disk quota yet:** Runaway writes inside `/workspace` or `/tmp` can fill disk space; copying large projects on an HDD can be slow.
- **Non-atomic multi-file apply:** Individual files are replaced atomically, and full backups are saved before any edits, but a crash mid-apply can leave a folder partially updated until `undo` runs.
- **Only `.git/` is auto-skipped:** Other sensitive files (like `Makefile`, `.bashrc`, or package scripts) can still be applied if you approve them.
- **Upstream installer scripts:** `agentboxx install` runs the official HTTPS installer inside `bwrap` (protecting your real `$HOME` and `/usr`), without pinned script checksums because vendors update them continuously.
- **Ubuntu 24.04 AppArmor:** Stock Ubuntu 24.04 desktops may restrict unprivileged user namespaces; enable the bubblewrap AppArmor profile (e.g. `bwrap-userns-restrict`) rather than making `bwrap` setuid root.
- **Environment limits:** Allowed `--allow-env` values appear on `bwrap`'s command line (`/proc/1/cmdline`). When `systemd --user` is inactive, `--memory` falls back to per-process `RLIMIT_AS` and `--cpu-quota` fails closed.
- **GUI limits:** Interactive TTY prompts and `install`/`login` still need a terminal.

See [DESIGN.md](DESIGN.md) and [SECURITY.md](SECURITY.md) for the full threat model.

---

## Testing & Contributing

```bash
xvfb-run -a python3 -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines and [LICENSE](LICENSE) (MIT).
