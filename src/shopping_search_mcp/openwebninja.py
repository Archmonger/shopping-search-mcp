"""OpenWebNinja Real-Time E-commerce Data API client (product search).

Optional third-party data source behind the ``search_ninja`` MCP tool. The
tool is registered only when ``OPENWEB_NINJA_API_KEY`` is set in the
environment.

API reference (fetched 2026-12):
https://www.openwebninja.com/api/real-time-e-commerce-data/llms.txt

* Base URL: ``https://api.openwebninja.com/realtime-ecommerce-data``
* Auth: ``x-api-key`` header.
* Errors: HTTP 429 with ``{"message": "Too many requests"}``; backend
  failures return ``{"status": "ERROR", "error": {"message": ..., "code": ...}}``.
  Rate-limit state comes back in ``x-ratelimit-requests-remaining`` /
  ``x-ratelimit-requests-reset`` response headers.

Quota note: plans are request-capped (the developer key in use allows
100 requests/month) — callers should use this tool sparingly.

Field mappings were derived from the response examples embedded in the
provider's own OpenAPI spec (``/openapi.json``); the trimmed samples used
by the offline tests live in ``tests/fixtures/openwebninja_samples.json``.
"""

from __future__ import annotations

import os
import re
from typing import Any, Literal

import httpx

from .shopping import (
    DEFAULT_TIMEOUT,
    Product,
    ShoppingSearchResult,
    _clean,
    _parse_money,
)

__all__ = [
    "API_KEY_ENV",
    "OPENWEBNINJA_BASE",
    "Platform",
    "OpenWebNinjaError",
    "search_ninja",
]

OPENWEBNINJA_BASE = "https://api.openwebninja.com/realtime-ecommerce-data"
API_KEY_ENV = "OPENWEB_NINJA_API_KEY"

Platform = Literal[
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

# eBay marketplace domains per 2-letter country code.
_EBAY_DOMAINS = {
    "us": "com",
    "gb": "co.uk",
    "uk": "co.uk",
    "au": "com.au",
    "ca": "ca",
    "de": "de",
    "at": "at",
    "ch": "ch",
    "fr": "fr",
    "be": "be",
    "ie": "ie",
    "it": "it",
    "nl": "nl",
    "es": "es",
    "pl": "pl",
    "se": "se",
    "in": "in",
}

# Platforms that accept a price filter.
_PRICE_FILTERED = {
    "amazon",
    "target",
    "ebay",
    "best-buy",
    "home-depot",
    "lowes",
    "google-shopping",
}


class OpenWebNinjaError(RuntimeError):
    """The OpenWebNinja API returned an error (bad key, quota, backend)."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _api_key() -> str:
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise OpenWebNinjaError(
            f"{API_KEY_ENV} is not set, so the search_ninja tool is unavailable. "
            "Set it to your OpenWebNinja API key to enable e-commerce site "
            "searches (amazon, walmart, ebay, ...)."
        )
    return key


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        match = re.search(r"-?\d+(?:\.\d+)?", text.replace(",", ""))
        if match:
            try:
                return float(match.group(0))
            except ValueError:
                return None
    return None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return int(number) if number is not None else None


def _fmt_money(value: float | None, symbol: str = "$") -> str | None:
    if value is None:
        return None
    return f"{symbol}{value:,.2f}"


def _money(
    display: str | None,
    numeric: Any = None,
    *,
    symbol: str | None = None,
    currency: str | None = None,
) -> tuple[str | None, float | None, str | None]:
    """Normalize a price that may arrive as a display string or a number.

    Returns (display, value, currency). Display strings like "$39.88" are
    parsed with :func:`shopping._parse_money`; bare numbers get the given
    symbol/currency (default ``$``/``USD``).
    """
    if display:
        value, code = _parse_money(display)
        return display, value, code or currency
    value = _to_float(numeric)
    if value is None:
        return None, None, currency
    return _fmt_money(value, symbol or "$"), value, currency or "USD"


# ---------------------------------------------------------------------------
# Request building
# ---------------------------------------------------------------------------


def _build_params(
    platform: Platform,
    query: str,
    *,
    limit: int,
    hl: str,
    gl: str,
    sort_by: str | None,
    min_price: float | None,
    max_price: float | None,
) -> dict[str, Any]:
    """Map the unified tool arguments onto the platform's query params.

    The platforms are not uniform: google-shopping uses ``q`` instead of
    ``query``, ebay/walmart take a marketplace ``domain`` while amazon and
    aliexpress take a ``country`` code, costco has no page/limit at all,
    and wayfair/home-depot page sizes are restricted enums.
    """
    gl_code = (gl or "us").strip().lower()
    params: dict[str, Any] = {}

    if platform == "google-shopping":
        params["q"] = query
        params["limit"] = max(1, min(limit, 50))
        params["country"] = gl_code
        params["language"] = (hl or "en").strip() or "en"
    else:
        params["query"] = query

    if sort_by:
        params["sort_by"] = sort_by
    if min_price is not None and platform in _PRICE_FILTERED:
        params["min_price"] = min_price
    if max_price is not None and platform in _PRICE_FILTERED:
        params["max_price"] = max_price

    # Per-platform page size / country / domain mapping.
    if platform == "walmart":
        params["limit"] = max(1, min(limit, 60))
        params["page"] = 1
        params["domain"] = "ca" if gl_code == "ca" else "us"
    elif platform == "wayfair":
        params["items_per_page"] = 24 if limit <= 24 else (48 if limit <= 48 else 96)
    elif platform == "home-depot":
        params["items_per_page"] = max(1, min(limit, 48))
    elif platform == "ebay":
        params["domain"] = _EBAY_DOMAINS.get(gl_code, "com")
    elif platform in ("amazon", "aliexpress"):
        params["country"] = gl_code.upper()
    elif platform == "costco":
        params["country"] = "CA" if gl_code == "ca" else "US"
        params["language"] = (hl or "en").strip() or "en"
    # target, best-buy, lowes are US-only; no country/domain param.
    return params


# ---------------------------------------------------------------------------
# Response normalization (one extractor per platform, from the provider's
# own documented response examples)
# ---------------------------------------------------------------------------


def _product_amazon(item: dict) -> Product:
    display, value, currency = _money(item.get("product_price"))
    was_display, was_value, _ = _money(item.get("product_original_price"))
    return Product(
        title=_clean(item.get("product_title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=was_display,
        was_price_value=was_value,
        rating=_to_float(item.get("product_star_rating")),
        review_count=_to_int(item.get("product_num_ratings")),
        merchant="Amazon",
        delivery_note=_clean(item.get("delivery")) or None,
        link=item.get("product_url") or "",
        product_id=item.get("asin"),
    )


def _product_walmart(item: dict) -> Product:
    # NOTE: price_display is a subscription artifact ("$15.25/month");
    # use the numeric `price` + list_price instead.
    display, value, currency = _money(
        None,
        item.get("price"),
        symbol=item.get("currency_symbol") or "$",
        currency=item.get("currency"),
    )
    was = _to_float(item.get("list_price"))
    return Product(
        title=_clean(item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was, item.get("currency_symbol") or "$"),
        was_price_value=was,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("review_count")),
        merchant=item.get("seller") or "Walmart",
        link=item.get("url") or "",
        product_id=item.get("product_id") or item.get("us_item_id"),
    )


def _product_target(item: dict) -> Product:
    display, value, currency = _money(
        item.get("price_display"),
        item.get("price"),
        currency=item.get("currency"),
    )
    was = _to_float(item.get("list_price"))
    return Product(
        title=_clean(item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was),
        was_price_value=was,
        discount_pct=_to_float(item.get("discount_percent")),
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("rating_count")),
        merchant=item.get("brand") or "Target",
        link=item.get("url") or "",
        product_id=item.get("tcin"),
    )


def _product_ebay(item: dict) -> Product:
    display, value, currency = _money(None, item.get("price"), currency=item.get("currency"))
    was = _to_float(item.get("original_price"))
    condition = _clean(item.get("condition")) or None
    return Product(
        title=_clean(item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was, currency or "$"),
        was_price_value=was,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("review_count")),
        merchant=item.get("seller_name") or "eBay",
        delivery_note=_clean(item.get("shipping")) or None,
        link=item.get("url") or "",
        product_id=item.get("item_id"),
    )


def _product_aliexpress(item: dict) -> Product:
    display, value, currency = _money(
        item.get("product_formatted_price"),
        item.get("product_price"),
        currency=item.get("currency"),
    )
    was = _to_float(item.get("product_original_price"))
    return Product(
        title=_clean(item.get("product_title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was, "$" if (currency or "USD") == "USD" else None),
        was_price_value=was,
        discount_pct=_to_float(item.get("discount_percent")),
        rating=_to_float(item.get("product_star_rating")),
        merchant=item.get("store_name") or "AliExpress",
        link=item.get("product_url") or "",
        product_id=item.get("product_id"),
    )


def _product_costco(item: dict) -> Product:
    # Costco search items carry no product URL in this API.
    display, value, currency = _money(
        None, item.get("item_location_pricing_salePrice"), currency="USD"
    )
    was = _to_float(item.get("item_location_pricing_listPrice"))
    return Product(
        title=_clean(item.get("item_product_name") or item.get("name")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was),
        was_price_value=was,
        rating=_to_float(item.get("item_ratings")),
        merchant="Costco",
        link=item.get("url") or "",
        product_id=item.get("item_number"),
    )


def _product_best_buy(item: dict) -> Product:
    display, value, currency = _money(None, item.get("price"))
    was = _to_float(item.get("list_price"))
    return Product(
        title=_clean(item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was),
        was_price_value=was,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("review_count")),
        merchant=item.get("brand") or "Best Buy",
        link=item.get("url") or "",
        product_id=item.get("product_id"),
    )


def _product_wayfair(item: dict) -> Product:
    pricing = item.get("pricing") or {}
    display, value, currency = _money(
        None, pricing.get("current_price"), currency=pricing.get("currency")
    )
    return Product(
        title=_clean(item.get("name")),
        price=display,
        price_value=value,
        currency=currency,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("review_count")),
        merchant=item.get("brand") or "Wayfair",
        delivery_note=_clean(item.get("shipping_text")) or None,
        link=item.get("url") or "",
        product_id=item.get("sku"),
    )


def _product_home_depot(item: dict) -> Product:
    display, value, currency = _money(
        item.get("alternate_price_display"),
        item.get("current_price"),
        currency=item.get("currency"),
    )
    was = _to_float(item.get("original_price"))
    return Product(
        title=_clean(item.get("name") or item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was),
        was_price_value=was,
        discount_pct=_to_float(item.get("discount_percentage")),
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("total_reviews")),
        merchant=item.get("brand") or "Home Depot",
        delivery_note=_clean(item.get("delivery")) or None,
        link=item.get("url") or item.get("canonical_url") or "",
        product_id=item.get("item_id") or item.get("sku_id"),
    )


def _product_lowes(item: dict) -> Product:
    display, value, currency = _money(None, item.get("price"))
    was = _to_float(item.get("was_price"))
    return Product(
        title=_clean(item.get("title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=_fmt_money(was),
        was_price_value=was,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("review_count")),
        merchant=item.get("brand") or "Lowe's",
        link=item.get("url") or "",
        product_id=item.get("product_id") or item.get("item_number"),
    )


def _product_google_shopping(item: dict) -> Product:
    offer = item.get("offer") or {}
    display, value, currency = _money(offer.get("price"))
    was_display, was_value, _ = _money(offer.get("original_price"))
    store_rating = _to_float(offer.get("store_rating"))
    return Product(
        title=_clean(item.get("product_title") or offer.get("offer_title")),
        price=display,
        price_value=value,
        currency=currency,
        was_price=was_display,
        was_price_value=was_value,
        rating=_to_float(item.get("product_rating")),
        review_count=_to_int(item.get("product_num_reviews")),
        merchant=offer.get("store_name") or None,
        delivery_note=_clean(offer.get("shipping")) or None,
        link=offer.get("offer_page_url") or item.get("product_page_url") or "",
        product_id=item.get("product_id"),
        offer_id=offer.get("offer_id"),
    )


_EXTRACTORS = {
    "amazon": _product_amazon,
    "walmart": _product_walmart,
    "target": _product_target,
    "ebay": _product_ebay,
    "aliexpress": _product_aliexpress,
    "costco": _product_costco,
    "best-buy": _product_best_buy,
    "wayfair": _product_wayfair,
    "home-depot": _product_home_depot,
    "lowes": _product_lowes,
    "google-shopping": _product_google_shopping,
}


# ---------------------------------------------------------------------------
# Error handling and the high-level call
# ---------------------------------------------------------------------------


def _error_message(resp: httpx.Response) -> str:
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict) and error.get("message"):
                detail = str(error["message"])
            elif body.get("message"):
                detail = str(body["message"])
    except Exception:  # not JSON — fall through to the text snippet
        detail = (resp.text or "").strip()[:200]

    if resp.status_code in (401, 403):
        return (
            f"OpenWebNinja rejected the API key (HTTP {resp.status_code}). "
            f"Check the {API_KEY_ENV} environment variable. {detail}"
        ).strip()
    if resp.status_code == 429:
        remaining = resp.headers.get("x-ratelimit-requests-remaining")
        reset = resp.headers.get("x-ratelimit-requests-reset")
        quota = f" Requests remaining this cycle: {remaining} (resets {reset})."
        if remaining is not None:
            quota += " This plan is capped at 100 requests/month — use sparingly."
        return f"OpenWebNinja quota exhausted (HTTP 429).{quota} {detail}".strip()
    return f"OpenWebNinja API error (HTTP {resp.status_code}): {detail}".strip()


async def search_ninja(
    platform: Platform,
    query: str,
    *,
    limit: int = 10,
    hl: str = "en",
    gl: str = "us",
    sort_by: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    _transport: httpx.AsyncBaseTransport | None = None,
) -> ShoppingSearchResult:
    """Search one e-commerce platform via the OpenWebNinja API.

    ``platform`` selects the site (amazon, walmart, target, ebay,
    aliexpress, costco, best-buy, wayfair, home-depot, lowes, or
    google-shopping). ``hl``/``gl`` map to the platform's language and
    country/marketplace where supported; ``sort_by`` values differ per
    platform (the API validates them).

    Raises :class:`OpenWebNinjaError` on missing key, quota exhaustion, or
    backend errors.
    """
    api_key = _api_key()
    params = _build_params(
        platform,
        query,
        limit=limit,
        hl=hl,
        gl=gl,
        sort_by=sort_by,
        min_price=min_price,
        max_price=max_price,
    )
    url = f"{OPENWEBNINJA_BASE}/{platform}/search"
    headers = {"x-api-key": api_key, "Accept": "application/json"}

    async with httpx.AsyncClient(
        timeout=timeout, headers=headers, transport=_transport
    ) as client:
        resp = await client.get(url, params=params)

    if resp.status_code != 200:
        raise OpenWebNinjaError(_error_message(resp))

    try:
        payload = resp.json()
    except ValueError as exc:
        raise OpenWebNinjaError(
            f"OpenWebNinja returned a non-JSON response (HTTP {resp.status_code})."
        ) from exc

    data = payload.get("data") or {}
    raw_products = data.get("products") or []
    extract = _EXTRACTORS[platform]
    products: list[Product] = []
    for raw in raw_products:
        if not isinstance(raw, dict):
            continue
        product = extract(raw)
        if product.title:
            products.append(product)

    truncated = len(products) > limit
    products = products[:limit]
    note = None
    if truncated:
        note = f"API returned {len(raw_products)} products; truncated to {limit}."
    elif not products:
        note = (
            f"No products returned for '{query}' on {platform}. The query may "
            "have no results, or the platform response format may have changed."
        )

    return ShoppingSearchResult(
        query=query,
        resolved_url=str(resp.request.url) if resp.request else url,
        source="ninja",
        product_count=len(products),
        products=products,
        note=note,
    )