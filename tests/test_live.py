"""Live end-to-end tests against the real Google Shopping endpoint.

Deselected by default (see addopts in pyproject.toml). Run with:

    GOOGLE_SHOPPING_LIVE=1 uv run pytest -m live

Cookies come from GOOGLE_COOKIES / GOOGLE_COOKIES_FILE (see cookies.py).
"""

import asyncio

import pytest

from google_shopping_mcp.cookies import current_header
from google_shopping_mcp.shopping import search_shopping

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