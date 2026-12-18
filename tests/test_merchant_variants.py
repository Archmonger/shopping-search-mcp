"""Merchant/segment parsing tests on synthetic cards replicating the exact
combined-aria-label formats observed on live Google Shopping pages
("graphics card" query, 2026-12-17 capture).

These cover segments that the dgx/dyson fixtures lack: Was-prices fused into
the merchant position, condition badges (glued without a space), delivery /
returns notes, and K-suffix review counts.
"""

import pytest

from shopping_search_mcp.shopping import parse_search_page

# Combined-label formats captured verbatim from live pages:
CASES = [
    # (combined label, title, price label, rating label, expected merchant)
    (
        "GIGABYTE Radeon RX 9060 XT GAMING. 11% OFF. Also nearby. "
        "Current Price: $759.99. Was $857. Newegg.com. Free delivery. "
        "30-day returns. Rated 4.8 out of 5. 945 reviews. "
        "Go to product viewer for this item.",
        "GIGABYTE Radeon RX 9060 XT GAMING",
        "Current Price: $759.99. Was $857. ",
        "Rated 4.8 out of 5. 945 reviews. ",
        "Newegg.com",
    ),
    (
        "Matrox Graphics Matrox M9120 Plus. Current Price: $237.60. "
        "Pre-owned.eBay - hyin-2012. Rated 4.8 out of 5. 85 reviews. "
        "Go to product viewer for this item.",
        "Matrox Graphics Matrox M9120 Plus",
        "Current Price: $237.60. ",
        "Rated 4.8 out of 5. 85 reviews. ",
        "eBay - hyin-2012",
    ),
    (
        "04G-P4-2974-AR - EVGA GeForce GTX 970. Current Price: $761.20. "
        "Refurbished.US IT Hardware. Rated 4.0 out of 5. 12 reviews. "
        "Go to product viewer for this item.",
        "04G-P4-2974-AR - EVGA GeForce GTX 970",
        "Current Price: $761.20. ",
        "Rated 4.0 out of 5. 12 reviews. ",
        "US IT Hardware",
    ),
    (
        "Asus Dual GeForce RTX 3060 V2 12GB GDDR6 Graphics Card. 5% OFF. "
        "Current Price: $462.99. Was $488. Walmart - Newegg Inc.. "
        "Free delivery by Mon. Rated 4.8 out of 5. 1.5K reviews. "
        "Go to product viewer for this item.",
        "Asus Dual GeForce RTX 3060 V2 12GB GDDR6 Graphics Card",
        "Current Price: $462.99. Was $488. ",
        "Rated 4.8 out of 5. 1.5K reviews. ",
        "Walmart - Newegg Inc.",
    ),
    (
        "XFX Swift AMD Radeon RX 9060XT 16GB GDDR6. Current Price: $749.99. "
        "Was $860. Best Buy. Rated 5.0 out of 5. 656 reviews. "
        "Go to product viewer for this item.",
        "XFX Swift AMD Radeon RX 9060XT 16GB GDDR6",
        "Current Price: $749.99. Was $860. ",
        "Rated 5.0 out of 5. 656 reviews. ",
        "Best Buy",
    ),
    (
        # "Newegg" must NOT be eaten by the "New" condition badge.
        "SongryVGA Low Profile Graphics Card. 15% OFF. Current Price: "
        "$229.85. Was $271. Newegg.com - SongryVGA Official. Free delivery. "
        "Go to product viewer for this item.",
        "SongryVGA Low Profile Graphics Card",
        "Current Price: $229.85. Was $271. ",
        "",
        "Newegg.com - SongryVGA Official",
    ),
    (
        "Pny Nvidia GeForce RTX 5070 OC Triple Fan. 7% OFF. Nearby, 3 mi. "
        "Current Price: $899.00. Was $969. Walmart & more. "
        "Free next-day delivery. Free 90-day returns. Rated 4.1 out of 5. "
        "244 reviews. Go to product viewer for this item.",
        "Pny Nvidia GeForce RTX 5070 OC Triple Fan",
        "Current Price: $899.00. Was $969. ",
        "Rated 4.1 out of 5. 244 reviews. ",
        "Walmart",
    ),
]


def _card(combined: str, title: str, price_label: str, rating_label: str) -> str:
    rating_el = (
        f'<div aria-label="{rating_label}"></div>' if rating_label else ""
    )
    return (
        '<div data-cid="1" data-pid="2" data-oid="3" data-gid="4">'
        f'<div role="img" title="{title}"></div>'
        f'<div aria-label="{price_label}"></div>'
        f'<div jsname="ZvZkAe" aria-label="{combined}"></div>'
        f"{rating_el}"
        "</div>"
    )


@pytest.mark.parametrize(
    "combined,title,price_label,rating_label,expected_merchant", CASES
)
def test_merchant_extraction(
    combined, title, price_label, rating_label, expected_merchant
):
    page = (
        "<html><body>"
        + _card(combined, title, price_label, rating_label)
        + "</body></html>"
    )
    result = parse_search_page(page, query="graphics card")
    assert result.product_count == 1
    p = result.products[0]
    assert p.merchant == expected_merchant
    assert p.title == title


def test_was_price_and_discount():
    combined, title, price_label, rating_label, _ = CASES[0]
    page = "<html><body>" + _card(combined, title, price_label, rating_label) + "</body></html>"
    p = parse_search_page(page, query="x").products[0]
    assert p.price == "$759.99"
    assert p.was_price == "$857"
    assert p.was_price_value == pytest.approx(857.0)
    assert p.discount_pct == pytest.approx(11.0)
    assert p.delivery_note == "Free delivery"
    assert p.rating == pytest.approx(4.8)
    assert p.review_count == 945


def test_k_suffix_review_count():
    combined, title, price_label, rating_label, _ = CASES[3]
    page = "<html><body>" + _card(combined, title, price_label, rating_label) + "</body></html>"
    p = parse_search_page(page, query="x").products[0]
    assert p.review_count == 1500
    assert p.delivery_note == "Free delivery by Mon"


def test_newegg_not_eaten_by_new_badge():
    combined, title, price_label, rating_label, expected = CASES[5]
    assert expected == "Newegg.com - SongryVGA Official"  # sanity on the case data


def test_more_offers_flag():
    combined, title, price_label, rating_label, expected = CASES[6]
    page = "<html><body>" + _card(combined, title, price_label, rating_label) + "</body></html>"
    p = parse_search_page(page, query="x").products[0]
    assert p.merchant == "Walmart"
    assert p.more_offers is True


def test_card_text_fallback_ignores_title_numbers():
    """No jsname combined label: merchant comes from the hidden text summary.
    Title numbers ("RTX 3060", "12GB") must not be mistaken for the price —
    only currency-symbolled money counts (regression test)."""
    card = (
        '<div data-cid="1">'
        '<div role="img" title="Asus Dual GeForce RTX 3060 V2 12GB GDDR6"></div>'
        '<div aria-label="Current Price: $462.99. "></div>'
        "<div>Asus Dual GeForce RTX 3060 V2 12GB GDDR6$462.99"
        "Walmart - Newegg Inc.4.8(85)</div>"
        "</div>"
    )
    p = parse_search_page(f"<html><body>{card}</body></html>", query="x").products[0]
    assert p.price == "$462.99"
    assert p.merchant == "Walmart - Newegg Inc."


def test_card_text_fallback_with_foreign_price():
    card = (
        '<div data-cid="1">'
        '<div role="img" title="NVIDIA DGX Spark"></div>'
        '<div aria-label="Current Price: $8,910.69. Foreign Price: €8,304. "></div>'
        "<div>NVIDIA DGX Spark$8,910.69(€8,304)Serversimply.com & more5.0(28)</div>"
        "</div>"
    )
    p = parse_search_page(f"<html><body>{card}</body></html>", query="x").products[0]
    assert p.merchant == "Serversimply.com"
    assert p.more_offers is True