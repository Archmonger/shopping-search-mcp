"""Live end-to-end tests against the real Google Shopping endpoint.

Deselected by default (see addopts in pyproject.toml). Run with:

    GOOGLE_SHOPPING_LIVE=1 uv run pytest -m live

Cookies come from GOOGLE_COOKIES / GOOGLE_COOKIES_FILE (see cookies.py).
"""

import asyncio

import pytest

from google_shopping_mcp.cookies import current_header
from google_shopping_mcp.shopping import fetch_search_html, parse_search_page

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def cookie_header():
    header = current_header()
    if not header:
        pytest.skip("no GOOGLE_COOKIES/GOOGLE_COOKIES_FILE configured")
    return header


def test_live_search_returns_dgx_spark_products(cookie_header):
    html, url = asyncio.run(fetch_search_html("dgx spark", cookie_header=cookie_header))
    assert "google.com" in url
    result = parse_search_page(html, query="dgx spark")
    assert result.resolved_url is None or result.resolved_url  # informational
    assert result.product_count >= 10, f"expected >=10 products, got {result.product_count}"
    assert any("spark" in p.title.lower() for p in result.products)
    assert sum(1 for p in result.products if p.price_value is not None) >= 5
    assert sum(1 for p in result.products if p.merchant) >= 5


def test_live_search_second_query(cookie_header):
    html, _ = asyncio.run(fetch_search_html("dyson airwrap", cookie_header=cookie_header))
    result = parse_search_page(html, query="dyson airwrap")
    assert result.product_count >= 10
    assert any("dyson" in p.title.lower() or "airwrap" in p.title.lower() for p in result.products)