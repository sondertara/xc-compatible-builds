#!/usr/bin/env bash
# Build OpenIDEA frontend from upstream source with Safari 15.4 / WebKitGTK 2.38 target
# and lower color-mix() declarations into WebKitGTK 2.38-safe rgb()/rgba() expressions.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

TAG=""
SRC_DIR=""
OUT_DIR=""
REPO="https://github.com/l0ng-ai/openidea.git"

usage() {
    cat <<'USAGE'
Usage: build-web-dist.sh (--tag <vX.Y.Z> | --src <dir>) --out <dir> [--repo <url>]

Options:
  --tag <vX.Y.Z>   Upstream release tag/branch to shallow-clone into a temp dir
  --src <dir>      Existing upstream OpenIDEA source checkout directory
  --out <dir>      Output directory for patched dist/ assets (overwritten)
  --repo <url>     Upstream git URL (default: https://github.com/l0ng-ai/openidea.git)
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --tag) TAG="${2:-}"; shift 2 ;;
        --src) SRC_DIR="${2:-}"; shift 2 ;;
        --out) OUT_DIR="${2:-}"; shift 2 ;;
        --repo) REPO="${2:-}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -z "$OUT_DIR" ]; then
    echo "Error: --out is required" >&2
    usage >&2
    exit 2
fi
if [ -n "$TAG" ] && [ -n "$SRC_DIR" ]; then
    echo "Error: --tag and --src are mutually exclusive" >&2
    usage >&2
    exit 2
fi
if [ -z "$TAG" ] && [ -z "$SRC_DIR" ]; then
    echo "Error: one of --tag or --src is required" >&2
    usage >&2
    exit 2
fi

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/openidea-web-build.XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT HUP INT TERM

if [ -n "$TAG" ]; then
    echo "Shallow cloning $REPO ($TAG) into $WORK_DIR/src..."
    git clone --depth 1 --branch "$TAG" "$REPO" "$WORK_DIR/src"
    SRC_DIR="$WORK_DIR/src"
else
    SRC_DIR="$(cd "$SRC_DIR" && pwd)"
fi

if [ ! -f "$SRC_DIR/package.json" ] || [ ! -f "$SRC_DIR/vite.config.ts" ]; then
    echo "Error: OpenIDEA source checkout not found at $SRC_DIR" >&2
    exit 1
fi

STORE_ARGS=()
if [ -z "${CI:-}" ]; then
    # Keep local build caches inside /tmp so the user's home disk is untouched.
    STORE_ARGS=(--store-dir "$WORK_DIR/pnpm-store")
    export XDG_CACHE_HOME="$WORK_DIR/xdg-cache"
    export XDG_STATE_HOME="$WORK_DIR/xdg-state"
    export PNPM_HOME="$WORK_DIR/pnpm-home"
fi

(
    cd "$SRC_DIR"
    export HUSKY=0
    export COREPACK_ENABLE_STRICT=0
    export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
    PNPM_FLAGS=(
        --config.package-manager-strict=false
        --config.manage-package-manager-versions=false
    )

    pnpm install --frozen-lockfile "${PNPM_FLAGS[@]}" ${STORE_ARGS[@]+"${STORE_ARGS[@]}"}
    pnpm "${PNPM_FLAGS[@]}" build
)

if [ ! -f "$SRC_DIR/dist/index.html" ]; then
    echo "Error: expected $SRC_DIR/dist/index.html after pnpm build" >&2
    exit 1
fi

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"
cp -a "$SRC_DIR/dist/." "$OUT_DIR/"

python3 "$SCRIPT_DIR/patch-web-assets.py" --self-test
python3 "$SCRIPT_DIR/patch-web-assets.py" "$OUT_DIR"
python3 "$SCRIPT_DIR/verify-web-compat.py" --self-test
python3 "$SCRIPT_DIR/verify-web-compat.py" --dir "$OUT_DIR" --strict-css

echo "Built and verified WebKitGTK 4.0 compatible OpenIDEA frontend at $OUT_DIR"
