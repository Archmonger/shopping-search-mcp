"""Bing Shopping fallback scraper.

When Google's bot-check gate blocks plain HTTP clients (see ``shopping.py``),
Bing Shopping (``https://www.bing.com/shop``) serves the full results page to
cookieless clients — verified working from this host with no cookies, no
JavaScript, and no bot-check. This module provides the same
:class:`~shopping_search_mcp.shopping.ShoppingSearchResult` shape so callers
don't need to care which engine answered.

Bing markup notes (verified 2026-12 against bing.com/shop?q=dgx+spark):

* Every product card is an ``<a class="br-offLink">`` wrapping a
  ``div.br-offCnt`` card; all cards carry ``rel="sponsored"`` (Bing routes
  shopping through its ads platform).
* Card links are Bing ad-click redirects
  (``https://www.bing.com/aclick?ld=***&u=<base64>&...``). The ``u``
  parameter is *plain base64 of the percent-encoded merchant URL* — decoded
  here so consumers get the direct product link.
* Title: ``div.br-offTtl > span[title]`` (the visible span text is
  truncated with an ellipsis; the title attribute is complete).
* Price: ``div.br-offPrice div.br-price`` (``"$6,949.99"``).
* Merchant: ``span.br-offSlrTxt`` inside ``div.br-offSlr``.
* Rating: ``div.sa_lw_rt`` (``"5.0"``) and review count ``div.sa_rt_num``.
* Free shipping: ``span.br-freeShippingInstance`` / ``span.f-shp-icon``.
"""

from __future__ import annotations

import base64
import binascii
import re
import urllib.parse

import httpx
from lxml import html as lxml_html

from .shopping import (
    DEFAULT_TIMEOUT,
    USER_AGENT,
    GoogleShoppingError,
    Product,
    ShoppingSearchResult,
    _clean,
    _parse_money,
)

BING_SHOP_URL = "https://www.bing.com/shop"

BING_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
        "image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# Bing market codes (mkt parameter) per ISO-3166 country code.
_MARKET_BY_GL = {
    "us": "en-US",
    "ca": "en-CA",
    "gb": "en-GB",
    "uk": "en-GB",
    "au": "en-AU",
    "nz": "en-NZ",
    "ie": "en-IE",
    "in": "en-IN",
    "de": "de-DE",
    "at": "de-AT",
    "ch": "de-CH",
    "fr": "fr-FR",
    "be": "fr-BE",
    "es": "es-ES",
    "mx": "es-MX",
    "it": "it-IT",
    "nl": "nl-NL",
    "pt": "pt-PT",
    "br": "pt-BR",
    "pl": "pl-PL",
    "se": "sv-SE",
    "dk": "da-DK",
    "no": "nb-NO",
    "fi": "fi-FI",
    "jp": "ja-JP",
    "cn": "zh-CN",
    "tw": "zh-TW",
    "kr": "ko-KR",
}


class BingShoppingError(GoogleShoppingError):
    """Raised when the Bing Shopping fallback itself fails."""


def market_for_gl(gl: str) -> str:
    """Map an ISO country code to a Bing market code; unknown -> en-US."""
    return _MARKET_BY_GL.get((gl or "").lower(), "en-US")


def _bing_shop_url(query: str, hl: str, gl: str) -> str:
    """Deep link into Bing Shopping for a query (link fallback)."""
    params = {"q": query, "mkt": market_for_gl(gl)}
    if hl and hl != "en":
        params["setlang"] = hl
    return f"{BING_SHOP_URL}?{urllib.parse.urlencode(params)}"


def decode_aclick_url(href: str) -> str | None:
    """Decode a Bing ad-click redirect to the merchant product URL.

    The ``u`` query parameter is plain base64 of the percent-encoded target
    URL. Returns ``None`` when the link is not an aclick redirect or the
    payload cannot be decoded.
    """
    if "aclick" not in href:
        return None
    match = re.search(r"[?&]u=([^&]+)", href)
    if not match:
        return None
    token = match.group(1)
    for candidate in (token, urllib.parse.unquote(token)):
        try:
            padded = candidate + "=" * (-len(candidate) % 4)
            decoded = base64.b64decode(padded, validate=False).decode(
                "utf-8", "replace"
            )
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
        final = urllib.parse.unquote(decoded)
        if final.startswith(("http://", "https://")):
            return final
    return None


def _first_text(card, xpath: str) -> str | None:
    values = card.xpath(xpath)
    if not values:
        return None
    value = values[0]
    if isinstance(value, str):
        return _clean(value)
    return _clean(value.text_content())


def parse_bing_page(page: str) -> list[Product]:
    """Parse Bing Shopping result cards out of a ``/shop`` page."""
    doc = lxml_html.fromstring(page)
    cards = doc.xpath('//div[contains(@class,"br-offCnt")]')
    products: list[Product] = []
    seen: set[tuple[str | None, str | None, str | None]] = set()

    for card in cards:
        # Title: the span[title] attribute is complete; visible text is
        # ellipsized. Fall back to the visible text, then the image alt.
        title = _first_text(card, './/div[contains(@class,"br-offTtl")]//span/@title')
        if not title:
            spans = card.xpath(
                './/div[contains(@class,"br-offTtl")]//span[normalize-space(text())]'
            )
            title = _clean(spans[0].text_content()) if spans else None
        if not title:
            title = _first_text(card, './/img[contains(@class,"br-offImg")]/@alt')
            if title and title.lower() in ("product image", "image"):
                title = None
        if not title:
            continue

        price_display = _first_text(
            card, './/div[contains(@class,"br-offPrice")]//div[contains(@class,"br-price")]'
        )
        price_value, currency = _parse_money(price_display)

        merchant = _first_text(card, './/span[contains(@class,"br-offSlrTxt")]')

        rating: float | None = None
        rating_raw = _first_text(
            card, './/div[contains(concat(" ",@class," ")," sa_lw_rt ")]'
        )
        if rating_raw:
            try:
                rating = float(re.sub(r"[^\d.]", "", rating_raw))
            except ValueError:
                rating = None
        review_count: int | None = None
        reviews_raw = _first_text(
            card, './/div[contains(concat(" ",@class," ")," sa_rt_num ")]'
        )
        if reviews_raw:
            digits = re.sub(r"[^\d]", "", reviews_raw)
            review_count = int(digits) if digits else None

        delivery_note = None
        if card.xpath(
            './/span[contains(@class,"br-freeShippingInstance")]'
            ' | .//span[contains(@class,"f-shp-icon")]'
        ):
            delivery_note = "Free shipping"

        # Link: decode the aclick redirect; fall back to a Bing Shop deep
        # link so the field is always a usable URL.
        link = _bing_shop_url(title, hl="en", gl="us")
        anchors = card.xpath('ancestor::a[contains(@class,"br-offLink")]/@href')
        if not anchors:
            anchors = card.xpath('ancestor::a[@href]/@href')
        if anchors:
            decoded = decode_aclick_url(anchors[0])
            if decoded:
                link = decoded

        key = (title, price_display, merchant)
        if key in seen:
            continue
        seen.add(key)

        products.append(
            Product(
                title=title,
                price=price_display,
                price_value=price_value,
                currency=currency,
                rating=rating,
                review_count=review_count,
                merchant=merchant,
                delivery_note=delivery_note,
                link=link,
            )
        )
    return products


async def fetch_bing_shopping_html(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[str, str]:
    """Fetch a Bing Shopping results page; return (html, final_url)."""
    params = {"q": query, "mkt": market_for_gl(gl)}
    if hl and hl != "en":
        params["setlang"] = hl
    async with httpx.AsyncClient(
        headers=BING_HEADERS, timeout=timeout, follow_redirects=True
    ) as client:
        response = await client.get(BING_SHOP_URL, params=params)
        response.raise_for_status()
        page = response.text
    if 'class="br-offCnt"' not in page:
        raise BingShoppingError(
            "Bing Shopping returned no product cards. The page layout may have "
            "changed, or Bing may be serving a challenge to this client."
        )
    return page, str(response.url)


async def search_bing(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    timeout: float = DEFAULT_TIMEOUT,
) -> ShoppingSearchResult:
    """Search Bing Shopping and return structured results."""
    page, url = await fetch_bing_shopping_html(query, hl=hl, gl=gl, timeout=timeout)
    products = parse_bing_page(page)
    if not products:
        raise BingShoppingError(
            "Bing Shopping returned a page with no parseable product cards "
            "(unexpected card layout)."
        )
    return ShoppingSearchResult(
        query=query,
        resolved_url=url,
        source="bing",
        product_count=len(products),
        products=products,
    )