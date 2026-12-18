# google-shopping-mcp

An [MCP](https://modelcontextprotocol.io) server that gives your AI assistant a
**Google Shopping search** tool. There is no official free API for Google
Shopping search results, so this server fetches the public Shopping results
page (`https://www.google.com/search?q=...&udm=28` — the page behind URLs like
`https://www.google.com/search?q=dgx+spark&udm=28`) and parses the
server-rendered product cards into structured data.

## What it returns

For each product card: title, current price (+ numeric value and ISO currency),
foreign-currency price when Google shows one, "Was" price and discount
percentage, rating and review count, merchant name (with "& more" sellers
flagged), delivery notes, stable Google product/offer IDs, and a deep link
back to the product on Google Shopping.

## Install / run with uvx

The package is a standard PEP 621 project with a console script, so it runs
anywhere `uvx` runs:

```bash
# from a checkout
uvx --from /path/to/google-shopping-mcp google-shopping-mcp

# once published to PyPI
uvx google-shopping-mcp
```

Or install it as a persistent tool:

```bash
uv tool install google-shopping-mcp
```

Or run from a checkout without installing:

```bash
uv sync
uv run google-shopping-mcp
```

The server speaks MCP over **stdio** (the default and only transport for now).

## MCP client configuration

```json
{
  "mcpServers": {
    "google-shopping": {
      "command": "uvx",
      "args": ["google-shopping-mcp"],
      "env": {
        "GOOGLE_COOKIES": "NID=...; AEC=...; DV=...; SIDCC=...; SEARCH_SAMESITE=..."
      }
    }
  }
}
```

(For a local checkout use `"args": ["--from", "/path/to/google-shopping-mcp",
"google-shopping-mcp"]` with `"command": "uvx"`.)

## Tool reference

### `google_shopping_search`

Search Google Shopping and return structured product results.

| Parameter       | Type   | Default | Description                                        |
| --------------- | ------ | ------- | -------------------------------------------------- |
| `query`         | string | (req.)  | Product search terms, e.g. `"dgx spark"`           |
| `hl`            | string | `"en"`  | Google interface language code                     |
| `gl`            | string | `"us"`  | Country code controlling prices/availability       |
| `max_results`   | int    | `40`    | Cap on returned products (page carries ~40)        |

Returns a `ShoppingSearchResult`: `query`, `resolved_url`, `product_count`,
`estimated_total` (Google's "About N results" hint when present), `note`
(diagnostics), and `products` in page order.

## Google cookies (important)

Google gates the Shopping results page behind **cookies and IP reputation**.
Requests without plausible Google cookies — and requests from datacenter/VPS
IPs — get a JS-challenge shell ("Please enable JS") instead of results. No
Google account login is required; an anonymous cookie subset works:

- Minimum useful subset (observed): `NID`, `AEC`, `DV`, `SIDCC`, `SEARCH_SAMESITE`

### How to supply cookies

In order of precedence:

1. `--cookies "NID=***; AEC=..."` (raw Cookie-header value, or a JSON object
   `{"NID": "...", ...}`)
2. `--cookies-file /path/to/file` (same two formats)
3. `GOOGLE_COOKIES` environment variable
4. `GOOGLE_COOKIES_FILE` environment variable

### How to get cookies from your browser

1. Open <https://www.google.com> in your browser (complete any consent prompts).
2. Open DevTools (F12) → **Network** tab → reload → click any `google.com`
   request → **Request Headers** → copy the entire `Cookie:` value.
3. Pass it via `--cookies`, `GOOGLE_COOKIES`, or a file.

If no cookies are configured, the server attempts an **anonymous bootstrap**
(warm the homepage, then search, retry once). That works on residential IPs
but usually fails from datacenter IPs, in which case the tool returns an
actionable error explaining the options above.

> Keep cookie values private — they identify your browser session to Google.
> The `.gitignore` excludes common cookie-file names; never commit them.

## Limitations

- **~40 results per query.** The results page carries about 40 product cards;
  deeper pagination is driven by client-side calls that Google bot-gates, so
  it is not attempted. (`num`/`start` URL params are deprecated by Google and
  return junk results — this server deliberately does not use them.)
- **No merchant product URLs.** The server-rendered HTML does not contain the
  real merchant links (e.g. `bestbuy.com/...`); those are generated
  client-side by Google's product viewer. Each product therefore gets a
  Google Shopping deep link (`link` field) that opens the product viewer.
- **Parsing is attribute-anchored but still scraping.** Google obfuscates CSS
  class names and they rotate; the parser anchors on stable attributes
  (`data-cid`, `aria-label`, `jsname`, `role="img"`). A Google layout change
  can still break it — that's the nature of scraping.
- **Terms of service.** Automated access to Google services may violate
  Google's Terms of Service. Use at your own risk, at reasonable rates, and
  prefer official/paid APIs (e.g. SerpApi, Bright Data) for production needs.

## Result quality & rate limiting

Google actively fights automated clients in two observable ways:

1. **Relaxed junk grid.** Instead of query-matched products, Google sometimes
   serves a canned grid of unrelated items (e.g. generic graphics cards for
   "dgx spark"). This happens to bare HTTP clients reliably and to
   browser-like clients probabilistically. The server sends a full
   browser-like header set (UA, `Sec-Fetch-*`, `sec-ch-ua`, `Referer`) and
   scores each response for query relevance; zero-relevance responses are
   retried with backoff (up to 3 attempts). If all attempts are irrelevant,
   the result carries a warning in `note`.
2. **Transient bot-check shells.** After bursts of requests, Google may
   serve the JS-challenge page for a while (minutes). The server detects
   this, retries with backoff, and raises a clear error if every attempt is
   blocked. Heavy bursts can escalate to an IP-level "unusual traffic"
   block that also affects a regular browser on the same network — the fix
   is to stop requesting for 10–30 minutes.

Practical guidance: keep query volume modest (a few searches per minute),
and treat a `note` warning as "retry later". Fresh cookies from a real
browser session dramatically improve both the hit rate and result quality.

## Development

```bash
uv sync                 # create .venv + install (incl. pytest)
uv run pytest           # unit tests (parser fixtures + cookie handling)
uv run pytest -m live   # live end-to-end tests against real Google
                        # (needs GOOGLE_SHOPPING_LIVE=1 and cookies)
```

Layout:

```
src/google_shopping_mcp/
├── __init__.py
├── __main__.py      # python -m google_shopping_mcp
├── cookies.py       # cookie input parsing + resolution (args/env/files)
├── server.py        # MCPServer + google_shopping_search tool + main()
└── shopping.py      # page fetch (httpx) + card parsing (lxml) + models
tests/
├── fixtures/               # product cards captured from real results pages
├── test_cookies.py
├── test_parser.py          # fixture-driven parser tests
├── test_merchant_variants.py  # label-format variants (Was/badges/returns/K-counts)
├── test_retry.py           # relevance-scored retry loop (offline, monkeypatched)
└── test_live.py            # gated behind -m live
```

## License

MIT — see [LICENSE](LICENSE).