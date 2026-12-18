"""Unit tests for cookie input parsing and configuration."""

import json

import pytest

from shopping_search_mcp import cookies
from shopping_search_mcp.cookies import CookieError, configure, parse_cookie_input


@pytest.fixture(autouse=True)
def _reset_cookie_state():
    """Ensure each test starts from an unconfigured state."""
    cookies._configured = False
    cookies._configured_header = None
    yield
    cookies._configured = False
    cookies._configured_header = None


def test_parse_raw_header():
    assert parse_cookie_input("NID=abc; AEC=def") == {"NID": "abc", "AEC": "def"}


def test_parse_cookie_prefix():
    assert parse_cookie_input("Cookie: NID=abc; AEC=def") == {"NID": "abc", "AEC": "def"}


def test_parse_json_object():
    raw = json.dumps({"NID": "abc", "SIDCC": "xyz"})
    assert parse_cookie_input(raw) == {"NID": "abc", "SIDCC": "xyz"}


def test_parse_values_with_equals_and_spaces():
    parsed = parse_cookie_input('SOCS="CAI"; NID=a=b=c; AEC=  spaced  ')
    assert parsed == {"SOCS": '"CAI"', "NID": "a=b=c", "AEC": "spaced"}


def test_parse_empty():
    assert parse_cookie_input("") == {}
    assert parse_cookie_input("   ") == {}


def test_parse_bad_json_raises():
    with pytest.raises(CookieError):
        parse_cookie_input("{not json}")


def test_configure_explicit_arg(monkeypatch):
    monkeypatch.delenv("GOOGLE_COOKIES", raising=False)
    monkeypatch.delenv("GOOGLE_COOKIES_FILE", raising=False)
    configure(cookies="NID=abc; AEC=def")
    assert cookies.current_header() == "NID=abc; AEC=def"


def test_configure_env(monkeypatch):
    monkeypatch.delenv("GOOGLE_COOKIES_FILE", raising=False)
    monkeypatch.setenv("GOOGLE_COOKIES", '{"NID": "envnid"}')
    configure()
    assert cookies.current_header() == "NID=envnid"


def test_configure_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_COOKIES", raising=False)
    monkeypatch.delenv("GOOGLE_COOKIES_FILE", raising=False)
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps({"DV": "d1", "SIDCC": "s1"}))
    configure(cookies_file=str(path))
    assert cookies.current_header() == "DV=d1; SIDCC=s1"


def test_configure_arg_beats_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_COOKIES", "NID=env")
    configure(cookies="NID=arg")
    assert cookies.current_header() == "NID=arg"


def test_configure_no_source(monkeypatch):
    monkeypatch.delenv("GOOGLE_COOKIES", raising=False)
    monkeypatch.delenv("GOOGLE_COOKIES_FILE", raising=False)
    configure()
    assert cookies.current_header() is None


def test_configure_garbage_raises(monkeypatch):
    monkeypatch.delenv("GOOGLE_COOKIES_FILE", raising=False)
    monkeypatch.setenv("GOOGLE_COOKIES", "this-has-no-pairs")
    with pytest.raises(CookieError):
        configure()