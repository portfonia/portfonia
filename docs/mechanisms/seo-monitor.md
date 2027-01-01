# SEO and AI-discovery monitor

Issue #905. A weekly, read-only, deterministic job that measures whether
portfonia.com can be found by Google, Bing and LLM-backed search products.
It needs no LLM. Code: `tools/seo_monitor/` (a standalone uv project, not part
of the backend or frontend builds).

## What it measures

| Source | Needs | What it collects |
|---|---|---|
| `site` (required) | nothing | the sitemap (3 attempts in total for fetch and parse; index recursion up to 3 levels), every sitemap URL fetched without following redirects (redirect chain of up to 5 hops recorded), HTML head metadata, the apex redirects for `http://` and `www`, crawler user-agent access to `/` and `/pricing`, `/llms.txt` and `/agent.md` |
| `robots` | nothing | `robots.txt` with Google's order of precedence (group chosen by user-agent product token, else `*`; longest matching path wins, `Allow` wins a tie; `*` and `$`; rules and URLs compared after percent-encoding normalization; ignored directives do not split a group). A 4xx other than 429 means no restrictions; a 429, 5xx or transport error fails this source (PARTIAL) and leaves `url-robots-blocked` unverified. Its `Sitemap:` lines name the sitemaps, else `/sitemap.xml` |
| `gsc` | service account | URL Inspection for every sitemap URL (raw JSON kept); Search Analytics by date, query and page (`dataState: final`): last 7 and 28 days against the preceding windows, top 20 queries and pages, brand queries; the Sitemaps list |
| `bing` | API key | `GetQueryStats`, `GetPageStats`, `GetCrawlStats` (read methods only) |
| `access_log` | gate verb | last 7 days of the filtered Caddy access log, excluding the monitor's own requests (every one carries `PortfoniaSEOMonitor` in its user agent, including the crawler-UA probes): requests and status mix per crawler family, top paths per AI crawler, non-crawler page views grouped by referrer (ChatGPT, Perplexity, Claude, Gemini, Copilot, Bing, Google, DuckDuckGo, GitHub, Other) |

The Search Console indexed count uses sitemap URLs inspected as its
denominator; it is not the property-wide indexed total, which the API does not
expose.

## Findings

Each finding is a stable `(rule_id, scope)` pair; the scope is a URL, a
`URL [Bot]` pair, or `site`.

| Rule | Fires when |
|---|---|
| `sitemap-unavailable` | the sitemap fetch or XML parse fails 3 times (run is FAILED) |
| `url-status-not-200` | a sitemap URL's first response is not 200 (redirects included) or the request fails |
| `url-robots-blocked` | robots.txt disallows the URL for Googlebot |
| `url-noindex` | meta robots/googlebot or `X-Robots-Tag` contains `noindex`/`none` |
| `url-canonical-not-self` | not exactly one canonical, or it is not the URL itself |
| `url-hreflang-mismatch` | the page's hreflang alternates differ from the sitemap's for that URL |
| `url-lang-mismatch` | `<html lang>` differs from the locale implied by the path prefix |
| `url-title-missing`, `url-description-missing` | empty or absent |
| `duplicate-title`, `duplicate-description` | the same value on two URLs of one locale; when any page of a locale was not fetched, that locale's pages do not count as checked |
| `url-jsonld-invalid` | a JSON-LD block is not valid JSON |
| `host-redirect` | `http://`, `https://www.` or `http://www.` does not reach the apex with a 301/308 first hop and a 200 |
| `bot-blocked` | a crawler user agent does not get 200 |
| `agent-doc-unavailable` | `/llms.txt` or `/agent.md` is not 200 with a body |
| `gsc-not-indexed` | URL Inspection verdict is not `PASS` (raw `coverageState` kept) |
| `gsc-canonical-mismatch` | Google-selected canonical differs from the user canonical |

URL comparison treats an empty path and `/` as the same URL and nothing else.

Run comparison: each finding is `new`, `persisting`, `resolved` or
`unverified` against the previous run's open set. A finding is `resolved` only
if the check that produced it ran for that scope in the current run; otherwise
it is carried forward as `unverified` with its original first-seen date. A
fixed page that Google has not re-crawled therefore shows its site finding
resolved while its `gsc-*` finding persists.

## Run status and exit codes

`FAILED` (exit 2) when the site source fails (sitemap unavailable);
`PARTIAL` (exit 1) when any other source (`robots`, `gsc`, `bing`,
`access_log`) is unconfigured or failed;
`COMPLETE` (exit 0) otherwise. The systemd unit treats exit 1 as success.

## Outputs

- `<state_dir>/state.sqlite`: `runs`, `findings` (one row per finding and run,
  with state and first-seen date), `source_results`. No pruning.
- `<state_dir>/runs/<date>-<run_id>/`: `summary.json`, `findings.json`,
  `pages.json`, `gsc_raw.json`, `access_summary.json` (each with
  `schema_version`), and `report.md`. A failed Search Console source still
  keeps the URL Inspection responses it collected. `<state_dir>/latest` points at the newest
  run. Directories `0755`, files `0644`, so other local accounts (the owner's
  agents) can read them; no secret is ever written there.
- Obsidian: one entry appended per run to `Hermes/Portfonia/Op Report/SEO-Weekly-YY.md`:
  a short summary, the run directory path on the agent host, and the full
  report in a collapsed `> [!note]- Full report` callout, so the note is
  readable on any device; the run files themselves stay on the agent host.
  A new note starts each calendar year. Each append is written atomically with a snapshot
  (kept under `<state_dir>/vault-snapshots/`, not pruned), read-back check and
  rollback, then committed and pushed.
- Email: the Markdown report as plain text via the Resend API to the admin
  inbox.

Each publish step is independent; its result is recorded in `summary.json`.

## Public-site access log

`Caddyfile` logs only the `portfonia.com` site. Each record holds exactly
`ts`, `request.method`, `request.host`, `request.uri` (query removed),
`status`, `size`, `duration`, `ua` and `ref` (query removed). Remote/client IP,
port, protocol, TLS details, `bytes_read`, every other request header, all
response headers and Caddy's `level`/`logger`/`msg` metadata (empty keys on the
wrapped JSON encoder) are removed; verified on `caddy:2.11.4-alpine` (the
production image is now `portfonia-caddy`, built from `caddy:2.11.9-alpine`
in `caddy/Dockerfile` since #986). Daily roll,
`roll_keep_for 2160h` (90 days). The filter was verified against the real
`caddy:2-alpine` image, including that filters apply to `log_append` fields.
The Privacy Policy (section 2) states this in all four locales. File output
changes need a Caddy restart (`docs/deployment.md`).

The monitor reads the log through the owner's existing read-only SSH
forced-command gate (verb `seo-access-log <since_epoch>`, which prints records
with `ts >= since_epoch` from the current and rolled files). The gate lives in
the owner's infrastructure repository, not here.

## Setup (owner actions)

1. Search Console: create a Google Cloud service account, enable the Search
   Console API, and add the account's email to the `sc-domain:portfonia.com`
   property as a Restricted user. Save the JSON key as the file the config
   names. The monitor requests only `webmasters.readonly`.
2. Bing Webmaster Tools: add portfonia.com (importing from Search Console is
   enough), then create an API key (Settings, API access). The key also grants
   write methods; the monitor calls none of them.
3. Agent host: copy `config.example.json` to the untracked config path, create
   the state directory, install the units from `tools/seo_monitor/deploy/`
   into the user's systemd directory, and enable the timer. Run
   `python -m seo_monitor doctor` first.

## Not built

No link-graph crawl, soft-404 heuristic, CrUX/Lighthouse data, product-copy
consistency engine, retention pruning, indexing request, sitemap submission or
IndexNow ping. Paid LLM visibility probes are a separate follow-up.
