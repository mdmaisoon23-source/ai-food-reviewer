"""Font resolution with Tamil support and bundled OFL fonts.

Mixed Tamil/Latin text is drawn run-by-run because Pillow has no automatic
font fallback. Open-license fonts are bundled under backend/assets/fonts/ so
Docker/Render/CI render identically without an extra network step; fontconfig
and the FONT_* / TITLE_FONT_PATH / TAMIL_FONT_PATH env vars still override.

Script detection: Tamil Unicode block U+0B80-U+0BFF.
Complex-script shaping: Pillow shapes Tamil correctly only when built with
libraqm (ImageFont.Layout.RAQM). Check features.check("raqm") and log the
active layout engine; surface it via font_info() for the /health endpoint.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from PIL import ImageDraw, ImageFont

log = logging.getLogger("afr.fonts")

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# Bundled defaults (all free to redistribute: Noto = SIL OFL, DejaVu = free).
_LATIN_BOLD = FONT_DIR / "NotoSans-Bold.ttf"
_LATIN_REGULAR = FONT_DIR / "NotoSans-Regular.ttf"
_TAMIL_BOLD = FONT_DIR / "NotoSansTamil-Bold.ttf"
_TAMIL_REGULAR = FONT_DIR / "NotoSansTamil-Regular.ttf"
_FALLBACK = FONT_DIR / "DejaVuSans-Bold.ttf"

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

# Existing env overrides (kept for backward compat) plus the MASTER_PROMPT
# optional overrides. Priority: explicit override -> bundled default.
_LATIN_ENV = ("TITLE_FONT_PATH", "FONT_LATIN")
_TAMIL_ENV = ("TAMIL_FONT_PATH", "FONT_TAMIL")


def _env_path(names, default: Path) -> Path:
    for name in names:
        value = os.getenv(name)
        if value and Path(value).exists():
            return Path(value)
    return default


def tamil_font_path() -> Path:
    return _env_path(_TAMIL_ENV, _TAMIL_BOLD if _TAMIL_BOLD.exists() else _FALLBACK)


def latin_font_path() -> Path:
    return _env_path(_LATIN_ENV, _LATIN_BOLD if _LATIN_BOLD.exists() else _FALLBACK)


def fallback_font_path() -> Path:
    return _FALLBACK if _FALLBACK.exists() else latin_font_path()


def is_tamil(text: str) -> bool:
    return bool(_TAMIL_RE.search(text))


def raqm_available() -> bool:
    from PIL import features

    return bool(features.check("raqm"))


LAYOUT_ENGINE = "raqm" if raqm_available() else "basic"
log.info(
    "font layout engine=%s raqm=%s latin=%s tamil=%s fallback=%s",
    LAYOUT_ENGINE,
    raqm_available(),
    latin_font_path(),
    tamil_font_path(),
    fallback_font_path(),
)


def font_info() -> dict:
    """Info safe to expose in /health (no secrets, no filesystem secrets)."""
    return {
        "layout_engine": LAYOUT_ENGINE,
        "raqm": raqm_available(),
        "latin_font": str(latin_font_path()),
        "tamil_font": str(tamil_font_path()),
        "fallback_font": str(fallback_font_path()),
        "fonts_bundled": _LATIN_BOLD.exists() and _TAMIL_BOLD.exists(),
    }


def _fc_match(pattern: str) -> str | None:
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}|%{family}", pattern],
            capture_output=True, text=True, timeout=5,
        ).stdout
        path, _, family = out.partition("|")
        want = pattern.split(":")[0].lower()
        if path and Path(path).exists() and want.split()[0] in family.lower():
            return path
    except Exception:
        pass
    return None


@lru_cache(maxsize=None)
def _font_path(kind: str) -> Path:
    if kind == "tamil":
        p = tamil_font_path()
    else:
        p = latin_font_path()
    if p.exists():
        return p
    fb = fallback_font_path()
    if fb.exists():
        return fb
    # Last resort: fontconfig candidates (keeps behaviour when fonts are not bundled).
    cands = _TAMIL_CANDIDATES if kind == "tamil" else _LATIN_CANDIDATES
    for pat in cands:
        matched = _fc_match(pat)
        if matched:
            return Path(matched)
    for f in _FALLBACK_FILES:
        if Path(f).exists():
            return Path(f)
    raise RuntimeError(
        "No usable TrueType font found. Bundle fonts under backend/assets/fonts/, "
        "install fonts-lohit-taml and fonts-dejavu-core, or set FONT_LATIN/FONT_TAMIL."
    )


_TAMIL_CANDIDATES = [
    "Noto Sans Tamil:bold", "Lohit Tamil", "Noto Sans Tamil", "FreeSans", "Latha", "Nirmala UI",
]
_LATIN_CANDIDATES = ["Noto Sans:bold", "DejaVu Sans:bold", "Liberation Sans:bold", "FreeSans:bold"]
_FALLBACK_FILES = [
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


@lru_cache(maxsize=64)
def get_font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(_font_path(kind)), int(size))


def _runs(text: str) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    for ch in text:
        kind = "tamil" if _TAMIL_RE.match(ch) else "latin"
        if ch.isspace() and runs:
            kind = runs[-1][0]
        if runs and runs[-1][0] == kind:
            runs[-1] = (kind, runs[-1][1] + ch)
        else:
            runs.append((kind, ch))
    return runs


def text_width(text: str, size: int, stroke_width: int = 0) -> int:
    """Visual width of `text` at `size`, including stroke, summed per run."""
    total = 0
    for kind, run in _runs(text):
        f = get_font(kind, size)
        _, _, r, _ = f.getbbox(run) if hasattr(f, "getbbox") else (0, 0, 0, 0)
        # FreeTypeFont.getbbox returns (left, top, right, bottom) incl. bearings; stroke not included.
        total += int(f.getlength(run))
    if stroke_width:
        total += 2 * stroke_width
    return total


def draw_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: int,
    fill,
    stroke_width: int = 0,
    stroke_fill=(0, 0, 0),
    anchor_center: bool = False,
) -> int:
    x, y = xy
    if anchor_center:
        x -= text_width(text, size, stroke_width) // 2
    for kind, run in _runs(text):
        f = get_font(kind, size)
        draw.text((x, y), run, font=f, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)
        _, _, r, _ = f.getbbox(run)
        x += int(f.getlength(run))
    return x


def wrap_text(text: str, size: int, max_width: int, stroke_width: int = 0) -> list[str]:
    """Greedy word wrap. A single token wider than max_width is kept whole
    (callers that need guaranteed fit should use text_layout.fit_text_to_box)."""
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if text_width(trial, size, stroke_width) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines
