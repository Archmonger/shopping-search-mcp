"""Unit tests for search (multi-engine priority chain; default order is
bing -> google -> duckduckgo, reorderable via engine_priority).

No network: ``search_shopping``, ``bing.search_bing`` and
``duckduckgo.search_ddg`` are monkeypatched.
"""

import asyncio

import pytest

from shopping_search_mcp import bing, duckduckgo, shopping
from shopping_search_mcp.shopping import (
    BlockedError,
    GoogleShoppingError,
    Product,
    ShoppingSearchResult,
    search,
)


def _google_result() -> ShoppingSearchResult:
    return ShoppingSearchResult(
        query="dgx spark",
        source="google",
        product_count=1,
        products=[
            Product(
                title="NVIDIA DGX Spark",
                price="$8,910.69",
                price_value=8910.69,
                currency="USD",
                merchant="Serversimply.com",
                link="https://www.google.com/search?q=dgx+spark&udm=28",
            )
        ],
    )


def _bing_result() -> ShoppingSearchResult:
    return ShoppingSearchResult(
        query="dgx spark",
        resolved_url="https://www.bing.com/shop?q=dgx+spark&mkt=en-US",
        source="bing",
        product_count=1,
        products=[
            Product(
                title="NVIDIA DGX Spark (bing)",
                price="$6,949.99",
                price_value=6949.99,
                currency="USD",
                merchant="Amazon.com",
                link="https://www.amazon.com/dp/B0FWJ16CCH",
            )
        ],
    )


def _ddg_result() -> ShoppingSearchResult:
    return ShoppingSearchResult(
        query="dgx spark",
        resolved_url=(
            "https://links.duckduckgo.com/m.js?shopping=1&o=json&q=dgx+spark&mkt=en-US"
        ),
        source="duckduckgo",
        product_count=1,
        products=[
            Product(
                title="NVIDIA DGX Spark (ddg)",
                price="$9,999.00",
                price_value=9999.00,
                currency="USD",
                merchant="Newegg.com",
                link="https://links.duckduckgo.com/u.js?u=ddg-redirect",
            )
        ],
    )


@pytest.fixture
def patched(monkeypatch):
    """Install spies for all three engines; return (calls, holder)."""
    calls: list[str] = []
    holder = {
        "google": _google_result(),
        "bing": _bing_result(),
        "ddg": _ddg_result(),
    }

    async def fake_google(*args, **kwargs):
        calls.append("google")
        impl = holder["google"]
        if isinstance(impl, Exception):
            raise impl
        return impl

    async def fake_bing(*args, **kwargs):
        calls.append("bing")
        impl = holder["bing"]
        if isinstance(impl, Exception):
            raise impl
        return impl

    async def fake_ddg(*args, **kwargs):
        calls.append("ddg")
        impl = holder["ddg"]
        if isinstance(impl, Exception):
            raise impl
        return impl

    monkeypatch.setattr(shopping, "search_shopping", fake_google)
    monkeypatch.setattr(bing, "search_bing", fake_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", fake_ddg)
    return calls, holder


class TestAuto:
    """Default priority: bing -> google -> duckduckgo."""

    def test_bing_success_skips_rest(self, patched):
        calls, _ = patched
        res = asyncio.run(search("dgx spark"))
        assert calls == ["bing"]
        assert res.source == "bing"
        assert res.note is None

    def test_bing_blocked_falls_back_to_google(self, patched):
        calls, holder = patched
        holder["bing"] = BlockedError("bot check")
        res = asyncio.run(search("dgx spark"))
        assert calls == ["bing", "google"]
        assert res.source == "google"
        assert res.note and "Fell back to Google Shopping" in res.note
        assert "BlockedError" in res.note

    def test_bing_generic_error_also_falls_back(self, patched):
        calls, holder = patched
        holder["bing"] = GoogleShoppingError("something else went wrong")
        res = asyncio.run(search("dgx spark"))
        assert calls == ["bing", "google"]
        assert res.source == "google"

    def test_google_failure_falls_to_ddg(self, patched):
        calls, holder = patched
        holder["bing"] = bing.BingShoppingError("bing layout changed")
        holder["google"] = BlockedError("bot check")
        res = asyncio.run(search("dgx spark"))
        assert calls == ["bing", "google", "ddg"]
        assert res.source == "duckduckgo"
        assert res.note and "DuckDuckGo Shopping" in res.note
        assert "BlockedError" in res.note
        assert "BingShoppingError" in res.note

    def test_all_engines_fail_propagates_last_error(self, patched):
        calls, holder = patched
        holder["bing"] = bing.BingShoppingError("bing layout changed")
        holder["google"] = BlockedError("bot check")
        holder["ddg"] = duckduckgo.DuckDuckGoShoppingError("ddg challenge")
        with pytest.raises(duckduckgo.DuckDuckGoShoppingError):
            asyncio.run(search("dgx spark"))
        assert calls == ["bing", "google", "ddg"]


class TestEnginePriority:
    """engine_priority reorders or restricts the auto chain."""

    def test_priority_reorders_chain(self, patched):
        calls, _ = patched
        res = asyncio.run(
            search("dgx spark", engine_priority=("google", "bing", "duckduckgo"))
        )
        assert calls == ["google"]  # google first now answers
        assert res.source == "google"
        assert res.note is None

    def test_priority_order_is_honoured_on_fallback(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        res = asyncio.run(
            search("dgx spark", engine_priority=("google", "bing"))
        )
        assert calls == ["google", "bing"]
        assert res.source == "bing"
        assert res.note and "Fell back to Bing Shopping" in res.note

    def test_priority_restricts_chain(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        with pytest.raises(BlockedError):
            asyncio.run(search("dgx spark", engine_priority=("google",)))
        assert calls == ["google"]

    def test_explicit_source_ignores_priority(self, patched):
        calls, _ = patched
        res = asyncio.run(
            search("dgx spark", source="duckduckgo", engine_priority=("google",))
        )
        assert calls == ["ddg"]
        assert res.source == "duckduckgo"

    def test_empty_priority_uses_default(self, patched):
        calls, _ = patched
        asyncio.run(search("dgx spark", engine_priority=()))
        assert calls == ["bing"]  # DEFAULT_ENGINE_PRIORITY: bing first

    def test_unsupported_engine_rejected(self, patched):
        calls, _ = patched
        with pytest.raises(ValueError, match="yahoo"):
            asyncio.run(search("dgx spark", engine_priority=("google", "yahoo")))
        assert calls == []  # rejected before any engine call


class TestSourceGoogle:
    def test_google_only_raises_on_block(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        with pytest.raises(BlockedError):
            asyncio.run(search("dgx spark", source="google"))
        assert calls == ["google"]

    def test_google_only_success(self, patched):
        calls, _ = patched
        res = asyncio.run(search("dgx spark", source="google"))
        assert calls == ["google"]
        assert res.source == "google"


class TestSourceBing:
    def test_bing_only_never_touches_google(self, patched):
        calls, _ = patched
        res = asyncio.run(search("dgx spark", source="bing"))
        assert calls == ["bing"]
        assert res.source == "bing"
        assert res.note is None  # no Google failure to explain

    def test_bing_only_propagates_errors(self, patched):
        _, holder = patched
        holder["bing"] = bing.BingShoppingError("no cards")
        with pytest.raises(bing.BingShoppingError):
            asyncio.run(search("dgx spark", source="bing"))


class TestArgsPassthrough:
    def test_query_hl_gl_forwarded(self, patched, monkeypatch):
        seen = {}

        async def spy_google(query, **kwargs):
            seen["google"] = (query, kwargs)
            return _google_result()

        monkeypatch.setattr(shopping, "search_shopping", spy_google)
        asyncio.run(
            search(
                "dyson airwrap",
                hl="de",
                gl="de",
                cookie_header="NID=x",
                engine_priority=("google",),  # pin the engine under test
            )
        )
        assert seen["google"] == (
            "dyson airwrap",
            {
                "hl": "de",
                "gl": "de",
                "cookie_header": "NID=x",
                "timeout": shopping.DEFAULT_TIMEOUT,
            },
        )
