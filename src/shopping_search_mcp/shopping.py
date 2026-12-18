"""Fetch and parse Google Shopping results pages (google.com/search, udm=28).

There is no official free API for Google Shopping search results, so this
module fetches the public Shopping results page that backs URLs like

    https://www.google.com/search?q=dgx+spark&udm=28

and parses the server-rendered product cards. The page is gated: requests
without plausible Google cookies (and/or from datacenter IPs) receive a
JS-challenge shell instead of results. See ``cookies.py`` for how cookies
are supplied, and ``BlockedError`` for the failure mode when the gate
triggers.

Parsing notes (verified against real pages; obfuscated CSS class names
rotate per deployment, so anchors are attribute-based):

* Product cards are ``div[data-cid]`` elements (~40 per page).
* Titles: ``div[role="img"]/@title`` or ``img/@alt`` (alt ends with ". ").
* Prices: ``aria-label^="Current Price:"`` optionally followed by
  ``Foreign Price:`` / ``Was`` segments.
* Ratings: ``aria-label^="Rated "``.
* Merchant / delivery / discount: parsed out of the per-card combined
  aria-label (``jsname="ZvZkAe"``), with a card-text fallback.
* Merchant product URLs are NOT in the server-rendered HTML (the real
  merchant links are generated client-side by the product viewer), so each
  product gets a Google Shopping deep link instead.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from typing import Literal
from urllib.parse import quote_plus

import httpx
from lxml import html as lxml_html
from pydantic import BaseModel, Field

__all__ = [
    "DEFAULT_ENGINE_PRIORITY",
    "BlockedError",
    "GoogleShoppingError",
    "Product",
    "ShoppingSearchResult",
    "fetch_search_html",
    "parse_search_page",
    "search",
    "search_shopping",
]

SEARCH_URL = "https://www.google.com/search"
HOME_URL = "https://www.google.com/"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
)

# Full browser-like header set. This matters beyond politeness: Google serves
# a canned "relaxed" results grid (irrelevant products, e.g. generic graphics
# cards for "dgx spark") to minimal HTTP clients, and the query-matched page
# to browser-like ones. Measured: with these headers ~4/6 requests return
# matched results; the rest are retried by ``search_shopping``.
#
# The sec-ch-ua (client hints) brand list must be syntactically valid —
# malformed brands (wrong escaping, unquoted versions) are a bot signal.
# "Not/A)Brand" v8 is the current Chrome GREASE brand (verified 2026-12
# against a live Chrome-159-era browser's navigator.userAgentData.brands).
_CHROME_SEC_UA = (
    '"Chromium";v="159", "Google Chrome";v="159", "Not/A)Brand";v="8"'
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
        "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    "Referer": "https://www.google.com/",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-User": "?1",
    "Sec-Fetch-Site": "same-origin",
    "sec-ch-ua": _CHROME_SEC_UA,
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
}

DEFAULT_TIMEOUT = 30.0

# Money literal: optional currency prefix, then digits with . , separators.
# Deliberately stops at letters so it cannot bleed into an adjacent merchant
# name (the combined aria-label has no delimiter between foreign price and
# merchant, e.g. "Foreign Price: €8,304Serversimply.com & more").
# Wrapped in a capture group so callers can extract just the money part.
_MONEY = r"((?:US\$|CA\$|A\$|\$|€|£|¥)?\s*\d[\d.,]*)"

_CURRENCY_BY_SYMBOL = {
    "$": "USD",
    "US$": "USD",
    "CA$": "CAD",
    "A$": "AUD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
}

# Segments that can sit between the price and the merchant name in the
# combined card aria-label, in any order, e.g.:
#   "Current Price: $759.99. Was $857. Newegg.com. Free delivery. ..."
#   "Current Price: $237.60. Pre-owned.eBay - hyin-2012. Rated ..."
#   "Current Price: $761.20. Refurbished.US IT Hardware. ..."
# (note the missing space between badge and merchant in real pages).
_SKIP_SEGMENT_RE = re.compile(
    rf"(?:\.?\s*Foreign Price:\s*{_MONEY}"
    rf"|\.?\s*Was\s*{_MONEY}"
    rf"|\.?\s*(?:New|Used|Pre-owned|Refurbished|Open box|Renewed)\b\s*\.?)",
    re.IGNORECASE,
)

# Segments that terminate the merchant name inside the combined label.
_MERCHANT_BOUNDARY = (
    r"(?:Rated\b|Go to product viewer|(?:Free|Ships)\b|Ships from"
    r"|\d+-day returns|Pickup\b|Also nearby|Nearby,|$)"
)


class GoogleShoppingError(RuntimeError):
    """Base error for the Google Shopping scraper."""


class BlockedError(GoogleShoppingError):
    """Google served a bot-check/JS-challenge page instead of results.

    Usually means the request lacked valid Google cookies or came from an
    IP range Google distrusts (common for datacenter/VPS IPs).
    """


class Product(BaseModel):
    """One product card from the Google Shopping results page."""

    title: str = Field(description="Product title as shown on Google Shopping.")
    price: str | None = Field(
        default=None, description='Current price as displayed, e.g. "$8,910.69".'
    )
    price_value: float | None = Field(
        default=None, description="Numeric price value when parseable."
    )
    currency: str | None = Field(
        default=None, description="ISO 4217 currency code when detected (e.g. USD)."
    )
    foreign_price: str | None = Field(
        default=None,
        description="Foreign-currency price as displayed, when Google shows one.",
    )
    foreign_price_value: float | None = None
    foreign_currency: str | None = None
    was_price: str | None = Field(
        default=None, description="Pre-discount price ('Was $12.00'), when shown."
    )
    was_price_value: float | None = None
    discount_pct: float | None = Field(
        default=None, description="Discount percentage for '69% OFF' cards."
    )
    rating: float | None = Field(default=None, description="Rating out of 5, e.g. 4.8.")
    review_count: int | None = Field(default=None)
    merchant: str | None = Field(
        default=None, description="Primary merchant/seller name, e.g. 'Serversimply.com'."
    )
    more_offers: bool = Field(
        default=False, description="True when Google shows '& more' sellers for this card."
    )
    delivery_note: str | None = Field(
        default=None, description='Shipping note, e.g. "Free delivery".'
    )
    link: str = Field(
        description=(
            "Product link. Google results: a Google Shopping deep link — Google "
            "does not expose merchant product URLs server-side; they are "
            "generated client-side by the product viewer. Bing results: the "
            "decoded merchant product URL (direct), or a Bing Shopping deep "
            "link when the redirect could not be decoded. DuckDuckGo results: "
            "a DuckDuckGo redirect URL (DDG does not expose merchant product "
            "URLs in its data API)."
        )
    )
    product_id: str | None = Field(default=None, description="Google product id (data-pid).")
    offer_id: str | None = Field(default=None, description="Offer id (data-oid).")
    group_id: str | None = Field(default=None, description="Offer group id (data-gid).")
    card_id: str | None = Field(default=None, description="Card id (data-cid).")


class ShoppingSearchResult(BaseModel):
    """Structured result of a shopping search."""

    query: str
    resolved_url: str | None = Field(
        default=None, description="Final URL of the page that was fetched."
    )
    source: Literal["google", "bing", "ninja", "serp", "duckduckgo"] = Field(
        default="google",
        description=(
            "Which shopping engine produced these results. Falls back to "
            "'bing' when Google is bot-checking the client and 'duckduckgo' "
            "when Bing also fails; 'ninja' when "
            "the results came from the OpenWebNinja e-commerce API; 'serp' "
            "when the results came from the SerpApi e-commerce engines."
        ),
    )
    product_count: int
    estimated_total: str | None = Field(
        default=None,
        description="Google's result-count hint, e.g. 'About 83 results', when present.",
    )
    products: list[Product]
    note: str | None = Field(
        default=None,
        description=(
            "Diagnostics, e.g. when Google returned no product cards, or when "
            "the search fell back to Bing Shopping."
        ),
    )


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------


def _params(query: str, hl: str, gl: str) -> dict[str, str]:
    # NOTE: do NOT add `num`/`start` pagination params — Google deprecated
    # them (Sept 2025) and they return irrelevant/junk products. The default
    # page carries ~40 product cards.
    return {"q": query, "udm": "28", "hl": hl, "gl": gl}


def _is_degraded(page: str) -> bool:
    """True when Google served the JS-challenge shell instead of results.

    The shell links to /httpservice/retry/enablejs, but so does the no-JS
    fallback of a healthy page, so the marker alone is not decisive: a page
    carrying product cards (``data-cid``) is always treated as healthy.
    """
    if "data-cid=" in page:
        return False
    if "httpservice/retry/enablejs" in page:
        return True
    match = re.search(r"<title[^>]*>([^<]*)</title>", page, re.IGNORECASE)
    if match and match.group(1).strip() == "Google Search":
        return True
    return False


_BLOCKED_MESSAGE = """\
Google returned a bot-check page instead of shopping results for this query.

Google gates the Shopping results page behind cookies and IP reputation.
This request either sent no valid Google cookies or they were rejected
(common for datacenter/VPS IPs and fresh anonymous sessions).

How to fix:
1. Provide cookies from a regular browser session:
   - Open https://www.google.com in your browser and complete any prompts.
   - DevTools (F12) -> Network tab -> click any google.com request ->
     Request Headers -> copy the whole "Cookie:" value.
   - Give it to this server via --cookies "<paste>", the GOOGLE_COOKIES
     env var, or GOOGLE_COOKIES_FILE pointing at a file with that value
     (a JSON object {"NID": "...", ...} also works).
   - The minimum useful subset observed to work: NID, AEC, DV, SIDCC,
     SEARCH_SAMESITE. No Google account login is required.
2. Run this server from a residential/normal IP — datacenter IPs are
   frequently served the bot-check page even with fresh cookies.
3. If you have been making frequent requests, Google may have
   temporarily flagged this IP. The flag typically expires after
   30-60 minutes of no traffic; keep requesting anyway and it can
   extend. Verified dead ends while flagged: following the page's
   "enablejs" retry link, rotating to freshly-issued NID/SIDCC
   cookies, and browser-impersonating TLS clients — only waiting
   (or changing IP) clears it."""


async def fetch_search_html(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    cookie_header: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[str, str]:
    """Fetch the Google Shopping results page for ``query``.

    Returns ``(html, final_url)``. Raises :class:`BlockedError` when Google
    serves the bot-check shell even after a warm-up retry.
    """
    from .cookies import parse_cookie_input

    cookies = parse_cookie_input(cookie_header) if cookie_header else None
    async with httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        follow_redirects=True,
        timeout=timeout,
        cookies=cookies or {},
    ) as client:
        if not cookies:
            # Anonymous bootstrap: warm the homepage so Google issues
            # baseline cookies before the search request.
            await _warm_up(client, hl, gl)

        resp = await client.get(SEARCH_URL, params=_params(query, hl, gl))
        page, url = resp.text, str(resp.url)

        if "consent.google.com" in url:
            # EU consent wall: set the minimal consent cookie and retry.
            client.cookies.set("SOCS", "CAI", domain=".google.com")
            resp = await client.get(SEARCH_URL, params=_params(query, hl, gl))
            page, url = resp.text, str(resp.url)

        if _is_degraded(page):
            if not cookies:
                # One more warm-up cycle for the anonymous path.
                await _warm_up(client, hl, gl)
                resp = await client.get(SEARCH_URL, params=_params(query, hl, gl))
                page, url = resp.text, str(resp.url)
            if _is_degraded(page):
                raise BlockedError(_BLOCKED_MESSAGE)
        return page, url


async def _warm_up(client: httpx.AsyncClient, hl: str, gl: str) -> None:
    try:
        await client.get(HOME_URL, params={"hl": hl, "gl": gl})
    except httpx.HTTPError:
        pass  # best-effort; the search request will surface real errors


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_money(display: str | None) -> tuple[float | None, str | None]:
    """Return (numeric value, ISO currency) from a displayed price string."""
    if not display:
        return None, None
    text = display.strip().rstrip(".,")
    currency = None
    for symbol, code in _CURRENCY_BY_SYMBOL.items():
        if text.startswith(symbol):
            currency = code
            text = text[len(symbol) :]
            break
    digits = re.sub(r"[^\d.]", "", text.replace(",", ""))
    # Keep only the first decimal point (defensive against "1.234,56"-style).
    parts = digits.split(".")
    if len(parts) > 2:
        digits = parts[0] + "".join(parts[1:])
    try:
        return float(digits), currency
    except ValueError:
        return None, currency


def _extract_title(card: lxml_html.HtmlElement) -> str | None:
    for title in card.xpath('.//*[@role="img"]/@title'):
        title = _clean(title)
        if title and title != ".":
            return title
    for alt in card.xpath(".//img/@alt"):
        alt = _clean(alt).rstrip(".").strip()
        if alt:
            return alt
    return None


def _extract_price_label(card: lxml_html.HtmlElement) -> str | None:
    labels = card.xpath(
        './/*[@aria-label and starts-with(@aria-label,"Current Price:")]/@aria-label'
    )
    return labels[0] if labels else None


def _extract_rating(card: lxml_html.HtmlElement) -> tuple[float | None, int | None]:
    labels = card.xpath(
        './/*[@aria-label and starts-with(@aria-label,"Rated ")][1]/@aria-label'
    )
    text = labels[0] if labels else _clean(card.text_content())
    rating = None
    reviews = None
    match = re.search(r"Rated\s+([\d.]+)\s+out of 5", text)
    if match:
        try:
            rating = float(match.group(1))
        except ValueError:
            rating = None
    match = re.search(r"([\d][\d,.]*)\s*([KkMm])?\s*reviews?", text)
    if match:
        try:
            count = float(match.group(1).replace(",", ""))
            suffix = (match.group(2) or "").upper()
            if suffix == "K":
                count *= 1_000
            elif suffix == "M":
                count *= 1_000_000
            reviews = int(count)
        except ValueError:
            reviews = None
    return rating, reviews


def _extract_merchant_from_combined(combined: str) -> tuple[str | None, bool]:
    """Parse the merchant out of the card's combined aria-label.

    Layout (some segments run together with no delimiter!):
    ``TITLE.  11% OFF.  Current Price: $759.99.  Was $857.  Newegg.com.
    Free delivery.  30-day returns.  Rated 4.8 out of 5.  945 reviews.
    Go to product viewer for this item.``
    """
    match = re.search(rf"Current Price:\s*{_MONEY}", combined)
    if not match:
        return None, False
    tail = combined[match.end() :]
    # Skip known segments between price and merchant (foreign price, Was
    # price, condition badges), in any order, up to four of them.
    for _ in range(4):
        skip = _SKIP_SEGMENT_RE.match(tail)
        if not skip:
            break
        tail = tail[skip.end() :]
    # Merchant runs until a known boundary segment or end of string.
    boundary = re.match(
        rf"\.?\s*(.*?)(?:\s*\.\s*)?{_MERCHANT_BOUNDARY}",
        tail,
        re.IGNORECASE,
    )
    merchant = _clean(boundary.group(1)) if boundary else ""
    more_offers = False
    more_match = re.search(r"\s*&\s*more\s*$", merchant, re.IGNORECASE)
    if more_match:
        more_offers = True
        merchant = merchant[: more_match.start()].strip()
    return (merchant or None), more_offers


def _extract_merchant_from_card_text(
    card: lxml_html.HtmlElement,
) -> tuple[str | None, bool]:
    """Fallback: merchant sits in the card's hidden text summary between
    the price segment and the trailing ``RATING(REVIEWS)`` pair, e.g.
    ``Asus ... RTX 3060 V2 12GB$462.99Walmart4.8(85)``.

    The price in this summary always carries a currency symbol, so the
    fallback requires one — titles contain bare numbers ("RTX 3060",
    "12GB") that must not be mistaken for the price.
    """
    text = _clean(card.text_content())
    if not text:
        return None, False
    # Trailing rating/review pair, e.g. "...Serversimply.com & more5.0(28)".
    # The rating must start with a digit: a looser [\d.]+ class would eat a
    # trailing period of a merchant name like "Walmart - Newegg Inc.".
    match = re.search(r"(\d[\d.]*)\(([\d,.]+[KkMm]?)\)\s*$", text)
    if not match:
        return None, False
    body = text[: match.start()].strip()
    symbolic_money = r"((?:US\$|CA\$|A\$|\$|€|£|¥)\s*\d[\d.,]*)"
    # Strip the title prefix and the price/foreign-price segments.
    price_match = re.search(symbolic_money, body)
    if not price_match:
        return None, False
    tail = body[price_match.end() :]
    foreign_match = re.match(rf"\(?\s*{symbolic_money}\)?", tail)
    if foreign_match:
        tail = tail[foreign_match.end() :]
    merchant = _clean(tail)
    more_offers = False
    more_match = re.search(r"\s*&\s*more\s*$", merchant, re.IGNORECASE)
    if more_match:
        more_offers = True
        merchant = merchant[: more_match.start()].strip()
    return (merchant or None), more_offers


def parse_search_page(
    page: str,
    *,
    query: str,
    hl: str = "en",
    gl: str = "us",
) -> ShoppingSearchResult:
    """Parse a Google Shopping results page into structured products."""
    if _is_degraded(page):
        raise BlockedError(_BLOCKED_MESSAGE)

    doc = lxml_html.fromstring(page)
    cards = doc.xpath("//div[@data-cid]")

    estimated_total = None
    total_match = re.search(
        r"About\s+([\d,]+\+?)\s+results?", _clean(doc.text_content())
    )
    if total_match:
        estimated_total = f"About {total_match.group(1)} results"

    deep_link_base = f"{SEARCH_URL}?udm=28&hl={hl}&gl={gl}"
    products: list[Product] = []
    for card in cards:
        title = _extract_title(card)
        if not title:
            continue

        label = _extract_price_label(card) or ""
        price_display = foreign_display = was_display = None
        match = re.search(rf"Current Price:\s*{_MONEY}", label)
        if match:
            price_display = match.group(1).strip().rstrip(".,")
        match = re.search(rf"Foreign Price:\s*{_MONEY}", label)
        if match:
            foreign_display = match.group(1).strip().rstrip(".,")
        match = re.search(rf"Was\s*{_MONEY}", label)
        if match:
            was_display = match.group(1).strip().rstrip(".,")

        combined_labels = card.xpath('.//*[@jsname="ZvZkAe"]/@aria-label')
        combined = _clean(combined_labels[0]) if combined_labels else ""

        merchant, more_offers = (None, False)
        if combined:
            merchant, more_offers = _extract_merchant_from_combined(combined)
        if not merchant:
            merchant, fallback_more = _extract_merchant_from_card_text(card)
            more_offers = more_offers or fallback_more

        rating, review_count = _extract_rating(card)

        search_text = f"{combined} {_clean(card.text_content())}"
        discount_pct = None
        match = re.search(r"(\d+(?:\.\d+)?)\s*%\s*OFF", search_text)
        if match:
            try:
                discount_pct = float(match.group(1))
            except ValueError:
                discount_pct = None
        delivery_note = None
        match = re.search(r"Free delivery(?:\s+by\s+[^.]+)?", search_text)
        if match:
            delivery_note = _clean(match.group(0))

        price_value, currency = _parse_money(price_display)
        foreign_value, foreign_currency = _parse_money(foreign_display)
        was_value, _ = _parse_money(was_display)

        products.append(
            Product(
                title=title,
                price=price_display,
                price_value=price_value,
                currency=currency,
                foreign_price=foreign_display,
                foreign_price_value=foreign_value,
                foreign_currency=foreign_currency,
                was_price=was_display,
                was_price_value=was_value,
                discount_pct=discount_pct,
                rating=rating,
                review_count=review_count,
                merchant=merchant,
                more_offers=more_offers,
                delivery_note=delivery_note,
                link=f"{deep_link_base}&q={quote_plus(title)}",
                product_id=card.get("data-pid") or None,
                offer_id=card.get("data-oid") or None,
                group_id=card.get("data-gid") or None,
                card_id=card.get("data-cid") or None,
            )
        )

    note = None
    if not products:
        note = (
            "Google returned no product cards for this query. The query may "
            "have no shopping results, or the page layout may have changed."
        )

    return ShoppingSearchResult(
        query=query,
        resolved_url=None,
        product_count=len(products),
        estimated_total=estimated_total,
        products=products,
        note=note,
    )


# --------------------------------------------------------------------------
# High-level search with relaxation/block retries
# --------------------------------------------------------------------------

_RELAXED_NOTE = (
    "Warning: Google served results that do not match the query terms "
    "(query relaxation or rate limiting), even after retries. The products "
    "below are likely irrelevant — wait a moment and retry, or rephrase."
)

MAX_RELAX_ATTEMPTS = 3
RELAX_RETRY_DELAY = 1.5  # seconds; multiplied by attempt number (backoff)


def _relevance_score(products: list[Product], query: str) -> int:
    """Count products whose title contains at least one query token.

    Calibrated on real pages: the canned junk grid Google serves to
    automated clients scores 0 matched titles, query-matched pages score
    high (40/40 on test queries). A zero score on a non-empty result set
    means Google relaxed the query away from the terms.
    """
    if not products:
        return 0
    tokens = [t for t in re.split(r"[^a-z0-9]+", query.lower()) if len(t) >= 3]
    if not tokens:
        return len(products)  # nothing meaningful to match on
    return sum(1 for p in products if any(tok in p.title.lower() for tok in tokens))


async def search_shopping(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    cookie_header: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_attempts: int = MAX_RELAX_ATTEMPTS,
    retry_delay: float = RELAX_RETRY_DELAY,
) -> ShoppingSearchResult:
    """Fetch and parse with retries for Google's anti-automation behaviors.

    Google probabilistically serves automated clients (a) a canned grid of
    unrelated products and (b) transient bot-check shells. Each attempt is
    scored for query relevance; zero-relevance attempts are retried with
    backoff, up to ``max_attempts`` total. The first relevant attempt wins;
    otherwise the best attempt is returned with a warning in ``note``.
    Raises :class:`BlockedError` only if every attempt was bot-checked.
    """
    best: tuple[int, ShoppingSearchResult] | None = None
    last_error: BlockedError | None = None
    for attempt in range(max_attempts):
        if attempt:
            await asyncio.sleep(retry_delay * attempt)
        try:
            page, url = await fetch_search_html(
                query, hl=hl, gl=gl, cookie_header=cookie_header, timeout=timeout
            )
        except BlockedError as exc:
            last_error = exc
            continue
        result = parse_search_page(page, query=query, hl=hl, gl=gl)
        result.resolved_url = url
        score = _relevance_score(result.products, query)
        if best is None or score > best[0]:
            best = (score, result)
        if score > 0:
            return result
    if best is None:
        assert last_error is not None
        raise last_error
    score, result = best
    if score == 0:
        result.note = f"{result.note} {_RELAXED_NOTE}".strip() if result.note else _RELAXED_NOTE
    return result


# Engine display names used in fallback notes, and the default priority
# order tried when ``source="auto"`` and no explicit ``engine_priority``
# is given. Bing leads: it is cookieless and rarely bot-checks.
_ENGINE_DISPLAY_NAMES: dict[str, str] = {
    "google": "Google Shopping",
    "bing": "Bing Shopping",
    "duckduckgo": "DuckDuckGo Shopping",
}
DEFAULT_ENGINE_PRIORITY: tuple[str, ...] = ("bing", "google", "duckduckgo")


async def search(
    query: str,
    *,
    hl: str = "en",
    gl: str = "us",
    cookie_header: str | None = None,
    source: Literal["auto", "google", "bing", "duckduckgo"] = "auto",
    timeout: float = DEFAULT_TIMEOUT,
    engine_priority: Iterable[str] | None = None,
) -> ShoppingSearchResult:
    """Search the shopping engines, honouring ``source`` and ``engine_priority``.

    ``source`` selects the engine strategy:

    * ``"auto"`` (default): try the engines in ``engine_priority`` order
      (default ``DEFAULT_ENGINE_PRIORITY``: Bing -> Google ->
      DuckDuckGo); the first engine that answers wins, and ``result.note``
      records the engines that failed on the way.
    * ``"google"`` / ``"bing"`` / ``"duckduckgo"``: query that engine only —
      errors propagate, no fallback is attempted (``engine_priority`` is
      ignored).

    ``engine_priority`` reorders or restricts the ``"auto"`` chain, e.g.
    ``("google", "bing", "duckduckgo")`` or ``("duckduckgo", "bing")``; an
    empty value falls back to ``DEFAULT_ENGINE_PRIORITY``. If every engine
    in the chain fails, the LAST engine's error is re-raised.

    The Bing and DuckDuckGo imports are lazy to avoid a circular import
    (those modules reuse the models and helpers defined here).
    """
    from . import bing, duckduckgo  # lazy: avoids circular imports

    providers = {
        "google": lambda: search_shopping(
            query, hl=hl, gl=gl, cookie_header=cookie_header, timeout=timeout
        ),
        "bing": lambda: bing.search_bing(query, hl=hl, gl=gl, timeout=timeout),
        "duckduckgo": lambda: duckduckgo.search_ddg(
            query, hl=hl, gl=gl, timeout=timeout
        ),
    }

    if source in providers:
        order: tuple[str, ...] = (source,)
    else:
        order = (
            tuple(engine_priority) if engine_priority else DEFAULT_ENGINE_PRIORITY
        )
        unknown = sorted({engine for engine in order if engine not in providers})
        if unknown:
            raise ValueError(
                "unsupported engine(s) in engine_priority: "
                f"{', '.join(unknown)} (supported: {', '.join(providers)})"
            )

    failures: list[str] = []
    last_error: GoogleShoppingError | None = None
    for engine in order:
        try:
            result = await providers[engine]()
        except GoogleShoppingError as exc:
            failures.append(
                f"{_ENGINE_DISPLAY_NAMES[engine]} failed ({type(exc).__name__})"
            )
            last_error = exc
            continue
        if failures:
            fallback_note = (
                f"Fell back to {_ENGINE_DISPLAY_NAMES[engine]}: "
                f"{'; '.join(failures)}."
            )
            result.note = (
                f"{result.note} {fallback_note}".strip() if result.note else fallback_note
            )
        return result

    # Every engine in the chain failed: propagate the last engine's error.
    assert last_error is not None  # order is never empty
    raise last_error
