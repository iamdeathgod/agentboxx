# AgentBoxx — Phase 0 Design & Threat Model

**Status:** Draft for approval (Phase 0)  
**Platform:** Linux first (tested on Ubuntu 24.04.5 LTS, kernel `6.18.65`, Python `3.12.16`, `bubblewrap 0.9.0`)

## 1. Purpose & Constraints

AI coding agents run shell commands and edit files on a real computer. A mistake, prompt injection, or malicious tool can delete, overwrite, or leak files outside the project.

**AgentBoxx** runs an agent inside a lightweight Linux sandbox on a **copy** of a project folder, then lets the user **review, apply, discard, or undo** changes.

- **Lightweight:** Uses Linux namespaces via `bubblewrap` (`bwrap`). No virtual machines or Docker daemon. Fits an i3 laptop with 8 GB RAM and an HDD.
- **Minimal dependencies:** Python 3 standard library for the core CLI and tests.
- **Fail closed:** If `bwrap` is missing or cannot start a sandbox, AgentBoxx stops with a clear error. It never falls back to running unprotected.
- **Never touch the original during a run:** The agent only sees a working copy.

## 2. How It Works

```text
Original Project Folder (untouched while the agent runs)
          |
          | 1. copy (record snapshot + hashes)
          v
Session Working Copy  <------>  bubblewrap sandbox (bwrap)
          |                     - --unshare-all (user, pid, ipc, uts, cgroup, net off by default)
          |                     - --die-with-parent, --new-session
          |                     - --clearenv + explicit allowlist
          |                     - read-only /usr (+ /lib, /lib64, /bin symlinks)
          |                     - fresh tmpfs /home/agent and /tmp
          |                     - fresh /proc and minimal /dev
          v
2. Review (diff against snapshot)
          |
          +---> Discard (delete working copy)
          |
          +---> Apply (only after safety checks)
                  - warn/block if original changed during session
                  - refuse symlinks pointing outside the project
                  - do not auto-apply changes to .git/
                  - back up every affected original file first
                  v
                Undo (restore exact files from backup)
```

Session state, working copies, backups, and (in Phase 3) agent login storage live under a dedicated AgentBoxx data directory (XDG data dir by default), separate from the user's real `~/.ssh`, `~/.gnupg`, browser profiles, and project folders.

## 3. Environment Check (This Machine)

| Check | Result |
| --- | --- |
| Distro / Kernel | Ubuntu 24.04.5 LTS (`noble`), Linux `6.18.65` x86_64 |
| Python | `3.12.16` |
| `bubblewrap` | Installed `0.9.0-1ubuntu0.3` (`/usr/bin/bwrap`, **not** setuid root) |
| User namespaces | Working (`unshare --user --pid --fork --mount-proc true` succeeds; `max_user_namespaces = 63996`) |
| AppArmor restriction | `kernel.apparmor_restrict_unprivileged_userns` is not present in this environment; no `/etc/apparmor.d/*bwrap*` profile found |
| Smoke sandbox | `bwrap --unshare-all --die-with-parent --new-session --clearenv --ro-bind /usr /usr ...` succeeded; root showed only `bin dev lib lib64 proc tmp usr` and `HOME=` was empty |

**Note for stock Ubuntu 24.04 desktop laptops:** Standard Ubuntu 24.04 kernels typically set `kernel.apparmor_restrict_unprivileged_userns=1`, and the `bubblewrap` `.deb` package itself does not ship an AppArmor profile in `/etc/apparmor.d`. On those systems, unprivileged `bwrap` may fail with a permission error until an AppArmor profile (such as `bwrap-userns-restrict` or a local profile for `/usr/bin/bwrap`) is installed/enabled. AgentBoxx will detect this error and explain the exact fix instead of running unprotected or advising `setuid` root by default.

## 4. Threat Model

> Honest rule: AgentBoxx reduces blast radius; it is **not** a bulletproof boundary against every possible attack. Nothing below is claimed as "secure" until backed by automated tests in its phase.

### What AgentBoxx aims to protect against
| Threat | Planned control | Phase |
| --- | --- | --- |
| Agent deletes or corrupts the real project folder | Agent runs on a separate copy; original is not mounted | Phase 1 |
| Agent reads/modifies real home (`~/.ssh`, docs, browser data) | Real `$HOME` is not mounted; sandbox gets an empty temporary home | Phase 1 |
| Agent modifies OS binaries/libraries | System directories mounted read-only (`--ro-bind`) | Phase 1 |
| Secret leakage via environment variables | `--clearenv`, passing only explicitly allowed variables | Phase 1 |
| Sandbox startup failure silently running bare | Hard fail-closed check before launching any command | Phase 0 / 1 |
| Bad edits accepted blindly or breaking the project | `diff`, full per-file backups before `apply`, and `undo` | Phase 2 |
| Symlink escape during `apply` (writing outside the project) | Refuse symlinks that resolve outside the project root | Phase 2 |
| Malicious `.git` hook/config edits applied silently | Never auto-apply changes under `.git/` | Phase 2 |
| Concurrent edits clobbering user work | Snapshot check warns if original files changed during session | Phase 2 |
| Unwanted data exfiltration / runaway resource use | Network off by default (`--unshare-net` via `--unshare-all`), CPU/RAM limits, session log | Phase 4 |

### What AgentBoxx does **not** protect against
- **Linux kernel or `bubblewrap` vulnerabilities:** Shares the host kernel (no VM). A kernel privilege-escalation bug can escape any namespace sandbox.
- **Data leaving over the network when network is enabled:** Cloud AI agents need internet access. With network on, any file inside the working copy (and the agent's own login token) can be sent to the network.
- **Agent reading its own login:** In Phase 3, an agent running inside its session needs access to its own credentials stored in AgentBoxx storage, so the agent process can read that login.
- **Threats you explicitly apply:** AgentBoxx cannot stop you from approving malicious code (for example, a trojaned build script) and then running it outside the sandbox later.
- **Hard disk exhaustion before Phase 4 (and partial limits even with cgroups):** A large working copy or heavy agent output can fill disk space; copying large repos on an HDD can also be slow.
- **Side channels / hardware attacks** (e.g., Spectre/Meltdown) or other processes running as the same host user outside AgentBoxx.
- **Host-side bugs in AgentBoxx itself** (especially during `copy`, `diff`, `apply`, and `undo`).
- **Missing system hardening:** On systems that require `setuid` root `bwrap`, `bwrap` itself becomes a privileged attack surface. Prefer unprivileged user namespaces.

## 5. Build Plan

1. **Phase 0 (Design — current):** This document, `bwrap` / userns / AppArmor check, and smoke test.
2. **Phase 1 (The box):** `agentboxx run <folder> -- <command>` with copy isolation, temp home, read-only system files, cleared env, fail-closed errors, and escape tests.
3. **Phase 2 (Review, apply, undo):** `diff`, `apply`, `discard`, `undo`, backups, conflict warning, symlink and `.git` guards.
4. **Phase 3 (Agents):** Official installer/launcher flow (starting with Claude Code, then others), isolated login storage with clear warning.
5. **Phase 4 (Limits):** Network toggle, memory/CPU limits, and session log.
6. **Phase 5 (Simple app):** Lightweight desktop GUI calling the same core code.
7. **Phase 6 (Release):** One-line installer, README + demo GIF script, license, security policy, contributing guide, CI, honest limits.
