"""Unit tests for the SerpApi e-commerce client (search_serp) — offline.

No network: requests go through an ``httpx.MockTransport`` seam. Response
shapes come from the SerpApi engine docs' own examples, saved in
``tests/fixtures/serpapi_samples.json`` (one first-result item per engine,
with the result-array key each engine uses).
"""

import asyncio
import importlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from shopping_search_mcp import serpapi
from shopping_search_mcp.serpapi import (
    API_KEY_ENV,
    SERP_PLATFORMS,
    SerpApiError,
    _build_params,
    search_serp,
)

FIXTURES = Path(__file__).parent / "fixtures" / "serpapi_samples.json"
SAMPLES = json.loads(FIXTURES.read_text())


@pytest.fixture(autouse=True)
def _dummy_api_key(monkeypatch):
    """Offline tests never hit the network; the key only needs to exist."""
    monkeypatch.setenv(API_KEY_ENV, "test-key-not-real")


def _run(engine: str, *, limit: int = 10, items: list | None = None, **kwargs):
    """Call search_serp against a mock transport; return (result, request)."""
    captured: dict = {}
    sample = SAMPLES[engine]
    payload_items = items if items is not None else [sample["item"]]

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={sample["result_key"]: payload_items},
            request=request,
        )

    async def main():
        return await search_serp(
            engine,  # type: ignore[arg-type]
            "coffee",
            limit=limit,
            _transport=httpx.MockTransport(handler),
            **kwargs,
        )

    return asyncio.run(main()), captured["request"]


def _params(request: httpx.Request) -> dict:
    return parse_qs(urlparse(str(request.url)).query)


# ---------------------------------------------------------------------------
# API key handling
# ---------------------------------------------------------------------------


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(SerpApiError) as excinfo:
        asyncio.run(search_serp("amazon", "coffee", _transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={}, request=r))))
    assert API_KEY_ENV in str(excinfo.value)
    assert "serpapi.com" in str(excinfo.value)


def test_blank_key_raises(monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, "   ")
    with pytest.raises(SerpApiError):
        asyncio.run(search_serp("amazon", "coffee"))


# ---------------------------------------------------------------------------
# Error responses
# ---------------------------------------------------------------------------


def test_401_mentions_key(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Invalid api key"}, request=request)

    with pytest.raises(SerpApiError) as excinfo:
        asyncio.run(search_serp(
            "amazon", "coffee", _transport=httpx.MockTransport(handler)))
    message = str(excinfo.value)
    assert "401" in message
    assert API_KEY_ENV in message


def test_429_mentions_quota(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "Too many requests"}, request=request)

    with pytest.raises(SerpApiError) as excinfo:
        asyncio.run(search_serp(
            "amazon", "coffee", _transport=httpx.MockTransport(handler)))
    assert "quota" in str(excinfo.value).lower() or "rate limit" in str(excinfo.value).lower()


def test_error_json_body_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "Invalid parameters"}, request=request)

    with pytest.raises(SerpApiError) as excinfo:
        asyncio.run(search_serp(
            "amazon", "coffee", _transport=httpx.MockTransport(handler)))
    assert "Invalid parameters" in str(excinfo.value)


def test_non_json_body_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gate</html>", request=request)

    with pytest.raises(SerpApiError):
        asyncio.run(search_serp(
            "amazon", "coffee", _transport=httpx.MockTransport(handler)))


def test_api_key_redacted_in_resolved_url():
    result, request = _run("amazon")
    assert result.resolved_url
    assert "test-key-not-real" not in result.resolved_url
    assert "api_key=REDACTED" in result.resolved_url
    # The real key still went on the wire, of course.
    assert "test-key-not-real" in str(request.url)


# ---------------------------------------------------------------------------
# Per-engine normalization against the documented sample items
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", sorted(SAMPLES))
def test_every_engine_normalizes(engine):
    result, _ = _run(engine)
    assert result.source == "serp"
    assert result.query == "coffee"
    assert result.product_count == 1
    product = result.products[0]
    assert product.title
    assert product.link.startswith("http")


def test_google_shopping_fields():
    result, _ = _run("google_shopping")
    product = result.products[0]
    assert product.title == "Apple iPhone 17"
    assert product.price == "$829.00"
    assert product.price_value == 829.0
    assert product.currency == "USD"
    assert product.rating == 4.7
    assert product.review_count == 5300
    assert product.merchant == "Apple"
    assert product.product_id == "19637827"
    assert "delivery" in (product.delivery_note or "").lower()


def test_walmart_price_from_primary_offer():
    result, _ = _run("walmart")
    product = result.products[0]
    # The fixture has no top-level price; only primary_offer.offer_price.
    assert product.price_value == 1.98
    assert product.price == "$1.98"
    assert product.merchant == "Walmart.com"
    assert product.product_id == "5K530X76O4LD"


def test_ebay_price_range_uses_low_edge():
    result, _ = _run("ebay")
    product = result.products[0]
    assert product.price == "$24.60"
    assert product.price_value == 24.6
    assert product.delivery_note == "Free delivery"
    # seller is a dict (username/...) -> merchant falls back to None
    assert product.merchant is None


def test_target_was_price_and_tcin():
    result, _ = _run("target")
    product = result.products[0]
    assert product.price_value == 11.99
    assert product.was_price == "$14.89"
    assert product.was_price_value == 14.89
    assert product.product_id == "12954155"


def test_best_buy_sku_id():
    result, _ = _run("best_buy")
    product = result.products[0]
    assert product.price_value == 1099.0
    assert product.product_id == "6687176"
    assert product.merchant == "Best Buy"


def test_home_depot_numeric_price_and_flags():
    result, _ = _run("home_depot")
    product = result.products[0]
    assert product.price_value == 59.94
    assert product.price == "$59.94"
    assert product.was_price_value == 65.94
    assert product.discount_pct == 9.0
    assert product.delivery_note == "Free delivery"
    assert product.product_id == "332569266"


def test_lowes_percentage_off_and_ids():
    result, _ = _run("lowes")
    product = result.products[0]
    assert product.price_value == 99.0
    assert product.discount_pct == 33.0
    # product_id key wins over item_number
    assert product.product_id == "1002689914"


def test_flipkart_rupee_price_and_discount():
    result, _ = _run("flipkart")
    product = result.products[0]
    assert product.price == "₹89,100"
    assert product.price_value == 89100.0
    assert product.was_price_value == 99900.0
    assert product.discount_pct == 10.0
    assert product.merchant == "Flipkart"


def test_tesco_gbp_and_gtin():
    result, _ = _run("tesco")
    product = result.products[0]
    assert product.currency == "GBP"
    assert product.price_value == 8.15
    # product_id key wins over gtin (both present on Tesco items)
    assert product.product_id == "312095473"


def test_gtin_fallback_when_no_product_id():
    sample = SAMPLES["tesco"]
    item = {k: v for k, v in sample["item"].items() if k != "product_id"}
    result, _ = _run("tesco", items=[item])
    assert result.products[0].product_id == "08711000"


def test_bing_shopping_reviews_suffix_and_external_link():
    result, _ = _run("bing_shopping")
    product = result.products[0]
    assert product.review_count == 5000  # "5K+"
    assert product.merchant == "OfficeSupply.com"
    # external_link (the real store URL) wins over the bing redirect
    assert product.link.startswith("https://www.officesupply.com/")


def test_amazon_delivery_list_and_asin():
    result, _ = _run("amazon")
    product = result.products[0]
    assert product.price_value == 6.91
    assert product.product_id == "B073CVZ9GZ"
    assert product.merchant == "Amazon"
    assert (product.delivery_note or "").startswith("FREE delivery")


def test_barnes_and_noble_work_id():
    result, _ = _run("barnes_and_noble")
    product = result.products[0]
    assert product.price_value == 18.99
    assert product.product_id == "1144769025"


# ---------------------------------------------------------------------------
# Parameter construction
# ---------------------------------------------------------------------------


def test_google_params_gl_hl_and_sort():
    params = _build_params(
        "google_shopping", "dgx spark", hl="en", gl="us",
        sort_by="price_asc", min_price=None, max_price=None,
        free_shipping=True, page=1,
    )
    assert params["engine"] == "google_shopping"
    assert params["q"] == "dgx spark"
    assert params["sort_by"] == "1"
    assert params["gl"] == "us"
    assert params["hl"] == "en"
    assert params["free_shipping"] == "true"
    assert "page" not in params  # Google engines do not paginate


def test_walmart_sort_mapping():
    params = _build_params(
        "walmart", "x", hl="en", gl="us", sort_by="price_desc",
        min_price=5, max_price=50, free_shipping=None, page=2,
    )
    assert params["sort"] == "price_high"
    assert params["min_price"] == 5
    assert params["max_price"] == 50
    assert params["page"] == 2
    assert "free_shipping" not in params
    assert "gl" not in params and "hl" not in params


def test_lowes_sort_method():
    params = _build_params(
        "lowes", "x", hl="en", gl="us", sort_by="rating",
        min_price=None, max_price=None, free_shipping=False, page=1,
    )
    assert params["sort_method"] == "highestRated"
    assert params["free_shipping"] == "false"


def test_home_depot_bounds_not_min_max():
    params = _build_params(
        "home_depot", "x", hl="en", gl="us", sort_by="price_asc",
        min_price=10, max_price=99, free_shipping=None, page=1,
    )
    assert params["lowerbound"] == 10
    assert params["upperbound"] == 99
    assert "min_price" not in params and "max_price" not in params
    assert params["sort"] == "price-asc"
    assert params["country"] == "us"


def test_best_buy_country_param():
    params = _build_params(
        "best_buy", "x", hl="en", gl="ca", sort_by=None,
        min_price=None, max_price=None, free_shipping=None, page=1,
    )
    assert params["country"] == "ca"
    assert "sort" not in params


def test_unsupported_sort_ignored():
    params = _build_params(
        "walmart", "x", hl="en", gl="us", sort_by="turbo",
        min_price=None, max_price=None, free_shipping=None, page=1,
    )
    assert "sort" not in params


def test_engines_without_sort_map_ignore_sort():
    params = _build_params(
        "amazon", "x", hl="en", gl="us", sort_by="price_asc",
        min_price=None, max_price=None, free_shipping=None, page=1,
    )
    assert "sort" not in params


def test_request_carries_engine_and_query():
    _, request = _run("google_shopping")
    params = _params(request)
    assert params["engine"] == ["google_shopping"]
    assert params["q"] == ["coffee"]
    assert params["api_key"] == ["test-key-not-real"]


@pytest.mark.parametrize("engine, param", [
    ("amazon", "k"),
    ("walmart", "query"),
    ("ebay", "_nkw"),
    ("lowes", "search_term"),
])
def test_query_param_names(engine, param):
    """These four engines reject ``q`` (HTTP 400 live) and need their own
    retailer-specific query parameter."""
    _, request = _run(engine)
    params = _params(request)
    assert params.get(param) == ["coffee"]
    assert "q" not in params


def test_ebay_page_and_bounds_params():
    params = _build_params(
        "ebay", "x", hl="en", gl="us", sort_by="price_asc",
        min_price=10, max_price=99, free_shipping=None, page=2,
    )
    assert params["_nkw"] == "x"
    assert params["_sop"] == "price_plus_shipping_asc"
    assert params["_udlo"] == 10
    assert params["_udhi"] == 99
    assert params["_pgn"] == 2
    assert "page" not in params


def test_amazon_sort_param():
    params = _build_params(
        "amazon", "x", hl="en", gl="us", sort_by="price_asc",
        min_price=None, max_price=None, free_shipping=None, page=1,
    )
    assert params["k"] == "x"
    assert params["s"] == "price-asc-rank"
    assert "gl" not in params and "hl" not in params


# ---------------------------------------------------------------------------
# Limit / empty results
# ---------------------------------------------------------------------------


def test_limit_truncates_and_notes():
    sample = SAMPLES["google_shopping"]
    items = [dict(sample["item"], title=f"Item {i}") for i in range(5)]
    result, _ = _run("google_shopping", limit=2, items=items)
    assert result.product_count == 2
    assert "Truncated to 2 of 5" in (result.note or "")


def test_empty_results_noted():
    result, _ = _run("google_shopping", items=[])
    assert result.product_count == 0
    assert result.products == []
    assert "no products" in (result.note or "").lower()


def test_items_without_title_skipped():
    sample = SAMPLES["google_shopping"]
    items = [{"price": "$1.00"}, sample["item"]]
    result, _ = _run("google_shopping", items=items)
    assert result.product_count == 1


# ---------------------------------------------------------------------------
# Conditional tool registration in server.py
# ---------------------------------------------------------------------------


def _reload_server(monkeypatch, key_value):
    if key_value is None:
        monkeypatch.delenv(API_KEY_ENV, raising=False)
    else:
        monkeypatch.setenv(API_KEY_ENV, key_value)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    return importlib.import_module("shopping_search_mcp.server")


def test_search_serp_hidden_without_key(monkeypatch):
    module = _reload_server(monkeypatch, None)
    names = [t.name for t in asyncio.run(module.server.list_tools())]
    assert "search" in names
    assert "search_serp" not in names


def test_search_serp_visible_with_key(monkeypatch):
    module = _reload_server(monkeypatch, "test-key")
    tools = asyncio.run(module.server.list_tools())
    names = [t.name for t in tools]
    assert "search" in names
    assert "search_serp" in names
    tool = next(t for t in tools if t.name == "search_serp")
    enum = tool.input_schema["properties"]["platform"]["enum"]
    assert set(enum) == set(SERP_PLATFORMS)
    assert len(enum) == 16


def test_serp_platforms_tuple_matches_module():
    assert set(SERP_PLATFORMS) == set(SAMPLES)
    assert serpapi.SERP_PLATFORMS == SERP_PLATFORMS


def test_tool_error_conversion(monkeypatch):
    """SerpApiError must surface as ToolError so the API's message (key,
    quota, HTTP status) reaches the model instead of a generic wrapper."""
    from mcp.server.mcpserver.exceptions import ToolError

    module = _reload_server(monkeypatch, "test-key")

    async def boom(*args, **kwargs):
        raise module.SerpApiError("SerpApi rate limit hit (HTTP 429): quota")

    monkeypatch.setattr(module, "_search_serp", boom)
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(module.search_serp("amazon", "coffee"))
    assert "quota" in str(excinfo.value)
