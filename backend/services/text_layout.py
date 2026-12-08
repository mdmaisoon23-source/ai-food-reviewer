"""Shaping-aware text measuring, wrapping, and fit-to-box layout.

Used to guarantee titles (and captions) never clip the frame, for any length
or script, including Tamil complex-script shaping.

- measure_text: true visual bounding box including stroke via
  ImageDraw.textbbox (shaping-aware when Pillow is built with libraqm).
- wrap_text: greedy word wrap (single-font measurement); a single token wider
  than the box is broken by grapheme cluster.
- fit_text_to_box: binary-searches the largest font size whose wrapped block
  fits the box. Measurement is run-aware (each Tamil/Latin run measured with
  its own font), so it stays consistent with render_fit() which draws per-run.
  Truncates with an ellipsis on a grapheme boundary as a last resort. Never
  returns a block that overflows the box.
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
    left_x, top_x, right_x, bottom_x = d.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return right_x - left_x, bottom_x - top_x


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
    lefts, tops, rights, bottoms = [], [], [], []
    for ln in lines:
        left_x, top_x, right_x, bottom_x = _textbbox_line(ln, font, stroke_width)
        lefts.append(left_x)
        tops.append(top_x)
        rights.append(right_x)
        bottoms.append(bottom_x)
    if not lines:
        return 0, 0, [], [], [], [], []
    widths = [right_x - left_x for left_x, right_x in zip(lefts, rights, strict=False)]
    heights = [bottom_x - top_x for top_x, bottom_x in zip(tops, bottoms, strict=False)]
    block_w = max(widths)
    gap = int(font.size * line_spacing) if hasattr(font, "size") else int(10 * line_spacing)
    cum_y = []
    y = 0
    for h in heights:
        cum_y.append(y)
        y += h + gap
    block_h = y - gap if heights else 0
    return block_w, block_h, widths, heights, lefts, tops, cum_y


def _run_aware_line_bbox(text: str, size: int, stroke_width: int) -> tuple[int, int, int, int]:
    """Combined visual bbox of `text` drawn per-run at `size` (each run with its
    script-appropriate font). Coordinates are relative to an origin of (0, 0)."""
    x = 0
    left_x = top_x = right_x = bottom_x = None
    tmp = Image.new("RGBA", (1, 1))
    d = ImageDraw.Draw(tmp)
    for kind, run in _runs(text):
        f = get_font(kind, size)
        run_left, run_top, run_right, run_bottom = d.textbbox((x, 0), run, font=f, stroke_width=stroke_width)
        if left_x is None:
            left_x, top_x, right_x, bottom_x = run_left, run_top, run_right, run_bottom
        else:
            left_x = min(left_x, run_left)
            top_x = min(top_x, run_top)
            right_x = max(right_x, run_right)
            bottom_x = max(bottom_x, run_bottom)
        x += int(f.getlength(run))
    return left_x, top_x, right_x, bottom_x


def _run_aware_block_metrics(lines, size, stroke_width, line_spacing):
    lefts, tops, rights, bottoms = [], [], [], []
    for ln in lines:
        left_x, top_x, right_x, bottom_x = _run_aware_line_bbox(ln, size, stroke_width)
        lefts.append(left_x)
        tops.append(top_x)
        rights.append(right_x)
        bottoms.append(bottom_x)
    if not lines:
        return 0, 0, [], [], [], [], []
    widths = [right_x - left_x for left_x, right_x in zip(lefts, rights, strict=False)]
    heights = [bottom_x - top_x for top_x, bottom_x in zip(tops, bottoms, strict=False)]
    block_w = max(widths)
    gap = int(size * line_spacing)
    cum_y = []
    y = 0
    for h in heights:
        cum_y.append(y)
        y += h + gap
    block_h = y - gap if heights else 0
    return block_w, block_h, widths, heights, lefts, tops, cum_y


def _wrap_run_aware(text: str, size: int, max_width: int, stroke_width: int,
                    max_lines: Optional[int]) -> list[str]:
    """Greedy wrap using run-aware widths; break over-wide tokens by grapheme."""
    if not text:
        return []
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        _, _, right_x, _ = _run_aware_line_bbox(trial, size, stroke_width)
        w = right_x  # origin x is 0, so right edge == width
        if w <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)

    final: list[str] = []
    for line in lines:
        _, _, right_x, _ = _run_aware_line_bbox(line, size, stroke_width)
        w = right_x
        if w <= max_width:
            final.append(line)
            continue
        clusters = _grapheme_clusters(line)
        buf = ""
        for cl in clusters:
            trial = f"{buf}{cl}"
            _, _, r2, _ = _run_aware_line_bbox(trial, size, stroke_width)
            tw = r2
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

    Measurement is run-aware (each script run measured with its own font) so
    the result stays consistent with render_fit(). Guarantees the returned
    block never overflows: if even min_size does not fit at max_lines, the
    text is truncated on a grapheme boundary with an ellipsis and re-fit until
    it fits. `font_path` is the primary font (used as the single-script font
    and fallback); mixed-script text is measured per-run.
    """
    box_w = max(1, int(box_w))
    box_h = max(1, int(box_h))
    min_size = max(1, int(min_size))
    max_size = max(min_size, int(max_size))
    stroke_width = max(0, int(stroke_width))
    inner_w = box_w - 2 * stroke_width

    def try_fit(size: int):
        lines = _wrap_run_aware(text, size, max(1, inner_w), stroke_width, max_lines)
        if not lines:
            fr = FitResult(text="", size=size, lines=[], width=0, height=0,
                           left=0, top=0, stroke_width=stroke_width, line_spacing=line_spacing)
            return fr, True
        block_w, block_h, widths, heights, lefts, tops, cum_y = _run_aware_block_metrics(
            lines, size, stroke_width, line_spacing)
        fr = FitResult(
            text=text, size=size, lines=lines, width=block_w, height=block_h,
            left=(box_w - block_w) // 2, top=(box_h - block_h) // 2,
            stroke_width=stroke_width, line_spacing=line_spacing,
            line_w=widths, line_h=heights, line_l=lefts, line_t=tops, line_cum_y=cum_y,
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
    for cl in clusters:
        trial = "".join(kept + [cl, ellipsis])
        trial_lines = _wrap_run_aware(trial, min_size, max(1, inner_w), stroke_width, max_lines)
        _, trial_h, *_ = _run_aware_block_metrics(trial_lines, min_size, stroke_width, line_spacing)
        if trial_h <= box_h:
            kept.append(cl)
        else:
            break
    final_text = "".join(kept) + ellipsis if kept else ellipsis
    lines = _wrap_run_aware(final_text, min_size, max(1, inner_w), stroke_width, max_lines)
    block_w, block_h, widths, heights, lefts, tops, cum_y = _run_aware_block_metrics(
        lines, min_size, stroke_width, line_spacing)
    return FitResult(
        text=final_text, size=min_size, lines=lines, width=block_w, height=block_h,
        left=(box_w - block_w) // 2, top=(box_h - block_h) // 2,
        stroke_width=stroke_width, line_spacing=line_spacing,
        line_w=widths, line_h=heights, line_l=lefts, line_t=tops, line_cum_y=cum_y,
    )


def title_font_path(text: str) -> str:
    """Pick the bundled font for a title: Tamil script -> Tamil font, else Latin."""
    return str(tamil_font_path() if is_tamil(text) else latin_font_path())


def render_fit(
    draw: ImageDraw.ImageDraw,
    box_x: int,
    box_y: int,
    fit: FitResult,
    fill,
    stroke_fill=(0, 0, 0),
) -> None:
    """Draw `fit` inside the box whose top-left is (box_x, box_y).

    Positions each line so its visual bounding box (incl. stroke and bearings)
    stays inside the fitted block; draws each run with its script-appropriate
    font so Tamil / mixed-script text never falls back to tofu.
    """
    from services.fonts import _runs, get_font

    for i, ln in enumerate(fit.lines):
        x = box_x + fit.left + (fit.width - fit.line_w[i]) // 2 - fit.line_l[i]
        y = box_y + fit.top + fit.line_cum_y[i] - fit.line_t[i]
        cx = x
        for kind, run in _runs(ln):
            f = get_font(kind, fit.size)
            draw.text(
                (cx, y), run, font=f, fill=fill,
                stroke_width=fit.stroke_width, stroke_fill=stroke_fill,
            )
            _, _, right_x, _ = f.getbbox(run)
            cx += int(f.getlength(run))
