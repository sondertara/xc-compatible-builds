#!/usr/bin/env python3
"""Lower CSS color-mix() for WebKitGTK 4.0 / JavaScriptCore 2.38 (Kylin V10).

WebKitGTK 2.38 supports neither `color-mix()` (WebKit 2.40+) nor relative color
syntax, while OpenIDEA's compiled CSS uses ~270 `color-mix(in srgb, ...)`
declarations. This script rewrites those declarations into WebKit 2.38-safe
`rgb()` / `rgba()` expressions backed by per-token companion custom properties
(`--oi-<token>-r/g/b/a`).

Approach:
1. Every CSS custom property declaration whose value is a static color
   (#hex / rgb() / rgba() / transparent / black / white) or an alias to another
   color custom property gets companion `--oi-<name>-r/-g/-b/-a` declarations
   in the same rule (only for tokens referenced by color-mix, plus transitive
   alias targets).
2. `color-mix(in srgb, <color> <p%>, transparent)` becomes
   `rgba(var(--oi-X-r, R), var(--oi-X-g, G), var(--oi-X-b, B),
         calc(<p/100> * var(--oi-X-a, A)))`.
3. `color-mix(in srgb, <A> <p%>, <B>)` becomes a weighted sRGB `rgb(calc(..),
   calc(..), calc(..))` mixing the companion channels of A and B.
4. `@supports (color: ...)` feature-query preludes are left untouched; they
   correctly evaluate to false on WebKitGTK 2.38.
5. Dynamic percentages (`var(--x, 22%)`, `calc(... * 100%)`) fall back to the
   variable's literal default percentage; dynamic color variables that cannot
   be represented (`currentColor`, inline-set tokens without definitions) use
   conservative approximations and are reported in the summary.

Usage:
  patch-web-assets.py --self-test
  patch-web-assets.py /path/to/dist
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

RGBA = Tuple[int, int, int, float]

IDENT_RE = re.compile(r"^--[A-Za-z0-9_-]+$")
COLOR_MIX_RE = re.compile(r"(?<![A-Za-z0-9_-])color-mix\(", re.I)
HEX_RE = re.compile(r"^#([0-9a-fA-F]{3,8})$")


# ---------------------------------------------------------------------------
# Low-level text scanning helpers
# ---------------------------------------------------------------------------

def _strip_comments(text: str) -> str:
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                break
            out.append(" ")
            i = end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == quote:
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _find_matching(text: str, open_pos: int, open_ch: str = "(", close_ch: str = ")") -> int:
    depth = 0
    i = open_pos
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top_level(text: str, sep: str) -> List[str]:
    parts: List[str] = []
    start = 0
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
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


def _iter_decl_blocks(text: str) -> List[Tuple[int, int]]:
    """Return (start, end) offsets of innermost `{ ... }` blocks (no nested braces)."""
    blocks: List[Tuple[int, int]] = []
    stack: List[List[int]] = []  # [open_pos, has_child]
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            if stack:
                stack[-1][1] = 1
            stack.append([i, 0])
        elif ch == "}":
            if stack:
                open_pos, has_child = stack.pop()
                if not has_child:
                    blocks.append((open_pos + 1, i))
        i += 1
    return blocks


# ---------------------------------------------------------------------------
# Color parsing / formatting
# ---------------------------------------------------------------------------

def _clamp255(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _fmt_num(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s if s else "0"


def parse_color(raw: str) -> Optional[RGBA]:
    s = _strip_comments(raw).strip()
    low = s.lower()
    if low == "transparent":
        return (0, 0, 0, 0.0)
    if low == "black":
        return (0, 0, 0, 1.0)
    if low == "white":
        return (255, 255, 255, 1.0)
    m = HEX_RE.match(low)
    if m:
        hx = m.group(1)
        if len(hx) in (3, 4):
            r = int(hx[0] * 2, 16)
            g = int(hx[1] * 2, 16)
            b = int(hx[2] * 2, 16)
            a = int(hx[3] * 2, 16) / 255.0 if len(hx) == 4 else 1.0
            return (r, g, b, a)
        if len(hx) in (6, 8):
            r = int(hx[0:2], 16)
            g = int(hx[2:4], 16)
            b = int(hx[4:6], 16)
            a = int(hx[6:8], 16) / 255.0 if len(hx) == 8 else 1.0
            return (r, g, b, a)
        return None
    if low.startswith(("rgb(", "rgba(")) and s.endswith(")"):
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
        nums = [p.strip() for p in (rgb_part.split(",") if "," in rgb_part else rgb_part.split())]
        if len(nums) not in (3, 4):
            return None
        out: List[int] = []
        try:
            for tok in nums[:3]:
                tok_low = tok.lower()
                if tok_low.endswith("%"):
                    out.append(_clamp255(float(tok_low[:-1]) * 2.55))
                else:
                    out.append(_clamp255(float(tok_low)))
            if len(nums) == 4:
                at = nums[3].lower()
                alpha = float(at[:-1]) / 100.0 if at.endswith("%") else float(at)
        except ValueError:
            return None
        return (out[0], out[1], out[2], max(0.0, min(1.0, alpha)))
    return None


def format_rgba(color: RGBA) -> str:
    r, g, b, a = color
    a = max(0.0, min(1.0, a))
    if a >= 0.9999:
        return f"rgb({r}, {g}, {b})"
    return f"rgba({r}, {g}, {b}, {_fmt_num(a)})"


def blend_colors(c1: RGBA, p1: float, c2: RGBA, p2: float) -> RGBA:
    # p1 + p2 == 1, premultiplied per color-mix srgb semantics
    a1 = c1[3] * p1
    a2 = c2[3] * p2
    a = a1 + a2
    if a <= 0.0000001:
        return (0, 0, 0, 0.0)
    r = (a1 * c1[0] + a2 * c2[0]) / a
    g = (a1 * c1[1] + a2 * c2[1]) / a
    b = (a1 * c1[2] + a2 * c2[2]) / a
    return (_clamp255(r), _clamp255(g), _clamp255(b), max(0.0, min(1.0, a)))


# ---------------------------------------------------------------------------
# CSS block / declaration parsing
# ---------------------------------------------------------------------------

def _parse_decls(content: str) -> List[str]:
    return _split_top_level(content, ";")


def _split_decl(decl: str) -> Optional[Tuple[str, str]]:
    depth = 0
    for i, ch in enumerate(decl):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == ":" and depth == 0:
            prop = decl[:i].strip()
            if not prop or prop.startswith("@"):
                return None
            return prop, decl[i + 1 :]
    return None


def _split_important(value: str) -> Tuple[str, str]:
    m = re.search(r"\s*!\s*important\s*$", value, re.I)
    if m:
        return value[: m.start()], value[m.start() :]
    return value, ""


def _var_parts(expr: str) -> Optional[Tuple[str, str]]:
    """Parse `var(--name[, fallback])` into (name, fallback-or-empty)."""
    s = expr.strip()
    if not s.lower().startswith("var(") or not s.endswith(")"):
        return None
    inner = s[4:-1]
    parts = _split_top_level(inner, ",")
    name = parts[0].strip()
    if not IDENT_RE.match(name):
        return None
    fallback = ",".join(parts[1:]).strip() if len(parts) > 1 else ""
    return name, fallback


def _companion(token: str, suffix: str) -> str:
    return f"--oi-{token[2:]}-{suffix}"


def _default_rgb_expr(token: str, rgba: RGBA) -> Tuple[str, str, str, str]:
    return (
        str(rgba[0]),
        str(rgba[1]),
        str(rgba[2]),
        _fmt_num(rgba[3]),
    )


# ---------------------------------------------------------------------------
# color-mix lowering
# ---------------------------------------------------------------------------

class MixContext:
    def __init__(
        self,
        resolvable: Set[str],
        defaults: Dict[str, RGBA],
        stats: Dict[str, int],
    ) -> None:
        self.resolvable = resolvable
        self.defaults = defaults
        self.stats = stats

    def default(self, token: str) -> RGBA:
        return self.defaults.get(token, (128, 128, 128, 1.0))

    def _split_side(self, side: str) -> Tuple[str, Optional[float], bool]:
        """Return (color_expr, percentage-or-None, dynamic_weight)."""
        s = side.strip()
        dynamic = False
        weight_pct: Optional[float] = None

        # Leading percentage form: "20% red"
        m_lead = re.match(r"^(\d+(?:\.\d+)?)%\s+(.+)$", s)
        if m_lead:
            return m_lead.group(2).strip(), float(m_lead.group(1)), False

        # Trailing percentage form: "var(--x) 22%"
        m_trail = re.match(r"^(.+?)\s+(\d+(?:\.\d+)?)%$", s)
        if m_trail:
            return m_trail.group(1).strip(), float(m_trail.group(2)), False

        # Trailing dynamic weight: "var(--x) calc(...)" / "var(--x) var(--w, 22%)"
        m_dyn = re.match(r"^(.+?)\s+((?:var|calc)\(.*\))$", s)
        if m_dyn:
            weight_expr = m_dyn.group(2)
            dynamic = True
            m_def = re.search(r"([0-9]+(?:\.[0-9]+)?)%", weight_expr)
            if m_def:
                weight_pct = float(m_def.group(1))

        return s, weight_pct, dynamic

    def _resolve_side(self, color_expr: str) -> Tuple[str, object]:
        """Resolve a color side to ('transparent'|'current'|'literal'|'token'|'unknown', value)."""
        s = color_expr.strip()
        low = s.lower()
        if low == "transparent":
            return "transparent", None
        if low == "currentcolor":
            return "current", None
        vp = _var_parts(s)
        if vp is not None:
            name, fallback = vp
            if name in self.resolvable:
                return "token", name
            if fallback:
                fb = fallback.strip()
                if fb.lower() == "transparent":
                    return "transparent", None
                if fb.lower() == "currentcolor":
                    return "current", None
                direct = parse_color(fb)
                if direct is not None:
                    return "literal", direct
                vp2 = _var_parts(fb)
                if vp2 is not None and vp2[0] in self.resolvable:
                    return "token", vp2[0]
            static = self.defaults.get(name)
            if static is not None:
                return "literal", static
            return "unknown", name
        parsed = parse_color(s)
        if parsed is not None:
            return "literal", parsed
        return "unknown", s

    def lower(self, expr: str) -> Tuple[str, bool]:
        """Lower one `color-mix(...)` call; returns (replacement, approximated)."""
        inner = expr[expr.find("(") + 1 : -1]
        parts = _split_top_level(inner, ",")
        if len(parts) != 3 or not re.match(r"^\s*in\s+srgb\s*$", parts[0], re.I):
            self.stats["unsupported"] += 1
            return "transparent", True

        c1_expr, w1, dyn1 = self._split_side(parts[1])
        c2_expr, w2, dyn2 = self._split_side(parts[2])
        if dyn1 or dyn2:
            self.stats["dynamic_weight"] += 1
        if w1 is None and w2 is None:
            w1, w2 = 50.0, 50.0
        elif w1 is None:
            w1 = max(0.0, 100.0 - (w2 or 0.0))
        elif w2 is None:
            w2 = max(0.0, 100.0 - w1)
        total = w1 + w2
        if total <= 0:
            w1 = w2 = 50.0
            total = 100.0
        p1 = w1 / total
        p2 = w2 / total
        if abs(total - 100.0) > 0.001:
            self.stats["normalized_weight"] += 1

        k1, v1 = self._resolve_side(c1_expr)
        k2, v2 = self._resolve_side(c2_expr)

        approx = dyn1 or dyn2

        # --- one side transparent: simple alpha scaling ---------------------
        if k1 == "transparent" or k2 == "transparent":
            other_kind, other_val, frac = (k2, v2, p2) if k1 == "transparent" else (k1, v1, p1)
            if other_kind == "token":
                token = str(other_val)
                dr, dg, db, da = _default_rgb_expr(token, self.default(token))
                if frac >= 0.99995:
                    return (
                        f"rgba(var({_companion(token, 'r')}, {dr}), var({_companion(token, 'g')}, {dg}), "
                        f"var({_companion(token, 'b')}, {db}), var({_companion(token, 'a')}, {da}))",
                        approx,
                    )
                return (
                    f"rgba(var({_companion(token, 'r')}, {dr}), var({_companion(token, 'g')}, {dg}), "
                    f"var({_companion(token, 'b')}, {db}), "
                    f"calc({_fmt_num(frac)} * var({_companion(token, 'a')}, {da})))",
                    approx,
                )
            if other_kind == "literal":
                r, g, b, a = other_val  # type: ignore[misc]
                return format_rgba((r, g, b, a * frac)), approx
            if other_kind == "current":
                self.stats["approx_current"] += 1
                return "currentColor", True
            self.stats["approx_unknown"] += 1
            return "transparent", True

        # --- both sides resolved to tokens / literals -----------------------
        if k1 in ("token", "literal") and k2 in ("token", "literal"):
            if k1 == "literal" and k2 == "literal":
                return format_rgba(blend_colors(v1, p1, v2, p2)), approx  # type: ignore[arg-type]
            if k1 == "literal":
                r1, g1, b1, _ = v1  # type: ignore[misc]
                if k2 != "token":
                    return format_rgba((r1, g1, b1, 1.0)), True
                token2 = str(v2)
                r2, g2, b2, _ = _default_rgb_expr(token2, self.default(token2))
                r_expr = (
                    f"calc({_fmt_num(p1)} * {r1} + {_fmt_num(p2)} * var({_companion(token2, 'r')}, {r2}))"
                )
                g_expr = (
                    f"calc({_fmt_num(p1)} * {g1} + {_fmt_num(p2)} * var({_companion(token2, 'g')}, {g2}))"
                )
                b_expr = (
                    f"calc({_fmt_num(p1)} * {b1} + {_fmt_num(p2)} * var({_companion(token2, 'b')}, {b2}))"
                )
                return f"rgb({r_expr}, {g_expr}, {b_expr})", approx
            if k2 == "literal":
                r2, g2, b2, _ = v2  # type: ignore[misc]
                if k1 != "token":
                    return format_rgba((r2, g2, b2, 1.0)), True
                token1 = str(v1)
                r1, g1, b1, _ = _default_rgb_expr(token1, self.default(token1))
                r_expr = (
                    f"calc({_fmt_num(p1)} * var({_companion(token1, 'r')}, {r1}) + {_fmt_num(p2)} * {r2})"
                )
                g_expr = (
                    f"calc({_fmt_num(p1)} * var({_companion(token1, 'g')}, {g1}) + {_fmt_num(p2)} * {g2})"
                )
                b_expr = (
                    f"calc({_fmt_num(p1)} * var({_companion(token1, 'b')}, {b1}) + {_fmt_num(p2)} * {b2})"
                )
                return f"rgb({r_expr}, {g_expr}, {b_expr})", approx
            token1, token2 = str(v1), str(v2)
            r1, g1, b1, _ = _default_rgb_expr(token1, self.default(token1))
            r2, g2, b2, _ = _default_rgb_expr(token2, self.default(token2))
            r_expr = (
                f"calc({_fmt_num(p1)} * var({_companion(token1, 'r')}, {r1}) + "
                f"{_fmt_num(p2)} * var({_companion(token2, 'r')}, {r2}))"
            )
            g_expr = (
                f"calc({_fmt_num(p1)} * var({_companion(token1, 'g')}, {g1}) + "
                f"{_fmt_num(p2)} * var({_companion(token2, 'g')}, {g2}))"
            )
            b_expr = (
                f"calc({_fmt_num(p1)} * var({_companion(token1, 'b')}, {b1}) + "
                f"{_fmt_num(p2)} * var({_companion(token2, 'b')}, {b2}))"
            )
            return f"rgb({r_expr}, {g_expr}, {b_expr})", approx

        # --- currentColor / unknown fallbacks --------------------------------
        if k1 == "current" or k2 == "current":
            self.stats["approx_current"] += 1
            return "currentColor", True
        # Unknown one side: keep the resolvable side if any
        for k, v in ((k1, v1), (k2, v2)):
            if k == "token":
                token = str(v)
                r, g, b, a = _default_rgb_expr(token, self.default(token))
                self.stats["approx_unknown"] += 1
                return (
                    f"rgba(var({_companion(token, 'r')}, {r}), var({_companion(token, 'g')}, {g}), "
                    f"var({_companion(token, 'b')}, {b}), var({_companion(token, 'a')}, {a}))",
                    True,
                )
            if k == "literal":
                self.stats["approx_unknown"] += 1
                return format_rgba(v), True  # type: ignore[arg-type]
        self.stats["approx_unknown"] += 1
        return "transparent", True


def _rewrite_value(value: str, ctx: MixContext) -> str:
    """Rewrite all top-level color-mix() calls inside one declaration value."""
    if "color-mix(" not in value.lower():
        return value
    out: List[str] = []
    i = 0
    n = len(value)
    changed = False
    while i < n:
        m = COLOR_MIX_RE.search(value, i)
        if not m:
            out.append(value[i:])
            break
        out.append(value[i : m.start()])
        open_paren = value.find("(", m.start())
        close_paren = _find_matching(value, open_paren)
        if close_paren == -1:
            out.append(value[m.start() :])
            break
        expr = value[m.start() : close_paren + 1]
        replacement, approx = ctx.lower(expr)
        ctx.stats["rewritten"] += 1
        if approx:
            ctx.stats["approximated"] += 1
        out.append(replacement)
        changed = True
        i = close_paren + 1
    return "".join(out) if changed else value


# ---------------------------------------------------------------------------
# Whole-dist transformation
# ---------------------------------------------------------------------------

def _collect_decl_info(
    files: Dict[Path, str],
) -> Tuple[Set[str], Dict[str, List[RGBA]], Dict[str, List[Tuple[str, Optional[RGBA]]]], Set[str]]:
    """Scan all CSS: tokens, static defs, alias defs, tokens referenced by color-mix."""
    all_tokens: Set[str] = set()
    static_defs: Dict[str, List[RGBA]] = {}
    alias_defs: Dict[str, List[Tuple[str, Optional[RGBA]]]] = {}
    mix_tokens: Set[str] = set()

    def note_token(name: str) -> None:
        all_tokens.add(name)
        mix_tokens.add(name)

    for _path, text in files.items():
        for start, end in _iter_decl_blocks(text):
            for decl in _parse_decls(text[start:end]):
                sp = _split_decl(decl)
                if sp is None:
                    continue
                prop, raw_val = sp
                val, _imp = _split_important(raw_val)
                if prop.startswith("--") and IDENT_RE.match(prop):
                    all_tokens.add(prop)
                    vp = _var_parts(val)
                    parsed = parse_color(val)
                    if vp is not None:
                        name, fb = vp
                        fb_color = parse_color(fb) if fb else None
                        alias_defs.setdefault(prop, []).append((name, fb_color))
                    elif parsed is not None:
                        static_defs.setdefault(prop, []).append(parsed)
                # tokens directly referenced inside color-mix in this value
                low_val = val.lower()
                idx = 0
                while True:
                    mi = low_val.find("color-mix(", idx)
                    if mi == -1:
                        break
                    op = val.find("(", mi)
                    cp = _find_matching(val, op)
                    if cp == -1:
                        break
                    expr = val[mi : cp + 1]
                    for tm in re.finditer(r"var\(\s*(--[A-Za-z0-9_-]+)", expr):
                        note_token(tm.group(1))
                    idx = cp + 1
    return all_tokens, static_defs, alias_defs, mix_tokens


def _compute_companion_plan(
    all_tokens: Set[str],
    static_defs: Dict[str, List[RGBA]],
    alias_defs: Dict[str, List[Tuple[str, Optional[RGBA]]]],
    mix_tokens: Set[str],
) -> Tuple[Set[str], Dict[str, RGBA]]:
    """Resolve the transitive token set needing companion vars and default colors."""
    needed: Set[str] = set()
    queue = list(mix_tokens)
    while queue:
        tok = queue.pop()
        if tok in needed:
            continue
        needed.add(tok)
        for target, _fb in alias_defs.get(tok, []):
            if target not in needed:
                queue.append(target)

    resolutions: Dict[str, RGBA] = {}
    for tok in needed:
        if static_defs.get(tok):
            resolutions[tok] = static_defs[tok][0]
    changed = True
    while changed:
        changed = False
        for tok in needed:
            if tok in resolutions:
                continue
            for target, fb in alias_defs.get(tok, []):
                if target in resolutions:
                    resolutions[tok] = resolutions[target]
                    changed = True
                    break
                if fb is not None:
                    resolutions[tok] = fb
                    changed = True
                    break

    resolvable = set(resolutions.keys())
    # A token that appears in mix and can only resolve through its literal fallback
    # still gets safe companion defaults but no companion declarations if none exist.
    for tok in mix_tokens:
        for target, fb in alias_defs.get(tok, []):
            if fb is not None and tok not in resolutions:
                resolutions[tok] = fb
                resolvable.add(tok)
    return needed, resolutions


def patch_dist(dist: Path) -> Dict[str, int]:
    css_files = sorted(dist.rglob("*.css"))
    if not css_files:
        raise SystemExit(f"no CSS files found under {dist}")
    files: Dict[Path, str] = {p: p.read_text(encoding="utf-8") for p in css_files}

    all_tokens, static_defs, alias_defs, mix_tokens = _collect_decl_info(files)
    needed, resolutions = _compute_companion_plan(all_tokens, static_defs, alias_defs, mix_tokens)
    # Emit companions wherever a needed token is defined (static or alias).
    companion_tokens = {
        tok
        for tok in needed
        if static_defs.get(tok) or alias_defs.get(tok)
    }

    stats: Dict[str, int] = {
        "rewritten": 0,
        "approximated": 0,
        "dynamic_weight": 0,
        "normalized_weight": 0,
        "approx_current": 0,
        "approx_unknown": 0,
        "unsupported": 0,
        "companions": 0,
        "files": 0,
    }
    ctx = MixContext(resolutions, resolutions, stats)

    for path, text in files.items():
        blocks = _iter_decl_blocks(text)
        if not blocks:
            continue
        out_parts: List[str] = []
        last = 0
        for start, end in blocks:
            out_parts.append(text[last:start])
            content = text[start:end]
            decls = _parse_decls(content)
            new_decls: List[str] = []
            companions: List[str] = []
            for decl in decls:
                sp = _split_decl(decl)
                if sp is None:
                    new_decls.append(decl)
                    continue
                prop, raw_val = sp
                val, imp = _split_important(raw_val)
                vp = _var_parts(val)
                parsed = parse_color(val)

                new_val = val
                if "color-mix(" in val.lower():
                    new_val = _rewrite_value(val, ctx)
                new_decls.append(f"{prop}:{new_val}{imp}")

                if prop in companion_tokens and IDENT_RE.match(prop):
                    dr, dg, db, da = _default_rgb_expr(prop, resolutions.get(prop, (0, 0, 0, 1.0)))
                    if parsed is not None:
                        vals = {
                            "r": str(parsed[0]),
                            "g": str(parsed[1]),
                            "b": str(parsed[2]),
                            "a": _fmt_num(parsed[3]),
                        }
                        for k, v in vals.items():
                            companions.append(f"{_companion(prop, k)}:{v}{imp}")
                    elif vp is not None:
                        target, fb = vp
                        if target in companion_tokens:
                            tr, tg, tb, ta = _default_rgb_expr(
                                target, resolutions.get(target, (0, 0, 0, 1.0))
                            )
                            companions.append(
                                f"{_companion(prop, 'r')}:var({_companion(target, 'r')}, {tr}){imp}"
                            )
                            companions.append(
                                f"{_companion(prop, 'g')}:var({_companion(target, 'g')}, {tg}){imp}"
                            )
                            companions.append(
                                f"{_companion(prop, 'b')}:var({_companion(target, 'b')}, {tb}){imp}"
                            )
                            companions.append(
                                f"{_companion(prop, 'a')}:var({_companion(target, 'a')}, {ta}){imp}"
                            )
                        elif fb:
                            fb_color = parse_color(fb)
                            if fb_color is not None:
                                for k, v in (
                                    ("r", str(fb_color[0])),
                                    ("g", str(fb_color[1])),
                                    ("b", str(fb_color[2])),
                                    ("a", _fmt_num(fb_color[3])),
                                ):
                                    companions.append(f"{_companion(prop, k)}:{v}{imp}")

            if companions:
                stats["companions"] += len(companions)
                # Preserve a trailing newline/whitespace if present in source block.
                tail = ""
                body = ";".join(new_decls + companions)
                if content.endswith("\n"):
                    tail = "\n"
                content = body + ";" + tail
            else:
                content = ";".join(new_decls) + (";" if content.rstrip().endswith(";") and new_decls else "")

            out_parts.append(content)
            last = end
        out_parts.append(text[last:])
        new_text = "".join(out_parts)
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            stats["files"] += 1
    return stats


# ---------------------------------------------------------------------------
# Self test
# ---------------------------------------------------------------------------

def _self_test() -> None:
    assert parse_color("#fff") == (255, 255, 255, 1.0)
    assert parse_color("#11223380") == (17, 34, 51, 128 / 255.0)
    assert parse_color("rgba(1, 2, 3, 0.5)") == (1, 2, 3, 0.5)
    assert parse_color("transparent") == (0, 0, 0, 0.0)
    assert parse_color("red") is None

    ctx = MixContext(
        {"--fg-strong", "--bg-popup"},
        {"--fg-strong": (223, 225, 229, 1.0), "--bg-popup": (17, 18, 20, 1.0)},
        {"rewritten": 0, "approximated": 0, "dynamic_weight": 0, "normalized_weight": 0,
         "approx_current": 0, "approx_unknown": 0, "unsupported": 0, "companions": 0, "files": 0},
    )
    r, approx = ctx.lower("color-mix(in srgb, var(--fg-strong) 45%, transparent)")
    assert not approx and "--oi-fg-strong-r" in r and "calc(0.45" in r
    r2, approx2 = ctx.lower("color-mix(in srgb, var(--fg-strong) 12%, var(--bg-popup))")
    assert not approx2 and r2.startswith("rgb(calc(") and "--oi-bg-popup-r" in r2
    r3, _ = ctx.lower("color-mix(in srgb, red 50%, blue)")
    assert r3 == "transparent"

    # @supports preludes must not be rewritten; declarations must be.
    tmp = [
        ":root{--fg:#fff;--bg:#000}",
        ".a{color:color-mix(in srgb, var(--fg) 50%, transparent);width:1px}",
        "@supports (color: color-mix(in srgb, red 50%, blue)){.b{color:red}}",
    ]
    text = "\n".join(tmp)
    blocks = _iter_decl_blocks(text)
    assert len(blocks) == 3, blocks
    print("self-test OK")


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print("usage: patch-web-assets.py --self-test | <dist-dir>", file=sys.stderr)
        return 2
    if argv[1] == "--self-test":
        _self_test()
        return 0
    dist = Path(argv[1]).resolve()
    stats = patch_dist(dist)
    print(f"patched {dist}: files={stats['files']} rewritten={stats['rewritten']} "
          f"companions={stats['companions']} approximated={stats['approximated']} "
          f"dynamic_weight={stats['dynamic_weight']} approx_current={stats['approx_current']} "
          f"approx_unknown={stats['approx_unknown']} unsupported={stats['unsupported']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
