#!/usr/bin/env bash
# Assemble the bundled Kylin V10 (glibc 2.31) LSP tool tree for OpenIDEA.
# Runs in the ubuntu:20.04 build container with network access:
#   - static Go binaries: gopls, delve
#   - upstream static binaries: taplo, marksman
#   - prebuilt Kylin-native binaries (from build-lsp-native.sh): java-analyzer, sqls, lemminx
#   - static shellcheck (used by bash-language-server for shell diagnostics)
#   - js-debug DAP adapter (vscode-js-debug release; Node script, uses PATH node)
#   - npm language servers (TypeScript/JS, ESLint, Biome,
#     oxlint, Vue, Tailwind, Svelte, YAML, Bash, Dockerfile, basedpyright);
#     Node.js is NOT bundled: JS servers resolve node from the target machine PATH
#     (or a per-server custom executable configured in OpenIDEA settings)
#   - Python tools (ruff, debugpy) installed with pip --target
#
# Node.js is not bundled or version-pinned: JS language servers (.bin shims
# using `#!/usr/bin/env node`) resolve node from the target machine PATH, and
# OpenIDEA settings can override per-server executables. The MyGO adapter
# prepends tools/bin, tools/js/node_modules/.bin and tools/py/bin to PATH, and
# tools/py to PYTHONPATH, so openidea-server detects them as OnPath tools
# without any network downloads.
set -euo pipefail

OUT_DIR="${1:?usage: build-lsp-tools.sh <out-tools-dir> <native-bin-dir>}"
NATIVE_DIR="${2:?usage: build-lsp-tools.sh <out-tools-dir> <native-bin-dir>}"

OUT_DIR="$(mkdir -p "$OUT_DIR" && cd "$OUT_DIR" && pwd)"
NATIVE_DIR="$(cd "$NATIVE_DIR" && pwd)"

GOPLS_VERSION="${GOPLS_VERSION:-0.25.0}"
DELVE_VERSION="${DELVE_VERSION:-1.28.0}"
TAPLO_VERSION="${TAPLO_VERSION:-0.10.0}"
MARKSMAN_VERSION="${MARKSMAN_VERSION:-2026-12-18}"
SHELLCHECK_VERSION="${SHELLCHECK_VERSION:-0.12.0}"
JS_DEBUG_VERSION="${JS_DEBUG_VERSION:-1.151.0}"
BIOME_VERSION="${BIOME_VERSION:-2.6.12}"
VTSLS_VERSION="${VTSLS_VERSION:-0.3.0}"
TYPESCRIPT_VERSION="${TYPESCRIPT_VERSION:-6.0.3}"
TS_LS_VERSION="${TS_LS_VERSION:-6.1.0}"
VSCODE_LS_VERSION="${VSCODE_LS_VERSION:-4.10.0}"
VUE_LS_VERSION="${VUE_LS_VERSION:-3.4.4}"
TAILWIND_LS_VERSION="${TAILWIND_LS_VERSION:-0.16.0}"
SVELTE_LS_VERSION="${SVELTE_LS_VERSION:-0.19.3}"
TS_SVELTE_PLUGIN_VERSION="${TS_SVELTE_PLUGIN_VERSION:-0.3.56}"
YAML_LS_VERSION="${YAML_LS_VERSION:-2.0.0}"
BASH_LS_VERSION="${BASH_LS_VERSION:-5.8.1}"
DOCKERFILE_LS_VERSION="${DOCKERFILE_LS_VERSION:-0.15.0}"
BASEDPYRIGHT_VERSION="${BASEDPYRIGHT_VERSION:-1.40.3}"
OXLINT_VERSION="${OXLINT_VERSION:-1.99.0}"
DEBUGPY_VERSION="${DEBUGPY_VERSION:-1.8.14}"
RUFF_VERSION="${RUFF_VERSION:-0.17.8}"

case "$(uname -m)" in
    x86_64|amd64) TAPLO_ARCH="x86_64"; MARKSMAN_ARCH="x64"; SHELLCHECK_ARCH="x86_64" ;;
    aarch64|arm64) TAPLO_ARCH="aarch64"; MARKSMAN_ARCH="arm64"; SHELLCHECK_ARCH="aarch64" ;;
    *) echo "unsupported arch $(uname -m)" >&2; exit 1 ;;
esac

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/openidea-lsp-tools.XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT HUP INT TERM

mkdir -p "$OUT_DIR/bin" "$OUT_DIR/js" "$OUT_DIR/py"

audit_binary() {
    local bin="$1"
    local max_glibc
    max_glibc="$(objdump -T "$bin" 2>/dev/null | grep -oE 'GLIBC_[0-9.]+' | sort -V | tail -1 || true)"
    echo "$(basename "$bin") max GLIBC: ${max_glibc:-none (static)}"
    if [ -n "$max_glibc" ] && [ "$(printf '%s\n%s\n' GLIBC_2.31 "$max_glibc" | sort -V | tail -1)" != "GLIBC_2.31" ]; then
        echo "::error::$(basename "$bin") requires $max_glibc > GLIBC_2.31" >&2
        exit 1
    fi
}

echo "== Go tools: gopls v${GOPLS_VERSION}, delve v${DELVE_VERSION} (CGO_ENABLED=0) =="
export GOBIN="$OUT_DIR/bin"
CGO_ENABLED=0 go install "golang.org/x/tools/gopls@v${GOPLS_VERSION}"
CGO_ENABLED=0 go install "github.com/go-delve/delve/cmd/dlv@v${DELVE_VERSION}"

echo "== Static upstream binaries: taplo ${TAPLO_VERSION}, marksman ${MARKSMAN_VERSION} =="
curl -fsSL --retry 3 --retry-delay 5 \
    "https://github.com/tamasfe/taplo/releases/download/${TAPLO_VERSION}/taplo-linux-${TAPLO_ARCH}.gz" \
    -o "$WORK_DIR/taplo.gz"
gunzip -cf "$WORK_DIR/taplo.gz" > "$OUT_DIR/bin/taplo"
curl -fsSL --retry 3 --retry-delay 5 \
    "https://github.com/artempyanykh/marksman/releases/download/${MARKSMAN_VERSION}/marksman-linux-${MARKSMAN_ARCH}" \
    -o "$OUT_DIR/bin/marksman"
SC_ARCHIVE="shellcheck-v${SHELLCHECK_VERSION}.linux.${SHELLCHECK_ARCH}.tar.xz"
curl -fsSL --retry 3 --retry-delay 5 \
    "https://github.com/koalaman/shellcheck/releases/download/v${SHELLCHECK_VERSION}/${SC_ARCHIVE}" \
    -o "$WORK_DIR/$SC_ARCHIVE"
tar -xJf "$WORK_DIR/$SC_ARCHIVE" -C "$WORK_DIR"
cp "$WORK_DIR/shellcheck-v${SHELLCHECK_VERSION}/shellcheck" "$OUT_DIR/bin/shellcheck"
chmod 755 "$OUT_DIR/bin/taplo" "$OUT_DIR/bin/marksman" "$OUT_DIR/bin/shellcheck"

echo "== JavaScript debugger: js-debug v${JS_DEBUG_VERSION} (Node DAP adapter) =="
JS_DEBUG_ASSET="js-debug-dap-v${JS_DEBUG_VERSION}.tar.gz"
curl -fsSL --retry 3 --retry-delay 5 \
    "https://github.com/microsoft/vscode-js-debug/releases/download/v${JS_DEBUG_VERSION}/${JS_DEBUG_ASSET}" \
    -o "$WORK_DIR/$JS_DEBUG_ASSET"
mkdir -p "$OUT_DIR/js-debug"
rm -rf "$OUT_DIR/js-debug"/*
tar -xzf "$WORK_DIR/$JS_DEBUG_ASSET" -C "$OUT_DIR/js-debug"
if [ ! -f "$OUT_DIR/js-debug/js-debug/src/dapDebugServer.js" ]; then
    echo "::error::dapDebugServer.js not found inside $JS_DEBUG_ASSET" >&2
    find "$OUT_DIR/js-debug" -maxdepth 3 >&2 || true
    exit 1
fi
cat > "$OUT_DIR/bin/js-debug-adapter" <<'EOF'
#!/bin/sh
DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec node "$DIR/js-debug/js-debug/src/dapDebugServer.js" "$@"
EOF
chmod 755 "$OUT_DIR/bin/js-debug-adapter"
node --check "$OUT_DIR/js-debug/js-debug/src/dapDebugServer.js"

echo "== Kylin-native binaries: java-analyzer, sqls, lemminx =="
# Note: GitHub artifact archives may reset file modes to 0644, so check for a
# regular file (not -x) and chmod after copying.
for name in java-analyzer sqls lemminx; do
    if [ ! -f "$NATIVE_DIR/$name" ]; then
        echo "::error::missing native binary $NATIVE_DIR/$name" >&2
        ls -la "$NATIVE_DIR" >&2 || true
        exit 1
    fi
    cp "$NATIVE_DIR/$name" "$OUT_DIR/bin/$name"
    chmod 755 "$OUT_DIR/bin/$name"
done

echo "== Using Node.js / npm from PATH (not bundled; runtime uses the machine's Node) =="
for tool in node npm; do
    command -v "$tool" >/dev/null 2>&1 || { echo "::error::$tool not found on PATH (install Node.js for the build; e.g. actions/setup-node)" >&2; exit 1; }
done
node --version
npm --version

echo "== npm language servers =="
export npm_config_cache="$WORK_DIR/npm-cache"
npm install --prefix "$OUT_DIR/js" --no-audit --no-fund --omit=dev \
    "@biomejs/biome@${BIOME_VERSION}" \
    "@vtsls/language-server@${VTSLS_VERSION}" \
    "typescript@${TYPESCRIPT_VERSION}" \
    "typescript-language-server@${TS_LS_VERSION}" \
    "vscode-langservers-extracted@${VSCODE_LS_VERSION}" \
    "@vue/language-server@${VUE_LS_VERSION}" \
    "@tailwindcss/language-server@${TAILWIND_LS_VERSION}" \
    "svelte-language-server@${SVELTE_LS_VERSION}" \
    "typescript-svelte-plugin@${TS_SVELTE_PLUGIN_VERSION}" \
    "yaml-language-server@${YAML_LS_VERSION}" \
    "bash-language-server@${BASH_LS_VERSION}" \
    "dockerfile-language-server-nodejs@${DOCKERFILE_LS_VERSION}" \
    "basedpyright@${BASEDPYRIGHT_VERSION}" \
    "oxlint@${OXLINT_VERSION}"

echo "== Python tools: debugpy ${DEBUGPY_VERSION}, ruff ${RUFF_VERSION} =="
python3 -m pip install --quiet --upgrade pip setuptools wheel
python3 -m pip install --no-cache-dir --target "$OUT_DIR/py" \
    "debugpy==${DEBUGPY_VERSION}" "ruff==${RUFF_VERSION}"

echo "== ABI audit & smoke =="
for bin in gopls dlv taplo marksman shellcheck java-analyzer sqls lemminx; do
    audit_binary "$OUT_DIR/bin/$bin"
done
"$OUT_DIR/bin/gopls" version | head -1
"$OUT_DIR/bin/dlv" version | head -1
"$OUT_DIR/bin/taplo" --version
"$OUT_DIR/bin/marksman" --version
"$OUT_DIR/bin/java-analyzer" --version || true
"$OUT_DIR/bin/sqls" --version | head -1
"$OUT_DIR/bin/shellcheck" --version | sed -n '2p'

for cmd in biome vtsls typescript-language-server vscode-eslint-language-server \
           vscode-json-language-server vscode-css-language-server vscode-html-language-server \
           vue-language-server tailwindcss-language-server svelteserver \
           yaml-language-server bash-language-server docker-langserver \
           basedpyright-langserver oxlint; do
    if [ ! -e "$OUT_DIR/js/node_modules/.bin/$cmd" ]; then
        echo "::error::missing npm language server command: $cmd" >&2
        ls -la "$OUT_DIR/js/node_modules/.bin" >&2 || true
        exit 1
    fi
done
if [ ! -f "$OUT_DIR/py/debugpy/__init__.py" ]; then
    echo "::error::debugpy module was not installed into $OUT_DIR/py" >&2
    exit 1
fi
if [ ! -x "$OUT_DIR/py/bin/ruff" ]; then
    echo "::error::ruff binary was not installed into $OUT_DIR/py/bin" >&2
    ls -la "$OUT_DIR/py" "$OUT_DIR/py/bin" >&2 || true
    exit 1
fi
"$OUT_DIR/py/bin/ruff" --version
test -f "$OUT_DIR/js-debug/js-debug/src/dapDebugServer.js"
node --check "$OUT_DIR/js-debug/js-debug/src/dapDebugServer.js"
echo "js-debug-adapter wrapper ready -> $(readlink -f "$OUT_DIR/bin/js-debug-adapter" 2>/dev/null || true)"

du -sh "$OUT_DIR" "$OUT_DIR/bin" "$OUT_DIR/js" 2>/dev/null || true
echo "Bundled Kylin LSP tools assembled at $OUT_DIR"
