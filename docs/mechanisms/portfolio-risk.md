# Portfolio historical volatility and risk (issues #551, #553, #555, and #557)

`GET /portfolio/risk` is a read-only companion to Portfolio Overview. It does not change `/portfolio/summary` or `/portfolio/performance`. The panel appears after Unrealized P&L. Issue #551 defines the original product contract; issue #553 supersedes its sampling, chart, and indicator-cell rules; issue #555 changes index-gap returns, the benchmark API, and panel visuals. Each issue has Requirements, Reasons, Exploration, Design, and Contract constraints comments.

## Data and sampling

- The portfolio uses unrounded approximate-TWR `daily_links` from `portfolio_performance._build_portfolio_series`. A valid sample is a NYSE day after the real tracking start with a non-null daily link. A link requires a complete snapshot batch. An `approx_carried` row no longer excludes the entire day; other snapshot quality marks follow the existing TWR calculation.
- S&P 500 close dates in `benchmark_prices` define the NYSE calendar for portfolio volatility and Beta. Each selected benchmark's own close dates define its volatility calendar. Selection cannot change the portfolio series, Beta, Risk, Deviation, or manual valuation share.
- Each current window contains at most 60 trading dates on its own calendar. A rolling point needs at least 10 valid simple daily returns. Volatility is sample standard deviation times √252. Beta uses same-day portfolio/S&P returns in the display currency and is unavailable with fewer than 10 pairs or zero S&P variance.
- An index return requires an actual close and resolved FX valuation on its own date. An unavailable valuation yields no return and leaves the last valid valuation in place; the next valued own-calendar day returns against that last value (100, unavailable, 120 → 20%). A bounded as-of FX rate may mark a valuation as carried while remaining resolved; that mark alone does not discard the return.
- `GET /portfolio/risk` accepts repeatable `benchmarks` codes, removes duplicates in first-seen order, and returns matching `benchmark_vols` in that order. An omitted or empty list returns no benchmark series. S&P 500 returns are computed once and shared by Beta and an optionally selected S&P series. The endpoint returns status and `null` for unavailable values, never a fabricated zero. Window dates and sample counts are exposed separately for each line. An empty holdings list does not suppress independently computable benchmark volatility (owner clarification, 2026-09-24).
- Fewer than 10 valid portfolio samples makes portfolio volatility and Beta unavailable while a sufficiently sampled index can still return its own value and points. Risk follows its questionnaire or insufficient-sample branch. Deviation remains based on current valued holdings and a submitted questionnaire; historical sample count does not gate it.

## Current holdings and questionnaire

`compute_portfolio` supplies the same valued holdings used by the Overview breakdowns. Manual valuation share is the valued non-cash manual and wealth-management value divided by all valued value, including cash. At 66% or more, personalized Risk reports `data_quality`; the chart, Beta, and Deviation remain independently available.

The stored `user_investment_context` row, rather than frontend form defaults, establishes a submitted questionnaire. `risk_appetite` sets the tolerance thresholds and Deviation target. `horizon=SHORT` or `objective=PRESERVATION` lowers both Risk thresholds by five percentage points, subject to the 10%/20% floors. Deviation uses valued risk-asset share, individual-stock share only for INDEX style, and non-cash value outside selected markets. It does not read free text or infer unrecorded history.

The thresholds are named constants in `backend/app/services/portfolio_risk.py`; there is no configuration or admin surface. The exact initial values and boundary examples are in issue #551 Design D3 and D7.

Users see "Within your stated range", "Near the edge of your stated range" and "Above your stated range" for the unchanged Risk enums `within`, `caution`, `exceeds` (#866).

## UI and scope

`risk-panel.tsx` fetches the endpoint for the Overview display currency and a page-local multi-selection of benchmarks (default S&P 500; empty allowed). During a refetch the selector is disabled and stale results are hidden. The five rounded, gapped Beta arcs cover −1..3 in equal 0.8-wide segments (green, violet, gold, orange, rose). An outer accent triangle marks clamped portfolio Beta; an inner grey triangle fixed at β=1 marks S&P 500. The centre shows the true two-decimal value or insufficient-sample state. Risk uses a three-segment green/gold/rose bar; Deviation uses a symmetric rose/gold/green/gold/rose bar. Both use a down-pointing triangle above the current segment and omit it when no result exists. The chart draws every available selected benchmark even when the portfolio is insufficient. Its legend and disclosure name every selected series; a single chart-level insufficient-sample message appears only when no series can be drawn.

The chart uses a numeric time axis and passes each line its own dated points. Calendar differences create no artificial null rows or fragments. Real data gaps are not specially rendered: a line spans them at their actual time spacing. If explicit gap breaks become necessary, issue #553 Exploration records option (b): return nullable volatility points for uncomputable days and let Recharts break the line natively. The gap representation remains unchanged. Axes use the Performance chart’s 12 px muted ticks, no tick or axis lines, up to six separated x-axis dates, and a 48 px y-axis. Portfolio and benchmark lines use the shared Performance colours and widths 2.5 and 1.5. Date and percent axes and the hover tooltip make the values readable; each tooltip row uses that line's latest point on or before the hovered date and marks an earlier point "as of" its own date.

The three equal fixed-height cells show explanations in overlays, including a data-state reason when a metric is unavailable. Beta's gauge arcs remain visible without a value or needle. Explanations are translated descriptions, with no per-user answer or holding facts. The three locale catalogs carry all user-facing text. The panel is descriptive and makes no trading recommendation.

No migration, capture task, provider fetch, backfill, persisted selection, report change, or production data operation is part of this mechanism.

## Logged-out homepage preview (issue #557)

The logged-out homepage shows a static risk preview at the top of `#product-previews`, before the Portfolio overview preview. A risk-focused get-started block follows it. The preview is composed in `frontend/src/app/_components/home-risk-preview.tsx` from fixed sample data in `home-risk-sample.ts`. It makes no request to `GET /portfolio/risk` and shows no benchmark selector or account-specific disclosure lines.

The preview reuses the gauge, bar, cell, tooltip, colour, and formatting declarations **exported** from `frontend/src/app/portfolio/_components/risk-panel.tsx`. `RiskPanel` itself was deliberately left unrefactored: the product owner withdrew an earlier plan to extract a shared view. The homepage re-declares only the volatility chart's Recharts JSX, using the same axis layout, line, and tooltip settings; the X-axis tick format is the one intended difference, noted below.

Keep this coupling in mind:
- Renaming or changing the props of those exported components also affects the homepage.
- A visual change to the live chart JSX in `RiskPanel` has to be mirrored in `home-risk-preview.tsx`.
- The preview's X-axis uses `formatFullDate` because it is a fixed historical sample (#862), while the signed-in panel keeps `formatAxisDate` on user data. This difference is intended.

The homepage copy is i18n-keyed under `home.productPreviews` (`riskHeading`, `riskBody`, `riskCtaHeading`, `riskCtaBody`).

`risk_thresholds` and `risk_answers_valid` are shared with Jade tail risk (issue #718); Overview Risk output and warning behavior are unchanged.
- 2026-12-24 (#938): Added a plain prompt and `/questionnaire` link directly below the three-cell grid in `risk-panel.tsx` whenever `risk.status` or `deviation.status` is `no_questionnaire` (`portfolio.riskPanel.questionnairePrompt` / `questionnaireLink`).
