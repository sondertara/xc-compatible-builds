#!/usr/bin/env bash
set -euo pipefail

resolve_self() {
  local target="$1"
  if command -v readlink >/dev/null 2>&1; then
    local resolved=""
    if resolved="$(readlink -f "$target" 2>/dev/null)"; then
      printf '%s\n' "$resolved"
      return 0
    fi
  fi
  local dir
  while [ -L "$target" ]; do
    dir="$(cd -P "$(dirname "$target")" && pwd)"
    target="$(readlink "$target")"
    [[ "$target" != /* ]] && target="$dir/$target"
  done
  dir="$(cd -P "$(dirname "$target")" && pwd)"
  printf '%s/%s\n' "$dir" "$(basename "$target")"
}

SELF_PATH="$(resolve_self "$0")"
SCRIPT_DIR="$(cd -P "$(dirname "$SELF_PATH")" && pwd)"
if [ -x "$SCRIPT_DIR/omp-gui" ]; then
  APP_DIR="$SCRIPT_DIR"
else
  APP_DIR="$(cd -P "$SCRIPT_DIR/.." && pwd)"
fi

MAIN_BIN="$APP_DIR/omp-gui"
if [ ! -x "$MAIN_BIN" ]; then
  echo "[ompgui-launcher] executable not found: $MAIN_BIN" >&2
  exit 127
fi

has_no_sandbox=0
for arg in "$@"; do
  if [ "$arg" = "--no-sandbox" ]; then
    has_no_sandbox=1
    break
  fi
done

use_no_sandbox=0
if [ "$has_no_sandbox" -eq 0 ] && [ "${OMP_GUI_FORCE_SANDBOX:-0}" != "1" ]; then
  SANDBOX_BIN="$APP_DIR/chrome-sandbox"
  if [ -e "$SANDBOX_BIN" ] && [ -u "$SANDBOX_BIN" ]; then
    sandbox_uid="$(stat -c '%u' "$SANDBOX_BIN" 2>/dev/null || echo 1)"
    if [ "$sandbox_uid" != "0" ]; then
      use_no_sandbox=1
    fi
  else
    use_no_sandbox=1
  fi
fi

if [ "$use_no_sandbox" -eq 1 ]; then
  exec "$MAIN_BIN" --no-sandbox "$@"
else
  exec "$MAIN_BIN" "$@"
fi
