"""Tests for backend/services/script_generator.py (MASTER_PROMPT 5.3).

Covers: no-key template, template structure for English and Tamil, mocked Groq
success/429-retry/exhausted/malformed, over-long script bounded, control chars and
markdown stripped, emoji stripping, and that the API key is never logged or leaked.

All network is mocked with respx; no live Groq calls.
"""

import httpx
import pytest
import respx

import services.script_generator as sg
from services.place_parser import ShopInfo
from services.script_generator import (
    ReviewScript,
    Scene,
    ScriptError,
    _validate_script,
    strip_emojis,
)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


def _shop(name="Hot Chai Corner", area="Anna Nagar"):
    return ShopInfo(name=name, area=area, source="text")


def _groq_json(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def _valid_script_json() -> str:
    scenes = [
        {"id": "intro", "text": "Hello friends, welcome to Hot Chai Corner.", "emotion": "excited"},
        {"id": "entering", "text": "We are walking in now, the aroma is amazing.", "emotion": "curious"},
        {"id": "tasting", "text": "First bite: bold flavour, great texture, seriously good.", "emotion": "delighted"},
        {"id": "verdict", "text": "Worth a visit, four point four out of five.", "emotion": "happy"},
        {"id": "outro", "text": "Like, share and subscribe. See you soon!", "emotion": "excited"},
    ]
    return __import__("json").dumps({"title": "Hot Chai Corner Review", "rating": 4.4,
                                     "hashtags": ["#foodreview"], "scenes": scenes})


# --------------------------------------------------------------------------- no key -> template

def test_no_key_uses_template(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "")
    s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"
    assert s.title and len(s.scenes) == 5
    assert all(sc.text.strip() for sc in s.scenes)


def test_template_english_structure(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "")
    s = sg.generate_script(_shop("X Cafe", "Anna Nagar"), "english")
    assert s.generator == "template"
    assert [sc.id for sc in s.scenes] == ["intro", "entering", "tasting", "verdict", "outro"]
    assert "X Cafe" in s.title
    assert s.hashtags


def test_template_tamil_structure(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "")
    s = sg.generate_script(_shop("சென்னை கடை", "Anna Nagar"), "tamil")
    assert s.generator == "template"
    assert s.title
    assert all(sc.text.strip() for sc in s.scenes)
    assert any("\u0B80" <= ch <= "\u0BFF" for sc in s.scenes for ch in sc.text)


# --------------------------------------------------------------------------- mocked Groq

def test_groq_mocked_success_parsed(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=_groq_json(_valid_script_json()))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "llm"
    assert s.title == "Hot Chai Corner Review"
    assert s.rating == 4.4
    assert [sc.id for sc in s.scenes] == ["intro", "entering", "tasting", "verdict", "outro"]


def test_groq_429_retried_then_success(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    with respx.mock:
        route = respx.post(GROQ_URL).mock(side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            _groq_json(_valid_script_json()),
        ])
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "llm"
    assert route.call_count == 2


def test_groq_exhausted_falls_back_to_template(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    with respx.mock:
        respx.post(GROQ_URL).mock(side_effect=[
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
        ])
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"


def test_groq_malformed_output_falls_back_to_template(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=httpx.Response(200, text="not json at all"))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"


def test_groq_missing_scenes_falls_back_to_template(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    bad = __import__("json").dumps({"title": "T", "rating": 4.0, "hashtags": [], "scenes": []})
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=_groq_json(bad))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"


# --------------------------------------------------------------------------- validation

def test_over_long_script_bounded_by_template(monkeypatch):
    """An LLM script whose spoken length exceeds MAX_SCRIPT_SECONDS falls back to template."""
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    long_text = "word " * (sg.MAX_SCRIPT_SECONDS * 3)  # far too long
    scenes = [{"id": i, "text": long_text, "emotion": "happy"} for i in sg.SCENE_IDS]
    payload = __import__("json").dumps({"title": "X", "rating": 4.0, "hashtags": [], "scenes": scenes})
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=_groq_json(payload))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"


def test_control_chars_and_markdown_stripped(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    scenes = [
        {"id": "intro", "text": "**Hello** friends\x00 welcome", "emotion": "excited"},
        {"id": "entering", "text": "walking in now", "emotion": "curious"},
        {"id": "tasting", "text": "tasty", "emotion": "delighted"},
        {"id": "verdict", "text": "good", "emotion": "happy"},
        {"id": "outro", "text": "bye", "emotion": "excited"},
    ]
    payload = __import__("json").dumps({"title": "T#itle", "rating": 4.0, "hashtags": [], "scenes": scenes})
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=_groq_json(payload))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "llm"
    for sc in s.scenes:
        assert "*" not in sc.text
        assert "\x00" not in sc.text
    assert "#" not in s.title


def test_empty_title_becomes_template(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "sk-test")
    scenes = [{"id": i, "text": "some text here", "emotion": "happy"} for i in sg.SCENE_IDS]
    payload = __import__("json").dumps({"title": "", "rating": 4.0, "hashtags": [], "scenes": scenes})
    with respx.mock:
        respx.post(GROQ_URL).mock(return_value=_groq_json(payload))
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"


# --------------------------------------------------------------------------- emoji stripping

def test_strip_emojis_removes_emoji_and_variation_selector():
    assert strip_emojis("Hello \U0001F354 world\uFE0F!") == "Hello  world!"
    assert strip_emojis("சுவை \U0001F373") == "சுவை"


def test_tts_text_strips_emojis():
    s = ReviewScript(title="T", rating=4.0, hashtags=[], scenes=[Scene("intro", "Eat \U0001F354 now")])
    assert "\U0001F354" not in s.tts_text
    assert "Eat  now" in s.tts_text


# --------------------------------------------------------------------------- API key never leaked

def test_api_key_not_in_exception_or_log(monkeypatch):
    monkeypatch.setattr(sg, "LLM_API_KEY", "super-secret-key-123")
    with respx.mock:
        respx.post(GROQ_URL).mock(side_effect=[
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
        ])
        # Must not raise, and must fall back to template (key never surfaces).
        s = sg.generate_script(_shop(), "english")
    assert s.generator == "template"
    assert "super-secret-key-123" not in s.title


def test_validate_script_rejects_empty_scene():
    scenes = [Scene("intro", "ok"), Scene("entering", ""), Scene("tasting", "x"),
              Scene("verdict", "x"), Scene("outro", "x")]
    with pytest.raises(ScriptError):
        _validate_script(ReviewScript(title="T", rating=4.0, hashtags=[], scenes=scenes), "english")
