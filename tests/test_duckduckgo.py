"""Offline tests for the DuckDuckGo Shopping provider.

No network: requests go through an ``httpx.MockTransport`` seam. The
response shape comes from a real capture of the m.js endpoint
(``tests/fixtures/ddg_shopping.json``, query "dgx spark", captured
2026-12), trimmed to six result items.
"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from shopping_search_mcp.duckduckgo import (
    DDG_MJS_URL,
    DuckDuckGoShoppingError,
    parse_ddg_shopping,
    search_ddg,
)
from shopping_search_mcp.shopping import (
    BlockedError,
    GoogleShoppingError,
    ShoppingSearchResult,
    search,
)

FIXTURE = Path(__file__).parent / "fixtures" / "ddg_shopping.json"


class BingShoppingErrorStub(GoogleShoppingError):
    """Stand-in for bing.BingShoppingError without importing bing."""


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text())


def _json_transport(payload, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload, request=request)

    return httpx.MockTransport(handler)


def _fake_result(source: str = "duckduckgo") -> ShoppingSearchResult:
    return ShoppingSearchResult(
        query="q", source=source, product_count=0, products=[]
    )


# --- parser (pure) ----------------------------------------------------------


def test_parse_fixture_maps_fields():
    products = parse_ddg_shopping(_fixture())
    assert len(products) == 6
    first = products[0]
    assert first.title.startswith("NVIDIA DGX Spark")
    assert first.price == "$9,999.00"
    assert first.price_value == 9999.00
    assert first.currency == "USD"
    assert first.merchant == "Newegg.com"
    # DDG reports rating/reviews as 0 when absent.
    assert first.rating is None
    assert first.review_count is None
    assert first.link.startswith("https://")
    # No Google-style ids exist in the DDG payload.
    assert first.product_id is None and first.offer_id is None


def test_parse_rating_and_reviews():
    data = _fixture()
    data["results"][0]["rating"] = 5
    data["results"][0]["reviews"] = 120
    products = parse_ddg_shopping(data)
    assert products[0].rating == 5.0
    assert products[0].review_count == 120


def test_parse_low_price_becomes_was_price_with_discount():
    data = _fixture()
    data["results"][0]["price"] = "$80.00"
    data["results"][0]["low_price"] = "$100.00"
    products = parse_ddg_shopping(data)
    first = products[0]
    assert first.price == "$80.00"
    assert first.was_price == "$100.00"
    assert first.was_price_value == 100.0
    assert first.discount_pct == 20.0


def test_parse_identical_low_price_dropped():
    data = _fixture()
    data["results"][0]["price"] = "$80.00"
    data["results"][0]["low_price"] = "$80.00"
    products = parse_ddg_shopping(data)
    assert products[0].was_price is None
    assert products[0].was_price_value is None
    assert products[0].discount_pct is None


def test_parse_skips_items_without_heading():
    data = _fixture()
    data["results"].append({"price": "$1.00"})  # no heading
    products = parse_ddg_shopping(data)
    assert len(products) == 6  # the headingless item is skipped


def test_parse_empty_results():
    assert parse_ddg_shopping({"success": True, "results": []}) == []


# --- fetch / search_ddg (MockTransport) --------------------------------------


def test_search_ddg_success():
    result = asyncio.run(
        search_ddg("dgx spark", _transport=_json_transport(_fixture()))
    )
    assert result.source == "duckduckgo"
    assert result.query == "dgx spark"
    assert result.product_count == 6
    assert result.resolved_url.startswith(DDG_MJS_URL)
    # The query is not secret (it is the user's own query) but must be present.
    assert "q=dgx+spark" in result.resolved_url or "q=dgx%20spark" in result.resolved_url


def test_search_ddg_market_param():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_fixture(), request=request)

    asyncio.run(
        search_ddg("dgx spark", gl="gb", _transport=httpx.MockTransport(handler))
    )
    params = dict(seen[0].url.params)
    assert params["mkt"] == "en-GB"
    assert params["shopping"] == "1"
    assert params["o"] == "json"

    asyncio.run(
        search_ddg("dgx spark", _transport=httpx.MockTransport(handler))
    )
    params = dict(seen[1].url.params)
    assert params["mkt"] == "en-US"  # gl defaults to "us"


def test_search_ddg_http_error():
    with pytest.raises(DuckDuckGoShoppingError, match="HTTP 500"):
        asyncio.run(
            search_ddg("dgx spark", _transport=_json_transport({}, status=500))
        )


def test_search_ddg_success_false():
    payload = {"success": False, "error": "challenge"}
    with pytest.raises(DuckDuckGoShoppingError, match="challenge"):
        asyncio.run(
            search_ddg("dgx spark", _transport=_json_transport(payload))
        )


def test_search_ddg_non_json_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text="<html>anomaly</html>", request=request
        )

    with pytest.raises(DuckDuckGoShoppingError, match="non-JSON"):
        asyncio.run(
            search_ddg("dgx spark", _transport=httpx.MockTransport(handler))
        )


def test_search_ddg_no_products_raises():
    payload = {"success": True, "results": []}
    with pytest.raises(DuckDuckGoShoppingError, match="no product cards"):
        asyncio.run(
            search_ddg("dgx spark", _transport=_json_transport(payload))
        )


def test_ddg_error_is_google_shopping_error():
    assert issubclass(DuckDuckGoShoppingError, GoogleShoppingError)


# --- search() dispatch / fallback chain --------------------------------------


def test_search_source_duckduckgo(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    calls = {"ddg": 0}

    async def fake_ddg(query, *, hl="en", gl="us", timeout=30.0):
        calls["ddg"] += 1
        return _fake_result("duckduckgo")

    async def never_google(*a, **kw):
        raise AssertionError("google must not run for source=duckduckgo")

    async def never_bing(*a, **kw):
        raise AssertionError("bing must not run for source=duckduckgo")

    monkeypatch.setattr(duckduckgo, "search_ddg", fake_ddg)
    monkeypatch.setattr(bing, "search_bing", never_bing)
    monkeypatch.setattr(
        "shopping_search_mcp.shopping.search_shopping", never_google
    )

    result = asyncio.run(search("q", source="duckduckgo"))
    assert result.source == "duckduckgo"
    assert calls["ddg"] == 1


def test_search_auto_google_success_skips_fallbacks(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    async def fake_google(*a, **kw):
        return _fake_result("google")

    async def never_bing(*a, **kw):
        raise AssertionError("bing must not run when google succeeds")

    async def never_ddg(*a, **kw):
        raise AssertionError("ddg must not run when google succeeds")

    monkeypatch.setattr(
        "shopping_search_mcp.shopping.search_shopping", fake_google
    )
    monkeypatch.setattr(bing, "search_bing", never_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", never_ddg)

    result = asyncio.run(
        search("q", engine_priority=("google", "bing", "duckduckgo"))
    )
    assert result.source == "google"
    assert result.note is None


def test_search_auto_google_fail_bing_success(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    async def blocked_google(*a, **kw):
        raise BlockedError("google is bot-checking")

    async def fake_bing(query, *, hl="en", gl="us", timeout=30.0):
        return _fake_result("bing")

    async def never_ddg(*a, **kw):
        raise AssertionError("ddg must not run when bing succeeds")

    monkeypatch.setattr(
        "shopping_search_mcp.shopping.search_shopping", blocked_google
    )
    monkeypatch.setattr(bing, "search_bing", fake_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", never_ddg)

    result = asyncio.run(
        search("q", engine_priority=("google", "bing", "duckduckgo"))
    )
    assert result.source == "bing"
    assert "Bing Shopping" in result.note
    assert "BlockedError" in result.note


def test_search_auto_all_fail_falls_to_ddg(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    async def blocked_google(*a, **kw):
        raise BlockedError("google is bot-checking")

    async def failing_bing(*a, **kw):
        raise BingShoppingErrorStub("bing layout changed")

    async def fake_ddg(query, *, hl="en", gl="us", timeout=30.0):
        return _fake_result("duckduckgo")

    monkeypatch.setattr(
        "shopping_search_mcp.shopping.search_shopping", blocked_google
    )
    monkeypatch.setattr(bing, "search_bing", failing_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", fake_ddg)

    result = asyncio.run(
        search("q", engine_priority=("google", "bing", "duckduckgo"))
    )
    assert result.source == "duckduckgo"
    assert "DuckDuckGo Shopping" in result.note
    assert "BlockedError" in result.note
    assert "BingShoppingErrorStub" in result.note


def test_search_auto_all_fail_propagates_ddg_error(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    async def blocked_google(*a, **kw):
        raise BlockedError("google is bot-checking")

    async def failing_bing(*a, **kw):
        raise BingShoppingErrorStub("bing layout changed")

    async def failing_ddg(*a, **kw):
        raise DuckDuckGoShoppingError("ddg challenge")

    monkeypatch.setattr(
        "shopping_search_mcp.shopping.search_shopping", blocked_google
    )
    monkeypatch.setattr(bing, "search_bing", failing_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", failing_ddg)

    with pytest.raises(DuckDuckGoShoppingError, match="ddg challenge"):
        asyncio.run(
            search("q", engine_priority=("google", "bing", "duckduckgo"))
        )


def test_search_bing_only_raises_on_bing_failure(monkeypatch):
    from shopping_search_mcp import bing, duckduckgo

    calls = {"ddg": 0}

    async def failing_bing(*a, **kw):
        raise BingShoppingErrorStub("bing layout changed")

    async def counting_ddg(*a, **kw):
        calls["ddg"] += 1
        return _fake_result("duckduckgo")

    monkeypatch.setattr(bing, "search_bing", failing_bing)
    monkeypatch.setattr(duckduckgo, "search_ddg", counting_ddg)

    with pytest.raises(BingShoppingErrorStub):
        asyncio.run(search("q", source="bing"))
    assert calls["ddg"] == 0  # no fallback for explicit source
