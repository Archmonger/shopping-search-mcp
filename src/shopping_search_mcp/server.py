"""MCP server exposing a shopping search tool over stdio.

Primary engine is Google Shopping; when Google bot-checks the client the
search transparently falls back to Bing Shopping (see ``shopping.py`` and
``bing.py``).
"""

from __future__ import annotations

import argparse
from typing import Literal

from mcp.server.mcpserver import MCPServer

from . import __version__
from .cookies import configure as configure_cookies
from .cookies import current_header
from .shopping import ShoppingSearchResult, search_with_fallback

MAX_RESULTS = 40  # the results page carries ~40 product cards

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
        "If Google is unavailable it automatically falls back to Bing "
        "Shopping (set source='google' to disable the fallback)."
    ),
)


@server.tool()
async def google_shopping_search(
    query: str,
    hl: str = "en",
    gl: str = "us",
    max_results: int = MAX_RESULTS,
    source: Literal["auto", "google", "bing"] = "auto",
) -> ShoppingSearchResult:
    """Search Google Shopping for a product query and return structured results.

    Args:
        query: Product search terms, e.g. "dgx spark" or "dyson airwrap".
        hl: Interface language code (default "en").
        gl: Country code controlling prices/availability (default "us").
        max_results: Maximum number of products to return (1-40; the
            results page contains up to ~40 products).
        source: Engine strategy. "auto" (default) tries Google first and
            falls back to Bing Shopping if Google is bot-checking the
            client; "google" queries Google only (raises on block); "bing"
            queries Bing Shopping only.

    Returns:
        ShoppingSearchResult with products in page order, including title,
        price (+numeric value and currency), foreign price when shown,
        discount, rating, review count, merchant, and a per-product link
        (Google Shopping deep link, or the decoded merchant URL for Bing
        results). The ``source`` field records which engine answered.
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("query must not be empty")
    max_results = max(1, min(int(max_results), MAX_RESULTS))

    # search_with_fallback retries Google's probabilistic junk-grid /
    # bot-check responses, then falls back to Bing Shopping when needed.
    result = await search_with_fallback(
        query, hl=hl, gl=gl, cookie_header=current_header(), source=source
    )
    if max_results < len(result.products):
        result.products = result.products[:max_results]
        result.product_count = len(result.products)
    return result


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
