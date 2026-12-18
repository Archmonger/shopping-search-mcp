"""Unit tests for the OpenWebNinja client (search_ninja) — fully offline.

No network: requests go through an ``httpx.MockTransport`` seam. Response
shapes come from the provider's own OpenAPI examples, saved in
``tests/fixtures/openwebninja_samples.json``.
"""

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

from shopping_search_mcp import openwebninja
from shopping_search_mcp.openwebninja import (
    API_KEY_ENV,
    OpenWebNinjaError,
    _build_params,
    search_ninja,
)

FIXTURES = Path(__file__).parent / "fixtures" / "openwebninja_samples.json"
SAMPLES = json.loads(FIXTURES.read_text())

ALL_PLATFORMS = [
    "amazon",
    "walmart",
    "target",
    "ebay",
    "aliexpress",
    "costco",
    "best-buy",
    "wayfair",
    "home-depot",
    "lowes",
    "google-shopping",
]


@pytest.fixture(autouse=True)
def _dummy_api_key(monkeypatch):
    """Offline tests never hit the network; the key only needs to exist."""
    monkeypatch.setenv(API_KEY_ENV, "test-key-not-real")


def _run(platform: str, *, limit: int = 10, **kwargs):
    """Call search_ninja against a mock transport; return (result, request)."""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        products = [SAMPLES[platform]] if platform in SAMPLES else []
        return httpx.Response(
            200,
            json={"status": "OK", "data": {"products": products}},
            request=request,
        )

    async def main():
        return await search_ninja(
            platform,  # type: ignore[arg-type]
            "dgx spark",
            limit=limit,
            _transport=httpx.MockTransport(handler),
            **kwargs,
        )

    return asyncio.run(main()), captured["request"]


# ---------------------------------------------------------------------------
# API key handling
# ---------------------------------------------------------------------------


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(OpenWebNinjaError, match=API_KEY_ENV):
        asyncio.run(search_ninja("amazon", "x"))


def test_key_is_sent_as_x_api_key(monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, "test-key-123")
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"data": {"products": []}}, request=request)

    asyncio.run(
        search_ninja(
            "amazon",
            "x",
            _transport=httpx.MockTransport(handler),
        )
    )
    assert captured["request"].headers["x-api-key"] == "test-key-123"


# ---------------------------------------------------------------------------
# Parameter mapping
# ---------------------------------------------------------------------------


def test_params_google_shopping():
    params = _build_params(
        "google-shopping", "dgx spark", limit=10, hl="en", gl="us",
        sort_by=None, min_price=None, max_price=None,
    )
    assert params["q"] == "dgx spark"
    assert params["limit"] == 10
    assert params["country"] == "us"
    assert params["language"] == "en"
    assert "query" not in params


def test_params_amazon_country_and_filters():
    params = _build_params(
        "amazon", "dgx spark", limit=10, hl="en", gl="de",
        sort_by="LOWEST_PRICE", min_price=10.0, max_price=500.0,
    )
    assert params["query"] == "dgx spark"
    assert params["country"] == "DE"
    assert params["sort_by"] == "LOWEST_PRICE"
    assert params["min_price"] == 10.0
    assert params["max_price"] == 500.0
    assert "limit" not in params  # amazon pages server-side


def test_params_ebay_domain_map():
    params = _build_params(
        "ebay", "iphone", limit=10, hl="en", gl="gb",
        sort_by=None, min_price=None, max_price=None,
    )
    assert params["domain"] == "co.uk"


def test_params_walmart_domain_and_limit():
    params = _build_params(
        "walmart", "iphone", limit=80, hl="en", gl="ca",
        sort_by=None, min_price=None, max_price=None,
    )
    assert params["domain"] == "ca"
    assert params["limit"] == 60  # clamped to the API max
    assert params["page"] == 1


def test_params_costco_no_page():
    params = _build_params(
        "costco", "hoodie", limit=10, hl="en", gl="us",
        sort_by=None, min_price=None, max_price=None,
    )
    assert "page" not in params
    assert "limit" not in params
    assert params["country"] == "US"


def test_params_wayfair_page_size_enum():
    for limit, expected in [(10, 24), (30, 48), (90, 96)]:
        params = _build_params(
            "wayfair", "sofa", limit=limit, hl="en", gl="us",
            sort_by=None, min_price=None, max_price=None,
        )
        assert params["items_per_page"] == expected


def test_params_home_depot_page_size_clamped():
    params = _build_params(
        "home-depot", "drill", limit=80, hl="en", gl="us",
        sort_by=None, min_price=None, max_price=None,
    )
    assert params["items_per_page"] == 48


def test_params_price_filters_skipped_for_unsupported():
    # walmart is not in the price-filtered set
    params = _build_params(
        "walmart", "tv", limit=10, hl="en", gl="us",
        sort_by=None, min_price=1.0, max_price=9.0,
    )
    assert "min_price" not in params
    assert "max_price" not in params


# ---------------------------------------------------------------------------
# Response normalization (per platform, from provider-documented examples)
# ---------------------------------------------------------------------------


def test_normalize_amazon():
    result, _ = _run("amazon")
    p = result.products[0]
    assert p.title.startswith("Tracfone | Motorola Moto g Play 2024")
    assert p.price == "$39.88"
    assert p.price_value == pytest.approx(39.88)
    assert p.currency == "USD"
    assert p.rating == pytest.approx(4.3)
    assert p.review_count == 856
    assert p.merchant == "Amazon"
    assert p.link == "https://www.amazon.com/dp/B0CTW8TXGH"
    assert p.product_id == "B0CTW8TXGH"
    assert result.source == "ninja"
    assert result.product_count == 1


def test_normalize_walmart_uses_numeric_price_not_monthly_display():
    result, _ = _run("walmart")
    p = result.products[0]
    # price_display is the subscription artifact "$15.25/month" — must not win
    assert p.price == "$15.25"
    assert p.price_value == pytest.approx(15.25)
    assert p.currency == "USD"
    assert p.rating == pytest.approx(4.5)
    assert p.review_count == 128
    assert p.merchant == "Walmart.com"
    assert p.product_id == "745Y6SRSVFSX"


def test_normalize_target():
    result, _ = _run("target")
    p = result.products[0]
    assert p.price == "$24.99"
    assert p.price_value == pytest.approx(24.99)
    assert p.rating == pytest.approx(4.29)
    assert p.review_count == 107
    assert p.merchant == "Heyday"
    assert p.product_id == "95017801"


def test_normalize_ebay():
    result, _ = _run("ebay")
    p = result.products[0]
    assert p.price == "$400.49"
    assert p.price_value == pytest.approx(400.49)
    assert p.merchant == "wireless-source"
    assert p.product_id == "287062440001"


def test_normalize_aliexpress():
    result, _ = _run("aliexpress")
    p = result.products[0]
    assert p.price == "US $45.89"
    assert p.price_value == pytest.approx(45.89)
    assert p.product_id == "1005013139152310"


def test_normalize_costco():
    result, _ = _run("costco")
    p = result.products[0]
    assert p.title == "Nike Women's Fleece Hoodie"
    assert p.price == "$37.99"
    assert p.price_value == pytest.approx(37.99)
    assert p.rating == pytest.approx(4.263199806213379)
    assert p.merchant == "Costco"
    assert p.product_id == "1894847"


def test_normalize_best_buy():
    result, _ = _run("best-buy")
    p = result.products[0]
    assert p.price == "$329.99"
    assert p.rating == pytest.approx(4.6)
    assert p.review_count == 694
    assert p.product_id == "6668412"


def test_normalize_wayfair():
    result, _ = _run("wayfair")
    p = result.products[0]
    assert p.price_value == pytest.approx(640)
    assert p.price == "$640.00"
    assert p.currency == "USD"
    assert p.rating == pytest.approx(4)
    assert p.merchant == "Ebern Designs"
    assert p.product_id == "W110457689"


def test_normalize_lowes():
    result, _ = _run("lowes")
    p = result.products[0]
    assert p.price == "$129.00"
    assert p.price_value == pytest.approx(129)
    assert p.rating == pytest.approx(4.9)
    assert p.review_count == 96
    assert p.product_id == "5016412045"


def test_normalize_google_shopping():
    result, _ = _run("google-shopping")
    p = result.products[0]
    assert p.title == "Nike Men's Dunk Low Retro"
    assert p.price == "$115.00"
    assert p.price_value == pytest.approx(115.0)
    assert p.merchant == "Nike"
    assert p.link.startswith("https://www.nike.com/")  # merchant-direct URL
    assert p.offer_id == "8835386203856143595"
    assert p.review_count == 10083


def test_normalize_home_depot_synthetic():
    """home-depot has no provider example; feed the documented field names."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={
                "data": {
                    "products": [
                        {
                            "name": "Ryobi 18V ONE+ Drill",
                            "item_id": "1001234567",
                            "sku_id": "SKU-1",
                            "current_price": 99.0,
                            "original_price": 129.0,
                            "currency": "USD",
                            "rating": 4.7,
                            "total_reviews": 220,
                            "brand": "Ryobi",
                            "url": "https://www.homedepot.com/p/Ryobi-Drill/1001234567",
                            "delivery": "Free delivery",
                        }
                    ]
                }
            },
            request=request,
        )

    result = asyncio.run(
        search_ninja(
            "home-depot",
            "drill",
            _transport=httpx.MockTransport(handler),
        )
    )
    p = result.products[0]
    assert p.title == "Ryobi 18V ONE+ Drill"
    assert p.price == "$99.00"
    assert p.was_price == "$129.00"
    assert p.rating == pytest.approx(4.7)
    assert p.review_count == 220
    assert p.product_id == "1001234567"


# ---------------------------------------------------------------------------
# Truncation and empty results
# ---------------------------------------------------------------------------


def test_truncation_to_limit():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={"data": {"products": [SAMPLES["amazon"]] * 3}},
            request=request,
        )

    result = asyncio.run(
        search_ninja("amazon", "x", limit=2, _transport=httpx.MockTransport(handler))
    )
    assert result.product_count == 2
    assert "truncated to 2" in (result.note or "")


def test_empty_results_note():
    result, _ = _run("home-depot")
    assert result.product_count == 0
    assert result.note and "No products returned" in result.note


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def _error_run(status: int, body=None, headers=None):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json=body if body is not None else {"message": "boom"},
            headers=headers or {},
            request=request,
        )

    return asyncio.run(
        search_ninja(
            "amazon",
            "x",
            _transport=httpx.MockTransport(handler),
        )
    )


def test_error_401_mentions_key():
    with pytest.raises(OpenWebNinjaError, match=r"rejected the API key.*401"):
        _error_run(401)


def test_error_429_mentions_quota():
    with pytest.raises(OpenWebNinjaError, match=r"quota exhausted.*429"):
        _error_run(429, headers={"x-ratelimit-requests-remaining": "0"})


def test_error_500_backend_message():
    with pytest.raises(OpenWebNinjaError, match=r"HTTP 500.*boom"):
        _error_run(
            500,
            body={"status": "ERROR", "error": {"message": "boom", "code": 400}},
        )


# ---------------------------------------------------------------------------
# Conditional tool registration in server.py
# ---------------------------------------------------------------------------


def _reload_server_with_key(monkeypatch, key_value):
    if key_value is None:
        monkeypatch.delenv(API_KEY_ENV, raising=False)
    else:
        monkeypatch.setenv(API_KEY_ENV, key_value)
    for mod in list(sys.modules):
        if mod.startswith("shopping_search_mcp"):
            del sys.modules[mod]
    module = importlib.import_module("shopping_search_mcp.server")
    return module


def test_search_ninja_hidden_without_key(monkeypatch):
    module = _reload_server_with_key(monkeypatch, None)
    tools = asyncio.run(module.server.list_tools())
    names = [t.name for t in tools]
    assert "search" in names
    assert "search_ninja" not in names
    assert "google_shopping_search" not in names


def test_search_ninja_visible_with_key(monkeypatch):
    module = _reload_server_with_key(monkeypatch, "test-key")
    tools = asyncio.run(module.server.list_tools())
    names = [t.name for t in tools]
    assert "search" in names
    assert "search_ninja" in names
    ninja = next(t for t in tools if t.name == "search_ninja")
    enum = ninja.input_schema["properties"]["platform"]["enum"]
    assert set(enum) == set(ALL_PLATFORMS)


def test_search_tool_source_enum(monkeypatch):
    module = _reload_server_with_key(monkeypatch, None)
    tools = asyncio.run(module.server.list_tools())
    search_tool = next(t for t in tools if t.name == "search")
    enum = search_tool.input_schema["properties"]["source"]["enum"]
    assert enum == ["auto", "google", "bing", "duckduckgo"]


def test_tool_error_conversion(monkeypatch):
    """OpenWebNinjaError must surface as ToolError so the API's message
    (key, quota, HTTP status) reaches the model, not a generic wrapper."""
    from mcp.server.mcpserver.exceptions import ToolError

    module = _reload_server_with_key(monkeypatch, "test-key")

    async def boom(*args, **kwargs):
        raise module.OpenWebNinjaError("quota exhausted (HTTP 402)")

    monkeypatch.setattr(module, "_search_ninja", boom)
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(module.search_ninja("amazon", "coffee"))
    assert "quota exhausted" in str(excinfo.value)
