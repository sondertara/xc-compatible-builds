#!/usr/bin/env bash
set -euo pipefail

APP_NAME="OmpGUI"
IDENTIFIER="sh.omp.gui"
INSTALL_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/$IDENTIFIER"
APP_DIR="$INSTALL_ROOT/app"
UNINSTALL_BIN="$INSTALL_ROOT/uninstall"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="$DESKTOP_DIR/${APP_NAME}.desktop"

QUIET=0
NO_LAUNCH=0
UNINSTALL=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Install or uninstall $APP_NAME ($IDENTIFIER) into XDG user directories (~/.local/share).
No root privileges required.

Options:
  --quiet       Suppress non-error output
  --no-launch   Install without launching the application afterwards
  --uninstall   Remove installed application files and desktop entry (preserves ~/.omp)
  -h, --help    Show this help message
EOF
}

log() {
  if [ "$QUIET" -eq 0 ]; then
    printf '%s\n' "$*"
  fi
}

for arg in "$@"; do
  case "$arg" in
    --quiet) QUIET=1 ;;
    --no-launch) NO_LAUNCH=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Unknown option: $arg" >&2
      usage >&2
      exit 2
      ;;
  esac
done

do_uninstall() {
  rm -rf "$APP_DIR"
  rm -f "$DESKTOP_FILE" "$UNINSTALL_BIN"
  rmdir "$INSTALL_ROOT" 2>/dev/null || true
  if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
  fi
  log "$APP_NAME uninstalled. User configuration in ~/.omp was preserved."
}

if [ "$UNINSTALL" -eq 1 ]; then
  do_uninstall
  exit 0
fi

PAYLOAD_LINE="$(awk '/^__PAYLOAD_BELOW__$/ {print NR + 1; exit 0;}' "$0")"
if [ -z "$PAYLOAD_LINE" ]; then
  echo "Invalid installer: missing payload marker." >&2
  exit 1
fi

TMP_EXTRACT="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_EXTRACT"
}
trap cleanup EXIT

log "Extracting $APP_NAME..."
tail -n +"$PAYLOAD_LINE" "$0" | tar -xz -C "$TMP_EXTRACT"

EXTRACTED_DIR=""
if [ -d "$TMP_EXTRACT/$APP_NAME" ]; then
  EXTRACTED_DIR="$TMP_EXTRACT/$APP_NAME"
else
  first_entry="$(find "$TMP_EXTRACT" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  EXTRACTED_DIR="$first_entry"
fi

if [ -z "$EXTRACTED_DIR" ] || [ ! -x "$EXTRACTED_DIR/bin/launcher" ]; then
  echo "Invalid payload: launcher not found in extracted archive." >&2
  exit 1
fi

mkdir -p "$INSTALL_ROOT" "$DESKTOP_DIR"
rm -rf "$APP_DIR"
mv "$EXTRACTED_DIR" "$APP_DIR"
chmod +x "$APP_DIR/bin/launcher"
[ -f "$APP_DIR/omp-gui" ] && chmod +x "$APP_DIR/omp-gui"

ICON_VALUE="utilities-terminal"
for candidate in "$APP_DIR/icon.png" "$APP_DIR/resources/icon.png" "$APP_DIR/resources/app.asar.unpacked/icon.png"; do
  if [ -f "$candidate" ]; then
    ICON_VALUE="$candidate"
    break
  fi
done

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=$APP_NAME
Comment=Native Desktop GUI for Oh My Pi
Exec="$APP_DIR/bin/launcher" %U
Icon=$ICON_VALUE
Terminal=false
Categories=Development;Utility;
StartupWMClass=omp-gui
MimeType=x-scheme-handler/omp;
EOF
chmod 644 "$DESKTOP_FILE"

cat > "$UNINSTALL_BIN" <<EOF
#!/usr/bin/env bash
set -euo pipefail
rm -rf "$APP_DIR"
rm -f "$DESKTOP_FILE" "$UNINSTALL_BIN"
rmdir "$INSTALL_ROOT" 2>/dev/null || true
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
echo "$APP_NAME uninstalled. User configuration in ~/.omp was preserved."
EOF
chmod +x "$UNINSTALL_BIN"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

log "Installed $APP_NAME to $APP_DIR"
log "Desktop entry: $DESKTOP_FILE"
log "Uninstall script: $UNINSTALL_BIN"

if [ "$NO_LAUNCH" -eq 0 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  nohup "$APP_DIR/bin/launcher" >/dev/null 2>&1 &
fi

exit 0
__PAYLOAD_BELOW__
