#!/usr/bin/env python3
"""Lower GoNavi frontend JS for Kylin V10 WebKitGTK 4.0 (JSC 2.38).

Upstream builds the Vite bundle with esbuild target `chrome109` (Windows 7
WebView2 compatibility), which leaves two JavaScriptCore 2.38 parse-time
blockers in the emitted chunks:

  * ES2022 class static initialization blocks (`static { ... }`)
  * RegExp lookbehind assertions (`(?<=...)` / `(?<!...)`) in regex literals
    and runtime `new RegExp("...")` strings

A single unsupported construct is a SyntaxError that prevents the chunk from
executing (blank window or broken editor/diagram panels). This script:

  1. Runs esbuild with `--target=safari15.4` over every JS chunk containing a
     class static block (lowers it; ESM imports/exports are preserved).
  2. Rewrites the known runtime lookbehind patterns to lookbehind-free
     equivalents (Monaco color tokenizer, PascalCase word boundary,
     markdown autolink email, validator IP boundary).
  3. Fails closed if any parse-time blocker remains. Mermaid's guarded
     `new RegExp("(?<=1)(?<!1)")` feature probe and its fallback string are
     allow-listed because they sit in strings and are wrapped in try/catch /
     feature selection.

Usage:
  python3 apps/gonavi/scripts/patch-web-assets.py --self-test
  python3 apps/gonavi/scripts/patch-web-assets.py --check frontend/dist
  python3 apps/gonavi/scripts/patch-web-assets.py \
      --esbuild frontend/node_modules/.bin/esbuild frontend/dist
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

STATIC_BLOCK_RE = re.compile(r"\bstatic\s*\{")

# (old, new, label) exact substrings of the minified Vite output.
# The JS source strings use doubled backslashes because esbuild emits the
# patterns inside JS string/template literals.
LOOKBEHIND_REPLACEMENTS: list[tuple[str, str, str]] = [
    (
        "(?<=['\"\\\\s])",
        "(?:['\"\\\\s])",
        "Monaco color tokenizer lookbehind",
    ),
    (
        'new si("(?<=\\\\.)","gm")',
        'new si("(?:\\\\.)","gm")',
        "Monaco PascalCase word-boundary lookbehind",
    ),
    (
        'new RegExp("(?<=^|\\\\s|\\\\p{P}|\\\\p{S})',
        'new RegExp("(?:^|\\\\s|\\\\p{P}|\\\\p{S})',
        "markdown email lookbehind",
    ),
]

# The IP-boundary helper minifies its local flag variable differently across
# chunks (e.g. `T` vs `v`), so match it with a regex instead of a literal.
IP_BOUNDARY_RE = re.compile(
    r'return ([A-Za-z_$][\w$]*)&&\1\.includeBoundaries\?"'
    r'\(\?:\(\?<=\\\\s\|\^\)\(\?="\.concat\(e,"\)\|\(\?<="\)\.concat\(e,"\)\(\?=\\\\s\|\$\)\)"'
    r'\):""'
)


def _rewrite_ip_boundary(match: re.Match[str]) -> str:
    var = match.group(1)
    return f'return {var}&&{var}.includeBoundaries?"(?:^|\\\\s|(?=\\\\s|$))":""'


# Strings in mermaid.core that intentionally probe or select lookbehind
# support at runtime; they are not parse-time regex literals.
ALLOWED_LOOKBEHIND_STRINGS = (
    'new RegExp("(?<=1)(?<!1)")',
    '"(?<!`)()"',
)


class PatchError(RuntimeError):
    pass


def _js_files(dist: Path) -> list[Path]:
    if not dist.is_dir():
        raise PatchError(f"dist directory not found: {dist}")
    files = sorted(p for p in dist.rglob("*.js") if p.is_file())
    if not files:
        raise PatchError(f"no JavaScript files found under {dist}")
    return files


def _locate_esbuild(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("ESBUILD_BIN")
    if env:
        candidates.append(Path(env))
    candidates.append(Path("frontend/node_modules/.bin/esbuild"))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise PatchError(
        "esbuild not found; pass --esbuild <path> or set ESBUILD_BIN "
        "(expected frontend/node_modules/.bin/esbuild after npm install)"
    )


def _transform_static_blocks(path: Path, esbuild: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if not STATIC_BLOCK_RE.search(text):
        return False
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".wk40.tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        result = subprocess.run(
            [
                str(esbuild),
                str(path),
                "--format=esm",
                "--target=safari15.4",
                "--minify",
                "--log-level=error",
                f"--outfile={tmp}",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise PatchError(f"esbuild failed for {path.name}: {detail}")
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise PatchError(f"esbuild produced no output for {path.name}")
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return True


def _apply_lookbehind_replacements(files: list[Path]) -> int:
    replaced = 0
    for path in files:
        text = path.read_text(encoding="utf-8")
        original = text
        for old, new, _label in LOOKBEHIND_REPLACEMENTS:
            count = text.count(old)
            if count:
                text = text.replace(old, new)
                replaced += count
        text, count = IP_BOUNDARY_RE.subn(_rewrite_ip_boundary, text)
        replaced += count
        if text != original:
            path.write_text(text, encoding="utf-8")
    return replaced


def _residual_issues(text: str, filename: str) -> list[str]:
    issues: list[str] = []
    if STATIC_BLOCK_RE.search(text):
        issue = f"{filename}: class static initialization block remains"
        issues.append(issue)

    masked = text
    for allowed in ALLOWED_LOOKBEHIND_STRINGS:
        masked = masked.replace(allowed, "")
    for needle in ("(?<=", "(?<!"):
        pos = masked.find(needle)
        if pos != -1:
            snippet = masked[max(0, pos - 60) : pos + 100].replace("\n", " ")
            issues.append(f"{filename}: lookbehind {needle} remains near: {snippet}")
    return issues


def _verify(files: list[Path]) -> list[str]:
    issues: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        issues.extend(_residual_issues(text, path.name))
    return issues


def _report_color_mix(files: list[Path]) -> None:
    affected: list[tuple[str, int]] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        count = text.count("color-mix(")
        if count:
            affected.append((path.name, count))
    if affected:
        total = sum(count for _, count in affected)
        names = ", ".join(f"{name} x{count}" for name, count in affected[:6])
        print(
            f"[WARN] inline JS color-mix() remains in {len(affected)} file(s) "
            f"(total {total}; CSS colors may degrade on WebKitGTK 2.38): {names}"
        )


def _patch(dist: Path, esbuild_arg: str | None) -> int:
    files = _js_files(dist)
    esbuild = _locate_esbuild(esbuild_arg)

    transformed = 0
    for path in files:
        if _transform_static_blocks(path, esbuild):
            transformed += 1

    replacements = _apply_lookbehind_replacements(files)
    issues = _verify(files)
    if issues:
        raise PatchError(
            "WebKitGTK 2.38 compatibility check failed after patching:\n  - "
            + "\n  - ".join(issues[:20])
        )
    _report_color_mix(files)
    print(
        f"patched {dist}: esbuild-lowered {transformed} file(s), "
        f"rewrote {replacements} lookbehind construct(s); "
        f"verified {len(files)} JS file(s)"
    )
    return 0


def _check(dist: Path) -> int:
    files = _js_files(dist)
    issues = _verify(files)
    if issues:
        for issue in issues[:20]:
            print(f"[FAIL] {issue}", file=sys.stderr)
        return 1
    _report_color_mix(files)
    print(f"WebKitGTK 2.38 compatibility check passed for {len(files)} JS file(s)")
    return 0


def _self_test() -> int:
    sample = (
        "class A{static{this.x=1}}"
        "let r=new RegExp('(?<=a)(?<!b)');"
        "const p=new si(\"(?<=\\\\.)\",\"gm\");"
        "const e=new RegExp(\"(?<=^|\\\\s|\\\\p{P}|\\\\p{S})(x)\",\"gu\");"
        "const t=function(T){return T&&T.includeBoundaries?\"(?:(?<=\\\\s|^)(?=\".concat(e,\" )\"):\"\"};"
    )
    # Residual detector catches unsupported syntax and tolerates mermaid probes.
    if not _residual_issues(sample, "sample.js"):
        print("self-test failed: expected residual blocker detection", file=sys.stderr)
        return 1
    allowed = 'const probe=new RegExp("(?<=1)(?<!1)");const fb="(?<!`)()";'
    if _residual_issues(allowed, "mermaid.js"):
        print("self-test failed: mermaid allow-list rejected", file=sys.stderr)
        return 1
    clean = "class A{static x=1}let r=new RegExp('(?<!a)');"
    if not _residual_issues(clean, "clean.js"):
        print("self-test failed: lookbehind not reported", file=sys.stderr)
        return 1
    ip_old = (
        'return v&&v.includeBoundaries?"(?:(?<=\\\\s|^)(?=".concat(e,")|'
        '(?<=").concat(e,")(?=\\\\s|$))"):""'
    )
    ip_fixed, ip_count = IP_BOUNDARY_RE.subn(_rewrite_ip_boundary, ip_old)
    if ip_count != 1 or _residual_issues(ip_fixed, "ip.js"):
        print("self-test failed: IP boundary lookbehind rewrite", file=sys.stderr)
        return 1
    print("self-test passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", nargs="?", type=Path, help="frontend dist directory")
    parser.add_argument("--esbuild", help="path to esbuild executable")
    parser.add_argument("--check", action="store_true", help="verify only, do not patch")
    parser.add_argument("--self-test", action="store_true", help="run built-in checks")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()
    if args.dist is None:
        parser.error("dist directory is required unless --self-test is used")
    try:
        if args.check:
            return _check(args.dist)
        return _patch(args.dist, args.esbuild)
    except PatchError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
