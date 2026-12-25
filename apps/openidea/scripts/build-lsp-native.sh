#!/usr/bin/env bash
# Build Kylin V10 (glibc 2.31, x86_64/aarch64) native language server binaries
# inside a glibc 2.31 container (debian:bullseye):
#   - java-analyzer v0.3.36 (Rust) from l0ng-ai/java-analyzer
#   - sqls v0.2.48 (Go, cgo for godror) from sqls-server/sqls
#   - lemminx 0.40.1 (GraalVM native-image) from eclipse-lemminx/lemminx
#
# Requires: gcc/make/git/curl/file/binutils/xz-utils tar, Rust (cargo), Go
# (for sqls cgo build) and network access. Downloads GraalVM Community JDK
# 25.0.2 into a temp dir.
set -euo pipefail

OUT_DIR="${1:?usage: build-lsp-native.sh <out-bin-dir>}"
OUT_DIR="$(mkdir -p "$OUT_DIR" && cd "$OUT_DIR" && pwd)"

JAVA_ANALYZER_VERSION="${JAVA_ANALYZER_VERSION:-0.3.36}"
SQLS_VERSION="${SQLS_VERSION:-0.2.48}"
LEMMINX_VERSION="${LEMMINX_VERSION:-0.40.1}"
GRAALVM_VERSION="${GRAALVM_VERSION:-25.0.2}"

case "$(uname -m)" in
    x86_64|amd64) GRAAL_ARCH="x64" ;;
    aarch64|arm64) GRAAL_ARCH="aarch64" ;;
    *) echo "unsupported arch $(uname -m)" >&2; exit 1 ;;
esac

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/openidea-lsp-native.XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT HUP INT TERM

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

echo "== Building java-analyzer v${JAVA_ANALYZER_VERSION} (Rust, glibc 2.31) =="
if ! command -v cargo >/dev/null 2>&1; then
    echo "cargo not found; install a Rust stable toolchain first" >&2
    exit 1
fi
git clone --depth 1 --branch "v${JAVA_ANALYZER_VERSION}" \
    https://github.com/l0ng-ai/java-analyzer.git "$WORK_DIR/java-analyzer"
(
    cd "$WORK_DIR/java-analyzer"
    export CARGO_PROFILE_RELEASE_STRIP=debuginfo
    export CARGO_PROFILE_RELEASE_DEBUG=0
    export CARGO_PROFILE_RELEASE_LTO=fat
    export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1
    cargo build --release --locked --package java-analyzer
)
cp "$WORK_DIR/java-analyzer/target/release/java-analyzer" "$OUT_DIR/java-analyzer"
chmod 755 "$OUT_DIR/java-analyzer"
audit_binary "$OUT_DIR/java-analyzer"
"$OUT_DIR/java-analyzer" --version || true

echo "== Building sqls v${SQLS_VERSION} (Go, cgo, glibc 2.31) =="
if ! command -v go >/dev/null 2>&1; then
    echo "go not found; install a Go toolchain first" >&2
    exit 1
fi
# sqls's default build includes the Oracle godror driver which requires cgo;
# CGO_ENABLED=0 fails to compile, so build with cgo inside the glibc 2.31 container.
CGO_ENABLED=1 GOBIN="$OUT_DIR" go install "github.com/sqls-server/sqls@v${SQLS_VERSION}"
chmod 755 "$OUT_DIR/sqls"
audit_binary "$OUT_DIR/sqls"
"$OUT_DIR/sqls" --version | head -n 1

echo "== Building lemminx ${LEMMINX_VERSION} (GraalVM native-image, glibc 2.31) =="
if [ -z "${JAVA_HOME:-}" ] || [ ! -x "${JAVA_HOME}/bin/native-image" ]; then
    echo "Downloading GraalVM Community JDK ${GRAALVM_VERSION} (${GRAAL_ARCH})..."
    GRAAL_ARCHIVE="graalvm-community-jdk-${GRAALVM_VERSION}_linux-${GRAAL_ARCH}_bin.tar.gz"
    curl -fsSL --retry 3 --retry-delay 5 \
        "https://github.com/graalvm/graalvm-ce-builds/releases/download/jdk-${GRAALVM_VERSION}/${GRAAL_ARCHIVE}" \
        -o "$WORK_DIR/$GRAAL_ARCHIVE"
    mkdir -p "$WORK_DIR/graalvm"
    tar -xzf "$WORK_DIR/$GRAAL_ARCHIVE" -C "$WORK_DIR/graalvm" --strip-components=1
    export JAVA_HOME="$WORK_DIR/graalvm"
fi
export PATH="$JAVA_HOME/bin:$PATH"
export MAVEN_OPTS="${MAVEN_OPTS:--Xmx4g}"
"$JAVA_HOME/bin/java" -version
"$JAVA_HOME/bin/native-image" --version

git clone --depth 1 --branch "$LEMMINX_VERSION" \
    https://github.com/eclipse-lemminx/lemminx.git "$WORK_DIR/lemminx"
(
    cd "$WORK_DIR/lemminx"
    chmod +x mvnw
    ./mvnw -B package -Dnative -DskipTests -Dcbi.jarsigner.skip=true \
        -Dgraalvm.static=-H:+StaticExecutableWithDynamicLibC
)
LEM_BIN="$(find "$WORK_DIR/lemminx/org.eclipse.lemminx/target" -maxdepth 1 -type f -perm -u+x -name 'lemminx-*' | head -n1)"
if [ -z "$LEM_BIN" ]; then
    echo "lemminx native binary not found under org.eclipse.lemminx/target" >&2
    ls -la "$WORK_DIR/lemminx/org.eclipse.lemminx/target" | head -30 >&2 || true
    exit 1
fi
echo "Found lemminx native binary: $LEM_BIN"
cp "$LEM_BIN" "$OUT_DIR/lemminx"
chmod 755 "$OUT_DIR/lemminx"
audit_binary "$OUT_DIR/lemminx"
file "$OUT_DIR/lemminx"

sha256sum "$OUT_DIR/java-analyzer" "$OUT_DIR/sqls" "$OUT_DIR/lemminx" > "$OUT_DIR/SHA256SUMS"
echo "Built Kylin-native LSP binaries in $OUT_DIR:"
ls -lh "$OUT_DIR"
