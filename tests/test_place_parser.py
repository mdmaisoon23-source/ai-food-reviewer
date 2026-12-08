"""Tests for backend/services/place_parser.py (MASTER_PROMPT 5.2).

Covers: plain names, "name, area", full Maps URLs (/place/ + percent-encoded
Tamil), @lat,lng and !3d!4d params, short-link redirect resolution (mocked)
with redirect loop/limit/timeout handling, non-Maps URL rejection, Nominatim
success/empty/429-retry/5xx-exhaustion fallback, throttle spacing (fake clock),
cache hit avoiding a second HTTP call, and the User-Agent header.

All network is mocked with respx; no live calls.
"""
from urllib.parse import quote

import httpx
import pytest
import respx

from services.place_parser import (
    NOMINATIM_REVERSE,
    _fetch_nominatim_reverse,
    _is_maps_host,
    _is_maps_url,
    _reset_nominatim_state,
    _reverse_geocode,
    parse_shop_input,
)

LAT, LNG = 13.0827, 80.2707


def _mock_maps_200(url: str, body: str = "") -> None:
    respx.get(url).mock(return_value=httpx.Response(200, text=body))


def _mock_nominatim(status: int = 200, json_body=None, headers=None):
    return respx.get(NOMINATIM_REVERSE).mock(
        return_value=httpx.Response(status, json=json_body, headers=headers or {})
    )


# --------------------------------------------------------------------------- plain text

def test_plain_name():
    info = parse_shop_input("Ambur Star Biryani, Anna Nagar")
    assert info.name == "Ambur Star Biryani"
    assert info.area == "Anna Nagar"
    assert info.city == ""
    assert info.source == "text"
    assert info.lat is None and info.lng is None
    assert info.display == "Ambur Star Biryani, Anna Nagar"


def test_name_only():
    info = parse_shop_input("Hot Chai Corner")
    assert info.name == "Hot Chai Corner"
    assert info.area == ""
    assert info.source == "text"


def test_empty_input_raises():
    with pytest.raises(ValueError):
        parse_shop_input("")
    with pytest.raises(ValueError):
        parse_shop_input("   ")


# --------------------------------------------------------------------------- Google Maps URLs

def test_maps_url_place_name():
    url = "https://www.google.com/maps/place/Hot+Chai+Corner/@13.0827,80.2707,15z"
    with respx.mock:
        _mock_maps_200(url)
        info = parse_shop_input(url)
    assert info.name == "Hot Chai Corner"
    assert info.source == "google_maps"
    assert info.lat == LAT and info.lng == LNG


def test_maps_url_percent_encoded_tamil():
    tamil = "சுவையான பிரியாணி கடை"
    url = f"https://www.google.com/maps/place/{quote(tamil)}"
    with respx.mock:
        _mock_maps_200(url)
        info = parse_shop_input(url)
    assert info.name == tamil
    assert info.source == "google_maps"


def test_maps_url_q_param():
    url = "https://www.google.com/maps/search/?api=1&q=Hot+Chai+Corner,+Anna+Nagar"
    with respx.mock:
        _mock_maps_200(url)
        info = parse_shop_input(url)
    assert info.name == "Hot Chai Corner, Anna Nagar"
    assert info.source == "google_maps"


def test_maps_url_at_coords_with_name():
    url = "https://www.google.com/maps/place/Some+Shop/@12.345,67.890,15z/data=!4m5!3m4!1s0x0:0x0!8m2!3d12.345!4d67.890"
    with respx.mock:
        _mock_maps_200(url)
        info = parse_shop_input(url)
    assert info.name == "Some Shop"
    assert info.lat == 12.345 and info.lng == 67.890
    assert info.source == "google_maps"


def test_maps_url_leftover_words_become_name():
    url = "https://www.google.com/maps/@13.0,80.2,15z"
    with respx.mock:
        _mock_maps_200(url)
        info = parse_shop_input("Old Madras Bakery " + url)
    assert info.name == "Old Madras Bakery"
    assert info.lat == 13.0 and info.lng == 80.2


# --------------------------------------------------------------------------- short links

def test_short_link_redirect_followed():
    short = "https://goo.gl/maps/abc"
    final = "https://www.google.com/maps/place/Final+Shop"
    with respx.mock:
        respx.get(short).mock(return_value=httpx.Response(302, headers={"location": final}))
        _mock_maps_200(final)
        info = parse_shop_input(short)
    assert info.name == "Final Shop"


def test_short_link_maps_app_goo_gl():
    short = "https://maps.app.goo.gl/xyz"
    final = "https://www.google.com/maps/place/Ravi+Stall"
    with respx.mock:
        respx.get(short).mock(return_value=httpx.Response(301, headers={"location": final}))
        _mock_maps_200(final)
        info = parse_shop_input(short)
    assert info.name == "Ravi Stall"


def test_short_link_redirect_loop_does_not_hang():
    short = "https://goo.gl/maps/loop"
    with respx.mock:
        respx.get(short).mock(return_value=httpx.Response(302, headers={"location": short}))
        info = parse_shop_input(short)
    # 5 hops max, then falls back to the original URL; no exception.
    assert info.source == "google_maps"
    assert info.name == "this local food spot"


def test_short_link_timeout_degrades():
    short = "https://goo.gl/maps/stuck"
    with respx.mock:
        respx.get(short).mock(side_effect=httpx.ConnectTimeout("temporarily blocked"))
        info = parse_shop_input(short)
    assert info.source == "google_maps"
    assert info.name == "this local food spot"


def test_short_link_not_followed_off_maps_domain_ssrf():
    short = "https://goo.gl/maps/ssrf"
    private = "http://127.0.0.1/private"
    with respx.mock:
        respx.get(short).mock(return_value=httpx.Response(302, headers={"location": private}))
        info = parse_shop_input(short)
    # Refused to leave the Maps domain; fell back to the short-link URL.
    assert info.name == "this local food spot"


# --------------------------------------------------------------------------- non-Maps URL rejection

def test_non_maps_url_rejected():
    with pytest.raises(ValueError):
        parse_shop_input("https://example.com/not-maps")
    with pytest.raises(ValueError):
        parse_shop_input("Bakery https://evil.example/x")


# --------------------------------------------------------------------------- Nominatim

def test_nominatim_success_and_user_agent():
    _reset_nominatim_state()
    with respx.mock:
        route = _mock_nominatim(200, {"address": {"suburb": "Anna Nagar", "city": "Chennai"},
                                    "category": "restaurant", "type": "restaurant"})
        area, city, cuisine = _reverse_geocode(LAT, LNG)
    assert area == "Anna Nagar"
    assert city == "Chennai"
    assert cuisine == "restaurant"
    assert route.call_count == 1
    ua = route.calls[0].request.headers.get("User-Agent", "")
    assert "AIFoodReviewerEngine" in ua


def test_nominatim_empty_result():
    _reset_nominatim_state()
    with respx.mock:
        _mock_nominatim(200, {})
        area, city, cuisine = _reverse_geocode(LAT, LNG)
    assert area == "" and city == "" and cuisine == ""


def test_nominatim_429_then_success_retries():
    _reset_nominatim_state()
    with respx.mock:
        route = respx.get(NOMINATIM_REVERSE).mock(side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json={"address": {"city": "Retried"}}),
        ])
        area, city, cuisine = _reverse_geocode(LAT, LNG)
    assert city == "Retried"
    assert route.call_count == 2  # first 429 retried once


def test_nominatim_5xx_exhaustion_fallback():
    _reset_nominatim_state()
    with respx.mock:
        route = respx.get(NOMINATIM_REVERSE).mock(side_effect=[
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
            httpx.Response(500, headers={"Retry-After": "0"}),
        ])
        area, city, cuisine = _reverse_geocode(LAT, LNG)
    assert area == "" and city == "" and cuisine == ""
    assert route.call_count == 3  # exhausted all attempts, no exception


def test_nominatim_throttle_spacing(fake_clock, fake_sleep):
    _reset_nominatim_state()
    with respx.mock:
        _mock_nominatim(200, {"address": {"city": "C"}})
        _reverse_geocode(1.0, 2.0)
        _reverse_geocode(3.0, 4.0)
    # Frozen clock: second call happens immediately after the first, so it must
    # wait the full min interval (fake sleep records it, does not actually sleep).
    assert fake_sleep == [1.1], fake_sleep


def test_nominatim_cache_hit_avoids_second_call():
    _reset_nominatim_state()
    with respx.mock:
        route = _mock_nominatim(200, {"address": {"city": "Cached"}})
        _reverse_geocode(LAT, LNG)
        _reverse_geocode(LAT, LNG)  # same coords -> cache hit, no HTTP
    assert route.call_count == 1


# --------------------------------------------------------------------------- end-to-end fallback never raises

def test_parse_maps_url_nominatim_down_still_returns():
    _reset_nominatim_state()
    url = f"https://www.google.com/maps/place/Shop/@{LAT},{LNG},15z"
    with respx.mock:
        _mock_maps_200(url)
        # Nominatim unreachable: connect error, degraded gracefully.
        respx.get(NOMINATIM_REVERSE).mock(side_effect=httpx.ConnectError("down"))
        info = parse_shop_input(url)
    assert info.name == "Shop"
    assert info.lat == LAT and info.lng == LNG
    assert info.area == "" and info.source == "google_maps"


def test_fetch_nominatim_reverse_never_raises():
    _reset_nominatim_state()
    with respx.mock:
        respx.get(NOMINATIM_REVERSE).mock(side_effect=httpx.ConnectError("down"))
        assert _fetch_nominatim_reverse(LAT, LNG) is None


def test_is_maps_host_subdomain_and_exact():
    assert _is_maps_host("www.google.com") is True
    assert _is_maps_host("maps.app.goo.gl") is True
    assert _is_maps_host("goo.gl") is True
    assert _is_maps_host("evilgoogle.com") is False  # substring must not match
    assert _is_maps_host("127.0.0.1") is False
    assert _is_maps_host("example.com") is False


def test_is_maps_url():
    assert _is_maps_url("https://www.google.com/maps/place/X") is True
    assert _is_maps_url("https://goo.gl/maps/abc") is True
    assert _is_maps_url("https://example.com/x") is False
