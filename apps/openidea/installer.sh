#!/usr/bin/env bash
# OpenIDEA Kylin self-extracting installer.
#
# Installs the MyGO desktop shell + upstream static musl openidea-server backend,
# patched WebKitGTK 4.0 frontend dist and the bundled Kylin-native LSP toolset
# into standard XDG directories on Kylin V10 (glibc 2.31 / WebKitGTK 4.0):
#   <XDG_DATA_HOME>/com.openidea.desktop/app/bin/openidea-desktop
#   <XDG_DATA_HOME>/com.openidea.desktop/app/libexec/openidea-server
#   <XDG_DATA_HOME>/com.openidea.desktop/app/share/openidea/dist
#   <XDG_DATA_HOME>/com.openidea.desktop/app/share/openidea/tools
#   <XDG_DATA_HOME>/com.openidea.desktop/app/share/openidea/plugins   (seeded on first launch into dataDir/plugins)
#   <XDG_DATA_HOME>/applications/OpenIDEA.desktop
#   <XDG_DATA_HOME>/com.openidea.desktop/uninstall
#
# Usage:
#   ./installer [--quiet] [--no-launch]
#   ./installer --uninstall [--quiet]

set -euo pipefail

IDENTIFIER="com.openidea.desktop"
NAME="OpenIDEA"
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
OpenIDEA Kylin installer

Usage:
  ./installer [--quiet] [--no-launch]
  ./installer --uninstall [--quiet]

Installs to:
  ~/.local/share/com.openidea.desktop/app
and creates:
  ~/.local/share/applications/OpenIDEA.desktop
  ~/.local/share/com.openidea.desktop/uninstall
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
    say "OpenIDEA removed from $APP_DIR"
}

if [ "$MODE" = "uninstall" ]; then
    uninstall_app
    exit 0
fi

PAYLOAD_LINE=$(awk '/^__PAYLOAD_BELOW__$/{print NR; exit}' "$0")
[ -n "$PAYLOAD_LINE" ] || die "installer payload is missing (run the packaged installer, not this raw script)"

TMP=$(mktemp -d "${TMPDIR:-/tmp}/openidea-installer.XXXXXX")
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT HUP INT TERM

tail -n +$((PAYLOAD_LINE + 1)) "$0" | tar -xzf - -C "$TMP"
[ -x "$TMP/OpenIDEA/bin/openidea-desktop" ] || die "installer payload is corrupt (missing bin/openidea-desktop)"
[ -x "$TMP/OpenIDEA/libexec/openidea-server" ] || die "installer payload is corrupt (missing libexec/openidea-server)"
[ -f "$TMP/OpenIDEA/share/openidea/dist/index.html" ] || die "installer payload is corrupt (missing share/openidea/dist/index.html)"

say "Installing OpenIDEA to $APP_DIR..."
mkdir -p "$ROOT" "$DESKTOP_DIR"
rm -rf "$APP_DIR"
mv "$TMP/OpenIDEA" "$APP_DIR"
chmod 755 "$APP_DIR/bin/openidea-desktop" "$APP_DIR/libexec/openidea-server"

cat >"$ROOT/uninstall" <<UNINSTALL
#!/bin/sh
set -eu
rm -rf "$APP_DIR"
rm -f "$ROOT/uninstall" "$DESKTOP"
rmdir "$ROOT" 2>/dev/null || true
echo "OpenIDEA removed (data directory, if present, kept at $ROOT/data)."
UNINSTALL
chmod 755 "$ROOT/uninstall"

cat >"$DESKTOP" <<DESKTOP_ENTRY
[Desktop Entry]
Version=1.0
Type=Application
Name=OpenIDEA
Comment=IDE with Java, Go, Python, frontend and AI support (Kylin MyGO Sidecar build)
Exec=$APP_DIR/bin/openidea-desktop
Icon=$APP_DIR/share/icons/openidea.png
Terminal=false
Categories=Development;IDE;
StartupWMClass=com.openidea.desktop
DESKTOP_ENTRY
chmod 644 "$DESKTOP"

if [ "$NO_LAUNCH" = 0 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    setsid "$APP_DIR/bin/openidea-desktop" >/dev/null 2>&1 &
fi

say "Installed. Launcher: $APP_DIR/bin/openidea-desktop"
say "Uninstall: $ROOT/uninstall"
exit 0
__PAYLOAD_BELOW__
