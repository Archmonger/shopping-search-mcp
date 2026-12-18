"""DuckDuckGo Shopping provider.

DuckDuckGo's shopping vertical (``https://duckduckgo.com/?ia=shopping&q=...``)
is a JS-rendered React module backed by an internal JSON API::

    GET https://links.duckduckgo.com/m.js?shopping=1&o=json&q=<query>&mkt=<market>

This is the same endpoint the browser frontend calls for the shopping
module. Unlike the ``duckduckgo.com`` page itself (a JS-only shell whose
async endpoints such as ``/d.js`` serve a JavaScript anomaly-detection
challenge to non-browser clients), the ``links.duckduckgo.com`` data API
serves cookieless HTTP clients directly — verified working with plain
httpx from this host in December 2026, no cookies, no tokens.

The response's ``source`` field is ``"bing_shopping"``: DuckDuckGo's
product data comes from Bing's index, so the market parameter uses Bing
market codes (:func:`bing.market_for_gl`) and prices/merchants mirror Bing
Shopping. Product links are DuckDuckGo redirects — like Google, DDG does
not expose merchant product URLs in the server payload.

Each response carries up to ~30 products. The API does not expose usable
pagination (the ``pagination`` block reports zero pages and offset
parameters have no reliable effect), so results are a single page.

Response shape (verified 2026-12 against m.js?q=dgx+spark):

* ``success`` (bool), ``source`` (str), ``results`` (list of ~30 items),
  ``pagination``, ``filters`` (Brand/Price/Seller facets), ``sort_options``,
  ``ads``, ``explore_by_items``.
* Item fields: ``heading`` (title), ``price`` (``"$9,999.00"``),
  ``low_price`` (pre-discount price, often empty), ``rating``/``reviews``
  (ints; 0 means none), ``brand`` (merchant name), ``abstract``, ``img``,
  ``url``/``url_ed`` (DDG redirect links with tracking payloads),
  ``free_listing`` (int flag).
"""

from __future__ import annotations

import httpx

from .bing import market_for_gl
from .shopping import (
    DEFAULT_TIMEOUT,
    USER_AGENT,
    GoogleShoppingError,
    Product,
    ShoppingSearchResult,
    _clean,
    _parse_money,
)

__all__ = [
    "DuckDuckGoShoppingError",
    "fetch_ddg_shopping_json",
    "parse_ddg_shopping",
    "search_ddg",
]

DDG_MJS_URL = "https://links.duckduckgo.com/m.js"

DDG_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://duckduckgo.com/",
}


class DuckDuckGoShoppingError(GoogleShoppingError):
    """Raised when the DuckDuckGo Shopping provider fails."""


def _positive_int(value: object) -> int | None:
    """DDG reports rating/reviews as ints; 0 means 'none'."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, float) and value > 0:
        return int(value)
    return None


def parse_ddg_shopping(data: dict) -> list[Product]:
    """Normalize m.js shopping JSON items into :class:`Product` models."""
    products: list[Product] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("heading"))
        if not title:
            continue

        raw_price = item.get("price")
        display = (
            raw_price.strip()
            if isinstance(raw_price, str) and raw_price.strip()
            else None
        )
        value, currency = _parse_money(display)

        raw_low = item.get("low_price")
        was_display = (
            raw_low.strip()
            if isinstance(raw_low, str) and raw_low.strip()
            else None
        )
        was_value: float | None = None
        if was_display:
            was_value, _ = _parse_money(was_display)
            if was_value is not None and was_display == display:
                # Not a real "was" price when identical to the current one.
                was_display = None
                was_value = None

        discount_pct: float | None = None
        if (
            value is not None
            and was_value is not None
            and was_value > 0
            and was_value > value
        ):
            discount_pct = round((was_value - value) / was_value * 100)

        rating = _positive_int(item.get("rating"))
        merchant = _clean(item.get("brand")) or None

        products.append(
            Product(
                title=title,
                price=display,
                price_value=value,
                currency=currency,
                was_price=was_display,
                was_price_value=was_value,
                discount_pct=discount_pct,
                rating=float(rating) if rating is not None else None,
                review_count=_positive_int(item.get("reviews")),
                merchant=merchant,
                link=item.get("url") if isinstance(item.get("url"), str) else "",
            )
        )
    return products


async def fetch_ddg_shopping_json(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    timeout: float = DEFAULT_TIMEOUT,
    _transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict, str]:
    """Fetch the m.js shopping JSON; return (data, request_url).

    ``hl`` is accepted for interface symmetry with the other providers;
    the data API is market-scoped via ``mkt`` only.
    """
    params = {"shopping": "1", "o": "json", "q": query, "mkt": market_for_gl(gl)}
    async with httpx.AsyncClient(
        headers=DDG_HEADERS, timeout=timeout, transport=_transport
    ) as client:
        response = await client.get(DDG_MJS_URL, params=params)

    if response.status_code != 200:
        raise DuckDuckGoShoppingError(
            f"DuckDuckGo Shopping returned HTTP {response.status_code}. The "
            "endpoint may be gating this client, or the query may be "
            "invalid. Detail: " + (response.text or "")[:200]
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise DuckDuckGoShoppingError(
            "DuckDuckGo Shopping returned a non-JSON response (possible "
            "challenge page): " + (response.text or "")[:200]
        ) from exc
    if not isinstance(data, dict):
        raise DuckDuckGoShoppingError(
            "DuckDuckGo Shopping returned an unexpected payload shape."
        )
    if data.get("success") is not True:
        detail = str(data.get("error") or data)[:200]
        raise DuckDuckGoShoppingError(
            f"DuckDuckGo Shopping reported failure: {detail}"
        )
    return data, str(response.url)


async def search_ddg(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    timeout: float = DEFAULT_TIMEOUT,
    _transport: httpx.AsyncBaseTransport | None = None,
) -> ShoppingSearchResult:
    """Search DuckDuckGo Shopping and return structured results."""
    data, url = await fetch_ddg_shopping_json(
        query, hl=hl, gl=gl, timeout=timeout, _transport=_transport
    )
    products = parse_ddg_shopping(data)
    if not products:
        raise DuckDuckGoShoppingError(
            "DuckDuckGo Shopping returned no product cards (layout change, "
            "client challenge, or a genuinely empty result set)."
        )
    return ShoppingSearchResult(
        query=query,
        resolved_url=url,
        source="duckduckgo",
        product_count=len(products),
        products=products,
    )