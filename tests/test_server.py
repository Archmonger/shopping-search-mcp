"""Tests for the ENGINE_PRIORITY environment variable.

ENGINE_PRIORITY is a comma-separated list of the engines the ``search``
tool may use, in priority order (e.g. "bing, google, duckduckgo").
Unset/empty falls back to DEFAULT_ENGINE_PRIORITY (bing -> google ->
duckduckgo). Entries are case-insensitive; duplicates are dropped (first
occurrence wins); unsupported or empty entries fail fast at server import
so a misconfiguration surfaces as a clear startup error.
"""

import asyncio
import importlib
import sys

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from shopping_search_mcp.server import ENGINE_PRIORITY_ENV
from shopping_search_mcp.shopping import (
    DEFAULT_ENGINE_PRIORITY,
    ShoppingSearchResult,
)

_SUPPORTED = ("google", "bing", "duckduckgo")


@pytest.fixture(autouse=True)
def _drop_module_cache():
    """Never leak the reloaded module (its resolved priority is import-time
    state) into other tests."""
    yield
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]


def _reload_server(monkeypatch, env_value):
    if env_value is None:
        monkeypatch.delenv(ENGINE_PRIORITY_ENV, raising=False)
    else:
        monkeypatch.setenv(ENGINE_PRIORITY_ENV, env_value)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    return importlib.import_module("shopping_search_mcp.server")


def _search_tool(module):
    tools = asyncio.run(module.server.list_tools())
    return next(t for t in tools if t.name == "search")


def _source_schema(module):
    return _search_tool(module).input_schema["properties"]["source"]


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def test_default_priority_is_bing_google_ddg():
    assert DEFAULT_ENGINE_PRIORITY == ("bing", "google", "duckduckgo")


def test_resolver_unset_is_default_priority(monkeypatch):
    module = _reload_server(monkeypatch, None)
    assert module._engine_priority() == DEFAULT_ENGINE_PRIORITY


@pytest.mark.parametrize("raw", ["", "   "])
def test_resolver_empty_is_default_priority(monkeypatch, raw):
    module = _reload_server(monkeypatch, raw)
    assert module._engine_priority() == DEFAULT_ENGINE_PRIORITY


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("bing, google, duckduckgo", ("bing", "google", "duckduckgo")),
        ("duckduckgo, bing", ("duckduckgo", "bing")),
        ("google", ("google",)),
        ("BING, Google", ("bing", "google")),
        ("  bing ,  google  ", ("bing", "google")),
        ("google,google,bing", ("google", "bing")),  # dedupe, first wins
    ],
)
def test_resolver_valid_values(monkeypatch, raw, expected):
    module = _reload_server(monkeypatch, raw)
    assert module._engine_priority() == expected


@pytest.mark.parametrize(
    "raw",
    [
        "google, yahoo",  # unsupported engine
        "google,",  # trailing empty entry
        ",google",  # leading empty entry
        "google,,bing",  # empty middle entry
        "ddg",  # unsupported engine
        "auto",  # strategy, not an engine
        "google bing",  # space-separated is not a list
        "search",
    ],
)
def test_invalid_env_fails_at_import(monkeypatch, raw):
    """A bad ENGINE_PRIORITY must crash server import with a message naming
    the variable, the supported engines, the offending entries and the raw
    value — not silently pick a different order."""
    monkeypatch.setenv(ENGINE_PRIORITY_ENV, raw)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    with pytest.raises(ValueError) as excinfo:
        importlib.import_module("shopping_search_mcp.server")
    message = str(excinfo.value)
    assert ENGINE_PRIORITY_ENV in message
    for supported in _SUPPORTED:
        assert supported in message
    assert raw in message


# ---------------------------------------------------------------------------
# Tool schema
# ---------------------------------------------------------------------------


def test_schema_source_default_is_always_auto(monkeypatch):
    """The schema default is always "auto" — ENGINE_PRIORITY configures
    which engines auto walks, not the default strategy."""
    module = _reload_server(monkeypatch, "duckduckgo, bing")
    schema = _source_schema(module)
    assert schema["default"] == "auto"
    assert set(schema["enum"]) == {"auto", "google", "bing", "duckduckgo"}


# ---------------------------------------------------------------------------
# The configured priority actually reaches the engine
# ---------------------------------------------------------------------------


def _fake_search(monkeypatch, module):
    """Replace the engine call with a stub that records source/priority."""
    seen = {}

    async def fake_search(query, *, hl, gl, cookie_header, source, engine_priority):
        seen["source"] = source
        seen["engine_priority"] = engine_priority
        # "auto" is a strategy, not an engine: record it but report a
        # concrete source in the result model.
        result_source = engine_priority[0] if source == "auto" else source
        return ShoppingSearchResult(
            query=query, source=result_source, product_count=0, products=[]
        )

    monkeypatch.setattr(module, "_search", fake_search)
    return seen


def test_unset_env_passes_default_priority(monkeypatch):
    module = _reload_server(monkeypatch, None)
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark"))
    assert seen["source"] == "auto"
    assert seen["engine_priority"] == DEFAULT_ENGINE_PRIORITY


def test_env_priority_passed_through(monkeypatch):
    module = _reload_server(monkeypatch, "duckduckgo, bing")
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark"))
    assert seen["engine_priority"] == ("duckduckgo", "bing")


def test_explicit_enabled_engine_passes_through(monkeypatch):
    module = _reload_server(monkeypatch, "duckduckgo, bing")
    seen = _fake_search(monkeypatch, module)
    asyncio.run(module.search("dgx spark", source="bing"))
    assert seen["source"] == "bing"


def test_explicit_disabled_engine_rejected(monkeypatch):
    """Requesting an engine that ENGINE_PRIORITY does not enable must fail
    as a tool error instead of silently querying it."""
    module = _reload_server(monkeypatch, "duckduckgo, bing")
    seen = _fake_search(monkeypatch, module)
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(module.search("dgx spark", source="google"))
    message = str(excinfo.value)
    assert "not enabled" in message
    assert ENGINE_PRIORITY_ENV in message
    assert "duckduckgo, bing" in message
    assert not seen  # the engine call never happened