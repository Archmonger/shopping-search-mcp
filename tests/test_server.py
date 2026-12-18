"""Tests for the DEFAULT_SEARCH environment variable.

DEFAULT_SEARCH configures the default ``source`` of the main ``search``
tool: "auto" (unset/empty — Google with Bing fallback), "google", or
"bing". Values are case-insensitive; anything else fails fast at server
import so a misconfiguration surfaces as a clear startup error.
"""

import asyncio
import importlib
import sys

import pytest

from shopping_search_mcp.server import DEFAULT_SEARCH_ENV
from shopping_search_mcp.shopping import ShoppingSearchResult

_VALID = ("auto", "google", "bing", "duckduckgo")


@pytest.fixture(autouse=True)
def _drop_module_cache():
    """Never leak the reloaded module (its resolved default is import-time
    state) into other tests."""
    yield
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]


def _reload_server(monkeypatch, env_value):
    if env_value is None:
        monkeypatch.delenv(DEFAULT_SEARCH_ENV, raising=False)
    else:
        monkeypatch.setenv(DEFAULT_SEARCH_ENV, env_value)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    return importlib.import_module("shopping_search_mcp.server")


def _search_tool(module):
    tools = asyncio.run(module.server.list_tools())
    return next(t for t in tools if t.name == "search")


def _source_default(module):
    return _search_tool(module).input_schema["properties"]["source"]


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def test_resolver_unset_is_auto(monkeypatch):
    module = _reload_server(monkeypatch, None)
    assert module._default_search_source() == "auto"


@pytest.mark.parametrize("raw", ["", "   "])
def test_resolver_empty_is_auto(monkeypatch, raw):
    module = _reload_server(monkeypatch, raw)
    assert module._default_search_source() == "auto"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("auto", "auto"),
        ("google", "google"),
        ("bing", "bing"),
        ("BING", "bing"),
        ("Google", "google"),
        ("  bing  ", "bing"),
    ],
)
def test_resolver_valid_values(monkeypatch, raw, expected):
    module = _reload_server(monkeypatch, raw)
    assert module._default_search_source() == expected


@pytest.mark.parametrize("raw", ["ddg", "search", "0", "auto google"])
def test_invalid_env_fails_at_import(monkeypatch, raw):
    """A bad DEFAULT_SEARCH must crash server import with a message naming
    the variable, the valid values, and the offending value — not silently
    pick a different engine."""
    monkeypatch.setenv(DEFAULT_SEARCH_ENV, raw)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    with pytest.raises(ValueError) as excinfo:
        importlib.import_module("shopping_search_mcp.server")
    message = str(excinfo.value)
    assert DEFAULT_SEARCH_ENV in message
    for valid in _VALID:
        assert valid in message
    assert raw in message


# ---------------------------------------------------------------------------
# Tool schema reflects the configured default
# ---------------------------------------------------------------------------


def test_schema_default_auto_when_unset(monkeypatch):
    module = _reload_server(monkeypatch, None)
    schema = _source_default(module)
    assert schema["default"] == "auto"
    assert set(schema["enum"]) == {"auto", "google", "bing", "duckduckgo"}


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        ("bing", "bing"),
        ("google", "google"),
        ("duckduckgo", "duckduckgo"),
        ("auto", "auto"),
        ("BING", "bing"),
    ],
)
def test_schema_default_reflects_env(monkeypatch, env_value, expected):
    module = _reload_server(monkeypatch, env_value)
    assert _source_default(module)["default"] == expected


# ---------------------------------------------------------------------------
# The configured default actually reaches the engine
# ---------------------------------------------------------------------------


def _fake_search(monkeypatch, module):
    """Replace the engine call with a stub that records the source used."""
    seen = {}

    async def fake_search(query, *, hl, gl, cookie_header, source):
        seen["source"] = source
        # "auto" is a strategy, not an engine: record it but report a
        # concrete source in the result model.
        result_source = "google" if source == "auto" else source
        return ShoppingSearchResult(
            query=query, source=result_source, product_count=0, products=[]
        )

    monkeypatch.setattr(module, "_search", fake_search)
    return seen


def test_env_default_is_used_when_omitted(monkeypatch):
    module = _reload_server(monkeypatch, "bing")
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark"))
    assert seen["source"] == "bing"


def test_explicit_source_overrides_env(monkeypatch):
    module = _reload_server(monkeypatch, "bing")
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark", source="google"))
    assert seen["source"] == "google"


def test_unset_env_defaults_to_auto(monkeypatch):
    module = _reload_server(monkeypatch, None)
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark"))
    assert seen["source"] == "auto"
