# Report content features and email HTML rendering

### Report content features (Ring0 #1-4 + R-3/R-5/R-6/R-7/R-8)

All numbers are **code-built and stored in `report_inputs`** (deterministic,
re-render-safe); the LLM writes only prose/attribution. Current shape:

- **§4.2 price-anomaly table** — session-arc numbers rendered as a markdown
  table with `3-day %` and `5-day %` after `Net %` (issue #639; "—"
  for insufficient history). Trigger wording is `single day`, `window total`,
  `5-day total` or `3-day total`, translated using `report_glossary`. The
  Pass 2 anomaly block carries these rolling percentages and plain wording.
  LLM writes one driver line per holding, restricted to a "see §4.2"
  cross-reference (exact EN/zh-Hans wording in `i18n_glossary.yml`'s
  `templates.cross_reference_example`) only for holdings actually in the table.
- **Confidence labels** — every causal attribution ends with
  `[Established]/[Probable]/[Speculative]` (never a numeric %); zh-Hans
  renderings defined in `i18n_glossary.yml`'s `report_glossary`.
- **§4.4 technical position page link** (#829) — the report includes a localized
  link to `/portfolio/technical`, including quiet-day reports. It no longer
  computes or stores technical metrics; old `technical_positions` input keys
  are ignored without migration. The page and Advanced Agent reads compute
  descriptive moving-average gaps, 52-week range position and annualized
  20-day volatility on demand from `price_snapshots`, with no new storage.
  Each dated metric uses closes through that date within its preceding 420
  calendar days; formulas and insufficient-history null rules are unchanged.
  Historical tables use the latest holdings snapshot on or before the date.
  Daily series return captured closes only and accept at most 92 inclusive days.
- **§2.5 forward calendar** (`forward_events.py`) — US macro releases (FRED,
  optional `FRED_API_KEY`), hardcoded FOMC dates (verify annually against
  federalreserve.gov — FRED has no forward FOMC schedule), earnings via
  yfinance. Calendar facts only, no forecasting. China forward intel out of
  scope. T+0 events get a lead-note promotion under §2 ("results not yet in
  this report's data").
  Earnings events render only when one of the reader's holdings is exposed
  (the same ticker or a registered leveraged product with that underlying,
  #839); foreign earnings events are dropped at render time, including on
  regenerate, and an empty filtered list means no §2.5 block (#840).
- **Holding-relevant news** (`holding_news.py` + `config/holding_news_keywords.yml`) —
  merges pool keyword recall with scheduled instrument-news links for the
  user's stocks with available headlines, deduplicates by URL hash and
  normalized title, and keeps six headlines per holding. Issue #639 takes at
  most six stocks: anomalies first by absolute window move, then portfolio
  weight. ETFs and funds are excluded. Both news readers allow 48 hours before
  the window start, with a strict lower bound and unchanged upper bound/ledger.
  The report path does not search or call Pass 1.
- **Data window wording** — footer states the real price cutoff (session-close
  snapshots only, no intraday) and flags `[!] FX rate is stale` when FX trails
  the window by >4 calendar days (issue #299 — a weekend/holiday gap of up
  to 4 days is normal; mirrors `portfolio_calculator._PRICE_STALE_DAYS`).
- **Quiet-day suppression** — a short manual re-run (`session_node="manual"`,
  <2h span, 0 news, 0 anomalies) suppresses the heartbeat email; scheduled
  `after_close` quiet windows still email it.


### Report email payload (issue #257, #967)

`send_report_email` posts both `html` and `text` to Resend (the `text`
field is a first-class body parameter on `POST /emails`, confirmed
against Resend's send-email API docs) plus a `headers` object carrying
`List-Unsubscribe` and `List-Unsubscribe-Post`. The plain-text part is
`report.report_md` (already includes the single-language disclaimer
footer, since issue #350 item 3 — see "Report footer disclaimer" below)
plus a short unsubscribe URL line. The HTML footer is the same URL,
rendered as a markdown link through `_render_html`. See
`docs/mechanisms/email-verification.md` (issue #257 section) for the
token/confirm-page mechanism those headers point at.

Issue #967 adds per-user section selection on `users.email_sections`
(`ARRAY(Text)`, default all six keys `key_changes`, `portfolio`, `macro`, `calendar`,
`holdings`, `exposure` since #970, editable via `PATCH /me/email-sections`, exposed on
`GET /me`). Shared Markdown section splitting lives in
`app/services/report_markdown.py` (used by both `agent_pull.py` and
`email_sender.py`). In `send_report_email`, after recipient resolution:
an empty list logs `email_skip_reason=no_sections_selected` at INFO and
returns `True` without calling Resend or setting `email_sent_at`; all five
sections build the payload unchanged; one to four sections assemble the
preamble, the selected sections found in `report.report_md` (or a localized
no-content line when none are present), a localized full-report link to
`{FRONTEND_URL}/reports/{report.id}`, the disclaimer footer, and the
unsubscribe line, separated by blank lines so `---` remains an `<hr>` rule.
`report.report_md` is never mutated. `POST /admin/users/{user_id}/reports/{report_id}/send`
returns 409 when `email_sections` is empty (after the `already_sent` check).

### Report email HTML rendering (issue #24/#117, #967)

`email_sender.py`'s `_render_html`/`_inline_body_styles` produce the actual
sent HTML — `<head><style>` alone is not load-bearing (Outlook's Word engine
does not reliably apply it), so every per-tag rule is applied inline via
BeautifulSoup from `_TAG_STYLES`.

- **Inline-only per-tag styles (#967)**: per-tag rules and
  `_build_head_style_rules()` were removed from `<head><style>`; only `body`
  and `tr:nth-child(even)` remain in the `<style>` block, while `_TAG_STYLES`
  is applied inline by `_inline_body_styles`. `_BODY_STYLE` sets
  `font-size:16px` and `_WRAPPER_TD_STYLE` sets `padding:20px 14px;`.
- **Responsive layout wrapper and scrollable tables (#967)**: the outer
  `width="100%"` presentation table uses `table-layout:fixed`, and the inner
  `width="720"` presentation table uses
  `style="width:100%;max-width:720px;table-layout:fixed;"`. In
  `_inline_body_styles`, each report data table is wrapped in
  `<div style="overflow-x:auto;">` while keeping automatic column layout.
  The holdings overview email shares `_render_html` and inherits this layout.
- **Zebra striping** (`_stripe_rows`) paints `background-color` (appended
  after the cell's base style, not prepended — CSS last-declaration-wins, so
  append order guarantees the zebra fill can't be silently overridden) plus
  a `bgcolor` attribute on each even row's `td`/`th` cells — not the `<tr>`
  (Outlook often ignores row-level `background`) and not `tr:nth-child(even)`
  (kept in the `<style>` block only as a harmless enhancement for clients
  that honor it). Falls back to striping a table's direct `<tr>` children
  when no `thead`/`tbody` wrapper is present (markdown-it always emits one
  today, but `_inline_body_styles` doesn't assume it).
- **`_render_html` uses `str.replace("__REPORT_BODY__", body)`, not
  `.format(body=...)`** — the `<style>` block contains literal CSS braces,
  which `.format()` would misparse as format fields.
- **Verified scope: Gmail (web + app) and Apple Mail only** — Outlook was
  explicitly deprioritized by the product owner, confirmed via real sends
  through Resend inspected on real devices.
- **Review provenance**: two rounds of independent code review (blacktomb42)
  on PR #117 — round 1 found 1 real bug (zebra on `<tr>` instead of cells) +
  3 suggestions/nits, round 2 (after fixes) found 0 bugs + 2 suggestions/2
  nits, all verified against actual code and fixed before merge.



### §3 proportionality check: log-only length-vs-(weight, evidence) (issue #173)

Issue #128's Ring 1 stage B / B1 follow-up asked for an explicit,
code-level check: "if a holding's analysis length is clearly out of step
with its weight-and-evidence-strength pairing, reject and reallocate."
`config/analysis_framework.yml` item 3 (PORTFOLIO SHAPE — WEIGHTED, NOT
FLATTENED) shipped only the prompt-level self-audit half of that ask —
issue #173 adds the code-level CHECK (not yet the reject/reallocate
action — see below).

**Module**: `app/services/section3_proportionality.py`, self-contained
(no DB/Session dependency), exposing:
- `score_evidence_strength(material_text) -> int` (0-5) — keyword/regex
  match count against `EVIDENCE_CATEGORIES`, mirroring
  `analysis_framework.yml` item 2's five structural-evidence categories
  (third-party reliance, sustained capital commitment, insider buying,
  milestone confirmation, competitive-landscape change). Counts
  CATEGORIES matched, never raw term occurrences or price-move magnitude.
- `extract_section3` / `segment_section3_by_holding` — §3 has **no
  per-holding markdown heading** (verified against
  `report_prompts.py`/`report_assembly.py` at implementation time; the
  latter was removed by issue #640 — both
  write §3 as one flowing prose block naming holdings inline; an earlier
  draft of this issue's Design comment assumed a heading convention that
  does not exist, corrected on the issue before implementation per
  AGENTS.md's no-open-questions rule). Segmentation is therefore
  paragraph + identifier-match (product owner decision, 2026-09-10):
  split §3 on blank lines, attribute a paragraph naming exactly one
  holding's identifier/alias terms to that holding in full, exclude a
  paragraph naming multiple holdings from any single holding's length
  (logged as "mixed" for observability, never silently misattributed),
  ignore a paragraph naming no known holding. **Alias terms are NOT only
  `holding_news.load_entity_aliases()`'s table** (PR #423 review,
  blacktomb42 — an earlier version under-matched real §3 prose): they are
  the holding's ticker/fund-code identifier, any configured
  `entity_aliases` row, its own portfolio `name` field, AND that name
  with a trailing legal-entity suffix stripped (`_core_name` in
  `report_generator.py` — "Apple Inc." -> "Apple", "腾讯控股" -> "腾讯").
  `entity_aliases` alone left most holdings unmatched (AAPL has no
  configured row at all), and the full display name alone still missed
  ordinary prose that drops the legal suffix — §3 says "Apple", never
  "Apple Inc.". `load_entity_aliases()` remains in the mix as a
  supplementary source (the same table the removed `cross_name_intel`
  used, until issue #640, to ask
  "does this prose NAME an identifier" — narrower than
  `load_holding_keywords()`'s broad recall terms, which would false-match
  theme words like "gold"), not the sole source.
- `expected_length_range(weight, evidence_score) -> (min_chars, max_chars)`
  — first-pass heuristic constants, explicitly NOT a calibrated
  enforcement threshold; meant to be tuned against real report data once
  the log-only signal accumulates. `min_chars` has **no unconditional
  floor** (PR #423 review: an earlier version added a flat 80-char floor
  regardless of weight/evidence, so a holding with negligible weight and
  no evidence that §3 legitimately never mentions — the correct default
  per `analysis_framework.yml` item 5 — still warned on every report;
  `min_chars` now scales purely from weight/evidence, `math.floor`'d to 0
  at the low end, so a genuinely immaterial, unevidenced absence is
  in-range rather than noise). `max_chars` keeps its base — the ceiling
  problem is unrelated to this fix.
- `HoldingCheckInput.weight` is an **explicit dataclass field**, never
  read internally off a holding's real position (issue #173 Design item
  4) — this is the interface issue #421's watched/zero-holding entries
  are meant to feed a config-driven target weight into, at the call site
  below, not inside the checker itself.
- `check_section3_proportionality(report_id, full_body_markdown, holdings)`
  — logs one `WARNING` per out-of-range holding (identifier, weight,
  evidence score, actual length, expected range) plus one `INFO` line for
  mixed-paragraph count. Returns an int (mismatch count) for
  tests/metrics only — callers must not branch on it.

**Wiring** (`report_generator.py`): a single integration point,
`_render_full_md` (already the one function both the Pass 2 and
assembly-generation shapes (assembly removed by issue #640), plus
`regenerate_report`'s render/analyze
modes, converge through — Requirements item 3's "both shapes" falls out
of this for free). New optional params `report_id`/`holding_news`
default to `None`; the check only runs when both are supplied. The
quiet-day canned-body path passes neither (nothing to check — no real
per-holding analysis exists on a quiet day). `_build_holding_check_inputs`
assembles each holding's `HoldingCheckInput` from already-gathered,
Pass-2-stage data: real weight via `portfolio_weights._weight`/`_holding_identifier`
(moved from `report_assembly` by issue #640),
material text from `ctx.holding_news` (issue #30/R-3's per-holding news
recall) plus that holding's own anomaly record's trigger/theme text — no
new fetch, no LLM call, no search-result text (not available at this
integration point without a larger signature refactor; out of this
issue's scope — see the issue's Exclusion). The whole check call is
wrapped in `try/except Exception` — a bug in the check must never break
report rendering (log-only invariant).

**Invariants verified**: `check_section3_proportionality` never mutates
`full_body_markdown`, has no return path back into `report.status`/email,
and runs independent of `_scan_forbidden_output` (no shared state,
separate call). Scheduled-intelligence isolation is enforced by the report
path; no report-time query-generation prompt exists. Regression coverage is
in `test_report_intel_reads.py` and the outbound-request isolation test.

**Not built here** (deliberately, per Design item 3): re-prompt,
truncate, or any other enforcement of the check's verdict. This is the
observability step; escalating to enforcement is a future decision once
the log data from real reports says whether it's warranted.


### Report footer disclaimer: single-language, not always bilingual (issue #350 item 3)

Issue #622 changes the fixed header to `Notes & Disclaimer` and the label to
`Data notes:`. The data note contains only closing-price, latest-NAV, FX-date,
base-currency and no-intraday disclosures; it names no vendor. The approved
Simplified Chinese copy lives in `config/i18n_glossary.yml`, and Traditional
Chinese continues to use the existing conversion.

`report_sections._build_footer` unconditionally emitted both English and
zh-Hans for every report — `footer_header`/`data_sources_label`/
`disclaimer_label`/`disclaimer`, all doubled — regardless of the report's
own language. This predates the per-user `output_lang` mechanism (issue
#308) that now drives the rest of the report body's language per
recipient; the footer had simply never been revisited since. `_build_footer`
now takes an `output_lang: str = "en"` parameter and renders only that
locale's copy, mapped through the existing `locale_for_output_lang`
helper (`en`/`zh` -> `en`/`zh-Hans`). Both call sites thread the real
value through: `report_generator.py`'s full-report path (`output_lang`
already in scope) and `email_sender.py`'s portfolio-overview email (issue
#202 — now passes the recipient's own `users.locale` instead of relying
on the disclaimer being "locale-independent by design", the assumption
this issue removes). Does not touch the disclaimer's content or its
template-layer status — only which language renders.

### §1 closing page-links line (issue #560)

§1 ends with one fixed sentence linking to the Portfolio
(`{FRONTEND_URL}/portfolio`) and Performance (`{FRONTEND_URL}/portfolio/performance`)
pages. The copy lives in `i18n_glossary.yml` `templates.section1_page_links`
(`en` + `zh-Hans`) and is rendered by `report_sections._build_section1_page_links`.
Like the footer, it is template-layer copy that never reaches the LLM:
`report_generator._render_full_md` translates `header + window + §1` and the
LLM body in two `_translate_md` calls and splices the already-localized line
between them, so the wording and URLs stay byte-exact. Because translation
chunks at `## `/`### ` headings, splitting the call does not change the chunk
set. The non-`en` compliance re-scan still runs over the spliced output.

### §4.1 / §4.3 closing page links (issue #828)

`templates.section41_page_link` and `templates.section43_page_link` provide
English and Simplified Chinese closing lines. `_render_full_md` injects them
after body translation, before the non-English compliance re-scan and Traditional
conversion. The URLs are `{FRONTEND_URL}/portfolio?focus=asset-class` and
`{FRONTEND_URL}/portfolio?focus=currency`; Portfolio scrolls to the matching
chart. A missing section heading is logged and that section's link is skipped.

### Theme-anomaly holding weights (issue #492)

Issue #492 (PR #500): `window_data._merge_theme_anomalies._val()` weighted holdings sharing a theme by raw `Holding.current_value`, which is never a real valuation for `pricing_mode="auto"` holdings — now `shares × price` for auto, unchanged for manual/cash. Forward-only, no retroactive report regeneration.

### Section 4.2 Yahoo Finance links (issue #848)

Ticker holding identifiers in the anomaly table and theme constituent breakdown
lines link to Yahoo Finance quote pages. Links are spliced after translation;
the link map comes from `report_inputs` portfolio holdings with a non-empty
`ticker`. Fund-code-only holdings and theme headline rows remain unlinked.

### §0 Key Changes and open questions continuity (issue #970, PR 1)

`services/key_changes.py` adds a code-built `## §0 Key Changes` section inserted between the data window line and `## §1 Portfolio Snapshot`. Pass 2 receives `ref` (`H1`, `H2`, ...) and `impact` on holding headlines plus `OPEN QUESTIONS FROM EARLIER BRIEFINGS` (`T1`–`T5`), and appends a delimited `KEY_CHANGES` JSON sidecar directly before the macro coverage sidecar. Both sidecars are stripped before rendering in both `_finish_report` and `regenerate_report`.

Items are validated against known `ref`s and material/structural impact, deduplicated by cited headline, sorted by impact, effective weight and recency, and capped at three displayed items with combined portfolio weights across held accounts (watch-only rows add nothing; unpriced rows mark the total incomplete). When no material or structural headline is present, the section states either that no material change was found (when `ok` `instrument` collection runs cover the window with gaps of at most 48 hours) or that collection was incomplete, plus applicable scope notes for ETFs/funds/unsupported instruments and A-shares. The section is scanned by the English and translated compliance backstops and translated with the snapshot part. Open questions (`open_questions_in` / `open_questions_out`) live in encrypted `report_inputs` (capped at five, 30-day TTL, dropped when no linked instrument remains held or watched). Migration `k97000000001` adds `key_changes` as the first default email section and prepends it for existing users with non-empty selections.
