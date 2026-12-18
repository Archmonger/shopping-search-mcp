"""Parser tests against fixtures captured from real Google Shopping pages.

Fixtures were extracted verbatim from live results pages (query "dgx spark"
and "dyson airwrap"); obfuscated class names in them are whatever Google
served at capture time — the parser must rely on attribute anchors, not
class names.
"""

from pathlib import Path

import pytest

from google_shopping_mcp.shopping import (
    BlockedError,
    parse_search_page,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def dgx_result():
    page = (FIXTURES / "dgx_spark_cards.html").read_text()
    return parse_search_page(page, query="dgx spark")


@pytest.fixture(scope="module")
def dyson_result():
    page = (FIXTURES / "dyson_cards.html").read_text()
    return parse_search_page(page, query="dyson airwrap")


class TestDgxSparkFixture:
    def test_product_count(self, dgx_result):
        assert dgx_result.product_count == 6
        assert len(dgx_result.products) == 6
        assert dgx_result.note is None

    def test_first_product_full_fields(self, dgx_result):
        p = dgx_result.products[0]
        assert p.title == "NVIDIA DGX Spark"
        assert p.price == "$8,910.69"
        assert p.price_value == pytest.approx(8910.69)
        assert p.currency == "USD"
        assert p.foreign_price == "€8,304"
        assert p.foreign_price_value == pytest.approx(8304.0)
        assert p.foreign_currency == "EUR"
        assert p.merchant == "Serversimply.com"
        assert p.more_offers is True
        assert p.rating == pytest.approx(5.0)
        assert p.review_count == 28
        assert p.card_id == "11266020800050963053"
        assert p.product_id == "474606539989658672"

    def test_walmart_card_with_free_delivery(self, dgx_result):
        p = dgx_result.products[1]
        assert p.title.startswith("Nvidia DGX Spark AI PC 128gb")
        assert p.price_value == pytest.approx(8699.99)
        assert p.merchant == "Walmart - HyperTech"
        assert p.delivery_note == "Free delivery"
        assert p.foreign_price is None

    def test_was_price_card(self, dgx_result):
        p = dgx_result.products[5]
        assert p.title.startswith("DGA Spark Vortex")
        assert p.price == "$15.99"
        assert p.was_price == "$17"
        assert p.was_price_value == pytest.approx(17.0)

    def test_links_are_shopping_deep_links(self, dgx_result):
        for p in dgx_result.products:
            assert p.link.startswith("https://www.google.com/search?udm=28&hl=en&gl=us&q=")
            assert "dgx" in p.link.lower() or "spark" in p.link.lower()

    def test_no_rating_card(self, dgx_result):
        p = dgx_result.products[3]
        assert p.rating is None
        assert p.review_count is None


class TestDysonFixture:
    def test_product_count(self, dyson_result):
        assert dyson_result.product_count == 6

    def test_discount_card(self, dyson_result):
        # "Hair Styling Accessory Kit ..." card: 69% OFF, Was $12, no rating.
        p = next(x for x in dyson_result.products if x.title.startswith("Hair Styling Accessory Kit"))
        assert p.price == "$3.67"
        assert p.was_price == "$12"
        assert p.discount_pct == pytest.approx(69.0)
        assert p.rating is None

    def test_first_product(self, dyson_result):
        p = dyson_result.products[0]
        assert p.title.startswith("3-in-1 Hot Air Styler")
        assert p.price_value == pytest.approx(32.92)
        assert p.merchant == "Walmart - WYanRUI"
        assert p.more_offers is True
        assert p.rating == pytest.approx(4.8)
        assert p.review_count == 85

    def test_all_have_titles_and_links(self, dyson_result):
        for p in dyson_result.products:
            assert p.title
            assert p.link.startswith("https://www.google.com/search?udm=28")


class TestEdgeCases:
    def test_degraded_page_raises_blocked(self):
        degraded = (
            "<html><head><title>Google Search</title></head><body>"
            "<a href='/httpservice/retry/enablejs?sei=abc'>continue</a>"
            "</body></html>"
        )
        with pytest.raises(BlockedError):
            parse_search_page(degraded, query="x")

    def test_enablejs_marker_raises_blocked(self):
        page = "<html><body>httpservice/retry/enablejs?sei=abc</body></html>"
        with pytest.raises(BlockedError):
            parse_search_page(page, query="x")

    def test_enablejs_marker_with_cards_is_healthy(self):
        # Healthy pages also embed the enablejs fallback link; cards win.
        page = (
            "<html><head><title>x - Google Shopping</title></head><body>"
            "<a href='/httpservice/retry/enablejs?sei=abc'>fallback</a>"
            '<div data-cid="123" data-pid="456"><div role="img" title="Some Product"></div></div>'
            "</body></html>"
        )
        result = parse_search_page(page, query="x")
        assert result.product_count == 1
        assert result.products[0].title == "Some Product"

    def test_healthy_page_without_cards(self):
        page = (
            "<html><head><title>x - Google Shopping</title></head><body>"
            "<div>No results</div></body></html>"
        )
        result = parse_search_page(page, query="nonexistent product xyzzy")
        assert result.product_count == 0
        assert result.products == []
        assert result.note is not None

    def test_estimated_total_extracted(self):
        page = (
            "<html><head><title>x - Google Shopping</title></head><body>"
            "<div aria-label='Search settings'>About 83 results</div>"
            "</body></html>"
        )
        result = parse_search_page(page, query="x")
        assert result.estimated_total == "About 83 results"