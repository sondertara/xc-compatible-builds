#!/usr/bin/env python3
"""Resolve OpenIDEA plugin pins to the newest API-compatible stable versions.

The manifest (`plugins.tsv`) is both the curated plugin allowlist and a lockfile:
every build downloads exactly the pinned package and verifies its SHA-256.  This
script refreshes the locked versions against the official openidea-plugins
index for a target OpenIDEA Plugin API version:

  * keeps the manifest's plugin IDs and row order (curated allowlist);
  * chooses the newest non-prerelease, non-revoked version whose
    `engines.openidea` requirement matches the target API version;
  * writes id, version, sha256 and package URL back into the manifest.

Usage:
  resolve-plugins.py --openidea-tag v0.1.64 --write
  resolve-plugins.py --api-version 1.27 --index-file /path/to/index.json
  resolve-plugins.py --self-test
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urljoin

DEFAULT_INDEX_URL = "https://github.com/l0ng-ai/openidea-plugins/releases/download/index/index.json"
OPENIDEA_RUNTIME_URL = "https://raw.githubusercontent.com/l0ng-ai/openidea/{tag}/crates/ide-plugin/src/runtime.rs"
DEFAULT_MANIFEST = Path(__file__).resolve().parent.parent / "plugins.tsv"

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
API_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")
CARET_RE = re.compile(r"^\^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
API_CONST_RE = re.compile(r'pub\s+const\s+API_VERSION\s*:\s*&str\s*=\s*"([^"]+)"\s*;')
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*$")


class ResolveError(RuntimeError):
    pass


@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int = 0
    prerelease: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> "SemVer":
        match = SEMVER_RE.match(text.strip())
        if not match:
            raise ResolveError(f"invalid semantic version: {text!r}")
        major, minor, patch, pre = match.groups()
        prerelease = tuple(pre.split(".")) if pre else ()
        return cls(int(major), int(minor), int(patch), prerelease)

    @classmethod
    def parse_api(cls, text: str) -> "SemVer":
        match = API_RE.match(text.strip())
        if not match:
            raise ResolveError(f"invalid plugin API version: {text!r}")
        major, minor, patch = match.groups()
        return cls(int(major), int(minor), int(patch or 0))

    def sort_key(self) -> tuple[Any, ...]:
        # SemVer precedence: numeric prerelease identifiers sort before
        # alphanumeric ones, and a release sorts after all prereleases.
        pre = tuple(
            (0, int(part)) if part.isdigit() else (1, part)
            for part in self.prerelease
        )
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, pre)

    def __lt__(self, other: "SemVer") -> bool:
        return self.sort_key() < other.sort_key()


def constraint_matches(constraint: str, api: SemVer) -> bool:
    """Match one `engines.openidea` caret comparator (e.g. `^1.26`)."""
    match = CARET_RE.match(constraint.strip())
    if not match:
        return False
    major_s, minor_s, patch_s = match.groups()
    major = int(major_s)
    minor = int(minor_s) if minor_s is not None else None
    patch = int(patch_s) if patch_s is not None else 0
    lower = (major, minor or 0, patch)
    if major > 0:
        upper = (major + 1, 0, 0)
    elif minor is None:
        upper = (1, 0, 0)
    elif minor > 0:
        upper = (0, minor + 1, 0)
    elif patch_s is None:
        upper = (0, 1, 0)
    else:
        upper = (0, 0, patch + 1)
    have = (api.major, api.minor, api.patch)
    return lower <= have < upper


def engine_compatible(engine: str, api: SemVer) -> bool:
    """Whether all comma-separated requirements in `engine` accept `api`.

    OpenIDEA's index stores e.g. `^1.19, ^1.21` when the manifest requirement
    (`^1.19`) and the component's built-for API (`^1.21`) both apply; every
    comparator must match, just like semver's `VersionReq` with `,`.
    """
    parts = [part.strip() for part in engine.split(",") if part.strip()]
    return bool(parts) and all(constraint_matches(part, api) for part in parts)


def parse_runtime_api(text: str) -> SemVer:
    match = API_CONST_RE.search(text)
    if not match:
        raise ResolveError("API_VERSION constant not found in runtime.rs")
    return SemVer.parse_api(match.group(1))


def fetch_bytes(url: str, *, timeout: int = 120, attempts: int = 3) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "xc-compatible-builds-resolve-plugins", "Accept": "*/*"},
    )
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read(256 << 20)
                if len(data) >= (256 << 20):
                    raise ResolveError(f"{url}: package is larger than 256 MiB")
                return data
        except urllib.error.HTTPError as exc:
            # A 4xx is not worth retrying, except GitHub's transient 429.
            if exc.code != 429 and 400 <= exc.code < 500:
                raise ResolveError(f"failed to fetch {url}: {exc}") from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt < attempts:
            time.sleep(attempt * 2)
    raise ResolveError(f"failed to fetch {url}: {last_error}")


def fetch_text(url: str, *, timeout: int = 60, attempts: int = 3) -> str:
    return fetch_bytes(url, timeout=timeout, attempts=attempts).decode("utf-8")


def load_index(index_file: Path | None, index_url: str) -> dict[str, Any]:
    text = index_file.read_text(encoding="utf-8") if index_file else fetch_text(index_url)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ResolveError(f"plugin index is not valid JSON: {exc}") from exc
    if data.get("format") != 1:
        raise ResolveError(f"unsupported plugin index format: {data.get('format')!r}")
    if not isinstance(data.get("plugins"), list):
        raise ResolveError("plugin index has no plugins list")
    if not isinstance(data.get("revoked", []), list):
        raise ResolveError("plugin index has an invalid revoked list")
    return data


def revocation_reason(index: dict[str, Any], plugin_id: str, version: str) -> str | None:
    for entry in index.get("revoked", []):
        if not isinstance(entry, dict) or entry.get("id") != plugin_id:
            continue
        versions = entry.get("versions") or []
        if not versions or version in versions:
            return str(entry.get("reason") or "revoked")
    return None


@dataclass(frozen=True)
class PluginChoice:
    plugin_id: str
    version: str
    url: str
    engine: str


def resolve_choice(plugin_id: str, index: dict[str, Any], index_url: str, api: SemVer) -> PluginChoice:
    candidates = [entry for entry in index["plugins"] if isinstance(entry, dict) and entry.get("id") == plugin_id]
    if not candidates:
        raise ResolveError(f"{plugin_id}: not found in plugin index")

    best: tuple[SemVer, dict[str, Any]] | None = None
    skipped: list[str] = []
    for entry in candidates:
        raw_version = entry.get("version")
        if not isinstance(raw_version, str):
            raise ResolveError(f"{plugin_id}: index entry has no version")
        try:
            version = SemVer.parse(raw_version)
        except ResolveError as exc:
            skipped.append(f"{raw_version}: {exc}")
            continue
        engine = entry.get("engine")
        if not isinstance(engine, str) or not engine.strip():
            skipped.append(f"{raw_version}: missing engine requirement")
            continue
        if version.prerelease:
            skipped.append(f"{raw_version}: prerelease")
            continue
        reason = revocation_reason(index, plugin_id, raw_version)
        if reason:
            skipped.append(f"{raw_version}: revoked ({reason})")
            continue
        if not engine_compatible(engine, api):
            skipped.append(f"{raw_version}: engine {engine!r} incompatible with API {api.major}.{api.minor}.{api.patch}")
            continue
        download = entry.get("download")
        if not isinstance(download, str) or not download.strip():
            raise ResolveError(f"{plugin_id} {raw_version}: missing download in plugin index")
        if best is None or best[0] < version:
            best = (version, entry)

    if best is None:
        details = "; ".join(skipped) if skipped else "no versions listed"
        raise ResolveError(f"{plugin_id}: no compatible stable version for API {api.major}.{api.minor}.{api.patch} ({details})")

    version, entry = best
    download = str(entry["download"])
    return PluginChoice(
        plugin_id=plugin_id,
        version=str(entry["version"]),
        url=urljoin(index_url, download),
        engine=str(entry["engine"]),
    )


def package_sha256(choice: PluginChoice, api: SemVer) -> str:
    """Download a resolved package once and return its archive SHA-256.

    The official index's `digest` is OpenIDEA's BLAKE3 content digest (signed
    over the unpacked files), not the archive SHA-256 checked by
    `bundle-plugins.sh`; the lockfile pins the exact archive bytes instead.
    """
    data = fetch_bytes(choice.url, timeout=180)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if any(Path(name).is_absolute() or ".." in Path(name).parts for name in names):
                raise ResolveError(f"{choice.plugin_id} {choice.version}: package contains unsafe paths")
            try:
                manifest = archive.read("plugin.toml").decode("utf-8")
            except KeyError as exc:
                raise ResolveError(f"{choice.plugin_id} {choice.version}: package has no root plugin.toml") from exc
    except zipfile.BadZipFile as exc:
        raise ResolveError(f"{choice.plugin_id} {choice.version}: invalid .oiplugin archive: {exc}") from exc

    def field(name: str) -> str | None:
        match = re.search(rf'(?m)^{re.escape(name)}\s*=\s*["\']([^"\']+)["\']', manifest)
        return match.group(1) if match else None

    if field("id") != choice.plugin_id or field("version") != choice.version:
        raise ResolveError(
            f"{choice.plugin_id} {choice.version}: package manifest mismatch "
            f"(plugin.toml has {field('id')} {field('version')})"
        )
    manifest_engine = field("engines.openidea")
    if manifest_engine and not engine_compatible(manifest_engine, api):
        raise ResolveError(
            f"{choice.plugin_id} {choice.version}: manifest engines.openidea {manifest_engine!r} "
            f"incompatible with API {api.major}.{api.minor}.{api.patch}"
        )
    return hashlib.sha256(data).hexdigest()


@dataclass
class ManifestRow:
    plugin_id: str
    version: str
    sha256: str
    url: str


def parse_manifest(path: Path) -> tuple[list[str], list[ManifestRow], bool]:
    if not path.is_file():
        raise ResolveError(f"manifest not found: {path}")
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    rows: list[ManifestRow] = []
    seen: set[str] = set()
    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            raise ResolveError(f"{path}:{lineno}: expected id<TAB>version<TAB>sha256<TAB>url")
        plugin_id, version, sha256, url = parts[:4]
        if not PLUGIN_ID_RE.match(plugin_id):
            raise ResolveError(f"{path}:{lineno}: unsafe plugin id {plugin_id!r}")
        try:
            SemVer.parse(version)
        except ResolveError as exc:
            raise ResolveError(f"{path}:{lineno}: {exc}") from exc
        if not SHA256_RE.match(sha256):
            raise ResolveError(f"{path}:{lineno}: invalid sha256 for {plugin_id}")
        if not url.startswith(("http://", "https://")):
            raise ResolveError(f"{path}:{lineno}: invalid package URL for {plugin_id}")
        if plugin_id in seen:
            raise ResolveError(f"{path}:{lineno}: duplicate plugin id {plugin_id}")
        seen.add(plugin_id)
        rows.append(ManifestRow(plugin_id, version, sha256, url))
    if not rows:
        raise ResolveError(f"{path}: no plugin rows found")
    return lines, rows, text.endswith("\n")


def resolve_manifest(
    lines: list[str],
    rows: list[ManifestRow],
    index: dict[str, Any],
    index_url: str,
    api: SemVer,
    sha256_for: Callable[[PluginChoice, SemVer], str],
) -> tuple[list[str], list[tuple[ManifestRow, PluginChoice]]]:
    choices = {row.plugin_id: resolve_choice(row.plugin_id, index, index_url, api) for row in rows}
    by_id = {row.plugin_id: row for row in rows}
    changes: list[tuple[ManifestRow, PluginChoice]] = []
    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(line)
            continue
        plugin_id = line.split("\t", 1)[0]
        old = by_id[plugin_id]
        choice = choices[plugin_id]
        if old.version == choice.version:
            # Keep the pinned line untouched: the build verifies this exact
            # archive, so unrelated index rewrites cannot silently replace it.
            out_lines.append(line)
            continue
        sha256 = sha256_for(choice, api)
        if not SHA256_RE.match(sha256):
            raise ResolveError(f"{plugin_id} {choice.version}: invalid computed archive sha256 {sha256!r}")
        changes.append((old, choice))
        out_lines.append(f"{plugin_id}\t{choice.version}\t{sha256}\t{choice.url}")
    return out_lines, changes


def write_manifest(path: Path, lines: list[str], final_newline: bool) -> None:
    text = "\n".join(lines) + ("\n" if final_newline else "")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def resolve_api_version(args: argparse.Namespace) -> tuple[SemVer, str]:
    if sum(bool(x) for x in (args.api_version, args.runtime_file, args.openidea_tag)) != 1:
        raise ResolveError("exactly one of --api-version, --runtime-file or --openidea-tag is required")
    if args.api_version:
        return SemVer.parse_api(args.api_version), f"api-version {args.api_version}"
    if args.runtime_file:
        return parse_runtime_api(Path(args.runtime_file).read_text(encoding="utf-8")), f"runtime file {args.runtime_file}"
    tag = args.openidea_tag
    if not tag.startswith("v"):
        tag = f"v{tag}"
    url = OPENIDEA_RUNTIME_URL.format(tag=quote(tag, safe=""))
    return parse_runtime_api(fetch_text(url)), f"OpenIDEA tag {tag}"


def run(args: argparse.Namespace) -> int:
    api, source = resolve_api_version(args)
    index = load_index(args.index_file, args.index_url)
    lines, rows, final_newline = parse_manifest(args.manifest)
    out_lines, changes = resolve_manifest(lines, rows, index, args.index_url, api, package_sha256)

    print(f"Target {source}: plugin API {api.major}.{api.minor}.{api.patch}")
    print(f"Resolved {len(rows)} curated plugins, {len(changes)} change(s)")
    for old, new in changes:
        print(f"  {new.plugin_id}: {old.version} -> {new.version} (engine {new.engine})")
    if not changes:
        print("Plugin lockfile is already up to date.")
        return 0
    if not args.write:
        print("Dry run: pass --write to update the lockfile.")
        return 0
    write_manifest(args.manifest, out_lines, final_newline)
    print(f"Updated {args.manifest}")
    return 0


def self_test() -> int:
    assert SemVer.parse("1.2.1") > SemVer.parse("1.1.6")
    assert SemVer.parse("0.7.43") > SemVer.parse("0.7.42")
    assert SemVer.parse("1.2.3") < SemVer.parse("1.10.0")
    assert SemVer.parse("1.2.3-beta.1") < SemVer.parse("1.2.3")
    assert SemVer.parse("1.2.3-beta.2") < SemVer.parse("1.2.3-beta.10")

    api = SemVer.parse_api("1.27")
    assert engine_compatible("^1.26", api)
    assert engine_compatible("^1.19, ^1.21", api)
    assert engine_compatible("^1.26, ^1.27", api)
    assert engine_compatible("^1.0", api)
    assert not engine_compatible("^1.28", api)
    assert not engine_compatible("^1.27, ^1.28", api)
    assert not engine_compatible("^2.0", api)
    assert not engine_compatible(">=1.0", api)
    assert parse_runtime_api('pub const API_VERSION: &str = "1.27";') == api

    digest_ok = "a" * 64
    digest_new = "b" * 64
    index = {
        "format": 1,
        "plugins": [
            {"id": "p.one", "version": "1.0.0", "engine": "^1.20", "download": "p.one-1.0.0.oiplugin"},
            {"id": "p.one", "version": "1.2.1", "engine": "^1.26", "download": "p.one-1.2.1.oiplugin"},
            {"id": "p.one", "version": "1.3.0", "engine": "^1.28", "download": "p.one-1.3.0.oiplugin"},
            {"id": "p.one", "version": "1.4.0-beta.1", "engine": "^1.26", "download": "p.one-1.4.0-beta.1.oiplugin"},
            {"id": "p.one", "version": "1.5.0", "engine": "^1.26", "download": "p.one-1.5.0.oiplugin"},
            {"id": "p.two", "version": "2.0.0", "engine": "^1.26", "download": "p.two-2.0.0.oiplugin"},
        ],
        "revoked": [{"id": "p.one", "versions": ["1.5.0"], "reason": "broken"}],
    }
    chosen = resolve_choice("p.one", index, "https://example.test/index/index.json", api)
    assert chosen.version == "1.2.1", chosen
    assert chosen.url == "https://example.test/index/p.one-1.2.1.oiplugin", chosen.url
    chosen_two = resolve_choice("p.two", index, "https://example.test/index/index.json", api)
    assert chosen_two.version == "2.0.0"

    lines = ["# header", "p.one\t1.0.0\t" + digest_ok + "\told-url"]
    rows = [ManifestRow("p.one", "1.0.0", digest_ok, "old-url")]
    out, changes = resolve_manifest(
        lines, rows, index, "https://example.test/index/index.json", api, lambda choice, api_: digest_new
    )
    assert len(changes) == 1 and changes[0][1].version == "1.2.1"
    assert out[1].startswith("p.one\t1.2.1\t"), out
    assert out[1].split("\t")[2] == digest_new

    # Unchanged versions keep the exact pinned line (and never download).
    calls: list[str] = []
    out_same, no_changes = resolve_manifest(
        ["p.one\t1.2.1\t" + digest_ok + "\told-url"],
        [ManifestRow("p.one", "1.2.1", digest_ok, "old-url")],
        index,
        "https://example.test/index/index.json",
        api,
        lambda choice, api_: calls.append(choice.version) or digest_new,
    )
    assert no_changes == [] and calls == [] and out_same == ["p.one\t1.2.1\t" + digest_ok + "\told-url"]

    print("resolve-plugins.py self-test passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--api-version", help="target OpenIDEA plugin API version, e.g. 1.27")
    parser.add_argument("--runtime-file", type=Path, help="local OpenIDEA crates/ide-plugin/src/runtime.rs")
    parser.add_argument("--openidea-tag", help="OpenIDEA release tag whose runtime.rs supplies API_VERSION")
    parser.add_argument("--index-url", default=DEFAULT_INDEX_URL, help="plugin index URL")
    parser.add_argument("--index-file", type=Path, help="local plugin index.json (instead of downloading)")
    parser.add_argument("--write", action="store_true", help="update the manifest in place")
    parser.add_argument("--self-test", action="store_true", help="run built-in tests and exit")
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            return self_test()
        return run(args)
    except ResolveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
