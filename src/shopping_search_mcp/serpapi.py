"""SerpApi e-commerce search engines client.

Optional third-party data source behind the ``search_serp`` MCP tool,
enabled only when ``SERP_API_KEY`` is set in the environment.

All supported engines share one endpoint:

    GET https://serpapi.com/search?api_key=<key>&engine=<engine>&q=<query>

(a few engines use the retailer's own query parameter name instead of
``q``: amazon ``k``, walmart ``query``, ebay ``_nkw``, lowes
``search_term`` — verified live against each engine.)
Docs: https://serpapi.com/search-engine-apis/ecommerce-retail (per-engine
markdown at https://serpapi.com/<engine-doc>.md). Response shapes were
derived from the providers' documented examples, not live calls.

Quota note: SerpApi plans cap searches per month (the free plan allows
250) — use this tool sparingly and prefer ``search`` for general product
queries. Identical query+parameter repeats within 1h are served from
SerpApi's cache and are NOT counted against the quota.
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
    "SerpApiError",
    "SerpPlatform",
    "SERP_PLATFORMS",
    "search_serp",
]

SERPAPI_URL = "https://serpapi.com/search"
API_KEY_ENV = "SERP_API_KEY"

SerpPlatform = Literal[
    "google_shopping",
    "google_shopping_light",
    "amazon",
    "walmart",
    "target",
    "best_buy",
    "costco",
    "ebay",
    "home_depot",
    "lowes",
    "bing_shopping",
    "duckduckgo_shopping",
    "flipkart",
    "tesco",
    "trader_joes",
    "barnes_and_noble",
]

SERP_PLATFORMS: tuple[str, ...] = (
    "google_shopping",
    "google_shopping_light",
    "amazon",
    "walmart",
    "target",
    "best_buy",
    "costco",
    "ebay",
    "home_depot",
    "lowes",
    "bing_shopping",
    "duckduckgo_shopping",
    "flipkart",
    "tesco",
    "trader_joes",
    "barnes_and_noble",
)

# Response key carrying the product list, per engine (default: organic_results).
_RESULT_KEYS = {
    "google_shopping": "shopping_results",
    "google_shopping_light": "shopping_results",
    "bing_shopping": "shopping_results",
    "duckduckgo_shopping": "shopping_results",
    "home_depot": "products",
    "lowes": "products",
}

# Retailers that are first-party (marketplace engines report their actual
# seller in the item and take precedence).
_DEFAULT_MERCHANT = {
    "amazon": "Amazon",
    "walmart": "Walmart",
    "target": "Target",
    "best_buy": "Best Buy",
    "costco": "Costco",
    "home_depot": "The Home Depot",
    "lowes": "Lowe's",
    "flipkart": "Flipkart",
    "tesco": "Tesco",
    "trader_joes": "Trader Joe's",
    "barnes_and_noble": "Barnes & Noble",
}

# Friendly sort key -> per-engine API value. Engines absent from this map
# have no server-side sorting; an unsupported friendly key is ignored.
_SORT_MAP: dict[str, dict[str, str]] = {
    "google_shopping": {"price_asc": "1", "price_desc": "2"},
    "google_shopping_light": {"price_asc": "1", "price_desc": "2"},
    "amazon": {
        "relevance": "relevanceblender",
        "price_asc": "price-asc-rank",
        "price_desc": "price-desc-rank",
        "rating": "review-rank",
        "best_seller": "exact-aware-popularity-rank",
        "newest": "date-desc-rank",
    },
    "walmart": {
        "relevance": "best_match",
        "price_asc": "price_low",
        "price_desc": "price_high",
        "rating": "rating_high",
        "best_seller": "best_seller",
        "newest": "new",
    },
    "best_buy": {
        "relevance": "best_match",
        "price_asc": "price_low",
        "price_desc": "price_high",
        "rating": "rating_high",
        "best_seller": "best_seller",
        "newest": "newest",
        "discount": "best_discount",
    },
    "target": {
        "price_asc": "price_low",
        "price_desc": "price_high",
        "rating": "rating_high",
        "best_seller": "best_seller",
        "newest": "newest",
        "featured": "featured",
    },
    "home_depot": {
        "price_asc": "price-asc",
        "price_desc": "price-desc",
        "rating": "reviewAvgRating",
    },
    "lowes": {
        "price_asc": "priceLowToHigh",
        "price_desc": "priceHighToLow",
        "rating": "highestRated",
        "best_seller": "bestSellers",
        "newest": "newestArrivals",
    },
    "ebay": {
        # eBay's native sort options only cover price and distance;
        # see https://serpapi.com/ebay-sort-options for the full list.
        "price_asc": "price_plus_shipping_asc",
        "price_desc": "price_plus_shipping_desc",
    },
}

_SORT_PARAM_NAMES = {
    "google_shopping": "sort_by",
    "google_shopping_light": "sort_by",
    "lowes": "sort_method",
    "amazon": "s",
    "ebay": "_sop",
    # default for the rest: "sort"
}

_PRICE_FILTER_ENGINES = {
    "google_shopping",
    "google_shopping_light",
    "walmart",
    "target",
    "best_buy",
    "lowes",
}
_FREE_SHIPPING_ENGINES = {"google_shopping", "google_shopping_light", "lowes"}
_PAGE_ENGINES = {"amazon", "walmart", "target", "best_buy", "home_depot", "lowes", "ebay"}
# Engines whose price bounds use retailer-specific parameter names.
_BOUNDS_PARAM = {
    "home_depot": ("lowerbound", "upperbound"),
    "ebay": ("_udlo", "_udhi"),
}
_PAGE_PARAM = {"ebay": "_pgn"}  # default for the rest: "page"

_MERCHANT_KEYS = ("seller_name", "seller", "source")
_LINK_KEYS = ("product_page_url", "product_link", "external_link", "link")
_ID_KEYS = ("product_id", "asin", "sku_id", "tcin", "work_id", "item_number", "gtin")
_DELIVERY_KEYS = ("delivery", "shipping", "fulfillment")

# Most engines take the query in ``q``; a few use the retailer's own
# parameter name (verified live + engine docs; sending ``q`` to these
# engines fails with HTTP 400 "Missing query ... parameter").
_QUERY_PARAM = {
    "amazon": "k",
    "walmart": "query",
    "ebay": "_nkw",
    "lowes": "search_term",
}


class SerpApiError(RuntimeError):
    """Error response from the SerpApi e-commerce API."""


def _api_key() -> str:
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise SerpApiError(
            f"{API_KEY_ENV} is not set, so SerpApi search is unavailable. "
            "Get a key at https://serpapi.com and set the environment variable."
        )
    return key


def _error_message(resp: httpx.Response) -> str:
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("message") or body)[:300]
        else:
            detail = str(body)[:300]
    except Exception:
        detail = (resp.text or "")[:300]
    if resp.status_code in (401, 403):
        return (
            f"SerpApi rejected the API key (HTTP {resp.status_code}). "
            f"Check the {API_KEY_ENV} environment variable. Detail: {detail}"
        )
    if resp.status_code == 429:
        return (
            f"SerpApi rate limit hit (HTTP 429). The monthly search quota "
            f"may be exhausted. Detail: {detail}"
        )
    return f"SerpApi request failed (HTTP {resp.status_code}): {detail}"


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"\d+(?:\.\d+)?", value)
        if match:
            try:
                return float(match.group(0))
            except ValueError:
                return None
    return None


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        match = re.search(r"([\d,]+(?:\.\d+)?)\s*([kKmM])?", text)
        if match:
            try:
                number = float(match.group(1).replace(",", ""))
                suffix = (match.group(2) or "").lower()
                if suffix == "k":
                    number *= 1_000
                elif suffix == "m":
                    number *= 1_000_000
                return int(number)
            except ValueError:
                return None
    return None


def _first_str(item: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return _clean(value)
    return None


def _first_text(item: dict, keys: tuple[str, ...]) -> str | None:
    """Like :func:`_first_str` but also unwraps list/dict API values.

    Some engines return delivery info as a list of strings (amazon) or a
    ``{"free": true, ...}`` dict (home_depot, lowes).
    """
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return _clean(value)
        if isinstance(value, list):
            for element in value:
                if isinstance(element, str) and element.strip():
                    return _clean(element)
        elif isinstance(value, dict):
            if value.get("free") is True:
                return "Free delivery"
            for subkey in ("delivery", "shipping", "note", "text"):
                sub = value.get(subkey)
                if isinstance(sub, str) and sub.strip():
                    return _clean(sub)
    return None


def _price_from_raw(raw: Any) -> tuple[str | None, float | None, str | None]:
    """Normalize an API ``price`` field to (display, value, currency)."""
    if isinstance(raw, str) and raw.strip():
        display = _clean(raw)
        value, currency = _parse_money(display)
        return display, value, currency
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return None, float(raw), None
    if isinstance(raw, dict):
        # eBay price ranges: {"from": {"raw": "$24.60", "extracted": 24.6}, ...}
        for edge in ("from", "low", "min"):
            edge_value = raw.get(edge)
            if isinstance(edge_value, dict):
                nested_raw = edge_value.get("raw")
                nested_value = edge_value.get("extracted")
                if isinstance(nested_raw, str) and nested_raw.strip():
                    display = _clean(nested_raw)
                    value, currency = _parse_money(display)
                    return display, value, currency
                if isinstance(nested_value, (int, float)) and not isinstance(
                    nested_value, bool
                ):
                    return None, float(nested_value), None
            elif isinstance(edge_value, (int, float)) and not isinstance(
                edge_value, bool
            ):
                return None, float(edge_value), None
    return None, None, None


def _build_params(
    platform: str,
    query: str,
    *,
    hl: str,
    gl: str,
    sort_by: str | None,
    min_price: float | None,
    max_price: float | None,
    free_shipping: bool | None,
    page: int,
) -> dict[str, Any]:
    params: dict[str, Any] = {"engine": platform, _QUERY_PARAM.get(platform, "q"): query}

    sort_map = _SORT_MAP.get(platform)
    if sort_by and sort_map:
        mapped = sort_map.get(sort_by.strip().lower())
        if mapped:
            params[_SORT_PARAM_NAMES.get(platform, "sort")] = mapped

    bounds = _BOUNDS_PARAM.get(platform)
    if min_price is not None:
        if bounds:
            params[bounds[0]] = min_price
        elif platform in _PRICE_FILTER_ENGINES:
            params["min_price"] = min_price
    if max_price is not None:
        if bounds:
            params[bounds[1]] = max_price
        elif platform in _PRICE_FILTER_ENGINES:
            params["max_price"] = max_price

    if free_shipping is not None and platform in _FREE_SHIPPING_ENGINES:
        params["free_shipping"] = "true" if free_shipping else "false"

    if page > 1 and platform in _PAGE_ENGINES:
        params[_PAGE_PARAM.get(platform, "page")] = page

    if platform in ("google_shopping", "google_shopping_light"):
        params["gl"] = gl
        params["hl"] = hl
    elif platform in ("best_buy", "home_depot"):
        # Both offer a country parameter (us/ca).
        params["country"] = (gl or "us").lower()

    return params


def _product_from_item(platform: str, item: dict) -> Product | None:
    """Normalize one API item into the shared :class:`Product` model."""
    title = _first_str(item, ("title",))
    if not title:
        return None

    # --- current price -----------------------------------------------------
    display, value, currency = _price_from_raw(item.get("price"))
    if value is None:
        value = _to_float(item.get("extracted_price"))
    if platform == "walmart":
        # Walmart reports the winning offer's price in primary_offer.
        offer = item.get("primary_offer")
        if isinstance(offer, dict):
            offer_price = offer.get("offer_price")
            if isinstance(offer_price, (int, float)) and not isinstance(offer_price, bool):
                value = float(offer_price)
    if value is not None and display is None:
        display = f"${value:,.2f}"
        currency = currency or "USD"

    # --- was price / discount ----------------------------------------------
    was_raw = item.get("price_was")
    was_display: str | None = None
    was_value: float | None = None
    if isinstance(was_raw, str) and was_raw.strip():
        was_display = _clean(was_raw)
        was_value, _ = _parse_money(was_display)
    elif isinstance(was_raw, (int, float)) and not isinstance(was_raw, bool):
        was_value = float(was_raw)
        was_display = f"${was_value:,.2f}"
    if was_value is None:
        for key in ("extracted_old_price", "old_price"):
            old = _to_float(item.get(key))
            if old is not None:
                was_value = old
                if was_display is None:
                    was_display = f"${old:,.2f}"
                break

    discount_pct = None
    for key in ("percentage_off", "extracted_discount"):
        parsed = _to_float(item.get(key))
        if parsed is not None:
            discount_pct = parsed
            break

    return Product(
        title=title,
        price=display,
        price_value=value,
        currency=currency,
        was_price=was_display,
        was_price_value=was_value,
        discount_pct=discount_pct,
        rating=_to_float(item.get("rating")),
        review_count=_to_int(item.get("reviews")),
        merchant=_first_str(item, _MERCHANT_KEYS) or _DEFAULT_MERCHANT.get(platform),
        delivery_note=_first_text(item, _DELIVERY_KEYS),
        link=_first_str(item, _LINK_KEYS) or "",
        product_id=_first_str(item, _ID_KEYS),
    )


def _extract_products(platform: str, data: Any) -> list[Product]:
    result_key = _RESULT_KEYS.get(platform, "organic_results")
    items: list[Any] = []
    if isinstance(data, dict):
        raw_items = data.get(result_key)
        if isinstance(raw_items, list):
            items = raw_items
    products: list[Product] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        product = _product_from_item(platform, item)
        if product is not None:
            products.append(product)
    return products


async def search_serp(
    platform: SerpPlatform,
    query: str,
    *,
    limit: int = 10,
    hl: str = "en",
    gl: str = "us",
    sort_by: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    free_shipping: bool | None = None,
    page: int = 1,
    timeout: float = DEFAULT_TIMEOUT,
    _transport: httpx.AsyncBaseTransport | None = None,
) -> ShoppingSearchResult:
    """Query one SerpApi e-commerce engine and normalize its products.

    ``_transport`` is a test seam (``httpx.MockTransport``); it is never
    passed by the MCP tool layer.
    """
    api_key = _api_key()
    params = _build_params(
        platform,
        query,
        hl=hl,
        gl=gl,
        sort_by=sort_by,
        min_price=min_price,
        max_price=max_price,
        free_shipping=free_shipping,
        page=page,
    )
    params["api_key"] = api_key

    async with httpx.AsyncClient(
        timeout=timeout,
        transport=_transport,
        headers={"Accept": "application/json"},
    ) as client:
        resp = await client.get(SERPAPI_URL, params=params)

    if resp.status_code != 200:
        raise SerpApiError(_error_message(resp))
    try:
        data = resp.json()
    except ValueError as exc:
        raise SerpApiError(
            f"SerpApi returned a non-JSON response: {(resp.text or '')[:200]}"
        ) from exc
    if isinstance(data, dict) and data.get("error"):
        raise SerpApiError(f"SerpApi error: {data['error']}")

    products = _extract_products(platform, data)
    total_found = len(products)
    truncated = total_found > limit
    products = products[:limit]

    resolved_url = re.sub(r"(api_key=)[^&]*", r"\1REDACTED", str(resp.request.url))

    note = None
    if not products:
        note = (
            f"SerpApi engine '{platform}' returned no products for this "
            "query. The site may not carry the query, or the results page "
            "layout may have changed."
        )
    elif truncated:
        note = f"Truncated to {limit} of {total_found} results."

    return ShoppingSearchResult(
        query=query,
        resolved_url=resolved_url,
        source="serp",
        product_count=len(products),
        products=products,
        note=note,
    )
