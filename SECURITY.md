# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report suspected sandbox escapes, symlink/apply bypasses, secret leaks, or privilege issues privately through **GitHub Security Advisories** on the repository (`Security` → `Advisories` → `Report a vulnerability`).

When reporting, please include:
- Your Linux distribution, kernel version (`uname -a`), and `bwrap --version`
- Whether `kernel.apparmor_restrict_unprivileged_userns` is enabled
- Minimal steps to reproduce (using a throwaway folder only)
- What you expected vs. what actually happened

## Supported Versions

AgentBoxx is currently in early release (`0.1.x`). Security fixes are applied to the latest commit on `main`.

## Security Model & Honest Limits

AgentBoxx uses **bubblewrap (`bwrap`)** to isolate commands on a copy of a project folder. If `bwrap` is missing or cannot start, AgentBoxx **fails closed** and refuses to run the command unprotected.

What AgentBoxx **aims** to protect against (covered by automated tests in `tests/`):
- Deleting or corrupting the original project folder during a run
- Reading or modifying your real `$HOME` directory or unmounted host files
- Writing to read-only system directories (`/usr`, minimal `/etc`)
- Leaking unapproved host environment variables (including through PID 1's `/proc/1/environ`)
- Applying symlinks that resolve outside the project root or through symlinked parent directories
- Auto-applying changes inside `.git/`
- Network access when `--network off` (the default for `run`)

What AgentBoxx **does NOT** protect against:
- **Linux kernel or `bubblewrap` vulnerabilities** — there is no virtual machine; the sandbox shares the host kernel.
- **Data exfiltration when `--network on`** — cloud AI agents require internet access. With network on, any file in the working copy (and the agent's own login token) can be sent out.
- **An agent reading its own login** — stored inside AgentBoxx's isolated storage (`~/.local/share/agentboxx/agents/<agent>/home`), separate from your real `$HOME` and other agents, but readable by that agent while it runs.
- **Malicious changes you explicitly apply** — reviewing `diff` is up to you; AgentBoxx cannot stop you from approving and later executing unsafe code outside the box.
- **Disk exhaustion** — runaway writes inside `/workspace` or `/tmp` can fill disk space.
- **Hardware side channels** (e.g. Spectre/Meltdown) or other processes running as your host user outside AgentBoxx.
- **Upstream vendor installer scripts** — `agentboxx install` runs the vendor's HTTPS installer inside `bwrap`, which protects your real `$HOME` and `/usr`, but trusts the upstream HTTPS endpoint without pinned checksums.
- **Setuid `bwrap`** — prefer unprivileged user namespaces; setuid root `bwrap` increases privileged attack surface.

## Never Claim Without a Test

Any security improvement or claim in this repository must be backed by an automated test in `tests/`.
