# shopping-search-mcp

An [MCP](https://modelcontextprotocol.io) server (stdio) that gives your AI
assistant **shopping search**. There is no official free API for Google
Shopping, so the Google engine fetches the public Shopping results page
(`https://www.google.com/search?q=...&udm=28`) and parses the server-rendered
product cards into structured data. Google bot-checks automated clients often
— especially from datacenter IPs — so the server ships with a multi-engine
priority chain (Bing → Google → DuckDuckGo by default, configurable) plus two
optional third-party API engines:

| Tool | Search engine | Platforms | Requires |
| ---- | ------------- | --------- | -------- |
| `search` | Built-in | Google Shopping, Bing Shopping, DuckDuckGo Shopping — tried in `ENGINE_PRIORITY` order with automatic fallback (default: Bing → Google → DuckDuckGo) | optional Google cookies (see [Google cookies](#google-cookies-important)) |
| `search_ninja` | [OpenWebNinja](https://www.openwebninja.com/api/real-time-e-commerce-data/llms.txt) (metered) | Amazon, Walmart, Target, eBay, AliExpress, Costco, Best Buy, Wayfair, Home Depot, Lowe's, Google Shopping | `OPENWEB_NINJA_API_KEY` |
| `search_serp` | [SerpApi](https://serpapi.com/search-engine-apis/ecommerce-retail) (metered) | Google Shopping (incl. light), Amazon, Walmart, Target, Best Buy, Costco, eBay, Home Depot, Lowe's, Bing Shopping, DuckDuckGo Shopping, Flipkart, Tesco, Trader Joe's, Barnes & Noble | `SERP_API_KEY` |

Which engines `search` may use, and in which order it tries them, is
configurable with the `ENGINE_PRIORITY` environment variable, and the
`source` field on every result tells you which engine answered.

## What it returns

Every result is a `ShoppingSearchResult`: `query`, `resolved_url`, `source`,
`product_count`, `estimated_total` (a result-count hint when the engine
provides one), `note` (diagnostics, e.g. when a fallback happened), and
`products` in page order.

Each product carries: title, current price (+ numeric value and ISO currency
code), "Was" price and discount percentage, rating and review count, merchant
name, and delivery notes where the engine provides them.

What differs per engine:

| Engine | `link` | IDs & extras |
| ------ | ------ | ------------ |
| `google` | Google Shopping deep link — merchant product URLs are generated client-side and not exposed server-side | stable Google product/offer/group/card IDs; foreign-currency price when shown; "& more" sellers flagged |
| `bing` | **decoded merchant product URL** (Bing ad-click redirects are decoded) | none |
| `duckduckgo` | DDG redirect URL (carries tracking payloads); the data API does not expose merchant URLs | none |
| `ninja` / `serp` | direct product URL on the queried site | seller/merchant, ratings and review counts where the platform exposes them |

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
    "shopping_search": {
      "command": "uvx",
      "args": ["shopping-search-mcp"],
      "env": {
        "GOOGLE_COOKIES": "NID=...; AEC=...; DV=...; SIDCC=...; SEARCH_SAMESITE=...",
        "ENGINE_PRIORITY": "bing, google, duckduckgo",
        "OPENWEB_NINJA_API_KEY": "ak_...",
        "SERP_API_KEY": "..."
      }
    }
  }
}
```

For a local checkout use `"command": "uvx"` with
`"args": ["--from", "/path/to/shopping-search-mcp", "shopping-search-mcp"]`.

### Environment variables

| Variable | Required | Effect |
| -------- | -------- | ------ |
| `GOOGLE_COOKIES` | no | Cookie header (raw `Cookie:` value or JSON object) for Google — see [Google cookies](#google-cookies-important) |
| `GOOGLE_COOKIES_FILE` | no | Same, read from a file; lower precedence than `GOOGLE_COOKIES` |
| `ENGINE_PRIORITY` | no | Comma-separated list of the engines `search` may use, in priority order (e.g. `bing, google, duckduckgo`); default `bing, google, duckduckgo`; unsupported or empty entries fail fast at startup |
| `OPENWEB_NINJA_API_KEY` | for `search_ninja` | Enables the `search_ninja` tool (metered OpenWebNinja API) |
| `SERP_API_KEY` | for `search_serp` | Enables the `search_serp` tool (metered SerpApi) |

All are optional — the server starts without them. The `search_ninja` and
`search_serp` tools only appear in the tool list when their API key is set.

## Tool reference

### `search`

Search the shopping engines and return structured product results.

| Parameter       | Type   | Default | Description                                        |
| --------------- | ------ | ------- | -------------------------------------------------- |
| `query`         | string | (req.)  | Product search terms, e.g. `"dgx spark"`           |
| `hl`            | string | `"en"`  | Interface language code (Google UI; Bing `setlang`) |
| `gl`            | string | `"us"`  | Country code controlling prices/availability       |
| `max_results`   | int    | `40`    | Cap on returned products, clamped to 1–40          |
| `source`        | string | `"auto"` | Engine strategy: `auto` (walks the `ENGINE_PRIORITY` chain), `google` / `bing` / `duckduckgo` (that engine only, no fallback — must be enabled by `ENGINE_PRIORITY`) |

The enabled engines and their priority order are configurable globally with
the **`ENGINE_PRIORITY`** environment variable: a comma-separated list of
`google`, `bing` and `duckduckgo` (case-insensitive; duplicates dropped;
unset means `bing, google, duckduckgo`). Unsupported or empty entries fail
fast at server startup with a clear error. A per-call `source` argument
selects a single engine (no fallback), but only if that engine is enabled by
`ENGINE_PRIORITY` — otherwise the call fails with a tool error.

A per-call `cookie` is not accepted — Google cookies come from the CLI flags
or environment (see [Google cookies](#google-cookies-important)).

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

## Search engines

### Google Shopping

The results page is scraped over plain HTTP with a browser-like header set
(see [Result quality & rate limiting](#result-quality--rate-limiting) for the
anti-automation behaviors the server handles). Google gates the page behind
**cookies and IP reputation** — without plausible cookies (and especially from
datacenter IPs) it serves a JS-challenge shell instead of results. No Google
account login is required; see [Google cookies](#google-cookies-important).

### Bing Shopping (default engine)

Bing Shopping (`bing.com/shop`) is the first engine of the priority chain
(tried automatically unless `ENGINE_PRIORITY` says otherwise), and can be
requested explicitly with `source="bing"`. Notable differences vs. Google
results:

- **No cookies or bot-check** — plain HTTP works (verified 2026-12).
- **Links are direct merchant URLs.** Bing routes every card through its ad
  platform (`bing.com/aclick?...&u=<base64>`); the server decodes the `u`
  parameter so `link` is the real product URL.
- **No result-count hint** (`estimated_total` is `null`) and no stable
  product/offer IDs.
- The `mkt` market is derived from `gl` (e.g. `gl=de` → `mkt=de-DE`).

### DuckDuckGo Shopping

DuckDuckGo Shopping (`duckduckgo.com/?ia=shopping&q=...`) is the last leg of
the default priority chain and can be requested explicitly with
`source="duckduckgo"` (or enabled/reordered globally via
`ENGINE_PRIORITY`, e.g. `ENGINE_PRIORITY=duckduckgo,bing`).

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

- **Single-page results.** Google's page carries ~40 product cards; deeper
  pagination is driven by client-side calls that Google bot-gates, so it is
  not attempted (`num`/`start` URL params are deprecated by Google and return
  junk results — this server deliberately does not use them). DuckDuckGo's
  API returns ~30 products and reports no pagination; Bing serves one page.
- **No merchant product URLs (Google results only).** The Google
  server-rendered HTML does not contain the real merchant links (e.g.
  `bestbuy.com/...`); those are generated client-side by Google's product
  viewer. Each Google product therefore gets a Google Shopping deep link
  (`link` field) that opens the product viewer. Bing and the API engines do
  expose direct merchant/product URLs.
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
browser session dramatically improve the hit rate and result quality.

## Development

```bash
uv sync                 # create .venv + install (incl. pytest)
uv run pytest           # unit tests (offline: parser fixtures + providers)
uv run pytest -m live   # live end-to-end tests against the real engines
                        # (needs GOOGLE_SHOPPING_LIVE=1; the Google tests
                        #  additionally need cookies)
```

Layout:

```
src/shopping_search_mcp/
├── __init__.py
├── __main__.py      # python -m shopping_search_mcp
├── bing.py          # Bing Shopping provider (fetch + aclick decode + parse)
├── cookies.py       # cookie input parsing + resolution (args/env/files)
├── duckduckgo.py    # DuckDuckGo Shopping provider (m.js JSON data API)
├── openwebninja.py  # OpenWebNinja e-commerce API client (search_ninja)
├── serpapi.py       # SerpApi e-commerce engines client (search_serp)
├── server.py        # MCPServer + search / search_ninja / search_serp tools + main()
└── shopping.py      # page fetch (httpx) + card parsing (lxml) + models + priority chain
tests/
├── fixtures/               # real captures: Google/Bing result cards + DDG m.js JSON
├── test_cookies.py
├── test_parser.py          # fixture-driven parser tests
├── test_merchant_variants.py  # label-format variants (Was/badges/returns/K-counts)
├── test_retry.py           # relevance-scored retry loop (offline, monkeypatched)
├── test_bing_parser.py     # Bing fixture parser + aclick decoding
├── test_bing_fallback.py   # search engine routing + priority chain (offline)
├── test_duckduckgo.py      # DuckDuckGo provider: parse + fetch + chain (offline)
├── test_openwebninja.py    # OpenWebNinja client: params, normalization, errors (offline)
├── test_serpapi.py         # SerpApi client: params, per-engine mappers, errors (offline)
├── test_server.py          # tool schemas + ENGINE_PRIORITY env handling (offline)
└── test_live.py            # gated behind -m live
```

## License

MIT — see [LICENSE](LICENSE).
