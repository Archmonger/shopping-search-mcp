# shopping-search-mcp

An [MCP](https://modelcontextprotocol.io) server that gives your AI assistant a
**Google Shopping search** tool. There is no official free API for Google
Shopping search results, so this server fetches the public Shopping results
page (`https://www.google.com/search?q=...&udm=28` — the page behind URLs like
`https://www.google.com/search?q=dgx+spark&udm=28`) and parses the
server-rendered product cards into structured data.

When Google bot-checks the client (common from datacenter IPs, see
[Google cookies](#google-cookies-important)), the search **automatically falls
back to [Bing Shopping](https://www.bing.com/shop)**, which serves the full
results page to cookieless HTTP clients, and then to **DuckDuckGo Shopping**,
whose JSON data endpoint also serves cookieless clients (see
[DuckDuckGo Shopping provider](#duckduckgo-shopping-provider)). The `source`
field on every result tells you which engine answered.

The default engine is configurable with the `DEFAULT_SEARCH` environment
variable (`auto`, `google`, `bing`, or `duckduckgo`); see
[`search`](#search).

Additionally, when `OPENWEB_NINJA_API_KEY` is configured, a `search_ninja`
tool queries individual e-commerce sites (Amazon, Walmart, eBay, …) through
the metered [OpenWebNinja](https://www.openwebninja.com/api/real-time-e-commerce-data/llms.txt)
API.
When `SERP_API_KEY` is configured, a `search_serp` tool queries the same
retailers through the metered [SerpApi](https://serpapi.com/search-engine-apis/ecommerce-retail)
e-commerce engines (16 platforms, including a Google Shopping engine).

## What it returns

For each product card: title, current price (+ numeric value and ISO currency),
foreign-currency price when Google shows one, "Was" price and discount
percentage, rating and review count, merchant name (with "& more" sellers
flagged), delivery notes, stable Google product/offer IDs, and a deep link
back to the product on Google Shopping. Bing results additionally carry the
**decoded merchant product URL** (Google's page hides merchant URLs
server-side).
DuckDuckGo results carry a DDG redirect URL (DDG's data API does not expose
merchant product URLs).

## Install / run with uvx

The package is a standard PEP 621 project with a console script, so it runs
anywhere `uvx` runs:

```bash
# from a checkout
uvx --from /path/to/shopping-search-mcp shopping-search-mcp

# once published to PyPI
uvx shopping-search-mcp
```

Or install it as a persistent tool:

```bash
uv tool install shopping-search-mcp
```

Or run from a checkout without installing:

```bash
uv sync
uv run shopping-search-mcp
```

The server speaks MCP over **stdio** (the default and only transport for now).

## MCP client configuration

```json
{
  "mcpServers": {
    "shopping-search": {
      "command": "uvx",
      "args": ["shopping-search-mcp"],
      "env": {
        "GOOGLE_COOKIES": "NID=...; AEC=...; DV=...; SIDCC=...; SEARCH_SAMESITE=...",
        "DEFAULT_SEARCH": "auto",
        "OPENWEB_NINJA_API_KEY": "ak_...",
        "SERP_API_KEY": "..."
      }
    }
  }
}
```

(The `DEFAULT_SEARCH` variable is optional — see
[`search`](#search); it only changes the default engine.)
(The `OPENWEB_NINJA_API_KEY` and `SERP_API_KEY` are optional — see
[search_ninja](#search_ninja) and [search_serp](#search_serp); those tools
only appear when the respective variables are set.)

(For a local checkout use `"args": ["--from", "/path/to/shopping-search-mcp",
"shopping-search-mcp"]` with `"command": "uvx"`.)

## Tool reference

### `search`

Search Google Shopping and return structured product results.

| Parameter       | Type   | Default | Description                                        |
| --------------- | ------ | ------- | -------------------------------------------------- |
| `query`         | string | (req.)  | Product search terms, e.g. `"dgx spark"`           |
| `hl`            | string | `"en"`  | Google interface language code                     |
| `gl`            | string | `"us"`  | Country code controlling prices/availability       |
| `max_results`   | int    | `40`    | Cap on returned products (page carries ~40)        |
| `source`        | string | `DEFAULT_SEARCH` or `"auto"` | Engine strategy: `auto` (Google → Bing → DuckDuckGo fallback chain), `google` (no fallback), `bing` (Bing only), `duckduckgo` (DuckDuckGo only) |

The default engine can be changed globally with the **`DEFAULT_SEARCH`**
environment variable (`auto`, `google`, `bing`, or `duckduckgo`,
case-insensitive; unset means `auto`). An invalid value fails fast at server
startup with a clear error. A per-call `source` argument always overrides the
configured default.

Returns a `ShoppingSearchResult`: `query`, `resolved_url`, `source`
(`"google"`, `"bing"`, `"duckduckgo"`, `"ninja"`, or `"serp"`),
`product_count`, `estimated_total` (Google's "About N results" hint when
present), `note` (diagnostics, e.g. when a fallback happened), and `products`
in page order.

### `search_ninja`

Search a specific e-commerce site directly via the
[OpenWebNinja](https://www.openwebninja.com/api/real-time-e-commerce-data/llms.txt)
Real-Time E-commerce Data API. The tool **only appears when
`OPENWEB_NINJA_API_KEY` is set** in the server's environment.

> **Metered API:** plans cap monthly requests (100/month on the developer
> tier). Prefer `search` for general queries; use this for site-specific
> searches and keep call volume low.

| Parameter   | Type   | Default | Description                                          |
| ----------- | ------ | ------- | ---------------------------------------------------- |
| `platform`  | string | (req.)  | One of `amazon`, `walmart`, `target`, `ebay`, `aliexpress`, `costco`, `best-buy`, `wayfair`, `home-depot`, `lowes`, `google-shopping` |
| `query`     | string | (req.)  | Product search terms                                 |
| `limit`     | int    | `10`    | Max products to return (1–50)                        |
| `hl`        | string | `"en"`  | Language (google-shopping, costco)                   |
| `gl`        | string | `"us"`  | Marketplace/country (amazon, ebay, walmart, aliexpress, costco, google-shopping) |
| `sort_by`   | string | `null`  | Platform-specific sort key, e.g. `best_match`, `lowest_price`, `top_rated` (values differ per platform; the API validates them) |
| `min_price` / `max_price` | number | `null` | Price filters (not supported by every platform) |

Returns the same `ShoppingSearchResult` shape with `source="ninja"`: direct
product URLs on the queried site, seller/merchant names, ratings and review
counts where the platform exposes them. Errors (bad key, quota exhausted,
backend failures) surface as MCP tool errors mentioning the HTTP status.

### `search_serp`

Search a specific e-commerce site through the
[SerpApi](https://serpapi.com/search-engine-apis/ecommerce-retail) e-commerce
API. The tool **only appears when `SERP_API_KEY` is set** in the server's
environment.

> **Metered API:** plans cap monthly searches (250 on the free tier).
> Prefer `search` for general queries; use this for site-specific searches
> and keep call volume low. Identical query+parameter repeats within 1h are
> served from SerpApi's cache and do not count against the quota.

| Parameter   | Type   | Default | Description                                          |
| ----------- | ------ | ------- | ---------------------------------------------------- |
| `platform`  | string | (req.)  | One of `google_shopping`, `google_shopping_light`, `amazon`, `walmart`, `target`, `best_buy`, `costco`, `ebay`, `home_depot`, `lowes`, `bing_shopping`, `duckduckgo_shopping`, `flipkart`, `tesco`, `trader_joes`, `barnes_and_noble` |
| `query`     | string | (req.)  | Product search terms                                 |
| `limit`     | int    | `10`    | Max products to return (1–50)                        |
| `hl`        | string | `"en"`  | Language code (Google engines only)                  |
| `gl`        | string | `"us"`  | Country code (Google engines, `best_buy`, `home_depot`) |
| `sort_by`   | string | `null`  | Friendly sort key mapped per engine: `relevance`, `price_asc`, `price_desc`, `rating`, `best_seller`, `newest` (plus `discount` for `best_buy`, `featured` for `target`; unsupported combinations are ignored) |
| `min_price` / `max_price` | number | `null` | Price filters (not supported by every engine) |
| `free_shipping` | bool | `null` | Free-shipping filter (`google_shopping`, `google_shopping_light`, `lowes` only) |
| `page`      | int    | `1`     | Result page (`amazon`, `walmart`, `target`, `best_buy`, `home_depot`, `lowes`, `ebay`; the Google engines do not paginate) |

Returns the same `ShoppingSearchResult` shape with `source="serp"`: direct
product URLs on the queried site, seller/merchant names, ratings and review
counts where the platform exposes them. Errors (bad key, quota exhausted,
backend failures) surface as MCP tool errors mentioning the HTTP status.

## Bing Shopping fallback

Bing Shopping (`bing.com/shop`) is used automatically when Google is
unreachable/bot-checking, and can be requested explicitly with
`source="bing"`. Notable differences vs. Google results:

- **No cookies or bot-check** — plain HTTP works (verified 2026-12).
- **Links are direct merchant URLs.** Bing routes every card through its ad
  platform (`bing.com/aclick?...&u=<base64>`); the server decodes the `u`
  parameter so `link` is the real product URL.
- **No result-count hint** (`estimated_total` is `null`) and no stable
  product/offer IDs.
- The `mkt` market is derived from `gl` (e.g. `gl=de` → `mkt=de-DE`).

## DuckDuckGo Shopping provider

DuckDuckGo Shopping (`duckduckgo.com/?ia=shopping&q=...`) is available as the
last leg of the automatic fallback chain and can be requested explicitly with
`source="duckduckgo"` (or as the global default via
`DEFAULT_SEARCH=duckduckgo`).

How it works (verified 2026-12):

- The public DDG page is a JS-only shell, and DDG's own async endpoints
  (`duckduckgo.com/d.js`, `html.duckduckgo.com`) serve a JavaScript
  anomaly-detection challenge to non-browser clients. The shopping module's
  **data endpoint**, however, is not gated:
  `GET https://links.duckduckgo.com/m.js?shopping=1&o=json&q=<query>&mkt=<market>`
  returns the full results JSON to plain cookieless HTTP clients — the same
  request the browser frontend makes for the shopping module.
- **The data comes from Bing's index** (the response's `source` field is
  `bing_shopping`), so prices/merchants mirror Bing Shopping and the `mkt`
  parameter uses Bing market codes derived from `gl`.
- **~30 products per page, no pagination**: the API's pagination block
  reports zero pages and offset parameters have no reliable effect, so
  results are a single page.
- **Links are DDG redirects** (with tracking payloads); DDG does not expose
  merchant product URLs in the data payload.
- Ratings/reviews are whole numbers (0 means none); `low_price` is used as
  the "was" price when present and different from the current price.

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
- **No merchant product URLs (Google results only).** The Google
  server-rendered HTML does not contain the real merchant links (e.g.
  `bestbuy.com/...`); those are generated client-side by Google's product
  viewer. Each Google product therefore gets a Google Shopping deep link
  (`link` field) that opens the product viewer. Bing results do expose
  decoded merchant URLs.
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
   this, retries with backoff, and — if every attempt is blocked — falls
   back to Bing Shopping and then DuckDuckGo Shopping (`source="auto"`).
   Heavy bursts can escalate to an
   IP-level "unusual traffic" block that also affects a regular browser on
   the same network — the fix is to stop requesting for 10–30 minutes.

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
src/shopping_search_mcp/
├── __init__.py
├── __main__.py      # python -m shopping_search_mcp
├── bing.py          # Bing Shopping fallback (fetch + aclick decode + parse)
├── cookies.py       # cookie input parsing + resolution (args/env/files)
├── duckduckgo.py    # DuckDuckGo Shopping provider (m.js JSON data API)
├── openwebninja.py  # OpenWebNinja e-commerce API client (search_ninja)
├── serpapi.py       # SerpApi e-commerce engines client (search_serp)
├── server.py        # MCPServer + search / search_ninja / search_serp tools + main()
└── shopping.py      # page fetch (httpx) + card parsing (lxml) + models + fallback
tests/
├── fixtures/               # product cards captured from real results pages
├── test_cookies.py
├── test_parser.py          # fixture-driven parser tests
├── test_merchant_variants.py  # label-format variants (Was/badges/returns/K-counts)
├── test_retry.py           # relevance-scored retry loop (offline, monkeypatched)
├── test_bing_parser.py     # Bing fixture parser + aclick decoding
├── test_bing_fallback.py   # search engine routing (offline)
├── test_duckduckgo.py      # DuckDuckGo provider: parse + fetch + chain (offline)
├── test_openwebninja.py    # OpenWebNinja client: params, normalization, errors (offline)
└── test_live.py            # gated behind -m live
```

## License

MIT — see [LICENSE](LICENSE).
