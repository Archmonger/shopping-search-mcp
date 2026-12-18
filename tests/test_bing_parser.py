"""Parser tests against a Bing Shopping fixture captured from a real page.

The fixture was extracted verbatim from a live ``bing.com/shop?q=dgx+spark``
page (8 representative cards, including free-shipping, viewed, rated, and
multiple merchants). The parser must rely on attribute/class anchors that
Bing actually emits, and must decode the ad-click redirects to merchant URLs.
"""

from pathlib import Path

import pytest

from shopping_search_mcp.bing import decode_aclick_url, parse_bing_page

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def products():
    page = (FIXTURES / "bing_dgx_spark.html").read_text()
    return parse_bing_page(page)


class TestDecodeAclick:
    def test_decodes_amazon_redirect(self):
        href = (
            "https://www.bing.com/aclick?ld=***&ui=***"
            "&u=aHR0cHMlM2ElMmYlMmZ3d3cuYW1hem9uLmNvbSUyZnRlc3QlMmZkcCUyZkIwMVRXSE1WTVIlM2ZyZWYlM2RiaW5nc2hvcHBpbmclMjZ0YWclM2RiaW5nc2hvcHBpbmdhLTIw"
            "&sig=abc"
        )
        url = decode_aclick_url(href)
        assert url is not None
        assert url.startswith("https://www.amazon.com/test/dp/B01TWHMVMR")
        assert "ref=bingshopping" in url

    def test_non_aclick_returns_none(self):
        assert decode_aclick_url("https://www.amazon.com/dp/B012345") is None

    def test_aclick_without_u_returns_none(self):
        assert decode_aclick_url("https://www.bing.com/aclick?ld=***") is None

    def test_garbage_u_returns_none(self):
        # 'not-base64' still base64-decodes to junk; must not look like a URL.
        assert decode_aclick_url("https://www.bing.com/aclick?u=!!!!") is None


class TestParseBingPage:
    def test_product_count(self, products):
        # The fixture holds 8 cards; all should parse (none is price-less).
        assert len(products) == 8

    def test_all_have_title_and_link(self, products):
        for p in products:
            assert p.title and p.title.strip()
            assert p.link.startswith("http")

    def test_links_are_decoded_merchant_urls(self, products):
        # Every card in the fixture is an aclick redirect; all should decode
        # to a direct merchant URL, none should remain a bing.com redirect.
        for p in products:
            assert "bing.com/aclick" not in p.link, p.link
            assert p.link.startswith(("http://", "https://"))

    def test_first_product_fields(self, products):
        p = products[0]
        assert p.title.startswith("NVIDIA DGX Spark")
        assert p.price == "$6,949.99"
        assert p.price_value == pytest.approx(6949.99)
        assert p.currency == "USD"
        assert p.merchant == "Amazon.com"

    def test_some_have_prices(self, products):
        priced = [p for p in products if p.price_value is not None]
        assert len(priced) >= 6

    def test_free_shipping_detected(self, products):
        assert any(p.delivery_note == "Free shipping" for p in products)

    def test_rating_detected(self, products):
        rated = [p for p in products if p.rating is not None]
        assert rated, "expected at least one rated card"
        assert all(0 <= r.rating <= 5 for r in rated)

    def test_merchants_present(self, products):
        assert sum(1 for p in products if p.merchant) >= 6

    def test_no_duplicate_cards(self, products):
        keys = [(p.title, p.price, p.merchant) for p in products]
        assert len(keys) == len(set(keys))