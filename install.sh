#!/usr/bin/env bash
# install.sh — install mycli tools into a bin dir (default /usr/local/bin).
#
# Creates a PRIVATE venv under the install dir, pip-installs this checkout
# into it, and drops self-contained shim scripts into the bin dir. Users do
# not activate anything — the only requirement is the bin dir on $PATH
# (which /usr/local/bin already is on macOS and most Linux distros).
#
# Usage:
#   ./install.sh [--prefix DIR] [--bin-dir DIR] [--install-dir DIR]
#                [--tools name,name] [--python PATH] [--check] [--dry-run]
#
#   --prefix DIR     Install root (default: /usr/local, env MYCLI_PREFIX).
#                    Shims -> DIR/bin, venv + VERSION -> DIR/share/mycli.
#   --bin-dir DIR    Where shims go (default: <prefix>/bin, env MYCLI_BIN_DIR).
#   --install-dir DIR Where venv + VERSION file go
#                    (default: <prefix>/share/mycli, env MYCLI_INSTALL_DIR).
#   --tools LIST     Comma-separated tools to install. Default: every tool
#                    listed under [project.scripts] in pyproject.toml.
#   --python PATH    Interpreter for the venv (default: python3; env MYCLI_PYTHON).
#   --check          Exit 0 if the installed stamp equals this checkout, 2 on
#                    drift or if not installed. Changes nothing. (Ansible hook.)
#   --dry-run        Show what would happen; change nothing.
#
# Exit codes: 0 = installed / up to date, 1 = error or bad usage,
#             2 = --check found drift.
#
# Git-based versioning: each run stamps <pyproject version>+<git describe>
# into $INSTALL_DIR/VERSION; installed tools print it via --version so
# ansible (or you) can verify what is deployed:
#   opensearch-query --version
#   opensearch-query (mycli) 0.1.0+d4b589d-dirty (built 2026-11-17T13:00:00Z)
#
# Ansible example:
#   - command: /srv/mycli/install.sh --check
#     register: mycli_check
#     changed_when: false
#     failed_when: mycli_check.rc not in [0, 2]
#   - command: /srv/mycli/install.sh --tools opensearch-query
#     when: mycli_check.rc == 2
#
# Requires: bash, python3 (3.9+), git (optional; stamp degrades without it).

set -eu

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PREFIX=${MYCLI_PREFIX:-/usr/local}
BIN_DIR=${MYCLI_BIN_DIR:-}
INSTALL_DIR=${MYCLI_INSTALL_DIR:-}
PY=${MYCLI_PYTHON:-python3}
TOOLS=${MYCLI_TOOLS:-}
CHECK=0
DRY=0

usage() { sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)      PREFIX="$2"; shift 2 ;;
        --bin-dir)     BIN_DIR="$2"; shift 2 ;;
        --install-dir) INSTALL_DIR="$2"; shift 2 ;;
        --tools)       TOOLS="$2"; shift 2 ;;
        --python)      PY="$2"; shift 2 ;;
        --check)       CHECK=1; shift ;;
        --dry-run)     DRY=1; shift ;;
        -h|--help)     usage; exit 0 ;;
        *) echo "install.sh: unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done
BIN_DIR=${BIN_DIR:-$PREFIX/bin}
INSTALL_DIR=${INSTALL_DIR:-$PREFIX/share/mycli}

command -v "$PY" >/dev/null 2>&1 || { echo "install.sh: python not found: $PY" >&2; exit 1; }
[ -f "$SCRIPT_DIR/pyproject.toml" ] || { echo "install.sh: no pyproject.toml in $SCRIPT_DIR" >&2; exit 1; }

# ---- version stamp ----------------------------------------------------------
BASE_VER=$(awk -F'"' '/^version *=/ {print $2; exit}' "$SCRIPT_DIR/pyproject.toml")
GITDESC=""
if command -v git >/dev/null 2>&1 && git -C "$SCRIPT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    GITDESC=$(git -C "$SCRIPT_DIR" describe --tags --always --dirty 2>/dev/null || true)
fi
VERSION="${BASE_VER}${GITDESC:++g${GITDESC#v}}"
BUILT=$(date -u +%Y-%m-%dT%H:%M:%SZ)

# ---- check / status ----------------------------------------------------------
INSTALLED=""
if [ -f "$INSTALL_DIR/VERSION" ]; then
    INSTALLED=$(head -n 1 "$INSTALL_DIR/VERSION")
fi

if [ "$CHECK" = 1 ]; then
    if [ "$INSTALLED" = "$VERSION" ]; then
        echo "mycli: up to date ($INSTALLED)"
        exit 0
    fi
    echo "mycli: drift — installed=${INSTALLED:-none} repo=$VERSION"
    exit 2
fi

[ -n "$INSTALLED" ] && echo "mycli: replacing installed $INSTALLED" || echo "mycli: not installed at $INSTALL_DIR"

# ---- entry points -------------------------------------------------------------
# Parse [project.scripts] straight from pyproject.toml — no python introspection
# needed, works on any target python.
SCRIPTS=$(awk '/^\[project.scripts\]/{f=1;next} /^\[/{f=0} f && /=/ {gsub(/"/,""); sub(/ *= */,"\t"); print}' "$SCRIPT_DIR/pyproject.toml")

if [ -n "$TOOLS" ]; then
    FILTER=$(echo "$TOOLS" | tr ',' ' ')
    SELECTED=""
    while IFS=$'\t' read -r name mod; do
        [ -n "$name" ] || continue
        for want in $FILTER; do
            [ "$want" = "$name" ] && SELECTED="$SELECTED$name	$mod
"
        done
    done <<EOF
$SCRIPTS
EOF
    SCRIPTS=$(printf '%s' "$SELECTED")
    [ -n "$SCRIPTS" ] || { echo "install.sh: none of --tools $TOOLS found in [project.scripts]" >&2; exit 1; }
fi

if [ "$DRY" = 1 ]; then
    echo "mycli: would install $VERSION ($BUILT)"
    echo "       venv  -> $INSTALL_DIR/venv"
    while IFS=$'\t' read -r name mod; do
        [ -n "$name" ] && echo "       shim  -> $BIN_DIR/$name  ($mod)"
    done <<EOF
$SCRIPTS
EOF
    exit 0
fi

# ---- privilege ----------------------------------------------------------------
SUDO=""
if [ "$(id -u)" != 0 ]; then
    probe=$BIN_DIR
    while [ ! -d "$probe" ]; do probe=$(dirname "$probe"); done
    if [ ! -w "$probe" ]; then
        command -v sudo >/dev/null 2>&1 || { echo "install.sh: need write access to $BIN_DIR (no sudo available)" >&2; exit 1; }
        SUDO=sudo
    fi
fi

# ---- install ------------------------------------------------------------------
# Stage a clean copy of the source: excludes AppleDouble (._*) junk that
# network mounts leave behind (they break wheel builds), plus git/pycache.
BUILD_SRC="$SCRIPT_DIR"
if command -v rsync >/dev/null 2>&1; then
    BUILD_SRC=$(mktemp -d "${TMPDIR:-/tmp}/mycli-src.XXXXXX")
    trap 'rm -rf "$BUILD_SRC"' EXIT
    rsync -a --exclude '._*' --exclude '.git' --exclude '__pycache__' \
          --exclude '*.egg-info' --exclude 'venv' "$SCRIPT_DIR/" "$BUILD_SRC/"
fi

$SUDO mkdir -p "$INSTALL_DIR"
$SUDO rm -rf "$INSTALL_DIR/venv"          # fresh venv each run = clean deps
"$PY" -m venv "$INSTALL_DIR/venv" 2>/dev/null || $SUDO "$PY" -m venv "$INSTALL_DIR/venv"
$SUDO chmod -R a+rX "$INSTALL_DIR" 2>/dev/null || true
VPY="$INSTALL_DIR/venv/bin/python"
$SUDO "$VPY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
$SUDO "$VPY" -m pip install --quiet "$BUILD_SRC"
printf '%s\n%s\n' "$VERSION" "$BUILT" | $SUDO tee "$INSTALL_DIR/VERSION" >/dev/null

# ---- shims ---------------------------------------------------------------------
# Shims (not symlinks into the venv) keep working if the venv is rebuilt and
# report the installed stamp via MYCLI_INSTALL_DIR.
mkdir -p "$BIN_DIR" 2>/dev/null || $SUDO mkdir -p "$BIN_DIR"
INSTALLED_TOOLS=""
while IFS=$'\t' read -r name mod; do
    [ -n "$name" ] || continue
    module=${mod%%:*}
    attr=${mod##*:}
    tmp=$(mktemp)
    cat >"$tmp" <<SHIM
#!/bin/sh
# mycli shim: $name — installed $VERSION ($BUILT)
MYCLI_INSTALL_DIR=\${MYCLI_INSTALL_DIR:-$INSTALL_DIR}
export MYCLI_INSTALL_DIR
PYBIN="\$MYCLI_INSTALL_DIR/venv/bin/python"
if [ ! -x "\$PYBIN" ]; then
    echo "mycli: missing venv at \$MYCLI_INSTALL_DIR/venv — rerun install.sh" >&2
    exit 127
fi
exec "\$PYBIN" -c 'import sys; sys.argv[0] = "$name"; from importlib import import_module; sys.exit(getattr(import_module("$module"), "$attr")())' "\$@"
SHIM
    $SUDO mkdir -p "$BIN_DIR"
    $SUDO mv "$tmp" "$BIN_DIR/$name"
    $SUDO chmod 755 "$BIN_DIR/$name"
    INSTALLED_TOOLS="$INSTALLED_TOOLS $name"
done <<EOF
$SCRIPTS
EOF

echo "mycli: installed $VERSION ($BUILT)"
echo "       venv: $INSTALL_DIR/venv"
echo "       shims:$INSTALLED_TOOLS"
echo "       -> $BIN_DIR"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "note: $BIN_DIR is not in your PATH — add it." ;;
esac
