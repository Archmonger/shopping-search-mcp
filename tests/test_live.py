"""Live end-to-end tests against the real Google Shopping endpoint.

Deselected by default (see addopts in pyproject.toml). Run with:

    GOOGLE_SHOPPING_LIVE=1 uv run pytest -m live

Cookies come from GOOGLE_COOKIES / GOOGLE_COOKIES_FILE (see cookies.py).
"""

import asyncio

import pytest

from shopping_search_mcp.cookies import current_header
from shopping_search_mcp.shopping import search_shopping

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def cookie_header():
    header = current_header()
    if not header:
        pytest.skip("no GOOGLE_COOKIES/GOOGLE_COOKIES_FILE configured")
    return header


def test_live_search_returns_dgx_spark_products(cookie_header):
    # Exercises the full tool path including the relevance-scored retry loop.
    result = asyncio.run(search_shopping("dgx spark", cookie_header=cookie_header))
    assert result.product_count >= 10, (
        f"expected >=10 products, got {result.product_count} (note: {result.note})"
    )
    assert sum(1 for p in result.products if "spark" in p.title.lower() or "dgx" in p.title.lower()) >= 5, (
        f"results look query-relaxed (note: {result.note})"
    )
    assert sum(1 for p in result.products if p.price_value is not None) >= 5
    assert sum(1 for p in result.products if p.merchant) >= 5


def test_live_search_second_query(cookie_header):
    result = asyncio.run(search_shopping("dyson airwrap", cookie_header=cookie_header))
    assert result.product_count >= 10
    assert any("dyson" in p.title.lower() or "airwrap" in p.title.lower() for p in result.products)


# --- Bing Shopping fallback (no cookies required) -------------------------


def test_live_bing_search_returns_products():
    """Bing serves the full page to cookieless clients; verify the fallback
    path end to end (fetch + aclick decode + parse)."""
    from shopping_search_mcp.bing import search_bing

    result = asyncio.run(search_bing("dgx spark"))
    assert result.source == "bing"
    assert result.product_count >= 10, (
        f"expected >=10 products, got {result.product_count}"
    )
    assert sum(1 for p in result.products if p.price_value is not None) >= 5
    assert sum(1 for p in result.products if p.merchant) >= 5
    # aclick redirects must decode to merchant URLs (or fall back to a
    # bing.com/shop deep link — but never stay an aclick redirect).
    assert not any("bing.com/aclick" in p.link for p in result.products)
    assert any(
        p.link.startswith("https://") and "bing.com/shop" not in p.link
        for p in result.products
    ), "expected at least one decoded merchant URL"


def test_live_fallback_skips_google_when_source_bing():
    """source='bing' must not touch Google at all."""
    from shopping_search_mcp.shopping import search

    result = asyncio.run(search("dgx spark", source="bing"))
    assert result.source == "bing"
    assert result.product_count >= 1


# --- OpenWebNinja e-commerce API (metered; needs OPENWEB_NINJA_API_KEY) ----


def test_live_ninja_amazon_search():
    """One request against the metered OpenWebNinja API — verify the real
    response still matches the documented field shapes. Skipped unless
    OPENWEB_NINJA_API_KEY is set."""
    import os

    from shopping_search_mcp.openwebninja import search_ninja

    if not os.environ.get("OPENWEB_NINJA_API_KEY", "").strip():
        pytest.skip("OPENWEB_NINJA_API_KEY not set")

    result = asyncio.run(
        search_ninja("amazon", "dgx spark", limit=5)
    )
    assert result.source == "ninja"
    assert result.product_count >= 3, (
        f"expected >=3 products, got {result.product_count} (note: {result.note})"
    )
    assert all(p.title for p in result.products)
    assert sum(1 for p in result.products if p.price_value is not None) >= 3
    assert all(p.link.startswith("https://www.amazon.") for p in result.products)