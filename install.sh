#!/usr/bin/env bash
# AgentBoxx one-line installer for Linux.
#
# Usage (from GitHub):
#   curl -fsSL https://raw.githubusercontent.com/iamdeathgod/agentboxx/main/install.sh | bash
#
# Optional environment overrides:
#   AGENTBOXX_SRC=/path/to/local/checkout   Install from a local directory instead of cloning
#   AGENTBOXX_REPO=https://...              Override Git clone URL
#   AGENTBOXX_REF=main                      Git branch or tag to install
#   AGENTBOXX_INSTALL_DIR=/path/to/app      Override app installation directory
#   AGENTBOXX_BIN_DIR=/path/to/bin          Override launcher directory (default: ~/.local/bin)

set -euo pipefail

REPO_URL="${AGENTBOXX_REPO:-https://github.com/iamdeathgod/agentboxx.git}"
REPO_REF="${AGENTBOXX_REF:-main}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="${AGENTBOXX_INSTALL_DIR:-$DATA_HOME/agentboxx/app}"
BIN_DIR="${AGENTBOXX_BIN_DIR:-$HOME/.local/bin}"
LAUNCHER="$BIN_DIR/agentboxx"

say() { printf 'agentboxx-install: %s\n' "$*"; }
err() { printf 'agentboxx-install error: %s\n' "$*" >&2; }

if [ "$(uname -s)" != "Linux" ]; then
  err "AgentBoxx is Linux-first and requires bubblewrap (bwrap)."
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  err "python3 is required (3.10+). Install it with your package manager (e.g. sudo apt install python3)."
  exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.stderr.write(
        f"agentboxx-install error: Python 3.10+ is required (found {sys.version.split()[0]}).\n"
    )
    raise SystemExit(1)
PY

if ! command -v bwrap >/dev/null 2>&1; then
  err "bubblewrap (bwrap) is not installed."
  err "AgentBoxx refuses to run unprotected. Install bubblewrap first:"
  err "  Ubuntu/Debian: sudo apt install bubblewrap"
  err "  Fedora:        sudo dnf install bubblewrap"
  err "  Arch Linux:    sudo pacman -S bubblewrap"
  exit 1
fi

# Smoke-check bubblewrap before finishing installation.
if ! bwrap --ro-bind /usr /usr \
  --symlink usr/bin /bin \
  --symlink usr/lib /lib \
  --symlink usr/lib64 /lib64 \
  --proc /proc --dev /dev \
  --unshare-all --die-with-parent --new-session --clearenv \
  -- /usr/bin/true >/dev/null 2>&1; then
  err "bubblewrap (bwrap) is installed, but failed to start a sandbox."
  err "On Ubuntu 24.04+, AppArmor may restrict unprivileged user namespaces."
  err "Enable the bubblewrap AppArmor profile (e.g. bwrap-userns-restrict) instead of using setuid root."
  exit 1
fi

mkdir -p "$(dirname "$INSTALL_DIR")" "$BIN_DIR"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentboxx-install.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

if [ -n "${AGENTBOXX_SRC:-}" ]; then
  if [ ! -d "$AGENTBOXX_SRC/agentboxx" ]; then
    err "AGENTBOXX_SRC does not look like an AgentBoxx checkout: $AGENTBOXX_SRC"
    exit 1
  fi
  say "Installing from local source: $AGENTBOXX_SRC"
  cp -a "$AGENTBOXX_SRC" "$TMP_DIR/app"
else
  if ! command -v git >/dev/null 2>&1; then
    err "git is required to download AgentBoxx (e.g. sudo apt install git)."
    exit 1
  fi
  say "Cloning $REPO_URL ($REPO_REF)..."
  git clone --depth 1 --branch "$REPO_REF" "$REPO_URL" "$TMP_DIR/app"
fi

# Replace previous installation cleanly.
rm -rf "$INSTALL_DIR"
mv "$TMP_DIR/app" "$INSTALL_DIR"

cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$INSTALL_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m agentboxx "\$@"
EOF
chmod 0755 "$LAUNCHER"

VERSION_OUT="$("$LAUNCHER" --version)"
say "Installed $VERSION_OUT to $INSTALL_DIR"
say "Launcher created at $LAUNCHER"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import tkinter" >/dev/null 2>&1; then
  say "Optional GUI note: install python3-tk to use 'agentboxx gui' (sudo apt install python3-tk)."
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    say "Add $BIN_DIR to your PATH (for example in ~/.bashrc):"
    say "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

say "Done! Try: agentboxx --help"
