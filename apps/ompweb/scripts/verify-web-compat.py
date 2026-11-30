#!/usr/bin/env python3
"""Verify ompweb frontend compatibility with Kylin V10 WebKitGTK 2.38.6 (JSC 2.38).

Checks:
1. JS parse-time blockers (outside comments/strings/templates):
   - RegExp literal lookbehind assertions: (?<=...) or (?<!...)
   - ES2022 class static initialization blocks: `static { ... }`
2. Unguarded runtime `new RegExp(...)` lookbehinds:
   - Fails if a `new RegExp` containing `(?<=` or `(?<!` is NOT inside a `try { ... } catch` block.
3. CSS modern color / media-range constructs:
   - Reports @supports-guarded vs unguarded `color-mix()`, `oklch()`, and `@media` range ops.
   - Exits non-zero under `--strict-css` if any unguarded construct remains.

Usage:
  python3 apps/ompweb/scripts/verify-web-compat.py --self-test
  python3 apps/ompweb/scripts/verify-web-compat.py --dir /path/to/dist --strict-css
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys

CSS_COLOR_MIX_FN_RE = re.compile(r"(?<![a-z0-9_-])color-mix\(", re.IGNORECASE)
CSS_OKLCH_FN_RE = re.compile(r"(?<![a-z0-9_-])oklch\(", re.IGNORECASE)
MEDIA_RANGE_OP_RE = re.compile(r"<=|>=|[<>]")
LOOKBEHIND_TOKEN_RE = re.compile(r"\(\?<[=!]")

REGEX_AFTER_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "yield",
        "await",
        "in",
        "instanceof",
        "of",
        "new",
        "else",
        "do",
    }
)
CONTROL_PAREN_KEYWORDS = frozenset({"if", "while", "for", "with"})


@dataclass
class JSBlocker:
    file: str
    line: int
    kind: str
    snippet: str


@dataclass
class CSSStats:
    file: str
    guarded_color_mix: int = 0
    guarded_oklch: int = 0
    unguarded_color_mix: int = 0
    unguarded_oklch: int = 0
    unguarded_media_range: int = 0

    @property
    def unguarded_total(self) -> int:
        return self.unguarded_color_mix + self.unguarded_oklch + self.unguarded_media_range

    @property
    def guarded_total(self) -> int:
        return self.guarded_color_mix + self.guarded_oklch


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch in ("_", "$")


def _is_ident_part(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "$")


def _line_snippet(text: str, pos: int, max_len: int = 90) -> str:
    start = max(0, pos - 24)
    end = min(len(text), pos + max_len)
    return text[start:end].replace("\n", " ").replace("\r", "").strip()


def _find_unescaped_lookbehind(pattern: str) -> str | None:
    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if pattern.startswith("(?<=", i):
            return "(?<="
        if pattern.startswith("(?<!", i):
            return "(?<!"
        i += 1
    return None


def _scan_regex_literal(text: str, slash_idx: int) -> tuple[int, str] | None:
    n = len(text)
    j = slash_idx + 1
    in_class = False
    while j < n:
        ch = text[j]
        if ch in ("\n", "\r"):
            return None
        if ch == "\\":
            if j + 1 >= n or text[j + 1] in ("\n", "\r"):
                return None
            j += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            j += 1
            continue
        if ch == "[":
            in_class = True
            j += 1
            continue
        if ch == "/":
            pattern = text[slash_idx + 1 : j]
            j += 1
            while j < n and (text[j].isalpha() or text[j] in ("_", "$")):
                j += 1
            return j, pattern
        j += 1
    return None


def _is_inside_try_block(text: str, pos: int, brace_try_stack: list[bool]) -> bool:
    return any(brace_try_stack)


def scan_js(text: str, filename: str = "<memory>") -> list[JSBlocker]:
    """Scan JS for JSC 2.38 parse-time blockers and unguarded runtime new RegExp lookbehinds."""
    blockers: list[JSBlocker] = []
    n = len(text)
    i = 0
    line = 1

    in_template_text = False
    brace_stack: list[tuple[str, bool]] = []  # (kind: "brace"|"template_expr", is_try_body)
    paren_stack: list[str] = []

    can_start_regex = True
    prev_was_dot = False
    pending_static = False
    pending_static_line = 1
    pending_static_pos = 0
    pending_try = False
    pending_new_regexp = False
    saw_control_for_paren: str | None = None

    while i < n:
        ch = text[i]

        if in_template_text:
            if ch == "\n":
                line += 1
                i += 1
                continue
            if ch == "\\":
                if i + 1 < n and text[i + 1] == "\n":
                    line += 1
                i += 2
                continue
            if ch == "`":
                in_template_text = False
                can_start_regex = False
                prev_was_dot = False
                pending_static = False
                pending_try = False
                saw_control_for_paren = None
                i += 1
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                brace_stack.append(("template_expr", False))
                in_template_text = False
                can_start_regex = True
                prev_was_dot = False
                pending_static = False
                pending_try = False
                saw_control_for_paren = None
                i += 2
                continue
            i += 1
            continue

        if ch in (" ", "\t", "\r", "\f", "\v"):
            i += 1
            continue
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                line += text.count("\n", i)
                break
            line += text.count("\n", i, end + 2)
            i = end + 2
            continue

        if ch in ("'", '"'):
            quote = ch
            pending_static = False
            pending_try = False
            saw_control_for_paren = None
            prev_was_dot = False
            start_s = i
            i += 1
            while i < n:
                sc = text[i]
                if sc == "\n":
                    line += 1
                    i += 1
                    break
                if sc == "\\":
                    if i + 1 < n and text[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if sc == quote:
                    i += 1
                    break
                i += 1
            if pending_new_regexp:
                lit = text[start_s:i]
                if LOOKBEHIND_TOKEN_RE.search(lit) and not any(t for _, t in brace_stack):
                    blockers.append(
                        JSBlocker(filename, line, "unguarded_new_regexp_lookbehind", _line_snippet(text, start_s))
                    )
                pending_new_regexp = False
            can_start_regex = False
            continue

        if ch == "`":
            pending_static = False
            pending_try = False
            saw_control_for_paren = None
            prev_was_dot = False
            if pending_new_regexp:
                # Inspect raw template chunk up to closing backtick for lookbehind.
                j = i + 1
                in_expr = 0
                while j < n:
                    if text[j] == "\\":
                        j += 2
                        continue
                    if text[j] == "$" and j + 1 < n and text[j + 1] == "{":
                        in_expr += 1
                        j += 2
                        continue
                    if in_expr > 0 and text[j] == "}":
                        in_expr -= 1
                        j += 1
                        continue
                    if in_expr == 0 and text[j] == "`":
                        j += 1
                        break
                    j += 1
                tmpl = text[i:j]
                if LOOKBEHIND_TOKEN_RE.search(tmpl) and not any(t for _, t in brace_stack):
                    blockers.append(
                        JSBlocker(filename, line, "unguarded_new_regexp_lookbehind", _line_snippet(text, i))
                    )
                pending_new_regexp = False
            in_template_text = True
            i += 1
            continue

        if ch == "/":
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            saw_control_for_paren = None
            prev_was_dot = False
            if can_start_regex:
                res = _scan_regex_literal(text, i)
                if res is not None:
                    end_idx, pattern = res
                    lb = _find_unescaped_lookbehind(pattern)
                    if lb is not None:
                        blockers.append(JSBlocker(filename, line, f"regex_lookbehind({lb})", _line_snippet(text, i)))
                    can_start_regex = False
                    i = end_idx
                    continue
            i += 2 if i + 1 < n and text[i + 1] == "=" else 1
            can_start_regex = True
            continue

        if _is_ident_start(ch):
            start = i
            i += 1
            while i < n and _is_ident_part(text[i]):
                i += 1
            ident = text[start:i]

            if prev_was_dot:
                prev_was_dot = False
                pending_static = False
                pending_try = False
                pending_new_regexp = False
                saw_control_for_paren = None
                can_start_regex = False
                continue

            if ident == "static":
                pending_static = True
                pending_static_line = line
                pending_static_pos = start
                pending_try = False
                pending_new_regexp = False
                saw_control_for_paren = None
                can_start_regex = False
                continue

            if ident == "try":
                pending_try = True
                pending_static = False
                pending_new_regexp = False
                saw_control_for_paren = None
                can_start_regex = False
                continue

            if ident == "RegExp" and text[i : i + 1] == "(":
                pending_new_regexp = True
            elif ident != "new":
                pending_new_regexp = False

            pending_static = False
            pending_try = False
            if ident in CONTROL_PAREN_KEYWORDS:
                saw_control_for_paren = ident
                can_start_regex = True
            elif ident == "await" and saw_control_for_paren == "for":
                can_start_regex = True
            elif ident in REGEX_AFTER_KEYWORDS:
                saw_control_for_paren = None
                can_start_regex = True
            else:
                saw_control_for_paren = None
                can_start_regex = False
            continue

        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            prev_was_dot = False
            saw_control_for_paren = None
            can_start_regex = False
            i += 1
            while i < n and (text[i].isalnum() or text[i] in ("_", ".")):
                if text[i] in ("e", "E") and i + 1 < n and text[i + 1] in ("+", "-"):
                    i += 2
                    continue
                i += 1
            continue

        if ch == "{":
            if pending_static:
                blockers.append(
                    JSBlocker(filename, pending_static_line, "class_static_block", _line_snippet(text, pending_static_pos))
                )
            brace_stack.append(("brace", pending_try))
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            prev_was_dot = False
            saw_control_for_paren = None
            can_start_regex = True
            i += 1
            continue

        if ch == "}":
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            prev_was_dot = False
            saw_control_for_paren = None
            if brace_stack:
                kind, _ = brace_stack.pop()
                if kind == "template_expr":
                    in_template_text = True
                    can_start_regex = False
                    i += 1
                    continue
            can_start_regex = True
            i += 1
            continue

        if ch == "(":
            pending_static = False
            pending_try = False
            prev_was_dot = False
            paren_stack.append("cond" if saw_control_for_paren else "expr")
            saw_control_for_paren = None
            can_start_regex = True
            i += 1
            continue

        if ch == ")":
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            prev_was_dot = False
            saw_control_for_paren = None
            top_p = paren_stack.pop() if paren_stack else "expr"
            can_start_regex = top_p == "cond"
            i += 1
            continue

        if ch == ".":
            pending_static = False
            pending_try = False
            pending_new_regexp = False
            saw_control_for_paren = None
            if text.startswith("...", i):
                prev_was_dot = False
                can_start_regex = True
                i += 3
            else:
                prev_was_dot = True
                can_start_regex = False
                i += 1
            continue

        pending_static = False
        pending_try = False
        pending_new_regexp = False
        prev_was_dot = False
        saw_control_for_paren = None

        if ch in ("[", ",", ";", ":", "?", "~", "!"):
            can_start_regex = True
            i += 1
            continue
        if ch in ("]", "#"):
            can_start_regex = False
            i += 1
            continue
        if ch in ("+", "-") and i + 1 < n and text[i + 1] == ch:
            i += 2
            continue
        if ch in ("=", "&", "|", "^", "<", ">", "*", "%", "+", "-"):
            can_start_regex = True
            i += 1
            continue
        can_start_regex = False
        i += 1

    return blockers


def scan_css(text: str, filename: str = "<memory>") -> CSSStats:
    stats = CSSStats(file=filename)
    n = len(text)
    i = 0
    supports_stack: list[tuple[bool, bool]] = []
    at_prelude_buf: list[str] = []
    in_at_prelude = False
    pending_at_name = ""
    pending_supports_caps: tuple[bool, bool] | None = None
    in_media_prelude = False
    media_paren_depth = 0
    block_stack: list[str] = []

    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue

        if in_at_prelude:
            if ch == "{":
                prelude = "".join(at_prelude_buf).strip()
                in_at_prelude = False
                at_prelude_buf.clear()
                if pending_at_name == "supports":
                    low_p = prelude.lower()
                    is_not = low_p.startswith("not")
                    cm_cond = not is_not and bool(CSS_COLOR_MIX_FN_RE.search(low_p))
                    ok_cond = not is_not and bool(CSS_OKLCH_FN_RE.search(low_p))
                    pending_supports_caps = (cm_cond, ok_cond or cm_cond)
                    block_stack.append("supports")
                    supports_stack.append(pending_supports_caps)
                    pending_supports_caps = None
                else:
                    if pending_at_name == "media" and MEDIA_RANGE_OP_RE.search(prelude):
                        stats.unguarded_media_range += 1
                    block_stack.append("at")
                in_media_prelude = False
                i += 1
                continue
            if ch == ";":
                in_at_prelude = False
                at_prelude_buf.clear()
                in_media_prelude = False
                i += 1
                continue
            if pending_at_name == "media":
                if ch == "(":
                    media_paren_depth += 1
                elif ch == ")" and media_paren_depth > 0:
                    media_paren_depth -= 1
            at_prelude_buf.append(ch)
            i += 1
            continue

        if ch == "@":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in ("-", "_")):
                j += 1
            pending_at_name = text[i + 1 : j].lower()
            in_at_prelude = True
            at_prelude_buf.clear()
            in_media_prelude = pending_at_name == "media"
            media_paren_depth = 0
            i = j
            continue

        if ch == "{":
            block_stack.append("rule")
            i += 1
            continue
        if ch == "}":
            if block_stack:
                kind = block_stack.pop()
                if kind == "supports" and supports_stack:
                    supports_stack.pop()
            i += 1
            continue

        if text.startswith("color-mix(", i):
            guarded_cm = any(cm for cm, _ in supports_stack)
            if guarded_cm:
                stats.guarded_color_mix += 1
            else:
                stats.unguarded_color_mix += 1
            i += len("color-mix(")
            continue

        if text.startswith("oklch(", i):
            guarded_ok = any(ok for _, ok in supports_stack)
            if guarded_ok:
                stats.guarded_oklch += 1
            else:
                stats.unguarded_oklch += 1
            i += len("oklch(")
            continue

        i += 1

    return stats


def verify_dir(dist_dir: Path, strict_css: bool) -> int:
    js_files = sorted(dist_dir.rglob("*.js"))
    css_files = sorted(dist_dir.rglob("*.css"))
    if not js_files or not css_files:
        print(f"No JS/CSS files found under {dist_dir}", file=sys.stderr)
        return 1

    all_js_blockers: list[JSBlocker] = []
    for f in js_files:
        rel = str(f.relative_to(dist_dir))
        all_js_blockers.extend(scan_js(f.read_text(encoding="utf-8", errors="replace"), rel))

    all_css_stats = [
        scan_css(f.read_text(encoding="utf-8", errors="replace"), str(f.relative_to(dist_dir)))
        for f in css_files
    ]
    unguarded_total = sum(s.unguarded_total for s in all_css_stats)
    guarded_total = sum(s.guarded_total for s in all_css_stats)

    print(f"Scanned {len(js_files)} JS files and {len(css_files)} CSS files")
    print(f"JS compat blockers (JSC 2.38): {len(all_js_blockers)}")
    for b in all_js_blockers[:30]:
        print(f"  [FAIL] {b.file}:{b.line} {b.kind} :: {b.snippet}")

    print(f"CSS compat: guarded={guarded_total}, unguarded={unguarded_total}")
    for s in all_css_stats:
        if s.unguarded_total > 0:
            print(
                f"  [{'FAIL' if strict_css else 'WARN'}] {s.file}: "
                f"color-mix={s.unguarded_color_mix}, oklch={s.unguarded_oklch}, media-range={s.unguarded_media_range}"
            )

    if all_js_blockers:
        return 1
    if strict_css and unguarded_total > 0:
        return 1
    return 0


def run_self_test() -> None:
    assert scan_js('const r = /(?<=a)b/;', "t.js")[0].kind == "regex_lookbehind((?<=)"
    assert scan_js('class A { static { this.x = 1; } }', "t.js")[0].kind == "class_static_block"
    assert scan_js('var r = new RegExp(`(?<!x)y`, "g");', "t.js")[0].kind == "unguarded_new_regexp_lookbehind"
    assert scan_js('let r; try { r = new RegExp("(?<=a)b"); } catch {}', "t.js") == []
    assert scan_js('const s = "try { (?<=a) }"; const ok = 10 / 2;', "t.js") == []

    css_ok = scan_css(".a{color:#fff}@supports (color: color-mix(in srgb, red, blue)){.a{color:color-mix(in srgb,red,blue)}}", "t.css")
    assert css_ok.unguarded_total == 0 and css_ok.guarded_color_mix == 1

    css_bad = scan_css("@media (width >= 48rem){.a{color:color-mix(in srgb,red,blue)}}", "t.css")
    assert css_bad.unguarded_color_mix == 1 and css_bad.unguarded_media_range == 1

    print("verify-web-compat self-test PASSED")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify ompweb WebKitGTK 2.38 compatibility")
    parser.add_argument("--dir", help="Path to ompweb dist/ directory")
    parser.add_argument("--strict-css", action="store_true", help="Fail if unguarded CSS remains")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self tests")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return 0
    if not args.dir:
        parser.error("--dir is required unless --self-test is specified")
    return verify_dir(Path(args.dir), args.strict_css)


if __name__ == "__main__":
    raise SystemExit(main())
