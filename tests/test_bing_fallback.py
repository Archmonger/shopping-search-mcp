"""Unit tests for search_with_fallback (Google -> Bing Shopping fallback).

No network: ``search_shopping`` and ``bing.search_bing`` are monkeypatched.
"""

import asyncio

import pytest

from shopping_search_mcp import bing, shopping
from shopping_search_mcp.shopping import (
    BlockedError,
    GoogleShoppingError,
    Product,
    ShoppingSearchResult,
    search_with_fallback,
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


@pytest.fixture
def patched(monkeypatch):
    """Install spies for both engines; return (calls, holder)."""
    calls: list[str] = []
    holder = {"google": _google_result(), "bing": _bing_result()}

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

    monkeypatch.setattr(shopping, "search_shopping", fake_google)
    monkeypatch.setattr(bing, "search_bing", fake_bing)
    return calls, holder


class TestAuto:
    def test_google_success_skips_bing(self, patched):
        calls, _ = patched
        res = asyncio.run(search_with_fallback("dgx spark"))
        assert calls == ["google"]
        assert res.source == "google"
        assert res.note is None

    def test_google_blocked_falls_back_to_bing(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        res = asyncio.run(search_with_fallback("dgx spark"))
        assert calls == ["google", "bing"]
        assert res.source == "bing"
        assert res.note and "Fell back to Bing Shopping" in res.note
        assert "BlockedError" in res.note

    def test_google_generic_error_also_falls_back(self, patched):
        calls, holder = patched
        holder["google"] = GoogleShoppingError("something else went wrong")
        res = asyncio.run(search_with_fallback("dgx spark"))
        assert calls == ["google", "bing"]
        assert res.source == "bing"

    def test_bing_failure_propagates_when_google_also_fails(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        holder["bing"] = bing.BingShoppingError("bing layout changed")
        with pytest.raises(bing.BingShoppingError):
            asyncio.run(search_with_fallback("dgx spark"))


class TestSourceGoogle:
    def test_google_only_raises_on_block(self, patched):
        calls, holder = patched
        holder["google"] = BlockedError("bot check")
        with pytest.raises(BlockedError):
            asyncio.run(search_with_fallback("dgx spark", source="google"))
        assert calls == ["google"]

    def test_google_only_success(self, patched):
        calls, _ = patched
        res = asyncio.run(search_with_fallback("dgx spark", source="google"))
        assert calls == ["google"]
        assert res.source == "google"


class TestSourceBing:
    def test_bing_only_never_touches_google(self, patched):
        calls, _ = patched
        res = asyncio.run(search_with_fallback("dgx spark", source="bing"))
        assert calls == ["bing"]
        assert res.source == "bing"
        assert res.note is None  # no Google failure to explain

    def test_bing_only_propagates_errors(self, patched):
        calls, holder = patched
        holder["bing"] = bing.BingShoppingError("no cards")
        with pytest.raises(bing.BingShoppingError):
            asyncio.run(search_with_fallback("dgx spark", source="bing"))


class TestArgsPassthrough:
    def test_query_hl_gl_forwarded(self, patched, monkeypatch):
        seen = {}

        async def spy_google(query, **kwargs):
            seen["google"] = (query, kwargs)
            return _google_result()

        monkeypatch.setattr(shopping, "search_shopping", spy_google)
        asyncio.run(
            search_with_fallback("dyson airwrap", hl="de", gl="de", cookie_header="NID=x")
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