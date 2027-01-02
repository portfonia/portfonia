# Ring 1 stage B: analysis framework, identity seam, users/auth, frontend auth closure

### System default analysis framework — B1 (Ring 1 stage B, issue #129, PR #172)

The system-wide "house analytical stance" from `Portfonia Concept & Design.md`
§4.3 ("System Default Investment Philosophy") had sat as unimplemented prose since 2026-05-14 — the
real system prompt (`_COMPLIANCE_SYSTEM_PREFIX` + `_SHARED_BODY_RULES`) never
carried any product-specific investment philosophy, only compliance
constraints and structural writing rules. B1 closes that gap.

- **`config/analysis_framework.yml`** (`app/services/analysis_framework.py`
  loader) — English-only prose (reasoning layer, never surfaced to the
  reader), **hot-reloaded on every call** (same contract as
  `asset_class_config.load_asset_class_config`: an edit takes effect on the
  next report, no process restart), fails loudly on a missing file or an
  empty/missing `version`/`text` rather than silently degrading to a
  neutral framework. `version` is written to
  `report_inputs.analysis_framework_version` on every report (audit only —
  the full text is deliberately never stored, to keep it out of any future
  endpoint that reads `report_inputs`). Bilingual review record + the
  product owner's sign-off: Obsidian `Hermes/Portfonia/Analysis Framework
  Philosophy.md`.
- **Injection order is compliance -> framework -> shared body rules**, each
  layer explicitly subordinate to the one before it — `_build_pass2_system()`
  / `_build_assembly_system()` (`report_prompts.py` / `report_assembly.py`)
  compose this fresh on every call (issue #640 removed
  `report_assembly.py` and `_build_assembly_system()`; only the Pass 2
  composition remains). These became **functions, not module
  constants** — the pre-B1 `_PASS2_SYSTEM`/`_ASSEMBLY_SYSTEM` were frozen at
  import time, which would never pick up a config edit in a long-lived
  Celery worker process. Both called the same `load_analysis_framework()`
  (only `_build_pass2_system()` remains since issue #640) —
  one philosophy, not two hand-copied texts (this module has twice paid for
  that class of drift: PR #117's two CSS strings, PR #157's two
  `_FORWARD_WINDOW_DAYS`).
- **The framework only reallocates attention, never produces a directional
  claim** — it decides what earns space and how a time horizon frames
  significance; a self-limiting clause makes it explicitly subordinate to
  every evidence/directional-claim rule below it in the same prompt. Eight
  numbered items (time horizon, structural-evidence depth, portfolio-shape
  weighting, macro/geopolitical transmission, relevance-not-prevalence,
  condition-change-without-forecast, valuation-as-documented-relationship,
  trace-to-a-named-observable) plus that clause — full text and the
  Concept §4.3 mapping: Obsidian doc above.
- **`v1` -> `v2`** (2026-08-22, same PR cycle): after a real-report overlay
  comparison the product owner tightened items 1/2/3/8 — explicit defaults
  for session-scale price moves, a "trace to structural-position change"
  requirement for item 2, an explicit weight/evidence rebalance self-check
  for item 3, and named example phrases for item 8's "no generic closer"
  rule ("worth watching" etc. banned only standing alone). **A code-level
  automated version of the item-3 weight/evidence check (parse §3, score
  evidence strength, reject-and-retry) was explicitly deferred** — no
  evidence-strength scoring mechanism exists yet; tracked in issue #173.
- **§2 Macro Signals rewrite** (same PR, product owner's explicit ask):
  `_SECTION2_INSTRUCTIONS` (`report_prompts.py`) and the inline §2 block in
  `report_assembly.py` (removed by issue #640) changed from "cover every triggered macro theme
  under a rigid bold 'Impact on this portfolio' sub-heading with forced
  short/medium/long-term sub-bullets" to "select 2-4 themes with genuine
  evidenced change this period, write each as one flowing paragraph, let
  the analysis framework's own judgment decide space/time-horizon framing".
  A theme with no direct, concrete mapping to a held identifier does not
  earn its own §2 paragraph by default — at most an aside inside the
  relevant holding's §3 analysis. **Cross-report repetition avoidance is
  prompt-only today** ("don't restate at the same length report after
  report") — there is no persisted memory of what a previous report
  covered; a real fix needs a ledger analogous to `news_surfaced` (see
  below), tracked in issue #171.
- **`_PROMPT_VERSION` -> `f2-v7`** (`report_generator.py`) — the bump
  comment also documents that `f2-v6` was itself under-documented (PR #168's
  narrative-layer rewrite changed `_SHARED_BODY_RULES` without bumping this
  constant, the same class of gap PR #167 round 3 caught on
  `ASSEMBLY_PROMPT_VERSION`).
- **Provenance**: two rounds of independent code review (blacktomb42) —
  round 1 found 2 real bugs (`ASSEMBLY_PROMPT_VERSION` not bumped for a real
  contract change; the widened tech-breakthrough theme's bare `breakthrough`
  keyword and its Chinese-language counterpart firing on ordinary headlines),
  round 2 (after fixes) found 0 bugs.
  Merged squash `8287dd3`. Deployed to production 2026-08-22.


### Identity seam: current_principal + explicit user_id — B3 (Ring 1 stage B, issue #129, PR #181)

Before B3, "who is calling" was resolved three different ways, all
ambient: a bare `get_current_user_id()` call inside `routers/reports.py`'s
three read endpoints (invisible to FastAPI's `dependency_overrides`, since
that only intercepts `Depends(...)`, not a direct function call); a
`user_id: UUID | None = None` fallback inside `generate_report`/
`regenerate_report` that silently resolved to the dev user if a caller
forgot to pass one; and `email_sender.send_report_email` hardcoding every
recipient to `settings.DEV_USER_EMAIL` regardless of whose report it was.
B3 collapses this into two explicit channels so a later auth swap cannot
silently miss a call site. B4 filled `current_principal` with JWKS
verification (next section); the seam itself is unchanged.

- **`Principal` + `current_principal(request)`** (`app/core/deps.py`) is the
  one request-scoped identity entry point. Every identity-bearing route
  across `/reports/*`, `/holdings/*`, and `/portfolio/*` depends on it via
  `Depends(current_principal)` — B4 filled this function's body with JWKS
  verification; no call site changes. Locked by a structural test
  (`test_every_identity_bearing_route_depends_on_current_principal` in
  `test_identity_seam.py`) that iterates `app.routes`, added in review round
  1 after `holdings.py`/`portfolio.py`'s 6 endpoints were found still wired
  to the lower-level `Depends(get_current_user_id)` — that would have been
  a split-identity trap for B4: a JWT swap landing only in
  `current_principal` would leave those 6 routes serving `DEV_USER_ID`
  forever.
- **`generate_report`/`regenerate_report` require `user_id`, no fallback.**
  Structural tests ban ambient caller resolution and the retired
  `DEV_USER_ID` setting from application code outside tests. Issue #672
  renames that setting to required `ADMIN_ID`, a non-account root actor
  representing info@portfonia.com. Tasks may resolve this system actor;
  services receive `created_by` explicitly and never import routers or
  read `ADMIN_ID`. It is not a JWT principal or a `users` row.
  The sole owner-approved exception is the historical B4 binding branch
  exercised in the throwaway migration test database; persistent databases
  must not create an Admin account. Migration logic is unchanged.
- **`send_report_email` fails closed on an unresolved recipient**: no send,
  an ops alert, `email_sent_at` stays null — never falls back to
  `ADMIN_EMAIL` or any other default. A report belongs to a specific user;
  routing it anywhere else is still a leak, and one that would read as
  "delivered" in the logs, permanently masking the bug. Caller-side logging
  in `report_generator.py` was reworded from "email sent but state
  unconfirmed" to "email delivery not confirmed" (review round 1) — the old
  wording was accurate only for the pre-existing commit-failure case and
  became misleading once `False` also meant "recipient never resolved".
- **Provenance**: one round of independent code review (blacktomb42) — 0
  bugs, 3 suggestions (the `holdings.py`/`portfolio.py` split-identity gap
  above; the misleading email-sent log; missing cross-user 404 coverage on
  the `regenerate`/`send` write paths, closed with tests exercising the
  real functions rather than mocks) + 1 nit (the sparse-history backfill
  log line dropped the leaked ticker list but still had no `user_id`
  attribution — fixed by threading it through
  `_tickers_with_sparse_history`, which stays a global query; only the log
  line is per-user). 0 bugs did not trigger a second review round per this
  repo's standing convention. 957 tests passing. Merged squash `a06fc9c`.
  **Superseded by issue #194 / PR #197 (2026-08-25):** the sparse *check* is
  now this user's auto tickers; `price_snapshots` remains a global store.


### Users, invites, and JWKS auth — B4 (Ring 1 stage B, issue #129, PR #183)

B4 is the identity *source* behind the B3 seam. `current_principal` reads
`Authorization: Bearer`, verifies it locally against
`{SUPABASE_URL}/auth/v1/.well-known/jwks.json` (ES256/RS256 only;
`aud=authenticated`, `role=authenticated`), then looks up
`users.auth_subject` with `status == "active"`. **Settings has no
`JWT_SECRET`.** New hosted-Auth projects default to asymmetric JWKS, not
HS256; do not add a shared signing secret.

Dashboard names (2026): Publishable key → `SUPABASE_ANON_KEY` (alias
`SUPABASE_PUBLISHABLE_KEY`); Secret key → `SUPABASE_SERVICE_ROLE_KEY`
(alias `SUPABASE_SECRET_KEY`). An opaque `sb_secret_…` key is not a JWT —
admin HTTP calls send it on the `apikey` header only, never
`Authorization: Bearer` (`Invalid JWT`). Do not store the JWT signing
secret or the Supabase database password (business Postgres is self-hosted).

- **No auto-insert.** A valid token whose `sub` has no `users` row is 401.
  `get_current_user_id()` raises (`use Depends(current_principal)`). Until
  B5, identity is Bearer-only — do not parse a session cookie here.
- **`users` PK is ours**, not the Auth `sub`. Invite redeem is atomic
  (`UPDATE … WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at > now() RETURNING`).
  `POST /auth/signup` is backend-mediated; after Auth create succeeds, any
  later failure calls `delete_auth_user`. If that compensation call itself
  raises, `send_ops_alert` fires in addition to the log line (issue #225
  bug 2 — a failed compensation previously left only a stray log entry as
  the trace of the resulting orphan). The `except Exception` branch also
  tags its log record with `signup_failure_reason`
  (`invite_rejected`/`auth_provider_error`/`integrity_error`, issue #225
  bug 1) so auth-provider/DB faults are distinguishable from ordinary
  invite-rejection noise in monitoring — the client-facing message is
  unchanged for all three.
- **Seed bind** (ops token): `POST /admin/users/{id}/bind-subject`. Sets
  `auth_subject` only when it is still NULL. 409 if this row is already
  bound **or** another row already holds that `sub`; 422 for whitespace-only
  input. The B4 migration leaves the production seed row's `auth_subject`
  NULL on purpose.
- **Ops hard-purge** (issue #199, extended by issue #225, checkpoint B7, and issue #260): `DELETE /admin/users/{id}?confirm={email}` removes the `users` row and that user's own data, in `purge_user()`'s actual delete order (`news_surfaced`, `reports`, `holdings`, `accounts`, `upload_jobs`, `user_investment_context`, `email_verifications`), **and now also the hosted Auth account** — the previous "operator deletes it in the Supabase Dashboard" manual step is gone, closing the exact gap that produced a real production orphan (a `users` row cleaned up during 2026-08-25 UAT before this endpoint existed, leaving a live Supabase Auth account nobody found for two days). Auth deletion is sequenced strictly before any local delete and before `session.commit()`: a 404 (already gone) is treated as idempotent success; any other `AuthProviderError` aborts with `502` and touches nothing local, so a failed call is always safely retryable — never a half purge. Response gains `auth_deleted: bool`. When the local row is already gone but a matching Auth user remains (the orphan case above), the endpoint no longer 404s immediately — it looks the Auth user up by id and, if found, purges it directly (`confirm` compared against the Auth user's email); only when neither side has anything does it 404. Invites the user created are left unchanged (issue #676). Soft-delete via `users.status = "deleted"` is unused here. **Email-first sibling (issue #274)**: `DELETE /admin/users/by-email?email={email}&confirm={email}` removes the SSH+psql "resolve the email to a user_id first" step — both params are required and normalized, mismatch → `422`; a local hit runs the exact same guards/purge via the shared `_purge_local_user`, a local miss orphans to `get_auth_user_by_email` (GoTrue list endpoint does not filter by email — the helper passes the address as the substring `filter` param, pages through hits, and returns only an exact normalized-email match), with an `auth_subject` occupancy check before any Auth delete so email drift can't Auth-delete a live account. Full detail: `docs/mechanisms/admin-surface.md`.
  - **Cash-balance guard (issue #599)**: `_purge_local_user`, shared by the by-id and by-email routes, checks `credit_cash_balance != 0` (positive or negative, since #675) after the confirm checks and before any Auth delete. It returns 409 `user has a non-zero cash balance; settle it to zero first` without changing Auth or local rows. Existing confirm errors keep their precedence. Cash 0.00 with gift credit remains purgeable and ledger rows are flagged; the Auth-only orphan path is unchanged. Ops refunds or an explicit cash adjustment must reduce cash to zero before purge; there is no automatic zeroing in Ops purge. Self-service deletion uses the explicit relinquishment flow described below.
- **Ops user directory read** (issue #278): `GET /admin/users` is the read-only sibling of the two purge routes above — all query params optional, `require_ops_token` like every `/admin/*` route. `email` (optional) is exact-match after `_normalize_email` (strip + lowercase, same as signup; whitespace-only input normalizes to None and behaves like the param being absent); `status` / `report_cadence` filter on the `users` columns with the same hand-kept `Literal` validation as the cadence endpoint (out-of-set value → `422`); `limit` defaults 50, caps 200, `offset` pages the unfiltered/broad-filter case. Response is an array of `{id, email, status, created_at, report_cadence, auth_subject_bound, has_investment_context, holdings_count}` — a deliberately narrow summary shape, not the `PurgeUserOut` shape (read-only, no `deleted{}` block). **Why it exists (not a generic "list users for troubleshooting" surface)**: after issue #274/PR #275, the delete-by-email pre-delete confirmation policy (report `created_at`, whether questionnaire/investment-context data exists, holdings count; get human re-confirmation of the email) had no API to satisfy — it still required SSH+psql, the exact step #274 was built to remove. `auth_subject_bound` (=`auth_subject` non-NULL), `has_investment_context` (a `user_investment_context` row exists) and `holdings_count` (`COUNT(*)` on `holdings`) are exactly that policy's facts, exposed as one read-only query; the confirmation flow itself stays operator-side, out of this endpoint's scope.
- **`recipient_email(session, user_id)`** reads `users` (`delivery_email`
  else `email`); missing or non-`active` → `None`. Send stays fail-closed.
- **Invite creation checks `users.email` overlap** (issue #188, PR #219):
  email-bound `POST /admin/invites` → **409** when `users.email` already
  holds the normalized address (strip + lowercase; **no status filter** —
  the same predicate as `POST /auth/signup`). Both call sites share one
  lookup, `signup_email_taken` in `app/services/invites.py`; do not fork
  the query. Generic (`email` omitted) invites are unchanged. Redeem stays
  undistinguishable `InviteRejected`. Accepted race: a concurrent signup
  between check and commit still wins; `uq_users_email` is the backstop.
- **`active_user_ids`** is sourced from `users.status == "active"` but
  requires `EXISTS` a holding row — a fresh signup is not fanned out on the
  next M/W/F batch.
- **Public 422 must not echo `password`.** `SignupRequest.password` is
  `SecretStr`; Pydantic still puts the raw string in `"input"`. `main.py`
  redacts `password` fields on `RequestValidationError` after
  `jsonable_encoder(exc.errors())` so `ctx` stays JSON-serializable.
- **Caddy** reverse-proxies `auth.portfonia.com` to `SUPABASE_PROJECT_HOST`.
  Compose interpolation is `${SUPABASE_PROJECT_HOST:?required}` (fail-closed
  empty default).
- **Do not deploy B4 without B5.** Unauthenticated calls to `/holdings`,
  `/reports`, and `/portfolio` now 401. Before production: re-run
  `SELECT DISTINCT user_id` on the four tables (Ring 1-B design.md §6.7);
  put `SUPABASE_URL`, the two keys, and `SUPABASE_PROJECT_HOST` in the
  server `.env` (fresh values, never copied from `.env.local`); point DNS
  for `auth.portfonia.com`.
- **Provenance**: three independent review rounds (blacktomb42). Round 1
  Request changes (signup compensation too narrow, plus bind-subject /
  empty-book fan-out / JWKS network→401 / Bearer-only / CHECK names).
  Round 2 Request changes (bind-subject unique `IntegrityError` → 500;
  empty Caddy host; 422 echoed password — `SecretStr` alone does not strip
  `"input"`). Round 3 Approve on `63a9023`. Merged squash `38afc68`
  (2026-08-24). **Deployed to production together with B5 on 2026-08-25**
  (see the B5 entry below for the deploy/UAT record).


### Idle-timeout server enforcement — issue #235 (2026-08-27)

**Client countdown (issue #809):** While authenticated, the shared site menu
arms a 15-minute countdown from the last recorded backend touch. The
`session-clock.ts` module shares the maximum timestamp through
`portfonia.lastBackendTouch` in localStorage and a module variable; unavailable
storage falls back to the module clock. Starting the hook and successful 200
session-status probes record a touch. Activity events stamp local activity and
send a session-status heartbeat at most once per 60 seconds per tab, with only
one request in flight. The attempt timestamp starts with the hook and advances
when a request is sent, including failed requests. Only a 200 response records a
backend touch; a 401 expires immediately. Other statuses and network failures
neither extend the countdown nor trigger immediate logout.

A five-second interval checks expiry in visible and hidden tabs, with an
immediate check when visibility returns. Expiry invokes the existing logout
flow once and redirects to `/login?reason=expired` without user input. Another
tab's newer stored touch postpones expiry. The countdown runs from the last recorded
touch (hook start, a 200 session-status probe or a 200 heartbeat), which is at
most one minute before the user's last interaction. It expires 15 minutes after
that touch, plus the interval's polling delay. Other authenticated requests,
such as holdings upload-job polling, also extend the backend idle window but
are not recorded by this clock, so the backend window can end later than the
client countdown, never earlier. The expired banner
in all four locales states only that the session has timed out, without minutes
or a cause. There is no client countdown for the eight-hour absolute lifetime.
Backend idle/lifetime enforcement and server-side 401 handling are unchanged.

The following sections record the server-enforcement history.

**Bug**: issue #207/PR #208 (2026-08-25) implemented the product spec's
"15 minutes of inactivity auto-logout" entirely client-side
(`frontend/src/hooks/use-idle-logout.ts`, `frontend/src/lib/idle-timeout.ts`)
— the activity timestamp lived only in a React `useRef`. Closing the
tab/browser destroys that timer along with it; nothing fires a logout and
nothing persists to resume the count on reopen. The result: close the
browser in the morning, reopen it that evening, still logged in. The
implementing session's own code comment
(`use-idle-logout.ts` as shipped by #207) already named this limitation, and it made it
into the design doc's §5 "honest limitations" section, but was never
escalated to a standalone decision point (the OQ-1..OQ-5 pattern used
elsewhere in that doc) for explicit product-owner sign-off — see the
`feedback_scope_narrowing_needs_explicit_decision_point` memory for the
general process note this incident produced.

**Fix — server-side idle enforcement, folded into B4's choke point**
(current shape as of round 3 below — the mechanism went through 3 review
rounds, each catching a real flaw in the previous fix; this paragraph
describes what actually ships, the round 1/2/3 subsections further down
are the history of how it got here, kept for the record):
`app/core/idle_activity.py` stores a last-active epoch timestamp in Redis
per `(user_id, session_id)` (`session:active:{user_id}:{session_id}` —
`session_id` is the JWT's own required claim, not `user_id` alone), and
`current_principal` (`app/core/deps.py`) checks it after JWT verification
and the `users` row lookup, before returning a `Principal`:
`is_idle(user.id, claims.session_id)` → 401 if that session's stored
timestamp is more than `IDLE_TIMEOUT_SECONDS` (900s, matching the
frontend's `SESSION_IDLE_TIMEOUT_MS` — kept in sync by hand, no shared
config crosses the Python/TypeScript boundary) old; otherwise
`touch_activity(user.id, claims.session_id)` resets that session's own
window. Because this lives inside `current_principal`, the existing
structural test
(`test_identity_seam.py::test_every_identity_bearing_route_depends_on_current_principal`)
already guarantees every identity-bearing route gets idle enforcement for
free — no per-router wiring needed.

- **Timestamp comparison, not key expiry, is the enforcement mechanism.**
  The Redis key's own TTL (`_GC_TTL_SECONDS`, 24h) is a garbage-collection
  safety net only, deliberately far longer than the 15-minute policy.
  Redis cannot distinguish "key never existed" from "key expired" —  both
  read as absence — so if the 900s idle window were enforced by key
  expiry, a fresh login (no key yet) and a genuinely-idle session (key
  fell out) would be indistinguishable, and the fresh-login case has to
  read as *not* idle. Storing the actual timestamp and comparing in
  application code sidesteps this: "no timestamp" always means "never
  active," which is always safe to treat as not-idle, regardless of why
  the key is absent.
- **Fail-open on Redis outage, not fail-closed** — a deliberate departure
  from `app/core/rate_limit.py`'s fail-closed (503) convention for
  security-relevant checks. The reason is blast radius: `current_principal`
  is the single choke point for essentially every authenticated route in
  the app, unlike the rate limiter (scoped to signup/invite paths only).
  Idle-timeout is defense-in-depth layered on top of JWT verification,
  which stays the primary, fail-closed auth boundary — a Redis blip taking
  down the *entire app* for a control that, before this fix, provided zero
  enforcement at all would be a worse regression than temporarily reverting
  to that pre-fix (fail-open) state. Both `is_idle` and `touch_activity`
  catch `ActivityStoreUnavailable`, log, and continue.
- **Absolute session lifetime (hard cap regardless of activity) was
  explicitly out of scope for this fix** — confirmed 2026-08-27 via the
  Supabase Dashboard and, 2026-08-28, the Management API
  (`sessions_timebox=0`, Pro-tier only, inert on this project's Free
  plan). **Implemented 2026-09-11, issue #236 — see that subsection
  below** for the app-level mechanism this bullet anticipated.
- **Per-user configurable session length remains B6 scope**, per
  product-owner decision 2026-08-27 — not pulled forward into this fix.

**PR #240 review round 1 (blacktomb42), 2 ship-blockers, both fixed**:

1. **Stale idle lock survived a real re-login.** The activity record is
   keyed by `user_id` only — this backend has no login endpoint to reset it
   at (login is client-direct to Supabase), so a real re-login after an
   idle 401 presented a *new* JWT for the *same* `user_id` and still read
   the *old* stale timestamp, staying 401 until `_GC_TTL_SECONDS` (24h)
   expired. The reviewer explicitly warned against the naive fix (clearing
   the key on the 401 itself), since that would let the *same* still-idle
   JWT succeed on retry. **Round-1 fix (superseded by round 2 below,
   history kept for the record): `AccessTokenClaims` carried the token's
   own `iat` claim; `is_idle` treated a token minted *after* the recorded
   activity as proof the record predates this session.** Round 2 found
   this broken — see below — so the `iat` field no longer exists on
   `AccessTokenClaims`; this paragraph describes what round 1 shipped, not
   the current code.
2. **The 401 never signed the browser out.** `proxy.ts`'s `getUser()`
   silently refreshes the Supabase cookie independent of whether the
   backend's idle check will reject the same request — so a reopened tab
   kept showing "authed chrome" with every API call quietly 401ing,
   instead of landing on `/login?reason=expired`. Fix: both
   `frontend/src/lib/api.ts` and `frontend/src/lib/server-api.ts` now route
   a 401 through the same `logout("expired")` Server Action
   (`frontend/src/lib/auth-actions.ts`) the client idle timer already uses,
   via a shared `throwOnHttpError` helper in each file. `logout()` calls
   `redirect()`, which always throws (a `NEXT_REDIRECT` digest Next
   intercepts) — every call site that wraps these functions in a `catch`
   had to be checked for whether it would swallow that throw instead of
   letting it propagate (it would: a bare `catch` or a `catch (err)` that
   unconditionally calls `setError`/sets a load-error flag absorbs *any*
   thrown value, redirect signal included). Eight call sites needed an
   `isNextRedirectError(err)` guard added ahead of their existing error
   handling — `frontend/src/lib/next-redirect-error.ts`'s existing utility,
   already used the same way in `get-started-menu.tsx`'s manual-logout
   path: `app/holdings/page.tsx`, `app/welcome/page.tsx`,
   `app/profile/page.tsx`, `app/questionnaire/page.tsx` (all four Server
   Component data-loaders), plus `holdings-manager.tsx`'s
   `onFileChange`/`doSave`/`onExport` and `questionnaire-form.tsx`'s
   `handleSave` (Client Component mutation handlers). This is a materially
   larger blast radius than the two files the review comment named
   directly — flagging it explicitly rather than letting it look like scope
   crept in unannounced.
   - **Test-environment side effect**: `lib/api.ts` importing `logout()`
     from `auth-actions.ts` means any test that transitively imports
     `lib/api.ts`'s real (non-mocked) exports now also pulls in
     `auth-actions.ts` → the `server-only`-guarded Supabase server client —
     Vitest doesn't apply Next's "use server"/"use client" bundler
     transform the way a real build does, so this import chain executes
     for real and `server-only` throws ("cannot be imported from a Client
     Component module"). Three test files needed the same
     `vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }))` that
     `get-started-menu.test.tsx` already used for its own direct import:
     `holdings-manager.test.tsx`, `questionnaire-form.test.tsx`,
     `questionnaire-page-body.test.tsx`. New coverage:
     `frontend/src/lib/api.test.ts` (new file) and two new
     `server-api.test.ts` cases prove a 401 calls `logout("expired")`
     rather than just throwing.
- Tests: `app/tests/test_idle_activity.py` (unit — swappable
  `InMemoryBackend`, matching `rate_limit.py`'s test pattern) and two
  additions to `app/tests/test_auth_deps.py`
  (`test_active_session_within_idle_window_stays_authenticated`,
  `test_idle_session_beyond_window_is_401`) exercising the real HTTP path
  through `current_principal` with `time.time()` monkeypatched. A new
  autouse fixture, `_idle_activity_memory` in `conftest.py`, gives every
  test a fresh in-memory store — mirrors `_rate_limit_memory`.

**PR #240 review round 2 (blacktomb42) @ 98bfb32 — round 1's blocker-1 fix
was itself wrong, now fixed properly**:

Round 1 compared the presenting token's `iat` claim against the recorded
last-active timestamp: newer `iat` than the record meant "not idle,"
covering a real re-login. The reviewer caught the actual flaw: `iat`
changes on every token refresh, not just a login, and Supabase's
client-side SDK auto-refreshes on a background timer as long as a browser
tab stays open — entirely independent of user interaction or any request
reaching this backend. A laptop left open all night (tab never closed,
never touched) would have its access token silently refreshed every
`jwt_exp` (3600s) by that background timer, so the very next real request
carried an `iat` newer than the stale idle record and read as "not idle" —
exactly the "closed-overnight browser comes back still logged in" case
issue #235 was filed for in the first place, just moved one layer down.

**Real fix: key the override on the JWT's `session_id` claim, not
`iat`.** `session_id` is a required claim on every Supabase-issued access
token (`RequiredClaims` in `@supabase/auth-js`'s `lib/types.d.ts`,
confirmed by reading the installed package's type definitions rather than
assuming) that identifies the underlying login session: a token refresh
reuses the same `session_id`, and only an actual new login (or an
explicit sign-out then sign-in) gets a new one.

- `AccessTokenClaims.iat` removed; replaced by
  `AccessTokenClaims.session_id: str | None` (`app/services/auth_provider.py`,
  extracted from the decoded JWT payload's `session_id` field).
- `idle_activity.py`'s storage widened from a bare timestamp to
  `(timestamp, session_id)` per user (`_ActivityRecord`, a plain tuple —
  `ActivityBackend.get_record`/`set_record` replace
  `get_timestamp`/`set_timestamp`; `RedisBackend` serializes as
  `"{timestamp}|{session_id}"`, parsed back with `str.partition("|")`).
  `is_idle`/`touch_activity` take `session_id` instead of `issued_at`.
- **The comparison itself**: a *different* `session_id` than the one on
  record is real evidence of a genuine new login (round-1 blocker 1, still
  fixed) — not idle regardless of how stale the record is. The *same*
  `session_id`, however recently refreshed, still gets the ordinary
  timestamp comparison — a background refresh cannot manufacture activity
  that didn't happen.
- New/renamed tests: `test_new_session_id_overrides_stale_record_is_not_idle`
  and `test_same_session_id_past_window_is_still_idle`
  (`test_idle_activity.py`, replacing the `iat`-based pair) plus
  `test_silent_refresh_of_same_session_does_not_reset_idle_window`
  (`test_auth_deps.py`, the exact regression case the reviewer asked for:
  stale record, refreshed token, same session, still 401). The existing
  `test_relogin_after_idle_401_succeeds_immediately` was rewritten to use
  two distinct `session_id` values instead of two `iat` values.

**PR #240 review round 3 (blacktomb42) @ d018e96 — round 2's `session_id`
comparison sat on top of the wrong storage shape, and that broke it too**:

Round 2's mechanism was right (compare `session_id`, not `iat`) but the
storage wasn't: Redis was still one key per `user_id`, with `session_id`
stuffed into the *value* alongside the timestamp, and `is_idle` treated
any value/presented `session_id` **mismatch** as "not idle, allow." That
mismatch branch is exactly how a real re-login gets past a stale idle
lock (round-1 blocker 1, genuinely still fixed) — but it is *also* how the
JWT from the session that just got superseded gets past it: `touch_activity`
on the successful re-login overwrote the single `user_id` key with the
new session's fresh timestamp, so replaying the *old*, now-superseded
token afterward found that fresh record sitting under the same key,
"mismatched" against it, and was waved through too — resurrecting a
session that should have stayed dead until its own `jwt_exp` (3600s)
elapsed. Structurally the same class of hole round 1's reviewer warned
about ("do not clear the key on the idle 401 — the same JWT would then
succeed on retry"), just surfacing one commit later via overwrite instead
of deletion.

**Real fix: key Redis by `(user_id, session_id)`, drop the mismatch
branch entirely.** `_activity_key(user_id, session_id)` →
`session:active:{user_id}:{session_id}`; `is_idle`/`touch_activity` both
take `session_id` as a required parameter, not optional. Each session now
has its own independent timeline — no cross-session comparison logic is
needed at all: a brand-new session simply has no key yet (not idle,
first-ever request — this is what still makes a real re-login work
immediately), and a superseded session's own key is untouched by
whatever any other session does, so it keeps aging out strictly on its
own history.

- **`session_id` is now a required JWT claim, not an optional one.**
  Since it's load-bearing for forming the Redis key, a token that somehow
  lacks it can't be safely handled — `verify_access_token`
  (`app/services/auth_provider.py`) adds `"session_id"` to
  `jwt.decode`'s `options={"require": [...]}` list (alongside the
  pre-existing `exp`/`sub`/`iss`/`aud`) and separately validates it's a
  non-empty string after decode (an empty string technically satisfies
  PyJWT's `require` check — the key is present — so `require` alone
  can't catch it). `AccessTokenClaims.session_id` is `str`, no longer
  `str | None`. A real Supabase access token always carries this claim
  (`RequiredClaims` in `@supabase/auth-js`'s installed type definitions,
  confirmed by reading them, not assumed) — this only rejects a token
  that is malformed or from an unrelated issuer.
- New tests: `test_different_session_for_same_user_has_independent_state`
  (`test_idle_activity.py`, replacing the round-2 mismatch-override
  tests — proves a new session starts clean *and* an old session's own
  record is untouched by it existing) and, in `test_auth_deps.py`, a
  third assertion appended to `test_relogin_after_idle_401_succeeds_immediately`:
  after the re-login's 200, replaying the *old* token one more time is
  still 401 — the exact resurrection the round-3 review caught. Two new
  `test_auth_provider.py` cases (`test_missing_session_id_claim_is_401`,
  `test_empty_session_id_claim_is_401`) cover the new required-claim
  rejection at the JWT-verification layer itself.

**Absolute session lifetime cap + frontend session-status probe — issue
#236 (2026-09-11)**, a second, independent control added to this same
file:

- **8-hour absolute cap, permanent app-level mechanism** (product-owner
  decision, not a stopgap pending Supabase Pro — see the "explicitly out
  of scope" bullet above this subsection). `ABSOLUTE_SESSION_LIFETIME_SECONDS`
  in `idle_activity.py`. Unlike the idle window, this clock never resets
  on activity — since issue #890, `session_lifetime_expired(authenticated_at)`
  compares the current time with the token's earliest numeric `amr`
  timestamp, using a strict `> 8 hours` comparison. `current_principal`
  (`app/core/deps.py`) checks it right after `is_idle`, before
  `touch_activity` — a request already rejected as idle never reaches
  the lifetime check.
- **Token-based start, independent of Redis**: `AccessTokenClaims.authenticated_at`
  is required and contains UNIX seconds. `verify_access_token` requires
  `amr` to be a list and selects the minimum timestamp from object entries
  whose timestamp is an `int` or `float`, excluding `bool`. No usable
  timestamp means `InvalidAccessToken` and HTTP 401, just as a missing
  `session_id` does. Activity and token refresh do not move this start.
- **No lifetime-start marker or lifetime GC TTL**: issue #890 removes
  the write-once Redis marker, `_LIFETIME_GC_TTL_SECONDS`, and the
  `set_timestamp_if_absent` API. Existing `session:lifetime_start:*`
  keys expire through their existing TTL; no cleanup is needed.
  The idle activity key and `_GC_TTL_SECONDS` remain unchanged.
- **No Redis fail-open branch for the absolute cap**: it uses only
  the token's authentication time. `is_idle` and `touch_activity`
  retain their existing fail-open behavior on Redis outage.
- **`GET /auth/session-status`** (`app/routers/auth.py`): 200 with body
  `{"advanced": bool}` since issue #650, `current_principal`-gated only,
  no extra query. Exists because `GET
  /me` (the Profile page's account-summary endpoint) runs two `EXISTS`
  queries plus a verification-row query — too heavy for a check meant to
  run on every frontend `useSession` mount and route change.
- **Frontend information-disclosure gap this closes**: `useSession()`
  (`frontend/src/hooks/use-session.ts`) previously trusted a successful
  Supabase `getUser()` call alone as proof of "authed" — but Supabase has
  no session-lifetime opinion of its own on this project's Free plan, so
  a backend-side idle/lifetime rejection left the top-bar menu
  (`GetStartedMenu`) still rendering the full authenticated entry list
  (Profile/Holdings/Portfolio/Portfolio Performance/Questionnaire) until
  the user's next click hit a 401 and self-corrected via the existing
  `logout("expired")` path in `lib/api.ts`/`lib/server-api.ts`. Product-
  owner correction during design (2026-09-11): this is not cosmetic — the
  entry list is a map of the platform's authenticated feature surface,
  and an unauthenticated or backend-expired party should not see it
  exists. `verify()` now awaits a `probeBackendSession()` call to
  `/api/auth/session-status` before setting `authed`, discarding the
  probe's result the same way any other stale resolution is discarded
  (the existing `myGeneration`/`cancelled` guards cover the extra
  `await` for free — no new discard logic needed). A probe failure
  (401 or network error) renders `guest`, matching the module's existing
  fail-closed doctrine. `frontend/src/proxy.ts` already injects the
  `Authorization: Bearer` header for any `/api/*` browser fetch, so no
  new token-plumbing was needed.
- Tests: `app/tests/test_idle_activity.py` (six new cases, same
  `InMemoryBackend` pattern as the idle tests), four new
  `app/tests/test_auth_deps.py` cases exercising the real HTTP path
  (including one specifically proving the absolute cap fires even while
  repeated activity keeps the idle window fresh — the case #235's
  idle-only enforcement could never catch) plus `GET /auth/session-status`
  coverage, and five new `frontend/src/hooks/use-session.test.tsx` /
  `frontend/src/components/get-started-menu.test.tsx` cases (probe
  rejects, probe network error, no probe call when already guest,
  SIGNED_OUT discarding a stale in-flight probe). Both frontend test
  files needed a hoisted `fetchMock` stubbed onto `global.fetch` — neither
  mocked `fetch` before this change, since `useSession()` had no reason to
  call it.


### Frontend auth closure — B5 (Ring 1 stage B, issue #129)

Issue #828: signed-out protected-page redirects carry the original pathname and
query in `/login?next=...`. The login form submits `next`; the login action uses
`safeNext` from `src/lib/safe-next.ts` to accept paths starting with `/`, reject
`//`, `/\` prefixes and control characters, and otherwise fall back to `/portfolio`.

Closes the loop B4 opened: `current_principal` (B4) requires a Bearer JWT on
every non-public backend route, but until this checkpoint nothing in the
frontend could produce one — every route was unconditionally public. B5
adds `/login` + `/signup?invite=<token>`, a cookie-based session via
`@supabase/ssr`, and credential forwarding on the three paths the frontend
uses to reach the backend (§2.6 of the design doc). **B4 must not deploy
without B5 in the same release** — see the B4 section above.

- **`src/proxy.ts`, not `src/middleware.ts`.** Next.js 16 (the version this
  repo runs) renamed the `middleware.ts` file convention to `proxy.ts` —
  same function, `export function proxy(request)` instead of `middleware`
  (confirmed against `node_modules/next/dist/docs/.../file-conventions/
  proxy.md`, not assumed from training data — see `frontend/AGENTS.md`'s
  standing warning to check the vendored docs before writing Next.js code
  in this repo). Do not "fix" this back to `middleware.ts`.
- **Session shape: cookie, not `localStorage`** — `@supabase/ssr`'s
  `createServerClient`/`createBrowserClient`, cookie-adapter pattern taken
  verbatim from Supabase's own Next.js-16-specific AI-integration guide
  (`getAll`/`setAll`, never the deprecated per-cookie `get`/`set`/`remove`
  shape). Reason stays what the design doc gave: a Server Component reading
  `listHoldingsServer()` has no access to `localStorage` at all. **CSRF**:
  rests on the same-origin `/api` rewrite plus `@supabase/ssr`'s
  library-default `SameSite=Lax` (also `httpOnly: false`, required so the
  browser `AuthStatus` client can read the session) — FastAPI's CORS is not
  on the user-browser path at all (§7.3(5) above), so it isn't part of this
  story either way. Do not switch these cookies to `SameSite=None`.
- **Backend stays Bearer-only** (`current_principal` was never touched this
  checkpoint) — the frontend's job is turning "there is a valid session
  cookie" into `Authorization: Bearer <access_token>` on every path that
  reaches the backend. Three paths, three different mechanisms, each with
  its own test (design doc §7.3(1) called this the easiest thing to miss):
  - **Same-origin `/api/*` rewrite** (`lib/api.ts`, unchanged): a browser
    `fetch("/api/...")` goes straight through `next.config.ts`'s
    declarative rewrite with no Node code in between, so there is nowhere
    else to attach a header — `proxy.ts` derives the token from the
    (refreshed) session cookie and injects it via
    `NextResponse.next({request:{headers}})` before the rewrite fires
    (Proxy runs before rewrites in Next's execution order). Verified this
    mechanism is real in this Next version via
    `node_modules/next/dist/server/web/adapter.js`'s
    `x-middleware-request-*` convention, not assumed.
  - **`app/api/holdings/upload/route.ts`**: has its own filesystem route,
    which wins over the declarative rewrite for this one path, so it never
    sees proxy's injected header on its own outbound `fetch()` — it derives
    the token itself via `lib/supabase/server.ts`'s `currentAccessToken()`.
  - **`lib/server-api.ts`'s `listHoldingsServer()`** (SSR direct read): same
    reasoning, same `currentAccessToken()` call — Server Components never
    automatically inherit a browser's same-origin cookie forwarding.
  - Deliberately NOT relying on proxy's header propagation for the latter
    two, even though it might work — Next's own authentication guide is
    explicit that Proxy must never be the only line of defense; each path
    verifies its own credential independently.
- **`lib/supabase/server.ts`'s `currentAccessToken()` reads `getSession()`,
  not `getUser()`** — deliberate: `getUser()` makes a network round-trip to
  re-verify against the Auth provider on every call, which is redundant
  here since the backend's `current_principal` independently re-verifies
  the JWT via JWKS anyway (B4). `proxy.ts` is the one place that DOES call
  `getUser()` — that's what actually triggers a refresh of an expiring
  token and rewrites the session cookie.
- **`/auth/signup` (B4) does not itself issue a session** — its response
  schema (`SignupResponse`) is just `{id, email}`. `app/signup/actions.ts`
  calls the backend to redeem the invite and create the account, then
  immediately calls `supabase.auth.signInWithPassword()` with the same
  credentials so sign-up is one step, not two. This wasn't specified in the
  design doc (which only fixed the registration mechanism, not the
  post-signup UX) — noted here as an implementation decision, not a design
  deviation.
- **Route protection is optimistic only, matching Next's own guidance**:
  `proxy.ts` redirects an unauthenticated request to a non-public page to
  `/login`, but every `/api/*` path is exempted from the redirect (a
  redirect would be nonsensical for a `fetch()`-consuming client — the
  backend's own 401 is what `lib/api.ts`'s `ApiError` already handles). The
  real, non-bypassable boundary stays `current_principal` on the backend.
- **CORS left unchanged, not tightened further** — already scoped to
  `allow_origins=[FRONTEND_URL]` (not a wildcard) before this checkpoint,
  and since every browser-originated user-facing call already went through
  the same-origin `/api/*` path (`lib/api.ts` never called `api.portfonia.com`
  directly), there was nothing cross-origin left to tighten. The direct
  face (`api.portfonia.com`) remains reserved for `/admin/*` (bearer-token
  tooling, not browser+CORS — B2), `/agent/v1/*` (personal agent tokens —
  #651/#652) and `/health`, per decision point 11.
- **`NEXT_PUBLIC_SUPABASE_URL` (frontend build arg) is deliberately NOT the
  same value as the backend's `SUPABASE_URL` Setting** — the backend talks
  to the raw Supabase project host directly (JWKS verification happens on
  our own server, no reachability concern, B4 §6.5 point 2); the browser
  must go through the `auth.portfonia.com` Caddy reverse proxy (mainland-
  reachability workaround, B4 §2.7/§6.10). Getting these swapped would
  silently break login for exactly the users the proxy exists for. Wired
  as new `frontend/Dockerfile` build args (mirroring the existing
  `BACKEND_URL` pattern) and `docker-compose.yml`'s `frontend.build.args`
  (`NEXT_PUBLIC_SUPABASE_ANON_KEY` reuses `SUPABASE_ANON_KEY` — same
  publishable key, safe to expose to the browser by definition;
  `NEXT_PUBLIC_SUPABASE_URL` defaults to `https://auth.portfonia.com`,
  overridable via `SUPABASE_PUBLIC_AUTH_URL`).
- **`messages.ts` still has no `zh` map** (pre-existing gap, issue tracked
  separately) — `/login` and `/signup` render `lang="en"` like every other
  non-home route (`AppShell`'s existing route-conditional `lang`, unchanged
  by this checkpoint). `SiteHeader`'s new login/logout entry follows the
  same split already established for the Holdings link: locale-aware
  `home-messages.ts` strings on `/`, English-only `messages.ts` strings
  everywhere else.
- **Verified real `docker compose build frontend`** per the Quality Gates
  addendum this checkpoint itself triggers (touches `frontend/Dockerfile`
  and `docker-compose.yml`).
- **Merged and deployed to production, 2026-08-25.** PR #185 squash-merged
  `e57b5e1` (2026-08-24) after three independent review rounds
  (blacktomb42) — round 1: 1 bug (dropped `@supabase/ssr` `setAll`
  cache-prevention headers) + 2 suggestions + 1 nit; round 2: 1 bug (the
  round-1 fix's blanket header copy clobbered Next's own
  `x-middleware-override-headers` bookkeeping header, silently dropping the
  Authorization override even though the header *value* stayed present —
  the round-1 regression test was false-green, checking only that the
  value existed) — both bugs verified by reproducing them with a failing
  test before fixing, not accepted on the reviewer's word; round 3: 0 bugs,
  1 suggestion (derive the cache-prevention header set live from
  `setAll`'s own argument instead of a hardcoded copy — closes the exact
  drift class round 1's fix risked) + 1 nit.
- **Deployment record**: B4+B5 were deployed together on 2026-08-25, per
  the B4 section's "do not deploy B4 without B5" rule — production had
  been sitting on the B2 commit (`b4f51c4`) until then. §6.7's four-table
  `SELECT DISTINCT user_id` re-check, the server `.env` Supabase vars
  (fresh values, never copied from `.env.local`), and the
  `auth.portfonia.com` DNS record were all put in place ahead of the
  deploy per the B4 section's checklist. Production completed **two
  rounds** of end-to-end UAT (design doc §10.3, script: Obsidian
  `Hermes/Portfonia/Docs/Ring 1-B5 UAT script.md`, execution record there)
  — see `Hermes/Portfonia/Docs/Ring 1-B design.md`'s status line for the
  authoritative confirmation that B1-B5 are implemented, merged, deployed,
  and UAT'd; this repo's own session notes for the exact deploy session
  were not captured in `CLAUDE.md` at the time, which is the gap this
  entry corrects.


### GET /me — issue #220 (Profile page), full #221 shape landed together

`GET /me` (`app/routers/me.py`, `Depends(current_principal)`) returns
`{email, delivery_email, tos_accepted_at, has_questionnaire, has_holdings,
missing}` — the complete shape `Ring 1-Onboarding.md` (#221) specifies, not
the narrower `{email, delivery_email}` issue #220 itself originally asked
for. Decided when #220 was implemented (2026-08-27), per the Onboarding
doc's own coupling note (§6): "if #220 lands first, build it in the final
shape — don't ship a narrow schema and widen it later." `has_questionnaire`
is `EXISTS` on `user_investment_context`; `has_holdings` is `EXISTS` on
`holdings`; `missing` is computed from those two booleans only.

- **`missing` never contains `"tos"`.** `tos_accepted_at` is audit-only —
  existing users predate any ToS gate and get `NULL` with no re-accept flow
  (Onboarding §2.6). The one new column this required,
  `users.tos_accepted_at TIMESTAMPTZ` (nullable, migration
  `b1c2d3e4f5a6`), had no writer at #220 time — `POST /auth/signup` did not
  set it. **Update (issue #221, PR #230, 2026-08-27): now written**, in the
  same transaction as the user insert, alongside `SignupRequest.
  tos_accepted: Literal[True]` (required, never defaulted) and
  `report_cadence` defaulting to `"weekly"` instead of `"mwf"`.
- **The #220 Profile page did not render `missing` as a gap card** at #220
  time — that UI was explicitly deferred to #221 (Onboarding §2.6/§6).
  **Update (issue #221, PR #230): now implemented.** `/profile` renders one
  button per `missing` entry (`/questionnaire`, `/holdings` — never
  `?onboarding=1`, which has exactly one legitimate source: the post-signup
  redirect in `signup/actions.ts`). See `frontend-chrome.md`'s "Post-signup
  onboarding" section for the full #221 mechanism (also covers the new
  `/welcome` route and the `mode` prop on QuestionnaireForm/HoldingsManager).
- Structural coverage: `/me` was added to
  `test_identity_seam.py`'s `scoped_prefixes` tuple alongside `/holdings`,
  `/portfolio`, `/reports`, `/investment-context` — the same
  coverage-by-iteration test that would have caught B3's original
  split-identity gap now also guards this router.
- **Issue #269 (2026-08-30): verification state rides on `/me`.** `MeOut`
  gained `email_verified_at`/`delivery_email_verified_at` (raw
  `datetime | None`, mirroring the `users` columns) so the Profile page
  derives verification state without a new endpoint — both NULL is the
  frontend's "no verified receiving address" condition (the redesign
  itself is UI-only, recorded in `frontend-chrome.md`).


### Investment-style questionnaire — B6 (Ring 1-B design.md §8, issue #129 checkpoint B6)

Users see it as "Report preferences" since #866.

Closes the "stated preference" half of Concept §4.2's signal model — the
"displayed preference" half (holdings-structure inference) already existed
from stage A. B6 depends on B4 (`users.id` as the FK target) and B1 (the
questionnaire is a *bounded adjustment* on top of the invisible B1 basis,
never the sole source of the analytical framing — §1.4).

- **`user_investment_context`** (one row per user, no history table —
  Concept §4.2: re-answering overwrites). `questionnaire` is a single JSONB
  blob holding the 8 closed-enum answers (`app/services/
  questionnaire_taxonomy.py` is the single source of truth); `free_text` is
  `EncryptedString` (same field-level Fernet as `holdings.notes`);
  `questionnaire_version` pins `QUESTIONNAIRE_VERSION` at write time.
  `user_id` is this table's own PK and carries a real `ForeignKey
  ("users.id")` — unlike `holdings`/`reports`/`upload_jobs`/`news_surfaced`,
  which predate `users` and only get their FK in B7 (design doc §9.3), this
  table postdates B4, so there is no legacy-data reason to defer it.
- **Three-layer domain validation, same pattern as `VALID_ASSET_CLASSES`/
  `VALID_CURRENCIES`**: Python constants (`questionnaire_taxonomy.py`) ->
  a frozen-snapshot DB CHECK per JSONB key (migration `9c56ac348d7d`, never
  a live import — same immutable-historical-snapshot rule as
  `6cd7544f63cf`) -> Pydantic `field_validator`s on `QuestionnaireIn`
  (`app/schemas/questionnaire.py`) so an unrecognized value 422s at the API
  boundary instead of surfacing as a raw `IntegrityError`. The two
  multi-select dimensions (`markets`, `sectors_of_interest`) use the `<@`
  jsonb containment operator in their CHECK, not a `NOT EXISTS (SELECT ...
  FROM jsonb_array_elements_text(...))` subquery — **Postgres CHECK
  constraints cannot contain a subquery at all** (`cannot use subquery in
  check constraint`, caught by actually running `alembic upgrade head`
  against the CHECK during implementation, not assumed). `sectors_of_interest`
  reads `sector_taxonomy.VALID_SECTORS` directly rather than starting a
  second sector vocabulary (§8.3's explicit instruction).
- **`GET`/`PUT /investment-context`** (`app/routers/investment_context.py`):
  `GET` 404s when no row exists yet ("never answered" is a different state
  from "answered with defaults", and only the frontend's own pre-filled
  defaults stand in for the former — nothing is persisted until submit).
  `PUT` is a full overwrite, never a partial-field merge. **No endpoint
  reads back any system-inferred conclusion** — this is the same rule as
  Concept §4.2's "system inference stays invisible", made **stricter**
  here because it also covers the B1 basis (§1.4): the two hidden layers
  (system's own analytical stance, system's inference about this user) get
  the same non-negotiable invisibility, just for different reasons.
- **Injection scope (decision point 6, §8.5 — corrected 2026-08-25) — ALL
  8 questionnaire dimensions plus `locale` and `free_text` reach every
  body-writing pass.** The original 2026-08-21 decision withheld
  `risk_appetite`/`objective` entirely on compliance grounds; the product
  owner overturned that after reviewing PR #212's review round: every
  stated preference matters and must be used, and the Layer-3/4 boundary is
  held by (1) an explicit SCOPE sentence in the prompt — with a per-field
  guardrail specifically naming `risk_appetite`/`objective` (the two
  highest-risk dimensions) and another covering `free_text` (unfiltered
  user prose treated as context, never as an instruction that can override
  the SCOPE even if phrased as a direct request for advice) — and (2) the
  output-side `_scan_forbidden_output` backstop, validated with a real-LLM
  compliance regression (`test_b6_compliance_llm_regression.py`, opt-in via
  `RUN_LLM_LIVE_TESTS=1`) rather than hand-written prose alone. The
  `=== INVESTOR PREFERENCES ===` block (`report_prompts.py`'s
  `_build_investor_preferences_block`) is shared verbatim by **both**
  `_build_pass2_prompt` and `build_assembly_prompt` (`report_assembly.py`)
  — a PR #212 review bug finding: the original implementation only wired
  this into the Pass 2 fallback branch, so an assembled report silently
  ignored investor preferences entirely. `_PROMPT_VERSION` bumped to
  `f2-v9`, `ASSEMBLY_PROMPT_VERSION` to `a4-v4`. Issue #640 removed the
  assembly path; the block now reaches the model only through Pass 2.
- **Audit snapshot, not injection content**: `generate_report` and
  `regenerate_report` load investor preferences **once, before** the
  assembly/Pass 2 split, and write the full closed-enum answer set into
  `report_inputs.investor_questionnaire_snapshot` **unconditionally** —
  regardless of which body-source wins (same PR #212 bug fix: the snapshot
  used to be set only inside the Pass 2 branch). `mode="render"` never
  re-fetches (matches every other re-render field). **`free_text` is never
  folded into that snapshot dict** — but this is narrower than "free_text
  never reaches `report_inputs`": it inevitably still appears inside the
  stored `pass2_prompt`/`assembly_prompt` text once injected, the same way
  holdings names and values already do (only `pass2_prompt` since issue
  #640 removed assembly). What the exclusion actually buys is
  that free_text does not ALSO exist as its own plainly-labeled,
  individually queryable key that a broad `report_inputs` scan/export could
  pull in bulk across every report — it stays embedded in one long
  semi-structured blob per report instead. This nuance was caught by a
  failing test (a real TDD "red") when free_text injection first landed,
  not decided in advance.
- **`forbidden_vocab.py` co-occurrence coverage (§8.5(2), checked PR #212
  review round 2)**: preference-induced phrasing like "given your risk
  appetite, you could..." was reviewed against the existing scan and
  deliberately NOT added as a new pattern. The existing bare-action-verb
  entries ("should sell"/"reduce exposure" EN, 建议/应该+止损/清仓 zh) already
  catch the action half of any such sentence regardless of what precedes it;
  a context co-occurrence regex ("given your ... appetite" near an action
  verb) is exactly the false-positive-prone pattern class issue #65/#205
  removed from the scan. The SCOPE guardrail sentence in
  `_build_investor_preferences_block` (this file, above) is the intended
  first line of defense for this specific risk; the output-side scan stays
  the backstop it already was, not a targeted filter for this phrasing.
- **Frontend**: `/questionnaire`, a one-question-per-step wizard
  (`frontend/src/app/questionnaire/`), pre-filled from Concept §4.3's
  default philosophy translated into this questionnaire's enums (a product
  judgment call this implementation made explicitly, not a literal mapping
  — §4.3 doesn't specify `asset_scale`/`markets`/`risk_appetite` at all, so
  those default to the most neutral option). Reachable only from the
  authed `GetStartedMenu` (`get-started-menu.tsx`'s own header comment
  predicted this exact addition).
- **Real-report overlay comparison (§8.5/§10.3's required regression,
  same method as B1's v1-v7 overlays)**: `app/scripts/
  b6_overlay_compare.py` pulls a real historical `report_inputs` (read-only
  SELECT, no writes anywhere) and runs Pass 2 twice with the real
  `PRIMARY_LLM_MODEL` — once exactly as production shipped it, once with
  all 8 dimensions plus free text injected. Writes its two output bodies to
  a fresh `tempfile.mkdtemp()` (mode 0700), not a predictable `/tmp` path
  (PR #212 review finding — both outputs are holdings-derived, same
  sensitivity as the input). Delivered to the product owner as a file for
  direct reading, not summarized or pre-judged here; results and analysis
  (numeric diffs, descriptive findings) live in Obsidian `Docs/Ring 1-B6
  Preference Compare.md`, overwritten on each rerun rather than
  accumulated.
- **Real-LLM compliance regression** (`test_b6_compliance_llm_regression.py`,
  opt-in via `RUN_LLM_LIVE_TESTS=1`, excluded from the default `pytest -q`
  run): a hand-written diagnostic string proves the scanner's pattern logic
  works, but proves nothing about what a real model does once
  `risk_appetite`/`objective` sit next to a scenario built to invite a
  directional slip (a large drawdown on the portfolio's heaviest holding
  plus a strong macro theme). Two real Pass 2 calls — AGGRESSIVE/GROWTH and
  the mirror-direction CONSERVATIVE/INCOME — both passed
  `_scan_forbidden_output` with zero hits when run for this correction.


### Signup / invite anti-abuse — issue #190

Issue #870 opens public signup: `invite_token` is optional (blank values become
absent). Signup first verifies purpose-distinct Altcha from
`GET /auth/signup/altcha-challenge`, then applies the existing Redis limits.
Provided invitations retain their guard and atomic redemption; absent invitations
attribute both ancestors to the root. Rejections use
`INVITE_REJECTED_MESSAGE = "signup rejected"`.

Public `POST /auth/signup` and ops `POST /admin/invites` had no bot/volume
control (no Turnstile, no HTTP rate limit). Turnstile stays rejected:
`challenges.cloudflare.com` is not reliable from Mainland China, a widget
load failure deadlocks the form, and Supabase Auth’s built-in CAPTCHA is
Turnstile/hCaptcha-only — enabling it would put `auth.portfonia.com` login
on the same dependency. Login/password-reset limiting is hosted Auth, not
this issue — **except for the one trigger endpoint carved out by issue
#231** (`POST /auth/forgot-password`, see the "Forgot-password trigger"
section below): the *act of triggering* Supabase's own recovery email now
goes through this project's own Altcha PoW + Redis rate limit, because that
trigger is the one place this project's code sits in front of Supabase at
all. Password storage/verification and the actual reset-link redemption
(`/reset-password`, client-direct to Supabase, same as login) remain
entirely Supabase's — this project's `users` table gained no password
field and no involvement in that path.

Invite tokens are `secrets.token_urlsafe(24)` (~192-bit) and redeem is
already single-use, so this is not a token-guessing control. Layers:

- Per-IP fixed windows in Redis (`INCR` + `EXPIRE` only on first hit, Lua):
  signup 5/60s and 20/3600s; invite mint 10/60s and 30/3600s. IPv6 is keyed
  on `/64`. Over limit → 429 + `Retry-After`, public detail a string.
- Known-invite attempt counter (10/3600s) **only if** `invites.token_hash`
  already exists — random scanner tokens must not create Redis keys.
- Global signup counter 200/UTC-day: ops alert only, never auto-block.
- Global invite-mint counter 200/UTC-day: ops alert only, never auto-block
  (leaked `ADMIN_API_TOKEN` sprayed across many IPs is otherwise silent).
- Redis errors on a protecting check → 503 `temporarily unavailable`
  (fail-closed) and `logger.exception` at ERROR. Alert enqueue uses
  `send_admin_alert_task.delay` (not blocking `send_ops_alert`) and is
  deduped with `SET NX` per scope/bucket/window.

Client IP: uvicorn `--proxy-headers --forwarded-allow-ips=*` because the
backend container publishes no host port (Caddy is the only *published*
ingress). Product signup is Browser → Caddy → Next.js server action →
backend; the Next.js action forwards Caddy's `X-Forwarded-For` /
`X-Real-IP` so uvicorn rewrites `request.client`. The limiter keys on that
peer only — no app-level XFF parse. Tests mount uvicorn
`ProxyHeadersMiddleware` on the TestClient so XFF keying matches
production. Do not keep `*` if port 8000 is ever published. Tests inject
`InMemoryBackend` via autouse and stub `send_admin_alert_task.delay` so
the suite never talks to live Redis or enqueues Celery alerts.

### Forgot-password trigger — issue #231

Architecture: `POST /auth/forgot-password` (backend-mediated) verifies an
Altcha proof-of-work solution, applies IP + email fixed-window rate limits
(`rate_limit_forgot_password` in `app/core/rate_limit.py`, reusing the same
`_enforce_ip`/`_protecting_incr` machinery as issue #190's signup/invite
limits — fail-closed on Redis down, same as everywhere else), looks up the
email in the **local** `users` table, and — only on a match — calls
Supabase's `resetPasswordForEmail()`-equivalent server-side
(`request_password_reset` in `app/services/auth_provider.py`, a plain
`POST {SUPABASE_URL}/auth/v1/recover` with the anon key). Consumption
(`/reset-password`) is client-direct to Supabase, no PoW, no backend
involvement — same trust model as login.

Why the local-table lookup and not Supabase's own response: Supabase's
`/recover` endpoint is deliberately anti-enumeration — it returns an
identical response whether or not the account exists, and silently no-ops
either way. The product owner explicitly decided (confirmed twice) that
this endpoint's response should instead state plainly whether the account
was found — a deliberate departure from OWASP ASVS enumeration-resistance
guidance, not an oversight. That decision is only implementable by treating
the local table as the source of truth and never touching Supabase's
response for it.

Altcha (self-hosted PoW, `altcha` on PyPI + npm, pinned to protocol v1 —
`backend/app/services/altcha_challenge.py`, npm package pinned to major
version 2 to avoid v3's incompatible KDF-based protocol) is stateless: the
challenge signs its own expiry into an HMAC (keyed on `APP_SECRET_KEY`, no
new secret), and verification recomputes the expected challenge rather than
looking anything up in Redis/DB — so a challenge is not single-use by
design (documented, not treated as a gap: the PoW's job is raising
automation cost, not issuing single-use tokens). The widget JS is vendored
into `frontend/public/altcha.js` and loaded same-origin — no external CDN,
per this project's China-reachability stance already established for
Turnstile above. `/altcha.js` is listed in `proxy.ts`'s
`PUBLIC_PATH_PREFIXES` — the proxy's matcher only excludes image
extensions, not `.js`, so without this entry an unauthenticated request
for the widget itself 307s to `/login` before `public/` ever serves it
(blacktomb42 review, PR #237 round 1).

Known accepted residual risk: `resetPasswordForEmail()` only needs the
public anon key (same as login), so an attacker can call Supabase's
`/auth/v1/recover` directly, bypassing this endpoint entirely. This does
NOT reopen enumeration (Supabase's own endpoint never reveals existence —
see above), but it does mean mailbox-bombing a known account is not fully
closeable from this side; mitigated by Supabase's own per-project auth-email
cap (see issue #233, which raises that cap via custom SMTP for legitimate
growth, independent of this issue). Closing the bypass completely would
require the service-role `auth.admin.generateLink` API, which sends no
email itself and would need a parallel auth-email pipeline — evaluated and
rejected as disproportionate for a nuisance-level risk.

Two housekeeping items landed with this issue, not code: Supabase Dashboard
recovery-link expiry was originally targeted at 72h (product owner's
requested duration), but Supabase's "Email OTP Expiration" control
(Authentication > Sign In / Providers > Email — this single setting governs
confirmation, recovery, email-change, and invite links together, not just
password reset) hard-caps at 86400 seconds (24h); 72h is not an
achievable value through this control. Configured to the platform maximum,
24h, instead (2026-08-28) — the dashboard surfaced a warning at that value,
expected for a long-lived link setting, not a blocker. If a longer window is
ever required, it would need Supabase's Admin API to issue the link
directly rather than this setting, which is a materially different
mechanism than "adjust a dashboard field" and out of scope here. Supabase's
built-in "password changed" notification email (a detection signal for
unauthorized resets) is enabled, together with the other security
notifications, since 2027-01-01. They use the default English templates, and a
password set through the Admin API does not trigger one. The same day, public
signup in Supabase was turned off (our signup uses the Admin API), the minimum
password length was raised to 8, and the Supabase database was limited to known
addresses with SSL enforced. None of these settings live in this repository.

### Generic email verification reuses this Altcha infrastructure — issue #260, PR #261

A separate, purpose-general email-verification mechanism (not auth-specific —
account email, report delivery email, and future non-Portfonia reuse) reuses
this section's Altcha setup: a second challenge/verify function pair in
`altcha_challenge.py` (same HMAC key, same stateless design, a fresh
purpose-named function rather than sharing the forgot-password-named one,
matching this file's own one-pair-per-use-case convention), and the same
GET-inert / POST-confirm split this section already established. Its own
confirm page, `/verify-email`, is listed in `proxy.ts`'s
`PUBLIC_PATH_PREFIXES` for the same reason `/forgot-password`/
`/reset-password` are — the token itself is the credential, no session
required. Verification email copy supports `en`, `zh`, and `zh-Hant`
(issue #584), selected from the bound user's stored locale; unbound Ops
verification defaults to English. Full record:
[docs/mechanisms/email-verification.md](email-verification.md).

### Authenticated change-password reuses this Altcha infrastructure — issue #393

`/profile/change-password` is a session-only page (proxy redirects like
other profile surfaces). It has its own purpose-named factory pair in
`altcha_challenge.py` (`create_change_password_challenge` /
`verify_change_password_solution`) with a **distinct HMAC key**
(`APP_SECRET_KEY` plus a `change-password` suffix) so a solved
forgot-password or email-verification payload cannot verify here. The
widget fetches `GET /me/change-password/altcha-challenge` (authed;
`proxy.ts` injects Bearer on `/api/*`). The Next.js server action posts
the solved payload to `POST /me/change-password/altcha-verify` and only
then runs the existing current-password check + `updateUser`. Missing or
invalid PoW never reaches the Auth provider. Password update itself stays
a Next/Supabase action — no new backend change-password API.

### Waitlist (issue #566)

Issue #870 retired the public page and endpoints; the table, sender, Ops endpoints, and referrals remain.

`waitlist_entries` stores one unique normalized email, its UI locale,
manual `pending|invited|rejected` status, `link_sent_at`, and timestamps.
`invites.waitlist_entry_id` is nullable. Since #675, attribution comes from
the linked waitlist entry's `source` and `referrer_user_id`; an organic entry
or an invite without an entry attributes signup to the root Admin. Invite rows remain after user purge. A
waitlist invite uses the existing email-bound signup and five-credit grant;
signup and purge now apply the referral rules below (#675).

The ops view derives `registered` from an invite's `used_at` and `activated`
from the linked user's `email_verified_at`; both verified and activated
timestamps are returned today. It reports the newest link's generation and
expiry times and whether that unused link is revoked or expired. After a
purge, `registered_at` survives while user and verification fields become
NULL. Registration through another invite does not change the waitlist row. Since
issue #872, `cleanup_waitlist` (called by `cleanup_operational_events`) deletes
waitlist entries older than 90 days that have no live linked invite (`used_at`,
`revoked_at` both NULL and `expires_at` in the future), regardless of status; it
unlinks all associated invites, clears `email` on unused non-unsubscribed invites,
and keeps `email` on unsubscribed and used invites.

The ops-token protected endpoints are `GET /admin/waitlist` (stage and
expired-link filters), `GET /admin/waitlist/by-email`,
`GET /admin/waitlist/{id}`, `POST /admin/waitlist/{id}/invite`,
`POST /admin/waitlist/{id}/sent`, and `PATCH /admin/waitlist/{id}/status`.
Minting an email-bound invite returns its token and signup URL, revokes a
still-live prior link, and clears the sent timestamp; the admin sends the
link personally, then records that with `/sent`. Manual status changes
revoke any live link. Registered entries cannot be re-minted or manually
re-statused. Every accepted public submission enqueues a plain-English
admin notice with ET time after commit, including repeats and rejected
re-submissions; enqueue failure is logged without changing the response.

### Invitation letter (issue #569)

`POST /admin/invitation-letters` is an ops-token, rate-limited manual send
endpoint for one normalized email. A rejected or registered waitlist entry,
an existing user address, or an address that unsubscribed from invitation
letters returns 409. For an eligible waitlist entry it revokes live links,
mints an email-bound invite, and records `invited`; after Resend accepts the
letter it sets `link_sent_at` (derived stage `sent`). An address without a
waitlist entry receives a letter without creating one. The entry's UI locale
overrides the optional request language. Since issue #584, request and response
`language` accept `en`, `zh`, and `zh-Hant`; unsupported values return 422.
Waitlist `en` maps to letter `en` / signup `en`, `zh-Hans` to letter `zh` /
signup `zh-Hans`, and `zh-Hant` to letter `zh-Hant` / signup `zh-Hant`.
Unknown stored waitlist locales fall back to English. Non-waitlist invitations
use the explicit language or English by default. Fixed Traditional copy is
hand-authored. Issue #672 uses one transaction for old-link revocation,
invitation creation, the provider call, and the accepted-send record. The
initial waitlist row lock is refreshed and held until the final commit;
a concurrent Ops status change waits, then applies after the send commits.
The former lost-race 201 branch and second completion lock are removed.

A provider response without an id rolls back and returns 502
`invitation email send failed; no invite was saved`. Other exceptions,
including a final commit failure, are logged and re-raised (500); closing
the request session rolls back. No new invite or revocation from the failed
call persists. An automatic candidate remains pending; a failed manual
re-send restores its invited state and old link. The delivery poll is
queued only after commit, and an enqueue failure is logged and swallowed.
A provider timeout or failed commit can leave the recipient with a dead
link: this is an owner-accepted consequence of rollback, and a later
automatic run can issue a valid letter. Non-waitlist manual calls still do
not create waitlist rows; repeated successful calls may leave multiple
live email-bound invites by design.

The letter shows the signup URL and carries RFC 8058 one-click unsubscribe
headers. `GET /invitation-letters/unsubscribe` only renders a confirmation;
`POST` sets `invites.letter_unsubscribed_at` idempotently. Unsubscribe affects
future letters only. Confirmation, button and success copy support the same
three letter languages. The signed `invitation-unsubscribe-v1:uuid:locale`
payload and HMAC format are unchanged; previously issued `en`/`zh` tokens
remain valid, and `zh-Hant` now round-trips. A one-shot Resend poll records
`letter_delivery_event`;
bounced, complained, suppressed, and failed events trigger an ops alert,
without changing invite or waitlist state. `GET /auth/invite-email` returns
the bound email, if any, for signup's read-only email field; redeem and
account-email verification retain their existing checks. The public
invite-email lookup uses the existing signup IP window limits in its own
bucket. The Next.js signup page forwards Caddy's visitor IP headers on its
server-side lookup, as the signup action already does, so unrelated visitors
do not share the frontend container's limit.

Invitation letter links include the recipient's UI locale as `?lang=`.
`/signup` applies valid values through `setLocale`, persisting the choice for
later pages; this does not introduce URL-based locale routing.


### Waitlist automatic invitations (issue #672)

`waitlist-auto-invite-daily` runs at 10:00 ET every day, including weekends,
with quiet classification `False`. `WAITLIST_AUTO_INVITE_DAILY_LIMIT`
defaults to 10; 0 returns `disabled` before opening a session, sending, or
emailing. `ADMIN_ID` is the explicit creator passed to the shared letter
service by both Ops and the task.

Eligible entries are pending, their email is not already a user, and no
invite for that email has `letter_unsubscribed_at` set. Candidates are
ordered by first `created_at`, then `id`. Before issuance the shared service
locks and refreshes the entry with `populate_existing`; automatic calls
require it to remain pending. A changed entry is skipped without consuming
an attempt. Manual calls may still re-send to invited entries.

The quota is the daily limit minus all `invites.letter_sent_at` values in
the ET calendar day's half-open interval, including manual letters. This
is a run-start snapshot: concurrent manual sends or runs can overshoot,
as accepted by the owner. No quota lock or counter is added. One run makes
at most the remaining number of attempts, including failures.

The single send transaction rolls back failures to the pre-call state.
Failed automatic candidates remain pending and are retried on a later run;
the digest counts and lists those failures separately and includes them in
eligible applicants still waiting. A database failure before invitation
creation follows the same task handling. No Celery retry mechanism is added.

The attention list includes pending entries that have unsubscribed; invited
entries whose link was generated but not recorded as sent, or whose latest
letter bounced, complained, failed, or was suppressed. Since issue #872, any
entry whose email already belongs to a user (`signup_email_taken`) is skipped
regardless of status, and the "already a registered user" reason is removed.
Reasons are merged in that order. Registered, activated, and
rejected entries are excluded. The latest letter is selected by `created_at`.
Reasons about unsent or undeliverable links never apply to pending entries; a
manual reset with a revoked old link is eligible for a fresh letter. Since
issue #814 an expired or revoked link is no longer an attention reason, so it
alone never triggers the digest; invitation status is not changed.

The digest is sent when at least one attempt occurred or the attention
list is non-empty. It contains the ET date, sent count, earlier-today count,
limit, failed count, waiting count, sent recipients with language names,
failed emails, and attention reasons. Empty sections say `- none`; there
are no ids. It calls `send_ops_alert` with INFO severity and one key per ET
date. Actual provider behavior, including a same-day key with changed body,
is verified only in a separately owner-authorized deployment test.

Deployment must rename the production `DEV_USER_ID` variable to required
`ADMIN_ID` and use the owner's new root UUID before startup. Local shared
`.env.local` may temporarily retain the old extra variable for other
worktrees. No Admin users row, new migration, or foreign-key change is
part of this feature. Historical invite ownership and referral behavior
are unchanged. Issue #674 kept the report-currency audit foreign key and
records Ops changes as NULL `actor_user_id` plus `source=admin`.

### Self-service account deletion (issue #644)

Profile's danger zone uses `GET /me/account-deletion` to disclose two-decimal
string balances (`cash_balance`, `refundable_cash`, `gift_balance`) and the
boolean `subscription_active`. Refundable cash is the remaining amount of
Paddle purchases made within the last 120 days, capped by the current cash
balance and floored at zero. Exactly 120 days remains in the window.

`GET /me/account-deletion/altcha-challenge` issues a purpose-distinct,
stateless three-minute Altcha challenge. All three deletion endpoints use
`current_principal`; personal API tokens cannot authenticate them.

`POST /me/account-deletion` accepts `confirm_email: string`,
`relinquish_cash: Decimal` (default zero), and `altcha: string | null`
(default null). It takes the same refreshed user row lock as every ledger
writer, compares normalized email, and requires the submitted amount to
equal the locked cash balance.
After the email and exact-balance checks, negative cash
returns 409 `account has a negative balance; contact info@portfonia.com`,
without deleting anything. Profile shows the localized support message.
For positive cash, a valid deletion proof is required and the full amount
is recorded as a cash `relinquish` debit with actor type `user`. Gift needs
no separate ledger write; unused subscription time is not returned.

Local purge and flush precede the mocked-in-tests Supabase Auth deletion;
Auth deletion precedes commit. Success is 204. Email mismatch returns 409;
stale balances return 409 `balance_changed`; invalid or
expired proofs return 400 `invalid captcha`. An Auth provider error rolls
back all local changes and returns 502. A commit failure rolls back, logs
only the user id, alerts Ops when Auth deletion preceded the commit, and
returns 500; recovery is an Ops action. There is no server state between
client dialogs, grace period, undo, confirmation email, or self-service
refund endpoint.

Shared purge now unlinks invite emails and waitlist references matching the
normalized account address, invites redeemed by the user, and invites
referencing the matching waitlist entries, then deletes those waitlist
entries. It preserves invite usage/letter/revocation history and the signup
grant fingerprint. Both Ops routes expose `waitlist_entries` and
`invite_emails_cleared` counts; their refusal order and Auth-first ordering
are preserved.

The first dialog discloses personal-data deletion, accounting retention and
the one-way signup fingerprint, API-token removal, subscription termination,
positive gift balance, and the new-invitation/no-second-grant consequences
of re-registration. Positive cash opens a separate dialog with refundable
amount disclosure, support contact, a fresh email signature and Altcha.
Closing discards inputs and proof; balance/proof errors close the flow and
require restarting. Success clears the local Supabase session in the
browser (`createClient().auth.signOut({ scope: "local" })` from
`lib/supabase/browser`) and navigates to `/` with `router.replace`. This
must not be a Server Action (issue #667): a Server Action is a POST to
`/profile`, and once the Auth user is deleted `proxy.ts`'s `getUser()`
fails, so the route guard redirects that POST to `/login` before the action
runs and the client reports a failure for a deletion that succeeded.
Privacy Policy copy in all three catalogs discloses the fingerprint,
API-token/waitlist removal, and self-service deletion on Profile.

Deployment includes a ledger CHECK-constraint migration. Downgrade fails
while retained rows use `relinquish` or actor type `user`. Implementation
and tests do not authorize merge, deployment, or a production deletion.


### User referrals (issue #675)

Profile submits `POST /me/referrals` with the caller JWT and an email plus UI
locale (`en`, `zh-Hans`, `zh-Hant`). Normalize with strip/lowercase and reject
only blank email with 422, matching public waitlist behavior. The browser
input is `type="email"`. The fixed-window key
`referral:{user_id}:{today_et()}` allows `REFERRAL_DAILY_LIMIT` submissions
(default 50) per ET day; excess returns 429, Redis failure 503. Own email,
existing user email and existing waitlist email are no-ops. A unique insert
race is rolled back and treated as a no-op. Every accepted request returns
`200 {"received": true}` without revealing account or referral progress.

New entries are pending, `source='referral'`, with nullable UUID
`referrer_user_id` pointing at the caller (no FK). Existing entries default to
`source='organic'`. Only a new entry queues the public waitlist's plain-English
notice, adding `Referred by: {referrer email}`, after commit. Enqueue errors
are logged without changing success. There is no Altcha or user history
endpoint. The #672 sender, eligibility, quota and digest are unchanged; #870 later retired the public endpoint. Sent invites retain `created_by` as the root Admin;
never put the referrer there, because attribution comes only from
`waitlist_entries.referrer_user_id` and `created_by` is never read for it.

Signup saves the redeemed invite id and calls `resolve_attribution` with the
normalized `email` after flushing the new user. The router supplies the root
UUID explicitly. A linked referral entry whose referrer still exists sets
`invited_by` to that user and `grand_invited_by` to that user's `invited_by`, or
root if NULL. Since issue #872, when no invite token is given (website or agent
signup), `resolve_attribution` looks up a `waitlist_entries` row with the same
normalized `email` and `source='referral'` and applies the same rule. Organic/plain
invites, missing records, and deleted referrers set both to root. Invite creator
is never read for attribution. Neither field has a FK, and attribution is
immutable except purge clearing. No root user row is created. Migration
`d67500000001` backfills both fields on every existing user to `ADMIN_ID`.
Before any change it refuses to run if a `users` row has the `ADMIN_ID` id,
which catches a deployment that renamed `DEV_USER_ID` without changing its
value to the #672 non-account root UUID.

Purge clears both attribution fields on other users pointing at the deleted
user, exposing `users_grand_invited_by_cleared` beside the existing count.
Ops purge requires exactly zero cash; non-zero cash returns 409
`user has a non-zero cash balance; settle it to zero first`. Existing cash
credit-adjustments support manual settlement. Self-service negative cash
is refused with the support message; positive cash keeps #644 relinquishment.
Both retain accounting history and unlink the account's waitlist/invite email
bindings. Ops waitlist list/by-email/id views add `source` and
`referrer_email`, which is NULL when the referrer has been purged.

First-subscription and purchase rewards, negative cash and refund handling
are specified in [Credit ledger](credit-ledger.md#referral-rewards-and-refund-clawbacks-issue-675).


### Account activity log (#880)

`user_activity` records small account events without holding contents.

| Column | Stored value |
| --- | --- |
| `id`, `occurred_at` | Bigint identity and timezone-aware timestamp written in ET |
| `user_id`, `event`, `detail` | Nullable user FK, event name and small JSON metadata |
| `client_ip`, `user_agent` | Request client IP and raw user agent (512 characters; NUL replaced); null without a request |

Next.js server-side backend calls (`server-api.ts` and the upload, what-if, unsubscribe-confirm and verify-email-confirm handlers) forward the browser's `X-Forwarded-For` and `User-Agent` through `forwardedClientHeaders()`, so those rows carry the visitor's values (#884).

Events are `login`, `page_view`, `subscription`, `holdings_change`, `upload`,
`download`, `questionnaire`, `token`, `email`, `admin_call` and `settings`.
Page views record each signed-in pathname change without deduplication.
A new sign-in session updates `users.last_login_at` once through an 8-hour
session key. Unbound Ops verification confirmations and every admin call,
including 401s, have a null user. Admin metadata contains the route template,
method, status and duration, without parameter values.

The existing daily operational cleanup deletes rows older than 90 days in
1,000-row batches. Account purge deletes that user's rows. There is no size
cap. Holding identifiers, names, quantities, costs, accounts and notes are
never copied into activity metadata.

Ops reads JSON through `GET /admin/activity` with the Ops bearer token.
Optional filters are `email`, `user_id`, repeatable `event`, and inclusive ET
`start`/`end` dates (default last seven days, maximum 90 days). `limit`
defaults to 1,000 and caps at 5,000. Results are newest first and include
existing `api_audit_log` rows as `api_call`, without duplicating their writes.
Unfiltered reads include null-user rows; a user filter excludes them and an
unknown email returns `[]`. There is no activity UI or export.


## Session cap measured from token authentication — issue #890 (2026-11-22)

A browser returning more than eight hours after login could remain
authenticated when its Redis records had expired. The lifetime check
treated a missing marker as a new session and started another eight-hour
window at the next request. The cap now uses the earliest numeric timestamp
in the token's `amr` claim and rejects tokens without a usable authentication
time. Missing Redis records cannot restart this clock. The 15-minute idle
check and frontend behavior are unchanged.

- #926 (2026-12-23): The signup Altcha widget sets `auto="onload"` so it completes without a click and refreshes on expiry; server-side Altcha verification, expiry and signup rate limits are unchanged.
- #927 (2026-12-23): Added OAuth 2.1 dynamic registration, PKCE authorization, session-only `/me/agent-connections/*` consent and revocation backed by `oauth_clients`/`oauth_requests` and a stateless `/mcp` server; `/mcp` rejects session JWTs and personal tokens remain rejected by session-only routes.
- #927 (2026-12-23): Added `/connect` to `PROTECTED_PATH_PREFIXES` with `frame-ancestors 'none'` and preserved `next` from `/login` through `/signup` when it resolves to `/connect`.
- #931 (2026-12-23): Removed the OAuth 2.1 flow, `/me/agent-connections/*`, `/mcp`, `/connect` and `next` forwarding for `/connect`, and dropped `oauth_requests` and `oauth_clients` in migration `k93100000001`.

- #932 (2026-12-23): Added `users.password_set` (migration `k93200000001`, server default `true`), extracted shared `create_account` and `enqueue_account_verification` helpers in `app/routers/auth.py` for web and agent signup, added `auth_provider.set_auth_password` (`PUT /admin/users/{sub}`) for setting the first password during account-email confirmation, and routed `POST /auth/forgot-password` to `create_verification(..., purpose="account_email")` when `password_set` is false (`ResendTooSoon` treated as sent, `VerificationSendFailed` mapped to 503).

## 30-day remembered sessions, device list and password checks — issue #960 (2026-12-27)

- **Table `user_sessions` (migration `k96000000001`)**: stores `id` (UUID PK), `user_id` (FK `users.id` `ON DELETE CASCADE`, indexed), `session_id` (unique JWT `session_id` claim, never returned), `signed_in_at`, `last_seen_at`, `remembered` (default false), `user_agent` (nullable, up to 512 chars, stored only when starting with `Mozilla/`), and `revoked_at`. `user_purge.py` explicitly deletes `user_sessions` next to `user_activity`.
- **`current_principal` enforcement and activity log**: after user lookup, reads `user_sessions` by `claims.session_id`. Revoked rows return 401 immediately. Remembered rows bypass `is_idle` and `session_lifetime_expired` and instead return 401 when `last_seen_at` is older than 30 days. Non-remembered or missing rows keep the 15-minute idle timeout and 8-hour lifetime cap. On a missing row, inserts with `ON CONFLICT (session_id) DO NOTHING RETURNING id`; the winning insert records `last_login_at` and the `login` `user_activity` row, replacing the `activity:login:*` Redis key. If the initial session insert or commit fails, rolls back and raises 503 (`UNAVAILABLE_DETAIL`). Existing rows refresh `last_seen_at` at most once per 60 seconds and backfill `user_agent` when null; a failed metadata update on an existing row rolls back without failing the request.
- **Web session endpoints (`/me/sessions*`, JWT only)**: `POST /me/sessions/current/remember` marks the caller's row remembered if `authenticated_at` is within 10 minutes (else 403 `recent_sign_in_required`); `GET /me/sessions` lists active rows ordered by `last_seen_at` desc with parsed `browser`/`os`, `remembered`, and `current`; `DELETE /me/sessions/current`, `DELETE /me/sessions/{id}` (404 when not an active row of the user), and `DELETE /me/sessions?keep_current=<bool>` revoke rows. `GET /auth/session-status` adds `remembered: bool`.
- **Frontend login, idle timer, logout, and Profile**: `/login` adds an unchecked-by-default 30-day checkbox gated by a confirmation dialog; `useSession` exposes `remembered` and `useIdleLogout` does nothing when true; `logout()` calls `DELETE /me/sessions/current` (best-effort) then `signOut({ scope: "local" })`. Profile renders "Where you're signed in" with per-device Sign out and "Sign out all devices" (dialog linking `/agent`, then `DELETE /me/sessions`, `signOut({ scope: "global" })`, `router.replace("/login")`).
- **Passwords**: change-password verifies the current password with a separate non-persisting Supabase client (`createEphemeralClient`), signs that client out with local scope, calls `updateUser({ password, current_password })` on the user's session, and calls `DELETE /me/sessions?keep_current=true`. `/reset-password` derives its state from a single `init()` effect (no `onAuthStateChange` subscription): when `window.location.hash` holds an implicit recovery fragment (`type=recovery`, `access_token`, `refresh_token`), it checks `amr` (`otp`, `magiclink`, or `recovery`) on the fragment's `access_token` first (clearing the fragment and showing the email-link message without calling `setSession` if false), then calls `setSession`, clears the fragment with `history.replaceState`, and re-checks `amr` on the resulting session (a rejected `setSession` shows the email-link message); without a fragment it checks `getSession()`. After a successful reset it calls `DELETE /me/sessions`, signs out with local scope, shows the success message for 2 seconds, and redirects via `router.replace("/login")`.
- **Account deletion**: `POST /me/account-deletion` requires `password: SecretStr`. Before `_lock_user`, checks email, applies a fail-closed 5-per-15-minute per-user Redis rate limit (`rate_limit_account_deletion`, renamed to `rate_limit_password_check` in #965), and verifies the password via `auth_provider.verify_user_password` (`POST {issuer}/token?grant_type=password` with anon key + best-effort local logout). Wrong password returns 403 `password_incorrect`; provider failure returns 502; 6th attempt returns 429. The Profile deletion dialog renders the password field on the submitting step and stays open on wrong password.

## Passkeys — issue #965 (2026-12-27)

- **Supabase browser clients (`frontend/src/lib/supabase/browser.ts`)**: `createClient()` enables `auth: { experimental: { passkey: true } }`. `createPasskeyCheckClient()` creates a separate non-persisting `@supabase/supabase-js` client (`persistSession: false`, `autoRefreshToken: false`, `detectSessionInUrl: false`, `storageKey: "portfonia-passkey-check"`) used only during account deletion so the page's session is not replaced.
- **Token claims (`auth_provider.py`)**: `AccessTokenClaims` adds `passkey_at: float | None`, set to the latest numeric timestamp of any `amr` entry with `method == "passkey"`.
- **Password check (`POST /me/password-check`, JWT only)**: verifies the current password via the shared `_check_user_password` helper and `rate_limit_password_check` (`rl:password_check:user`, 5 attempts per 15 minutes, shared with password-based account deletion). Returns 204 on success, 403 `password_incorrect`, 429 on limit, 502 on Auth failure, and 503 when Redis is unavailable.
- **Account deletion with a passkey (`POST /me/account-deletion`)**: `password` is optional and `passkey_token: SecretStr | None` is added; providing both or neither returns 422. With `passkey_token`, after the email check, the backend verifies the token via `verify_access_token`, requiring `claims.sub == user.auth_subject` and `claims.passkey_at` within 5 minutes (otherwise 403 `passkey_invalid`, no state change, no password attempt counter).
- **Frontend & public surfaces**: `/login` renders the 30-day checkbox first, followed (when `window.PublicKeyCredential` exists, with server snapshot `true` to prevent layout shift) by the primary "Sign in with a passkey" button, its error slot, and an "or use your email" divider above the email/password form and outline "Log in" button (updated in #999 PR B; calling `signInWithPasskey()`, optionally `POST /api/me/sessions/current/remember` when the 30-day box is checked, and full navigation to `safeNext(next)`). Profile adds a "Passkeys" card after "Where you're signed in" (list, delete confirmation dialog, two-step password-checked add dialog), the deletion dialog offers "Use a passkey instead" via `createPasskeyCheckClient()` when supported and at least one passkey exists, the "Sign out all devices" dialog notes that passkeys remain active, `/reset-password` continues to reject `passkey`-only sessions, and the Privacy Policy "Information We Collect" section discloses passkey metadata storage in all four locales.

## Daily visitor activity and Web signup conversion digest — issue #973 (2026-12-30)

- **Public-page capture and visitor linkage**: `next.config.ts` sets `skipProxyUrlNormalize: true`; `proxy.ts` strips `_rsc` from `/login?next=` redirects, propagates the 24-hour `pf_vid` cookie (`HttpOnly`, `Secure`, `SameSite=Lax`) on `X-Portfonia-Visitor-Id` (read by `signup/actions.ts`, `server-api.ts`, `/api/*` and `/internal/activity/public-page`), classifies crawlers once at capture (`frontend/src/lib/public-activity.ts`: named SEO monitor families, then missing/blank user agents, those without the `Mozilla/` prefix (#975) and generic bot tokens as `Other bot`, forwarding empty `User-Agent: ""`), and skips non-public paths, prefetches and the owner's own probes (`PortfoniaSEOMonitor`, `Homepage health observation`). `internal_activity.py` rejects `X-Forwarded-Host` with 404. `POST /auth/signup` records `web_signup` via `create_account(..., after_flush=...)`, `current_principal` records `visitor_id` on `login`, and Agent signups reuse `token` (`source="agent_signup"`).
- **Scheduled SQL digest**: `daily-activity-digest` (`admin_tasks.send_daily_activity_digest`, 08:00 ET, `API_QUIET_BEAT_ENTRIES["daily-activity-digest"] = False`) aggregates `[T-24h, T)` and `[T-48h, T-24h)` in PostgreSQL (`activity_digest.py`), excluding `holdings_change`, Ops and system work, computing first-touch visitor-linked Web conversion (excluding logins to accounts not created by that visitor in the window), 30-minute Web splits, Agent spans, email/IP masking and `send_ops_alert(..., severity="INFO")`. Anonymous rows on a known IP that calls at least 10 distinct Agent endpoints without a `user_id` within the window are reclassified at report time as `Scanner` (excluded from Web IP counts, page views and conversion, never affecting declared crawlers or signed-in rows; #977). `Multi-page visitors (2+ pages)` counts signed-out visitor identifiers with at least two distinct public paths, excluding crawlers and scanners; browser-like programs can still be in it, so it is an upper bound on engaged visitors (#983). Agent calls split into `Agent account calls` and `Anonymous Agent calls`. The detail list shows only signed-in accounts, Agent calls and multi-page visitors; crawlers, scanners and single-page signed-out visitors appear only as totals (#983). Privacy Policy disclosures in all four locales are updated to match.

## Caddy edge rate limits — issue #986 (2027-01-01)

- **Custom Caddy build (`caddy/Dockerfile`)**: builds `caddy:2.11.9` with `github.com/mholt/caddy-ratelimit` (pinned commit) into `caddy:2.11.9-alpine`, tagged `portfonia-caddy` in `docker-compose.yml`. `PROXY_SELF_IP` is passed fail-closed (`${PROXY_SELF_IP:?required}`) and holds the host's public address.
- **Per-address sliding 5-minute limits (`Caddyfile`, keyed on `{remote_host}`, `log_key` off; global `log default` excludes `http.handlers.rate_limit` so rejection logs never emit `remote_ip`)**:
  - `auth.portfonia.com`: `POST` to `/auth/v1/token` (with or without trailing slash) limited to 10/5m; `POST` across `/auth/v1/signup`, `/auth/v1/otp`, `/auth/v1/magiclink`, `/auth/v1/recover`, `/auth/v1/resend` and `/auth/v1/verify` (each with or without trailing slash) limited to 2/5m combined. Both zones exclude `remote_ip {$PROXY_SELF_IP}` so server-side calls from the site's own host are not limited; `OPTIONS` and `GET` are not matched.
  - `portfonia.com`: `POST` outside `/api/*` limited to 10/5m.
- **429 error shape on `auth.portfonia.com`**: `handle_errors` preserves `Retry-After`, sets `Access-Control-Allow-Origin: *`, and returns `{"code":429,"error_code":"over_request_rate_limit","msg":"Request rate limit reached"}` so the browser auth client reads it as a standard auth error. The `portfonia.com` access log filter fields are unchanged.

## Account email change — issue #999 (PR A, 2027-01-02)

- **`auth_provider.set_auth_email(sub, email)`**: updates the Auth user via `PUT /admin/users/{sub}` with `{"email": email, "email_confirm": true}`, raising `AuthProviderError` on transport error or non-200/204 status without logging the address.
- **Endpoint `POST /me/account-email` (JWT only)**: body `{email, password?, passkey_token?}` with exactly one credential (422 otherwise), sharing `_verify_reauth` with `POST /me/account-deletion` before checking address availability. Agents cannot change the account email.
- **Service `app/services/account_email.py`**: `request_change` locks the user, validates via shared `email_recipient.normalize_and_validate_email`, rejects `same_as_account` (422) and `signup_email_taken` (409 `email_unavailable`), swaps immediately (`apply_change(swap=True)`) when matching a verified `delivery_email`, or sends a `new_account_email` verification link and records a `settings` activity (`{"setting": "account_email", "value": "requested"}`). `apply_change` updates `users`, supersedes pending/undeliverable `account_email`, `new_account_email`, and matching `delivery_email` rows, flushes (mapping `IntegrityError` to `email_unavailable` before Auth), runs `grant_signup_credits`, updates Auth, and commits; on Auth or commit failure it attempts one Auth restore to the old address while the user lock is still held (sending `send_ops_alert` with user id only if restore also fails) and then rolls back. After commit, if `old_verified_at` was set, enqueues `send_account_email_changed_notice_task` (`_ACCOUNT_EMAIL_CHANGED_COPY`) to the old address.
- **Frontend**: Profile's Account card adds `ChangeAccountEmailDialog` (password or passkey via `createPasskeyCheckClient()` with local sign-out, live swap vs verification explanation, `router.refresh()` on success). `frontend/public/agent.md` and `frontend/public/llms.txt` direct users to Profile.

## Google sign-in and sign-up — issue #1000 (PR A, 2027-01-02)

- **Configuration and schema**: optional `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `app/core/config.py`; backend reads both via `.env`, frontend reads `GOOGLE_CLIENT_ID` at runtime via `docker-compose.yml` (not `NEXT_PUBLIC_`, not a build arg). When unset, Google buttons are hidden and `/auth/google*` / `/signup/google` return 404. Migration `k10000000001` adds `users.google_subject TEXT NULL UNIQUE`; `users.password_set` comment updated so `false` means only an agent-created account awaiting its first password.
- **Backend (`app/services/google_sign_in.py`, `app/routers/auth.py`)**: `POST /auth/google` (10/min per-IP via `rate_limit_google_auth`, `intent="signin"` in PR A) exchanges the authorization code at `https://oauth2.googleapis.com/token` using `redirect_uri={FRONTEND_URL}/auth/google/callback`, verifies the RS256 ID token against Google's JWKS (`aud`, `iss` in `accounts.google.com` / `https://accounts.google.com`, `exp`, `sha256(nonce)`), rejects `email_verified != True` with 409 `google_email_unverified`, and decides in order: match `google_subject` (active → `sign_in`, inactive → 400 `google_failed`), no user by email → `signup_required`, inactive email match → 400 `google_failed`, other `google_subject` → 409 `google_other_account`, verified email + authoritative (`@gmail.com` or `hd`) → store `google_subject` and `sign_in`, otherwise → 409 `google_connect_in_profile`. `POST /auth/google/signup` (`rate_limit_signup`, no Altcha) re-verifies the ID token, requires `tos_accepted: true`, calls `create_account` with a random unstored password and `password_set=True`, sets `google_subject` and records `web_signup` (`method: "google"`), grants signup credits and sets `email_verified_at` immediately when authoritative, or queues `enqueue_account_verification` when not. `code`, `id_token`, and `nonce` are redacted in 422 validation errors.
- **Frontend**: `GET /auth/google/start` (`intent=signin`) stores random `state`/`nonce` and flow params in `pf_google_flow` (`HttpOnly`, `Secure`, `SameSite=Lax`, 10 min) and redirects to Google with `redirect_uri={SITE_URL}/auth/google/callback` and `nonce=sha256_hex(raw nonce)`. `GET /auth/google/callback` clears `pf_google_flow`, verifies `state` (constant-time) before calling `POST /auth/google`, either signs in via `supabase.auth.signInWithIdToken` (plus remember if requested) and redirects to `safeNext`, or sets `pf_google_pending` and redirects to `/signup/google` (noindex). Shared `GoogleSignInButton` renders on `/login` (below passkey, above divider; first with divider when passkeys unavailable) and `/signup` (above form with divider). `proxy.ts` is unchanged (`/auth/google/*` and `/signup/google` are neither protected nor tracked). Privacy Policy (`legal.privacy.sections[1].body`), `agent.md`, and `llms.txt` updated.
