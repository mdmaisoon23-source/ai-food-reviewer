"""Vlogger-style food review script generation.

Uses any OpenAI-compatible chat endpoint (Groq free tier by default). If no API key is
configured or the call fails, a built-in template script is used so the pipeline still runs.

Hardening (MASTER_PROMPT 5.3):
- Groq call is retried with exponential backoff + jitter via services.retry on 429/5xx
  and timeouts, honoring Retry-After.
- Every script (LLM or template) is validated: required fields, bounded title, spoken
  length within the target duration, no empty scenes, control characters stripped.
- Template fallback activates on no key, LLM error after retries, malformed output, or
  validation failure. The API key is never logged.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Optional

import httpx

from config import (
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    MAX_SCRIPT_SECONDS,
    STEP_MAX_RETRIES,
)
from services.place_parser import ShopInfo
from services.retry import RetryExhaustedError, retry

SCENE_IDS = ["intro", "entering", "tasting", "verdict", "outro"]

# Speaking rate (words per second) used to bound total spoken length.
WORDS_PER_SECOND = {"english": 2.5, "tamil": 2.0}

LANGUAGE_RULES = {
    "tamil": (
        "Write ALL narration in natural spoken Chennai/Tamil Nadu Tamil using Tamil script (தமிழ்). "
        "Casual street-vlogger tone, a few common English words mixed in (super, taste, review, shop) are fine, "
        "but written in Tamil script too."
    ),
    "english": (
        "Write ALL narration in energetic Indian-English vlogger style. Short punchy sentences. "
        "Light local flavour (e.g. 'macha', 'semma') is fine but keep it readable."
    ),
}

SYSTEM_PROMPT = """You are the scriptwriter for a high-energy street-food YouTube Shorts vlogger.
You write a first-person vlog narration for a clearly AI-GENERATED character who "visits" a food shop.

Hard rules:
- Output ONLY valid JSON, no markdown fences.
- Do NOT invent hard facts about the real shop: no made-up prices, awards, owner names, hygiene claims,
  opening hours or health claims. Describe flavour, texture, aroma and vibe in general, enthusiastic terms.
- Only name dishes the user listed. If none were listed, talk about "the signature items" in general terms.
- Keep total spoken length around {target_words} words (about {seconds} seconds).
- Tone: casual, enthusiastic, descriptive, talks directly to the camera ("guys", "friends"), reacts while eating.
- Never claim to be a real person who really ate the food."""

USER_PROMPT = """Shop: {name}
Area: {area}
Dishes to feature: {dishes}
{language_rule}

Return JSON exactly in this shape:
{{
  "title": "catchy video title under 70 characters",
  "rating": 4.3,
  "hashtags": ["#foodreview", "#streetfood"],
  "scenes": [
    {{"id": "intro",    "text": "hook + greet the viewers + introduce the shop and area (2-3 sentences)", "emotion": "excited"}},
    {{"id": "entering", "text": "walking in, first look at the place, ordering (2 sentences)", "emotion": "curious"}},
    {{"id": "tasting",  "text": "first bite reactions, texture, spice, aroma, comparing dishes (4-5 sentences)", "emotion": "delighted"}},
    {{"id": "verdict",  "text": "honest verdict, one small suggestion, rating out of 5 (2-3 sentences)", "emotion": "happy"}},
    {{"id": "outro",    "text": "call to action: like, share, subscribe, tell us where to go next (1-2 sentences)", "emotion": "excited"}}
  ]
}}"""

_LLM_TRANSIENT_STATUS = (429, 500, 502, 503, 504)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MARKDOWN_RE = re.compile(r"[\*_`#~]+")
_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001F9FF\U0001FA00-\U0001FA6F\U0001FA70-\U0001FAFF"
    r"\U00002700-\U000027BF\U00002600-\U000026FF\uFE0F]"
)


class ScriptError(Exception):
    """Raised when script generation or validation is exhausted; caller uses the template."""


class TransientLLMError(Exception):
    """LLM returned a retryable status (429/5xx); carries Retry-After."""

    def __init__(self, status_code: int, retry_after: Optional[float] = None, response=None):
        self.status_code = status_code
        self.retry_after = retry_after
        self.response = response
        super().__init__(f"LLM transient {status_code}")


@dataclass
class Scene:
    id: str
    text: str
    emotion: str = "happy"


@dataclass
class ReviewScript:
    title: str
    rating: float
    hashtags: list[str]
    scenes: list[Scene]
    generator: str = "llm"

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def full_text(self) -> str:
        return " ".join(s.text for s in self.scenes)

    @property
    def tts_text(self) -> str:
        """Full narration with emojis stripped, safe to send to any TTS engine."""
        return strip_emojis(self.full_text)


def strip_emojis(text: str) -> str:
    """Remove emoji glyphs and variation selectors so TTS engines never choke on them."""
    return _EMOJI_RE.sub("", text or "").strip()


def _sanitize(text: str) -> str:
    """Remove control characters and markdown so output never breaks TTS or captions."""
    text = _CONTROL_RE.sub(" ", text or "")
    text = _MARKDOWN_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _retry_after(resp) -> Optional[float]:
    try:
        return float(resp.headers.get("Retry-After", "") or "")
    except (TypeError, ValueError):
        return None


def generate_script(shop: ShopInfo, language: str, dishes: str = "") -> ReviewScript:
    language = language if language in LANGUAGE_RULES else "tamil"
    if not LLM_API_KEY:
        return _template_script(shop, language, dishes)
    try:
        script = _llm_script(shop, language, dishes)
        script = _validate_script(script, language)
        script.generator = "llm"
        return script
    except Exception:  # noqa: BLE001 - any LLM failure -> template, no key leaked
        print("[script_generator] LLM unavailable or returned invalid output; using template script")
        return _template_script(shop, language, dishes)


def _validate_script(script: ReviewScript, language: str) -> ReviewScript:
    """Return a sanitized, box-safe script, or raise ScriptError so the template is used."""
    if not script.title or not script.title.strip():
        raise ScriptError("script has no title")
    title = _sanitize(script.title.strip())[:90]
    if not title:
        raise ScriptError("script title is empty after sanitization")

    if not script.scenes:
        raise ScriptError("script has no scenes")
    scene_by_id = {s.id: s for s in script.scenes}
    missing = [i for i in SCENE_IDS if i not in scene_by_id]
    if missing:
        raise ScriptError(f"script missing scenes: {missing}")

    cleaned_scenes: list[Scene] = []
    for sid in SCENE_IDS:
        s = scene_by_id[sid]
        text = _sanitize(str(s.text)).strip()
        if not text:
            raise ScriptError(f"scene {sid} has no text")
        cleaned_scenes.append(Scene(id=sid, text=text, emotion=s.emotion or "happy"))

    try:
        rating = max(0.0, min(5.0, float(script.rating)))
    except (TypeError, ValueError):
        rating = 4.2
    hashtags = [t for t in (script.hashtags or []) if str(t).strip()][:8] or ["#foodreview", "#streetfood"]

    full_text = " ".join(s.text for s in cleaned_scenes)
    rate = WORDS_PER_SECOND.get(language, 2.5)
    estimated_sec = len(full_text.split()) / max(rate, 0.5)
    if estimated_sec > MAX_SCRIPT_SECONDS:
        raise ScriptError(f"script too long: {estimated_sec:.0f}s > {MAX_SCRIPT_SECONDS}s")

    return ReviewScript(
        title=title, rating=round(rating, 1), hashtags=hashtags,
        scenes=cleaned_scenes, generator=script.generator,
    )


# --------------------------------------------------------------------------- LLM
def _llm_script(shop: ShopInfo, language: str, dishes: str) -> ReviewScript:
    seconds = min(MAX_SCRIPT_SECONDS, 60)
    target_words = int(seconds * (2.1 if language == "english" else 1.6))
    payload = {
        "model": LLM_MODEL,
        "temperature": 0.85,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT.format(target_words=target_words, seconds=seconds)},
            {
                "role": "user",
                "content": USER_PROMPT.format(
                    name=shop.name,
                    area=shop.area or "not specified",
                    dishes=dishes or "not specified",
                    language_rule=LANGUAGE_RULES[language],
                ),
            },
        ],
    }
    url = f"{LLM_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"}

    def attempt() -> str:
        resp = httpx.post(url, headers=headers, json=payload, timeout=60)
        if resp.status_code in _LLM_TRANSIENT_STATUS:
            raise TransientLLMError(resp.status_code, retry_after=_retry_after(resp), response=resp)
        if resp.status_code == 400:
            # Existing behaviour: retry once without response_format.
            lite = dict(payload)
            lite.pop("response_format", None)
            resp2 = httpx.post(url, headers=headers, json=lite, timeout=60)
            if resp2.status_code >= 400:
                resp2.raise_for_status()  # non-transient: not retried
            return resp2.json()["choices"][0]["message"]["content"]
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    try:
        content = retry(
            attempt,
            attempts=STEP_MAX_RETRIES + 1,
            base_delay=1.0,
            max_delay=8.0,
            jitter=True,
            retry_on=(TransientLLMError, httpx.RequestError),
            retry_after_from=lambda exc: getattr(exc, "retry_after", None),
        )
    except RetryExhaustedError as exc:  # noqa: BLE001
        raise ScriptError("LLM call exhausted all retries") from exc
    return _parse_llm_json(content)


def _parse_llm_json(content: str) -> ReviewScript:
    content = content.strip()
    content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    data = json.loads(content)
    by_id = {s.get("id"): s for s in data.get("scenes", []) if s.get("text")}
    missing = [i for i in SCENE_IDS if i not in by_id]
    if missing:
        raise ValueError(f"LLM output missing scenes: {missing}")
    scenes = [Scene(id=i, text=str(by_id[i]["text"]).strip(), emotion=str(by_id[i].get("emotion", "happy"))) for i in SCENE_IDS]
    try:
        rating = max(1.0, min(5.0, float(data.get("rating", 4.2))))
    except (TypeError, ValueError):
        rating = 4.2
    tags = [t if t.startswith("#") else f"#{t}" for t in data.get("hashtags", [])][:8] or ["#foodreview", "#streetfood"]
    return ReviewScript(title=str(data.get("title", "Food Review"))[:90], rating=round(rating, 1), hashtags=tags, scenes=scenes)


# ---------------------------------------------------------------------- fallback
def _template_script(shop: ShopInfo, language: str, dishes: str) -> ReviewScript:
    name, area = shop.name, shop.area
    where_en = f" in {area}" if area else ""
    where_ta = f" {area} பகுதியில்" if area else ""
    dish_list = [d.strip() for d in re.split(r"[,/&]| and ", dishes) if d.strip()]
    first = dish_list[0] if dish_list else ""

    if language == "english":
        food_line = f"I ordered the {first}" if first else "I ordered their signature items"
        scenes = [
            Scene("intro", f"Hey foodies, welcome back! Today we are checking out {name}{where_en}. The hype around this place is real, so let's see if it deserves it!", "excited"),
            Scene("entering", f"Okay guys, we're walking in right now. Look at the vibe, the aroma is already hitting me. {food_line}, and it's coming out hot!", "curious"),
            Scene("tasting", "Alright, first bite... oh wow! The flavour is bold, the texture is spot on, and you can feel the freshness. Let me take another bite, because this is seriously good. Friends, this is exactly the kind of food that makes your day better.", "delighted"),
            Scene("verdict", f"My honest verdict? Totally worth a visit. Maybe go a little early before the crowd arrives. I'm giving {name} a solid four point four out of five!", "happy"),
            Scene("outro", "If you enjoyed this review, hit like, share it with your food buddy and subscribe. Tell me in the comments which shop I should visit next. See you soon, bye!", "excited"),
        ]
        title = f"{name} Food Review - Is It Worth It?"
    else:
        food_line = f"{first} ஆர்டர் பண்ணிருக்கேன்" if first else "அவங்க ஸ்பெஷல் ஐட்டம்ஸ் ஆர்டர் பண்ணிருக்கேன்"
        scenes = [
            Scene("intro", f"வணக்கம் ஃப்ரெண்ட்ஸ்! இன்னைக்கு நாம வந்திருக்கறது {name}{where_ta}. இந்த கடையைப் பத்தி நிறைய பேர் பேசுறாங்க, அதான் நேரா வந்துட்டேன்!", "excited"),
            Scene("entering", f"இதோ கடைக்குள்ள போயிட்டு இருக்கேன். வாசனையே ஆளை இழுக்குது! {food_line}, சூடா வருது பாருங்க!", "curious"),
            Scene("tasting", "சரி, முதல் வாய்... அடடா! சுவை செமயா இருக்கு, பதம் கரெக்டா இருக்கு, ஃப்ரெஷ்ஷா இருக்குன்னு தெரியுது. இன்னொரு வாய் சாப்பிட்டுப் பாக்கறேன், உண்மையிலேயே சூப்பர் ஃப்ரெண்ட்ஸ்!", "delighted"),
            Scene("verdict", f"என்னோட நேர்மையான கருத்து, கண்டிப்பா ஒரு தடவை போய்ப் பாக்கலாம். கூட்டம் வர்றதுக்கு முன்னாடி போனா நல்லது. {name}க்கு நான் ஐந்துக்கு நான்கு புள்ளி நான்கு கொடுக்கறேன்!", "happy"),
            Scene("outro", "வீடியோ பிடிச்சிருந்தா லைக் பண்ணுங்க, ஷேர் பண்ணுங்க, சப்ஸ்க்ரைப் பண்ணுங்க. அடுத்து எந்தக் கடைக்குப் போகணும்னு கமெண்ட்ல சொல்லுங்க. சீக்கிரம் சந்திப்போம்!", "excited"),
        ]
        title = f"{name} Food Review | சுவை எப்படி?"

    return ReviewScript(title=title, rating=4.4, hashtags=["#foodreview", "#streetfood", "#foodvlog", "#aigenerated"], scenes=scenes, generator="template")
