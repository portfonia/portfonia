# Portfonia — Agent Guidelines

AI-facing guidance for agent tooling working in this repository.
Rules only. Background, incidents and the longer wording condensed on 2026-12-29 are
in `docs/playbooks/claude-md-sections-20261229.md` (lookup only; this file wins).

## No over-engineering (MANDATORY, 2026-09-18)

Requirements analysis, design and implementation stop at "sufficient for the
actual, current requirement". This applies to every Ring and every agent or
harness working in this repo.

- Before adding a check, layer, table, service or config setting, name the
  concrete requirement it satisfies. "Good practice" and "more correct" are not
  requirements. If there is none, do not add it.
- When unsure whether something is required, ask the product owner instead of
  defaulting to the more defensive option.
- This does not license skipping the hard requirements stated in this file
  (layer-3 rule, encryption at rest, worktree/PR flow).
- **Why**: #515, an unrequested Origin check broke the first production use of
  its feature; #473, an isolated-service architecture was reversed the same day.

## Time Handling (MANDATORY)

Every date/time default is NYSE/ET (`America/New_York`), never the process's
system clock, unless a scenario explicitly needs a market's own local session
(`app/core/timezones.MARKET_TZ`).

- Use `app.core.timezones.today_et()`, or `datetime.now(tz=ET)` for a timestamp.
  Never bare `date.today()`, `datetime.now()` or `datetime.today()`.
- Production host and containers also run with `TZ=America/New_York`. That does
  not replace the code convention.
- **Why**: #494, a UTC container clock labelled every daily snapshot a day late.

## Public surfaces stay in sync with the product (MANDATORY, 2026-10-12)

Any change to behaviour, coverage, cadence, pricing, limits, data sources, formulas
or UI updates, in the same PR and in all four locales, every surface outside the
paywall that describes or samples it (inventory and procedure:
`docs/playbooks/documentation-governance.md`, "Public surface sync"). Public sample
figures trace to real market data, a product formula or a verified public event,
and a constructed sample never claims to be a real report. **Why**: issue #741.
**How to apply**: every issue Design ends with "Public surfaces affected:" (each
surface and its change, or "none"); reviews check it against the diff.

## User settings are agent-ready (MANDATORY, 2026-12-31)

An issue that adds or changes a setting the user can change on the website states in its Design how an agent reads it, changes it and is guided to the next step, or why agents cannot change it. API responses carry the current state and `next_steps`; `llms.txt` holds entry points and principles, `agent.md` the parameters. **Why**: #979, #980.

## Where to find current state

This file holds **conventions and mechanisms**, not a project status board.

- **Open bugs, requests, and technical debt**: GitHub issues, `debt` /
  `bug` / `enhancement` labels (see "Issue Tracking" below — everything new
  gets an issue first).
- **Ring stage, recent session summaries, running progress**: Obsidian
  `Hermes/Portfonia/` project log.
- **Build/test status, HEAD commit**: `git log`, `pytest -q`, `mypy .` —
  always run these rather than trusting a written-down snapshot.

## System conventions (current behavior, not status)

| Item | Value |
|------|-------|
| LLM model | OpenRouter, split by call shape. Structured/JSON (holdings parsing) = `STRUCTURED_LLM_MODEL` (`openai/gpt-5.6-luna`, `reasoning_effort=none`, `data_collection=deny`). Non-Jade Pass 2 + analyze regenerate = `PRIMARY_LLM_MODEL` (`anthropic/claude-haiku-5.5`, `reasoning_effort=medium`, `data_collection=deny`, unpinned, #793). Translation = `LOW_COST_LLM_MODEL` (`openai/gpt-6-luna`, `reasoning_effort=none`, `data_collection=deny`, flex tier with one standard-tier fallback, #793). Jade Pass 2 + analyze regenerate = `JADE_PASS2_MODEL` (`anthropic/claude-haiku-5.5`, `reasoning_effort=high`, `data_collection=deny`, unpinned, #725). No BYOK. *Full reasoning in `docs/playbooks/llm-and-data-handling.md`.* |
| Infrastructure | Homebrew PostgreSQL@16 + Redis (native, not Docker); `make infra-up` not needed |
| **No local app runtime (2026-08-10)** | Do **not** start `uvicorn`, `celery worker`, `celery beat` or `next dev` on the development Mac. Homebrew Postgres/Redis run only as backing services for `pytest`; seeing a change work means a production deploy. **Exception (product owner, 2026-12-07)**: the headless Linux agent host may run the backend and the standalone frontend for verification, driven by a headless browser against the owner's test account, with inert placeholders for paid LLM/search/email keys (runbook: the owner's private playbook `oci-nas-portfonia-local-verification.md`). Paid calls still need per-run budget approval. |
| Output language | Reason in EN, render in `output_lang` through a translation pass. Glossary and forbidden renderings: `backend/config/i18n_glossary.yml`; `en` = no-op. The language is the recipient's own `users.locale` (`VALID_REPORT_LANGUAGES = ("en", "zh", "zh-Hant")`); `Settings.OUTPUT_LANG` is only the fallback for an unresolved user (#308, #642). |
| Report statuses | `success` · `skipped` (quiet day, still emails heartbeat — EXCEPT a short manual quiet window: `session_node="manual"` + <2h span + 0 news + 0 anomalies suppresses the heartbeat as a same-day re-run artifact) · `needs_review` (compliance scan hit, NOT emailed) · `failed` · `in_progress` |
| Report title / email subject | `Portfonia <Holdings Briefing> — YYYY-MM-DD HH:MM ET` (title timestamp from `period_end`; the zh-Hans render substitutes the `report_glossary` term for "Portfonia Holdings Briefing" from `i18n_glossary.yml`); no "Intelligence" wording, or its zh-Hans equivalent (`forbidden_renderings` in the same file), anywhere. |
| Holdings model | `market` + `broker` are user-declared fields; `position` preserves book order. **§1 groups by `broker` (rendered as "Custodian" — zh-Hans term in `i18n_glossary.yml`'s `report_glossary`)** in that order with per-institution subtotals; cash sits inside its institution, broker-less rows fall into "Other". `position` is set on confirm (append = max+1, replace = 0..n), single-row `POST /holdings`, and `PATCH /holdings/reorder`. |
| Holdings upload | Async, not a single blocking request: see [Holdings pipeline](docs/mechanisms/holdings-pipeline.md). |
| Re-render | `regenerate_report(mode=render\|analyze)` rebuilds from stored `report_inputs` without re-fetching; `POST /admin/users/{user_id}/reports/{report_id}/rerun`. render = token-free, analyze = Pass 2 only. |
| §1 / distribution / §4.1 classification dimension | **`asset_class`** (taxonomy: [Compliance and classification](docs/mechanisms/compliance-and-classification.md)), not `sector` or `asset_type`. `sector` is retained ONLY for forward-event relevance mapping; never reintroduce it into §1/distribution/§4.1. Every `Holding` has an `asset_class` (default `STOCK`), so `by_asset_class` has no "Other" fallback. |
| Tests must mock external notify calls | `send_ops_alert`, `create_bug_report`, `send_report_email` and `send_subscription_notice` are mocked by the **autouse** fixture `_no_external_notifications` in `app/tests/conftest.py`; `send_admin_alert_task.delay` by `_rate_limit_memory`. Add any new notify call there; never rely on individual tests to patch it (a gap once sent 42 real emails). |
| Identity | Request identity is `Depends(current_principal)` only: bearer token verified against hosted Auth JWKS (**no `JWT_SECRET`**), then `users.auth_subject` + `status=active`. Missing, forged or unknown `sub` → 401, **no auto-insert**. Sessions: 15-minute rolling idle timeout and 8-hour absolute cap, or a 30-day rolling idle window when `user_sessions.remembered` is set; revoked rows get 401 at once. Ops `/admin/*` uses a separate bearer (`ADMIN_API_TOKEN`). Details: [Identity and auth](docs/mechanisms/identity-and-auth.md). |

Every Beat entry must declare an explicit boolean in `API_QUIET_BEAT_ENTRIES`; heavy means LLM/paid API calls or measured runtime over one minute, and every new or changed entry must state its value in the issue Design for product-owner confirmation.

### Mechanism deep-dives

One line per document. Read the linked file before touching that area of the
code; it holds the full implementation record (root cause, design tradeoffs,
review provenance, per-issue history). **Keep each line to the subsystems the
file covers: record issue-by-issue changes in the mechanism file, never here.**
The per-issue index text that stood here until 2026-10-21 is archived in
`docs/playbooks/mechanism-index-legacy-20261021.md` (lookup only).

- [Capture and reporting](docs/mechanisms/capture-and-reporting.md) — capture nodes and report windows (ADR-002), per-user cadence and language, async Ops generation, web report history, instrument news collection, intel deepening and paid usage, Exa/sector slots, related-company links and the weekly name check, report-time intelligence reads (L1/L2/L3 shared analysis removed), Pass 2 material, FX coverage and per-pair `fx_rates_as_of`, multi-market capture, price-fetch fallbacks, fund NAV/China ETF fallbacks, operational event log. `lxml` stays installed although no code calls `get_earnings_dates`.
- [Report content and email](docs/mechanisms/report-content-and-email.md) — §4.2 anomaly table, confidence labels, technical position page, forward calendar, theme-anomaly weighting, email HTML/text rendering and List-Unsubscribe, single-language footer, §3 proportionality check.
- [Report generator refactor](docs/mechanisms/report-generator-refactor.md) — `report_generator.py` module split.
- [Macro coverage continuity](docs/mechanisms/macro-coverage-continuity.md) — §2 eligibility, overview+anchor+updates composition, `macro_coverage` table, regenerate semantics.
- [Macro keywords](docs/mechanisms/macro-keywords.md) — theme pool; bare single-word keywords false-fire, always qualify.
- [News dedup](docs/mechanisms/news-dedup.md) — `news_surfaced` ledger, per-user uniqueness, capped-window backfill.
- [LLM reliability](docs/mechanisms/llm-reliability.md) — `LLMErrorCode`/`ErrorPolicy`, same-day windows, Pass 2 completeness guard, retry/backoff, resumable retry.
- [Compliance and classification](docs/mechanisms/compliance-and-classification.md) — forbidden-vocab scan and ops alerting, `asset_class` taxonomy and thresholds, fund NAV classification, leverage multiplier, leveraged-product registration and detection. **The scan has a known structural limit: read its "Known limitation" note before opening an issue for the next false positive/negative.**
- [Holdings pipeline](docs/mechanisms/holdings-pipeline.md) — async upload, encryption at rest, domain CHECKs, accounts/`user_id` FKs, single-row CRUD and confirm modes, Portfolio overview and exports, overview email, per-user currency, `watch_tier`, holding change history.
- [Instrument symbols](docs/mechanisms/instrument-symbols.md) — shared ticker/market normalization; no per-ticker special cases.
- [Portfolio performance](docs/mechanisms/portfolio-performance.md) — snapshot tables, approximate EOD TWR, tracking start, benchmark/FX backfill, capture durability (outbox), capture-health alert and FX live quotes, allocation history, gap connector, snapshot export API.
- [Portfolio risk](docs/mechanisms/portfolio-risk.md) — volatility, Beta, questionnaire-relative Risk and Deviation. The logged-out homepage preview re-declares the panel's chart JSX: mirror changes to `risk-panel.tsx` exports or chart settings there.
- [Jade tools](docs/mechanisms/jade-tools.md) — holdings replay, tail risk, stress scenarios, style exposure, custom reference and tracking (`/jade/tracking`), rebalance and what-if, guide pages, Agent reads, public sample demo.
- [Agent API](docs/mechanisms/agent-api.md) — personal tokens, limits and quiet windows, audit, report/intelligence/technical pulls, notices and revocation, holdings management on every active plan, change history and rollback, Jade risk reads, large-change alerts, public OpenAPI schema.
- [Identity and auth](docs/mechanisms/identity-and-auth.md) — account activity log, JWKS auth and `current_principal`, idle timeout and absolute lifetime, client idle-expiry, signup/invite anti-abuse, forgot password, questionnaire, analysis framework, Profile and `GET /me`, waitlist and invitation letters (automatic daily sends), referrals, Ops user directory and hard purge, self-service deletion.
- [Email verification](docs/mechanisms/email-verification.md) — verification core and Ops API, signup hook, report unsubscribe, verified-recipient gating.
- [Credit ledger](docs/mechanisms/credit-ledger.md) — balances, append-only ledger, purchases/refunds, purge protection, relinquishment, referral rewards and clawbacks.
- [Subscription](docs/mechanisms/subscription.md) — plans and charges, cancel/resume/unsubscribe, scheduled lifecycle, account retention, Daily Advanced, Jade tier and offers.
- [Payments and legal copy](docs/mechanisms/payments-and-legal-copy.md) — Paddle checkout, webhook crediting, refunds, Pricing comparison and legal pages.
- [Frontend chrome](docs/mechanisms/frontend-chrome.md) — shared `SiteHeader`, menus and locale switcher, onboarding flow, public SEO pages and locale URLs, Jade page and logo, calculating overlay, light and dark themes.
- [Admin surface](docs/mechanisms/admin-surface.md) — `/admin/*` token auth, scoped agent tokens, rotation and audit logging.
- [Backup and ops](docs/mechanisms/backup-and-ops.md) — daily `pg_dump` to object storage, restore drills, container instance-principal IMDS SNAT dependency, spend and host-resource observability.
- [SEO monitor](docs/mechanisms/seo-monitor.md) — weekly read-only `tools/seo_monitor/` job (live-site rules, Search Console, Bing, filtered public-site access log), finding lifecycle and run status, report outputs.
- Playbooks: [documentation governance](docs/playbooks/documentation-governance.md) (incl. public surface sync), [full-context review](docs/playbooks/full-context-review.md), [git and review identities](docs/playbooks/git-and-review-incidents.md), [LLM and data handling](docs/playbooks/llm-and-data-handling.md), [regression notes](docs/playbooks/regression-notes.md), [testing notes](docs/playbooks/testing-notes.md).

## Language Policy (MANDATORY)

- **All repository content is English**: code, identifiers, comments, commit
  messages, PR descriptions, issue text, README, `docs/`, ADRs, tests, filenames
  and indexes. Do not embed Chinese note titles or paths.
- **Obsidian project documentation is Chinese**, and so is conversation with the
  product owner unless the owner asks otherwise. A handoff prompt for a new
  session is written in Chinese and tells that session to converse in Chinese.
  None of this relaxes the English-only rule for the repository.
- **In-product strings are i18n-keyed**, never hardcoded in any single language.
  UI locales: `en`, `es`, `zh-Hans`, `zh-Hant`. Spanish and Traditional Chinese
  shipped without native review by owner decision; do not re-gate them. Spanish
  is UI-only: those users get English reports, emails and exports.
- **Report languages are separate from UI locales**: stored codes are `en`, `zh`
  and `zh-Hant`, driven by `users.locale`. Traditional reports are converted by
  `app/services/zh_hant.py` after both compliance scans run on the Simplified text.
- **Non-English text is allowed only in these places**, and
  `i18next/no-literal-string` enforces it for UI code:
  `frontend/src/locales/*.json`; `backend/config/i18n_glossary.yml` and
  `config/zh_hant_terms.yml`; the copy dicts in
  `backend/app/services/email_sender.py` (`_VERIFICATION_EMAIL_COPY`,
  `_INVITATION_LETTER_COPY`, `_HOLDINGS_CHANGE_ALERT_COPY`,
  `_API_ACCESS_NOTICE_COPY`, `_EMAIL_RECIPIENT_NOTICE_COPY`,
  `_ACCOUNT_EMAIL_CHANGED_COPY`, `_NEWS_FLASH_COPY`, `_ACCOUNT_RETENTION_COPY`); the unsubscribe page copy in
  `backend/app/routers/invitation_letters.py`; and the `_RULES_ZH*` /
  `_EXAMPLES_ZH*` tables in `backend/app/services/holdings_export.py`.
- Holdings and portfolio exports take an optional `locale` query param (the UI
  locale) that overrides the `users.locale` fallback.
- Adding a locale: `frontend/src/locales/README.md`.

## Product Boundary (NEVER VIOLATE)

Portfonia is a **software tool**, not an advisory service.

### Three-layer output rule

AI-generated content stops at layer 3. Layer 4 is a hard prohibition.

```
Layer 1  What happened                       (pure fact)
Layer 2  How it relates to your holdings     (contextual mapping, no judgment)
Layer 3  Signals worth watching              (point to observation, not action)
─────────────────────────────────────────────────────────────────
Layer 4  What you should do                  (FORBIDDEN — never emit)
```

### Forbidden vocabulary in any AI-generated output

`recommend`, `should`, `buy`, `sell`, `hold`, `reduce`, `increase`, `exit`,
`stop-loss`, `target price`, `will rise/fall to`, `entry point`, `oversold`,
`overbought`, `strong buy`, `bullish/bearish rating` — and their equivalents
in any other language. This is the prompt-side rule (the model's own voice
must never use them); the output-side scan backstop below is narrower for
several of these — see "Output-side backstop" for which ones stay a bare
block vs. a context-aware/third-party-attribution-aware scan vs. dropped
entirely as Layer-3 observation vocabulary.

### Compliance scaffolding

- Disclaimer text is injected at the **template layer**, not by the model, in the
  report's own `output_lang` only. There is one disclaimer, in the footer. The body
  carries no per-sentence suffix and no provenance tags (`[S#]` and the legacy
  markers); `_strip_markers` removes any that slip through.
- The layer-3 rule and the vocabulary blacklist are part of the system prompt for
  every report and Q&A flow. Do not move them to user-tunable prompts.
- **Output-side backstop**: the generated body (never the template footer) is
  scanned by `_scan_forbidden_output`. A hit sets `needs_review` and **suppresses
  email**; the content is kept for inspection, never delivered.
- The scan is deliberately narrower than the prompt blacklist. `recommend*`,
  ratings and price forecasts are aware of third-party attribution (#375, #443);
  `reduce exposure`, `increase position` and `stop-loss` need a directive context;
  `entry point`, `target price`, `oversold` and `overbought` are prompt-only.
  Every term stays in the prompt blacklist.
- Change patterns only through the shared builders `_directive_pattern()` and
  `_own_voice_or_bare_assertion()` in `forbidden_vocab.py`, after reading
  [Compliance and classification](docs/mechanisms/compliance-and-classification.md).

### Known-fixed bugs worth remembering (regression notes)

*Full incident history for every item below: playbook `docs/playbooks/regression-notes.md`.*

- **Fund NAV lookup**: `compute_portfolio` must look up price data with
  `captured_closes.get(h.ticker or h.fund_code or "")` — fund code-only
  holdings have no `ticker`, and `capture_fund_navs` stores NAV in
  `price_snapshots` keyed by `fund_code`. A ticker-only lookup silently drops
  every fund holding into `stale_tickers` — since #295 the row stays visible
  in §1 as `[price unavailable]` but is excluded from every aggregate (issue
  #1)
- **Sector backfill on re-upload**: `confirm_holdings` must call
  `backfill_sectors()` after commit — re-uploading holdings clears all rows,
  and `sector` is otherwise only populated by `POST /admin/portfolio/refresh`
  (moved from `POST /portfolio/refresh`, removed, in issue #129 checkpoint B2)
  or the scheduled capture tasks.
- **Next.js Turbopack + multipart**: Turbopack's `rewrites()` fails on
  `multipart/form-data` POST (ECONNRESET at proxy). Upload routes need a real
  Next.js API Route (`route.ts`) that manually forwards to the backend.
- **`frontend/public/` must stay non-empty** (issue #100/#101): git doesn't
  track empty directories, and `frontend/Dockerfile`'s runner stage copies
  it verbatim — a missing directory fails the Docker build (not `next
  build`/`bun run dev`, which don't care). Keep at least one tracked file
  there (`.gitkeep` is fine) even after removing every real asset.
- **Frontend has exactly one lockfile (`bun.lock`)** (issue #227/PR #255) —
  never reintroduce `package-lock.json`; `frontend/Dockerfile` runs `bun
  install --frozen-lockfile`, no separate lockfile-sync step needed.

## Architecture

| Layer | Choice |
|-------|--------|
| Frontend | Next.js + shadcn/ui. **Package manager is `bun`, exclusively — never `npm`/`npx`/`yarn`/`pnpm`, anywhere** (local dev, CI-equivalent gates, Dockerfile build) — reaching for `npm install`/`npm ci` even once caused three separate production deploy failures before issue #227 fixed it (full history: playbook `docs/playbooks/regression-notes.md`). |
| Backend | Python FastAPI |
| Database | PostgreSQL, self-hosted in Docker on the production VPS (not Supabase-managed — decided 2026-08-05 to cut hosting complexity). Supabase is used for **Auth only**. |
| Task queue | Celery + Redis |
| LLM | Pluggable (Claude / DeepSeek / etc.) — keep provider-swappable |
| Local dev | Homebrew PostgreSQL 16 + Redis (native), used only to back `pytest`'s real-Postgres tests — the app itself does not run locally anymore (see System conventions table). Colima serves this project's local development and testing, mainly on-demand Docker builds; it is normally stopped (see Quality Gates). |
| Production | Self-hosted on a free-tier cloud VM, Ubuntu 24.04 LTS. Provider, region, instance identifier, and IP are deliberately **not tracked in this repo** — see Obsidian doc below. |

### Three-layer deployment flow (MANDATORY)

Full step-by-step procedure — SSH/`systemd-run` launch, dropped-connection
handling, health-check verification, the required-`Settings`-field gate
before `docker compose up --build`, the stale-transient-unit fix, and the
separate smaller "env-only sync" procedure for a config-only change with no
code change — lives in [`docs/deployment.md`](docs/deployment.md). Read it
before running any production deploy or `.env` rollout; production server
specs (provider, region, instance name, IP, SSH user, remote paths) are
**never** in this repo — see Obsidian `Hermes/Portfonia/Portfonia
Environment Config.md`.

The one hard rule that governs every action there: code authority is
**local → Git only**. Never edit code on the production server, never `git
commit` there, never use it as a sync hub between machines — its only
legitimate local state is `.env` (uploaded via `scp`).

## Secrets and Configuration

- `.env` files are **never** committed. API keys are loaded from `.env` only:
  never hardcoded, logged or echoed in error paths.
- **`.env.local` is untracked and per-worktree**: a key added or renamed in a
  worktree does not reach the main checkout. Copy the edit over by hand before
  removing the worktree; a missing key reads as `None` and fails silently (#56).
- **A fresh worktree has neither `.env.local` nor `backend/venv`.** Symlink
  `.env.local` from the main checkout and run tools with the main checkout's venv
  by absolute path, from the worktree's `backend/` directory:
  `<main checkout>/backend/venv/bin/python -m pytest -q` (also `mypy .`,
  `ruff check .`, `ruff format --check .`). The main checkout is
  `/Users/garyj/Portfonia` on the Mac; elsewhere use that host's own path.
- **Local Python** is uv-managed CPython 3.12.7 (`.python-version`). Do not use
  pyenv; the old venv and pyenv directories are backups only.
- Test code never reads or writes the developer's real home directory. Honor a
  project-scoped env var (e.g. `PORTFONIA_HOME`) and default to a temp dir.
- **Never commit a traceable production infrastructure identifier**: no real IP
  address, cloud provider or region, instance name or ID, SSH username or remote
  path, whether or not the repo is public. The specs live only in the private
  Obsidian ops doc. *Incident: `docs/playbooks/git-and-review-incidents.md`.*

## Data Handling

- User holdings are sensitive. Encrypt at rest. **Never** include raw user
  holdings in training data, LLM fine-tuning datasets, or third-party logs.
- When sending holdings to an external LLM, scope the payload to what the
  current report needs. Do not attach the full portfolio history "just in case".
- **Scheduled intelligence isolation (enforced):** collection and paid
  deepening run in the scheduled intel slot. The report path reads only
  URL-free accepted bodies linked to the requesting user's identifiers and
  macro themes; it performs no outbound search and no collection LLM call.
- **Every LLM call uses `data_collection=deny`, with no exception.**
  Issue #793 supersedes the #78 translation exception and #477 fallback.
  *Full reasoning: playbook `docs/playbooks/llm-and-data-handling.md`.*
- Market data: cache same-day, same-symbol queries. yfinance is the default
  source; treat rate limits as a real constraint when adding new query paths.
- FX rates: pull once per day into the FX table; all valuation reads from that
  table. Do not call the FX source from request paths.

## Quality Gates (run BEFORE pushing)

While working, run only the tests for what you changed. Run the full gate once,
before pushing; do not repeat a gate that already passed on the same code.

```bash
# Backend (FastAPI / Python)
ruff format .            # 1. fix formatting
ruff check --fix .       # 2. fix lints
mypy .                   # 3. types
pytest -q                # 4. tests

# Frontend (Next.js)
bun run lint:fix         # 1. eslint --fix (the only frontend auto-fixer)
bun run typecheck        # 2. tsc --noEmit
bun run test             # 3. tests
bun run build            # 4. production build (MANDATORY for any frontend code change)
```

| Diff | Gate |
|------|------|
| Docs only (`docs/`, `CLAUDE.md`, `AGENTS.md`) | None. Say `docs-only` in the PR body. |
| Backend code | The four backend steps. |
| Small frontend change: styles, icons or copy only, not data, sign-in, payments or dependencies | `lint:fix`, `typecheck`, the test files covering the changed components, one `build`; browser screenshots for a layout change. Name the tests in the PR body. |
| Any other frontend change, or any doubt about the tier | The four frontend steps. |
| `frontend/public/`, a `Dockerfile` or `docker-compose.yml` | Also a real `docker compose build`; nothing else exercises that path. On the Mac, `colima start` first and `colima stop` after, pass or fail. |

- `bun run build` needs `NEXT_PUBLIC_SUPABASE_URL` and
  `NEXT_PUBLIC_SUPABASE_ANON_KEY` set (placeholders are enough). State the result
  in the PR body, and put this step in every implementation prompt given to
  another agent (#646 passed everything else and failed at deploy).
- Zero lint warnings, format clean, no `any` / `Any`, no non-null assertions, no
  unused exports.

## CI-First Protocol (MANDATORY)

PR CI (`.github/workflows/ci.yml`) is one `ruff` job on pull requests touching
`backend/**` or the workflow file. Other PRs report no checks, which is expected.
The local quality gate is the real gate.

After every `git push`, poll about every 30 seconds until every check run is
`completed` (REST only):
`gh api repos/portfonia/portfonia/commits/<head-sha>/check-runs --jq '.check_runs[] | {id, name, status, conclusion}'`

- **Red**: read the log with
  `gh api --allow-escape-sequences repos/portfonia/portfonia/actions/jobs/<check-run-id>/logs`,
  fix the root cause locally, commit and push again. Never retry blindly.
- Do not declare a task done or move on while CI is red or still running.
- **Verifying a reported merge is not re-running the gate**: check
  `gh api repos/portfonia/portfonia/pulls/<n> --jq '{state, merged, merge_commit_sha, merged_at}'`,
  `git pull --ff-only`, and spot-check the diff against the issue's Design. Re-run
  the gate only with a specific reason (a rebase or resolved conflict after it ran,
  or an explicit request).

## Branching

- **Every repository change starts in a separate git worktree on a task branch and
  goes through a PR**, including configuration, documentation and agent
  instructions. The main checkout stays on `main`, clean; switching branches there
  is not isolation. Preserve unrelated user work. Recovery: AGENTS.md.
- **Merging into `main` requires the product owner's explicit, real-time approval
  in the current conversation.** A green gate, a passed review, or an issue that
  says "implement and merge" is not that approval. Finish a PR with "ready to
  merge?", not with a merge. Deployment is a separate approval. (#78/PR #79)
- Branch `feat/*`, `fix/*`, `docs/*` from `main` until `dev` exists; `hotfix/*` only
  for emergencies. `dev → main` promotion PRs use `feat:` or `fix:`.
- Delete branches after merge.
- **Stacked branches + squash-merge is a trap**: squash-merging A and deleting its
  branch auto-closes any PR based on it, with no recovery. Bring B up with
  `git merge main` (not `git rebase main`) and open a fresh PR. *Read
  `docs/playbooks/git-and-review-incidents.md` first.*

## Admin surface: API endpoint first, UI later (MANDATORY)

Any capability only the product owner uses ships first as an `/admin/*` endpoint
authenticated by an ops token. A management UI is optional and never a
prerequisite; having no UI is the intended tradeoff.

- Implementation, token rotation and audit logging:
  [Admin surface](docs/mechanisms/admin-surface.md).
- Endpoint reference: Obsidian `Hermes/Portfonia/Docs/Ops API Reference.md`. Update
  it in the same change that adds, modifies or removes an endpoint.

## Issue Tracking (MANDATORY)

- Every feature request, improvement and bug gets a GitHub issue before the work
  starts, even when it is fixed immediately. Fixed now: comment with commit hash,
  approach and verification, then close. Deferred: leave it in the backlog.
- Issue structure, design contract, scope discipline and how implementers handle
  gaps: `AGENTS.md`, for all issues and all agents. Keep design and validation
  proportional to the authorized problem.
- **GitHub access**: `gh api` REST endpoints only, never `gh auth login`,
  `gh issue`, `gh pr` or other porcelain. Writes use `GITHUB_TOKEN` from
  `.env.local` (verified as `portfonia`); reviews use `GITHUB_REVIEWER_TOKEN`
  (verified as `blacktomb42`), which is never used for issues, pushes or merges.
  Load only the token the command needs and never expose its value. *Procedure:
  `docs/playbooks/git-and-review-incidents.md`.*
- Obsidian access follows the host's global channel, see `AGENTS.md`.

## Reviews must be full-context, not diff-only (MANDATORY, 2026-09-15)

Any code review reads the governing docs and issue, traces the callers, writers,
readers, schema and transactions of the changed code, and separates PR-introduced
defects from pre-existing behavior. "Full context" is about what is read, not how
much is run: settle cross-boundary questions (empty input, idempotent re-runs,
rollback) by reading code first, and run a probe or real dependency only for a
concrete risk that reading cannot settle. A review prompt's own testing budget and
delivery method take precedence. Checklist: `docs/playbooks/full-context-review.md`.
Review approval never authorizes merge, deployment or a production data operation.

## Design sessions do not implement (MANDATORY, 2026-09-15)

A session whose task was writing/authoring an issue or design doc must not
pivot into implementing code in the same session — not directly, not via a
subagent — unless the product owner explicitly asks it to in that session.
A copy correction, a question, or an instruction to file an issue is not
that ask. Do not open a task worktree until it is. (2026-10-14, #763.)
Applies to every agent/harness working in this repo (Claude Code, Grok CLI,
Codex, or otherwise), not just one. A design session ends by handing off a
self-contained prompt (see any issue's own comments for what "implementable
without this conversation's context" looks like) to a separate
implementation session — it does not ask "want me to implement this now?"
and does not start writing code on its own initiative.

## Conventional Commits (MANDATORY)

Format: `<type>(<scope>): <description>`

| Type | Version bump | Use for |
|------|--------------|---------|
| `feat:` | MINOR | new feature |
| `fix:` | PATCH | bug fix |
| `perf:` | PATCH | performance |
| `feat!:` | MAJOR | breaking change |
| `docs:`, `style:`, `refactor:`, `test:`, `chore:`, `ci:`, `build:` | none | non-release |

Examples:
- `feat(reports): add cross-market FX-normalized valuation`
- `fix(ingest): handle yfinance rate-limit on HK tickers`
- `docs: clarify layer-3 boundary in prompt template`

## Releases

Releases are semantic-versioned and **manually triggered**: the owner runs
`.github/workflows/release.yml` (`workflow_dispatch`) once per deploy batch.
`semantic-release` derives the version from commit types since the last tag and
publishes a tag and GitHub Release, whose notes are the changelog. **Never** bump
versions, create tags or commit a changelog by hand. The workflow runs no tests.

## Code Standards

- **Python**: 3.11+, FastAPI, Pydantic v2, type hints required, `ruff` for
  lint + format, `mypy --strict` for types. No `Any` without justification.
- **TypeScript**: strict mode on. No `any`, no `!` non-null assertions, no
  unused locals/params (prefix with `_` only if intentionally unused).
- **No emojis in CLI output or server logs.** Use ASCII markers (`[OK]`,
  `[!]`, `[ERR]`, `[i]`). Emojis are fine in product UI copy and reports.
- Respect `NO_COLOR` for any terminal output.
- **Frontend contrast floor**: text at least 4.5:1 and non-text marks (chart
  series, focus rings, borders that carry meaning) at least 3:1, measured
  in each theme against the actual surface they sit on. Decline a review request that
  would go below the floor and record the ratio (see the full-context review
  playbook's "Recording review outcomes in the PR").
- Boundary validation: validate at system boundaries (HTTP handlers, file
  loaders, external API responses). Do not re-validate inside internal
  function chains — trust your types.

## Tests

- Unit tests live next to the code they cover.
- Integration tests hit a real Postgres (Homebrew Postgres 16 locally, not a
  mock). The whole point is to catch schema/migration drift.
- **Test DB isolation (issues #26/#27, PR #137)**: `session_test_db` creates
  `TEST_DATABASE_NAME` and migrates to head once per pytest session;
  `db_session` opens an outer transaction + SAVEPOINT; `alembic_cfg` uses a
  separate `MIGRATION_DB_NAME` so the revision walk can't drop the session
  DB; `SessionLocal` raises under pytest if `DB_NAME` isn't
  `TEST_DATABASE_NAME`. Both DB names are PID-suffixed (issue #152), not
  fixed strings — concurrent worktree test runs against the same local
  Postgres would otherwise drop each other's database mid-run. *Full
  reasoning: playbook `docs/playbooks/testing-notes.md`.*
- LLM prompt regressions: keep a small fixture of "input portfolio + expected
  shape of output" so prompt edits don't silently violate the layer-3 rule.
- Never let tests touch the developer's real home directory.
- **`caplog` sees nothing after the session migrate**: `alembic/env.py`'s
  `fileConfig()` disables any logger already instantiated before that
  point. Fix: `logging.getLogger("your.module").disabled = False` right
  before `caplog.at_level(...)`, scoped to the test file. *Full mechanism:
  playbook `docs/playbooks/testing-notes.md`.*

## Documentation

- `README.md` — short, user-facing intro, install, run.
- `docs/` — architecture, ADRs, runbook snippets. All English.
- [Documentation governance](docs/playbooks/documentation-governance.md)
  holds the project design-authoring and document-maintenance contract;
  `AGENTS.md` indexes it. Do not mirror this guidance into companion
  Obsidian configuration/design notes.
- Creating an Obsidian file requires the user's explicit authorization
  for that file. Updating documentation does not authorize creating a
  missing note or automatically synchronizing unrelated notes. Follow
  the authorized existing-document scope and the AGENTS.md rules.
- Update docs **in the same PR** as the code change that motivates them.
- API-level changes update `--help` text / OpenAPI schema / route docs in
  the same PR. Code and docs out of sync is a defect.

## Out of Scope (do not let scope creep pull this in)

Full product-scope decisions (what we deliberately don't build, and why)
live in Obsidian `Hermes/Portfonia/Portfonia Concept & Design.md` §1 + appendix — not
here, to keep this file to AI-actionable conventions rather than product
ideation. Quick check before any new feature: trade execution, tax/P&L
tracking, options/derivatives, price-only threshold alerts, social/sharing
features, and stock-pick-style recommendations are all explicitly excluded.

## When Principles Conflict

- **Compliance > everything**. A feature that must cross the layer-3 boundary does
  not ship.
- **UX > YAGNI** for user-facing surfaces, and **KISS applies to code and user
  journey**: fewer steps, options and modes by default.
- **Match engineering investment to this project's actual scale**, not to
  enterprise-SaaS reflexes. "Risk tier" or "blast radius" language does not justify
  an isolated service, database or auth handshake; a concrete, current threat or
  constraint does (#473).
- **This file constrains the agent, never the product owner.** State the concrete
  risk and an alternative, then act on the owner's explicit, real-time instruction.
  Never tell the owner that the project "forbids" something.
- **Before a destructive action** (dropping columns, `rm -rf`, force push): state
  the risk and check for dependants, e.g. `git branch -r --contains <sha>`.
  Work branched from a rewritten tip then needs
  `git rebase --onto <new-main> <old-branch-point> <branch>`.
