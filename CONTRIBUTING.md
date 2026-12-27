# Contributing to AgentBoxx

Thank you for helping make AI coding agents safer on everyday Linux laptops!

## Project Principles

- **Lightweight first:** Must run well on an i3 laptop with 8 GB RAM and an HDD. No VMs or Docker required.
- **Minimal dependencies:** Core CLI, sandbox, review/undo, limits, and GUI use only the Python 3 standard library (plus built-in `tkinter` for the desktop window).
- **Use bubblewrap (`bwrap`):** Do not invent a custom security mechanism.
- **Fail closed:** If `bwrap` or a requested resource limit cannot be enforced, stop with a clear error. Never run unprotected.
- **Honesty over hype:** Never claim something is secure without an automated test covering it. List limits clearly.

## Development Setup

```bash
sudo apt install bubblewrap python3-tk xvfb   # Ubuntu / Debian
git clone https://github.com/iamdeathgod/agentboxx.git
cd agentboxx
```

## Running Tests

Run the entire test suite (Phases 0–6):

```bash
xvfb-run -a python3 -m unittest discover -s tests -v
```

If you already have a desktop `DISPLAY` set, `python3 -m unittest discover -s tests -v` works directly.

Rules for tests:
- Use **only throwaway temporary folders** (`tempfile.TemporaryDirectory`) for destructive tests.
- Include escape/negative tests for any sandbox, symlink, `.git`, env, network, or limit change.
- Do not call live vendor login endpoints or require paid API keys in unit tests.

## Pull Requests

1. Fork or branch from `main`.
2. Keep changes focused and explain them simply.
3. Add or update automated tests and confirm the full test suite passes.
4. Update `README.md` or `SECURITY.md` if behavior or limits change.
