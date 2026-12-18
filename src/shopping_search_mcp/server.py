"""MCP server exposing shopping search tools over stdio.

The ``search`` tool queries Google, Bing and DuckDuckGo Shopping in the
priority order configured via ``ENGINE_PRIORITY`` (default: Bing ->
Google -> DuckDuckGo; see ``shopping.py``, ``bing.py`` and
``duckduckgo.py``). When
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
from .shopping import DEFAULT_ENGINE_PRIORITY
from .shopping import ShoppingSearchResult
from .shopping import search as _search

MAX_RESULTS = 40  # the results page carries ~40 product cards

# Environment variable configuring which engines `search` may use and in
# which order it tries them: a comma-separated list of engine names, e.g.
# "bing, google, duckduckgo". Unset/empty falls back to
# DEFAULT_ENGINE_PRIORITY.
ENGINE_PRIORITY_ENV = "ENGINE_PRIORITY"
_SUPPORTED_ENGINES = ("google", "bing", "duckduckgo")


def _engine_priority() -> tuple[str, ...]:
    """Resolve the enabled-engine priority order from the env.

    ``ENGINE_PRIORITY`` is a comma-separated list of the supported engines
    (``google``, ``bing``, ``duckduckgo``); entries are case-insensitive
    and duplicates are dropped (first occurrence wins). Unset or empty
    falls back to ``DEFAULT_ENGINE_PRIORITY``. An unsupported or empty
    entry fails fast at startup so a misconfiguration surfaces as a clear
    error instead of silently searching in a different order.
    """
    raw = os.environ.get(ENGINE_PRIORITY_ENV, "").strip()
    if not raw:
        return DEFAULT_ENGINE_PRIORITY
    tokens = [token.strip().lower() for token in raw.split(",")]
    invalid = [token for token in tokens if token not in _SUPPORTED_ENGINES]
    if invalid:
        raise ValueError(
            f"{ENGINE_PRIORITY_ENV} must be a comma-separated list of the "
            f"supported engines ({', '.join(_SUPPORTED_ENGINES)}); got "
            f"{raw!r} with unsupported "
            f"{'entry' if len(invalid) == 1 else 'entries'}: "
            f"{', '.join(repr(token) for token in invalid)}"
        )
    return tuple(dict.fromkeys(tokens))


_ENGINE_PRIORITY = _engine_priority()

server = MCPServer(
    name="shopping-search",
    version=__version__,
    instructions=(
        "Search shopping engines and return structured product results "
        "(titles, prices, ratings, merchants, product links). There is no "
        "official free API for Google Shopping, so the engines are queried "
        "directly: by default Bing Shopping is tried first, then Google "
        "Shopping (its results page is scraped — depending on the IP the "
        "server runs from, Google cookies may be required; see the server "
        "README, GOOGLE_COOKIES / GOOGLE_COOKIES_FILE / --cookies), then "
        "DuckDuckGo Shopping, falling back to the next engine when one is "
        "unavailable. The enabled engines and their priority order are "
        "configurable with the ENGINE_PRIORITY environment variable (a "
        "comma-separated list, e.g. 'bing, google, duckduckgo'); set "
        "source per call to query one engine without fallback. The "
        "`source` field on every result records which engine answered. "
        "search_ninja is also available when OPENWEB_NINJA_API_KEY is set, "
        "querying individual e-commerce sites (amazon, walmart, ebay, ...) "
        "via a metered third-party API. search_serp is also available when "
        "SERP_API_KEY is set, querying SerpApi's e-commerce engines "
        "(google_shopping, amazon, walmart, ...) — also metered."
    ),
)


@server.tool()
async def search(
    query: str,
    hl: str = "en",
    gl: str = "us",
    max_results: int = MAX_RESULTS,
    source: Literal["auto", "google", "bing", "duckduckgo"] = "auto",
) -> ShoppingSearchResult:
    """Search shopping engines for a product query and return structured results.

    Args:
        query: Product search terms, e.g. "dgx spark" or "dyson airwrap".
        hl: Interface language code (default "en").
        gl: Country code controlling prices/availability (default "us").
        max_results: Maximum number of products to return (1-40; the
            results page contains up to ~40 products).
        source: Engine strategy. "auto" (default) walks the engines
            enabled via the ENGINE_PRIORITY environment variable in that
            priority order (default: Bing -> Google -> DuckDuckGo),
            falling back to the next engine when one is unavailable;
            "google", "bing" or "duckduckgo" query that single engine
            without fallback — the engine must be enabled by
            ENGINE_PRIORITY.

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

    if source != "auto" and source not in _ENGINE_PRIORITY:
        raise ToolError(
            f"engine '{source}' is not enabled by {ENGINE_PRIORITY_ENV} "
            f"(current priority: {', '.join(_ENGINE_PRIORITY)})"
        )

    # _search retries Google's probabilistic junk-grid /
    # bot-check responses, then walks the enabled-engine priority chain
    # (ENGINE_PRIORITY) until one engine answers.
    result = await _search(
        query,
        hl=hl,
        gl=gl,
        cookie_header=current_header(),
        source=source,
        engine_priority=_ENGINE_PRIORITY,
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
