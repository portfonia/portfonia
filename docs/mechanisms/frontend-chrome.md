# Frontend chrome (header/nav)

### Frontend chrome (header/nav) convention — implemented (issue #146/#148)

**Every route shares ONE header/nav component (`frontend/src/components/site-header.tsx`),
rendered once from the root `app/layout.tsx`.** Do not add a second
per-route header implementation — that duplication (`HomeNav` vs a separate
`SiteHeader`) is exactly the bug this convention fixed; see Obsidian
`Hermes/Portfonia/Portfonia Concept & Design.md` §10 addendum (2026-08-14)
for the full before/after and decision rationale.

- **Current shape**: `SiteHeader` renders as a `<header>` landmark
  (floating rounded pill, `sticky top-4`, backdrop-blur). `AppShell`
  (`frontend/src/app/_components/app-shell.tsx`, renamed from the old
  home-only `HomeShell`) and `LocaleProvider` both wrap the whole app from
  root layout, not just the home page. Universal on every route:
  brand/home link, theme control (in the bar at `sm` and above, in the menu below `sm`),
  and the Get Started dropdown menu
  (`components/get-started-menu.tsx` — auth-gated entry registry: guest
  sees only Log in; authed sees the full `AUTHED_ENTRIES` list (Profile,
  Holdings, Portfolio, Questionnaire, as of issue #320/PR #322 — the
  standalone Edit holdings entry issue #320/PR #322 originally added
  alongside Portfolio was removed by issue #319/PR #321's nav-entry
  dedup, which landed and merged first; see that entry's own PR for the
  count each new route added) plus
  email + Log out, in that order — issue #214 follow-up originally added a
  "Home" entry as an explicit way back to `/` from any inner page,
  replaced by Profile in issue #220 (see below)). Home-only
  (`pathname === "/"`): the locale
  switcher, plus the brand link's target changes to `#top` (in-page jump)
  instead of `/`. The four marketing anchor links were REMOVED from the
  bar (issue #207) — the marketing sections remain on the home page
  itself, reachable by scrolling, not via bar shortcuts. The old
  `AuthStatus` component is deleted; the Holdings standalone button is
  gone (Holdings lives inside the menu).
- **Session display trusts only a verified `getUser()`** (`hooks/use-
  session.ts`) — never the locally-cached `INITIAL_SESSION`/`SIGNED_IN`
  event payload. Re-verifies on: mount, focus/visibilitychange, an
  `onAuthStateChange` event fired by the browser-side SDK itself, AND
  (issue #214) every `pathname` change — `login()`/`logout()` are Server
  Actions that `redirect()`, and `SiteHeader` lives in the shared root
  layout so it never remounts across that navigation; the browser-side SDK
  never sees the server-side sign-in/out either, so without the pathname
  signal the menu would only ever catch up via the focus/visibility
  fallback, on no deterministic schedule. **Every pathname change
  re-verifies unconditionally — there is no throttling.** A grace window
  that collapsed rapid-navigation bursts into one re-verify shipped
  briefly (PR #215 review) and was reverted the same day (2026-08-26,
  real user report): the same window that collapses several link clicks
  into one call also swallowed the one pathname change that actually
  mattered — the redirect right after a real login or logout — since a
  login/logout round-trip routinely completes faster than the window. The
  menu was left showing the pre-action state (guest right after logging
  in, still-authed right after logging out) until an unrelated
  focus/visibility event happened to fire. The at-most-a-few-extra-calls
  cost of re-verifying on every hop is cheaper than that. Two
  purpose-built signals cover the two actions that are otherwise
  invisible to the next page's `useSession` instance (the component that
  triggered them is already gone by the time it mounts): `markPendingLogin()`
  (login form's `onSubmit`) tags the next `checking` window with
  `pendingReason: "login"` so the menu shows a "Logging in..." placeholder
  instead of nothing during the post-redirect verification. Signup uses
  the same `markPendingLogin()` signal (post-signup redirects to
  `/questionnaire?onboarding=1` as of issue #221 — see that section below,
  not `/holdings` anymore). `clearPendingLogin()` disarms it if login/signup returns
  an error instead of redirecting, so a later ordinary navigation does
  not show a stale "Logging in..." placeholder. `markOptimisticLogout()`
  (Log out button's `onClick`) flips the state to `guest` immediately so
  the click is not gated on the round-trip. The Server Action can still
  fail (`signOut()` / network); the click handler catches a non-redirect
  rejection, calls `revalidateSession()` to drop the optimistic guest
  state, and shows a visible error. `redirect()`'s `NEXT_REDIRECT` throw
  is success, not failure.
  `getUser()` itself is bound by an 8s timeout + one retry (timeout only,
  not on an immediate network error) — `auth.portfonia.com` (the Caddy
  reverse-proxy routing around direct Supabase connectivity issues) has
  been observed spiking
  well past its normal sub-second response under network jitter.
- **`lang` attribute is route-scoped, not just component-scoped**:
  `AppShell` only follows the selected locale on `/`; every other route
  (still English-only via `lib/messages.ts`, no `zh` map yet) stays
  `lang="en"` regardless of what's stored in `localStorage` — a stored
  `zh` from the home page must never mislabel `/holdings`' English content
  for screen readers / in-browser translate. Covered by
  `app-shell.test.tsx`.
- **The locale switcher itself is home-only for the same reason**:
  `/holdings`' `lib/messages.ts` has no `zh` map yet; showing the switcher
  everywhere before that's fixed would let a user "switch language" on a
  page whose text never changes. Relax that gate once `messages.ts` gains
  a `zh` map — separate, unscheduled work.
- **Tests**: `frontend` had no test framework before this — vitest +
  React Testing Library were added specifically for this change
  (`npm run test`). `site-header.test.tsx` / `get-started-menu.test.tsx`
  / `app-shell.test.tsx` lock the route-conditional rendering and the
  auth-gated menu above; extend them, don't remove the
  route-parametrized assertions, if this component changes again.
- When adding a new route: it inherits the header for free by living
  under the root layout — do not wrap it in its own header/layout unless
  it has a genuine reason to opt out of the shared chrome (and if so,
  treat that as worth a design-doc note, not a silent second
  implementation).

Below `sm`, the shared `SiteHeader` bar uses tighter padding and gaps and a narrower locale trigger so its controls and focus ring fit at 375 px (#857).

### Profile page + menu icons (issue #220, 2026-08-27)

- **`AUTHED_ENTRIES`'s first entry is `profile` → `/profile`, not `home` →
  `/`.** The #214-follow-up placeholder "Home" entry is gone; the way back
  to `/` is the brand-link click only (product confirmation, Obsidian `Ring
  1-Profile Page.md` section 3: "Home was always a placeholder"). `menu.home` was
  renamed to `menu.profile` in all three locale catalogs — not added
  alongside it — since nothing else read the old key.
- **Every `GetStartedMenu` entry now carries a `lucide-react` icon**
  (`User`/`Briefcase`/`ClipboardList` for the three authed entries as of
  this issue — `Pencil` and `ChartPie` were added for Edit holdings/
  Portfolio by later PRs, see `AUTHED_ENTRIES` in
  `components/get-started-menu.tsx` for the current, authoritative list;
  `LogIn`/`LogOut` for guest login and manual logout), `aria-hidden="true"`
  since the adjacent label already carries the accessible name.
  `components/ui/menu.tsx`'s `MenuItemLink`/`MenuItemButton` switched from
  `className="block ..."` to `flex items-center gap-2 ...` to lay the icon
  and label out on one line — a shared-component change, not per-entry
  markup, so a future entry gets the same layout for free.
- **`/profile` inherits the shared header for free** (root-layout
  convention above) and is protected by the existing `proxy.ts` gate — it
  is in `PROTECTED_PATH_PREFIXES`, so an unauthenticated request redirects
  to `/login` with no route-specific code.
- **New `profile` message namespace**, translated into all three locales
  (`en`/`zh-Hans`/`zh-Hant`) from the start — issue #209's global catalog
  already covers every route, so a new route landing English-only would
  have reopened the exact per-route gap #209 closed, not stayed consistent
  with it.
- **`GET /me` full #221 shape** — see `docs/mechanisms/identity-and-auth.md`'s
  "GET /me" entry for the endpoint; this page renders `email` and
  `delivery_email` (with an explicit visible fallback-to-account-email note
  when unset — a product decision made when implementing this issue, not
  specified in the original issue text). At #220 time `missing`/
  `has_questionnaire`/`has_holdings`/`tos_accepted_at` were unused — #221
  (below) is what reads `missing` for the gap card; `has_questionnaire`/
  `has_holdings`/`tos_accepted_at` still have no frontend reader.
- **Profile redesign (issue #269, 2026-08-30):** section order was gap
  card → Email Verification → Account → Investment style → Delivery email →
  placeholders → Change password → Delete account. **Issue #390 (layout
  only, 2026-09-09):** Investment style + Portfolio overview collapse into
  one **Holdings** card (four nav buttons: `/portfolio`,
  `/portfolio/performance`, `/holdings`, `/questionnaire`); Report
  language & currency + Report schedule + Report delivery email collapse
  into one **Report management** card (row 1: language/currency/cadence
  selects; row 2: briefing email section checkboxes saving immediately via
  `PATCH /me/email-sections`, with an all-off notice when none are selected,
  added in issue #967; row 3: delivery-email display/resend/fallback). Invite and delete stay unfinished placeholders; #597 makes cadence a
  subscription selector. Current order: gap
  card → Email Verification → Account → Holdings → Report management →
  Invite → Change password → Delete account. Issue #393 moved the
  inline Change password form to `/profile/change-password` (Altcha PoW
  on that page); `/profile` keeps only a link into it. Email Verification is
  the second section (right after the gap card slot, whether or not that
  slot renders) and its render condition widened to "actionable
  pending/undeliverable records exist" OR "no verified receiving address at
  all" (both `email_verified_at` and `delivery_email_verified_at` null from
  `GET /me`). Three visual languages, deliberately distinct: neutral
  `Card`, `variant="urgent"` (soft pink fill — "complete this soon",
  gap card + Email Verification; theme-aware `--urgent` token in
  `globals.css`), and `variant="danger"` (thin red ring only, no fill —
  Delete account's GitHub-style danger zone). The delivery-email section
  renders an unverified shown address gray italic with a note and an inline
  Resend button (bound to the matching pending/undeliverable record; the
  overlap with the top section's list is intentional per the issue). Resend
  logic lives in the shared `useVerificationResend` hook — the success path
  clears the in-flight id in a `finally`, so a completed resend re-enables
  every resend button (PR #270 review finding). The no-recipient copy now
  states the send-stop — "Reports will not be sent until an address is
  verified" — since the §3.6 send-time gate is live (issue #276); issue
  #290 lifted the #280-era constraint that kept it in the weaker "so
  reports can reach you" register (issue #269's own "mirrors
  `recipient_email()`" phrasing was inaccurate — corrected in the issue
  thread).
- **Change-password Server Action** (`app/profile/change-password/actions.ts`,
  issue #393) still follows the same `signInWithPassword`-then-`updateUser`
  pattern as `Ring 1-Profile Page.md` section 3 decision 2 — verifies against
  the caller's own session email (`supabase.auth.getUser()`), never a
  client-submitted `email` form field, so a forged field can't steer whose
  password gets checked. Altcha PoW is verified against
  `POST /me/change-password/altcha-verify` first; missing/invalid PoW never
  reaches the Auth provider. `/profile` itself only links to that page.
- **Every non-implemented Profile section (delivery-email
  change, invite generation, delete account) is rendered with disabled
  controls**, never a submittable form — issue #220's requirement that
  these stay visible placeholders, not silently absent or falsely
  interactive. Portfolio overview shipped in issue #320/PR #322 — it is a
  real link into `/portfolio`, no longer in this placeholder set (see
  `docs/mechanisms/holdings-pipeline.md`'s C2 section). Issue #390 moved
  that link into the Holdings nav row (with Performance, Holdings
  management, and Investment style) and moved the cadence placeholder
  into Report management; #597 replaces the disabled cadence placeholder
  with the subscription selector below.

### Profile subscription controls and guidance (issue #597)

Profile reads `GET /me.subscription` and the two verification timestamps.
Report management offers Weekly, Mon/Wed/Fri and, only for an active plan
without pending cancellation, Cancel subscription. An account without a verified
address can select a plan and cancel like any other account and sees the
verification hint below the selector; states without an active plan show a
disabled No subscription placeholder. Selections never
optimistically change the displayed server state.

`use-subscription.ts` checks `next_adjustment_at` before any action and shows
remaining hours/minutes during the ET daily lock. It reads a quote before a
plan dialog (and the current-plan quote for cancellation's expiry). Dialog
amounts and dates come from that response, with the first-report instant
formatted in ET. An insufficient quote disables Confirm and directs the
user to credits in Account; Mon/Wed/Fri without holdings adds its warning.
All plan confirmations, including Account's Resume button, call
`setSubscription(type)`. The quote determines whether this is a no-charge
resume or a fresh charge after expiry. Cancellation calls `cancelSubscription()`.
The frontend does not call the backend resume endpoint. Five HTTP 409 codes
have translated messages; other failures use the generic error. Every successful
write closes its dialog and calls `router.refresh()`.

Account shows the subscription below Credits, with Cancel or Resume for an
active plan, an expired notice or a no-subscription notice otherwise. Notices
use the existing Badge. Welcome replaces the old weekly cadence sentence with
two plan/verification paragraphs and Choose a plan linking to `/profile`;
Portfolio remains the skip link. There is no selector on Welcome.

Successful email confirmation redirects from the server action to `/profile`.
The already-verified link state retains `emailVerification.successMessage`;
failed confirmation states are unchanged. Accepted limitations: ops-manual
verification also goes to Profile; a signed-out visitor reaches the existing
login redirect carrying `next` and, after login, the requested page, defaulting
to `/portfolio` (issue #828).
The unsubscribe page explains stopped delivery, end-of-paid-period cancellation
when no verified address remains, no return, and no automatic resume after
re-verification. These controls and copy ship with #595/#596/#599.

### Post-signup onboarding: ToS gate, questionnaire → holdings → welcome, Profile gap card (issue #221, 2026-08-27)

Canonical design: Obsidian `Hermes/Portfonia/Docs/Ring 1-Onboarding.md`.

- **`signup/actions.ts` redirects to `/questionnaire?onboarding=1`**, not
  `/holdings` — the single trigger point for `mode="onboarding"` anywhere
  in the app. `SignupForm` gained a ToS checkbox with a client-side gate
  (mirrors the existing password-mismatch `preventDefault` pattern); the
  backend's `SignupRequest.tos_accepted: Literal[True]` is the independent
  second layer, not a duplicate of the client check. **Update (issue #107,
  PR #271, 2026-08-31)**: the checkbox label now links to `/terms` and
  `/privacy` (both `target="_blank"`, so an in-progress signup form isn't
  lost) — issue #221 shipped the checkbox with no links and no `/tos` body
  page; #107 filled that gap with two separate public pages instead of a
  single `/tos` route. `tosRequired` now names both documents.
- **One implementation per screen, `mode` prop, no `/onboarding/*` tree.**
  `QuestionnaireForm`/`QuestionnairePageBody` take `mode: "onboarding" |
  "edit"` (default `"edit"`); `HoldingsManager` takes `mode: "onboarding" |
  "normal"` (default `"normal"`). Each page reads its own `searchParams.
  onboarding === "1"` (async `searchParams: Promise<...>`, same pattern as
  `signup/page.tsx`'s `invite` param) and passes the resolved mode down —
  there is no shared "onboarding context," each route resolves it locally.
- **Save always navigates away now, in both modes** — questionnaire
  onboarding Save goes to `/holdings?onboarding=1` and holdings onboarding
  Save goes to `/welcome`; edit-mode questionnaire Save goes to `/profile`.
  **Update (issue #280, 2026-08-31)**: the §2.2 table's `onboarding` row was
  wrong — questionnaire onboarding Save used to jump straight to `/welcome`,
  skipping the holdings step entirely, so only a user who *skipped* the
  questionnaire ever saw the holdings page. Save now joins Skip at
  `/holdings?onboarding=1` (design correction recorded in Ring
  1-Onboarding.md §9.1). This supersedes issue #214's
  same-path-Link-no-remount fix (which reset the questionnaire wizard's
  `step` back to 0 instead of navigating): once every successful save
  leaves `/questionnaire`, that fix is unreachable and was removed.
  Skip (a plain `Link`, never a submit — writes no row) follows the same
  table: onboarding → `/holdings?onboarding=1`, edit → `/profile`. Holdings
  onboarding mode additionally gains a "Skip for now" link to `/welcome`
  (§9.1's "holdings page save/skip" item — a plain `Link`, no rows written), hides the
  Current holdings card (which is also where Export lives, so hiding the
  card hides Export too) and the Download-template button.
- **`/welcome` is a new route**, not public (absent from `proxy.ts`'s
  `PROTECTED_PATH_PREFIXES`, same as `/profile`/`/holdings` — no route-specific
  auth code needed). Server Component `page.tsx` calls `getMeServer()`;
  the Client Component `WelcomeBody` does a `sessionStorage.
  portfonia.welcomed` dedupe check in a `useEffect` (same one-time
  client-only-reveal pattern as `locale-provider.tsx`'s restore effect —
  needs the same `eslint-disable-next-line react-hooks/set-state-in-effect`
  for the same hydration-mismatch reason) and `router.replace("/portfolio")`s a
  second same-session visit instead of re-rendering. Under the guidance
  sit Portfolio (`/portfolio`, the `menu` label) and Choose a plan
  (`/profile`, #597); the load-error branch renders neither. There
  is no Profile menu entry to `/welcome` — reachable only from the
  holdings onboarding Save and Skip flows (issue #280 moved the
  questionnaire's onboarding Save to `/holdings?onboarding=1`, so it is no
  longer a direct entry). Copy never claims a holdings-confirmation email
  was sent and never prints the current global MWF 17:00 schedule even
  though the user's own cadence is already `weekly` — that number is filled
  in only once a later cadence issue wires `weekly` into Beat. **Update
  (issue #280, 2026-08-31)**: when the receiving address (`delivery_email
  ?? email`, the same fallback the holdings line uses) has no verified
  timestamp, the delivery line claims send-stop instead of send — derived
  per scope exactly like the Profile page's issue #269 §6 rule (a set
  delivery_email is checked against `delivery_email_verified_at`, the
  account-email fallback against `email_verified_at`). **Update (issue
  #290, 2026-09-01)**: the #280 constraint ("must not claim reports won't
  be sent while #276 is open") is lifted — the welcome copy split into
  holdings status (never mentions send: `withHoldings` /
  `withoutHoldings`) and a delivery claim (`deliveryVerified`: "Reports
  will be sent to {deliveryEmail}." / `deliveryUnverified`: "Reports
  will not be sent until {deliveryEmail} is verified."). `welcome.emailUnverified` was
  removed; all three catalogs updated in lockstep (zh-Hant still gated
  out of the switcher). **Update (PR #294 review, 2026-09-01)**: the
  delivery claim mirrors Layer 2's send decision, not the #269 per-shown-
  address predicate — send-stop renders only when BOTH timestamps are
  null (the same condition as Profile's `noVerifiedRecipient` gap card);
  an unverified `delivery_email` does not block a verified account email,
  so that mixed state claims delivery to the account address instead.
  **Update
  (issue #280 item 3, 2026-08-31)**: successful login redirected
  unconditionally to `/profile` (was `/holdings`). `/login` only ever
  serves returning users — signup redirects straight to
  `/questionnaire?onboarding=1` and never passes through this action — so
  there is no new-vs-returning or onboarding-gap branch; interrupted
  onboarding is resumed from Profile's gap cards in edit mode. The
  pre-existing `/me` round-trip in `login/actions.ts` was removed with the
  branch. **Update (issues #586/#828)**: the protected-page redirect carries `next`;
  login lands on the requested page, defaulting to `/portfolio`. `/welcome`
  shows Portfolio and Choose a plan (#597) above, and a same-session revisit
  replaces to `/portfolio`. The Portfolio page title row adds Edit holdings
  (`/holdings/edit`) and Report preferences (`/questionnaire`, no query)
  beside View performance, reusing the existing `menu` labels. Edit-mode
  questionnaire Save and Skip still return to `/profile`.
- **Profile's gap card reads `GET /me`'s `missing` field** (`#220` shipped
  the full response shape already; this is the first UI consumer of
  `missing`/`has_questionnaire`/`has_holdings`). Renders nothing when
  `missing` is empty; one button per entry (`/questionnaire`, `/holdings`
  — **never** `?onboarding=1`, since that query string's only legitimate
  source is the post-signup redirect). This replaced two guard tests PR
  #228 had written to lock "Profile never renders a gap card, that's
  #221's job" — expected, since implementing #221 is what makes that
  boundary move.
- **Backend**: `report_cadence` now defaults to `"weekly"` at signup (was
  `"mwf"`); `users.tos_accepted_at` (already added in #220's migration) is
  now actually written, in the same transaction as the user insert. Admin
  manual-generate (`POST /admin/users/{id}/reports/generate`) dropped its
  no-holdings 422 — self-service `POST /reports/generate` never had it, so
  this closed a gap rather than opening one. `active_user_ids()` (scheduled
  fan-out) is untouched on purpose: it still requires a holding row, so a
  brand-new empty-book signup does not enter the still-global-MWF scheduled
  batch — that only changes once a cadence follow-up issue wires `weekly`
  into Beat and filters fan-out by `users.report_cadence`.
- **Fixed in passing**: adding `tos_accepted` as a required field exposed
  a real leak in `main.py`'s password-redaction handler for 422 bodies —
  pydantic v2's "missing field" validation error sets `input` to the
  *whole request body*, not just that field, so a sibling `password` value
  leaked in plaintext whenever a signup request failed on two fields at
  once (e.g. a valid password alongside an omitted `tos_accepted`). The
  handler now also scrubs known secret keys out of any dict-shaped `input`,
  not just errors whose `loc` mentions them directly.

### Global message catalog — supersedes the home-only locale gating above (issue #209, 2026-08-27)

The three bullets above ("`lang` attribute is route-scoped", "the locale
switcher itself is home-only", and the `npm run test` reference) describe the
2026-08-07 (#94) lightweight-i18n shortcut, now superseded. Current state:

- **One catalog, no more per-route text split.** `home-messages.ts`
  (`{en, zh}`) and `messages.ts` (English-only) are both deleted. Every
  in-product string lives in `frontend/src/locales/{en,zh-Hans,zh-Hant}.json`
  (see `frontend/src/locales/README.md` for the full mechanism), read via
  [next-intl](https://next-intl.dev)'s `useTranslations()` /
  `useHomeMessages()` (a thin `t.raw()` wrapper kept for `home-sections.tsx`'s
  existing object-access code shape). `zh` is renamed `zh-Hans`; `zh-Hant` is
  new (LLM-drafted, pending native-speaker review — see the README).
- **`lang` now always follows the selected locale, on every route, on the
  real `<html>` element** — the `pathname === "/"` gate described above is
  gone. `LocaleProvider` (not `AppShell`) owns this: it's the one place
  `locale` state changes (the storage restore and `setLocale`), so a
  `useEffect` there sets `document.documentElement.lang` directly. An
  earlier version of this PR only set `lang` on `AppShell`'s wrapper `<div>`
  — real, never on `<html>` itself, which `layout.tsx` still renders
  as `lang="en"` server-side at that time (issue #702 adds URL locales
  for public SEO pages, documented below) —
  caught by review (blacktomb42, PR #226) since screen readers and
  in-browser translate key off the real element. `AppShell` still also sets
  `lang` on its wrapper div (redundant with the fix, kept because
  `app-shell.test.tsx` already covered it and removing it added no value).
  `GetStartedMenu` and `SiteHeader` no longer branch on `isHome` for text
  either: that branch (home read `nav.*`, everywhere else read the
  English-only `menu.*`) was the root cause of the mixed-language menu bug
  (issue #207/PR #208 — Get Started/Login/Logout came from `home-messages`,
  Holdings came from `messages.ts`). One `menu` namespace, used identically
  everywhere, fixes it structurally rather than patching the specific label.
- **The locale switcher is no longer home-only** — it shows on every route,
  since every route now actually changes language when it's used. It also
  only ever offers reviewed locales: `zh-Hant` is excluded from `LOCALES`
  (`frontend/src/locales/index.ts`) until a native speaker signs off — see
  the locales README's "zh-Hant review status" (also fixed after the same
  review round: the catalog existed but was still switcher-selectable).
- **No URL-based locale routing (partially superseded by #702 for public
  SEO pages only; see below).** Concept & Design's frontend engineering
  constraint 3 calls for `next-intl` with `/en`/`/zh-Hans`/`/zh-Hant` URL
  prefixes and SSR of the selected locale. Issue #209 explicitly required
  settling that question at implementation time rather than silently
  keeping the client-only shortcut — the product owner's call was to keep
  `localStorage` + client state, not add URL prefixes. Consequence: locale
  is only known client-side, so `/login`, `/signup`, and `/holdings` (all
  Server Components, for their own server-side data needs) each split their
  translated text into a small Client Component (`login-heading.tsx`,
  `signup-heading.tsx`, `holdings-heading.tsx`,
  `questionnaire-page-body.tsx`) — see `frontend/src/locales/README.md`'s
  "No URL-based locale routing" section for the full reasoning and the
  first-paint-flash tradeoff this accepts. Server Actions
  (`login/actions.ts`, `signup/actions.ts`) have no other way to know the
  visitor's locale either, so the client form submits it as a plain hidden
  field.
- **Structural lint**: `eslint-plugin-i18next`'s `no-literal-string` rule is
  wired into `eslint.config.mjs`, scoped to `src/app/**` and
  `src/components/**` (excluding tests) — a hardcoded user-facing string in
  JSX now fails lint instead of silently reintroducing what this issue just
  centralized.
- **Tests**: the test runner is `bun run test` (bun replaced npm as this
  project's package manager before this section was written — the `npm run
  test` reference above predates that). `site-header.test.tsx` /
  `get-started-menu.test.tsx` / `app-shell.test.tsx` still lock the
  auth-gated menu and chrome shape; they no longer parametrize by route for
  locale-visibility (there is nothing route-conditional left to test there).
  `frontend/src/locales/locales.test.ts` locks the three catalogs'
  structural shape in sync; `glossary-consistency.test.ts` locks the
  UI/report-glossary overlap terms (Custodian,
  `[Established]`/`[Probable]`/`[Speculative]`) against
  `backend/config/i18n_glossary.yml`.

### LocaleSwitcher rebuild on MenuDropdown + flag-icons (issue #350 item 4)

`components/locale-switcher.tsx` was a plain native `<select>` — rebuilt on
the same `MenuDropdown`/Base UI `Menu` primitives `GetStartedMenu` already
used, for a consistent dropdown affordance across the header. Adds
`flag-icons` (MIT-licensed, SVG, ISO 3166-1-alpha-2 codes) as a per-locale
flag: English → `us`, Simplified Chinese → `cn`, Traditional Chinese →
`tw`. Same change lifted `zh-Hant`'s `UNREVIEWED_LOCALES` gate (see
"Global message catalog" above and `frontend/src/locales/README.md`'s
"zh-Hant review status" for that gate's full history) — the product owner
chose to ship the LLM-drafted catalog without native-speaker review rather
than wait, a deliberate logged decision, not an oversight. `currency-
switcher.tsx` (issue #354) was later rebuilt on the same primitives —
see `capture-and-reporting.md`'s per-pair FX entry.



### Reports menu and history (issue #642)

`AUTHED_ENTRIES` adds Reports (`FileText`, `/reports`) immediately after
Performance. Guests do not see it. Both report routes inherit the shared
header and existing auth gate. List filters and pagination live in the URL;
only available rows link to detail. The detail downloads Markdown and opens
browser print for PDF. Report print styles hide the shared header/menu and
controls without changing their screen presentation. All new copy is in the
`reports` namespace and `menu.reports` across en, zh-Hans and zh-Hant.
Issue #660: the Chinese `menu.reports` and `reports.title` read "Report Center"
in four characters, matching the other menu entries. `/reports` and `/agent`
use the `/portfolio` typography: `font-heading text-2xl font-medium` page
heading, `text-sm` body, muted secondary text, and `/agent` sections in `Card`.

### Download and send confirmation; 375px fixes (issue #679)

Every user download is fetched first and saved only after confirmation:
Portfolio .xlsx/.md, Holdings export, Holdings template, and the report-detail
Markdown. The caller keeps a `PendingDownload` (`blob`, `filename`,
`description`) and renders the shared `DownloadConfirmDialog`
(`components/download-confirm-dialog.tsx`), which shows the description, the
file name and `formatFileSize(blob.size)` (bytes below 1 KB, else KB with one
decimal) and calls `downloadFile` on Confirm. The dialog opens after the fetch
because server file names come from `Content-Disposition`; a failed fetch
keeps each caller's existing error handling and opens no dialog. Report print
is excluded (the browser print dialog is the confirmation).
`SendOverviewButton` opens its own confirmation naming the base currency and
"your report delivery address" (the recipient is resolved server-side);
Confirm runs the unchanged send/cooldown logic. Copy lives in the new
`downloadConfirm` namespace plus per-caller `exportDescription`,
`templateDescription`, `downloadDescription` and `sendOverviewConfirm*` keys.

375px acceptance (production measurement, 2026-10-06): the `/portfolio`
header now puts the currency switcher on row 1 and the send/download buttons
on a wrapping, right-aligned row 2 at every width. `MultiSelectMenu` and
`BenchmarkSingleSelectMenu` pass `max-w-full whitespace-normal text-left` to
`MenuDropdown` so a long trigger wraps instead of being clipped by its card;
the shared `MenuDropdown` default is unchanged. The Performance monthly card
header and the Holdings "current holdings" action row wrap.

## Public SEO pages and locale URLs

Issues #702, #735, #737, #739, #763, #799, #863 and #944 provide English (unprefixed), `/es`, `/zh-Hans`, and
`/zh-Hant` versions of
`/`, `/about`, `/pricing`, `/privacy`, `/terms`, `/refund`,
`/guides/jade-replay`, `/guides/jade-var`, `/guides`, `/guides/jade-stress`,
`/guides/jade-style`, `/guides/jade-correlation`, `/guides/jade-tracking`, `/guides/jade-what-if`, `/agent`, and `/agent/guide` (sixteen public SEO pages).
Issue #766 leaves this page set unchanged and removes two controls the owner
rejected. The guide renders no trailing link in any locale, and Pricing
renders no buy-credits button after the legal text. The old guide link used
`localizedPath("/agent")`, which 404s for `es`, `zh-Hans`, and `zh-Hant`
because `/agent` is not in `SEO_PAGES`. The owner rejected pointing it at
`/agent`. Plan-comparison links stay. The `/agent` Endpoints card is a
person-facing summary copied from the #766 Design comment: a lead sentence,
blocks of four unmarked lines (ten at #766, thirteen after #769 and #770; see
`agent-api.md`), and a closing sentence. Getting started still links
`/llms.txt` and `/agent.md`. #766 left those two files and the OpenAPI schema
unchanged.

`lib/seo.ts` defines this exact page set, canonical `https://portfonia.com`,
URL helpers, protected prefixes, language alternates, and metadata builders.
It is safe for client imports. Only `lib/seo-server.ts` reads `next/headers`;
the root layout and SEO pages use it to resolve the proxy locale header.

Proxy removes client-supplied locale headers on every request and constructs
forwarded headers after session refresh, retaining refreshed request cookies.
It sets `en` on unprefixed SEO paths, the URL locale on prefixed paths, and no locale
header on other unprefixed paths. All header mutations precede response
construction, including RSC flight and waitlist server-action requests.
Proxy rewrites prefixed SEO URLs to the unprefixed route and forwards
`x-portfonia-locale`. Prefixed unknown paths also forward that header without
rewriting or redirecting. Both branches preserve refreshed session cookies
and the cache-prevention headers supplied by Supabase. Only `/holdings`,
`/portfolio`, `/profile`, `/questionnaire`, `/reports`, `/welcome`, and their
subpaths redirect anonymous visitors to `/login`; unknown URLs reach the
localized Next 404. Protected-path checks decode once and collapse repeated
slashes, match whole path segments, and do not resolve decoded dot segments.
Malformed escapes remain unprotected for Next to handle. The existing `/api/` bearer injection is unchanged.

The async root layout renders the URL locale in `<html lang>` and initializes
`LocaleProvider` with it. Reading headers makes page rendering dynamic.
Unprefixed SEO pages always display English without reading or overwriting
a stored Chinese preference. Prefixed route mounts persist their locale.
App/auth pages retain #209's English-first storage restore.
Public-page links preserve locale. A visible, server-rendered `LanguageLinks`
row ends the public pages other than `/agent` and `/agent/guide`; its current locale is unlinked and marked
`aria-current="page"`. Cross-locale links use native anchors. The header
switcher also uses native anchors on SEO pages, preserving query and hash,
and retains buttons on other pages. Anchor clicks persist the selected locale
through `rememberLocale`, without navigation or preventing the full document
load. `setLocale` also changes only state and storage. After mount, pathname
changes, `popstate` and `routeLocale` prop changes synchronize SEO-page state
from `window.location.pathname`; non-SEO pages restore the stored preference.
The document-language effect depends on both locale and route locale. The
shared segment-cache keys remain safe while pages render dynamically with
`staleTimes.dynamic = 0` and without `cacheComponents`/PPR.

Each SEO page emits catalog title/description, absolute canonical and fourteen
language alternates (`en`, `es`, `es-419`, `es-US`, `es-MX`, `zh-Hans`, `zh-CN`, `zh-SG`, `zh`, `zh-Hant`, `zh-TW`, `zh-HK`, `zh-MO`,
`x-default`), complete Open Graph metadata and a large-image Twitter card.
`robots.ts` allows public URLs, disallows protected routes, `/api/` and `/agent/revoke` and names the
sitemap. `sitemap.ts` lists 64 localized URLs with the same alternates and no
invented modification dates. The six auth-flow pages remain crawlable but
export shared `NOINDEX_METADATA` (`index: false`, `follow: true`), with no
canonical/hreflang and no sitemap entries. The home page contains WebSite,
Organization and
SoftwareApplication JSON-LD, with `<` escaped as literal `\u003c`, without
prices, ratings or reviews.

Issue #909: every `seo.pages.<page>.description` stays within 120-160
characters in `en`/`es` and 60-80 characters in `zh-Hans`/`zh-Hant`
(`locales/seo-descriptions.test.ts`), using only facts already on the page.
The IndexNow key is the 32-hex `.txt` file in `frontend/public/`;
`scripts/indexnow_submit.py` submits changed URLs after a deploy (procedure in
`docs/deployment.md`).

Share metadata (OpenGraph and X) uses `/og/{locale}/share`, a static 1200x630
PNG for each of the four locales (issue #936): brand, `seo.og.headline` and three
tiles from `seo.og.share`, always dark. Its bottom 115px stays empty because X
overlays the page title there. Give a redesigned share image a new URL so X does not
serve the old file.

`/og/en`, `/og/es`, `/og/zh-Hans` and `/og/zh-Hant` are static 1200x630 PNG route outputs, used by the home page only.
Issue #706 shows holdings ingestion and market/macro tracking inputs, a gold
brace, and sample briefing sections with confidence labels from existing
catalog fields, never user data. At build time the font loader makes three
Google Fonts glyph-subset requests per locale (sans 400/600, serif 400) with
Next's bundled OG legacy User-Agent, accepts only OpenType/TrueType CSS sources, and fails on
unsupported formats or failed requests. The home preview shows that locale's
image with localized alt text above the unchanged HTML sample report.
The home performance sample uses real 2026 S&P 500 and Nasdaq Composite paths with an
illustrative portfolio line; the data is fixed in the source.
`/about` draws its five sections solely from facts already in the English
catalog; all new text is translated in the four catalogs.

Caddy redirects `www.portfonia.com` permanently to the apex, preserving path
and query. A host-only session on `www` requires a fresh apex sign-in.
Deployment includes frontend rebuild and Caddy reload under separate owner
authorization. Unit tests cover routing, cookie/header preservation, locale
state, metadata, sitemap, content and font failures; build verifies the client/
server boundary and emits the PNGs. No local app server is used. HTTP status
and canonical-host behavior are verified by the owner after deployment.


Spanish uses Latin American neutral es-419 wording and the English OG font
families (Geist and Newsreader). Its four legal documents show an
English-prevails notice below the update date linking to the same English
page; English and Chinese show no notice. Spanish is UI-only: signup,
waitlist and referrals map to English service locales. Reports, emails,
invitation letters, export dialects and stored rows are unchanged.

### Homepage Jade tools (issue #745)

The homepage inserts `#jade-tools` directly after `#product-previews` and before
`#boundary` in all four locales. `HomeJadeTools` calculates the existing fixed
60% SPY / 40% AGG guide example once at module load and renders its replay chart
and localized caption. The exported `ReplayChart` is shared with `GuideBody`;
the guide's chart configuration, content and calculations are unchanged. Seven
cards reuse the Jade tool titles and guide-index summaries in replay, tail-risk,
stress, style, correlation, tracking and what-if order, linking to localized guides. The index link
also preserves locale; the closing CTA uses the shared Get started label and
`/holdings` target. Only the four `home.jadeTools` strings are new copy.

## Jade page, Profile coordination and menu (issue #710)

Every authenticated menu includes Jade directly after Performance; since #801
the guest menu also lists Jade after Agent. `/jade` inherits the shared header
and is absent from public SEO pages and the sitemap. #710 made it a protected
app path; #801 makes it public. `/jade/what-if` and, since #808,
`/jade/tracking` remain in `PROTECTED_PATH_PREFIXES`. The tracking page is
Jade-only, with independent currency and span controls defaulting to report
currency (USD fallback) and 1Y; active Jade users reach it through the CTA after
style on `/jade`. The server page calls `getMeServer` only when
`currentAccessToken` returns a token, preserves redirect errors and displays
the existing Profile load error on other failures; without a token it renders
the guest view (introduction, price, guides link, signup and login links).
Guests and signed-in non-Jade users also see seven sample-data figures reused
from the public guides (`figureOnly` on the guide bodies, with correlation after
style) under a sample-data notice; Jade subscribers see the risk tool cards instead.

Issue #806 adds `formatAxisDate` for year-bearing ticks on axes spanning more than 365 days, full dates in Jade chart tooltips, and 64px percentage Y axes on Jade cards and shared guide charts.

The Jade client reuses Profile's `useSubscription` and `SubscriptionDialog`.
Inactive/cancelled/Expired or briefing-plan users see Subscribe to Jade; an
account without a verified recipient can still subscribe and sees the
verification hint. Active Jade shows its paid period and Cancel,
or Ends and Resume when cancellation is pending. A Jade subscribe/change quote
also states its resulting translated cadence. Successful subscription actions
refresh the server page and re-probe session flags through the shared hook.

Only active Jade shows its Weekly, Mon/Wed/Fri and Daily schedule select. A
change disables the control, calls `setJadeCadence` without a dialog or daily
lock, then refreshes. Failure retains the previous value with localized error
copy. Selecting Daily/Mon/Wed/Fri without holdings shows the existing warning.
Profile displays Jade's plan label but replaces Cancel/Resume with `/jade`
management links; its disabled plan selector displays the cadence and never
adds a Jade option. Expired Jade retains ordinary Profile controls.

The menu uses session flags: `jade` takes precedence over Advanced gold.
`.jade-surface` uses `#2f8a5f` and light text `#f4fbf6` in both themes. Its inline
SVG fractal-noise layer is screen-blended over the flat base, which remains if
the image fails. The overlay cannot intercept clicks. Frontend subscription
status/type checks select management controls only; backend helpers own access.

The Chinese Profile page name changes in navigation, page headings, return
links, unsubscribe page references, Privacy's account-deletion clause and four
subscription notices. Privacy's personal-data uses are preserved. Pricing,
Terms, the home FAQ, Welcome and agent endpoint descriptions include Jade;
Terms separately describes unlimited Jade cadence changes and management on
Jade. All three catalogs retain matching key sets and hand-authored Chinese.

375px component checks cover the full-width schedule selects, wrapping action
rows and both-theme Jade trigger class; they do not constitute physical-device
or browser layout measurements. The Jade page uses `max-w-2xl px-4 sm:px-6`.
The production frontend build is a required gate. No local app server is run.

## Calculating overlay (issue #716)

`frontend/src/components/calculating-overlay.tsx` exports `CalculatingOverlay`
with `active`, caller-translated `label`, `children`, and optional `className`.
It contains no domain imports or catalog lookups. Its relative, min-width-zero
wrapper marks active work with `aria-busy`; the child wrapper is inert while
active. An absolute full-region pointer layer shows a spinner and polite status
label over a translucent surface. Inactive children remain interactive.
The optional `slow` (default false) and caller-translated `slowNotice` props replace the spinner with a stationary hourglass and add a second notice line inside the badge; requests with timeouts above 30 seconds use this mode for the whole wait, without a timer (#804).

Jade replay uses it around the complete settings/results/method region, which
renders immediately even without a response. The intro and error alert sit
outside. Span buttons wrap at 375px; the overlay follows the region's height.
The label is `common.calculating` in all three catalogs. The component is intended
for reuse by Performance later; Performance is unchanged in this issue.

## Jade bi logo (issue #818, updated by #952)

`frontend/src/components/icons/jade-bi.tsx` is the single source of the Jade bi
mark: `JADE_BI_SVG` (the approved SVG markup), `JADE_BI_DATA_URI` and a
decorative `JadeBi` image component (`alt=""`, `aria-hidden`). It replaces the
former `JadeDisc` line icon and is used only for the Jade rows in
`GetStartedMenu` (guest row and signed-in registry, whose `Icon` type is
`ComponentType<{ className?: string }>`). Under #952, the `SiteHeader` brand
link renders `/icon-192.png` at 28px (`size-7 shrink-0 rounded-md`) and wraps
the brand text in `sr-only sm:not-sr-only`, keeping it visually hidden below
640px while preserving the link's accessible name. The tab icon is the static
48x48 `frontend/src/app/icon.png` (Lanczos downscale of
`frontend/public/icon-512.png`), replacing the former `app/icon.tsx` route.
Pricing plan headers carry their own surface: Briefing
`bg-[#2b3236] text-[#eef3f1]`, Advanced `bg-advanced text-advanced-foreground`,
Jade unchanged (`jade-surface`). OG images and emails are unchanged;
apple-touch/manifest icons are shipped as described under "Installable app" below.

## Installable app (issue #943)

- **Manifest**: `frontend/src/app/manifest.ts` emits `MetadataRoute.Manifest`
  with `id: "/"`, `name` / `short_name` `"Portfonia"`, `start_url: "/portfolio"`,
  `display: "standalone"`, `background_color` / `theme_color` `#050f13`, and four
  icon entries (`192x192` and `512x512`, each with `any` and `maskable`).
  `frontend/src/proxy.ts` excludes `manifest\.webmanifest$` from its matcher.
- **Icons**: `frontend/public/icon-192.png`, `frontend/public/icon-512.png`,
  and `frontend/src/app/apple-icon.png` (180x180, emitted by Next.js file
  convention). Source SVG artwork is archived at
  `frontend/src/components/icons/app-icon.svg` (not imported by code).
- **Layout metadata**: `frontend/src/app/layout.tsx` sets
  `metadata.appleWebApp` (`capable: true`, `title: "Portfonia"`,
  `statusBarStyle: "default"`) and `viewport.themeColor` (`#f6f8f7` light,
  `#050f13` dark).
- **No service worker**: there is no service worker and no
  `beforeinstallprompt` handler; the app requires an internet connection.
- **Portfolio install hint**: `frontend/src/app/portfolio/_components/install-hint.tsx`
  renders inside `portfolio-page-body.tsx` directly below the header block and
  before `PriceAsOfBanner`. Visibility is CSS-only via
  `hidden [@media(pointer:coarse)_and_(display-mode:browser)]:block` (no
  user-agent detection). Dismissal is persisted in `localStorage` under
  `portfonia:install-hint-dismissed` = `"1"` and read via
  `useSyncExternalStore` with a dismissed server snapshot to avoid hydration
  flash.
- **Portfolio passkey hint (issue #999 PR B)**: `frontend/src/app/portfolio/_components/passkey-hint.tsx`
  renders inside `portfolio-page-body.tsx` directly above `InstallHint`. It
  appears only when `window.PublicKeyCredential` exists, dismissal is not set in
  `localStorage` under `portfonia:passkey-hint-dismissed` = `"1"` (read via
  `useSyncExternalStore` with a dismissed server snapshot), and
  `createClient().auth.passkey.list()` succeeds with an empty list; it renders
  nothing while loading or on error, and links to `/profile#passkeys` (anchored
  on Profile's `PasskeysCard`).

## Light and dark themes (#856)

`lib/theme.ts` defines the `dark`, `light` and `system` preferences. Local
storage key `portfonia:theme` holds only `dark` or `light`; an absent or invalid
value follows the system. Storage read failures return `system`. Existing
visitors follow their OS preference on their next load. Preferences do not
sync between open tabs until the next load.

The root layout always renders a constant `dark` class with
`suppressHydrationWarning`. A plain blocking inline script in `<head>` reads
storage and the `(prefers-color-scheme: light)` media query before first paint.
On any script error, or with JavaScript disabled, the server-rendered dark
class remains. No server theme lookup, cookie or provider is involved.

`SiteHeader` calls `useThemePreference` once. Since #911, `ThemeSwitcher` is a
single icon button (no popup) immediately left of `LocaleSwitcher` at every
breakpoint; `GetStartedMenu` has no theme rows. The button shows Monitor, Moon
or Sun for the current preference, carries the localized theme label and
option as its accessible name, and each activation cycles Follow system → Dark
→ Light → Follow system. A selection applies even if storage cannot be
written; Follow system removes the key and listens for OS preference changes.
Explicit choices remove that listener.

When a selection changes the displayed palette, `lib/theme-sweep.ts` applies it
inside `document.startViewTransition`: the new root snapshot is revealed by an
1750 ms ease-out `clip-path: circle()` from the viewport's bottom-left, ending
past the drawn grid's diagonal by the widest band (120 px). A temporary, aria-hidden,
pointer-transparent canvas (view-transition group `theme-sweep`, scoped rules
under `:root.theme-sweep` in `globals.css`) draws 16 px ASCII glyphs on filled,
outlined 22 px tiles in a 24 px grid, confined to a 48-120 px band on the
moving arc (values tuned by the owner, #915) and driven by the clip
animation's own eased progress; it is removed when the
transition finishes. Equal palettes, reduced motion, a missing View Transition
API or Canvas 2D context apply the selection immediately. A selection during a
sweep skips it and applies at once; a stale update callback is ignored. The
pre-paint script and the OS listener never animate. Browsers hit-test pointer
input to the root element while a view transition runs, so a click or tap
during the 1750 ms sweep is not delivered to the button; keyboard activation
is (accepted by the owner, #911).

Both themes use CSS tokens for page surfaces, series, gauges and asset colors.
The home page embeds `/og/{locale}/light` in light mode and `/og/{locale}` in
dark mode. Share metadata uses the separate `/og/{locale}/share` image. Report print colors, fixed
plan surfaces, Paddle checkout and Altcha keep their existing appearance.

## Chart styling convention (#850)

All Recharts charts follow this convention (existing charts brought into line by #852).

- Series, gauge and asset colors all use CSS tokens: `--chart-*` (including references in `performance-colors.ts`), `--gauge-*` and `--asset-*`, never raw hex.
- Axis ticks: `tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}`, `tickLine={false}`, `axisLine={false}`.
- Percentage Y axes: `width={64}`.
- Grid: `CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false}`.
- Tooltip on the card surface: `contentStyle={{ background: "var(--card)", borderColor: "var(--border)" }}` or a custom card tooltip; never the Recharts default.
- Legend: an HTML list below the chart using the Performance line-swatch markup (`portfolio/performance/_components/performance-page-body.tsx`); never the Recharts `<Legend />`. Series are listed in definition order, never sorted by name.
- Daily date axes on user data: `formatAxisDate` (reference: `jade/_components/replay-section.tsx`). Fixed historical sample charts (guide pages, homepage replay preview) must show the year in every tick label: a full date, or `formatAxisDate`'s month and year on spans over 365 days. A sample spanning under 365 days must not use `formatAxisDate`, because it drops the year.

Origin: #831's technical chart shipped with Recharts defaults because this convention was not written down. Reviews check new or changed charts against this section.

- #877 (2026-11-12): The homepage footer adds the localized "For AI agents" link to `/llms.txt`. The public Agent guide describes holdings management on every active plan and Basic/Advanced/Jade caps of 30/50/100; Agent copy describes all-plan subscription and holdings management.
- #926 (2026-12-23): Add localized pointers linking to `/llms.txt` under the homepage hero buttons (`home.hero.agentLead`/`agentLink`) and under the signup heading block (`auth.signupAgentLead`/`signupAgentLink`); the footer link stays.
- #927 (2026-12-23): Added the noindex `/connect` consent page with `Content-Security-Policy: frame-ancestors 'none'`, showed `MCP_URL` (`https://api.portfonia.com/mcp`) on `/agent` and `/agent/guide`, and moved `home.hero.agentLink` into the hero button row.
- #931 (2026-12-23): Removed `/connect`, its CSP header, and `MCP_URL` from `/agent` and `/agent/guide`; `home.hero.agentLink` stays in the hero button row.
- #932 PR B (2026-12-24): `/verify-email` adds the first-password form when `needs_password` is true (signs in and redirects to `/portfolio`, or `/login` if sign-in fails); `/holdings` gates the bulk import controls on active subscription status via `getMeServer()` and handles 403 upload responses with the same message; `llms.txt`, `agent.md`, `llms-full.txt`, `README.md`, and all four locale catalogs document one-call agent signup and unsubscribed access to snapshots and macro headline titles.
- #944 (2026-12-25): `/agent` is a public SEO page with its own metadata, localized URLs and an opening paragraph (`agent.lead`); the menu and `/holdings` links to it, and the `/holdings` link to `/agent/guide`, use `useLocalizedHref()`, because the unprefixed URL is always English. `/about` gains sections and a visible question list (`about.faq`, also in `/llms-full.txt`), and the homepage footer links to it.
- #970 PR 2 (2026-12-30): Profile Report management renders `NewsFlashControl` (`use-news-flash.ts`, calling `PATCH /api/me/news-flash`) for active Jade users only, directly below `EmailSectionsControl`; it reflects `me.news_flash_enabled`, follows the server response, and retains the previous state with an alert on error. Pricing comparison, `legal.pricing`, `jade.intro`, `legal.privacy`, `llms.txt`, and `agent.md` document optional Jade News Flash emails across all four locales.
