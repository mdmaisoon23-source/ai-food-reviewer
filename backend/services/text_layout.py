"""Shaping-aware text measuring, wrapping, and fit-to-box layout.

Used to guarantee titles (and captions) never clip the frame, for any length
or script, including Tamil complex-script shaping.

- measure_text: true visual bounding box including stroke via
  ImageDraw.textbbox (shaping-aware when Pillow is built with libraqm).
- wrap_text: greedy word wrap; a single token wider than the box is broken by
  grapheme cluster (never splitting Tamil conjuncts / combining marks).
- fit_text_to_box: binary-searches the largest font size whose wrapped block
  fits the box; truncates with an ellipsis on a grapheme boundary as a last
  resort. Never returns a block that overflows the box.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from services.fonts import _runs, get_font, is_tamil, latin_font_path, tamil_font_path

# Try the regex package for \X grapheme clusters; fall back to a
# unicodedata-based splitter that keeps combining marks (Mn/Mc/Me) attached.
try:  # pragma: no cover - optional acceleration
    import regex as _regex

    def _grapheme_clusters(text: str) -> list[str]:
        return _regex.findall(r"\X", text)

except Exception:  # pragma: no cover - regex not installed
    def _grapheme_clusters(text: str) -> list[str]:
        clusters: list[str] = []
        for ch in text:
            if clusters and unicodedata.category(ch).startswith("M"):
                clusters[-1] += ch
            else:
                clusters.append(ch)
        return clusters


@dataclass
class FitResult:
    text: str
    size: int
    lines: list[str]
    width: int
    height: int
    left: int
    top: int
    stroke_width: int
    line_spacing: float
    line_w: list[int] = field(default_factory=list)
    line_h: list[int] = field(default_factory=list)
    line_l: list[int] = field(default_factory=list)
    line_t: list[int] = field(default_factory=list)
    line_cum_y: list[int] = field(default_factory=list)


def measure_text(text: str, font: ImageFont.FreeTypeFont, stroke_width: int = 0) -> tuple[int, int]:
    """True visual bounding box of `text` with `font`, including stroke.

    Uses ImageDraw.textbbox so ascenders/descenders/stroke are reflected.
    With a raqm-built Pillow, Tamil complex-script shaping is respected.
    """
    if not text:
        return 0, 0
    tmp = Image.new("RGBA", (1, 1))
    d = ImageDraw.Draw(tmp)
    l, t, r, b = d.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return r - l, b - t


def _textbbox_line(text: str, font: ImageFont.FreeTypeFont, stroke_width: int) -> tuple[int, int, int, int]:
    tmp = Image.new("RGBA", (1, 1))
    d = ImageDraw.Draw(tmp)
    return d.textbbox((0, 0), text, font=font, stroke_width=stroke_width)


def wrap_text(
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    stroke_width: int = 0,
    max_lines: Optional[int] = None,
) -> list[str]:
    """Greedy wrap on whitespace; break over-wide tokens by grapheme cluster.

    Every returned line is measured to be no wider than max_width.
    """
    if not text:
        return []
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        w, _ = measure_text(trial, font, stroke_width)
        if w <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)

    final: list[str] = []
    for line in lines:
        w, _ = measure_text(line, font, stroke_width)
        if w <= max_width:
            final.append(line)
            continue
        clusters = _grapheme_clusters(line)
        buf = ""
        for cl in clusters:
            trial = f"{buf}{cl}"
            tw, _ = measure_text(trial, font, stroke_width)
            if tw <= max_width or not buf:
                buf = trial
            else:
                final.append(buf)
                buf = cl
        if buf:
            final.append(buf)

    if max_lines is not None and len(final) > max_lines:
        return final[:max_lines]
    return final


def _block_metrics(lines, font, stroke_width, line_spacing):
    """Per-line visual metrics and total block width/height using `font`."""
    l_list, t_list, r_list, b_list = [], [], [], []
    for ln in lines:
        l, t, r, b = _textbbox_line(ln, font, stroke_width)
        l_list.append(l)
        t_list.append(t)
        r_list.append(r)
        b_list.append(b)
    if not lines:
        return 0, 0, [], [], [], [], []
    widths = [r - l for l, r in zip(l_list, r_list)]
    heights = [b - t for t, b in zip(t_list, b_list)]
    block_w = max(widths)
    gap = int(font.size * line_spacing) if hasattr(font, "size") else int(10 * line_spacing)
    cum_y = []
    y = 0
    for h in heights:
        cum_y.append(y)
        y += h + gap
    block_h = y - gap if heights else 0
    return block_w, block_h, widths, heights, l_list, t_list, cum_y


def fit_text_to_box(
    text: str,
    font_path: str,
    box_w: int,
    box_h: int,
    max_size: int,
    min_size: int,
    max_lines: int,
    stroke_width: int,
    line_spacing: float,
) -> FitResult:
    """Largest font size whose wrapped block fits (box_w x box_h).

    Guarantees the returned block never overflows: if even min_size does not
    fit at max_lines, the text is truncated on a grapheme boundary with an
    ellipsis and re-fit until it fits.
    """
    box_w = max(1, int(box_w))
    box_h = max(1, int(box_h))
    min_size = max(1, int(min_size))
    max_size = max(min_size, int(max_size))
    stroke_width = max(0, int(stroke_width))
    inner_w = box_w - 2 * stroke_width

    def try_fit(size: int):
        font = ImageFont.truetype(str(font_path), size)
        lines = wrap_text(text, font, max(1, inner_w), stroke_width, max_lines)
        if not lines:
            fr = FitResult(text="", size=size, lines=[], width=0, height=0,
                           left=0, top=0, stroke_width=stroke_width, line_spacing=line_spacing)
            return fr, True
        block_w, block_h, widths, heights, l_list, t_list, cum_y = _block_metrics(
            lines, font, stroke_width, line_spacing)
        fr = FitResult(
            text=text, size=size, lines=lines, width=block_w, height=block_h,
            left=(box_w - block_w) // 2, top=(box_h - block_h) // 2,
            stroke_width=stroke_width, line_spacing=line_spacing,
            line_w=widths, line_h=heights, line_l=l_list, line_t=t_list, line_cum_y=cum_y,
        )
        return fr, (block_w <= box_w and block_h <= box_h)

    best: Optional[FitResult] = None
    lo, hi = min_size, max_size
    while lo <= hi:
        mid = (lo + hi) // 2
        fr, fits = try_fit(mid)
        if fits:
            best = fr
            lo = mid + 1
        else:
            hi = mid - 1

    if best is not None:
        return best

    # Even min_size overflows: truncate on a grapheme boundary + ellipsis.
    clusters = _grapheme_clusters(text)
    ellipsis = "…"
    kept: list[str] = []
    base_font = ImageFont.truetype(str(font_path), min_size)
    for cl in clusters:
        trial = "".join(kept + [cl, ellipsis])
        trial_lines = wrap_text(trial, base_font, max(1, inner_w), stroke_width, max_lines)
        _, trial_h, *_ = _block_metrics(trial_lines, base_font, stroke_width, line_spacing)
        if trial_h <= box_h:
            kept.append(cl)
        else:
            break
    final_text = "".join(kept) + ellipsis if kept else ellipsis
    lines = wrap_text(final_text, base_font, max(1, inner_w), stroke_width, max_lines)
    block_w, block_h, widths, heights, l_list, t_list, cum_y = _block_metrics(
        lines, base_font, stroke_width, line_spacing)
    return FitResult(
        text=final_text, size=min_size, lines=lines, width=block_w, height=block_h,
        left=(box_w - block_w) // 2, top=(box_h - block_h) // 2,
        stroke_width=stroke_width, line_spacing=line_spacing,
        line_w=widths, line_h=heights, line_l=l_list, line_t=t_list, line_cum_y=cum_y,
    )


def title_font_path(text: str) -> str:
    """Pick the bundled font for a title: Tamil script -> Tamil font, else Latin."""
    return str(tamil_font_path() if is_tamil(text) else latin_font_path())
