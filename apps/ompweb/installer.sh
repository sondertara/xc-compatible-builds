#!/usr/bin/env bash
# OmpWeb Kylin self-extracting installer.
#
# Installs the MyGO desktop shell + upstream ompweb + bundled ompweb-omp into
# standard XDG directories on Kylin V10 (glibc 2.31 / WebKitGTK 4.0):
#   <XDG_DATA_HOME>/com.ompweb.desktop/app/bin/ompweb-desktop
#   <XDG_DATA_HOME>/com.ompweb.desktop/app/libexec/ompweb/ompweb
#   <XDG_DATA_HOME>/com.ompweb.desktop/app/libexec/ompweb/ompweb-omp
#   <XDG_DATA_HOME>/com.ompweb.desktop/app/libexec/ompweb/dist/
#   <XDG_DATA_HOME>/applications/OmpWeb.desktop
#   <XDG_DATA_HOME>/com.ompweb.desktop/uninstall
#
# Usage:
#   ./installer [--quiet] [--no-launch]
#   ./installer --uninstall [--quiet]

set -euo pipefail

IDENTIFIER="com.ompweb.desktop"
NAME="OmpWeb"
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
ROOT="$XDG_DATA_HOME/$IDENTIFIER"
APP_DIR="$ROOT/app"
DESKTOP_DIR="$XDG_DATA_HOME/applications"
DESKTOP="$DESKTOP_DIR/$NAME.desktop"

MODE="install"
QUIET=0
NO_LAUNCH=0

say() { [ "$QUIET" = 1 ] || printf '%s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'USAGE'
OmpWeb Kylin installer

Usage:
  ./installer [--quiet] [--no-launch]
  ./installer --uninstall [--quiet]

Installs to:
  ~/.local/share/com.ompweb.desktop/app
and creates:
  ~/.local/share/applications/OmpWeb.desktop
  ~/.local/share/com.ompweb.desktop/uninstall
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --uninstall) MODE="uninstall"; shift ;;
        --quiet|-q) QUIET=1; shift ;;
        --no-launch) NO_LAUNCH=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option: $1" ;;
    esac
done

uninstall_app() {
    rm -rf "$APP_DIR"
    rm -f "$ROOT/uninstall" "$DESKTOP"
    rmdir "$ROOT" 2>/dev/null || true
    say "OmpWeb removed from $APP_DIR (shared ~/.omp data preserved)."
}

if [ "$MODE" = "uninstall" ]; then
    uninstall_app
    exit 0
fi

PAYLOAD_LINE=$(awk '/^__PAYLOAD_BELOW__$/{print NR; exit}' "$0")
[ -n "$PAYLOAD_LINE" ] || die "installer payload is missing (run the packaged installer, not this raw script)"

TMP=$(mktemp -d "${TMPDIR:-/tmp}/ompweb-installer.XXXXXX")
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT HUP INT TERM

tail -n +$((PAYLOAD_LINE + 1)) "$0" | tar -xzf - -C "$TMP"
[ -x "$TMP/OmpWeb/bin/ompweb-desktop" ] || die "installer payload is corrupt (missing bin/ompweb-desktop)"
[ -x "$TMP/OmpWeb/libexec/ompweb/ompweb" ] || die "installer payload is corrupt (missing libexec/ompweb/ompweb)"
[ -x "$TMP/OmpWeb/libexec/ompweb/ompweb-omp" ] || die "installer payload is corrupt (missing libexec/ompweb/ompweb-omp)"
[ -f "$TMP/OmpWeb/libexec/ompweb/dist/index.html" ] || die "installer payload is corrupt (missing libexec/ompweb/dist/index.html)"

say "Installing OmpWeb to $APP_DIR..."
mkdir -p "$ROOT" "$DESKTOP_DIR"
rm -rf "$APP_DIR"
mv "$TMP/OmpWeb" "$APP_DIR"
chmod 755 "$APP_DIR/bin/ompweb-desktop" "$APP_DIR/libexec/ompweb/ompweb" "$APP_DIR/libexec/ompweb/ompweb-omp"

cat >"$ROOT/uninstall" <<UNINSTALL
#!/bin/sh
set -eu
rm -rf "$APP_DIR"
rm -f "$ROOT/uninstall" "$DESKTOP"
rmdir "$ROOT" 2>/dev/null || true
echo "OmpWeb removed (shared ~/.omp sessions and settings preserved)."
UNINSTALL
chmod 755 "$ROOT/uninstall"

cat >"$DESKTOP" <<DESKTOP_ENTRY
[Desktop Entry]
Version=1.0
Type=Application
Name=OmpWeb
Comment=Desktop Workspace for the oh-my-pi (omp) Coding Agent (Kylin MyGO Sidecar build)
Exec=$APP_DIR/bin/ompweb-desktop
Icon=$APP_DIR/share/icons/ompweb.png
Terminal=false
Categories=Development;IDE;
StartupWMClass=com.ompweb.desktop
DESKTOP_ENTRY
chmod 644 "$DESKTOP"

if [ "$NO_LAUNCH" = 0 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    setsid "$APP_DIR/bin/ompweb-desktop" >/dev/null 2>&1 &
fi

say "Installed. Launcher: $APP_DIR/bin/ompweb-desktop"
say "Uninstall: $ROOT/uninstall"
exit 0
__PAYLOAD_BELOW__
