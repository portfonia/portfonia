# Capture layer, incremental reporting, and shared-compute stages (ADR-002, Ring 1 A1-A4)

### On-demand report generation is async (issue #193)

**Trigger**: production false failure (2026-08-25, Ring 1-B UAT). Report
`d30739a1` — request at 02:19:04, frontend proxy `ECONNRESET` at ~29.8s with a
plain-text 500 (`Failed to proxy http://backend:8000/reports/generate`), while
the backend's `report.generate.end status=success` and the email landed at
02:24:24 (~5m21s). Pass 2 alone routinely runs minutes, so any realistic book
through the proxied path hits it; the client's `.json()` then threw a
`SyntaxError` on the proxy's body, compounding the lie. Not a B4/B5
regression — a Ring 0 synchronous-long-request gap.

**Current contract (issue #642)** — on-demand report writes are Ops-only:

| Endpoint | Behavior |
| --- | --- |
| `POST /admin/users/{user_id}/reports/generate` | Optional `GenerateReportRequest`; no body or `{}` uses incremental/manual with no date or currency override. Missing user: 404; inactive user: 422. Creates a pending `report_jobs` row and returns 202 `ReportJobOut`. Enqueues `generate_report_job`; enqueue failure marks the row failed and returns 503. |
| `GET /admin/report-jobs/{job_id}` | Ops-token poll, not user-scoped. Missing job: 404. Returns job status, linked report id/status and error. |
| `POST /admin/users/{user_id}/reports/{report_id}/send` | Sends an existing unsent success report without regenerating. Wrong user/report pair: 404; non-success: 422; already sent: 200 `already_sent`; failed delivery: 502; sent: 200 `sent`. |

The worker resolves the target user's own report language and base currency;
an explicit request currency overrides the preference. The existing report
pipeline owns deduplication, compliance, email gates and error outcomes. Job
success means the pipeline finished, not that email was delivered. Worker
redelivery for a terminal job remains a no-op. The `report_jobs` table and
its CASCADE foreign keys are unchanged; there is no migration or new setting.

The synchronous Ops generate handler and user generate/job-poll/regenerate/send
routes are removed. Ops `/admin/users/{user_id}/reports/{report_id}/rerun`
is unchanged. Scheduled fan-out and other user email/LLM features are unchanged.
A killed worker can still leave a pending job; a poll deadline means unknown,
not failed. No sweeper, task time limit or second pipeline is introduced.

### Report history (web, issue #642)

Authenticated users read their own history at `/reports`. `GET /reports`
returns `ReportListPage` (`items`, `page`, `page_size`, `total`, `kinds`),
20 rows per page. The canonical list endpoint has no trailing slash, so SSR
and `/api/reports` do not require a backend redirect. Sort is `desc` by
default or `asc`, ordered by report date then creation timestamp. Optional
`date_from`/`date_to` are inclusive ET report dates; reversed ranges and invalid
page/sort/kind values return 422. Beyond-last pages return empty items and
the real total. Only kind `report` is supported. URL query parameters preserve
filters and pagination across refresh and Back.

Success/skipped rows are available links; needs-review and in-progress rows
are bodyless Under review/Generating placeholders. Failed rows are excluded.
`GET /reports/{id}` returns a non-null `ReportDetailOut` only for the owner's
success/skipped report with non-null Markdown; all other cases return the
same 404. Neither `report_inputs` nor stored email `report_html` is exposed.
`report_body_html` is computed with the email sender's shared `_md` instance
(`html=False`, tables enabled), without its email template/styles/unsubscribe
footer. Markdown-it's own table alignment styles remain. The detail renders
that fragment, downloads the exact stored Markdown as
`portfonia-briefing-<report_date>.md`, and uses browser print for PDF. Print
hides site chrome and controls, using white background and black text; wide
tables scroll within their container on screen. No dependency is added.

**Historical production status for #193 (2026-09-10; the user job route it mentions was removed by #642)**: deployed — prod `main` is `cb78eb9`
(contains #416's `9fd7b0d`), migration `c4d5e6f7a8b9` is applied
(`report_jobs` present, with the `ck_report_jobs_status` CHECK and both
CASCADE foreign keys), the worker has `generate_report_job` registered, and
`GET /api/reports/jobs/{job_id}` is reachable through the frontend proxy (401
with no or a forged token, against 404 for an unknown path — so the route
exists in the deployed build and its auth is enforced). The end-to-end
proxied acceptance run on a real multi-minute book (issue #193 requirement 7)
had not been done as of that date, which is why the issue stays open.

### FX currency coverage + ticker-normalization consistency (issue #204, PR #253)

**Trigger**: PSH (Pershing Square Holdings) silently excluded from §1/totals
across two separate report runs three days apart (#204, later #249 as a
duplicate). Three independent bugs, not the "missing price_snapshots row"
the issue title suggested — verified against real production data before
any fix:

1. **FX pair coverage.** `VALID_CURRENCIES` (`app/schemas/holdings.py`) has
   always listed 14 currencies, but `fx_fetcher._PAIRS` and
   `portfolio_calculator._CURRENCY_TO_FX_PAIR` only covered CNY/CNH/HKD —
   the other 11 (GBP/EUR/JPY/SGD/AUD/CAD/CHF/KRW/TWD/MOP/NZD) had no FX
   pair anywhere, so `_to_base()` always returned `None` for them regardless
   of price correctness. All 11 added, mirroring the existing pattern. Two
   drift-guard tests pin `_PAIRS`/`_CURRENCY_TO_FX_PAIR` each to
   `VALID_CURRENCIES`, plus a third (review finding, round 1) pinning them
   to each other directly — either one alone matching `VALID_CURRENCIES`
   does not guarantee the two tables' pair *names* agree with each other.
2. **Ticker collision.** Bare `PSH` resolves on yfinance to an unrelated
   US-listed ETF (~$50, exchange "BTS"), not the real LSE-listed Pershing
   Square Holdings (`PSH.L`). `price_snapshots` *did* have a row for
   `PSH`/`US` — it was pricing the wrong security. `_yfinance.py` gained
   `_TICKER_SYMBOL_OVERRIDE` (a hardcoded collision table, currently just
   `{"PSH": "PSH.L"}`) composed into a new `_normalize_ticker()` alongside
   the existing HK suffix normalizer (issue #64/#69) — same shape as #69's
   fix, not a new mechanism.
3. **GBX vs GBP.** yfinance quotes `PSH.L` in GBX (pence, a subunit of GBP),
   not GBP itself (`fast_info.currency == "GBp"`). Found while fixing #2:
   without correcting this, fix #1 alone would have valued the holding
   100x too high. Issue #311 replaced the per-ticker `_TICKER_PRICE_SCALE`
   table with a generic check: scale by 1/100 whenever the *fetched*
   currency is `GBp` (lowercase p), at every extraction point
   (`fetch_last_close`, `fetch_ohlcv_range`, `fetch_spot`). `_TICKER_SYMBOL_OVERRIDE`
   (PSH ticker-collision) is unchanged — that is a different mechanism.

**The consistency invariant this surfaced** (review round 1/2, blacktomb42 —
2 further rounds of `CHANGES_REQUESTED` after the first fix landed): capture
writes `price_snapshots` rows keyed by `_normalize_ticker(raw)`, so **every**
downstream consumer that re-derives a lookup/join key from a raw
`Holding.ticker` must apply the exact same normalization, not just the
call sites the original bug happened to touch. This turned out to be more
call sites than #69's HK fix needed, because #204 landed after several new
consumers of the identifier convention had been added since:

- `price_capture.capture_prices` / `fetch_last_close` / `fetch_ohlcv_range`
  / `fetch_spot` (write side — `fetch_spot` previously had **no**
  normalization at all, a pre-existing gap independent of #204's PSH case)
- `portfolio_calculator.compute_portfolio` (§1 valuation)
- `window_data.select_user_anomalies` / `window_data.compute_global_moves`
  (via `user_scope.global_identifier_universe`, the identifier-universe
  producer — round 1 finding: this one was missed in the first PR revision,
  splitting PSH across two identifiers, correct in §1 but silently absent
  from anomaly detection and L1 facts)
- `portfolio_weights._holding_identifier` (feeds `large_weight_identifiers`
  and the §3 proportionality key; moved here by issue #640, which removed
  the former `report_assembly._identifier` and
  `ticker_intel._holding_identifier`/`build_l1_facts` call sites)
- `technical_position.compute_technical_position` (round 2 finding: this one
  queries `price_snapshots` directly with the raw ticker rather than joining
  against an already-normalized dict, so it needed the fix at the *query*
  itself, not just a join-key adjustment — otherwise §4.4 stays permanently
  empty for any ticker needing normalization, independent of every other
  fix in this list being correct)
- `price_fetcher.update_holding_prices` (round 2 finding: `fetch_last_close`
  returns normalized keys, but the write-back loop matched against the raw
  `Holding.ticker` — so `market_price`/`price_as_of` were never refreshed
  for PSH going forward, meaning `compute_portfolio`'s `h.market_price`
  fallback stayed pinned to the pre-fix, wrong-security value indefinitely
  whenever a fresh `price_snapshots` close wasn't available for some reason)
- `routers/holdings._tickers_with_sparse_history` (round 2 finding: the
  confirm-time check for "does this ticker already have enough close bars"
  queried by the raw ticker too, so it never found the normalized rows and
  re-enqueued a full 420-day `backfill_ohlcv_task` on every single confirm
  for a ticker that already had a year of correctly-captured history)
- `price_capture.capture_prices`'s own `missing`-list check (issue #351,
  PR #352 — a consumer added after #204 landed, missed by every later
  audit pass since it touches a *derived fallback-trigger list*, not a
  lookup key): `missing = [t for t in selected if t not in ohlcv/spot]`
  compared the raw selected ticker against `ohlcv`/`spot`'s normalized
  keys, so any ticker that normalizes (PSH included) was permanently
  misclassified as a capture failure — wasting the US-only
  Massive.com/Finnhub fallback calls and polluting capture telemetry on
  every run, even when yfinance had already succeeded. Fixed by comparing
  `_normalize_ticker(t)` instead, in both the close (Massive) and spot
  (Finnhub) branches. A review follow-up on the same PR caught that the
  `missing` list itself must hold the *normalized* form too, not just be
  compared against it: on a genuine miss (not just this normalization
  bug), the fallback call was still handed the raw ticker, which for a
  future override-table entry could ask a US-only provider for an
  entirely different instrument than the one it needed — the same
  wrong-instrument collision class #204 exists to prevent.

`holding_parser.py`'s own `_normalize_hk_ticker` (a *separate*, older
function — parse-time DB-write canonicalization, e.g. `02333.HK` →
`2333.HK`) is intentionally untouched: it operates at a different layer
(what gets stored on `Holding.ticker`) than `_yfinance._normalize_ticker`
(what gets used as a lookup/fetch key), and #204's bug was entirely in the
latter.

**Superseded by issue #311**: the capture scheduler now has independent
nodes for UK / Europe / Japan / Korea in addition to US / HK / A-Share.
Unresolvable listings still store `market="Other"` but are marked
`capture_supported=False` rather than being silently treated as US or
dropped. See the issue #311 section below.

### Independent UK / Europe / Japan / Korea capture (issue #311)

UK (LSE `.L`), Europe (Euronext `.AS`/`.PA`, Xetra `.DE`), Japan (TSE `.T`),
and Korea (KRX `.KS`/`.KQ`) are independently scheduled capture markets, not
a shared catch-all. `_MARKET_NODES` (beat) and `backfill_ohlcv_task._MARKETS`
walk the same closed order from `CAPTURE_MARKET_ORDER` in
`app/services/markets.py`: US, HK, A-Share, UK, Europe, Japan, Korea.

Close anchors (market-local clocks, same node schema as HK/CN — open+close,
no after-hours): UK `Europe/London` 16:30; Europe `Europe/Berlin` 17:30;
Japan `Asia/Tokyo` 15:00; Korea `Asia/Seoul` 15:30.

`Holding.market` is a closed set of those seven buckets plus `Other` as an
explicit fallback (DB CHECK `ck_holdings_market`). Other is a legitimate
stored value, never a rejection flag. Capture, section 1, and Pass 2 key
off `Holding.capture_supported` (boolean, default true) via
`is_capture_supported()`, never off `market == "Other"`. Cash / WMP /
manual rows stored as Other stay `capture_supported=True`.

Two-way resolution (`resolve_holding_market`): (1) ticker suffix or a
declared supported market → scheduled capture; (2) otherwise persist
`market="Other"` + `capture_supported=False`. Upload parse never deletes a
row solely because the market cannot be resolved. Confirm recomputes the
flag server-side so a client cannot enable speculative yfinance. Capture
and `update_holding_prices` / `backfill_sectors` skip
`capture_supported=False` — no speculative yfinance lookup.

**Existing `market="Other"` rows stay `capture_supported=True` until
re-resolved** (issue #313 item 4): migration `c7d8e9f0a1b2` defaults every
pre-existing row — including ones already stored as Other, e.g. a UK
holding uploaded before this issue's UK node existed — to
`capture_supported=True`, because the migration runs raw SQL against
Fernet-encrypted ciphertext and cannot decrypt `ticker` to re-resolve it
(documented in the migration's own docstring). This is not silently
rewritten as part of the migration. **Re-confirm is not a general fix for
this** (PR #314 post-merge review, round 2): `_apply_write_defaults`
(`routers/holdings.py`, shared by `confirm_holdings` and
`update_holding`'s single-row PATCH) passes the row's already-stored
`market` straight into `apply_confirmed_exchange_suffix`, and that
function's `_confirmed_market` gate returns immediately for any value
already in `VALID_HOLDING_MARKETS` — "Other" included — so no `.L`-style
suffix ever gets forced and `resolve_holding_market` still promotes a
still-bare, currency-hinted ticker (e.g. `VOD` + GBP) to `market="US"`. A
re-confirm only reaches the correct value for a row whose ticker is
*already* suffixed (e.g. `VOD.L` stored as Other before the UK node
existed) — that path resolves out of Other correctly because the ticker
suffix alone is enough for `market_from_ticker`, with no suffix-forcing
step required. The one-off idempotent script
`app/scripts/backfill_capture_supported.py` (dry-run by default, `--apply`
to commit) is what actually covers the still-bare-ticker case: it seeds
`market=None` before re-resolving, so `_confirmed_market` treats the row
as undetermined instead of already-confirmed and the suffix-forcing step
runs. It re-resolves every existing `market="Other"` row **except**
`asset_type in ("cash", "wmf")`, which the scan skips outright (issue
#316 item 1: a legacy cash/wmf row can still carry a spurious pre-#120
ticker, and that asset_type is never in scope for this rewrite regardless
of what ticker it carries) — reclassifying now-resolvable tickers (e.g.
into UK/Europe/Japan/Korea), **rewriting `ticker` itself when a suffix
gets forced** (e.g. `VOD` -> `VOD.L`, the change an operator most needs
to see on the script's stdout, dry-run (the default) or `--apply`, not
just the `market`/`capture_supported` columns), and flipping
`capture_supported=False` for tickers that still don't resolve, so
section 1 renders "[market not supported]" instead of sitting in Other
limbo indefinitely. Mirrors the
one-off-script (not a migration, not a new bulk `/admin/*` endpoint)
precedent already established for the email-verification backfill (issue
#260).

Section 1 shows `[market not supported]` (i18n_glossary.yml) for those
rows, distinct from `[price unavailable]` (issue #295). Same aggregate
exclusion: `market_value_base` is None, not added to totals, not recorded
as a stale ticker. Pass 2 omits them entirely so the LLM never narrates a
holding with no real price basis.

Subunit handling is generic: yfinance marks LSE ordinary shares with
`currency == "GBp"` (lowercase p). Scale by 1/100 whenever that marker is
present, regardless of ticker. EUR / JPY / KRW have no equivalent subunit
convention and must not be scaled. The old per-ticker `_TICKER_PRICE_SCALE`
table is gone; `_TICKER_SYMBOL_OVERRIDE` (PSH collision) remains.

**Fail-closed LSE omit on unknown currency** (`_safe_scaled_price` /
`_yfinance.py`): `_scale_price(value, None)` is identity, so an LSE bar that
got OHLCV but lost `fast_info.currency` would otherwise store pence as
pounds — the exact 100x bug class #204/#311 exist to kill. Unknown currency
on an LSE ticker (`_is_lse_ticker`) omits the bar entirely rather than
storing it unscaled; EUR/JPY/KRW/US stay unscaled when currency is missing
since they have no subunit marker. Checked as falsy, not just `currency is
None` (issue #313 item 2) — `_fetched_currency`'s `str | None` return type
does not rule out yfinance itself handing back an empty string, and an
empty string is not `_GBPENCE` so it would otherwise fall through to the
unscaled `return value` path.

**`capture_supported=False` also excluded from the L0/L1 shared-compute
universe** (`global_identifier_universe`, `user_scope.py`, issue #313 item
1): capture itself already skips these holdings (see above), but the
Stage-A1 identifier universe that L1 anomaly detection and the SHARED
TICKER INTEL assembly block read from was filtered only on
`pricing_mode == "auto"` — an unresolvable ticker had no price series
captured for it, yet could still surface there. Now filtered through the
same `is_capture_supported()` helper capture/`price_fetcher`/
`portfolio_calculator` already gate on. The report-assembly holdings list
(`report_assembly.py`) and Pass 2 prompt (`report_prompts.py`) already
omitted these names from LLM-facing context on the per-report side —
`report_sections.py` (section 1) is the distinct case that deliberately
keeps the row, rendering `[market not supported]` rather than omitting it;
this closes the shared-compute-layer sibling gap in the other two.
Issue #640 later removed L1, the assembly path and `report_assembly.py`;
`global_identifier_universe` and its `is_capture_supported()` filter
remain for anomaly detection.

**Bare ticker with no exchange suffix, resolved for the declared-market
case by PR #310** (issue #313 item 5): a bare `VOD`/`PSH` uploaded without
`.L` used to resolve to US via `market_from_ticker`'s bare-ticker rule, not
UK. PR #310 (issue #92, merged) added `apply_confirmed_exchange_suffix()` /
`normalize_ticker_and_currency()` in `holding_parser.py`, which force the
right exchange suffix at parse/confirm time once `_confirmed_market`
determines a market — from a user-declared `market`, or a confident
derivation (ticker suffix already present, `fund_code`, the
`_TICKER_SYMBOL_OVERRIDE` table, or currency: GBP->UK, HKD->HK, EUR->Europe,
JPY->Japan, KRW->Korea, CNY 6-digit->A-Share, USD->US). A bare ticker with
**neither** a declared market **nor** a currency hint is still left
unresolved by design ("do not guess a suffix") and falls through to US —
that residual gap, not the whole item, is what's deferred to Ring-1-C /
issue #204; `_TICKER_SYMBOL_OVERRIDE` in `_yfinance.py` remains a single
hardcoded entry (`PSH`) for the bare-ticker-with-no-hint-at-all case.

**PR #310 does not retroactively fix a row already written before it
existed** (issue #351): the actual production `PSH` holding predated PR
#310 and was found stuck at `ticker='PSH'`, `market='US'`,
`capture_supported=True` — permanently, since re-editing/re-confirming it
does not help either: `_confirmed_market()` treats a market already in
`VALID_HOLDING_MARKETS` (`"US"` included) as already-confirmed and never
re-derives from currency. Every current write path was confirmed to
already route through `_apply_write_defaults` (no new holding can land in
this state today), so the gap is pre-existing data only. A general
backfill script (same shape as `backfill_capture_supported.py`'s
`market="Other"` sweep, widened to bare-ticker + non-USD-currency +
already-a-supported-market rows) was designed and rejected by the product
owner as disproportionate blast radius for one known-bad row; PSH's
`market`/`ticker` were corrected directly in production instead (verified
before and after via a read-only ORM query through the live container),
using the same `apply_confirmed_exchange_suffix`/`resolve_holding_market`
sequence rather than hardcoded values. No script added — if a second
row in this state ever surfaces, revisit whether a script is now
warranted rather than repeating a one-off manual fix.

Out of scope: commodity exchanges; any market beyond the seven scheduled
buckets; FX (GBP/EUR/JPY/KRW pairs already covered by #204).

### Price-fetch resilience: typed errors, telemetry, Finnhub + Massive.com fallbacks (issue #56)

Before this issue, `_yfinance.py`'s `_raw_download`/`_download_batch`/
`fetch_ohlcv_range`/`fetch_spot` collapsed every failure into a bare
`except Exception: logger.exception(...)` — a 429, a dropped connection,
and "this ticker genuinely has no data" were indistinguishable to callers,
and yfinance had no fallback source at all. Four pieces, frozen in design
before implementation (Obsidian `Hermes/Portfonia/Docs/Ring 1-Price Info
Outlet.md`; GitHub issue #56 comments carry the same content):

**Typed error taxonomy** (`app/services/price_errors.py`):
`PriceFetchErrorCode` (`rate_limit`/`connection`/`no_data`) +
`classify_http_status`/`classify_exception`, modeled on
`llm_errors.py`'s `LLMErrorCode`/`ErrorPolicy` split (issue #55):
classification owns *what kind* of failure occurred, callers keep owning
retry *policy*. `NO_DATA` is never raised as an exception — it's assigned
directly by a caller that got a successful-but-empty response. This issue
does **not** centralize `price_fetcher.py`'s existing total-failure/
partial-failure retry loops onto this taxonomy — those keep their own
counts and timing, untouched.

**Provider telemetry**: a structured `logger.info("price_fetch
source=... ticker_count=... latency_ms=... [error_type=...]")` at every
fetch call site (`_yfinance._raw_download`/`fetch_ohlcv_range`/
`fetch_spot`, and the Finnhub/Massive call sites below) — log-shape only,
no new table or dashboard. The format string is duplicated per module
(`_log_fetch_telemetry` in `_yfinance.py`, `_log_telemetry` in
`_finnhub.py`/`_massive.py`) rather than factored into one shared helper —
deliberate, matching the "no fetcher interface abstraction" decision below.

**yfinance log-noise suppression**: `_yfinance._quiet_yfinance_logs()`, a
context manager that demotes the `yfinance` logger to `CRITICAL` for the
duration of a `yf.download()`/`.history()` call and restores the prior
level on exit (including on exception) — kills a known false "possibly
delisted; no price data found" ERROR on transient misses. Wraps every
yfinance call site in `_yfinance.py`.

**Finnhub US-market spot fallback** (`app/services/_finnhub.py`,
`fetch_quotes(tickers, api_key) -> dict[str, FinnhubQuote]`): last price +
previous close from Finnhub's `/quote` endpoint, one GET per ticker, no
other Finnhub endpoints. Live-verified (2026-09-04) that the free tier
returns `{"error": ...}` for non-US symbols (HK/LSE/Tokyo tested) — US-only
by confirmed capability, not a conservative guess. Wired into
`price_capture.py::capture_prices()`'s **non-close** branch only (a
near-real-time single point fits spot/intraday nodes, not the close node's
finalized daily bar), gated on `market == "US"` and
`Settings.FINNHUB_API_KEY` being set, called only for the ticker subset
`fetch_spot` didn't return. Rows get `source="finnhub"` explicitly.
`FINNHUB_API_KEY` is the same key already in production use by the
unrelated Daily_Intelligence project (shared free-tier 60 req/min
bucket) — a deliberate, accepted cross-project coupling, not something to
give this project its own key for.

**Massive.com (formerly Polygon.io) close-node EOD fallback**
(`app/services/_massive.py`, `fetch_prev_close_ohlcv(tickers, api_key) ->
dict[str, OhlcvPoint]`): one GET per ticker to
`api.massive.com/v2/aggs/ticker/{t}/prev` (new domain — the old
`api.polygon.io` has no committed sunset date; free tier has no batch
form). The free tier's shape is the mirror image of Finnhub's: same-day
data withheld entirely (verified live: `403 NOT_AUTHORIZED`, "Your plan
doesn't include this data timeframe"), T-1-onward EOD aggregates freely
available — a close match for the `close` capture node, which runs
post-close and wants the finalized prior-session bar, never same-day
intraday. Wired into `capture_prices()`'s **close** branch only, gated on
`market == "US"` and `Settings.MASSIVE_API_KEY`, called only for the
ticker subset `fetch_ohlcv_range` didn't return; rows get
`source="massive"` explicitly. Deliberately never wired into
`pre_open`/`open`/`after_close` (structurally cannot serve same-day data —
would just burn quota) or any non-US market (free tier is US-stocks-only
at every paid tier too, per the official pricing page).

**Contract enforced for both fallbacks**: every price/bar routes through
the same `_safe_scaled_price` currency/scale-safety gate yfinance prices
go through, even though both sources are US-only today and the gate is
currently a no-op for them — this is the gate that prevents a repeat of
the issue #204/#311 GBX/pence bug (an unscaled LSE price stored 100x too
high) if either fallback's scope ever widens. Both modules are fail-open
per ticker (network error, an HTTP error, an empty/malformed response) —
never raise, never abort the batch for other tickers.

**Explicitly excluded** (deferred, not forgotten — see the Obsidian doc's
"明确排除" list): a fetcher-interface abstraction layer / ordered
multi-source chain (both real fallbacks here are simple `market ==`
conditionals, not a health-tracked source pool — building an interface
for two condition-gated single-implementations is speculative), per-source
health tracking/circuit breaking, the Guardian News API (unrelated to
price fetching, and never verified working), and
`_missing_close_tickers`/`_merge_daily_ohlc`-style precise-merge retry
refinement (a behavioral change to the existing retry loops, deliberately
kept separate from this observability-plus-narrow-fallback change).

### Fund NAV realtime path: Sina Finance fallback (issue #20)

`fund_nav_fetcher.py`'s realtime path (`_fetch_nav` → `update_fund_navs`, keeps
`holding.market_price` current) reads Tiantian Fund's `fundgz.1234567.com.cn`
JSONP endpoint. As of 2026-08-10, direct `curl` from the OCI production host
confirmed this endpoint returns Eastmoney's app-layer block page (HTTP 200,
HTML "页面未找到") for every fund code — not a network-reachability gap, an
actual block, and the historical path (`fetch_nav_history`/lsjz, used by
`capture_fund_navs` for `price_snapshots`) is unaffected and confirmed
reachable from the same host. `_fetch_nav` now falls back to Sina Finance
(`hq.sinajs.cn/list=f_{code}`, GBK-encoded) when fundgz fails, via a new
`_sina_fund_nav` helper (two-attempt retry, increasing timeout) ported from
the sibling `portfolio-agent` project's `collector_v2.py::_sina_fund_nav`,
which hit and solved this same block on 2026-07-30 and cross-validated Sina's
numbers against Tencent's `qt.gtimg.cn/q=jj{code}` as a second source.

- **Scope of #20**: only the realtime path. Historical lsjz later gained a
  bounded Sina latest-NAV fallback after primary retry (issue #389); that is
  a separate capture-path change and does not alter this realtime helper.
- **Verification**: production `curl` (two fund codes, two Eastmoney block
  hits, one Sina success matching the expected `name,nav,nav,cum_nav,date,...`
  shape) before writing any code; TDD red→green in the worktree afterward.
  PR #134 review (blacktomb42, Approve, 0 bugs / 2 suggestions / 1 nit) added
  3 more red→green tests covering the fixes: fundgz's per-fund block-page log
  downgraded ERROR→WARNING (only the terminal both-sources-fail case logs
  ERROR now), Sina retry scoped to `httpx.HTTPError` only (a parsed-but-bad
  200 returns immediately, no wasted second round-trip), and the Sina quote
  regex anchored on `hq_str_f_{fund_code}=` instead of "any first quoted
  string". 10 tests total in `test_fund_nav_fetcher.py`, full backend suite
  green (499 passed).
- **Test-infra gotcha hit while adding the log-level tests**: see "Tests"
  section below (`caplog` + alembic `fileConfig`).
- **Separate finding, later extracted to issue #389**: the original
  scheduler/restart question remains unconfirmed. Recovery work (swallowed
  empty results, bounded Sina/Tencent fallback) lives in #389; closing #135
  is administrative consolidation, not a root-cause claim.

- **Historical note (issue #135, 2026-08-13)**:
  while investigating, 3 production holdings (fund_codes
  019547/110011/008142, `pricing_mode=auto`) were found with 0
  `price_snapshots` rows despite `lsjz` being reachable and
  `capture_fund_navs` working correctly when invoked manually in production
  (70 rows written on manual run) — the scheduled `capture-fund-navs-daily`
  beat task (`0 20 * * mon-fri`) had not populated them across at least 2
  scheduled windows. Root cause not established (celery-beat/worker had been
  recreated ~1h before diagnosis by an unrelated deploy, wiping the logs that
  would show why). As of this note (2026-08-13, ~19:35 CST) the 20:00 CST
  run that would be the next real test hadn't happened yet — check issue
  #135 for the outcome rather than assuming either way.


### Fund NAV staleness observability (issue #298, PR #303)

`capture_fund_navs` now emits per-fund signals the aggregate `written=N` INFO
log cannot express — the exact gap that blocked root-causing #135 twice (a
mixed run writes rows for every fund but different funds land at different
stale trade_dates, and the logs that would explain why keep getting wiped by
unrelated deploys):

- **Stale latest NAV** (updated by issue #389): freshest NAV older than
  `FUND_NAV_MAX_LAG_SESSIONS` (default 2) completed XSHG sessions behind the
  latest session whose close is `<= as_of_utc` → per-fund WARNING + ops
  alert `ops-fund-nav-stale-{fund_code}-{nav_date}` after bounded primary
  retry and Sina fallback. Closed sessions (weekends/holidays) do not add
  lag; calendar coverage outside XSHG range is `calendar_unknown`, never a
  weekday guess. This is an operational capture/alert threshold, not a
  disclosure deadline.
- **Missing NAV history**: empty or invalid Eastmoney history after retry +
  Sina latest-NAV fallback → per-fund WARNING + ops alert
  `ops-fund-nav-empty-{fund_code}-{frozen_as_of_date}`. A positive aggregate
  write count cannot hide one unresolved fund. Terminal alerts run after
  retry/fallback, not from the integer `capture_fund_navs` wrapper.
- **Durable dedup** (`app/core/alert_dedup.py`, same swappable-backend shape
  as `idle_activity.py`): Resend's 24h Idempotency-Key only collapses
  same-task retries, which is not enough for a 24h-apart weekday beat — the
  Redis record (90-day TTL as a GC safety net; keys embed the state so a
  changed NAV date makes a fresh key) is what stops a stuck NAV date from
  re-alerting daily. The key is recorded only on confirmed delivery
  (`send_ops_alert` returns `bool` — a failed send leaves the state
  un-deduped so the next beat retries it). Fail-open on Redis outage
  (deliberately opposite `rate_limit.py`'s fail-closed convention): losing
  the dedup is better than losing the alert.

Issue #389 keeps the #298 dedup keys and moves the terminal send after
retry/fallback. Confirm-time `backfill_fund_navs_task` uses the same
per-code outcome with initial + one retry at 60s. Cross-ref: issue #135
(historical scheduler question, still unconfirmed) and issue #389 (bounded
fallback + swallowed-empty retry).

### Bounded China NAV/ETF fallback (issue #389)

Daily `capture_fund_navs_task` / A-Share `capture_prices_task(..., "close")`
retry unresolved instruments (including valid empty and partial-batch
failures) for initial + 2 attempts, 300s apart, then:

- Funds: Eastmoney lsjz history → Sina latest settled unit NAV (`DWJZ` /
  field 1, never accumulated NAV). Latest-only recovery is not a 30-day
  history repair.
- Eligible A-Share CNY ETFs: Yahoo adjusted daily bars → Tencent raw daily
  bars, admitted only when a same-chain Yahoo OHLC anchor agrees with
  Tencent raw and Tencent raw/qfq agree across every completed session in
  the interval (`abs(x-y) <= max(1e-6, abs(y)*1e-6)`). No Yahoo anchor,
  dividend/split disagreement, or missing qfq bar is `unsupported_adjustment`
  with no write.

Fallback upserts are insert-or-fill-unusable-close only (atomic PostgreSQL
`ON CONFLICT ... WHERE`); a valid existing close is never overwritten.
Handled data misses raise `CaptureDataMiss` without `_capture_failed`
(no duplicate GitHub auto-issue). Per-date ETF gaps alert
`ops-etf-close-missing-{ticker}-{date}`; a total Yahoo+DB miss (empty
`missing_dates`, no Tencent write without an anchor) still sends one
deduped `ops-etf-close-missing-{ticker}-window-{window_end}` alert.
Confirm-time OHLCV backfill and Beat entries are unchanged. Separate
from #406 (USDCNH) and #407 (csi300).

Issue #692 verifies freshness while XSHG calendar coverage is unavailable.
For funds with an existing latest NAV and exactly CNY holdings, every attempt
checks Sina independently of the final-retry fallback flag: a newer point is
guardedly written, an equal/older point verifies freshness without a write,
and no usable point remains unresolved. Eligible ETFs with observed closes
fetch Tencent raw and qfq in every attempt; their date union defines both
candidate gaps and the admission interval, preserving rejection of asymmetric
raw/qfq dates. Both series empty means freshness is unverified, which may be
a market closure. Unverified targets use the existing bounded retries, then
one WARNING per instrument/CST date (`ops-price-unverified-{key}-{date}`),
without claiming stale or missing data; only the fallback left stored rows
unchanged, since primary capture still writes first. Covered-calendar behavior,
non-CNY NAV handling, no-NAV/no-observed-close handling, and A-Share stocks
are unchanged. No weekday approximation is used.


### Instrument news collection

Issue #620 adds free, shared news collection for auto-priced, capture-supported
stocks across all users. `instrument_universe.py` reuses capture's effective
market rule and deduplicates public instrument identifiers. Funds, ETFs,
manual-priced stocks and unsupported holdings are excluded. Provider requests
contain only public tickers, company names, dates and fixed query words.

`instrument_profiles.py` resolves public names from configured aliases,
Finnhub, yfinance and Eastmoney, refreshing after 30 days. The slot task resolves
profiles once before fetching the RSS pool, so new instruments receive links
from that same pool fetch. The instrument collection run is created before
resolution; collection reuses its resolution errors, including failed lookups.
Latin and CJK alias matching creates idempotent `news_instruments` links without reading private holding names. Issue #635 lets aliases containing CJK characters match adjacent Latin letters or digits; English word boundaries and short-alias case sensitivity are unchanged.

`instrument_news_sources.py` adapts Finnhub, Google News RSS, Yahoo search,
SEC 8-K Atom and Eastmoney announcements over a 48-hour window. Requests use
12-second timeouts, three attempts for transport errors and 429/5xx, and shared
per-host pacing. Google News removes only the exact trailing source-title
suffix. SEC uses Atom's `updated_parsed`, `items-desc` and `accession-number`
fields. URLs and URL kinds remain in the in-memory `CollectedItem` only.

`headline_cleaning.py` applies path, alias, low-value-title and near-duplicate
rules in order. Each instrument job classifies its surviving articles in
batches of at most 100 with `data_collection: deny`; since issue #700 each
batch is screened and then reviewed by two models, each call retried once
(see "Two-stage intel classification" below). Filings bypass classification. Failed or missing
labels remain null; promo and unrelated labels are dropped. RSS pool items
receive only the path and low-value-title rules and are never classified.

Issue #697 removes the earnings-date stale check introduced in #639 and refined
in #653/#657. Free collection and paid search no longer look up earnings dates,
classify recap status or drop headlines based on earnings previews/recaps. The
classifier retains `keep|mention|promo|unrelated` and the existing `duplicate_of`
behavior, and ignores an extra `recap` field in a response. The cached earnings
lookup, its four configuration keys, stale counters/samples and lookup-failure
report line are removed. `lxml` stays installed although no code calls
`get_earnings_dates` any more; #697 does not change requirements or the environment. No stored news or historical run stats are
reprocessed.

Publication-date windows remain the recency boundary: instrument lookback and
report late-ingestion allowance share `LATE_INGEST_WINDOW` (48 hours). Undated
paid-search results are rejected before the window check and reported only as
"Search results with no publication date". A republished article with a new
in-window publication date remains eligible for the other rules and Pass 2.

Issue #630 gathers all instrument sources before applying the rule chain and
stably orders candidates by publication time, oldest first. The existing
Jaccard prefilter reads the complete stored-title comparison window (extended
to 96 hours by #657 below). Collection
classification also detects event versions with no new figure, party or stage
in that same request: `EXISTING` contains up to 100 stored titles, newest
first, preceded by surviving titles from earlier batches, also newest first.
Valid references to those titles or a lower-numbered batch item produce
`duplicate_llm`; duplicates are dropped before storage and counted with up to
three digest samples. Invalid references fall back to normal label parsing.
Since #653, a reference `e<k>` returned for batch item `k` is ignored as the
model echoing the item's own number (observed in production replays). A genuine
duplicate of the k-th stored title by item k is therefore kept, a deliberate
trade against wrongly dropping items. When a ticker has no stored title in the
window and no earlier batch, `EXISTING` and the `duplicate_of` instructions are
omitted: an empty `EXISTING` block made the model return no labels at all,
which stored every item of that ticker unclassified.
Classifier failures still store null labels without retry. Filings retain the
existing rule chain and bypass classification.

The low-value rules additionally drop institutional holding-change notices
and routine price recaps, including causeless percentage moves, competitor
comparisons and pre-market/after-hours quotes. The classifier's `promo`
definition covers holding notices and causeless recaps; moves with a stated
company-specific cause remain eligible. Per-instrument Google News summaries
and summaries from RSS feeds whose URL contains `news.google.com` are null;
other feed summaries are unchanged. News-spike code and thresholds remain
unchanged, so their stored-row counts naturally reflect the ingestion changes.

Paid-search leads use the same path, alias-relevance and low-value-title chain
before selecting the first survivor in provider order, with no near-duplicate check.
Surviving search titles go through the headline classifier; only `keep` and `mention` continue to extraction.
`promo`, `unrelated`, missing labels and classifier failures are dropped, and a
classifier failure drops every survivor from that search without retry or a
replacement search. Invalid cleaning configuration disables search for the run
and records `search_filter: ValueError`; available collected and pool leads
still follow the existing deepening path. The search provider metrics expose rule/classifier drop counts in `search_filtered` and the
classifier charge in `search_classifier_cost_usd`; paid-provider `cost_usd`
does not include the classifier charge.

`intel_slot_task` runs every day at 07:30, 13:00, 16:15 and 21:00 ET, including weekends (`pre_open`, `midday`, `post_close`, `evening`; issue #970 adds `midday` and `evening`, reusing the `post_close` collection time budget).
The unique `(slot, run_date)` key prevents repeated non-failed runs. Triggers
more than five minutes early or 60 minutes late record `stale_trigger` and
perform no collection and send a WARNING batch report. Existing market-node RSS schedules continue unchanged.

Collection uses six workers with independent database sessions. Each worker
stores candidates in URL-hash order, retaining their classifier label mapping,
to avoid crossed-order dedup deadlocks. Insert counts come from the statement
RETURNING result, so concurrent conflicts and pool promotions are not new rows.
Without the future price priority, market rank precedes oldest collection time
and then identifier. Pre-open order is Japan, Korea, HK, A-Share, US, UK, Europe;
midday and post-close order is US, UK, Europe, HK, A-Share, Japan, Korea;
evening order is US, HK, A-Share, Japan, Korea, UK, Europe (#970). Unreached
instruments take precedence only inside their market. After the 1800-second
pre-open or 900-second post-close budget, submission stops and running jobs
finish. One warning and `stats.unreached` list the unsubmitted identifiers by
market; digest coverage repeats those identifiers. Completed jobs commit
before `on_instrument_done(identifier, leads)` runs.

`intel_slot_runs` and `intel_collection_runs` retain slot, coverage, source,
cleaning and classifier evidence. Issue #635 replaces the time-window digest
with one plain-English report per attempt, including stale triggers. It reads
only runs with the same `slot_run_id` and `started_at >= slot_run.started_at`;
failed attempts reuse the slot row, so earlier attempts are excluded. The key
is `intel-report-<slot_run.id>-<int(attempt_start.timestamp())>`. An
`already_run` exit sends nothing. `details.trigger == "manual"` displays
"manual"; other batches display "scheduled". Issue #627 owns manual triggering.

Part 1 reports instrument sources and RSS item/error totals separately. Only
instrument sources reconcile fetched items with rule/classifier drops plus
`kept`, including filings and null labels. Source adapters retain the 48-hour
window; the collector counts unexpected `out_of_window` items internally,
without printing an age-drop line. `duplicate_earlier` means a matching stored
title was linked before the attempt start. Stored titles linked during the
attempt, including its RSS pool, seed the same-batch `previous` list and count
as `duplicate`. Rule-passing candidates still enter that list before
classification. The report merges corresponding rule/AI reasons and quotes
up to three distinct stored samples on an indented `e.g.` line below the
reason's count (issue #670); those original titles may be Chinese.
It prints articles and filings separately, with their combined inserted count.

Part 2 reports selections in words, per-unit/provider outcomes, paid run/month
spend and cost per kept article (the weekday post-close shared-analysis
counts were removed with that analysis by issue #640). Since issue #670 a
`Picked:` header is followed by one line per picked unit, in selection order,
as `<name> (<pick reason>): <outcome>`; A/B sibling outcomes share the line,
joined by `; `, and a unit with no recorded outcome has no suffix. Blank lines
precede the totals and Part 2 `Problems:`.
The provider-less `nothing usable` outcome is omitted for a unit that kept
articles through another provider.
Issue #814 temporarily hides (commented out in `intel_digest.py`) the
`Headlines fetched` and `Headlines dropped` lists, `Picked`, the macro-ranking
fallback line and the `AI review in deepening` line. The macro pool review
statistics sentence is replaced by `Macro pool review:` and one
`label:<type> - <title>` line per headline labeled in this batch, read from the
RSS run's `stats.macro_labeled` list (the only new stored field; `type` is
`development`, `commentary` or `off_topic`). Part 2 adds `Kept Articles:` with
the titles of this attempt's accepted Tavily and Parallel article rows (one row
per `(url_key, provider)`, fetched at or after the slot's current `started_at`);
Exa lines are unchanged. `Articles kept` still sums the per-unit/provider
acceptance metrics, so units sharing a lead under the same provider can make the
count and the number of listed titles differ. An A/B provider pair adds to both
the count and the stored rows, so it can repeat a title without changing that
balance. Underlying statistics and costs
are still collected.
Macro display names come from each theme's `name_en`; matching keywords remain
unchanged. Problems are rendered as URL-free plain reasons. Run records expire
after 90 days; news and cascading links expire after 30 days.

Migration `d62000000001` deletes news older than 30 days, converts retained
rows to a closed v1 JSON record, drops title/summary/source/URL columns and
creates the profile/link/run tables. Deleted rows and discarded URLs/sources
cannot be recovered by downgrade; downgrade deletes instrument-origin rows
before restoring title/summary from JSON and empty URL/source columns. Run it
only during separately authorized deployment with a current-day backup, together with issues #621 and #622.
Paid deepening and body extraction are added by #621 below; report intelligence
assembly remains in #622. The hook, in-memory leads, slot details and digest
builder are their extension points.

### Intel cleanup (issue #657)

`INTEL_GOOGLE_NEWS_ENABLED` defaults to `false`. Instrument collection queries
Google News only when it is enabled; disabled queries do not count as missing
company names. The batch report omits Google News when it made no instrument
requests. Finnhub, Yahoo, SEC and Eastmoney keep their existing behavior. The
RSS pool's Reuters feed through Google News remains enabled and unchanged.
No production environment change is required for the new default; setting the
field to `true` and restarting workers restores instrument Google News queries.

Fresh filing/article counts and `new_filing`/`news_spike` lead and headline
filters use `NewsInstrument.created_at >= now`, where `now` is this attempt's
start. Earlier attempts' links no longer count as fresh. Other previous-slot
uses, including macro fetch times and selection date windows, are unchanged.
Historical counts can temporarily make news spikes less frequent.

Every unsuccessful Tavily/Parallel HTTP result carries its status and the first
200 response-body characters after whitespace collapse in the deepening error
line. These lines persist in `intel_slot_runs.details.deepening.errors` and
`deepening_errors`. Request headers and credentials are not added. Results
without an HTTP status keep their existing error lines. The report preserves
invalid-key and quota/rate wording by matching only the status text before
` HTTP `, so those tokens inside a response excerpt cannot change the category.
Other HTTP failures render as `request failed (HTTP <status>)`.

Issue #697 removes #657's earnings-preview patterns and all earnings-date
checking rather than narrowing the patterns. The SKHY earnings-loom headline
and Amkor reporting-date announcement remain eligible when the other checks
and classifier keep them. No yfinance earnings lookup is made by collection
or paid search. Google News remains disabled by default.

The Jaccard duplicate comparison reads stored titles back through
`LATE_INGEST_WINDOW + near_duplicate_hours` (96 hours with current settings).
Titles linked before this attempt seed `duplicate_earlier`; current-attempt
links seed `duplicate`. The classifier's stored `EXISTING` context remains
limited to `near_duplicate_hours` (48 hours), with the existing 100-title cap.

Seven additional low-value patterns reject stock-price/quote pages, latest-news
index titles, `.US)$` social snippets, class-action notices/deadline alerts,
leading investor alerts and leading Form 4 headlines. The `stock price today`
pattern requires optional whitespace followed by the title end or a `|`, comma,
colon or hyphen separator. Ordinary
class-action news and company-specific price moves remain eligible, including
"Nvidia stock price today hits a record after the chip export approval". There is
no migration, new dependency, stored-headline rewrite, report-generation change or paid-budget
change in #657.

### Related-company links, earlier-batch movers and the weekly name check (issue #681)

**Direct-lead ordering.** `intel_leads.select_leads` ranks instrument leads by
classifier label first (`keep`, then unlabelled pool links and classifier
failures, then `mention`), then non-Yahoo, then newest. Macro ordering was
unchanged in #681; #688 adds the separate macro ranking described below.

**Earlier-batch headlines.** A price-signal unit (`mover`, or a quiet unit whose
reason starts with `near_`) with no direct lead and no current headline uses
`stored_headlines`: direct `keep` article links for the instrument created
before this attempt, published inside the unit window, whose news row has no
accepted `IntelArticle`, and whose title still matches the aliases. At most
`caps.headlines_per_unit` titles go to the existing headline search, under the
existing search cap; only the stored title and publication time are used.
`new_filing`, `news_spike` and macro units stay fresh-only. The lead returned by
a headline search carries the searched headline's `news_id`, so the accepted
`IntelArticle` records it and the same stored title is not searched again
(PR #682 review).

**Aliases.** `entity_aliases` gained subsidiary, product and short names
(Starlink, Waymo, AWS, Taiwan Semi, Snapdragon, WeChat, Tuopu, TFC Optical,
Ganfeng, ...). New keys put the canonical name first; cached profiles
re-resolve on the next slot because their alias prefix changed. Company-name
cleaning strips `Co.,Ltd` without a space after the comma.

**Relationship table.** `config/instrument_relations.yml`
(`instrument_relations.load_relations`, validated each slot; at most 8 entries
per holding; relation `supplier|customer|competitor|input`; only an explicit `[]`
means reviewed, a missing key means not reviewed). Schema violations raise
`ValueError`: the document and `relations` must be mappings, identifiers must
be nonblank strings, and values must be lists (including `[]`; an empty value,
`false`, or `{}` is invalid), in addition to the entry and count checks (#683). During collection, a non-filing
item that fails the holding's alias rule but names a related entity (title or
summary) goes through the remaining rules (low-value, near-duplicate against
direct and stored related titles), then `headline_cleaning.classify_related`:
one request per `INTEL_CLASSIFIER_BATCH` items, keep/drop plus the entity,
`data_collection: deny`, no retry. Failed or unlabelled items are dropped.
Near-duplicates among candidates are resolved only after classification
(oldest kept title wins, `related_duplicate`), so a dropped title never blocks
its rewording. Kept items, newest first, are capped at `related_per_instrument`
(3, in `intel_cleaning.yml`). All classifier calls finish before the first
write, and the instrument's direct and related headlines are then written in
one URL-hash order: parallel collection workers sharing headlines (TSMC is a
holding and a related entity of several holdings) take row locks in the same
order and cannot deadlock (a real two-worker test covers this). Related items
are stored with `news_instruments.relation` and
`related_to` set (migration `d68100000001`; both NULL means a direct link;
downgrade deletes related links). Related items never seed the direct chain's
duplicate checks or EXISTING context, never reach paid leads, and are excluded from fresh/filing signals, news-spike
counts, `stored_headlines` and the agent pull API. An invalid relation file
records `relations: <Exception>` and collection proceeds with direct
headlines only.

**Report.** `window_data.load_related_news_by_identifier` reads related links
with the same window and surfaced filters. `report_generator._append_related`
appends up to 2 related items after a holding's up to 6 direct items; a holding
with only related items is eligible under the existing ordering and 6-holding
cap. Related items render as `[related company: TSMC (competitor)] <title>`
under a header line telling Pass 2 they are about that company, are marked
surfaced, and are excluded from the section-3 proportionality evidence.

**Batch report.** Part 1 adds `Related-company headlines: N checked by AI, M
kept (...)`; related rule drops count under the existing reason lines.

**Weekly name and relation check.** In the Sunday `pre_open` batch
(`intel_name_check.weekly_due`), collection also returns the alias-gate drops
that matched no relation. `run_weekly_check` classifies them per instrument
(named / indirect / generic / promo / unrelated) and reports names missing from
the aliases (count >= 1) and related entities missing from the table
(count >= 2), and asks for suggested aliases and relations for every universe
instrument without a relation key. Results are stored in
`intel_slot_runs.details.weekly_check` and rendered as Part 3 of that batch's
report with ready-to-paste YAML. Suggested YAML is serialized with PyYAML,
preserving name/alias strings, Unicode and ordering when parsed (#683).
Nothing is written to configuration;
suggestions are applied by an owner-requested PR. A failure appears in Part 3's
Problems line and does not change the batch status.

### Macro ranking, event deduplication and anchor material (issue #688)

**Scheduled ranking.** Issue #690 supplies stored pool labels and development-only
weekday theme counts (see below). Before selecting links for a macro unit,
`DeepenRun.run_wave` reuses valid stored labels and sends only its remaining
unlabeled candidate titles and summaries (URL-free) through
`headline_cleaning.classify_macro`, once on the configured
`INTEL_CLASSIFIER_MODEL`, with low reasoning, `data_collection: deny`, attribution
headers and no retry. This is shared batch work, never a per-user/report call.
`macro_label` validates the shared metadata shape: `type` is
`development|commentary|off_topic`, `importance` is an integer 1-3, and `event` is
a nonempty short slug. `label_call` retains the classification request identity
when supplied by #690. There is no migration.

Valid developments rank by importance descending, then publication time
descending; unlabeled candidates follow by recency. Commentary and off-topic
items do not consume extraction slots. Missing/invalid labels leave individual
candidates unlabeled. Partial responses count only the unlabeled remainder of
the in-deepening call in `macro_rank_partial`; a call error or zero valid labels
leaves that remainder in recency order and increments `macro_rank_failed`.
Stored labels still apply, and fully labeled units make zero classifier calls.
Both counters appear in
Part 2 of the batch email and stay outside the error list that changes batch
status. `macro_classifier_cost_usd` records classifier spend separately from
Tavily/Parallel usage; existing provider run/month limits and caps remain.
Instrument lead selection is unchanged.

**Event identity and writes.** Within one classifier call, only one lead per
`event` survives. With #690, equal `event` and `label_call` identify that call's
event; different calls use URL key or near-duplicate title instead. Slugs are
not compared across calls. Across units in a batch,
identity is the same `url_key` or a near-duplicate title under the existing
`headline_cleaning.tokens` Jaccard threshold. The first unit in processing order
owns extraction; a later duplicate adds its theme to the first article's
`intel_article_links`, whether extraction is pending or already finished. The
existing distinct-domain rule and `macro_links_per_theme` cap still apply to
new extraction leads. A URL already selected in this batch is returned
separately for linking and does not consume the later theme's extraction cap,
including reused candidates encountered after that cap fills (G2 review fix).
Before choosing new extraction leads, reused URLs claim their `(event, label_call)`
pairs; a sibling with the same pair is skipped in either ranking order, even
when its title is dissimilar (G3 review fix). Across calls, identity uses
`url_key` or near-duplicate title, not the event slug. Within a unit,
`select_leads` drops URL-key or near-duplicate-title duplicates before they
consume `macro_links_per_theme`.
A unit with only reused leads records `linked_existing`; the batch email says
it reused an article already extracted this batch, rather than claiming no news.
Accepted articles store `type`, `importance`, `event` and the supplied
`label_call` directly in their URL-free `record` JSON alongside the existing
article fields. Unlabeled/fallback
articles omit these fields.

**Report reader and Pass 2.** `_load_report_articles` collects accepted macro
bodies across all hit themes in the report window, orders ranked rows by
importance descending then `fetched_at` descending, and places legacy/unlabeled
rows afterward by fetch time. It retains at most six macro bodies globally,
with no two-per-theme cap, deduplicating by URL key or the same title Jaccard
rule, including pre-deploy rows. It never compares event slugs across classifier
calls and performs no classification or other new LLM call.
For example, trade-deficit data (importance 3) precedes a Navy contract
(importance 1) and legacy Carmignac commentary; two near-duplicate oil titles
consume one body slot even when their stored slugs differ.

Section 2 keeps its overview, one deep anchor and 0-2 updates. Its anchor
instruction prefers developments (data, policy, official actions and market
events); a single source's opinion or a firm's outlook can support or counter
that anchor, and can itself be the anchor only when no development is available.
Compliance scans, layer-3 boundaries and continuity storage are unchanged.

### Slot pool macro classification and development counts (issue #690)

**Slot-only labels.** After path/title cleaning, storage and holding alias linking,
`news_capture.capture_news` classifies macro-theme matches only when
`slot_run_id` is supplied. It detects all matching kept headlines, groups each
unlabeled headline under its first matching theme in detector order, and sends
chunks of at most 30 through the existing classifier configuration. Every call
gets a fresh 12-character UUID hex `label_call`. The prompt's first line is
macro-theme agnostic; its Layer-3 sentence and JSON schema are unchanged.
Calls retain low reasoning, `data_collection: deny`, `OR_ATTRIBUTION_HEADERS`,
and no retry or fallback model.

Valid `type`/`importance`/`event` labels and `label_call` are added to the existing
`news.record` JSON without replacing other fields. The event is URL-free through
`macro_label`. Already labeled headlines are reused on later fetches, including
pre-deploy rows labeled on their first slot fetch. Missing/invalid labels or a
failed call leave the row unlabeled. Commentary and off-topic rows remain stored
for audit and retain holding links. The 16 per-market `capture-news-*` entries do
not classify and remain `False` in `API_QUIET_BEAT_ENTRIES`; there is no new Beat
entry, Settings field or migration.

**Counts and selection.** `DeepenRun.finish` still builds `fresh` from this slot's
kept fetch and the existing fetched-time boundary. `details.theme_counts` keeps
raw keyword counts and the existing raw history. The new
`details.theme_counts_development` counts development and unlabeled fallback
items in that same `fresh` subset. Weekday ranking and its macro cap use these
counts; zero-count themes are not selected. Weekends retain all existing raw
thresholds/history and additionally require `counts_dev[theme] >= 1`. A previously
stored development that is merely re-fetched does not satisfy this requirement.
Recalibrating weekend thresholds remains a separate owner decision.

**Consumers and evidence.** Macro deepening excludes stored commentary/off-topic
labels, reuses development labels, and classifies only the unlabeled remainder
per unit as described in #688 above. Holding selection never reads macro labels.
For reports, `window_data.macro_news_items` filters only the input to macro
signal detection; the original `news_items` and every holding-news path remain
unchanged. Unlabeled rows behave as before, and reports add no LLM call.

Each RSS collection run stores `stats.macro_classification`: `candidates`,
`labeled`, `calls`, `failed_calls`, `cost_usd`, `development`, `commentary` and
`off_topic`. A call error or zero valid labels increments `failed_calls`; partial
labels leave only the missing items unlabeled. PART 1 of the batch email shows
one line with all these numbers. Pool classification failure does not abort the
run; unlabeled headlines remain available to the fallback paths.

### Headline and body cleaning (issue #687)

Issue #697 removes the #639/#653/#657 earnings-date stale mechanism, including
the earlier proposed earnings-loom preview regex. Name, low-value and duplicate
rules remain. Undated paid-search drops appear on their own "Search results
with no publication date" row; the old-news and earnings-lookup-failure rows
are removed. Macro selection, limits, URL removal and the 2,000-character body
cap are unchanged.

The shared low-value title rules reject `should you buy/sell/hold`, return
projections matching `invested in ... worth`, and `biggest upside` rankings.
Issue #699 additionally rejects StockStory titles matching the case-insensitive
`\bq[1-4] results:\s*benchmarking\b` template as `low_value_rule`.
`ASML Poised for Q3 Upside on Strong EUV Demand, RBC Says` and
`AMD to Report Fiscal Third Quarter 2026 Financial Results` remain eligible
when their aliases match. These rules apply to direct collection,
related-company links, the macro RSS pool and paid-search headlines.
The related-entity classifier also drops stock opinion/thesis pieces, return
projections and headlines whose only fact is the related entity's share-price
performance. Its keep definition and JSON schema are unchanged; macro
classification is unchanged.

English paragraph detection additionally requires at most
`body_cleaning.max_words_per_sentence` (80) words per sentence terminator.
Terminators match `[.!?]["\u201d\u2019)]?(?=\s|$)`, including one closing
quote or parenthesis; the divisor is at least one. The existing minimum word
count and punctuation check still apply. CJK detection is unchanged. This
removes a leading country selector even when its line ends with a punctuated
form sentence, while keeping article paragraphs before the 2,000-character
cap. A selector without remaining prose is rejected as `empty`.

After a successful extraction passes `body_verdict`, identifier units match
only the cleaned body against the existing public aliases (identifier fallback
when no profile exists). The lead title cannot rescue a body extracted from
another story. No match produces the per-unit `off_topic` rejection; macro
units bypass this check. It adds no link for that unit and does not increment
accepted counts or the provider's accepted URL set. Existing per-provider and
per-unit rejected counts include `off_topic`, so the batch email needs no new
section.

An off-topic upsert inserts a rejected row with no record, or updates an
existing non-accepted row. It never changes an accepted row or another unit's
links. A later on-topic unit may accept the same URL and create its own link,
regardless of processing order. Rejected rows remain eligible for later
extraction under the existing accepted-only skip rule. There is no migration,
stored-row reprocessing, report-path call, relation-table change or frontend
change. Merge and deployment require separate owner approval.

### Two-stage intel classification and LLM JSON parsing (issue #700)

Every intel classifier in `headline_cleaning.py` runs two models in sequence:
`INTEL_SCREEN_MODEL` (default `anthropic/claude-haiku-5.5`) over all items, then
`INTEL_CLASSIFIER_MODEL` (`openai/gpt-6-luna`) over the screen's survivors,
re-indexed `0..m-1` with the same prompt and `EXISTING` block. Prompts,
`reasoning.effort: low`, `response_format`, `max_tokens`, `data_collection: deny`,
batch size and the 100-title `EXISTING` cap are unchanged; per call the input
stays around 5–15K tokens, below the 100K-token level where Haiku pricing rises.
The stricter verdict wins:

- `classify_headlines` (instrument collection and paid-search results): an item
  is dropped when either stage labels it `promo`, `unrelated` or duplicate; it
  is `keep` only when both stages say `keep`, otherwise `mention`. When a stage
  that answered omitted the item, the other stage's `keep` becomes `mention`;
  only a whole failed stage leaves the other stage's label as is.
- `classify_related`: stage 2 reviews items stage 1 did not `drop`; an item is
  kept only when both keep it, with stage 2's entity. An item that a stage which
  answered left unlabelled is not kept (the #681 rule); only a whole failed stage
  is skipped.
- `classify_macro`: stage 2 reviews items stage 1 did not mark `off_topic`. The
  type is the stricter of the two (`off_topic` > `commentary` > `development`),
  importance the lower, and the event slug stage 2's. A screen-only label keeps
  its slug prefixed `s1-` when stage 2 answered for the call (slugs compare only
  within one call), unprefixed when stage 2 failed.

`openrouter_json` makes at most two attempts per call; classifier stages pass
`required="labels"`, so a response without a `labels` list fails the attempt and
is retried. The weekly name check (`intel_name_check.py`) also calls
`openrouter_json` without `required`: it gains the retry and the parser below but
keeps its own response shapes. A stage that still fails
contributes nothing and the other stage decides (fail-open); the returned error
ends with `(fail-open)`. When both fail, behaviour is as before: collection
stores headlines with null labels, deepening drops search results
(`classifier_failed`), related headlines are dropped as not reviewed, macro
items stay unlabelled. The cost of failed but billed attempts is carried on the
exception and counted. Callers pass a `stats` dict that receives
`screen_cost_usd`, `review_cost_usd`, `retries`, `screen_failed` and
`review_failed`; collection keeps them in the run's `classifier` and
`macro_classification` stats, deepening in `details.deepening.classifier_stages`
(per-call dicts merged under the worker lock). Macro labelling in the slot pool
and in deepening applies labels whenever any were returned and records the
error. Any `classifier:` error raises the batch email to WARNING; a fail-open
error renders as "AI review stage failed, other stage applied". Per email
section, the collection AI review line shows screen and review cost, retries and
failed stages. The macro pool review line (label/title pairs) and the PART 2 line
"AI review in deepening (paid search and macro ranking)" no longer show them: the
latter is temporarily hidden (issue #814), though `macro_classification` and
`classifier_stages` still record the values. A run with a classifier error is
`partial`, which reports still read.

All model JSON is parsed by `app/services/llm_json.py`, a port of the Homepage
`llm_json_utils.py`: the longest balanced JSON value is extracted (fences and
prose ignored), and a strict-parse failure goes through `json-repair`
(`json-repair==0.63.5`) before raising. The port keeps the upstream logic and
tests; it differs only in type annotations and a module-level `repair_json`
import, which the upstream tests already assume. Measured on 2026-10-07: about
one Haiku call in six wrapped valid JSON in a Markdown fence.

### Exa news search (issue #812)

Every weekday and weekend `pre_open` / `post_close` slot runs shared Exa
Search after the mover wave and before the macro/quiet wave. The two fixed
queries (`sector`, then `hotspot_macro`) request 20 news results each, from
the configured full-text outlet list, over the preceding 24 hours, with up
to 4,000 characters requested per result. Queries contain no holdings or
user data. `config/intel_deepen.yml` reloads the queries, domains and limits
per slot; `excluded_domains` does not apply to Exa. No retries or Beat entry
are added. Missing `EXA_API_KEY` skips both queries without an error.

The three new English-named themes are Semiconductors, AI infrastructure
and capex, and Magnificent 7. TSMC moves from US-China relations to
Semiconductors; AI capex, AI infrastructure and AI chip move from Technology
regulation to AI infrastructure and capex. Bare chip, chip stocks and bare
capex are excluded. Weekdays retain three general macro slots and add up
to three sector slots, one per configured sector theme with a positive
development count. Count-descending/name ordering is unchanged. Weekend
selection retains the existing two-theme cap and count/development gates.
No historical counts are backfilled.

Exa dates at exactly midnight UTC are treated as dates at midnight ET.
Undated hits are rejected and stored; recently accepted URLs (seven days)
and duplicate URLs/titles are counted without writes. Other bodies pass the
existing cleaning, 300-character minimum, boilerplate and paywall checks.
Each query's surviving titles and first 500 body characters use the existing
macro classifier. Commentary and off-topic items are rejected; development
and unlabelled fallback items are accepted. Classifier errors make the batch
WARNING and retain existing model and data-handling rules.

Articles store only URL keys and URL-free records, with provider `exa` and
no `news` row. Accepted articles receive `exa` links for title-matched
instrument aliases and title/summary-matched themes. Articles with neither
receive `theme="other"` for the Jade Agent API only. Reports never select
this group; report limits are unchanged. Accepted Exa leads enter the same
slot's macro deduplication, so later eligible RSS macro leads reuse the
article and add their theme without extraction. RSS excluded-domain filters
still precede reuse: an excluded RSS lead adds no theme link. Existing Exa
links remain. Article retention remains 30 days.

`EXA_MONTHLY_USD_LIMIT` defaults to $5.00; monthly/run spend uses recorded
`costDollars.total`. Each 20-result query reserves $0.017, with the monthly
limit also acting as the run cap. Existing warning (80%), limit and provider
disable alerts apply. Tavily/Parallel assignment remains separate. One
migration widens article/usage provider and link-role checks for `exa`;
downgrade restores old checks and fails while Exa rows remain.

PART 2 of the batch email shows per-query results, kept/rejected/seen/duplicate
counts, actual cost, holding/theme/other link counts and Exa monthly spend.
Missing configuration and budget skips are explicit, and Exa errors use the
existing problem lines. The optional key must be set in production `.env`
before deployment; deployment and real-provider validation require separate
owner authorization. Expected spend is approximately $0.068 per day.

### Intel deepening and paid usage

Issue #697 removes #639/#653/#657's earnings-date stale steps from paid search
and free collection. There is no shared earnings cache, `recap_is_stale` hook,
`stale` label handling or stale-title sample collection. Dated results retain
the existing publication window and remaining rule/classifier checks; undated
results are counted per provider under `search_filtered.undated` and excluded.
The digest sums only these paid-search counts on "Search results with no
publication date". The classifier's batch-date parameter and prompt line are
also removed: `git log -S` traces both solely to #639's stale judgment.

Issue #621 extends the daily intelligence slots with rule-based paid deepening.
`config/intel_deepen.yml` is validated and loaded afresh for each slot. The
single-day threshold is fixed at 5%, independently of per-user asset-class
thresholds. Other mover thresholds are 15% over three captured sessions and
20% over five. Near candidates use 8%/9%, followed by fresh filings and news
spikes against the last ten same-slot counts. Counts include zero only when
the instrument was in that run's recorded universe. Issue #670: weekend slots
read captured closes and select movers and near candidates with the weekday
rules, so news arriving on Saturday/Sunday about the last sessions' moves is
deepened from that run's own links (Monday's run sees those headlines as
already collected). A d1-only window starts at the earlier of the slot
formula date and the latest captured close, so Sunday `post_close` and Monday
`pre_open` include links published on Friday. The weekend collection priority
list uses the weekend quiet cap. Weekend quiet caps, run credit caps, news-spike history and
macro rules are unchanged. Weekend macro selection requires at least ten fresh items
and, with sufficient history, twice the weekend median.

`instrument_news_capture.collect_slot_news` accepts mover/near priority order;
the remaining instruments retain market, oldest collection and identifier
ordering. Committed instrument jobs hand their in-memory leads to `DeepenRun`.
Once all selected movers finish, wave one runs while other collection jobs
continue. Wave two contains quiet instruments and macro themes. Four paid
workers use independent sessions. Pool headlines are rematched in memory with
the public alias matcher; only link timestamps and headline hashes are read
to identify fresh associations. URLs are never reconstructed from storage.

Leads require a matching title alias, the unit's date window, distinct landing
domains and an accepted-body hash not seen in the last seven days. Non-Yahoo
leads come first. Finnhub links resolve with a streamed GET closed after the
headers; Google News and configured paywall domains are excluded. Filing
links are not extracted. Issue #635 removes both generic instrument searches. Without a direct lead,
`select_headlines` chooses current eligible Google News articles, ordered by
`keep`, then `mention`, then null labels, newest first within each label.
`caps.headlines_per_unit` is 2. Date, title-alias and fresh-association filters
match direct lead selection. Search uses the original stripped headline only,
from its ET date minus one day through the lesser of its date plus one day and
the run date. Results before the start date, recently accepted URLs and URLs
already selected for this unit are excluded; the existing rule/classifier
chain then selects the first survivor in provider order. Issue #697 drops undated
search results before the date-window check and counts them per provider as
`search_filtered.undated`. Once a headline yields a surviving lead, `_resolve`
stops searching that unit for the provider; unresolved headlines still advance
to the next headline. Direct links and A/B rotation are unchanged. The shared search
cap and provider fallback remain. Each resolved lead keeps the provider
that found it, and each provider has its own outcome; a lead found by a
provider disabled later in the batch is extracted by the fallback. When no
fallback is available, the stop is recorded on the provider that last
searched. A unit with neither a direct lead nor an
eligible headline records `no_news` and makes no paid call, including movers.
Filings still trigger selection; their links are not extracted. Macro
deepening uses the #688 ranking and event deduplication described above. Extract objectives retain public names, tickers,
themes and title words only. The three strongest movers go to both providers;
remaining units alternate within each wave. Unavailable providers fall back
to the other provider.

REST adapters use Tavily basic news search and query-focused extraction;
Parallel extract requests `advanced_settings.full_content: true` (issue #670:
a top-level `full_content` is rejected with HTTP 422, which failed every
Parallel extract from #621 until then) and its parser prefers full content.
Search sends `advanced_settings.source_policy.after_date` and nested
`advanced_settings.max_results: 3`, without top-level `max_results`. These
#635 payloads follow the vendor facts in the issue's Exploration; no real
paid API probe was authorized for this implementation. Tavily returns
query-focused chunks in `raw_content` and may report actual credits in
`usage.credits`. Successful (2xx) responses are charged the maximum of the
pre-send estimate and reported credits; even a reported 0 cannot lower extract
usage below `ceil(urls / 5)`. This floor is applied during successful response
parsing only. Non-success responses with ledger rows record 0 units and cost
and add nothing to run or month usage. Read timeouts after sending retain the
pre-send estimate. Parallel dates use `publish_date`. No new dependency is required.

Issue #670 adds the `'Keep me signed in' box` paywall marker (login-form text
on login-teaser pages) and the `Remove ads` boilerplate marker (aggregator
sidebar pages). Issue #697 adds `This headline only article is a sample` and
`This is a paid press release` to the same paywall list; both yield `paywall`.
`body_verdict` is unchanged. Markers are case-insensitive
substrings, so a marker must be page-chrome text that ordinary prose does not
use: `Read Next` and `we store cookies` were rejected in review because they
matched "read next week's ..." and normal cookie footers.

Body cleaning removes Yahoo navigation, reduces Markdown links to link text
and removes HTTP(S) URLs. Issue #630 then cleans residue before the unchanged
2,000-character truncation. Validated `body_cleaning` rules remove navigation,
metadata, signup prompts, photos, timestamps, ticker strips, games and copyright
lines. Section headings and published/updated timestamps apply only to non-prose
lines; trading disclosures are anchored at the start of a line. The standalone
`# Yahoo Finance` heading is removed. Related/most-read blocks are skipped until
prose resumes. A paragraph has at least 12 whitespace-separated words and the
existing English sentence punctuation, or at least 30 CJK characters (U+3400–U+9FFF
or U+F900–U+FAFF) and a full-width period, exclamation mark or question mark
(U+3002, U+FF01 or U+FF1F). The body spans its first through last paragraph,
retaining the last `# ` title before the first paragraph and dropping short
numbered menu entries.
Issue #697 never counts a line starting with `|` as a paragraph, so a news-list
table without prose yields an empty body. Case-insensitive residue rules also
remove caption lines and the Benzinga navigation line starting
`Markets & News Breaking Headlines`, before first/last paragraph selection.
Issue #699 widens the caption pattern to `^_?file\s*[.\-–]\s`, covering
`File -`, `FILE.`, an en dash, and an optional leading underscore. It also
removes lines starting `The above button links to Coinbase`,
`Market News and Data brought to you by Benzinga`, or
`To add Benzinga News as your preferred source`; lines containing
`partially produced with the help of AI tools` or `<h5>`; and standalone
`Ad` / `Read this article` lines. Matching is case-insensitive. Non-paragraph
headings starting `Posted In`, `Connect With Us`, `About Benzinga` or
`Read Next` skip a block until the next paragraph. Prose such as
"Analysts said they will read next week's data closely before revising
estimates for the coming quarter." is preserved. These are configuration-only
changes for new collection and deepening; stored rows are not reprocessed,
and a deployment takes effect at the next slot configuration load.
Issue #708 adds case-insensitive, line-anchored residue rules for Barchart
trial banners starting `Your Free <N>-Day <Plan> trial ends`, standalone
`Share` and `*`, lines starting `Follow us on Google News`, and image credits
ending ` via Shutterstock` (a trailing period prevents a match). These
start/end matches remove the entire line, including lines that qualify as
paragraphs; these phrases occurring only mid-line are preserved. Removing
the banner lets first/last-paragraph
selection trim the navigation menu before the article title. Whole-line
`Close Button`, `facebook`, `twitter`, `flipboard`, `send`, `reddit`, `linkedin`,
`messenger`, `telegram`, `vk`, `bluesky`, `threads` and `whatsapp` are removed
between paragraphs too. City AM's standalone `Submit a story` and
`Tell us your story` (optional final period) are removed; non-paragraph
`Featured` lines start a skipped block through all intervening non-paragraph
lines, including short sentences, until the next paragraph line. Lines
starting `Featured` that qualify as paragraphs are unaffected by the heading
rule. City AM image alt-text
paragraphs are outside this change; there is no host-specific or title rule.
These configuration-only rules apply to new collection and deepening at the
next deployed slot load, without reprocessing stored rows.
No paragraph yields an empty rejection. Domain-only lines, optionally behind
a short source prefix, are dropped; domain-with-path tokens are removed within
prose. Sentence-contained domains without paths, such as company names, stay.
The paywall markers include `available only for our paid subscribers`.
Invalid residue regexes raise `ValueError` during slot configuration loading;
collection continues. The stored error remains `deepening: ValueError`; the
email displays `Paid deepening: unexpected error (ValueError)`.

Search classification requests no duplicate detection. Paid-search titles are
preserved unchanged. No LLM cleans bodies; the 300-character
minimum, 0.35 boilerplate ratio and 1,500-character report display cap stay.
No schema, migration, Settings field or stored-row rewrite is introduced by
issue #630; old content expires through the existing retention policy. The gate rejects empty/short text, paywall notices and excessive
boilerplate. Publisher names inside original prose remain. Accepted rows
contain exactly `v`, `kind`, `title`, `published_at`, `fetched_at`, `body`;
rejected/failed rows contain no body record. `intel_articles` is unique by
normalized MD5-16 `url_key` and processing provider; `intel_article_links`
records instrument or theme ownership. Neither table stores source metadata
or URLs. Accepted bodies expire after 30 days with cascading links; usage
expires after 400 days. Usage retains a nullable slot reference, detached on
the existing 90-day slot sweep.

Provider-sourced instrument names are whitespace-normalized, stripped of
corporate suffixes and trailing punctuation, and rejected when they are a
code-like uppercase token different from the ticker stem. yfinance prefers
`longName` over `shortName`. The existing `entity_aliases` table is the manual
name and alias override source; its first entry supplies `name_en`, while all
entries participate in matching. A profile remains cached for 30 days only
when its stored manual-alias prefix and cleaned provider name are consistent
with the current rules; otherwise the next slot resolves it again.

`PaidUsage` reserves each estimated call charge under a process-wide lock
before sending it, then substitutes the actual charge when recording a
response. A response except 401/403, or a read timeout after sending, produces
one ledger row. Pre-send failures release the reservation. Tavily batches
are bounded to 20 URLs; small units merge up to five per batch. Budget-limited
batches drop lower-priority URLs. Parallel sends one extract per unit.
Invalid keys or quota/rate responses disable that provider for the run.
Alerts use durable dedup: warning/limit once per provider per ET month and
provider error once per status class per ET day. Failed steps still send the
slot digest, with WARNING severity and URL-free error classifications.

Optional Settings overrides (keys stay outside repository files):

| Setting | Default |
|---|---|
| `PARALLEL_API_KEY` | unset |
| `TAVILY_MONTHLY_CREDIT_LIMIT` / `TAVILY_RUN_CREDIT_CAP` | 1000 / 20 credits |
| `PARALLEL_MONTHLY_USD_LIMIT` / `PARALLEL_RUN_USD_CAP` | 5.00 / 0.50 USD |
| `TAVILY_WEEKEND_RUN_CREDIT_CAP` / `PARALLEL_WEEKEND_RUN_USD_CAP` | 8 credits / 0.20 USD |
| `INTEL_PAID_WORKERS` | 4 |
| `PAID_API_WARN_RATIO` | 0.8 |
| `INTEL_AB_MODE` | `ab` (`ab`, `tavily`, `parallel`) |

The existing `TAVILY_API_KEY` remains required. The batch report contains
no raw stats keys, URLs or key values. Apart from quoted stored sample titles,
its text is English. #635 adds no table, column, migration, Settings field or
dependency; its only new configuration keys are `caps.headlines_per_unit` and
macro `name_en`. Tests mock every paid endpoint and use real Postgres,
including migration and concurrency gates.
Migration `d62100000001` adds three tables; downgrade drops those derived
articles and usage. Deploy with #620 and #622 only on separate owner approval.
Issue #622 moves report-side intelligence to read-only cache access. The report
path selects the latest completed weekday `post_close` slot at or before the
effective report date, reads URL-free accepted articles, and never invokes
report-time search.
These changes deploy with #620 and #621; the report-input scrub migration
requires the backup and owner authorization described in the deployment runbook.

### Scheduled report intelligence reads

Issue #622 completes the Ring 2 report path. `generate_report` selects the
latest completed weekday `post_close` slot at or before the effective report
date (`intel_trade_date`) and reads URL-free accepted article bodies whose
slot run started inside the report window, scoped to the user's holding
identifiers and macro themes. Weekend runs are skipped when choosing the trade
date, so a Saturday weekly report resolves to Friday. When no completed weekday
`post_close` run exists on or before the report date, the article read is
skipped. Issue #640 removed the L1/L2/L3 reads this function originally served
and kept the function and this gate unchanged.

The report path performs no Pass 1 query-generation call and no Tavily or
Parallel request. `search_results` stores only title, body, date, index and
article id. Background research renders bodies up to 1,500 characters without
URLs or provider fields. Instrument news merges pool keyword recall with
linked `news_instruments` rows, deduplicates by URL hash and normalized title,
keeps six per holding, and marks all recalled hashes atomically with the
terminal report status.

Issue #639 lists headlines only for held `asset_type=stock` identifiers with
at least one keyword-recalled or instrument-linked headline. Anomalies lead,
ordered by absolute window move; other stocks follow by `max(real weight, watch tier weight)`
(issue #953, with ties keeping holding order).
`MAX_HOLDINGS_WITH_HEADLINES` caps the list at six, with six titles each. ETFs
and funds are excluded even at large weights. Both readers require publication
strictly after `period_start - LATE_INGEST_WINDOW` and at/before `period_end`,
with the existing per-user surfaced exclusion. Article-body selection,
price blocks and macro recall retain their existing selection rules.

Pass 2 must describe data in plain words without naming input sections. When a
holding has no window move in the prompt, it makes no direction claim and does
not mention missing or unavailable data. Ordinary Pass 2 receives no new
technical-position input. The raw and translated bodies are scanned for the
fixed prompt labels; hits are stored in `report_inputs["prompt_label_hits"]`
and logged at WARNING without editing, blocking or retrying the report. The
scheduled fan-out sends at most one WARNING Ops alert after the user loop,
listing report/user ids and labels with `report-labels-<task request id>`.
On-demand and admin generation send at most one alert for their single report;
no hits means no alert.

### Capture layer + incremental reporting (ADR-002)

Full spec in Obsidian: `Hermes/Portfonia/Docs/Incremental Report & Capture Layer Design.md`.

A **capture layer** (global, credit-free — RSS + yfinance; persists `news` +
`price_snapshots`; news retained for 30 days, prices for 1yr) runs at market-session nodes and feeds a **report
layer** (per-user, incremental).

- **Capture nodes** via crontab `nowfun` per market (issue #311): US in ET
  (DST-aware); HK/CN/Japan/Korea fixed-offset; UK `Europe/London` and Europe
  `Europe/Berlin` DST-aware. Nodes: US pre_open/open/close/after_close; every
  other scheduled market open/close only (UK 16:30 London, Europe 17:30
  Berlin, Japan 15:00 Tokyo, Korea 15:30 Seoul, HK 16:00, A-Share 15:00).
  News captured at every node; catch-up logic lives in the task (range fetch
  + idempotent upsert), no watermark table. Walk order is
  `CAPTURE_MARKET_ORDER`. Unresolvable listings are `capture_supported=False`
  and are never fetched.
- **OHLCV upsert + confirm-time backfill (issue #194/#195, PR #197)**:
  `price_snapshots` is global (no `user_id`) — two users holding NVDA share
  one close series. `_upsert` writes in 2000-row chunks (close-node rows
  bind 10 params; PostgreSQL/psycopg cap is 65535 per query). Daily
  `capture_prices_task` stays full-universe, `lookback_days=7`. Confirm-time
  `backfill_ohlcv_task` takes **this user's** auto tickers with <50 close
  bars, passed through `capture_prices(..., tickers=)` — it must not rescan
  `_market_tickers()` as the fetch universe (that is what overflowed when a
  second user's eight new US names widened the system-wide set). The ops
  script `backfill_ohlcv.py` remains the one-shot full-universe seed.
  `create_bug_report` truncates bodies at GitHub's 65536-char limit via
  `truncate_text` in `github_issues.py`; `_capture_failed` also caps
  `str(exc)` (per-market entries sliced before join so one huge SQL dump
  cannot crowd later markets out of the alert).
- **Same 65535-param bug recurred twice more (issues #402/#403, 2026-09-09)**:
  `fx_fetcher.py`'s `_upsert_fx_history` (issue #402, PR #404 — discovered
  live running `backfill_fx_rates.py` in production: ~5y x 14 pairs x 5
  columns = ~87,850 params, crashed before any row committed) and
  `benchmark_prices.py`'s `_upsert` (issue #403, PR #405 — found by
  inspection while fixing #402, not yet a production incident) both built
  the same kind of unbounded single-`INSERT` this entry's `_upsert` fix
  replaced, and neither had picked up the fix. `_upsert_fx_history` now
  chunks at 5000 rows/batch (`_UPSERT_BATCH_SIZE`, 5-column rows =
  25,000 params/batch); `benchmark_prices._upsert` chunks at 2000
  rows/batch (`_UPSERT_CHUNK_SIZE`, matching this entry's original
  margin for its narrower 4-column rows). Both PRs were reviewed/merged
  independently and landed within hours of each other (#404 first, #405
  rebased on top and dropped its own now-redundant `fx_fetcher.py` copy).
  No shared chunked-upsert helper was introduced across the three call
  sites — each considered and rejected one as premature for a fix this
  narrow (see #403's Exploration comment). A fourth bulk-upsert site
  added later without chunking would be this bug recurring a third time.
- **Fund NAV confirm-time capture (issue #196)**: `fund_code` holdings
  (no ticker) are not on the OHLCV path, so they used to wait until the
  next `capture-fund-navs-daily` beat (20:00 CST Mon-Fri) — a new user's
  first report could drop every fund as "missing price data". Same shape
  as the ticker fix: storage and the daily task stay global;
  `confirm_holdings` dispatches `backfill_fund_navs_task.delay(codes)`
  fire-and-forget (confirm stays fast — do not fetch inline, issue #193)
  for **this user's** auto funds with *zero* close snapshots. Threshold is
  not the ticker `< 50 bars` rule: `compute_technical_positions` skips
  no-ticker holdings, so valuation only needs any cached close (including
  one another user already captured). Lookback is 30 days, matching the
  scheduled task, not the ticker path's 420. `capture_fund_navs` takes an
  optional `fund_codes` filter (`None` = full universe) and uniques by
  fund_code before fetch — two holdings of the same fund must not propose
  the same upsert key twice.
- **Report window (issue #611)** = `[max(previous report.period_end, floor), now]`,
  where `floor` is ET midnight of the ET calendar date seven days before the
  batch timestamp (`WINDOW_MAX_DAYS = 7`). With no completed history, start
  at the same floor. The previous end is `max(period_end)` over this user's
  completed reports of the same type (`success`/`skipped`/`needs_review`),
  excluding the row being generated. `user_watermark` requires the batch
  `now`; calendar arithmetic and the timezone database preserve ET midnight
  across DST changes. Normal Saturday Weekly and Mon/Wed/Fri windows keep
  their previous end unchanged. The cap takes priority over gap recovery:
  content from a failed week can be discarded after a longer gap.
  Stored windows on retries and regenerations stay frozen. News/anomalies
  are read from capture stores, never live RSS or last-two-closes.
  When a newly computed start equals the floor, `generate_report` marks
  news published strictly before that start as surfaced for this user before
  loading news; signup uses the same floor. Uncapped windows receive no
  backfill, preserving #30 late-ingest protection. `load_news_window` itself
  uses the shared 48-hour late-ingestion lower bound (#639); see the news
  dedup mechanism.
- **Exchange-session windows and multi-lot anomalies (issue #686)**:
  `market_sessions.py` uses `exchange_calendars`: US/XNYS, HK/XHKG,
  A-Share/XSHG (including fund NAVs), UK/XLON, Europe/XETR, Japan/XTKS,
  Korea/XKRX. Window sessions close in `(period_start, period_end]`;
  the baseline is exactly the last session closing at/before the start.
  Unsupported markets and dates outside loaded calendar coverage are
  unavailable, never approximated with weekdays.
  `exchange_calendars` does not update itself. XSHG's holidays are
  precomputed per year: the pinned 4.13.5 release covers through 2027-12-31,
  while the other mapped calendars normally load through about one year
  ahead. New China holiday coverage requires a package release, a pin bump
  and redeployment each year. An early-January gap can occur even with an
  immediate bump: the SSE announced 2026 holidays on 2025-12-22, and 4.12
  shipped that coverage on 2026-01-08.
  A mapped calendar emits a WARNING and ops alert within 30 days of its
  last session, using `calendar-coverage-{calendar}-{last_session}`. Each
  of the last five UTC dates before that session instead uses a daily key
  with `-{YYYY-MM-DD}` appended; after coverage ends the key ends in
  `-expired`. Each key is logged once per process; only successful sends
  suppress subsequent sends in that process. After a failed send, the same
  key waits 300 seconds on the process's monotonic clock before the next
  evaluation can retry; the WARNING is not repeated.
  Cross-process dedup is Resend's 24-hour idempotency window; occasional
  duplicate reminders after that window are accepted. The evaluated UTC
  date appears only in the WARNING log, keeping alert payloads identical
  for a repeated key. The alert names the
  affected market, coverage end, unavailable price outputs and required
  bump/redeploy action, with a ready-to-paste Claude Code maintenance prompt.
  For XSHG it also explains that the China fund-NAV/ETF lag check and
  Sina/Tencent fallback pause outside coverage, leaving stale primary NAVs
  undetected. Unmapped markets remain silent;
  out-of-coverage behavior remains unavailable. There is no date-dependent
  pytest guard requiring a package release before it exists.
  Global moves are keyed by `(identifier, declared holding market)` and read
  only that market's snapshots. A missing exact baseline means no move;
  an earlier stored close is never substituted. The latest stored window
  session is the move's endpoint. Single-day maxima use adjacent sessions
  with both closes stored; rolling d3/d5 require the consecutive session
  history and the exact comparison close. `prev_close` is the exact prior
  session's stored close or NULL, so gaps do not produce opening-gap figures.
  Trading days count distinct calendar session dates across markets in the
  identifier universe before move computation, including missing captures.
  The displayed price-data cutoff is the latest calendar window session
  with a stored close for an in-scope identifier.
  Intel signals use the latest completed session as of the frozen run time;
  if its close is missing, there is no price signal. d1/d3/d5 use the same
  exact-session comparisons. Search-window starts retain their existing
  d1 weekend/Friday behavior, while d3/d5 use calendar comparison dates.
  Capture timestamps have no role in any of these calculations; ordinary
  price upserts retain the existing last-write-time behavior. No migration
  or data repair is performed, and past reports are not regenerated.
  For each user's identifier, the lowest-position holding decides its
  market (NULL positions last; ties retain iteration order). Standalone
  anomalies keep the lowest-position qualifying row; large-holding price
  blocks use that user's selected market without changing their identifier
  keys, display or aggregated weights. The main holdings loop is not
  reordered, and themed lots retain their existing constituents and weights.
- **Cadence (issues #191/#650, per-user `users.report_cadence`)**:
  `_REPORT_CADENCES` (`app/tasks/__init__.py`) owns cadence, session node and
  cron definitions; `_REPORT_BATCHES` owns Beat dispatch. One
  `report-incremental-weekday` entry fires Mon–Fri at 17:00 ET and serves
  Daily (`daily_close`) every weekday, including NYSE holidays, plus
  Mon/Wed/Fri (`after_close`) only on Monday, Wednesday and Friday. Both
  require at least one holding. `report-incremental-weekly` fires Saturday
  19:00 ET (`weekend_snapshot`) and permits an empty book. The old
  `report-incremental-mwf` entry is removed. One batch at the shared fire
  time prevents separate cadence batches from queueing beyond the stale
  trigger tolerance on a serial worker.
  The task derives due days from cron, including for argument-less calls;
  performs Expired recovery for every due cadence before querying recipients;
  concatenates recipient snapshots in cadence-table order; and shares one
  `batch_now`, moves cache and combined `users_remaining` countdown. Full
  lifecycle checks run after the loop, including for empty recipients, for
  each due cadence. Tuesday never generates or checks Mon/Wed/Fri. Stale
  runs still skip before all checks; a batch with no due cadence ends as ok
  with `no_due_cadence`. Telemetry records the `cadences` list. Weekly's
  19:00 report precedes the 20:30 portfolio snapshot and still reads Friday's
  holdings data. Scheduled intel reads remain read-only. The app timezone is
  `America/New_York`; no market-specific cron wrapper is needed here.
  Full lifecycle and Advanced-plan rules: [Subscription](subscription.md).
  The real-DB weekly fan-out regression freezes the task batch timestamp as
  well as due-day and seeded event dates (#664). Freezing only `today_et()`
  left the report date on the real clock, eventually excluding the fixture
  event as past. The generator clock stays independent; assertions pin the
  persisted report date/cutoff and the calendar contents.
- **Ops cadence changes**: `POST /admin/users/{user_id}/cadence`
  (`app/routers/admin.py`) changes a user's `report_cadence`, same
  auth/audit pattern as every other `/admin/*` endpoint. Validated against
  `UpdateCadenceBody` set `{"daily", "mwf", "weekly"}`. The Ops filter
  `ReportCadenceFilter` and `users`' DB `CheckConstraint`
  (`VALID_REPORT_CADENCES`, `app/models/user.py`) also include `"none"`:
  `{"daily", "mwf", "none", "weekly"}`. These sets are kept in sync by hand,
  not derived from one source, since Pydantic's `Literal` needs compile-time
  members.
- **Per-user report language (issues #308/#582/#583)**: `users.locale` (`NOT NULL`,
  free `Text` before this issue — read only for an informational Pass 2
  prompt hint and email-verification copy, never driving report
  translation) gains a `CheckConstraint` (`VALID_REPORT_LANGUAGES =
  ("en", "zh", "zh-Hant")`, `app/models/user.py`; original migration
  `a2b3c4d5e6f7`, widened by `d58200000001`) and
  becomes the actual per-user `output_lang` driver, same shape as the
  cadence entry above: self-service `PATCH /me/report-language`
  (`app/routers/me.py`, `Depends(current_principal)`, no rate limiting —
  a plain authenticated write with no external side effect) and an Ops
  sibling `POST /admin/users/by-email/report-language`
  (`app/routers/admin.py`, grouped by URL shape next to `DELETE
  /admin/users/by-email` rather than by-id's `.../cadence`, no re-typed-
  email confirmation — that ceremony is reserved for the irreversible
  purge route). Four call sites read it: `reports.py`'s self-service
  generate and regenerate (regenerate's owning user IS the calling
  principal, since regenerate is scoped to the caller's own reports) now
  read the requesting/report-owning user's own value instead of the
  global `Settings.OUTPUT_LANG` default; `report_tasks.py`'s scheduled
  fan-out reads each recipient's own `users.locale` (the whole point of
  this issue for scheduled, not just self-service, reports) off a NEW
  `user_scope.active_users(session, cadence)` — full `User` ORM rows, not
  `active_user_ids`'s bare ids — fetched ONCE up front rather than a
  second per-user `session.get(User, ...)`/`select(...)` call inside the
  loop. That distinction is load-bearing, not stylistic: an interleaved
  second read on the SAME session hung indefinitely, reproducibly, under
  test_weekly_cadence_fanout.py's real-session pattern (`SessionLocal`
  rebound to the test's own `db_session` fixture) — bisected down to the
  actual root cause, which turned out to be unrelated to the extra query
  itself: that test forces the global `Settings.OUTPUT_LANG = "en"`
  specifically to avoid triggering a real (unmocked) translation-pass LLM
  call, while its seeded user's `locale` defaulted to `"zh"` via the
  shared `_user()` test helper — reading the user's own locale (as #308
  correctly does) reintroduced exactly the real network call that
  docstring warned about, which then hangs rather than fails fast. Fixed
  by seeding that test's user with `locale="en"` (matching what the test
  actually wants) instead of relying on the global override, and by
  changing the fan-out to fetch every active user ONCE (`active_users`)
  regardless — good hygiene (avoids an N+1 in the real Celery path too)
  even though it wasn't the actual bug. `admin.py`'s manual-generate endpoint (`POST
  /admin/users/{user_id}/reports/generate`) deliberately keeps reading
  the global default unchanged (decision point 2: its `user_id` param is
  for entitlement/fan-out testing, not "send this user their real
  report", and this repo does not silently change documented ops
  behavior). Signup (`auth.py`) accepts an optional `locale` field,
  forwarded by the frontend's `POST /auth/signup` from the UI locale
  selected at signup time (mapped `en` to `en`, `zh-Hans` to `zh`, and `zh-Hant` to `zh-Hant`);
  absent falls back to the pre-existing hardcoded `"zh"` default
  (defense-in-depth only). Frontend: Profile page's new Report Language
  `<select>` (`frontend/src/locales/index.ts`'s `REPORT_LANGUAGES`, a
  whitelist deliberately separate from the UI-locale `LOCALES` — the two
  answer different questions and must be free to diverge)
  saves immediately on change (no Save button) and calls
  `router.refresh()`, never a hard reload.
  Issue #582 preserves `zh` as Simplified and does not migrate existing
  users. Downgrade normalizes only `zh-Hant` rows to `zh` before restoring
  the two-value CHECK. All three request Literals and the frontend whitelist
  are drift-tested against the model. `locale_for_output_lang("zh-Hant")`
  selects `zh-Hans` source text without widening glossary `supported_locales`.
  The shared `to_traditional()` helper uses cached OpenCC `s2twp` with
  longest-first overrides from `config/zh_hant_terms.yml`; malformed terms
  fail at load. Issue #583 renders reports through the Simplified path:
  `_translate_md` requests "Simplified Chinese" with the `zh-Hans` glossary,
  and `_render_full_md` scans the canonical body and the translated dynamic
  text before converting the assembled report and `pass2_translated` to
  Traditional. Title, section labels, page links and the template footer
  are included in conversion. Generate, quiet-window, on-demand jobs,
  scheduled fan-out and both regenerate modes share this render boundary.
  Keeping the scans before conversion preserves the existing Simplified
  compliance vocabulary and `needs_review` email suppression without new
  patterns or a round-trip conversion. Report email subjects convert the
  glossary title and use a dedicated Traditional unsubscribe copy entry.
  Existing stored reports are unchanged; switching language uses regenerate.
  Other emails/invitations and exports/parser remain scoped to #584/#585;
  copy dictionaries and export dialects that only know `en`/`zh` retain
  their interim fallback behavior. The invitation-letter language
  stays `Literal["en", "zh"]`. The migration runs in production only during
  an independently authorized deployment.
- **Multi-user fan-out (Ring 1 stage A1, issue #128, PR #151; cadence-scoped
  since issue #191)**: `generate_incremental_report` iterates
  `app.services.user_scope.active_user_ids(session, cadence)` — active
  `users` rows on that cadence, gated by holdings only for cadences in
  `HOLDINGS_GATED_CADENCES` (`user_scope.py`, Daily and Mon/Wed/Fri) — instead of the old fixed
  `DEV_USER_ID` single call. Each user's `generate_report` call is isolated
  in its own try/except: one user's failure is ops-alerted and logged, does
  NOT stop or retry the rest of the batch — but if EVERY user in a batch
  fails, the
  task still escalates to the normal 3x/5-minute Celery retry rather than
  reporting a false "completed". `generate_report(user_id=..., moves_cache=...,
  now=...)` — all three optional, `None`/omitted preserves the old
  single-user behavior for any other call site (manual trigger, tests).
- **Anomaly detection is split into a global pass + a per-user pass**
  (issue #128 A1): `window_data.compute_global_moves` computes each
  identifier's window price move exactly ONCE per batch (shared across
  every user who holds it, via a `moves_cache` keyed on the exact
  `(period_start, period_end)` window — `generate_incremental_report`
  stamps one shared `now` for the whole batch so this cache key actually
  collides across users); `window_data.select_user_anomalies` then does the
  per-user threshold judgment (two users can classify the same identifier
  under different `asset_class`, so the same move can clear one user's
  threshold and not another's) + theme merge, in-memory, no DB/LLM calls.
  `detect_window_anomalies(session, start, end, user_id, moves_cache=None)`
  is the thin single-user wrapper — `user_id` is now a required argument;
  the pre-A1 signature queried ALL holdings with no user filter at all,
  which was a real cross-user data leak once more than one user exists.
  Fires on EITHER trigger: `single_day` (one trading day beyond per-class
  per-day threshold — catches a violent session a net move would smooth
  away) or `cumulative` (baseline→latest net move beyond a scaled, capped
  threshold). Flagged holdings carry a session arc (prev close/open-gap/
  intraday range/close/after-hours) for §4.2. Report always says "this
  report period", never "today".
- Portfolio valuation reads the **latest captured close** from
  `price_snapshots`, falling back to `holding.market_price` only for funds
  (no ticker). FX anomalies are not computed (FX stays daily in `fx_rates`).

### Shared analysis removed (issue #640)

The L1 per-instrument briefs (`ticker_intel`), L2 per-macro-event inferences
(`macro_event_intel`), L3 cross-instrument clusters (`cross_name_intel`), the
assembly report path and its shadow comparison, the fan-out budget slicing
(`shared_budget`) and the report-time search leftovers (`report_search.py`,
`search_cache`) were removed in issue #640. Production never enabled
`SHARED_COMPUTE_ENABLED`, and no stored report used assembly (`body_source`
was always `pass2`), yet weekday post-close slots still paid for L1/L2/L3
calls whose output no report read. Migration `d64000000001` drops the four
tables; downgrade recreates them empty.

What stayed:
- `large_weight_identifiers` moved to `app/services/portfolio_weights.py`
  (Pass 2 large-holding window prices and headline order).
- `intel_trade_date` still gates the report's article read (see Scheduled
  report intelligence reads).
- The daily `sweep-stale-shared-intel-cache-daily` Beat entry and
  `cache_tasks.sweep_stale_shared_intel_cache` keep their names and now run
  only `intel_records.sweep_intel` (news, article, collection-run and
  slot-run retention), which the same task already carried.
- `ReportContext.from_jsonb` ignores the removed keys on old `report_inputs`
  rows, so render and analyze regeneration keep working.

The design history of the removed stages is in Git history (issue #128 PRs
#155, #157, #163, #167) and Obsidian `Docs/Ring 1-A design.md`.


### Narrative-layer redesign: Pass 2 material widening for large no-anomaly holdings (Ring 1 quality gate, issue #128, PR #168)

The product owner rejected assembly (L1-recap style) as the primary send
path after a 2026-08-17 side-by-side compare (26-holding book): assembly's
TSM section — 22.5% of the portfolio, +1.22% on the day but below its own
anomaly threshold — had only a moving-average line and "shares an AI capex
mechanism with other holdings"; Pass 2's own section for the same holding
had quarterly revenue, customer names, CEO commentary, and a full
Anthropic-demand -> advanced-node -> TSM transmission chain. Root cause:
Pass 2's depth comes from seeing raw search/news text and being allowed to
use public industry structure (which is what "grounded" material genuinely
supports) — assembly's design deliberately withholds both. Direction set:
**material sharing, not narrative sharing** — every user's report body is
written by their own real Pass 2 call, fed richer material. Assembly and
L1/L2/L3 were later removed entirely (issue #640). Full design rationale and
iteration history: Obsidian
`Hermes/Portfonia/Docs/Ring 1-A Narrative Layer Redesign (Quality Gate Reversal).md`.

- **Large no-anomaly holdings get material too** (`large_weight_identifiers`
  in `portfolio_weights.py` since #640, top-5 by weight ≥5%, identifier
  strings only). Pass 2's own material-gathering in `report_generator.py`
  used to look only at `ctx.price_anomalies`; it now unions
  `anomaly_ids | weight_ids`, so a holding large enough to matter no longer
  needs to cross an anomaly threshold to get recalled news and its window
  price move.
- **`_weighted_identifiers` aggregates by identifier before ranking** — a
  position split across lots (this product preserves upload order, so the
  same ticker can legitimately appear as more than one `Holding` row; VOO is
  the worked example) used to be ranked as separate half-sized rows, letting
  one identifier occupy two `top_k` slots and evict a genuinely distinct 5th
  holding.
- **`NAMING IS NOT ANALYSIS` no longer contradicts `GROUNDED CONNECTIONS
  ONLY`** (`report_prompts.py`, both part of `_SHARED_BODY_RULES`). The
  former told the model to write a causal chain whenever "a holding sits on
  the chain that development would transmit through" — a judgment the model
  itself would make; the latter forbids exactly that ("a plausible-sounding
  mechanism you construct yourself... is not grounding"). Rewritten to
  require the SUPPLIED MATERIAL state the exposure, and to explicitly defer
  to `GROUNDED CONNECTIONS ONLY` by name. (The no-large-holdings rule
  variants PR #168 added for assembly were removed with assembly in #640.)
- **Status**: merged (squash `1a831a9`, PR #168), two independent review
  rounds on the review-fix commits (1 bug / 1 suggestion / 1 nit, then
  0 bugs / 3 suggestions, plus 1 nit from an independent redundant review
  pass — all verified against actual code and fixed with TDD). Deployed to
  production (`systemd-run docker compose up -d --build`, no new migration,
  `/health` verified, 7 containers stable, clean logs).



### §1 unpriced-holding placeholder (issue #295, PR #301)

**Trigger**: a foreign-listed holding can legitimately have no fresh close
across a multi-day window (weekend + local market holiday); before this
change `compute_portfolio`'s price-missing `continue` both excluded the
holding from totals AND erased its §1 row, so the user's own report read as
data loss ("price pending" vs. "gone"). Confirmed against production
(2026-08-31 report: no PSH row in §1).

**Behavior now** (user-visible §1 change):
- Never captured (no price_snapshots row ever): row is kept with
  `[price unavailable]` placeholders in the value/weight cells, excluded
  from all totals. Placeholder renders as 暂无价格 in zh-Hans via
  `report_glossary["[price unavailable]"]` — a unique token on purpose, not
  `"N/A"`, so the glossary can't mis-translate unrelated "n/a" text.
- Multi-day stale (captured close >4 days old, `stale_priced_tickers`):
  value stays in totals and shows, with an inline `[price stale]` marker
  (价格过期).
- `stale_tickers` still drives the ops alert + bug report + §1 footnote
  (wording updated: "shown as unpriced in §1", no longer "excluded from
  report" — the row is visible now).
- Pass 2 holdings list shows `(unvalued)` instead of a fabricated `0.0%`
  for unpriced rows.

**Implementation notes**: `HoldingValue.market_value(_base)` are
`Decimal | None`; aggregates gate on `market_value_base is not None`;
`_compute_concentration` ranks only priced holdings. §1 custodian subtotals
use `or 0` (deliberate exclusion of unpriced rows from subtotal math).

**Status**: PR #301 open, awaiting review/merge.

### Per-pair independent FX rate resolution + fx_rates_as_of (issue #354)

**Trigger**: switching `/portfolio`'s base-currency selector produced
currency-dependent results instead of a full multi-currency book normalized
into the chosen currency — holdings in any currency other than the selected
one, or other than USD/CNY, rendered as `--`. Verified against production:
the same `capture_fx_task` run wrote `USDCNY` at `rate_date=2026-09-04` and
`USDCNH` at `rate_date=2026-09-03` — yfinance's per-cross "latest close"
settlement time is not synchronized across pairs, which is routine, not an
incident.

**Root cause**: `portfolio_calculator._load_fx_rates()` computed one
`max(rate_date)` across **all 14** FX pairs combined, then loaded only rows
matching that single shared date. Any pair not yet on that exact date
vanished entirely from the request's `fx` dict, and `_to_base()` returns
`None` on a missing pair — routing the holding into the existing
issue-#295 "unpriced" placeholder path. Whichever pair advanced to a new
trading day first made every *other* pair disappear until it caught up.
`compute_portfolio()`'s two-layer aggregation architecture (native-currency
first, then per-holding `_to_base()` conversion) was already correct and is
unchanged by this fix — the bug was entirely in which FX snapshot got
loaded, not in how holdings aggregate.

**Fix — pairs resolve independently, mixing is accepted by design, not
forced-aligned**: `_load_fx_rates()` now groups by `FxRate.pair` and takes
each pair's own `max(rate_date) <= today` independently, returning
`(rates: dict[pair, Decimal], pair_dates: dict[pair, date])`. A single
render can therefore legitimately use HKD's 2026-09-03 rate alongside CNY's
2026-09-04 rate — this was an explicit, discussed product decision (not
deferred to implementation): forcing one shared date across pairs is what
caused the bug, and disclosure (see banner below) makes the accepted
mixed-date tradeoff safe without re-introducing the alignment requirement.

**`fx_rates_as_of` replaces the single `fx_date` scalar**:
`PortfolioSnapshot.fx_date: date` is retired outright — once pairs resolve
independently, one scalar can't represent "the" FX date. Replacement is
`fx_rates_as_of: dict[str, date]`, keyed by 3-letter currency code (never
`"USD"`, which needs no rate as the pivot), populated only for currencies
this render actually needed (a holding's native currency, or the selected
`base_currency`). Every consumer of the old scalar moved to the new map:
`GET /portfolio/summary`'s `fx_rates_as_of` field, `report_serializers.py`,
and a new shared `portfolio_calculator.format_fx_rates_as_of()` helper
(`"CCY as of DATE, CCY as of DATE"`, or `"n/a"` when empty) used by
`report_sections.py`'s §1 header / footer disclosure / data-window line,
`report_assembly.py` (removed by issue #640), and `report_prompts.py` —
all of which previously
interpolated a single date string. `report_sections._fx_is_stale()` changed
from a single bool to `list[str]` (stale currencies, sorted) since staleness
is now inherently per-currency; `report_generator.py`'s FX-stale ops alert
names the specific stale currencies instead of assuming CNY/HKD.
`i18n_glossary.yml`'s `data_sources_note` wording changed from "...closes
**as of** $fx_date" to "...closes **($fx_date)**" in both locales — the
substituted value now already contains "as of" per-currency, so the old
wrapping would have doubled the phrase ("as of CNY as of 2026-09-04").

**Frontend**: `PortfolioSummary.fx_rates_as_of: Record<string, string>`
replaces `fx_date: string`. New `FxAsOfBanner` component
(`fx-as-of-banner.tsx`), a sibling of `PriceAsOfBanner` rendered directly
next to it in `portfolio-page-body.tsx` — one line, one `"CCY as of DATE"`
entry per currency sorted alphabetically, joined with `" · "`. Omitted
entirely (renders `null`) when `fx_rates_as_of` is empty (single-currency
book already matching `base_currency`, no conversion happened) — mirrors
`PriceAsOfBanner`'s existing hide-when-inapplicable convention rather than
inventing an "N/A" state. The banner still renders whenever any conversion
happened; mixed dates across currencies remain the accepted normal state,
not an error. Issue #532/PR #547 adds a warning state on this same banner:
`PortfolioSummary.stale_fx_pairs` is a required `string[]` from the backend
48-hour classification, and the client does not recompute it. A displayed
currency present in that list is labelled in text; fresh currencies stay
unlabelled; a stale code absent from `fx_rates_as_of` creates no entry and
does not by itself switch the banner. The warning uses one decorative icon
plus copy that valuation still uses the latest available rate. Totals stay
available. This is disclosure, not the separate FX ops alert below, and it
does not change the performance chart.

**Ops alerts gated on `APP_ENV == "production"` (2026-09-05 follow-up)**:
`_send_fx_alert()` — the single choke point both mechanisms below route
through — skips the real `send_ops_alert()` call entirely (dedup bookkeeping
included) unless `get_settings().APP_ENV == "production"`, the same
field/pattern `db_backup.py` already uses. Trigger: enabling this on a local
dev Postgres sent real alerts to the admin inbox within minutes of manual
testing — no Celery beat runs locally (per this file's "App runtime retired
locally" convention), so a dev DB's `fx_rates` reads as permanently
stale/missing by design, and the old masking bug had hidden this from ever
being checked before. `logger.warning`/`logger.error` at the call sites are
unaffected; only the real send (and its dedup) is skipped outside
production. `test_fx_fetcher.py`'s `production_env` fixture (cache_clear() +
`patch.dict(os.environ, {"APP_ENV": "production"})`, mirroring
`test_db_backup.py`'s existing pattern) opts individual tests into a real
alert firing; `test_no_alert_sent_outside_production` pins the default-off
behavior.

**Ops alerts — two distinct failure modes, not one**:
1. **Per-pair fetch failure** (`fx_fetcher.py`, item 7a): `update_fx_rates()`
   previously only `logger.warning`/`logger.error`'d a fetch miss — nothing
   reached the ops inbox even on a 100%-pairs failure. `_warn_failed_pairs()`
   now alerts on any non-empty `result.failed`, deduped by
   `(sorted-failed-pair-set, today)` via `app/core/alert_dedup.py` (issue
   #298's precedent, not a new suppression mechanism).
2. **Request-time resolvable-rate gap/staleness** (`fx_fetcher.py`, item 7b):
   distinct from #1 because the reproduced bug had **all 14 pairs fetching
   successfully** — a per-fetch-attempt-only alert cannot see a pair whose
   *resolvable* latest rate has stopped advancing while still "succeeding"
   each day, or a pair with zero rows ever. `_check_fx_staleness()` runs once
   per `update_fx_rates()` call (not per request) against the full `_PAIRS`
   set, mirroring `price_capture.py`'s `_warn_if_nav_missing`/
   `_warn_if_nav_stale` pattern exactly (same dedup helper, same
   fail-open-on-Redis-outage stance). "Never resolved" (zero rows) and
   "stale" (resolvable rate lagging today by more than the existing 4-day
   `_FX_STALE_DAYS` tolerance, mirroring `portfolio_calculator.
   _PRICE_STALE_DAYS`/`report_sections._FX_STALE_DAYS`) are reported as
   separate alert subjects — different remediation ("never captured" vs.
   "capture stalled").

**Currency-switcher rebuild + display narrowing (frontend-only, no backend
change)**: `currency-switcher.tsx`'s plain native `<select>` replaced with
the same `MenuDropdown`/`MenuItemButton` (`components/ui/menu.tsx`)
primitives `LocaleSwitcher` uses (issue #350 item 4 precedent), with
flag-icons per currency (CNH → `cn`, same flag as CNY — it is an offshore
quote of the same currency, not a separate jurisdiction; EUR → `eu`, the
flag-icons European Union entry, explicitly not a member state's flag —
both product-owner decisions from this issue's design conversation, not
defaults). `currencies.ts` splits into three lists, each with a different
real effect (documented inline in the file to prevent a future edit
narrowing the wrong one): `BASE_CURRENCIES` (all 15, schema-mirroring,
unchanged — still the option list for the unrelated `/profile` report-
currency setting, issue #350 item 1) stays untouched;
`PORTFOLIO_DISPLAY_CURRENCIES` (7: USD/CNY/CNH/GBP/HKD/TWD/EUR) is exactly
what the switcher's menu lists — MOP and the other 7 `BASE_CURRENCIES`
entries are left off the menu entirely, a switcher-menu-contents decision
only (holdings, `by_currency`, and `fx_rates_as_of` entries in any of those
excluded currencies still render normally everywhere else on the page, this
gates nothing else); `PORTFOLIO_NORMALIZATION_TARGETS` (3: USD/CNY/HKD,
corrected from an initial USD/CNY-only pass after product-owner review —
HKD's own pair, USDHKD, was never in question by this issue's root-cause
fix) is the subset of the 7 that's actually clickable — the other 4 still
appear in the menu with a greyed-out (CSS `grayscale`) flag via a `disabled`
prop added to
`MenuItemButton`/`MenuDropdown`'s underlying `Menu.Item`/`Menu.Trigger`
(both already supported `disabled` in the installed `@base-ui/react`
version; this PR is the first caller to use it), not hidden — shown-but-
disabled was an explicit product-owner clarification during this issue's
implementation, not the default inline-comment interpretation.

**Constraints honored** (per issue #354's design-tradeoffs comment, all
verified unchanged by this fix): `_to_base()`'s aggregation architecture,
`VALID_CURRENCIES`, and `_CURRENCY_TO_FX_PAIR`/`fx_fetcher._PAIRS`'s pair
coverage are all untouched — this was a read-time date-selection fix, not an
aggregation or coverage fix. FX rates are still pulled once daily into
`fx_rates`; no request-path call to the FX source was added.

### Operational event log: durable batch/attempt/stage evidence (issue #446)

**Trigger**: production reports.created_at→email_sent_at spans (12 samples,
80–537s, plus two outliers near 3h/4.6h) motivated a question — what change
would let a growing user batch finish within minutes — that `log_ops_event`
(`app/core/ops_log.py`, stdout-only JSON) cannot answer: it has no durable
sink independent of container lifecycle, no per-stage boundaries, and
overwrites nothing about earlier attempts of the same report. An earlier
"six report_inputs timings, no migration" proposal was superseded during
requirements review (see the issue's Design comment) because it loses
evidence exactly at the hard boundaries — a killed process before the first
report commit, a retry resetting the JSON, and `report.generate.end` already
precedes email in `log_ops_event`'s own timeline.

**Generic writer, independent of `Report`** (`app/core/operational_events.py`
+ `app/models/operational_event.py`, migration `b3c4d5e6f7a8`): one
`operational_events` table, written through its OWN short-lived PostgreSQL
connection (`pool_size=1, max_overflow=0`, 1s connect timeout, 250ms
statement_timeout, 100ms lock_timeout) — never the caller's business
`Session`. `run_id` identifies one task/direct-root invocation; `span_id`/
`parent_span_id` identify a named stage occurrence within it (a
`report.generate` attempt under a batch task's own run is itself a child
span, not a second run — Design §1). `event_kind` is one of `dispatch` /
`start` / `end` / `skipped` / `retry` / `context`. `user_id` is a real FK
(`ON DELETE CASCADE` — personal telemetry cannot outlive the user);
`report_id` is correlation-only, deliberately **not** a FK, so this sink
never waits on an uncommitted business row. `attributes` is a JSONB column
gated by a closed, versioned allowlist (`ALLOWED_ATTRIBUTE_KEYS`) — an
unlisted key is dropped (never its value), never raises.

**Fail-open, sink-disable-on-error** (Contract constraints #2): one write
attempt, no in-process retry; a connection/statement/lock failure logs one
sanitized warning (operation + event_kind + run_id only, never the failing
exception's text) and disables further sink writes for that run only — a
later root run gets a fresh attempt. A sink failure never replaces, masks,
or converts a real business exception; observability code never commits,
rolls back, or touches the caller's `Session`.

**API shape** (`start_run`/`end_run`, `start_attempt`/`end_attempt` — the
seam that decides "child span of an active task run" vs. "direct call
becomes its own root run" — `start_span`/`end_span`, `skip_span`,
`emit_retry`, `emit_dispatch`, `set_report_id`, and the `operation_span`
context-manager convenience): plain functions over a `contextvars.ContextVar`-
held run/span stack, not a class instance — deliberately explicit
start/then/end pairs rather than requiring every call site to restructure
into a `with` block, since most integration points here are single
statements or existing straight-line code, not fresh try/except scaffolding.
A call with no active run is a true no-op (`SpanToken(span_id=None)`) — this
is what keeps a shared helper (e.g. `report_llm._call_llm`, if a future
integration wraps it directly) safe to call whether or not a report attempt
is currently active.

**Report pipeline integration** (`report_tasks.py`, `report_generator.py`):
- `generate_incremental_report` (the scheduled batch task) and
  `generate_report_job` (the on-demand async worker) each `start_run` before
  their own stale-trigger/terminal-job checks, `end_run` on every return
  path. `before_task_publish` (`app/tasks/__init__.py`, restricted to these
  two task names only) emits a standalone `dispatch` event and stamps a
  `dispatch_id` header the task reads back — a retry publication gets a new
  `dispatch_id`; a broker redelivery of the same message keeps the original.
- `generate_report` calls `start_attempt` before its idempotency lookup
  (inherits the caller's active run as a child span, or becomes its own
  root for a direct self-service/admin call) and closes it on every return
  path: already-complete/email-only no-op, `#61` resume, quiet-day (with the
  short-manual-quiet suppressed-heartbeat sub-case), the full path, and the
  outer exception handler. `set_report_id` fires once the fresh row's own
  `session.flush()` makes `report.id` known — everything before that point
  (including the attempt's own `start` row) correlates by `run_id`/span
  ancestry only, never `report_id` (a killed process before the first
  commit must not leave an orphaned `report_id` reference).
- Named stage spans wrap their existing locations exactly as designed:
  `preparation`, `pass2_analysis`, `render_and_compliance`, `persist_report`
  (issue #640 removed the `l2_intel`, `l1_intel`, `l3_synthesis`, `assembly`
  and `shadow_assembly` stages; `persist_report` closes
  right after the business commit — Requirements point 2's "report-ready"
  milestone, strictly before email), `email_send` (outcome `ok`/
  `unconfirmed`/`failed` — never changes `report.status`, matching
  `send_report_email`'s existing never-raises contract). A local
  `stage_state` dict (`not_reached` by default) rides on the root attempt's
  end event's attributes — a mid-stage exception unwinds past that stage's
  own `end_span` call, leaving its `start` row genuinely unmatched (the
  designed "unknown/incomplete" signal, not a fabricated `failed` duration
  papered over after the fact) while `stage_state` still shows every OTHER
  stage's real outcome. `report_generator.py`'s own `_call_llm` Pass 2 call
  site is wrapped in an `llm_call` child span
  (`oe.operation_span("llm_call", model=...)`).
- `regenerate_report()` is deliberately **not** instrumented — it is an
  on-demand re-render/re-analyze tool with its own no-side-effects contract
  (never emails, never marks news surfaced), not a `generate_report`
  attempt, and the issue's acceptance table does not list it.

**Retention** (`app/tasks/operational_events_tasks.py`,
`cleanup_expired_events` in `operational_events.py`): 90 days, deleted in
1,000-row batches, `recorded_at < cutoff` (exact-cutoff rows kept). Scheduled
`cleanup-operational-events-daily` at 05:00 **UTC** (`app/tasks/__init__.py`
— deliberately UTC via `_NowIn(UTC)`, not this schedule's usual ET, since
retention here is a UTC-window policy tied to `recorded_at`, not a US market
session), retry + ops-alert on exhaustion, same shape as
`cache_tasks.sweep_stale_shared_intel_cache`.

**Deliberately out of scope for this integration pass** (documented gap, not
a silent omission): per-call `llm_call`/`llm_request` child spans for the
translation module's own `_call_llm` sites (`report_translation.py`) — those
are covered only at their parent stage span's granularity;
`report_translation.py`'s chunk/retry/fallback child spans under
`render_and_compliance` are not yet added. None of these gaps affect
correctness of what IS instrumented — they are additional granularity a
future pass can add without touching the writer or the schema. No FX/other
capture-pipeline production hook was added (Contract constraints #6) — see
`test_capture_fx_example_has_no_report_dependency` in
`test_operational_events.py` for the reusable-example proof the issue asks
for instead.

**Verification performed (local, test-fixture only — NOT production)**:
full backend suite (2417 passed, 3 skipped) including
`test_operational_events.py` (14 tests: independent commit/rollback
boundary against real Postgres, `event_id` dedup via
`ON CONFLICT DO NOTHING`, sink fail-open + disable-on-error, attribute
allowlist, retention exact-cutoff, `ON DELETE CASCADE` user-purge, run/
attempt/span nesting, the report-independent capture.fx example) and
`test_report_generator_telemetry.py` (2 tests: a full mocked-LLM report
generation produces 33 `operational_events` rows with every expected stage
matched start/end and `stage_state=ok`, ~71ms measured
`telemetry_overhead_ms` on a ~191ms attempt; a forced Pass-2-truncation
failure leaves `pass2_analysis` `failed` with later stages `not_reached` in
the root's `stage_state`, matching Design §5's worked example). Alembic
upgrade/downgrade round-trip verified against real Postgres. No production
deployment, no container-recreation read-back drill, and no ~1-week
representative-sample review have been performed — those remain the
Contract constraints' post-rollout gates, not something a local session can
satisfy.

### Paid-search headline filtering (issue #628)

Index record moved here on 2026-10-21: paid-search headline filtering and public profile-name consistency (issue #628).

### Impact assessment and four daily intel rounds (issue #970, PR 1)

`headline_cleaning.py` extends `SYSTEM_PROMPT` and `RELATED_PROMPT` so items with a final `keep` label also receive an `impact` (`routine`, `material`, `structural`) and, for `structural` items, `kind`, verbatim `evidence`, `fact_en` and `fact_zh` within the existing two-stage calls (impact fields on non-`keep` items are ignored). Issue #995 tightens `_ASSESSMENT_INSTRUCTIONS` so `structural` requires a new development likely to change this company's long-term value relative to its size (excluding commentary retelling earlier developments, announced plans, minor procedural steps, and related-company news without a direct lasting effect on this company's own business, choosing `material` when in doubt). `structural` requires review `structural`, screen `structural` or `material`, valid `kind`, non-empty facts, and `evidence` present in the supplied item text after whitespace normalization; otherwise review (or screen if review failed as a whole) yields `material`, `routine`, or null. Assessments are stored on `news_instruments.assessment` (JSONB, migration `k97000000001`). Ordinary article batches run unchanged (including stored RSS titles in `EXISTING`); afterwards, HK and A-share announcements and newly linked `origin='pool'` direct RSS articles run in a separate assessment-only `classify_headlines` call per instrument (with their own titles excluded from `EXISTING`, stored with null `intel_label`). When the assessment-only call succeeds for an RSS row with no valid assessment, `{"impact": null, "assessed_at": ...}` is written to the link so it is not sent again; a failed call leaves it null. US 8-K filings stay out of classifier calls.

`intel_slot_task` adds full daily `midday` (13:00 ET) and `evening` (21:00 ET) slots (`API_QUIET_BEAT_ENTRIES` `True` for both); `intel_trade_date` stays on `post_close`. Report headline and article readers order by impact rank (`structural`, `material`, null, `routine`), then newest first, before applying existing caps; the six-holding headline block places holdings with structural headlines first, then anomalies, then material headlines by effective weight, then remaining stocks by effective weight.

### Jade News Flash trigger and selection (issue #970, PR 2)

After `collect_slot_news` commits an `ok` or `partial` run and before `deepen.finish`, `weekly_check`, and the operations digest, `intel_slot_task` reads active Jade user IDs with `news_flash_enabled = true` in a short separate `SessionLocal()` session inside an exception guard (logging only the exception class name on failure and continuing the round), calls `services/news_flash.py:assign_events` in its own session and exception guard when `flash_user_ids` is non-empty (issue #995: matches new structural articles to known developments from the past seven days via one `openrouter_json` call with `INTEL_CLASSIFIER_MODEL` and writes `assessment["event"]`, falling back to per-article behavior on failure), then calls `services/news_flash.py:evaluate_and_send_news_flash` directly for each user in an isolated session and exception guard. Selection runs in order: recheck active Jade, preference and verified recipient (`recipient_email_with_purpose`); load `structural` `NewsInstrument` links whose `assessment["assessed_at"]` matches `collection.started_at` for instruments the user holds or watches (`watch_tier` set and `shares == 0`, direct or related); drop links whose event (`assessment["event"]` or `news_id` text fallback) appeared on the user's own instruments within the previous seven days (suppressing with `reason=already_reported` if none remain, issue #995); drop items whose original headline or raw fact hits `_scan_forbidden_output` before calling `to_traditional` (and also scan the converted text for `zh-Hant`); group surviving links by event newest first (showing the newest article's headline, time, and fact, with each affected instrument once and direct links winning over related links); suppress if nothing remains or if `next_occurrence_for_cadence` for the user's current ET time is at most two hours away; claim Redis `news-flash:{user_id}:{slot}:{run_date}` via `set_nx` for two days (logging and sending nothing on Redis failure); and send one plain-text email via `email_sender.send_news_flash` (`_NEWS_FLASH_COPY`) with `Idempotency-Key: news-flash-{user_id}-{slot}-{run_date}` and the locale disclaimer. A delivery failure enqueues one 300-second retry (`notification_tasks.send_news_flash_retry_task`) with the selected link IDs and the same idempotency key, rechecking eligibility, items, and the two-hour briefing window without re-applying the seven-day event filter. `news_surfaced` is never touched.
