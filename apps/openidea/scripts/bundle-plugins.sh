#!/usr/bin/env bash
# Download, SHA-256 verify and expand pinned OpenIDEA .oiplugin packages into
# the installed plugin layout consumed by OpenIDEA:
#   <out>/<id>/<version>/...payload...   (+ active pointer file)
#
# The packages are installed from the official openidea-plugins index release.
# Like OpenIDEA's own installer we deliberately do not create `.package-hash`
# or `.awaiting-start`: the app computes the BLAKE3 package hash and writes the
# grant ledger when the user approves permissions on first launch.
#
# Usage: bundle-plugins.sh <out-plugins-dir> [manifest.tsv]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="${1:?usage: bundle-plugins.sh <out-plugins-dir> [manifest.tsv]}"
MANIFEST="${2:-$SCRIPT_DIR/../plugins.tsv}"

OUT_DIR="$(mkdir -p "$OUT_DIR" && cd "$OUT_DIR" && pwd)"
MANIFEST="$(cd "$(dirname "$MANIFEST")" && pwd)/$(basename "$MANIFEST")"
[ -f "$MANIFEST" ] || { echo "::error::plugin manifest not found: $MANIFEST" >&2; exit 1; }

for tool in curl sha256sum unzip awk; do
    command -v "$tool" >/dev/null 2>&1 || { echo "::error::missing required tool: $tool" >&2; exit 1; }
done

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/openidea-plugins.XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT HUP INT TERM

count=0
total_bytes=0
while IFS=$'\t' read -r id version sha256 url _rest; do
    case "$id" in ''|\#*) continue ;; esac
    if [ -z "$version" ] || [ -z "$sha256" ] || [ -z "$url" ]; then
        echo "::error::malformed manifest row: $id" >&2
        exit 1
    fi
    if ! printf '%s\n' "$id" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]*$'; then
        echo "::error::unsafe plugin id: $id" >&2
        exit 1
    fi
    if ! printf '%s\n' "$version" | grep -Eq '^[0-9A-Za-z][0-9A-Za-z.+-]*$'; then
        echo "::error::unsafe plugin version: $id $version" >&2
        exit 1
    fi

    pkg="$WORK_DIR/$id-$version.oiplugin"
    echo "Fetching $id $version ..."
    fetched=0
    for attempt in 1 2 3 4; do
        if curl -fsSL --connect-timeout 20 --max-time 300 -o "$pkg" "$url"; then
            fetched=1
            break
        fi
        if [ "$attempt" -lt 4 ]; then
            echo "  download attempt $attempt failed; retrying in 5s..." >&2
            sleep 5
        fi
    done
    if [ "$fetched" -ne 1 ]; then
        echo "::error::failed to download $id $version from $url" >&2
        exit 1
    fi
    printf '%s  %s\n' "$sha256" "$pkg" | sha256sum -c - >/dev/null

    listing="$(unzip -Z1 "$pkg")"
    if printf '%s\n' "$listing" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
        echo "::error::$id $version package contains unsafe paths" >&2
        exit 1
    fi
    if ! printf '%s\n' "$listing" | grep -qx 'plugin.toml'; then
        echo "::error::$id $version package has no root plugin.toml" >&2
        exit 1
    fi

    stage="$WORK_DIR/unpack-$id"
    rm -rf "$stage"
    mkdir -p "$stage"
    unzip -q "$pkg" -d "$stage"
    manifest_id="$(sed -nE 's/^id = "([^"]+)".*/\1/p' "$stage/plugin.toml" | head -n1)"
    manifest_version="$(sed -nE 's/^version = "([^"]+)".*/\1/p' "$stage/plugin.toml" | head -n1)"
    if [ "$manifest_id" != "$id" ] || [ "$manifest_version" != "$version" ]; then
        echo "::error::$id $version manifest mismatch (plugin.toml has $manifest_id $manifest_version)" >&2
        exit 1
    fi

    dest="$OUT_DIR/$id/$version"
    rm -rf "$OUT_DIR/$id"
    mkdir -p "$dest"
    cp -a "$stage/." "$dest/"
    # The app computes the package hash itself on first consent; never copy stale
    # install state from the package.
    rm -f "$dest/.package-hash" "$dest/.awaiting-start"
    printf '%s' "$version" > "$OUT_DIR/$id/active"
    chmod 644 "$OUT_DIR/$id/active"
    count=$((count + 1))
    size=$(stat -c '%s' "$pkg" 2>/dev/null || echo 0)
    total_bytes=$((total_bytes + size))
done < "$MANIFEST"

if [ "$count" -eq 0 ]; then
    echo "::error::no plugins found in manifest $MANIFEST" >&2
    exit 1
fi

echo "Bundled $count OpenIDEA plugins ($((total_bytes / 1048576)) MiB packages) into $OUT_DIR"
du -sh "$OUT_DIR"
