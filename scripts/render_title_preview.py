"""Render title-only frames to reproduce and verify the title-clipping bug.

Usage (from repo root):
    python scripts/render_title_preview.py          # before-images (buggy path)
    python scripts/render_title_preview.py --after  # after-images (text_layout path)

Saves PNGs to docs/images/ (and a temp copy under /tmp/afr_title_preview).
Each frame is the 9:16 intro title zone drawn exactly as video_assembler.py does,
with a red safe-area outline so clipping is visible at a glance.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "backend") not in sys.path:
    sys.path.insert(0, str(REPO / "backend"))

from PIL import Image, ImageDraw  # noqa: E402

from services.fonts import draw_text, wrap_text  # noqa: E402

try:  # text_layout may not exist yet (before-images run first)
    from services.text_layout import fit_text_to_box  # noqa: F401
    HAVE_LAYOUT = True
except Exception:  # pragma: no cover - exercised only before text_layout exists
    HAVE_LAYOUT = False

# Frame spec: 9:16. video_assembler.py uses VIDEO_WIDTH x VIDEO_HEIGHT rounded to even.
W, H = 1080, 1920
BG = (18, 24, 32)  # deep intro-sky-ish background

# Safe-area constants (MASTER_PROMPT 5.1): top inset >= 220 px, side margins >= 64 px.
TOP_INSET = 220
SIDE_MARGIN = 64
TITLE_BOX_TOP = TOP_INSET
TITLE_BOX_BOTTOM = TOP_INSET + 360  # max title height ~360 px
TITLE_BOX_LEFT = SIDE_MARGIN
TITLE_BOX_RIGHT = W - SIDE_MARGIN

SAMPLES = [
    ("short-en", "Hot Chai Corner"),
    ("long-en", "The best authentic South Indian filter coffee and crispy dosa you will ever taste in this tiny Anna Nagar stall"),
    ("huge-token", "https://www.google.com/maps/place/Hot+Chai+Corner/@13.0827,80.2707,15z/data=!4m5!3m4!1s0x0:0x0!8m2!3d13.0827!4d80.2707"),
    ("tamil-short", "சுவையான பிரியாணி கடை"),
    ("tamil-long", "சுவையான பிரியாணி கடை - அண்ணா நகர் சிறப்பு விமர்சனம்"),
    ("mixed", "சுவையான Briyani Corner - Best Biryani in Chennai \U0001F354"),
]


def _draw_safe_area(d: ImageDraw.ImageDraw) -> None:
    d.rectangle(
        [TITLE_BOX_LEFT, TITLE_BOX_TOP, TITLE_BOX_RIGHT, TITLE_BOX_BOTTOM],
        outline=(255, 0, 0, 220), width=3,
    )
    d.text((TITLE_BOX_LEFT + 8, TITLE_BOX_TOP + 8), "TITLE SAFE AREA", fill=(255, 0, 0, 220))


def render_before(title: str, out: Path) -> None:
    """Current buggy path: wrap to max 2 lines, fixed font S(44), width W - S(100)."""
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    size = 44
    lines = wrap_text(title, size, W - 100)[:2]
    yy = 210
    for ln in lines:
        draw_text(d, (W // 2, yy), ln, size, (255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0), anchor_center=True)
        yy += 58
    _draw_safe_area(d)
    img.save(out)


def render_after(title: str, out: Path) -> None:
    """Fixed path: fit_text_to_box inside the title safe box, vertical+horizontal center."""
    from services.text_layout import fit_text_to_box  # noqa: F811
    from services.fonts import get_font

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    box = (TITLE_BOX_LEFT, TITLE_BOX_TOP, TITLE_BOX_RIGHT - TITLE_BOX_LEFT, TITLE_BOX_BOTTOM - TITLE_BOX_TOP)
    fit = fit_text_to_box(
        title,
        "backend/assets/fonts/NotoSans-Bold.ttf",
        box_w=box[2], box_h=box[3],
        max_size=72, min_size=20, max_lines=3, stroke_width=4, line_spacing=1.25,
    )
    f = get_font("latin", fit.size)
    # naive per-script font pick: use tamil font if any tamil char else latin
    import re
    _TAMIL = re.compile(r"[\u0B80-\u0BFF]")
    kind = "tamil" if _TAMIL.search(title) else "latin"
    f = get_font(kind, fit.size)
    y = fit.top
    for ln in fit.lines:
        bbox = d.textbbox((0, 0), ln, font=f, stroke_width=fit.stroke_width, stroke_fill=(0, 0, 0))
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        x = fit.left + (fit.width - tw) // 2 - bbox[0]
        draw_text(d, (x, y - bbox[1]), ln, fit.size, (255, 255, 255),
                  stroke_width=fit.stroke_width, stroke_fill=(0, 0, 0))
        y += int(fit.size * fit.line_spacing)
    _draw_safe_area(d)
    img.save(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", action="store_true", help="render with the text_layout fix")
    args = ap.parse_args()

    docs_img = REPO / "docs" / "images"
    docs_img.mkdir(parents=True, exist_ok=True)
    tmp = Path("/tmp/afr_title_preview")
    tmp.mkdir(parents=True, exist_ok=True)

    if args.after and not HAVE_LAYOUT:
        print("text_layout not available yet; run before-images first.", file=sys.stderr)
        sys.exit(2)

    for slug, title in SAMPLES:
        suffix = "after" if args.after else "before"
        out = docs_img / f"title_{slug}_{suffix}.png"
        (render_after if args.after else render_before)(title, out)
        tmp_out = tmp / f"title_{slug}_{suffix}.png"
        Image.open(out).save(tmp_out)
        print(f"wrote {out}  ({title[:40]!r})")


if __name__ == "__main__":
    main()
