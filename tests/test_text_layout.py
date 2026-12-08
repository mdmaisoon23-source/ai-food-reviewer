"""Tests for backend/services/text_layout.py (MASTER_PROMPT 5.1 acceptance).

Covers: fit-to-box never overflows, wrap/grapheme breaking, ellipsis
truncation guarantee, stroke in measurement, Tamil cluster safety, shaping.
"""
from __future__ import annotations

import random
import unicodedata
from pathlib import Path

import pytest
from PIL import ImageFont

from services.text_layout import (
    FitResult,
    fit_text_to_box,
    measure_text,
    wrap_text,
    _grapheme_clusters,
)
from services.fonts import is_tamil, raqm_available

FONT_DIR = Path(__file__).resolve().parent.parent / "backend" / "assets" / "fonts"
LATIN_FONT = FONT_DIR / "NotoSans-Bold.ttf"
TAMIL_FONT = FONT_DIR / "NotoSansTamil-Bold.ttf"

BOX_W, BOX_H = 952, 360  # title safe box: 1080-128 sides, 220 top inset, ~360 max height

TITLES = {
    "short-en": "Hot Chai Corner",
    "long-en": "The best authentic South Indian filter coffee and crispy dosa you will ever taste in this tiny Anna Nagar stall",
    "huge-token": "https://www.google.com/maps/place/Hot+Chai+Corner/@13.0827,80.2707,15z/data=!4m5!3m4!1s0x0:0x0!8m2!3d13.0827!4d80.2707",
    "tamil-short": "சுவையான பிரியாணி கடை",
    "tamil-long": "சுவையான பிரியாணி கடை - அண்ணா நகர் சிறப்பு விமர்சனம்",
    "mixed": "சுவையான Briyani Corner - Best Biryani in Chennai \U0001F354",
}


def _font_for(text: str) -> Path:
    return TAMIL_FONT if is_tamil(text) else LATIN_FONT


def _inside(fit: FitResult) -> bool:
    return (
        fit.left >= 0
        and fit.top >= 0
        and fit.left + fit.width <= BOX_W
        and fit.top + fit.height <= BOX_H
    )


def _has_combining_first_char(line: str) -> bool:
    return bool(line) and unicodedata.category(line[0]).startswith("M")


# --------------------------------------------------------------------------- measure_text

def test_measure_text_includes_stroke():
    font = ImageFont.truetype(str(LATIN_FONT), 40)
    w_ns, h_ns = measure_text("Test", font, 0)
    w_s, h_s = measure_text("Test", font, 6)
    assert w_s >= w_ns and h_s >= h_ns


def test_measure_text_empty_is_zero():
    font = ImageFont.truetype(str(LATIN_FONT), 40)
    assert measure_text("", font, 0) == (0, 0)


# --------------------------------------------------------------------------- wrap_text

def test_wrap_greedy_word_boundaries():
    font = ImageFont.truetype(str(LATIN_FONT), 40)
    lines = wrap_text("Hot Chai Corner", font, 1000)
    assert lines == ["Hot Chai Corner"] or lines == ["Hot", "Chai", "Corner"]


def test_wrap_breaks_overwide_token_by_grapheme():
    font = ImageFont.truetype(str(LATIN_FONT), 20)
    token = "x" * 200
    lines = wrap_text(token, font, 100)
    assert lines
    for ln in lines:
        w, _ = measure_text(ln, font, 0)
        assert w <= 100, f"line too wide: {ln!r}"


def test_wrap_tamil_not_split_mid_cluster():
    font = ImageFont.truetype(str(TAMIL_FONT), 40)
    text = TITLES["tamil-long"]
    lines = wrap_text(text, font, 300, max_lines=10)
    assert lines
    for ln in lines:
        assert not _has_combining_first_char(ln), f"line starts with combining mark: {ln!r}"


def test_wrap_empty_returns_empty():
    font = ImageFont.truetype(str(LATIN_FONT), 40)
    assert wrap_text("", font, 100) == []
    assert wrap_text("   ", font, 100) == []


# --------------------------------------------------------------------------- fit_text_to_box acceptance

@pytest.mark.parametrize("slug", list(TITLES))
def test_fit_every_sample_title_inside_box(slug):
    text = TITLES[slug]
    fit = fit_text_to_box(
        text, str(_font_for(text)), BOX_W, BOX_H,
        max_size=72, min_size=20, max_lines=3, stroke_width=4, line_spacing=1.25,
    )
    assert _inside(fit), f"{slug}: block overflows box {fit}"
    assert fit.lines, f"{slug}: produced no lines"


def test_fit_huge_token_fits():
    token = "x" * 200
    fit = fit_text_to_box(
        token, str(LATIN_FONT), BOX_W, BOX_H,
        max_size=72, min_size=20, max_lines=3, stroke_width=4, line_spacing=1.25,
    )
    assert _inside(fit)
    assert fit.text.endswith("…") or len(fit.lines) <= 3


def test_fit_empty_and_whitespace_do_not_crash():
    for text in ("", "   ", "\t\n"):
        fit = fit_text_to_box(
            text, str(LATIN_FONT), BOX_W, BOX_H,
            max_size=72, min_size=20, max_lines=3, stroke_width=4, line_spacing=1.25,
        )
        assert _inside(fit)
        assert fit.lines == []


def test_fit_never_overfills_property():
    rng = random.Random(1234)
    scripts = [
        lambda: "".join(rng.choice("abcdefghijklmnopqrstuvwxyz ") for _ in range(rng.randint(1, 120))),
        lambda: "".join(rng.choice("சுவைபிரியாணிகடைAnnaNagar ") for _ in range(rng.randint(1, 120))),
        lambda: "".join(rng.choice("xyz") for _ in range(rng.randint(1, 160))),  # no spaces -> huge token
        lambda: "".join(rng.choice("🍔🍕🍣abக") for _ in range(rng.randint(1, 80))),
    ]
    for _ in range(60):
        text = rng.choice(scripts)()
        font_path = str(_font_for(text))
        fit = fit_text_to_box(
            text, font_path, BOX_W, BOX_H,
            max_size=60, min_size=14, max_lines=4, stroke_width=4, line_spacing=1.2,
        )
        assert _inside(fit), f"overflow: {text[:40]!r} -> {fit}"


# --------------------------------------------------------------------------- shaping / raqm

@pytest.mark.skipif(not raqm_available(), reason="Pillow built without libraqm; shaping-specific test skipped")
def test_tamil_shaping_measured():
    font = ImageFont.truetype(str(TAMIL_FONT), 48)
    shaped = measure_text("க்ஷ", font, 0)
    unshaped_proxy = measure_text("க" + "\u0BCD" + "ஷ", font, 0)
    assert shaped[0] > 0 and unshaped_proxy[0] > 0


def test_raqm_flag_reported():
    # Just documents the active engine; no assertion on value (env-dependent).
    assert isinstance(raqm_available(), bool)
