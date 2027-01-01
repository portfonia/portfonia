# Compliance/ops alerting and asset classification

### Compliance + ops alerting (current state)

- `_FORBIDDEN_OUTPUT_PATTERNS` (single source of truth:
  `app/compliance/forbidden_vocab.py`) targets only direct advisory/action
  vocabulary — stop-loss, strong-buy, target-price, investment-advice, and
  their zh-Hans equivalents (exact patterns, including context-aware regex
  for terms with legitimate non-advisory uses, live in
  `config/compliance_vocab.yml`, loaded by the source file). English
  `recommend*` is also context-aware (issue #375, patterns stay in
  `forbidden_vocab.py`, not the YAML): user-directed framing holds;
  third-party house-view / bank / analyst attribution does not. Chinese
  vocab is unchanged by #375.
  Descriptive TA-observation terms (support/resistance, etc., EN + zh-Hans —
  see `ta_observation_terms` in `i18n_glossary.yml`) are explicitly
  allowed — see "Forbidden vocabulary" below for the Layer-4 line.
- Disclaimer `f3-bilingual-v2`: names the AI LLM generator explicitly, plus
  imprecise-language and sender-no-liability caveats, EN+zh.
- `send_ops_alert(subject, body)` (`email_sender.py`) sends plain-text to
  `ADMIN_EMAIL` (default `portfonia@gmail.com`) on `needs_review` or
  final-retry failure in `generate_incremental_report`.
- GitHub issue auto-creation (`app/services/github_issues.py`) fires
  alongside ops alerts for events indicating code/data bugs (stale_tickers,
  capture final failures, generation final failure). Requires
  `GITHUB_TOKEN` (PAT, `repo` scope) + `GITHUB_REPO`; silently skipped if
  absent. Production has had no `GITHUB_TOKEN` since 2027-01-01, by owner
  decision, so only the ops alerts are sent there.
- All capture tasks (news/prices/fx/fund_navs/forward_events) send ops alert
  + GitHub issue on final-retry exhaustion.
- Fund-NAV staleness/missing alerting (issue #298): `capture_fund_navs`
  ops-alerts per fund_code when the freshest returned NAV is more than one
  A-share trading session behind today (CST), or when the fetch returns no
  history at all. Durable dedup in `app/core/alert_dedup.py` (Redis, TTL as
  GC safety net, fail-open on outage) stops a stuck NAV date re-alerting
  daily — Resend's Idempotency-Key window alone cannot. See
  `capture-and-reporting.md` "Fund NAV staleness observability".

Traditional reports (`zh-Hant`, issue #583) translate using the Simplified
Chinese glossary. Both scans in `_render_full_md` run before conversion:
the canonical body first, then the translated dynamic text. Only after
those scans does `to_traditional()` convert the assembled report, including
the template footer, and the stored translation snapshot. This preserves
the existing Simplified scan coverage without additional forbidden patterns
or a Traditional-to-Simplified round trip. Violations still produce
`needs_review` and suppress report email; converted content remains stored
for inspection.

### EN scan patterns: shared directive/own-voice builders (issue #443, PR #444)

Production hold `73d54b62-ac48-4c76-8900-4d6b26898201` (2026-09-12) blocked a
compliant report over "entry point" used in general valuation-concept prose
for a 100%-cash user, not a directive. The fix widened into every bare-literal
English pattern in `forbidden_vocab.py`, per product-owner direction: a cited
third-party article routinely carries this vocabulary as factual background
(an analyst's TA read, a bank's published rating, a price forecast), and a
bare-word scan can't tell that apart from the model's own advice.

Final treatment: `entry point`/`target price` dropped to prompt-only (mirror
ZH 入场/目标价, #65); `reduce exposure`/`increase position`/`stop-loss` kept a
directive-context scan (mirror ZH 止损/清仓, #74/#205); `oversold`/`overbought`
dropped from the scan entirely (join `support level`/`resistance level` as
unscanned TA observation vocabulary); `strong buy`/`bullish rating`/
`bearish rating`/`will rise to`/`will fall to` kept a third-party-attribution-
aware scan (mirror `recommend*`, #375). Every term stays in `_EN_PROMPT_TERMS`
regardless of scan treatment — the model's own voice is still told to avoid
all of them.

**Shared builders** (not bespoke per-term regex): `_directive_pattern()` for
action-directive terms (one modal vocabulary + determiner grammar, reused
per verb) and `_own_voice_or_bare_assertion()` for rating/forecast terms,
built on `_own_voice_anchor()`, a generic `_BARE_SUBJECT`, and
`_SENTENCE_START`. Adding/removing a modal, determiner, pronoun,
self-referent filler, or attribution verb/noun is a one-line change to a
shared constant, not a per-pattern hunt. See `forbidden_vocab.py`'s module
docstring for the exact composition.

**Review history (blacktomb42, PR #444) — five rounds, each
CHANGES_REQUESTED, each catching a real defect verified independently
before fixing:**

- **Round 2**: the first cut encoded one narrow surface form per term
  instead of the underlying directive/own-voice meaning — missed natural
  possessive pronouns ("your exposure"), a nested modal ("should consider
  setting"), and used a bare `we`/`i`/`portfonia` token as a stand-in for
  "grammatical subject" (missed possessive `our`; falsely fired on any
  reporting-verb frame regardless of what followed).
- **Round 3**: the reporting-verb-adjacency fix was still not evidence of a
  genuine third party — "We EXPECT it will fall to $80" has "we" as the
  direct subject of an attribution-shaped verb (own voice), while "We
  report that UBS EXPECTS ..." has a different, later subject governing
  that verb (real attribution); a reporting verb, or none at all ("According
  to our source, ..."), immediately after the pronoun proves nothing on its
  own. Also found the sentence-initial branch missed a named instrument
  ("NVDA is a strong buy.") and the Markdown-list anchor missed indentation.
- **Round 4**: round 3's "at least one intervening word proves a subject
  change" rule was itself too loose — "We STRONGLY expect it will fall to
  $80" and "Our TEAM believes NVDA will rise to $200" both have an
  intervening word before the attribution verb, but neither is a genuine
  third party (an adverb modifying the same verb the pronoun governs, or a
  generic noun still Portfonia's own referent after "our"/"my"). Also found
  the sentence-initial branch recreated the original false-positive class:
  "UBS's rating remains a strong buy" (real third-party possessive) matched
  the same generic-subject pattern as "NVDA is a strong buy" (real own-voice
  claim). Fixed (round 4) by `_SELF_REFERENT_WORDS` (an enumerable closed
  set, not "any word") gating the attribution-verb evidence, and
  `_THIRD_PARTY_POSSESSIVE` excluding "X's rating/view/..." from the bare
  sentence-initial match.
- **Round 5**: round 4's `_SELF_REFERENT_WORDS` word-blacklist was itself
  non-convergent — "We CAUTIOUSLY/FULLY/PERSONALLY expect...", "We WOULD
  expect..." (a modal auxiliary, not an adverb), "Our RESEARCH/COMMITTEE
  believes...", and bare "my"/"this report" (never even in the anchor's
  pronoun set) all slipped through, each new example only growing the list
  further. Also found `_THIRD_PARTY_POSSESSIVE` required a literal `'s`
  ("UBS rating..." without it still false-held) and couldn't distinguish a
  genuine source ("UBS's rating...") from the instrument phrased
  possessively ("NVDA's rating...", the model's own claim) — the reviewer's
  own suggested resolution for that specific gap was to document it as an
  accepted residual rather than claim to solve it, since a real fix needs
  portfolio-holdings context this pure-text scanner doesn't have. Fixed by
  replacing the word-blacklist in `_own_voice_anchor()` with a POSITIVE
  structural signal — a `that`-clause or an `according to our/my <source>,`
  frame proves a genuine clause boundary opened, rather than enumerating
  every word that ISN'T evidence of one — and widening `_THIRD_PARTY_
  POSSESSIVE` (optional `'s`, added recommendation/call).

Every round's fixtures were re-verified independently (a standalone script
re-running every prior round's counterexamples, not just the growing test
suite) before extending scope further — 39 cumulative cases green as of
round 5, including a dedicated regression test documenting the accepted
`NVDA's rating` residual
(`test_scan_third_party_possessive_residual_does_not_distinguish_instrument`).
`pytest app/tests/test_output_scan.py` carries the full fixture history;
read it alongside `forbidden_vocab.py`'s module docstring before touching
this scan again.

**Process note (product owner, 2026-09-13)**: round 5's fix was merged
directly on explicit product-owner instruction once the full suite passed,
waiving this repo's standing "any bug found in review → re-run the full
review round before merge" convention for this PR specifically. Not a
precedent — future bug-fix commits still get re-reviewed by default unless
told otherwise in that session.

**Known limitation — read this before opening a new issue for the next
false positive/negative on this scan.** The own-voice vs. third-party-
attribution classification here is a regex/string-pattern heuristic over
natural-language structure. Five review rounds each found and fixed a
genuine defect, and each fix converged toward a more principled design
(round 5 replaced a non-convergent word-blacklist with a positive
structural signal — a `that`-clause or `according to X,` frame — instead of
enumerating words that aren't evidence of a third party). But the
underlying task has no closed-form, 100%-accurate solution this way:
natural language is too unconstrained for a pattern-matching backstop to
fully solve, and further iteration narrows the residual without
eliminating it — `_THIRD_PARTY_POSSESSIVE`'s own docstring already
documents one specific accepted gap (a source's possessive rating vs. the
instrument's own, e.g. "UBS's rating" vs. "NVDA's rating", which needs
portfolio-holdings context this pure-text scanner doesn't have).
Researching industry-standard approaches to this class of problem (a
lightweight secondary classifier, an LLM-based verification pass, real
syntactic parsing) is real, deferred future work — not scheduled, not
attempted here. **Before treating a new report against this scan as a
fresh bug**: re-read `forbidden_vocab.py`'s module docstring (the full
round-by-round narrative) and `test_output_scan.py`'s fixture history —
it is very likely another instance of this same structural limit, not a
regression, and the fix should extend this same architecture rather than
bolt on another one-off pattern. See issue #443 / PR #444 for the full
incident history.

### Asset classification + fund NAV capture

`asset_class` is the economic-exposure dimension (distinct from the
LLM-parsed `asset_type` product form) — classified by underlying exposure,
not listing location. **The class list and every number are defined in code
+ config, not here** — do not let this table drift out of sync again
(it did, twice, on 2026-06-20):

- Class list: `VALID_ASSET_CLASSES` in `app/services/asset_class_config.py`.
- Per-class numbers + per-class rationale comments: `config/asset_class_thresholds.yml`.
- Which holdings map to which class: a `ticker_leverage_overrides` registration
  with a non-null `asset_class` takes precedence over `config/ticker_asset_class.yml`
  (#839). The YAML mapping is loaded
  once per process by `holding_parser._load_ticker_asset_class()`
  (issue #786; changes take effect after deploy restarts the processes;
  unknown asset_class values fail loudly at load, mirroring the thresholds
  file's closed-taxonomy check).

`ticker_themes` table maps ticker/fund_code → theme for multi-holding
aggregation (e.g. QQQM + 019547 both `nasdaq_100`). Seeded themes:
`nasdaq_100`, `sp500`, `gold`, `japan_equity`, `tbill`.

Fund holdings (fund_code only, no ticker) participate in anomaly detection
via Tiantian Fund historical NAV: `fund_nav_fetcher.fetch_nav_history()` (lsjz API)
→ `price_capture.capture_fund_navs()` upserts into `price_snapshots` keyed by
fund_code. Beat task `capture_fund_navs_task` runs 20:00 CST Mon-Fri (NAV
publishes same evening after A-share close). Confirm-time
`backfill_fund_navs_task` covers funds that have never been captured
(issue #196) so a first report does not wait until that beat.
`detect_window_anomalies` identifier fallback chain: `h.ticker or h.fund_code`.


#### Unmapped fund/ETF alert (issue #788)

After a persisted holdings write (file confirm, web create/update, rollback, Agent
write), `holdings_write.enqueue_unmapped_asset_class_alert` checks each written row
with `holding_parser.unmapped_fund_identifier`. A ticker registered in
`ticker_leverage_overrides` with a non-null `asset_class` is skipped and stored as
the registered class (#839). Otherwise, an `etf`/`fund` row whose ticker and
fund_code are both absent from `ticker_asset_class.yml` was stored as `EQUITY_BROAD`
through the `asset_type` catch-all. One WARNING ops email lists the new identifiers
with market, asset type and write source (no user id, name, shares or amounts). Each
identifier is deduplicated for 7 days through `alert_dedup`; the mark is written
before the send, so a failed delivery is not re-alerted until the mark expires.
Failures are logged and never affect the write.

Fix route: add the identifier to `backend/config/ticker_asset_class.yml` by PR, deploy,
run `python -m app.scripts.reclassify_asset_class` (dry run) and, with the owner's
approval, `--apply`. For a leveraged product, register it with
`POST /admin/ticker-leverage` and a non-null `asset_class`; existing holdings are
reclassified on registration (#839).

Allocation history may show a fund/ETF moving from `EQUITY_BROAD` to another class on
the day its mapping was deployed, with no change in the user's holdings. Snapshots
captured before the mapping keep the fallback class; the owner decided not to backfill
them (#788). A correction would have to match snapshot rows by decrypted
ticker/fund_code, not `holding_id`, because replace-mode confirm re-creates holdings
rows.

### §1 / distribution / §4.1 now read `asset_class`, not sector (2026-06-19)

`portfolio_calculator.py` adds `PortfolioSnapshot.by_asset_class` (every
holding, no "Other" fallback) alongside the older `by_sector`/`by_asset_type`
(kept only for the API and forward-event sector mapping, no longer rendered
in reports). §1's table column, the distribution block, and §4.1
concentration's top-bucket check all switched to this dimension — sector is
a stock-picking lens with no allocation guidance, and `asset_type` (ETF vs
Fund) split holdings that wrap the same underlying exposure.

§4.1 top-holding/top-3 ranking stays **per-row, unmerged** (deliberate
design choice); only the asset_class *bucket* check merges the same exposure
across markets (e.g. VOO + 513650.SS both land in `EQUITY_US_BROAD`).
Single-holding watch/high thresholds are differentiated by the top
holding's own asset_class. Top-3 stays flat (>50% watch). Top-asset-class
bucket is flat (>50% watch, >65% high) since the bucket already pools every
holding sharing one exposure. `Concentration.top_sector_*`/`sector_watch`
were removed (replaced by `top_asset_class_*`/`asset_class_watch`/
`asset_class_high`) — this is a breaking schema change on
`/portfolio/summary`, acceptable at Ring 0 (no external consumers). Root
cause + before/after: GitHub issue #32.


### Asset_class thresholds are admin-configurable (#35)

Every per-class number (anomaly per_day/cumulative_cap, concentration
watch/high) lives in `config/asset_class_thresholds.yml`
(`Settings.ASSET_CLASS_CONFIG_PATH` override), loaded fresh on every call —
**an admin edit takes effect on the next report, no process restart**. Read
that file directly for current values and the rationale behind each one
(it carries a comment per class); do not copy numbers from it into this
file. The loader (`app/services/asset_class_config.py`) validates the
YAML's class keys exactly match the closed taxonomy in
`VALID_ASSET_CLASSES`; adding a new category is a **code change**, not a
config edit — and existing holdings/`ticker_themes` rows already classified
under the old category need a backfill migration (see `8c9d0e1f2a3b` for an
example) or they'd silently inherit the wrong tier. Per-user threshold
overrides are a Ring 1 decision, documented in `Portfonia Concept & Design.md`, not
built yet.


### Rolling report anomalies (issue #639)

The existing asset-class single-day and window-cumulative rules remain
unchanged. `window_data` also reads the latest six captured closes on or before
the move's latest trading date, newest first: `d3_pct = close[0]/close[3] - 1`
and `d5_pct = close[0]/close[5] - 1`, quantized like the window net. Fewer than
four/six closes yields `None`; there is no additional zero-price mechanism.
`intel_deepen.yml` supplies `thresholds.d3` (15%) and `thresholds.d5` (20%) for
every asset class; near-threshold values do not apply. Leverage multiplies
these thresholds too. Any rule can flag a holding, with trigger precedence
`single_day > cumulative > d5 > d3`. Theme rows value-weight the rolling
measures using window-net weights and return `None` if any flagged constituent
lacks the measure. Ordering uses the largest absolute window net, single-day,
three-day or five-day measure. Compliance Layer-3 and vocabulary rules are
unchanged.

### Leveraged-product threshold multiplier — `ticker_leverage_overrides` (#87)

Leveraged/inverse ETPs (e.g. `MUU`, Direxion 2x MU) were falling into
`EQUITY_BROAD`/`STOCK` and getting thresholds calibrated for non-leveraged
holdings — every normal trading day fired as an anomaly, and §4.1
concentration under-weighted the extra risk of a leveraged single-name
position. Two options were rejected before landing on the current design
(full exploration/tradeoff writeup in issue #87's first comment): reclassifying
into `STOCK` only fixed the concentration half and made the anomaly half
worse (STOCK's `cumulative_cap` is *tighter* than `EQUITY_BROAD`'s); an
LLM-detected `leverage_multiple` at parse time would miss every
manually-entered holding, since `POST`/`PATCH /holdings` never calls the LLM.

**Design**: `ticker_leverage_overrides` (`app/models/ticker_leverage.py`) is
a system-wide table, not per-user — same sharing model as `ticker_themes`
— keyed by the ticker normalized through the same
`app.services._yfinance._normalize_ticker` helper the FX-pair/asset_class
lookups use (`app.services.ticker_leverage.normalize_leverage_ticker`; see
the issue #204 mechanism note above this file's FX-pair entry for why an
un-normalized join key silently splits one ticker's data across two rows).
The #87 rule that `Holding.asset_class` is never modified is superseded by
#839: registration can set its underlying exposure class (a leveraged QQQ
product can use `EQUITY_US_TECH`). `leverage_multiple` is looked up at read time only, in two
places that move the threshold in **opposite directions**:

- `window_data.select_user_anomalies` (leverage_map param) widens
  (multiplies up) both `per_day` and `cumulative_cap` before
  `_window_threshold` — a leveraged product's routine daily/cumulative move
  is the underlying's move times the multiple, so widening keeps the flag
  meaningful instead of firing on leverage arithmetic itself.
- `portfolio_calculator._compute_concentration` divides down the TOP
  holding's `concentration_watch`/`concentration_high` by its
  `leverage_multiple`, when the top holding has one — a leveraged
  single-name position carries more effective risk than a same-notional
  non-leveraged one. Only the single-holding thresholds are ticker-specific
  this way; top3/asset_class-bucket thresholds are basket-level and stay
  unadjusted.

Both directions load the whole table fresh per call (`load_leverage_map`, no
cache — same convention as `load_asset_class_config`) so an admin edit takes
effect on the next report. `direction` (`bull`/`bear`) is stored for
documentation/audit only; it does not currently affect either formula.

**Ops CRUD**: `GET`/`POST`/`PATCH`/`DELETE /admin/ticker-leverage[/{ticker}]`
(`app/routers/admin.py`), `ADMIN_API_TOKEN` auth + the router's structural
audit logging — no dedicated UI. No LLM involvement anywhere in this
feature; `leverage_multiple` is looked up, never parsed or inferred.
The #87 statement that `holding_parser.py` is untouched is superseded by #839.
The parser now accepts registration classes; parse-time classification passes
an empty map, while write-time classification loads the registration table.



**Registration extension (#839):** nullable `asset_class` (CHECKed against
`VALID_ASSET_CLASSES`) and `underlying_ticker` (normalized through
`normalize_leverage_ticker`) supplement the existing multiplier/direction.
PATCH follows `notes` semantics: omitted fields stay unchanged and explicit
null clears them. Classification precedence is registered non-null class,
then `ticker_asset_class.yml` (ticker, then fund code), then the existing
asset-type catch-all. Each holdings writer loads registration classes once;
the reclassification script also respects them. Registered classes suppress
the unmapped-fund alert.

After each committed admin create/update/delete, matching encrypted holding
tickers are filtered in Python and changed classes are committed.
Create/update responses expose `reclassified_holdings`; GET/list return zero
and DELETE remains 204. No multiplier threshold math changes.

Forward capture includes underlying earnings for held registered products.
Reports store per-user `leverage_links` with the underlying, plain multiple
and direction alongside forward events. Earnings exposure lists direct
holdings followed by product labels such as `MU-Bull-2X (2x MU)` or
`MU-Bear-2X (-2x MU)`. The `leverage_links` data is not part of any prompt.
For non-English reports, the rendered §2.5 block is translated with the rest of
the body, like every other code-built section. Earnings events render only when
the reader's holdings expose them: a direct ticker match or a registered
leveraged product whose `underlying_ticker` matches. Watch text is unchanged.
Report inputs stored before #839 carry no `leverage_links`, so an earnings row
reached only through such a product no longer renders on regenerate;
`report_inputs` and capture are untouched (#840).

Holdings writes enqueue detection only for non-null tickers with automatic
pricing and `capture_supported=True`, absent from registrations and the YAML
mapping, and without a `leverage_check:<normalized ticker>` Redis mark.
The Celery task queries yfinance `get_info` through the provider-symbol
adapter. Successful responses are marked for 30 days, including non-products;
provider exceptions log WARNING and remain unmarked. String categories
starting with `Trading--` produce one WARNING ops alert per detected batch,
including product metadata and registration instructions. Enqueue failures
log ERROR without failing the holdings write. There are no Yahoo request-path
calls, LLM calls or Beat changes.

`python -m app.scripts.check_leveraged_holdings` applies the same candidate
rule to current holdings, ignores Redis marks, runs detection synchronously,
prints detected products and sends the same batch alert. Running this sweep
is an operational action separate from deploying the code.
