"""MCP server exposing shopping search tools over stdio.

Primary engine is Google Shopping; when Google bot-checks the client the
search transparently falls back to Bing Shopping and then DuckDuckGo
Shopping (see ``shopping.py``, ``bing.py`` and ``duckduckgo.py``). When
``OPENWEB_NINJA_API_KEY`` is configured, an additional
``search_ninja`` tool queries individual e-commerce sites through the
OpenWebNinja API (see ``openwebninja.py``). When ``SERP_API_KEY`` is
configured, a ``search_serp`` tool queries SerpApi's e-commerce engines
(see ``serpapi.py``).
"""

from __future__ import annotations

import argparse
import os
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .cookies import configure as configure_cookies
from .cookies import current_header
from .openwebninja import API_KEY_ENV, Platform
from .openwebninja import OpenWebNinjaError
from .openwebninja import search_ninja as _search_ninja
from .serpapi import API_KEY_ENV as SERP_API_KEY_ENV
from .serpapi import SerpPlatform
from .serpapi import SerpApiError
from .serpapi import search_serp as _search_serp
from .shopping import ShoppingSearchResult
from .shopping import search as _search

MAX_RESULTS = 40  # the results page carries ~40 product cards

# Environment variable configuring the default engine for `search`.
# Valid values: auto (Google -> Bing -> DuckDuckGo), google, bing,
# duckduckgo.
DEFAULT_SEARCH_ENV = "DEFAULT_SEARCH"
_VALID_SEARCH_SOURCES = ("auto", "google", "bing", "duckduckgo")


def _default_search_source() -> Literal["auto", "google", "bing", "duckduckgo"]:
    """Resolve the default ``source`` for the search tool from the env.

    Returns ``"auto"`` when DEFAULT_SEARCH is unset or empty. An invalid
    value fails fast at startup so a misconfiguration surfaces as a clear
    error instead of silently searching the wrong engine.
    """
    raw = os.environ.get(DEFAULT_SEARCH_ENV, "").strip().lower()
    if not raw:
        return "auto"
    if raw in _VALID_SEARCH_SOURCES:
        return raw  # type: ignore[return-value]
    raise ValueError(
        f"{DEFAULT_SEARCH_ENV} must be one of "
        f"{', '.join(_VALID_SEARCH_SOURCES)} (got {raw!r})"
    )


_DEFAULT_SEARCH_SOURCE = _default_search_source()

server = MCPServer(
    name="shopping-search",
    version=__version__,
    instructions=(
        "Search Google Shopping and return structured product results "
        "(titles, prices, ratings, merchants). This server scrapes the "
        "public Google Shopping results page (google.com/search udm=28); "
        "there is no official free API for it. Depending on the IP the "
        "server runs from, Google cookies may be required — see the "
        "server README (GOOGLE_COOKIES / GOOGLE_COOKIES_FILE / --cookies). "
        "The default engine is configurable with the DEFAULT_SEARCH "
        "environment variable (auto, google, bing, or duckduckgo); by "
        "default Google is tried first with an automatic fallback to Bing "
        "Shopping and then DuckDuckGo Shopping when they are unavailable "
        "(set source='google' per call to disable the fallback)."
        " search_ninja is also available when OPENWEB_NINJA_API_KEY is "
        "set, querying individual e-commerce sites (amazon, walmart, "
        "ebay, ...) via a metered third-party API. search_serp is also "
        "available when SERP_API_KEY is set, querying SerpApi's e-commerce "
        "engines (google_shopping, amazon, walmart, ...) — also metered."
    ),
)


@server.tool()
async def search(
    query: str,
    hl: str = "en",
    gl: str = "us",
    max_results: int = MAX_RESULTS,
    source: Literal["auto", "google", "bing", "duckduckgo"] = _DEFAULT_SEARCH_SOURCE,
) -> ShoppingSearchResult:
    """Search Google Shopping for a product query and return structured results.

    Args:
        query: Product search terms, e.g. "dgx spark" or "dyson airwrap".
        hl: Interface language code (default "en").
        gl: Country code controlling prices/availability (default "us").
        max_results: Maximum number of products to return (1-40; the
            results page contains up to ~40 products).
        source: Engine strategy; defaults to the DEFAULT_SEARCH environment
            variable ("auto" when unset). "auto" tries Google first and
            falls back to Bing Shopping if Google is bot-checking the
            client, then to DuckDuckGo Shopping if Bing also fails;
            "google" queries Google only (raises on block); "bing" queries
            Bing Shopping only; "duckduckgo" queries DuckDuckGo Shopping
            only (cookieless JSON data API).

    Returns:
        ShoppingSearchResult with products in page order, including title,
        price (+numeric value and currency), foreign price when shown,
        discount, rating, review count, merchant, and a per-product link
        (Google Shopping deep link, the decoded merchant URL for Bing
        results, or a DuckDuckGo redirect URL for DuckDuckGo results).
        The ``source`` field records which engine answered.
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("query must not be empty")
    max_results = max(1, min(int(max_results), MAX_RESULTS))

    # _search retries Google's probabilistic junk-grid /
    # bot-check responses, then falls back to Bing Shopping and finally
    # DuckDuckGo Shopping when needed.
    result = await _search(
        query, hl=hl, gl=gl, cookie_header=current_header(), source=source
    )
    if max_results < len(result.products):
        result.products = result.products[:max_results]
        result.product_count = len(result.products)
    return result


if os.environ.get(API_KEY_ENV, "").strip():

    @server.tool()
    async def search_ninja(
        platform: Platform,
        query: str,
        limit: int = 10,
        hl: str = "en",
        gl: str = "us",
        sort_by: str | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
    ) -> ShoppingSearchResult:
        """Search a specific e-commerce site via the OpenWebNinja API.

        Use this to query one site directly (amazon, walmart, target, ebay,
        aliexpress, costco, best-buy, wayfair, home-depot, lowes, or
        google-shopping) instead of the general Google Shopping index.
        This is a METERED third-party API (plans cap requests, e.g. 100/month
        on the developer tier) — use it sparingly and prefer `search` for
        general product queries.

        Args:
            platform: Which e-commerce site to search.
            query: Product search terms, e.g. "dgx spark".
            limit: Maximum number of products to return (1-50; each API
                page is truncated to this).
            hl: Language code (default "en"); applies to platforms that
                support it (google-shopping, costco).
            gl: Country code (default "us") selecting the marketplace
                where supported (amazon, ebay, walmart, aliexpress,
                costco, google-shopping).
            sort_by: Platform-specific sort key, e.g. "best_match",
                "lowest_price", "highest_price", "top_rated" (casing and
                accepted values differ per platform; the API validates).
            min_price: Optional minimum price filter (not supported by
                every platform).
            max_price: Optional maximum price filter (not supported by
                every platform).

        Returns:
            ShoppingSearchResult with ``source='ninja'``: products with
            title, price, rating, review count, seller/merchant, shipping
            note where offered, and the direct product URL on that site.
        """
        query = (query or "").strip()
        if not query:
            raise ValueError("query must not be empty")
        limit = max(1, min(int(limit), 50))
        try:
            return await _search_ninja(
                platform,
                query,
                limit=limit,
                hl=hl,
                gl=gl,
                sort_by=sort_by,
                min_price=min_price,
                max_price=max_price,
            )
        except OpenWebNinjaError as exc:
            # Re-raise as ToolError so the API's own message (bad key,
            # quota exhausted, HTTP status) reaches the model; any other
            # exception would be hidden behind a generic wrapper.
            raise ToolError(str(exc)) from exc


if os.environ.get(SERP_API_KEY_ENV, "").strip():

    @server.tool()
    async def search_serp(
        platform: SerpPlatform,
        query: str,
        limit: int = 10,
        hl: str = "en",
        gl: str = "us",
        sort_by: str | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
        free_shipping: bool | None = None,
        page: int = 1,
    ) -> ShoppingSearchResult:
        """Search a specific e-commerce site via the SerpApi e-commerce engines.

        Use this to query one site directly (google_shopping,
        google_shopping_light, amazon, walmart, target, best_buy, costco,
        ebay, home_depot, lowes, bing_shopping, duckduckgo_shopping,
        flipkart, tesco, trader_joes, or barnes_and_noble). This is a
        METERED third-party API (plans cap searches per month, e.g. 250 on
        the free tier) — use it sparingly and prefer `search` for general
        product queries. Identical query+parameter repeats within 1h are
        served from SerpApi's cache and do not count against the quota.

        Args:
            platform: Which e-commerce engine/site to search.
            query: Product search terms, e.g. "dgx spark".
            limit: Maximum number of products to return (1-50; the first
                page is truncated to this).
            hl: Language code (default "en"); applies to the Google
                engines (google_shopping, google_shopping_light).
            gl: Country code (default "us") selecting the marketplace
                where supported (google_shopping, google_shopping_light,
                best_buy, home_depot).
            sort_by: Friendly sort key mapped per engine: "relevance",
                "price_asc", "price_desc", "rating", "best_seller",
                "newest" (plus "discount" for best_buy, "featured" for
                target). Unsupported combinations are ignored.
            min_price: Optional minimum price filter (not supported by
                every engine).
            max_price: Optional maximum price filter (not supported by
                every engine).
            free_shipping: Optional free-shipping filter (google_shopping,
                google_shopping_light, lowes only).
            page: Result page (supported by amazon, walmart, target,
                best_buy, home_depot, lowes, ebay; the Google engines do
                not paginate).

        Returns:
            ShoppingSearchResult with ``source='serp'``: products with
            title, price, rating, review count, seller/merchant, delivery
            note where offered, and the direct product URL on that site.
        """
        query = (query or "").strip()
        if not query:
            raise ValueError("query must not be empty")
        limit = max(1, min(int(limit), 50))
        try:
            return await _search_serp(
                platform,
                query,
                limit=limit,
                hl=hl,
                gl=gl,
                sort_by=sort_by,
                min_price=min_price,
                max_price=max_price,
                free_shipping=free_shipping,
                page=page,
            )
        except SerpApiError as exc:
            # Re-raise as ToolError so the API's own message (bad key,
            # quota exhausted, HTTP status) reaches the model; any other
            # exception would be hidden behind a generic wrapper.
            raise ToolError(str(exc)) from exc


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point: configure cookies, then run the stdio server."""
    parser = argparse.ArgumentParser(
        prog="shopping-search-mcp",
        description=(
            "MCP server providing a Google Shopping search tool over stdio. "
            "Google gates the results page behind cookies; pass a Cookie "
            "header from a browser session if anonymous access is blocked."
        ),
    )
    parser.add_argument(
        "--cookies",
        help=(
            'Google cookie header value, e.g. "NID=...; AEC=..." '
            '(or a JSON object). Env: GOOGLE_COOKIES.'
        ),
    )
    parser.add_argument(
        "--cookies-file",
        help=(
            "Path to a file containing the cookie header value or a JSON "
            "object. Env: GOOGLE_COOKIES_FILE."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    configure_cookies(args.cookies, args.cookies_file)
    server.run()  # stdio transport (default)


if __name__ == "__main__":
    main()
