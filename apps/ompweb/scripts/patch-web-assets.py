#!/usr/bin/env python3
"""Patch ompweb dist/ JS and CSS assets for Kylin V10 WebKitGTK 4.0 (2.38.6 / JSC 2.38).

Transformations:
1. JS class static initialization blocks (`static { ... }`) across all dist/**/*.js:
   rewritten deterministically into ES2020 static class fields using lexical JS scanning.
2. JS unguarded RegExp lookbehinds (`(?<=` / `(?<!`) in main bundle `dist/assets/index-*.js`:
   matched structurally (independent of minified identifier names) and rewritten to
   index/callback guards (Fail-Closed if an expected site is missing or unguarded).
3. CSS unguarded `color-mix()`, `oklch()`, and `@media` range operators:
   extracts per-theme `--omp-compat-<token>-rgb` variables (including `var(--tok)`
   aliases like `--shell-accent`), lowers declarations to WebKitGTK 2.38-compatible
   sRGB / `rgba()` / `var()` values, and preserves originals under `@supports`.

Usage:
  python3 apps/ompweb/scripts/patch-web-assets.py --self-test
  python3 apps/ompweb/scripts/patch-web-assets.py /path/to/dist
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import re
import sys
import tempfile

# ---------------------------------------------------------------------------
# Shared lexical / brace helpers
# ---------------------------------------------------------------------------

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


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch in ("_", "$")


def _is_ident_part(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "$")


def _scan_regex_literal(text: str, slash_idx: int) -> int | None:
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
            j += 1
            while j < n and (text[j].isalpha() or text[j] in ("_", "$")):
                j += 1
            return j
        j += 1
    return None


def _find_js_matching_brace(text: str, open_brace_idx: int) -> int:
    """Find the closing '}' matching open_brace_idx while skipping strings/templates/comments/regex."""
    n = len(text)
    i = open_brace_idx + 1
    depth = 1
    in_template_text = False
    brace_stack: list[str] = []
    paren_stack: list[str] = []
    can_start_regex = True
    prev_was_dot = False
    saw_control_for_paren: str | None = None

    while i < n:
        ch = text[i]
        if in_template_text:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template_text = False
                can_start_regex = False
                prev_was_dot = False
                saw_control_for_paren = None
                i += 1
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                brace_stack.append("template_expr")
                in_template_text = False
                can_start_regex = True
                prev_was_dot = False
                saw_control_for_paren = None
                i += 2
                continue
            i += 1
            continue

        if ch in (" ", "\t", "\r", "\n", "\f", "\v"):
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            prev_was_dot = False
            saw_control_for_paren = None
            i += 1
            while i < n:
                sc = text[i]
                if sc == "\n":
                    i += 1
                    break
                if sc == "\\":
                    i += 2
                    continue
                if sc == q:
                    i += 1
                    break
                i += 1
            can_start_regex = False
            continue
        if ch == "`":
            prev_was_dot = False
            saw_control_for_paren = None
            in_template_text = True
            i += 1
            continue
        if ch == "/":
            prev_was_dot = False
            saw_control_for_paren = None
            if can_start_regex:
                end_idx = _scan_regex_literal(text, i)
                if end_idx is not None:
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
                saw_control_for_paren = None
                can_start_regex = False
                continue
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
            prev_was_dot = False
            saw_control_for_paren = None
            brace_stack.append("brace")
            depth += 1
            can_start_regex = True
            i += 1
            continue
        if ch == "}":
            prev_was_dot = False
            saw_control_for_paren = None
            if brace_stack:
                top = brace_stack.pop()
                if top == "template_expr":
                    in_template_text = True
                    can_start_regex = False
                    i += 1
                    continue
            depth -= 1
            if depth == 0:
                return i
            can_start_regex = True
            i += 1
            continue
        if ch == "(":
            prev_was_dot = False
            paren_stack.append("cond" if saw_control_for_paren else "expr")
            saw_control_for_paren = None
            can_start_regex = True
            i += 1
            continue
        if ch == ")":
            prev_was_dot = False
            saw_control_for_paren = None
            top_p = paren_stack.pop() if paren_stack else "expr"
            can_start_regex = top_p == "cond"
            i += 1
            continue
        if ch == ".":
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
        prev_was_dot = False
        saw_control_for_paren = None
        if ch in ("[", ",", ";", ":", "?", "~", "!", "=", "&", "|", "^", "<", ">", "*", "%", "+", "-"):
            if ch in ("+", "-") and i + 1 < n and text[i + 1] == ch:
                i += 2
            else:
                can_start_regex = True
                i += 1
        else:
            can_start_regex = False
            i += 1
    return -1


def _has_top_level_semicolon_js(expr: str) -> bool:
    i = 0
    n = len(expr)
    depth = 0
    while i < n:
        ch = expr[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if expr[i] == "\\":
                    i += 2
                    continue
                if expr[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}") and depth > 0:
            depth -= 1
        elif ch == ";" and depth == 0:
            return True
        i += 1
    return False


def lower_class_static_blocks(text: str) -> tuple[str, int]:
    """Rewrite ES2022 `static { ... }` blocks into ES2020 static class fields."""
    n = len(text)
    i = 0
    out: list[str] = []
    last_emit = 0
    count = 0

    in_template_text = False
    brace_stack: list[str] = []
    paren_stack: list[str] = []
    can_start_regex = True
    prev_was_dot = False
    pending_static = False
    saw_control_for_paren: str | None = None

    while i < n:
        ch = text[i]
        if in_template_text:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template_text = False
                can_start_regex = False
                prev_was_dot = False
                pending_static = False
                saw_control_for_paren = None
                i += 1
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                brace_stack.append("template_expr")
                in_template_text = False
                can_start_regex = True
                prev_was_dot = False
                pending_static = False
                saw_control_for_paren = None
                i += 2
                continue
            i += 1
            continue

        if ch in (" ", "\t", "\r", "\n", "\f", "\v"):
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            i += 1
            while i < n:
                sc = text[i]
                if sc == "\n":
                    i += 1
                    break
                if sc == "\\":
                    i += 2
                    continue
                if sc == q:
                    i += 1
                    break
                i += 1
            can_start_regex = False
            continue
        if ch == "`":
            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            in_template_text = True
            i += 1
            continue
        if ch == "/":
            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            if can_start_regex:
                end_idx = _scan_regex_literal(text, i)
                if end_idx is not None:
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
                saw_control_for_paren = None
                can_start_regex = False
                continue
            if ident == "static":
                pending_static = True
                saw_control_for_paren = None
                can_start_regex = False
                continue
            pending_static = False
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
                close_idx = _find_js_matching_brace(text, i)
                if close_idx == -1:
                    raise ValueError(f"unbalanced class static block at offset {i}")
                body = text[i + 1 : close_idx].strip()
                out.append(text[last_emit : i])
                m_helper = re.fullmatch(r'([A-Za-z_$][\w$]*)\(this,([\'"])([^\'"]*)\2\);?', body)
                m_prop = re.fullmatch(r"this\.([A-Za-z_$][\w$]*)=(.+?);?", body, re.DOTALL)
                if m_helper:
                    replacement = f" __wk40_{count}={m_helper.group(1)}(this,{m_helper.group(2)}{m_helper.group(3)}{m_helper.group(2)});"
                elif m_prop and not _has_top_level_semicolon_js(m_prop.group(2)):
                    replacement = f" {m_prop.group(1)}={m_prop.group(2)};"
                elif body == "":
                    replacement = f" __wk40_{count}=void 0;"
                else:
                    replacement = f" __wk40_{count}=(function(){{{body}}}).call(this);"
                out.append(replacement)
                count += 1
                pending_static = False
                prev_was_dot = False
                saw_control_for_paren = None
                can_start_regex = True
                i = close_idx + 1
                last_emit = i
                continue

            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            brace_stack.append("brace")
            can_start_regex = True
            i += 1
            continue
        if ch == "}":
            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            if brace_stack:
                top = brace_stack.pop()
                if top == "template_expr":
                    in_template_text = True
                    can_start_regex = False
                    i += 1
                    continue
            can_start_regex = True
            i += 1
            continue
        if ch == "(":
            pending_static = False
            prev_was_dot = False
            paren_stack.append("cond" if saw_control_for_paren else "expr")
            saw_control_for_paren = None
            can_start_regex = True
            i += 1
            continue
        if ch == ")":
            pending_static = False
            prev_was_dot = False
            saw_control_for_paren = None
            top_p = paren_stack.pop() if paren_stack else "expr"
            can_start_regex = top_p == "cond"
            i += 1
            continue
        if ch == ".":
            pending_static = False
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
        prev_was_dot = False
        saw_control_for_paren = None
        if ch in ("[", ",", ";", ":", "?", "~", "!", "=", "&", "|", "^", "<", ">", "*", "%", "+", "-"):
            if ch in ("+", "-") and i + 1 < n and text[i + 1] == ch:
                i += 2
            else:
                can_start_regex = True
                i += 1
        else:
            can_start_regex = False
            i += 1

    if count == 0:
        return text, 0
    out.append(text[last_emit:])
    return "".join(out), count


# ---------------------------------------------------------------------------
# Main bundle regex lookbehind lowering (Fail-Closed, structural patterns)
# ---------------------------------------------------------------------------

RE_AGENT_LINK_DEF = re.compile(
    r"([A-Za-z_$][\w$]*)=new RegExp\(`"
    + re.escape(r"(?<![\\w/])")
    + r"\$\{([A-Za-z_$][\w$]*)\}`,\"g\"\)"
)
RE_ISSUE_LINK = re.compile(
    r"([A-Za-z_$][\w$]*)="
    + re.escape(r"/(?<![\w./#&-])(?:([A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9._-]+))?#([1-9]\d{0,9})(?![\w-])/g;")
    + r"function ([A-Za-z_$][\w$]*)\(\{repo:([A-Za-z_$][\w$]*)\}=\{\}\)\{"
    + r"return\(([A-Za-z_$][\w$]*)\)=>\{([A-Za-z_$][\w$]*)\(\4,\[\1,\(([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*)\)=>\{let ([A-Za-z_$][\w$]*)=\7\?\?\3;"
)
RE_GFM_EMAIL = re.compile(
    re.escape(r"[/(?<=^|\s|\p{P}|\p{S})([-.\w+]+)@([-\w]+(?:\.[-\w]+)+)/gu,")
    + r"([A-Za-z_$][\w$]*)\]"
)
RE_INLINE_LATEX = re.compile(
    re.escape(r".replace(/(?<!\\)\\\(([^`\r\n$]+?)(?<!\\)\\\)/g,")
    + r"\(([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*)\)=>\2\.trim\(\)\?`\$\$\$\{\2\}\$\$`:\1\)"
)


def patch_main_bundle_lookbehinds(text: str) -> tuple[str, int]:
    """Patch the 4 known lookbehind sites in ompweb's main JS entry bundle."""
    patched = 0

    # Site A: agent:// link autolink (new RegExp + findAndReplace callback).
    m_agent = RE_AGENT_LINK_DEF.search(text)
    if not m_agent:
        raise ValueError("expected agent:// new RegExp lookbehind site not found in main bundle")
    re_var, uri_var = m_agent.group(1), m_agent.group(2)
    text = text[: m_agent.start()] + f'{re_var}=new RegExp(`${{{uri_var}}}`,\"g\")' + text[m_agent.end() :]
    patched += 1

    agent_cb_pat = re.compile(
        rf"\[{re.escape(re_var)},\(([A-Za-z_$][\w$]*)\)=>\1===([A-Za-z_$][\w$]*)\?!1:\{{type:\"link\",url:\1,children:\[\{{type:\"text\",value:\1\}}\]\}}\]"
    )
    m_agent_cb = agent_cb_pat.search(text)
    if not m_agent_cb:
        raise ValueError("expected agent:// findAndReplace callback site not found in main bundle")
    arg_v, mt_v = m_agent_cb.group(1), m_agent_cb.group(2)
    text = (
        text[: m_agent_cb.start()]
        + f'[{re_var},({arg_v},__m)=>(__m&&__m.index>0&&/[\\w/]/.test(__m.input[__m.index-1]))||{arg_v}==={mt_v}?!1:{{type:"link",url:{arg_v},children:[{{type:"text",value:{arg_v}}}]}}]'
        + text[m_agent_cb.end() :]
    )
    patched += 1

    # Site B: GitHub owner/repo#123 issue autolink literal + callback.
    m_issue = RE_ISSUE_LINK.search(text)
    if not m_issue:
        raise ValueError("expected GitHub issue lookbehind site not found in main bundle")
    v_re, fn_h, p_repo, p_s, fn_nh, p_l, p_c, p_g, p_h = m_issue.groups()
    issue_repl = (
        f"{v_re}=/(?:([A-Za-z0-9][A-Za-z0-9-]*\\/[A-Za-z0-9._-]+))?#([1-9]\\d{{0,9}})(?![\\w-])/g;"
        f"function {fn_h}({{repo:{p_repo}}}={{}}){{"
        f"return({p_s})=>{{{fn_nh}({p_s},[{v_re},({p_l},{p_c},{p_g},__m)=>{{if(__m&&__m.index>0&&/[\\w./#&-]/.test(__m.input[__m.index-1]))return!1;let {p_h}={p_c}??{p_repo};"
    )
    text = text[: m_issue.start()] + issue_repl + text[m_issue.end() :]
    patched += 1

    # Site C: remark-gfm email autolink literal + handler guard.
    m_email = RE_GFM_EMAIL.search(text)
    if not m_email:
        raise ValueError("expected remark-gfm email lookbehind site not found in main bundle")
    email_fn = m_email.group(1)
    text = (
        text[: m_email.start()]
        + rf"[/([-.\w+]+)@([-\w]+(?:\.[-\w]+)+)/gu,{email_fn}]"
        + text[m_email.end() :]
    )
    patched += 1

    email_fn_pat = re.compile(
        rf"function {re.escape(email_fn)}\(([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*),([A-Za-z_$][\w$]*)\)\{{"
    )
    m_email_fn = email_fn_pat.search(text)
    if not m_email_fn:
        raise ValueError(f"expected remark-gfm email callback function {email_fn} not found")
    p_t, p_s, p_l, p_c = m_email_fn.groups()
    text = (
        text[: m_email_fn.end()]
        + f"if({p_c}&&{p_c}.index>0&&!/[\\s\\p{{P}}\\p{{S}}]/u.test({p_c}.input[{p_c}.index-1]))return!1;"
        + text[m_email_fn.end() :]
    )
    patched += 1

    # Site D: inline LaTeX \(...\) conversion.
    m_latex = RE_INLINE_LATEX.search(text)
    if not m_latex:
        raise ValueError("expected inline LaTeX lookbehind site not found in main bundle")
    s_v, l_v = m_latex.group(1), m_latex.group(2)
    latex_repl = (
        f'.replace(/\\\\\\(([^`\\r\\n$]*?[^`\\r\\n$\\\\])\\\\\\)/g,'
        f'({s_v},{l_v},__o,__r)=>(__o>0&&__r[__o-1]==="\\\\")||!{l_v}.trim()?{s_v}:`$$${{{l_v}}}$$`)'
    )
    text = text[: m_latex.start()] + latex_repl + text[m_latex.end() :]
    patched += 1

    return text, patched


# ---------------------------------------------------------------------------
# CSS lowering for WebKitGTK 2.38.6 (Safari 16.0)
# ---------------------------------------------------------------------------

CONTAINER_AT_RULES = frozenset(
    {"media", "supports", "layer", "container", "document", "scope", "starting-style"}
)
KEYFRAME_AT_RULES = frozenset({"keyframes", "-webkit-keyframes", "-moz-keyframes", "-o-keyframes"})

FN_COLOR_MIX_RE = re.compile(r"(?<![a-z0-9_-])color-mix\(", re.IGNORECASE)
FN_OKLCH_RE = re.compile(r"(?<![a-z0-9_-])oklch\(", re.IGNORECASE)
IMPORTANT_RE = re.compile(r"!\s*important\s*$", re.IGNORECASE)
COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

SURFACE_TOKENS = frozenset(
    {
        "--bg",
        "--bg-panel",
        "--bg-hover",
        "--bg-selected",
        "--bg-subtle",
        "--tool-bg",
        "--user-bg",
    }
)

DEFAULT_RGB_FALLBACKS: dict[str, str] = {
    "--omp-compat-bg-rgb": "250, 249, 246",
    "--omp-compat-bg-panel-rgb": "242, 240, 234",
    "--omp-compat-border-rgb": "226, 221, 210",
    "--omp-compat-text-rgb": "43, 40, 35",
    "--omp-compat-text-muted-rgb": "105, 99, 90",
    "--omp-compat-text-dim-rgb": "106, 100, 88",
    "--omp-compat-accent-rgb": "176, 62, 34",
    "--omp-compat-accent-2-rgb": "125, 215, 232",
    "--omp-compat-status-error-rgb": "180, 35, 24",
    "--omp-compat-status-success-rgb": "24, 121, 78",
    "--omp-compat-status-warning-rgb": "138, 90, 0",
    "--omp-compat-status-renamed-rgb": "37, 99, 235",
    "--omp-compat-shell-accent-rgb": "176, 62, 34",
}


def _strip_comments(text: str) -> str:
    return COMMENT_RE.sub("", text)


def _fmt_alpha(a: float) -> str:
    a = max(0.0, min(1.0, a))
    if abs(a) < 1e-6:
        return "0"
    if abs(a - 1.0) < 1e-6:
        return "1"
    return f"{a:.4f}".rstrip("0").rstrip(".")


def _fmt_rgba(r: float, g: float, b: float, a: float) -> str:
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    a = max(0.0, min(1.0, a))
    if a >= 0.999:
        return f"#{ri:02x}{gi:02x}{bi:02x}"
    return f"rgba({ri}, {gi}, {bi}, {_fmt_alpha(a)})"


def _linear_to_srgb_255(c_lin: float) -> float:
    c = max(0.0, min(1.0, c_lin))
    s = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return max(0.0, min(255.0, s * 255.0))


def _oklch_components_to_rgba(args: str) -> tuple[float, float, float, float] | None:
    clean = _strip_comments(args).strip()
    if "/" in clean:
        color_part, alpha_part = clean.split("/", 1)
    else:
        color_part, alpha_part = clean, None
    toks = color_part.split()
    if len(toks) != 3:
        return None
    try:
        lt = toks[0].lower()
        l_val = 0.0 if lt == "none" else (float(lt[:-1]) / 100.0 if lt.endswith("%") else float(lt))
        ct = toks[1].lower()
        c_val = 0.0 if ct == "none" else (float(ct[:-1]) * 0.004 if ct.endswith("%") else float(ct))
        ht = toks[2].lower()
        if ht == "none":
            h_deg = 0.0
        elif ht.endswith("deg"):
            h_deg = float(ht[:-3])
        elif ht.endswith("rad"):
            h_deg = math.degrees(float(ht[:-3]))
        elif ht.endswith("turn"):
            h_deg = float(ht[:-4]) * 360.0
        elif ht.endswith("grad"):
            h_deg = float(ht[:-4]) * 0.9
        else:
            h_deg = float(ht)
        alpha = 1.0
        if alpha_part is not None:
            at = alpha_part.strip().lower()
            alpha = 0.0 if at == "none" else (float(at[:-1]) / 100.0 if at.endswith("%") else float(at))
    except ValueError:
        return None
    h_rad = math.radians(h_deg)
    a_lab = c_val * math.cos(h_rad)
    b_lab = c_val * math.sin(h_rad)
    l_ = l_val + 0.3963377774 * a_lab + 0.2158037573 * b_lab
    m_ = l_val - 0.1055613458 * a_lab - 0.0638541728 * b_lab
    s_ = l_val - 0.0894841775 * a_lab - 1.2914855480 * b_lab
    l3, m3, s3 = l_ * l_ * l_, m_ * m_ * m_, s_ * s_ * s_
    return (
        _linear_to_srgb_255(+4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3),
        _linear_to_srgb_255(-1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3),
        _linear_to_srgb_255(-0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3),
        max(0.0, min(1.0, alpha)),
    )


def parse_static_rgba(color_str: str) -> tuple[int, int, int, float] | None:
    s = _strip_comments(color_str).strip()
    low = s.lower()
    if low == "black":
        return (0, 0, 0, 1.0)
    if low == "white":
        return (255, 255, 255, 1.0)
    if low == "transparent":
        return (0, 0, 0, 0.0)
    if low.startswith("#"):
        hx = low[1:]
        if len(hx) in (3, 4) and all(c in "0123456789abcdef" for c in hx):
            return (
                int(hx[0] * 2, 16),
                int(hx[1] * 2, 16),
                int(hx[2] * 2, 16),
                int(hx[3] * 2, 16) / 255.0 if len(hx) == 4 else 1.0,
            )
        if len(hx) in (6, 8) and all(c in "0123456789abcdef" for c in hx):
            return (
                int(hx[0:2], 16),
                int(hx[2:4], 16),
                int(hx[4:6], 16),
                int(hx[6:8], 16) / 255.0 if len(hx) == 8 else 1.0,
            )
        return None
    if low.startswith(("rgb(", "rgba(")) and low.endswith(")"):
        inner = s[s.find("(") + 1 : -1].strip()
        alpha = 1.0
        if "/" in inner:
            rgb_part, alpha_part = inner.split("/", 1)
            at = alpha_part.strip().lower()
            try:
                alpha = float(at[:-1]) / 100.0 if at.endswith("%") else float(at)
            except ValueError:
                return None
        else:
            rgb_part = inner
        nums = [p.strip() for p in rgb_part.split(",")] if "," in rgb_part else rgb_part.split()
        if len(nums) not in (3, 4):
            return None
        try:
            vals = [
                max(0, min(255, int(round(float(tok[:-1]) * 2.55))))
                if tok.endswith("%")
                else max(0, min(255, int(round(float(tok)))))
                for tok in nums[:3]
            ]
            if len(nums) == 4:
                a_tok = nums[3].lower()
                alpha = float(a_tok[:-1]) / 100.0 if a_tok.endswith("%") else float(a_tok)
            return (vals[0], vals[1], vals[2], max(0.0, min(1.0, alpha)))
        except ValueError:
            return None
    if low.startswith("oklch(") and low.endswith(")"):
        res = _oklch_components_to_rgba(s[6:-1])
        if res is None:
            return None
        return (int(round(res[0])), int(round(res[1])), int(round(res[2])), res[3])
    return None


def _split_top_level(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    i = 0
    n = len(text)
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
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _find_matching_paren(text: str, open_idx: int) -> int:
    i = open_idx + 1
    n = len(text)
    depth = 1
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
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_matching_brace(text: str, open_idx: int, limit: int | None = None) -> int:
    end = len(text) if limit is None else min(len(text), limit)
    i = open_idx + 1
    depth = 1
    while i < end:
        ch = text[i]
        if ch == "/" and i + 1 < end and text[i + 1] == "*":
            c_end = text.find("*/", i + 2, end)
            i = end if c_end == -1 else c_end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < end:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_mix_side(side: str) -> tuple[str, float | None]:
    s = side.strip()
    m_trail = re.match(r"^(.*?)\s*(\d+(?:\.\d+)?)%$", s, re.DOTALL)
    if m_trail and m_trail.group(1).strip():
        return m_trail.group(1).strip(), float(m_trail.group(2))
    m_lead = re.match(r"^(\d+(?:\.\d+)?)%\s*(.+)$", s, re.DOTALL)
    if m_lead and m_lead.group(2).strip():
        return m_lead.group(2).strip(), float(m_lead.group(1))
    return s, None


def _var_base(expr: str) -> str:
    s = expr.strip()
    if s.lower().startswith("var(") and s.endswith(")"):
        return _split_top_level(s[4:-1], ",")[0].strip().lower()
    return ""


def _compat_rgb_var_for_token(tok: str) -> str:
    return f"--omp-compat-{tok[2:]}-rgb"


def _rgba_var_expr(rgb_var: str, alpha: float) -> str:
    a_str = _fmt_alpha(alpha)
    default_rgb = DEFAULT_RGB_FALLBACKS.get(rgb_var)
    if default_rgb:
        return f"rgba(var({rgb_var}, {default_rgb}), {a_str})"
    return f"rgba(var({rgb_var}), {a_str})"


def _lower_single_color_mix(
    args_text: str,
    prop_name: str,
    local_rgba: dict[str, tuple[int, int, int, float]],
) -> str:
    parts = [p.strip() for p in _split_top_level(args_text, ",")]
    if len(parts) != 3:
        raise ValueError(f"expected 3 args in color-mix(), got {len(parts)}: {args_text}")
    c1, w1 = _split_mix_side(parts[1])
    c2, w2 = _split_mix_side(parts[2])

    if w1 is None and w2 is None:
        w1, w2 = 50.0, 50.0
    elif w1 is not None and w2 is None:
        w2 = max(0.0, 100.0 - w1)
    elif w1 is None and w2 is not None:
        w1 = max(0.0, 100.0 - w2)
    assert w1 is not None and w2 is not None

    total = w1 + w2
    if total <= 0:
        w1, w2 = 50.0, 50.0
    else:
        w1 = (w1 / total) * 100.0
        w2 = (w2 / total) * 100.0

    def resolve_local_rgba(expr: str) -> tuple[int, int, int, float] | None:
        direct = parse_static_rgba(expr)
        if direct is not None:
            return direct
        vb = _var_base(expr)
        if vb and vb in local_rgba:
            return local_rgba[vb]
        return None

    c1_low = c1.lower()
    c2_low = c2.lower()

    if c1_low == "transparent" and c2_low == "transparent":
        return "transparent"

    if c1_low == "transparent" or c2_low == "transparent":
        if c1_low == "transparent":
            c1, w1 = c2, w2
            c1_low = c1.lower()
        alpha = max(0.0, min(1.0, w1 / 100.0))

        static_c1 = resolve_local_rgba(c1)
        if static_c1 is not None:
            return _fmt_rgba(static_c1[0], static_c1[1], static_c1[2], static_c1[3] * alpha)

        if c1_low == "currentcolor":
            return _rgba_var_expr("--omp-compat-text-rgb", alpha)

        vb = _var_base(c1)
        if vb:
            return _rgba_var_expr(_compat_rgb_var_for_token(vb), alpha)
        return c1

    rgba1 = resolve_local_rgba(c1)
    rgba2 = resolve_local_rgba(c2)
    if rgba1 is not None and rgba2 is not None:
        f1, f2 = w1 / 100.0, w2 / 100.0
        a_out = rgba1[3] * f1 + rgba2[3] * f2
        if a_out <= 0.0001:
            return "transparent"
        r_out = (rgba1[0] * rgba1[3] * f1 + rgba2[0] * rgba2[3] * f2) / a_out
        g_out = (rgba1[1] * rgba1[3] * f1 + rgba2[1] * rgba2[3] * f2) / a_out
        b_out = (rgba1[2] * rgba1[3] * f1 + rgba2[2] * rgba2[3] * f2) / a_out
        return _fmt_rgba(r_out, g_out, b_out, a_out)

    if w1 >= w2:
        dom_c, dom_w, sub_c, sub_w = c1, w1, c2, w2
    else:
        dom_c, dom_w, sub_c, sub_w = c2, w2, c1, w1

    dom_base = _var_base(dom_c)
    sub_base = _var_base(sub_c)
    prop_low = prop_name.lower()

    if dom_base in SURFACE_TOKENS and sub_base in SURFACE_TOKENS:
        return dom_c

    if dom_base in SURFACE_TOKENS and sub_base and sub_w <= 45.0:
        alpha = max(0.08, min(0.35, sub_w / 100.0))
        if prop_low.startswith(("background", "--shell-bg")):
            return _rgba_var_expr(_compat_rgb_var_for_token(sub_base), alpha)
        return dom_c

    if dom_base == "--border" and sub_base:
        if sub_base == "--accent" and sub_w >= 20.0:
            return _rgba_var_expr("--omp-compat-accent-rgb", min(0.65, max(0.30, sub_w / 100.0)))
        return dom_c

    if sub_base == "--border" and dom_base and dom_w <= 60.0:
        return _rgba_var_expr(_compat_rgb_var_for_token(dom_base), max(0.28, dom_w / 100.0))

    return dom_c


def lower_css_value(
    value: str,
    prop_name: str,
    lower_oklch: bool,
    lower_cm: bool,
    local_rgba: dict[str, tuple[int, int, int, float]],
) -> str:
    out = value
    if lower_oklch:
        while True:
            m = FN_OKLCH_RE.search(out)
            if not m:
                break
            open_p = m.end() - 1
            close_p = _find_matching_paren(out, open_p)
            if close_p == -1:
                raise ValueError(f"unbalanced oklch() in: {out}")
            rgba = _oklch_components_to_rgba(out[open_p + 1 : close_p])
            if rgba is None:
                raise ValueError(f"cannot parse oklch() in: {out[m.start():close_p + 1]}")
            out = out[: m.start()] + _fmt_rgba(*rgba) + out[close_p + 1 :]

    if lower_cm:
        while True:
            matches = list(FN_COLOR_MIX_RE.finditer(out))
            if not matches:
                break
            m = matches[-1]
            open_p = m.end() - 1
            close_p = _find_matching_paren(out, open_p)
            if close_p == -1:
                raise ValueError(f"unbalanced color-mix() in: {out}")
            lowered = _lower_single_color_mix(out[open_p + 1 : close_p], prop_name, local_rgba)
            out = out[: m.start()] + lowered + out[close_p + 1 :]
    return out


def _rewrite_media_comparison(expr: str) -> str:
    m = re.fullmatch(r"\s*([a-z-]+)\s*(<=|>=|<|>)\s*(.+?)\s*", expr, re.IGNORECASE)
    if m:
        feat, op, val = m.group(1).lower(), m.group(2), m.group(3).strip()
        if op in (">=", ">"):
            return f"min-{feat}: {val}"
        return f"max-{feat}: {val}"
    m = re.fullmatch(r"\s*(.+?)\s*(<=|>=|<|>)\s*([a-z-]+)\s*", expr, re.IGNORECASE)
    if m:
        val, op, feat = m.group(1).strip(), m.group(2), m.group(3).lower()
        if op in ("<=", "<"):
            return f"min-{feat}: {val}"
        return f"max-{feat}: {val}"
    return expr


def rewrite_media_prelude(prelude: str) -> str:
    out: list[str] = []
    i = 0
    n = len(prelude)
    while i < n:
        ch = prelude[i]
        if ch == "(":
            close = _find_matching_paren(prelude, i)
            if close != -1:
                inner = prelude[i + 1 : close]
                if "(" not in inner and ")" not in inner:
                    out.append("(" + _rewrite_media_comparison(inner) + ")")
                else:
                    out.append("(" + rewrite_media_prelude(inner) + ")")
                i = close + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _supports_guard_caps(prelude: str) -> tuple[bool, bool]:
    clean = _strip_comments(prelude).strip().lower()
    if clean == "not" or clean.startswith("not ") or clean.startswith("not("):
        return (False, False)
    if FN_COLOR_MIX_RE.search(clean):
        return (True, True)
    if FN_OKLCH_RE.search(clean):
        return (False, True)
    return (False, False)


def _split_decl_prop_val(decl: str) -> tuple[str, str, bool] | None:
    i = 0
    n = len(decl)
    depth = 0
    colon_pos = -1
    while i < n:
        ch = decl[i]
        if ch == "/" and i + 1 < n and decl[i + 1] == "*":
            end = decl.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                if decl[i] == "\\":
                    i += 2
                    continue
                if decl[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == ":" and depth == 0:
            colon_pos = i
            break
        i += 1
    if colon_pos == -1:
        return None
    prop = _strip_comments(decl[:colon_pos]).strip()
    raw_val = decl[colon_pos + 1 :].strip()
    is_imp = False
    m_imp = IMPORTANT_RE.search(raw_val)
    if m_imp:
        is_imp = True
        raw_val = raw_val[: m_imp.start()].rstrip()
    return prop, raw_val, is_imp


def _has_top_level_brace(text: str, start: int, end: int) -> bool:
    i = start
    while i < end:
        ch = text[i]
        if ch == "/" and i + 1 < end and text[i + 1] == "*":
            e = text.find("*/", i + 2, end)
            i = end if e == -1 else e + 2
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < end:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            return True
        i += 1
    return False


def _transform_declarations(
    selector_prefix: str,
    body_text: str,
    guards_cm: bool,
    guards_ok: bool,
    emit_supports: bool,
) -> tuple[str, str]:
    raw_decls = _split_top_level(body_text, ";")
    base_decls: list[str] = []
    seen_norm: set[str] = set()
    existing_props: set[str] = set()
    injected_rgb: list[str] = []
    local_rgba: dict[str, tuple[int, int, int, float]] = {}

    cm_supports_decls: list[str] = []
    ok_supports_decls: list[str] = []

    parsed_items: list[tuple[str, tuple[str, str, bool] | None]] = []
    for raw in raw_decls:
        stripped = raw.strip()
        if not stripped:
            continue
        parsed = _split_decl_prop_val(raw)
        if parsed is not None:
            prop_low = parsed[0].lower()
            existing_props.add(prop_low)
            if prop_low.startswith("--"):
                rgba = parse_static_rgba(parsed[1])
                if rgba is not None:
                    local_rgba[prop_low] = rgba
        parsed_items.append((raw, parsed))

    for raw, parsed in parsed_items:
        stripped = raw.strip()
        if parsed is None:
            base_decls.append(stripped)
            continue
        prop, val, is_imp = parsed
        prop_low = prop.lower()
        imp_suffix = "!important" if is_imp else ""

        if prop_low.startswith("--") and not prop_low.startswith("--omp-compat-"):
            compat_rgb_name = _compat_rgb_var_for_token(prop_low)
            if compat_rgb_name not in existing_props:
                if prop_low in local_rgba:
                    r, g, b, _ = local_rgba[prop_low]
                    existing_props.add(compat_rgb_name)
                    injected_rgb.append(f"{compat_rgb_name}:{r}, {g}, {b}")
                else:
                    ref_tok = _var_base(val)
                    if ref_tok and not ref_tok.startswith("--omp-compat-"):
                        ref_rgb = _compat_rgb_var_for_token(ref_tok)
                        existing_props.add(compat_rgb_name)
                        injected_rgb.append(f"{compat_rgb_name}:var({ref_rgb})")

        has_cm = not guards_cm and bool(FN_COLOR_MIX_RE.search(val))
        has_ok = not guards_ok and bool(FN_OKLCH_RE.search(val))

        if not has_cm and not has_ok:
            norm = f"{prop_low}:{val}{imp_suffix}".replace(" ", "")
            base_decls.append(stripped)
            seen_norm.add(norm)
            continue

        lowered_val = lower_css_value(val, prop, lower_oklch=has_ok, lower_cm=has_cm, local_rgba=local_rgba)
        lowered_decl = f"{prop}:{lowered_val}{imp_suffix}"
        norm_lowered = re.sub(r"\s+", "", lowered_decl).lower()
        if norm_lowered not in seen_norm:
            base_decls.append(lowered_decl)
            seen_norm.add(norm_lowered)

        if emit_supports:
            orig_decl = f"{prop}:{val}{imp_suffix}"
            if has_cm:
                cm_supports_decls.append(orig_decl)
            elif has_ok:
                ok_supports_decls.append(orig_decl)

    base_body = ";".join(base_decls + injected_rgb)
    extra: list[str] = []
    if emit_supports and selector_prefix:
        if cm_supports_decls:
            extra.append(
                f"@supports (color: color-mix(in srgb, red, blue)){{{selector_prefix}{{{';'.join(cm_supports_decls)}}}}}"
            )
        if ok_supports_decls:
            extra.append(
                f"@supports (color: oklch(0% 0 0)){{{selector_prefix}{{{';'.join(ok_supports_decls)}}}}}"
            )
    return base_body, "".join(extra)


def _scan_to_statement_delimiter(text: str, start: int, end: int) -> tuple[str, int]:
    i = start
    paren_depth = 0
    while i < end:
        ch = text[i]
        if ch == "/" and i + 1 < end and text[i + 1] == "*":
            c_end = text.find("*/", i + 2, end)
            i = end if c_end == -1 else c_end + 2
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < end:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif paren_depth == 0 and ch in ("{", ";"):
            return ch, i
        i += 1
    return "", end


def _transform_block(
    text: str,
    start: int,
    end: int,
    guards_cm: bool,
    guards_ok: bool,
    emit_supports: bool,
) -> str:
    out: list[str] = []
    pos = start

    while pos < end:
        if text[pos].isspace():
            ws_start = pos
            while pos < end and text[pos].isspace():
                pos += 1
            out.append(text[ws_start:pos])
            continue
        if text[pos] == "/" and pos + 1 < end and text[pos + 1] == "*":
            c_end = text.find("*/", pos + 2, end)
            j = end if c_end == -1 else c_end + 2
            out.append(text[pos:j])
            pos = j
            continue

        if text[pos] == "@":
            name_start = pos + 1
            j = name_start
            while j < end and (text[j].isalnum() or text[j] in ("-", "_")):
                j += 1
            at_name = text[name_start:j].lower()
            delim, delim_pos = _scan_to_statement_delimiter(text, j, end)
            if delim in (";", ""):
                next_pos = delim_pos + 1 if delim == ";" else end
                out.append(text[pos:next_pos])
                pos = next_pos
                continue

            prelude = text[j:delim_pos]
            close_brace = _find_matching_brace(text, delim_pos, end)
            if close_brace == -1:
                raise ValueError(f"unbalanced brace in @{at_name}")

            if at_name in CONTAINER_AT_RULES:
                new_prelude = rewrite_media_prelude(prelude) if at_name == "media" else prelude
                child_cm, child_ok = guards_cm, guards_ok
                if at_name == "supports":
                    sup_cm, sup_ok = _supports_guard_caps(prelude)
                    child_cm = guards_cm or sup_cm
                    child_ok = guards_ok or sup_ok
                inner = _transform_block(
                    text,
                    delim_pos + 1,
                    close_brace,
                    guards_cm=child_cm,
                    guards_ok=child_ok,
                    emit_supports=emit_supports,
                )
                out.append(f"@{text[name_start:j]}{new_prelude}{{{inner}}}")
                pos = close_brace + 1
                continue

            if at_name in KEYFRAME_AT_RULES:
                inner = _transform_block(
                    text,
                    delim_pos + 1,
                    close_brace,
                    guards_cm=guards_cm,
                    guards_ok=guards_ok,
                    emit_supports=False,
                )
                out.append(f"@{text[name_start:j]}{prelude}{{{inner}}}")
                pos = close_brace + 1
                continue

            base_body, _ = _transform_declarations(
                "",
                text[delim_pos + 1 : close_brace],
                guards_cm=guards_cm,
                guards_ok=guards_ok,
                emit_supports=False,
            )
            out.append(f"@{text[name_start:j]}{prelude}{{{base_body}}}")
            pos = close_brace + 1
            continue

        delim, delim_pos = _scan_to_statement_delimiter(text, pos, end)
        if delim == ";":
            out.append(text[pos : delim_pos + 1])
            pos = delim_pos + 1
            continue
        if delim == "":
            out.append(text[pos:end])
            break

        selector = text[pos:delim_pos]
        close_brace = _find_matching_brace(text, delim_pos, end)
        if close_brace == -1:
            raise ValueError(f"unbalanced brace in rule {selector.strip()[:60]}")

        inner_start = delim_pos + 1
        if _has_top_level_brace(text, inner_start, close_brace):
            inner = _transform_block(
                text,
                inner_start,
                close_brace,
                guards_cm=guards_cm,
                guards_ok=guards_ok,
                emit_supports=False,
            )
            out.append(f"{selector}{{{inner}}}")
        else:
            sel_clean = selector.strip()
            base_body, extra_supports = _transform_declarations(
                sel_clean,
                text[inner_start:close_brace],
                guards_cm=guards_cm,
                guards_ok=guards_ok,
                emit_supports=emit_supports,
            )
            out.append(f"{selector}{{{base_body}}}{extra_supports}")
        pos = close_brace + 1

    return "".join(out)


def patch_css_text(css_text: str) -> str:
    return _transform_block(css_text, 0, len(css_text), guards_cm=False, guards_ok=False, emit_supports=True)


# ---------------------------------------------------------------------------
# Entrypoint & self-test
# ---------------------------------------------------------------------------


def patch_dist_dir(dist_dir: Path) -> dict[str, int]:
    if not (dist_dir / "index.html").is_file():
        raise SystemExit(f"dist/index.html not found under {dist_dir}")

    assets_dir = dist_dir / "assets"
    if not assets_dir.is_dir():
        raise SystemExit(f"assets directory not found under {dist_dir}")

    html = (dist_dir / "index.html").read_text(encoding="utf-8")
    m_main = re.search(r'src="(/assets/index-[^"]+\.js)"', html)
    if not m_main:
        raise SystemExit("main bundle <script src=\"/assets/index-*.js\"> not found in index.html")
    main_js_path = dist_dir / m_main.group(1).lstrip("/")
    if not main_js_path.is_file():
        raise SystemExit(f"main bundle file missing: {main_js_path}")

    stats = {"js_files": 0, "static_blocks": 0, "lookbehinds": 0, "css_files": 0}

    main_text = main_js_path.read_text(encoding="utf-8")
    main_text, lb_count = patch_main_bundle_lookbehinds(main_text)
    main_js_path.write_text(main_text, encoding="utf-8")
    stats["lookbehinds"] = lb_count

    for js_file in sorted(dist_dir.rglob("*.js")):
        orig = js_file.read_text(encoding="utf-8", errors="replace")
        patched, sb_count = lower_class_static_blocks(orig)
        if sb_count > 0:
            js_file.write_text(patched, encoding="utf-8")
            stats["static_blocks"] += sb_count
        stats["js_files"] += 1

    for css_file in sorted(assets_dir.glob("*.css")):
        orig_css = css_file.read_text(encoding="utf-8", errors="replace")
        patched_css = patch_css_text(orig_css)
        if patched_css != orig_css:
            css_file.write_text(patched_css, encoding="utf-8")
        stats["css_files"] += 1

    return stats


def run_self_test() -> None:
    # 1. Multiple class static blocks + private fields + regex literal after return.
    js_sample = (
        'class StateDB{foo(){return /(?<=abc)/;}'
        'static{i(this,"StateDB")}static{this.relationType={A:0,B:1}}#priv=1;}'
    )
    lowered, cnt = lower_class_static_blocks(js_sample)
    assert cnt == 2, f"expected 2 static blocks, got {cnt}"
    assert "static{" not in lowered
    assert " __wk40_0=i(this,\"StateDB\");" in lowered
    assert " relationType={A:0,B:1};" in lowered
    assert "#priv=1;" in lowered

    # 2. Main bundle lookbehind structural matching.
    main_sample = (
        'var a1="[A-Za-z]+",a2=`agent://${a1}`,a3=new RegExp(`(?<![\\\\w/])${a2}`,"g"),MT="agent://all";'
        'Nh(t,[a3,(s)=>s===MT?!1:{type:"link",url:s,children:[{type:"text",value:s}]}],{ignore:["link"]});'
        'var b1=/(?<![\\w./#&-])(?:([A-Za-z0-9][A-Za-z0-9-]*\\/[A-Za-z0-9._-]+))?#([1-9]\\d{0,9})(?![\\w-])/g;'
        'function H7({repo:t}={}){return(s)=>{Nh(s,[b1,(l,c,g)=>{let h=c??t;return h}],{ignore:["link"]})}}'
        'function Jfe(t){Nh(t,[[/(?<=^|\\s|\\p{P}|\\p{S})([-.\\w+]+)@([-\\w]+(?:\\.[-\\w]+)+)/gu,tpe]])}'
        'function tpe(t,s,l,c){return c}'
        'function f(t){return t.replace(/(?<!\\\\)\\\\\\(([^`\\r\\n$]+?)(?<!\\\\)\\\\\\)/g,(s,l)=>l.trim()?`$$${l}$$`:s)}'
    )
    patched_main, lb_cnt = patch_main_bundle_lookbehinds(main_sample)
    assert lb_cnt == 6, f"expected 6 lookbehind replacements, got {lb_cnt}: {patched_main}"
    assert "(?<=" not in patched_main and "(?<!" not in patched_main

    # 3. CSS color-mix + alias + @supports preservation.
    css_sample = (
        ":root{--bg:#faf9f6;--border:#e2ddd2;--text:#2b2823;--accent:#b03e22;--overlay-backdrop:color-mix(in srgb,var(--text)24%,transparent)}"
        "[data-shell=model]{--shell-accent:var(--status-error)}"
        ".btn{color:color-mix(in oklab,currentcolor 50%,transparent);border-color:color-mix(in srgb,var(--accent)30%,var(--border))!important}"
        "@media (width >= 48rem){.box{background:color-mix(in srgb,var(--bg)92%,var(--bg-panel))}}"
    )
    patched_css = patch_css_text(css_sample)
    assert "--omp-compat-accent-rgb:176, 62, 34" in patched_css
    assert "--omp-compat-shell-accent-rgb:var(--omp-compat-status-error-rgb)" in patched_css
    assert "@supports (color: color-mix(in srgb, red, blue))" in patched_css
    assert "(min-width: 48rem)" in patched_css

    # Verify patch_dist_dir fails closed when a site is missing.
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "assets").mkdir()
        (d / "index.html").write_text('<script src="/assets/index-abc.js"></script>', encoding="utf-8")
        (d / "assets" / "index-abc.js").write_text("console.log(1);", encoding="utf-8")
        try:
            patch_dist_dir(d)
        except ValueError:
            pass
        else:
            raise AssertionError("expected fail-closed ValueError for missing sites")

    print("patch-web-assets self-test PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Patch ompweb dist/ for WebKitGTK 2.38.6")
    parser.add_argument("dist_dir", nargs="?", help="Path to ompweb dist/ directory")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self tests")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return
    if not args.dist_dir:
        parser.error("dist_dir is required unless --self-test is specified")

    stats = patch_dist_dir(Path(args.dist_dir))
    print(
        f"Patched ompweb dist ({stats['js_files']} JS, {stats['css_files']} CSS): "
        f"{stats['static_blocks']} static block(s), {stats['lookbehinds']} lookbehind edit(s)"
    )


if __name__ == "__main__":
    main()
