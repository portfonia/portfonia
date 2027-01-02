# Portfonia personal agent API

Base URL: `https://api.portfonia.com`.
This personal API lets an agent read its user's data and manage current holdings. It provides
information and context, not investment advice. Create a token at
[AI Agent](https://portfonia.com/agent), then send:

```http
Authorization: Bearer pfa_...
```

If the user has no account yet, follow [Onboarding a new user](https://portfonia.com/llms.txt).
When the user follows instruments or wants regular news, read [When the user wants to follow news on certain instruments](https://portfonia.com/llms.txt) before you answer.

Personal tokens authenticate only `/agent/v1/*`. Browser session JWTs do
not authenticate these endpoints. All endpoints except signup share the
authentication and limits described below, and every request is audited. No request generates a report,
collects intelligence or calls an LLM.

## Access by plan

| Capability | No subscription | Basic (Weekly / Mon-Wed-Fri) | Advanced (Daily) | Jade |
| --- | --- | --- | --- | --- |
| Token metadata, available reports, account, calendar | Yes | Yes | Yes | Yes |
| Subscribe or change plan from credits | Holdings-write token | Holdings-write token | Holdings-write token | Holdings-write token |
| Daily snapshots | Yes | Yes | Yes | Yes |
| Intelligence | Macro headlines | Macro headlines | Holding and macro headlines | Full detail |
| Current holdings, validation and change history | Yes | Yes | Yes | Yes |
| Current-holdings writes | Holdings-write token | Holdings-write token | Holdings-write token | Holdings-write token |
| File import (web) | No | Yes | Yes | Yes |
| Technical position and series | No | No | Yes | Yes |
| Six Jade risk tools | No | No | No | Yes |
| News Flash (email only, optional) | No | No | No | Yes |

An active subscription has `subscription_status == "active"` and a recognized
plan type. Row caps are 30 without a subscription or on Basic, 50 on Advanced
and 100 on Jade, including cash and watched rows. All existing rate limits and
quiet windows apply.

## Signup (no token)

Request: `POST /agent/v1/signup`, with no `Authorization` header. Unknown JSON
fields are rejected.

```json
{"email": "user@example.com", "terms_accepted": true, "locale": "en"}
```

- `email`: account email address (normalized to lowercase and stripped).
- `terms_accepted`: must be `true`.
- `locale`: optional `"en"`, `"zh"` (Simplified Chinese) or `"zh-Hant"` (Traditional
  Chinese), defaulting to `"en"`. Send the language you are using with the user, and
  `"en"` for any other language; other values return 422. It sets the language of the
  user's emails and briefings. The user can change it later under Report language at
  `https://portfonia.com/profile`, or you can change it with `PATCH /agent/v1/settings`
  when the user asks.

Response 201 (`Cache-Control: no-store`):

```json
{
  "email": "user@example.com",
  "token": "pfa_...",
  "permission": "holdings_write",
  "web_pages": {
    "portfolio": "https://portfonia.com/portfolio",
    "performance": "https://portfonia.com/portfolio/performance",
    "account": "https://portfonia.com/profile"
  },
  "next_steps": ["..."]
}
```

`next_steps` instructs the agent to save the one-time token without repeating
it in chat, enter the user's holdings, send the user to the confirmation email
(which confirms the address, lets them choose a password and adds complimentary
credits, once per email address), if the user already asked for a subscription
tell them you will start it after they open that email and choose a password,
check `email_verified` and `balance` in `GET /agent/v1/account` before
subscribing without asking again, and announce the plan as active only after
the subscription request succeeds, warn that an
unreachable mailbox may cost them access (`info@portfonia.com` for help), and give
the Terms and Privacy links. The third entry also states when each chart becomes
available, and that report preferences are optional and answered by the user,
and tells the user how to add Portfonia to the phone's home screen.

Errors: 409 `{"detail": {"code": "email_unavailable", "message": "..."}}` when
an account may already exist (no token is created; the user signs in at
`https://portfonia.com/login` — including with Google once the account email is
verified, or after connecting Google on Profile — or sets a password at
`https://portfonia.com/forgot-password` and creates a token at
`https://portfonia.com/agent`); 400 `signup rejected` for other signup
failures; 422 for invalid input (including missing or false `terms_accepted`);
429 for signup rate limits: 5 requests per minute and 20 per hour from one IP
address. The account limits and quiet windows below do not apply to signup.

If the signup response is lost and a retry returns `email_unavailable`, your
first request may have created the account. The 409 alone does not prove this:
the account may have existed before. If your first request did create it, its
one-time token cannot be retrieved. Tell the user this, and direct them to set a
password at `https://portfonia.com/forgot-password`, sign in and create a token
at `https://portfonia.com/agent`.

## Account (any token)

Request: `GET /agent/v1/account`, with no body and no subscription requirement.
Returns `subscription` unchanged from Profile, including `next_adjustment_at`,
`balance` with cash, gift and total as two-place decimal strings, `plans` in
Weekly, Mon/Wed/Fri, Daily, Jade order, `top_up_url`, `web_pages`,
`email_verified` (`bool`), `signup_credits_pending` (two-place decimal
string when the account email is unverified and no signup grant row exists,
otherwise `null`), `email_delivery` (`account_email`,
`account_email_verified`, `backup_email`, `backup_email_status`, `recipient`,
`paused`, `next_steps`), and `report_settings` (`report_language`,
`report_currency`, `email_sections`, `news_flash_enabled`, `next_steps`).

```json
{
  "subscription": {"status":"inactive","type":null,"cadence":"none","expires_on":null,"cancel_pending":false,"next_adjustment_at":null},
  "balance": {"cash":"0.00","gift":"60.00","total":"60.00"},
  "plans": [
    {"type":"weekly","fee":"0.99","briefings":"weekly","agent":["reports","calendar","snapshots","intel_macro_headlines","holdings"]},
    {"type":"mwf","fee":"1.99","briefings":"mon_wed_fri","agent":["reports","calendar","snapshots","intel_macro_headlines","holdings"]},
    {"type":"daily","fee":"2.49","briefings":"weekdays","agent":["reports","calendar","snapshots","intel_macro_headlines","holdings","intel_holding_headlines","technical"]},
    {"type":"jade","fee":"6.99","briefings":"chosen","agent":["reports","calendar","snapshots","intel_macro_headlines","holdings","intel_holding_headlines","technical","intel_full","jade_tools"]}
  ],
  "top_up_url":"https://portfonia.com/profile",
  "web_pages":{"portfolio":"https://portfonia.com/portfolio","performance":"https://portfonia.com/portfolio/performance","account":"https://portfonia.com/profile"},
  "email_verified":true,
  "signup_credits_pending":null,
  "email_delivery":{
    "account_email":"you@example.com",
    "account_email_verified":true,
    "backup_email":null,
    "backup_email_status":"none",
    "recipient":"account",
    "paused":false,
    "next_steps":[]
  },
  "report_settings":{
    "report_language":"en",
    "report_currency":"USD",
    "email_sections":["key_changes","portfolio","macro","calendar","holdings","exposure"],
    "news_flash_enabled":false,
    "next_steps":[]
  }
}
```

This example assumes eligibility for a discounted Jade period. Fees are credits
per month and use the user's next-period price; Jade is normally 9.99 credits.
`briefings` codes mean weekly, Monday/Wednesday/Friday, weekdays, or the user's
chosen Jade schedule. `agent` codes describe plan access:

| Code | Meaning |
| --- | --- |
| `reports` | Read available reports. |
| `calendar` | Read scheduled US macro releases and owned-holdings earnings. |
| `snapshots` | Read daily holding snapshots. |
| `intel_macro_headlines` | Read macro headline titles and publication times. |
| `holdings` | Read, validate and manage current holdings, and read change history; mutations require holdings-write permission. |
| `intel_holding_headlines` | Read holding-related headline titles and publication times. |
| `technical` | Read technical position and series. |
| `intel_full` | Read headline summaries and included article text. |
| `jade_tools` | Read the six Jade risk tools. |

No data notice is sent. Authentication and protection errors are 401, 429 with
`Retry-After`, and 503 as described below.

## Subscription (holdings-write token)

Request: `POST /agent/v1/subscription` with JSON
`{"type":"weekly"}`, `{"type":"mwf"}`, `{"type":"daily"}` or `{"type":"jade"}`.
No existing subscription is needed. The API uses today's ET date and exactly
the same subscription service, charges, credit returns and daily adjustment
lock as web Profile. Success is 200 with the updated account fields above
plus `next_steps`, a three-item list instructing the agent to report the active
plan, monthly fee, remaining balance, renewal date and cancellation URL, to set
up a scheduled task matching the plan's cadence without asking first unless one
already runs, and to mention email delivery if scheduled tasks are unavailable and briefing emails are on. Top-up is on
`top_up_url`, not an Agent endpoint. Subscribe only on the user's instruction.
A request to subscribe that names no plan is such an instruction; choose the
plan as described in [llms.txt](https://portfonia.com/llms.txt).

A read-only token returns 403
`{"detail":{"code":"holdings_write_required","message":"Use a token with holdings_write permission."}}`.
Subscription errors return 409 `{"detail":"<code>"}`: `jade_managed`,
`daily_limit`, `insufficient_credits` or `no_change`. An invalid plan or body
returns 422. Normal 401/429/503 responses still apply. No data or modification
notice is sent; the existing low-balance subscription reminder still applies.

If the response is lost, call `GET /agent/v1/account` before you retry or report
a result. If `subscription` shows the requested plan in `type`, with `status`
`"active"` and `cancel_pending` `false`, the request succeeded. `daily_limit` or
`no_change` on a retry can also mean that the first request succeeded; check the
account in the same way. A retry does not charge twice.

## Calendar (any token)

Request: `GET /agent/v1/calendar?start=2026-11-12&end=2026-11-26`.
No subscription is required. Optional dates use ET; `start` defaults to today
and `end` to `start + 14 days`. Dates are inclusive. Malformed dates, `end < start`
or more than 31 inclusive days return 422. Normal 401/429/503 responses apply.

```json
{"start":"2026-11-12","end":"2026-11-26","events":[{"type":"macro","name":"FOMC","ticker":null,"date":"2026-11-12","source":"fomc"}],"coverage":"us"}
```

The row above illustrates the shape, not an actual release date. Events are
ordered by date, then type, then name. `type` is `macro` or `earnings`; `source`
is `fred`, `fomc` or `yfinance`. Macro tickers are null. All scheduled macro rows
in the range are included. Earnings are limited to the caller's normalized
holding tickers plus mapped leveraged-product underlyings; another user's
holdings do not confer access. Coverage is US releases and US-listed earnings
only. Dates are scheduled dates, not forecasts. No data notice is sent.

## Reports (any token)

`GET /agent/v1/reports?start=YYYY-MM-DD&end=YYYY-MM-DD&sections=...&format=markdown|json`

Both dates are required, inclusive and interpreted in Eastern Time (ET,
America/New_York). `start` must be on or before `end`; `end` must not be
later than today ET. Missing, malformed, reversed or future dates return
422. There is no maximum range length.

Optional parameters:

- `sections`: comma-separated list of section keys (default: all sections).
  Repeated keys count once. Output order always follows the briefing order.
  Blank or unknown keys return 422 with the accepted keys in `detail`.
- `format`: `markdown` (default) or `json`.

| Key | Marker | Holds | `data` in JSON |
| --- | --- | --- | --- |
| `key_changes` | §0 | Key changes affecting held or watched stocks and open questions | `null` |
| `portfolio` | §1 | Portfolio snapshot and position table | Yes |
| `macro` | §2 | Macro events analysis | `null` |
| `calendar` | §2.5 | Scheduled US macro releases and held-company earnings | Yes |
| `holdings` | §3 | Holdings context and news analysis | `null` |
| `exposure` | §4 | Concentration, currency exposure and price moves | Yes |

Choosing guide:

- Top holding developments and open questions: `sections=key_changes`
- Macro question: `sections=macro`
- News about the user's instruments: `sections=holdings`
- Daily digest: `sections=macro,holdings`
- Scheduled events: `sections=calendar`
- Position tables: `sections=portfolio`
- Concentration, currency and price moves: `sections=exposure`
- Whole briefing: omit `sections`

A section missing from the response is not present in that briefing (for
example `calendar` when no event is scheduled, or `key_changes` on older
briefings). `key_changes`, `macro` and `holdings` are analysis text with
`data: null`. Text follows the language of the briefing while field names are
English.

Returns the caller's available reports (`success` or `skipped`) ordered by
`report_date` descending, then creation time descending. At most the five
newest reports in the range are returned. `total_in_range` counts all
available reports in the range; `truncated` is true when that count exceeds
five. Reports under review, still generating or failed are excluded.

With `format=markdown` and no `sections`, the stored `report_md` is returned
untouched. With `format=markdown` and `sections`, `report_md` contains the
preamble, the selected sections, and the footer with its disclaimer, each
unchanged. The user chooses on their Profile page, or through
`PATCH /agent/v1/settings` when they ask, which sections are emailed, or none.
This does not change what you can pull.

Markdown response schema (date and timestamp fields serialize as ISO strings):

```text
{
  start: date, end: date, total_in_range: integer, truncated: boolean,
  items: [{
    id: UUID, report_date: date,
    type: "daily" | "mwf" | "weekly" | "manual" | "other",
    status: "success" | "skipped",
    period_start: timestamp | null, period_end: timestamp | null,
    generated_at: timestamp | null, report_md: string | null
  }]
}
```

JSON response schema (`format=json`): each item omits `report_md` and instead
returns `preamble: string`, `sections: [{key, title, markdown, data}]` and
`disclaimer: string` (the footer text). `title` is the heading without `#`
marks or the `§` number; `markdown` is the section body without its heading
line. A null `report_md` yields empty strings and an empty `sections` list.

`data` comes from the stored `report_inputs` (null when `report_inputs` is
null). Amounts are JSON numbers in the stated currency; weights and percentages
are fractions:

- `portfolio`: `base_currency`, `total_value`, `fx_rates_as_of`, `by_market`,
  `by_currency`, `by_asset_class` (base-currency amounts), and `holdings[]`
  (`name`, `ticker`, `fund_code`, `market`, `broker`, `asset_type`,
  `asset_class`, `currency`, `value`, `value_base`, `weight`, `price_as_of`,
  `watch_tier`). `weight` is `value_base / total_value`, `0` for a zero total,
  and `null` when the row has no value.
- `calendar`: `events[]` (`date`, `type`, `name`, `ticker`,
  `exposed_holdings`).
- `exposure`: `base_currency`, `concentration` (`top_holding_name`,
  `top_holding_ratio`, `top_holding_asset_class`, `top3_ratio`,
  `top_asset_class_name`, `top_asset_class_ratio`, `single_holding_watch`,
  `single_holding_high`, `top3_watch`, `asset_class_watch`,
  `asset_class_high`), `by_currency`, and `price_moves[]` (`name`,
  `identifier`, `market`, `theme`, `window_net_pct`, `d3_pct`, `d5_pct`,
  `max_day_pct`, `max_day_date`, `prev_close`, `day_open`, `day_high`,
  `day_low`, `day_close`, `after_hours`, `trigger`, `constituents[]` with
  `name`, `identifier`, `pct_change`).

`type` maps the stored session node: `daily_close` to `daily`, `after_close`
to `mwf`, `weekend_snapshot` to `weekly`, `manual` to `manual`, otherwise
`other`. Markdown is stored in the language chosen by the user at report
generation; this API does not translate it.

Example: `GET /agent/v1/reports?start=2026-09-01&end=2026-10-04`:

```json
{
  "start": "2026-09-01", "end": "2026-10-04",
  "total_in_range": 12, "truncated": true,
  "items": [
    {"id": "00000000-0000-0000-0000-000000000001", "report_date": "2026-10-04", "type": "daily", "status": "success", "period_start": null, "period_end": null, "generated_at": "2026-10-04T17:10:00-04:00", "report_md": "## Holdings context\n\nExample briefing."}
  ]
}
```

The example abbreviates the five returned items to one. To request older
reports, set `end` before the oldest returned `report_date`.

Example: `GET /agent/v1/reports?start=2026-12-24&end=2026-12-24&sections=macro,calendar&format=json`

```json
{"start":"2026-12-24","end":"2026-12-24","total_in_range":1,"truncated":false,"items":[{"id":"00000000-0000-0000-0000-000000000001","report_date":"2026-12-24","type":"daily","status":"success","period_start":null,"period_end":null,"generated_at":"2026-12-24T17:10:00-05:00","preamble":"# Portfonia Holdings Briefing ...","sections":[{"key":"macro","title":"Macro Events","markdown":"...","data":null},{"key":"calendar","title":"Forward Calendar","markdown":"...","data":{"events":[{"date":"2026-12-28","type":"macro","name":"Example release","ticker":null,"exposed_holdings":["Example Co"]}]}}],"disclaimer":"..."}]}
```

## Holding snapshots (no subscription required)

`GET /agent/v1/snapshots?start=YYYY-MM-DD&end=YYYY-MM-DD`

Available without a paid subscription. Both dates are required and inclusive,
`start <= end`, `end <= today ET`, and the range must cover at most 30 calendar
days. Invalid parameters return 422.

Only complete daily batches belonging to the caller are returned. A
completed day with no holdings has `base_currency: null` and `holdings: []`.
Incomplete or unavailable days are omitted. Monetary values and shares
serialize as decimal strings; unavailable values are null. The response also
includes `web_pages` with links to the web portfolio, performance and account
pages.

```text
{
  start: date, end: date,
  days: [{date: date, base_currency: string | null, holdings: [{
    holding_id: UUID | null, ticker: string | null, fund_code: string | null,
    market: string | null, broker: string | null, account: string | null,
    portfolio: string | null, asset_class: string | null,
    pricing_mode: string | null, currency: string, shares: decimal | null,
    current_value: decimal | null, market_value: decimal | null,
    market_value_base: decimal | null, cost_basis_base: decimal | null,
    fx_rate_used: decimal | null, price_as_of: date | null,
    fx_as_of: date | null, data_quality: string
  }]}],
  web_pages: {portfolio: string, performance: string, account: string}
}
```

Example: `GET /agent/v1/snapshots?start=2026-10-04&end=2026-10-04`:

```json
{"start": "2026-10-04", "end": "2026-10-04", "days": [], "web_pages": {"portfolio": "https://portfonia.com/portfolio", "performance": "https://portfonia.com/portfolio/performance", "account": "https://portfonia.com/profile"}}
```

Successful snapshot, current-holdings, change-history and Jade reads share a notice
email, at most once per ET day.
The notice includes a link that immediately revokes all the user's tokens,
without sign-in or confirmation. Reports and intelligence do not trigger
this notice.

## Intelligence (free and Basic macro headlines; Advanced holding and macro headlines; Jade full detail)

`GET /agent/v1/intel?date=YYYY-MM-DD` or
`GET /agent/v1/intel?since=2026-10-15T09:00:00%2D04:00`

Available without a paid subscription for macro headlines only, with
`holdings: []`. Basic also receives only macro headlines with `holdings: []`;
Advanced receives holding and macro headlines in `detail: "headlines"`:
headline titles and publication times, all summaries `null`, and all article
arrays empty. Jade receives `detail: "full"`, including headline summaries and
included article text for holdings and macro themes. Neither mode triggers an
access notice or collects new material.

Supply exactly one of `date` or `since`. Date mode accepts the last seven ET
calendar dates, including today (`today ET - 6 days <= date <= today ET`).
Since mode requires a timestamp with a UTC offset, no earlier than midnight
ET on the oldest accepted date and no later than now. Invalid parameters
return 422. URL-encode a positive offset's `+` as `%2B`.

Since mode selects newly ingested material in `[since, next_since)`. The
window ends at the earlier of 24 elapsed hours after `since` and five minutes
before now. Arithmetic uses UTC so the 24-hour cap also holds across DST;
timestamps are returned with ET offsets. If that end would precede `since`,
the window is empty and `next_since` equals `since`. `has_more` is true when
the 24-hour cap ended the window before the five-minute margin. Store
`next_since`, call again with it, repeat while `has_more`, and retain the
last cursor for the next pull. A first call can use 00:00 ET today; replace a
cursor older than the accepted range with its start (00:00 ET six days ago).
Suggested pull times are in [llms.txt](https://portfonia.com/llms.txt).

Current holdings with a ticker are normalized to intelligence identifiers,
de-duplicated and read in holding position order. Collection of holding
headlines covers rows with `asset_type` `stock`, not ETFs or funds, and runs at
07:30, 13:00, 16:15 and 21:00 ET every day. Headlines already collected for the same ticker
are returned at once. Funds without a ticker are omitted. Holding headlines match the ET publication
date in date mode, or the time their direct instrument link was created in since
mode; both are ordered newest publication first, without a previously-surfaced
filter. Headline title and summary URLs are removed only in this response.

Jade articles are included stored records, newest fetch first, with string
titles and bodies. Date mode matches slot `run_date`; since mode matches slot
`finished_at` within the window and excludes running slots. Articles are
globally de-duplicated by id and URL key across holdings and macro themes.
A shared article appears only under the first holding identifier in position
order. Holdings with neither headlines nor articles are omitted.

Macro themes come from the caller's latest `success` or `skipped` report on
or before the requested date (or the window end's ET date in since mode),
with latest creation time breaking ties. Themes keep their stored order.
Every account, with or without a subscription, receives stored pool headlines matched by the report macro
detector, using title and provider snippet keywords. Rows labeled `commentary`
or `off_topic` are excluded; `development` and unlabeled rows are eligible.
Date mode uses publication date; since mode uses pool ingestion time,
including the time an existing instrument row is promoted into the pool.
Only themes in that source report are returned. Headlines may appear under
several themes and are not de-duplicated against holding headlines. Themes
without material keep empty arrays. No qualifying report falls back to the themes detected from the same item pool
with `source_report_id: null` and `source_report_date: null`; if the pool has
no hit, `themes` is empty. Jade macro articles follow the same slot selection
and global article de-duplication as holding articles.

```text
{
  detail: "headlines" | "full", date: date | null,
  since: timestamp | null, next_since: timestamp | null, has_more: boolean | null,
  holdings: [{identifier: string,
    headlines: [{title: string, published_at: timestamp, summary: string | null}],
    articles: [{title: string, published_at: string | null, body: string}]
  }],
  macro: null | {
    source_report_id: UUID | null, source_report_date: date | null,
    themes: [{theme: string,
      headlines: [{title: string, published_at: timestamp, summary: string | null}],
      articles: [{title: string, published_at: string | null, body: string}]
    }]
  },
  other: [{title: string, published_at: string | null, body: string}],
  access: {
    level: "macro_headlines" | "holding_headlines" | "full",
    available_with_plans: [{plan: "daily" | "jade", adds: string}]
  }
}
```

In date mode `since`, `next_since` and `has_more` are null; in since mode
`date` is null and `since` echoes the input normalized to ET.

Advanced example, `GET /agent/v1/intel?date=2026-10-15`:

```json
{"detail":"headlines","date":"2026-10-15","since":null,"next_since":null,"has_more":null,
 "holdings":[{"identifier":"NVDA","headlines":[{"title":"Company update","published_at":"2026-10-15T12:00:00-04:00","summary":null}],"articles":[]}],
 "macro":{"source_report_id":"00000000-0000-0000-0000-000000000001","source_report_date":"2026-10-15","themes":[{"theme":"Monetary policy","headlines":[],"articles":[]}]},
 "other":[],
 "access":{"level":"holding_headlines","available_with_plans":[{"plan":"jade","adds":"Headline summaries, included article text and six risk tools."}]}}
```

Jade example, same request:

```json
{"detail":"full","date":"2026-10-15","since":null,"next_since":null,"has_more":null,
 "holdings":[{"identifier":"NVDA","headlines":[{"title":"Company update","published_at":"2026-10-15T12:00:00-04:00","summary":"Provider snippet"}],"articles":[{"title":"Company development","published_at":null,"body":"Included article text"}]}],
 "macro":{"source_report_id":"00000000-0000-0000-0000-000000000001","source_report_date":"2026-10-15","themes":[{"theme":"Monetary policy","headlines":[],"articles":[{"title":"Policy development","published_at":null,"body":"Included macro article text"}]}]},
 "other":[],
 "access":{"level":"full","available_with_plans":[]}}
```

Intelligence carries no source links, URL keys, provider or publisher fields.
Use the supplied text; do not infer or invent source attribution.

## Technical position (Advanced or Jade)

`GET /agent/v1/technical?date=YYYY-MM-DD`

`GET /agent/v1/technical/series?ticker=AAPL&start=YYYY-MM-DD&end=YYYY-MM-DD`

Requires an active Advanced or Jade subscription. Either token permission can
read. Normal Agent limits and quiet windows apply, without an extra bucket or
quota increase. These reads send no access notice and collect no new data.

The table's optional `date` is an ET calendar date; omitting it uses current
holdings and today ET. A supplied date uses the latest holdings snapshot on or
before it. The response has `as_of`, nullable `holdings_date`, and `positions`.
No prior snapshot gives `holdings_date: null` and an empty positions list.
Each position contains `ticker`, `name`, nullable `last_close`, `bars`, and
nullable `pct_vs_sma50`, `pct_vs_sma200`, `range_52w_low`, `range_52w_high`,
`pct_in_52w_range`, `vol_20d_annualized`.

The series requires `ticker`. Optional `end` defaults to today ET, and `start`
to 91 calendar days before `end`. Bounds are inclusive; at most 92 calendar
days per request. The ticker must be in current holdings or a holdings snapshot
within the requested range. Its response has `ticker`, `name`, `start`, `end`,
and `points`: each contains `date`, `close`, and the four nullable ratio fields
`pct_vs_sma50`, `pct_vs_sma200`, `pct_in_52w_range`, `vol_20d_annualized`.
Only captured trading-day closes produce points. Each point uses at most the
preceding 420 calendar days of closes, including that day. Insufficient history
gives null metrics. Ratios are fractions: `0.052` means 5.2%. These are descriptive
price facts, not trading signals. Data is computed on demand from stored closes.

Coded errors use `detail: {code, message}`: 422 `invalid_date` for a future table
date, 422 `invalid_range` for reversed dates or a future end, 422 `range_too_long`
for more than 92 inclusive days, and 404 `ticker_not_held` for an unheld ticker.
Malformed date parameters return the normal 422 validation response.

## Current holdings (no subscription required)

These routes manage the caller's current holdings records. They do not access
broker accounts or execute trades. GET and validation accept either token
permission; every mutation requires `holdings_write`. No subscription is
required. Report/snapshot/intelligence routes
remain read-only. The Agent-only OpenAPI schema is available at
[https://api.portfonia.com/agent/openapi.json](https://api.portfonia.com/agent/openapi.json).

| Method / path | Body and result |
| --- | --- |
| `GET /agent/v1/holdings` | No body. 200 complete book. |
| `PUT /agent/v1/holdings` | `{version, holdings, delete_ids}`. 200 complete book, plus optional `next_steps`. |
| `POST /agent/v1/holdings` | `{version, holding}`. 201 `{version, holding}` plus optional `next_steps`. Idempotency-Key required. |
| `PUT /agent/v1/holdings/{holding_id}` | `{version, holding}`. 200 `{version, holding}` plus optional `next_steps`. |
| `PATCH /agent/v1/holdings/{holding_id}` | `{version, changes}`. 200 `{version, holding}` plus optional `next_steps`. |
| `DELETE /agent/v1/holdings/{holding_id}` | No body; `If-Match: "<version>"`. 200 `{version, deleted_id}`. |
| `POST /agent/v1/holdings/validate` | Discriminated operation below. 200 validation result; no saving. |

A complete book is `{version: string, holdings: [record], metadata: [metadata]}`.
Each record contains its stable UUID `id` plus the writable fields below.
Metadata is separate, keyed by `id`: `asset_class`, `capture_supported`,
`last_manual_update` (timestamp/null), `created_at`, `updated_at` and
`position` (integer/null). `holdings` can be reused directly in complete PUT;
never copy `metadata` into the write body. Empty GET is legal. Same tickers in
separate accounts retain separate IDs; zero-share watched rows remain included.

Required writable fields: nonempty string `name`, supported uppercase `currency`
and `pricing_mode` (`auto` or `manual`). Optional fields default to null:
`ticker`, `fund_code`, `shares`, `avg_cost`, `current_value`, `asset_type`,
`market`, `broker`, `account`, `portfolio`, `notes`, `watch_tier`.
Unknown keys, system timestamps, captured prices, `asset_class`, capture support
and internal account IDs cannot be submitted. Optional identity/grouping/notes
fields are strings/null. Currency accepts USD, CNY, CNH, HKD, GBP, EUR, JPY,
SGD, AUD, CAD, CHF, KRW, TWD, MOP and NZD. `asset_type` is stock/etf/fund/cash/wmf/other
or null; `market` is US/HK/A-Share/UK/Europe/Japan/Korea/Other or null;
`watch_tier` is watch/focus/critical or null. A new row with `pricing_mode` `auto`
and a ticker must have an `asset_type`; otherwise the write returns 422
`invalid_holding` with the path of the field. An existing row with a ticker and
a null `asset_type` is skipped by headline collection; correct it with PATCH.

Amounts are null or JSON strings matching `^(0|[1-9][0-9]*)(\.[0-9]+)?$`.
Numbers, signs, exponent notation, NaN and infinity are rejected. Values pass
directly through Decimal and encrypted storage without float conversion.
Responses use fixed-point decimal strings, with fractional trailing zeros
removed. Cash and WMF must have manual pricing, a non-null current_value and
no ticker or fund_code. Other missing inputs are not fabricated. Existing
instrument/market/currency normalization applies; identity changes clear stale
stored prices. System capture does not change the holdings-input version.

Complete PUT requires every existing ID exactly once in `holdings` or
`delete_ids`. Lists must be unique and disjoint. Omission never deletes:
A/B/C -> holdings A/B + delete C succeeds; A + delete C fails because B is
unaccounted for, with no writes. Retained rows keep their IDs; new rows omit
`id` or set it null. Submitted array order sets positions 0..n-1. At least
one holding is required. Single DELETE cannot remove the last row; clear in
the browser UI. Ownership errors never disclose another user's row existence.

Single PUT replaces all writable fields and clears omitted optional fields to
null/defaults. PATCH retains omitted fields; explicit null clears nullable
fields only. Required fields cannot be null. Empty PATCH preserves stored fields,
including legacy values and prices, but increments the version. New single
rows append; single updates retain order. Whole and single changes are atomic,
including account resolution. Every successful mutation increments the version
once, including unchanged writes. Manual creation/value changes update the manual timestamp.

Every write requires the current canonical nonnegative integer string version
(`"0"`, `"1"`, etc.), in the body except DELETE's quoted If-Match header.
Do not combine version sources. A stale version returns 409 version_conflict
with `current_version`; reread and reconcile, rather than blindly replacing
the version in an old payload. No-subscription/Basic/Advanced/Jade caps are 30/30/50/100 stored
rows, counting cash and watches. Existing over-limit books remain readable and
editable/reducible; operations introducing rows must end within the cap.

Only POST creation requires a trimmed 1-128-character ASCII Idempotency-Key
using letters, digits, `.`, `_`, `:` or `-`. Keys are shared across the user's
tokens. Preserve the original key, version and payload for a retry. Within
24 absolute hours, identical canonical content returns the original status,
body, IDs and version with `Idempotency-Replayed: true`, before stale-version
checking. Decimal spelling/default omission and JSON key order are canonicalized.
Different content under the same key returns
409 idempotency_conflict. At exact expiry the key can be reused. Failed attempts
do not reserve a key. Authentication, token permission and limits still
apply to replay. Its old version is intentional; reread before another write.

Validation accepts exactly one of:

```text
{operation:"replace_all", version, holdings, delete_ids}
{operation:"create", version, holding}
{operation:"replace", version, holding_id, holding}
{operation:"patch", version, holding_id, changes}
```

It returns `{valid:true, version, normalized:<same operation shape>}` or
`{valid:false, version, errors:[{code,path,message}]}` for domain errors,
including stale version, cap, incomplete collection and unavailable IDs.
The response version is the current version. PATCH normalization returns the
merged writable fields (empty changes remain empty). Structural malformed JSON,
unknown fields and invalid field types return 422. Validation reads a consistent
book but does not reserve its version or guarantee a later write. It writes no
holdings/accounts/idempotency result, increments no version, captures no prices
and sends no data notice. Normal auth bookkeeping, limits and audit still apply.

New holdings domain errors use `{detail:{code,message,...}}`:

| Status | Codes / additional fields |
| --- | --- |
| 403 | holdings_write_required |
| 404 | holding_not_found for absent or foreign IDs |
| 409 | version_conflict (current_version), idempotency_conflict, holding_limit (limit/current_count), last_holding_requires_ui |
| 422 | empty_holdings (clear in browser), incomplete_collection (owned missing_ids), duplicate_id, conflicting_id, invalid_holding, invalid_idempotency_key |
| 428 | version_required for DELETE without If-Match |

Existing 401/429/503 auth/protection and other endpoints' error shapes are
unchanged. GET/whole PUT audit counts returned rows; single operations count
one; validate counts candidate rows. Request audit never stores bodies, keys or
replay payloads. Successful replay bodies are stored separately with encryption
at rest; POST retries within 24 hours return the original result.

Successful reads of current holdings, holding change history, snapshots and Jade risk results
share at most one access email per ET day. Every successful Agent holdings write request,
including unchanged writes, may trigger a separate daily modification email.
An Agent write or file upload that sharply reduces holdings rows or changes total value may trigger a separate alert email, at most one per Eastern Time date of the write.
Validation and idempotent replay send no data notice. A notification failure
after commit preserves the success and replay result. Notice links revoke every
API token on the account at once, including other agents' tokens. Create new
tokens afterwards for agents you still want to run. Revocation stops future
access and does not undo saved changes.

### Recording a trade the user describes

1. Read the book and find the row by instrument and account. If several rows match, ask which one.
2. Buy on an existing row: new shares = old shares + bought shares; new `avg_cost` = (old shares x old `avg_cost` + bought shares x price) / new shares. If the old `avg_cost` is null, leave it null and tell the user. If the trade currency differs from the row currency, ask the user. If the row's `shares` is null and the calculation needs it, ask how many shares the user has; do not assume zero.
3. Partial sale: reduce `shares`; `avg_cost` does not change. Full sale: DELETE the row. The last remaining row can only be removed on the web.
4. Buy with no matching row: create one. Sale with no matching row: never create a row. Tell the user that no matching holding was found and ask which holding or account they mean. If the full sale is already reflected, nothing needs to change.
5. Write the change when the user's instruction is clear, then tell the user the exact before and after values. Ask first if anything is unclear.

Worked example: 10 shares at 180.00, buy 20 at 211.50, result 30 shares at 201.00.

### Following an instrument the user does not own

Create a row with `shares` set to `"0"`, `pricing_mode` `"auto"`, the ticker,
the correct `asset_type`, and a `watch_tier`: `watch` (minimum weight 5%),
`focus` (10%) or `critical` (15%) when a briefing selects material. Displayed
portfolio values and weights stay based on real holdings. Each following POST
uses the `version` returned by the previous response.

```json
{
  "version": "0",
  "holding": {
    "name": "Apple Inc.",
    "currency": "USD",
    "pricing_mode": "auto",
    "ticker": "AAPL",
    "shares": "0",
    "asset_type": "stock",
    "market": "US",
    "watch_tier": "focus"
  }
}
```

When a write sets a `watch_tier`, the response also has `next_steps` (a whole PUT only when it adds a new watched row). Adding the row is not the end of the task: unless you already run a daily task for the user, offer a daily summary of macro news, news about their instruments and scheduled events in one sentence, and create it when the user agrees, or at once if they already asked for regular news.

## Jade risk results (Jade)

An active Jade subscription is required; both `read_only` and `holdings_write`
tokens may read. These JSON-only endpoints return the caller's own results using
the same response models and values as the web tools. They read the shared
nightly price cache without fetching providers or saving results. Every series
is returned in full; there is no series-omission switch or CSV format. The
tracking result includes the saved reference components; reference writes and
a separate reference-read endpoint are not available to Agents.

| GET path | Query parameters |
| --- | --- |
| `/agent/v1/jade/replay` | `base_currency`, `benchmark`, `range` |
| `/agent/v1/jade/tail-risk` | `base_currency`, `benchmark` (fixed five-year history) |
| `/agent/v1/jade/stress` | Required `scenario`, `base_currency`, `benchmark` |
| `/agent/v1/jade/style` | `base_currency`, `benchmark` (fixed three-month window) |
| `/agent/v1/jade/correlation` | None (fixed 120-trading-day window, own-currency daily returns) |
| `/agent/v1/jade/tracking` | `base_currency`, `range` (uses the saved reference) |

`base_currency` defaults to your report currency, otherwise USD; allowed values
are USD, CNY, CNH, HKD, GBP, EUR, JPY, SGD, AUD, CAD, CHF, KRW, TWD, MOP and NZD.
`benchmark` defaults to `sp500`; choices are `sp500` (SPY), `dow30` (DIA),
`nasdaq` (ONEQ) and `csi300` (510300.SS). `range` defaults to `1Y`; choices are
`1M`, `3M`, `6M`, `YTD`, `1Y`, `3Y`, `5Y` (calendar spans).
Stress requires exactly one `scenario`: `dotcom_2000`, `gfc_2008`, `covid_2020`,
`rates_2022` or `tariffs_2025`. A missing or unknown scenario returns 422;
`scenarios` contains exactly the selected entry, never all five.

Across all six routes and all tokens of one user, the combined Jade limit is
one request every 180 seconds and at most ten per fixed 3600-second window.
These limits apply after the existing Agent burst and per-route hourly checks;
quiet windows and the account lock also apply. Jade refusals return 429 with
positive `Retry-After` seconds, without creating an account lock. The interval
is claimed before the hourly check, entitlement and query validation: a request
later rejected with 403, 422 or the Jade hourly 429 still consumes the interval.
An interval refusal does not extend that interval. Authentication precedes all
limits. Successful Jade reads share the once-per-ET-day access notice with
snapshot, current-holdings and change-history reads.

### Field reference and disclosure codes

Dates are `YYYY-MM-DD`. Ratios, returns, volatility and weights are decimal
strings with six decimals, where `"0.010000"` means 1%; `beta` has four decimals.
Display-currency amounts (`portfolio_value`, `var_amount`, `cvar_amount`,
`shock_amount`) have two decimals. Counts are JSON integers; flags are booleans.
Tracking component weights are integer percentages. Null means unavailable or
inapplicable, never an inferred zero. Names and symbols identify instruments;
disclosure decisions use the following codes and flags, without localized text.

Fields shared by replay, tail risk and style:

| Field | Meaning and availability |
| --- | --- |
| `status` | `no_holdings`: no positively valued holdings; `pending`: portfolio history is not ready or no holdings could be included; `insufficient`: too few usable return samples; `ok`: portfolio calculation is available. Replay needs ten returns; style also needs all basis histories attempted and 42 overlapping three-day returns. Tail risk inherits fixed-5Y replay status. |
| `base_currency` | Currency used for valuation and historical FX conversion. |
| `benchmark` | Requested benchmark code listed above. |
| `benchmark_symbol`, `benchmark_name` | Selected benchmark ETF identity. |
| `benchmark_status` | `pending`: cache not attempted; `unavailable`: attempted but history/FX or samples do not support a result; `ok`: benchmark calculation available. Portfolio results can remain available when the benchmark is not. |
| `window_start`, `window_end` | Requested calendar bounds ending on the latest cached S&P 500 session on or before today ET; style uses 3M and tail risk 5Y. |
| `first_valid_date` | First usable portfolio level date, or null. |
| `sample_count` | Replay/tail-risk valid daily return count; style overlapping three-day return count on common basis dates. |
| `coverage` | Coverage object below, retained even when calculations are unavailable. |

`coverage` is also returned by each stress scenario and tracking:

| Field | Meaning and availability |
| --- | --- |
| `own_share` | Included value share using own price or fund NAV history. |
| `head_proxy_share` | Share using beta-scaled proxy history before own history begins. |
| `proxy_share` | Share using a class/market ETF throughout. |
| `cash_share` | Share held constant in its own currency, then converted through historical FX. |
| `cash_assumed_share` | Share treated as cash (wealth-management products and applicable CNY/CNH bond funds without usable own history). |
| `approx_share_at_start` | Sum of head-proxy, proxy and cash-assumed shares at the start. |
| `data_quality` | True at approximation share >= 0.66; a disclosure flag, not a result suppression. |
| `pending_share` | Pending positive value divided by included plus pending value; null when no pending value. |

Included shares use included positive current value as denominator. If nothing
is included they are zero. Proxies can mask instrument-specific tail losses and
mechanically improve fitted/tracking similarity; they do not establish safety.

Replay adds `range`, `skipped_days` (sample-calendar dates lacking a complete
portfolio level), `points`, `metrics` and `holdings`. `points[]` has `date`,
`portfolio` and `benchmark`: cumulative returns from each series' first usable
value, with null benchmark values when unavailable. Points are empty unless the
portfolio is ok. `metrics` has nullable `portfolio` and `benchmark` objects:

| Metrics field | Meaning |
| --- | --- |
| `cumulative_return` | Last value / first value minus one. |
| `annualized_return` | Compound return annualized using actual calendar days and 365.25 days/year. |
| `annualized_vol` | Sample standard deviation of daily returns times sqrt(252). |
| `max_drawdown` | Most negative peak-to-trough return. |
| `max_drawdown_peak`, `max_drawdown_trough` | Corresponding dates, earliest ties. |
| `worst_day`, `worst_day_date` | Lowest daily return and its end date. |
| `worst_month`, `worst_month_label` | Lowest calendar-month return and `YYYY-MM`; both null for 1M. |

`holdings[]` in replay and stress contains:

| Field | Meaning and availability |
| --- | --- |
| `holding_id`, `name` | Caller-owned saved holding UUID and name. |
| `weight` | Included current-value share, null for excluded rows. |
| `method` | `own`: own adjusted ticker history; `fund_nav`: own total-return NAV; `head_proxy`: beta-scaled ETF fill before own history; `proxy`: ETF throughout; `cash`: cash in own currency; `cash_assumed`: cash approximation; `excluded`: not used in the calculation. |
| `excluded_reason` | Null for included rows. `unvalued`: no positive valuation; `watch_only`: watched row with zero shares; `pending`: required history not attempted; `data_unavailable`: attempted data or FX does not support inclusion. |
| `proxy_symbol`, `proxy_name` | Proxy identity when a proxy is selected; can remain set after exclusion. |
| `beta`, `beta_samples` | Head-proxy scaling coefficient and paired return sample count; null otherwise. Beta defaults to 1 when fewer than 60 pairs or no positive proxy variance. |
| `own_first_date` | Earliest usable own-history date, when known. |

Replay holdings also have `own_history_unavailable` (true when attempted own
history cannot be used), `own_vol` (own annualized volatility, null below ten
paired returns) and `proxy_segment_vol` (annualized volatility of the filled
segment, null below two proxy returns).
Stress holdings instead add `asset_class` (classification or null), `proxy_for`
(primary proxy symbol when a substitute is used, else null), and `price_only`
(true when the chosen proxy lacks dividend adjustment).

Tail risk adds:

| Field | Meaning and availability |
| --- | --- |
| `month_windows` | Number of overlapping 21-position monthly return windows. |
| `month_independent` | Approximate non-overlapping count: floor(daily returns / 21). |
| `portfolio_value` | Included current value in display currency, null unless ok. |
| `levels` | 95% and 99% confidence entries; empty unless portfolio status is ok. |
| `histogram` | Daily-return bins `{lower, upper, count}` in ascending order (0.5 percentage-point width); empty unless ok. Bounds are return ratios. |
| `tolerance_status` | `ok` for a valid questionnaire; `no_questionnaire` when its reference cannot be computed. |
| `proxy_understates` | True when proxy/head-proxy share is positive; proxies may understate instrument-specific tail losses. |

Each `levels[]` entry has `level` (95 or 99), `available` (95 available for an
ok portfolio, 99 requires 500 daily returns), `tail_days` and `tail_windows`
(the worst ceil(n * (100-level) / 100) daily/monthly observations, nullable when
unavailable). `daily` and `monthly` are nullable historical loss cells;
`normal_daily` and `normal_monthly` are nullable normal-distribution comparison
cells; `benchmark_daily` and `benchmark_monthly` are nullable historical
benchmark cells, independently gated by benchmark samples. Monthly cells need
monthly observations; normal monthly needs at least two. `reference_daily` and
`reference_monthly` are nullable questionnaire-implied normal VaR ratios; a
questionnaire reference can exist even when a confidence level is unavailable.
Each cell has `var` (loss boundary) and `cvar` (mean loss in the tail), plus
nullable `var_amount` and `cvar_amount` (only historical portfolio cells have
amounts). Positive means loss; a tail gain yields a negative loss ratio.

Stress's envelope has `base_currency`, requested `benchmark`, primary
`benchmark_symbol`, primary `benchmark_name`, and one-element `scenarios`.
Each scenario contains:

| Field | Meaning and availability |
| --- | --- |
| `id` | Selected scenario code. |
| `peak_date`, `trough_date` | Fixed historical episode peak and trough. |
| `window_start`, `window_end` | Scenario history bounds including context around the shock. |
| `status`, `first_valid_date`, `sample_count` | Portfolio availability, first usable date and valid return count, using the same status codes; ten returns needed for ok. |
| `portfolio_value` | Included current value; null unless ok. |
| `shock_return`, `shock_amount` | Peak-to-trough return and its display-currency amount; null unless ok. Negative is a loss. |
| `max_drawdown`, `max_drawdown_peak`, `max_drawdown_trough` | Worst drawdown over the full scenario window and dates; null unless ok. |
| `benchmark_symbol`, `benchmark_name` | Resolved scenario benchmark identity, including a substitute if needed. |
| `benchmark_status` | Same codes as replay; ok also requires usable peak and trough values. |
| `benchmark_shock_return`, `benchmark_max_drawdown` | Benchmark shock and window drawdown; null without ok portfolio and benchmark. |
| `contributions` | `{asset_class, contribution}` entries sorted by contribution then class; peak-value-normalized shock contributions, empty unless ok. |
| `points` | `{date, portfolio, benchmark}` full path of returns relative to the fixed peak value (not first-point rebasing); benchmark nullable, empty unless portfolio is ok. |
| `coverage`, `holdings`, `proxy_understates` | Objects/codes defined above; proxy-understatement flag is true for positive proxy/head-proxy share. |
| `substitutions` | Chosen alternatives `{primary, symbol, name, price_only}` for included holdings and an available benchmark; `primary` is the original ETF, `symbol` and `name` identify the substitute, `price_only` means no dividends. Empty when no alternatives were used. |
| `price_only` (holding/substitution), `benchmark_price_only` | Whether the selected holding proxy/substitution or scenario benchmark is a price-only index. |
| `price_index_symbols` | Sorted unique price-only proxy/available-benchmark symbols; empty when none. |
| `fx_source` | `standard` for normal cached FX in 2020/2022/2025; `fred` for the 2000/2008 FRED historical FX windows, including CNY-for-CNH and HKD-peg-for-MOP approximations. |

Style adds `horizon_days` (3), `min_samples` (42), nullable `portfolio` and
`benchmark_fit`, `points` and `proxy_inflates_fit`. Each fit has `weights` (all
13 `{symbol, weight}` basis ETF weights, nonnegative and summing to one before
serialization), nullable `r_squared` (1 - residual variance / return variance,
null for constant returns, possibly negative), `residual_vol` (annualized
unexplained volatility), and `low_fit` (true when non-null unrounded R² < 0.60).
Rounding each weight independently may change their displayed sum slightly.
`points[]` has `date`, `portfolio`, `style_mix`: cumulative returns of unchanged
holdings and the fitted fixed mix. Non-ok portfolio results have null fits and
empty points; benchmark fitting has its own availability gate.
`proxy_inflates_fit` is true when proxy/head-proxy share is positive, disclosing
that proxy history can inflate the fit. The fitted mix is a statistical
explanation, not actual holdings or a proposed allocation.

Correlation's complete fields are `status` (`ok`, `pending`, `no_holdings`,
`insufficient`), `window_start`, `window_end` (first and last of the 121 S&P 500
trading days), `return_count` (120), `threshold` (`"0.80"`), `included_count`
(auto-priced instruments with full 121-day own-currency history and non-constant
returns), `groups` (empty unless `ok`), and `not_included` (names of positive-value
rows omitted from grouping, in book order, once each). Each entry in `groups[]`
has combined portfolio `share` and `members[]` (`name`, `symbol`, `share`), ordered
largest share first then book order; shares are six-decimal fractions of total
portfolio value including cash. Every pair inside a group had a daily-return
correlation strictly above 0.80.

Tracking's complete fields are `status`, `range`, `base_currency`, `window_start`,
`window_end`, `first_valid_date` (inherited portfolio replay context),
`components`, `benchmark_saved`, `benchmark_status`, `sample_count`,
`horizon_days`, `min_samples`, `metrics`, `points`, `coverage`, `proxy_note`.
`components[]` has `symbol` and integer-percent `weight`, preserving saved
order; `benchmark_saved=false` selects the unsaved 60% SPY / 40% AGG example.
Reference choices are SPY, QQQ, DIA, ONEQ, IWF, IWD, IWM, ACWI, EFA, EEM, 2800.HK,
510300.SS, ISF.L, EXSA.DE, 1306.T, 069500.KS, AGG, TLT, BIL, GLD, DBC, VNQ, XLE,
and CASH (constant in display currency). They are read here, not editable.
`benchmark_status` is null until portfolio status is ok, then `pending` if any
reference series is unattempted, `unavailable` if common-date endpoint coverage
fails, or `ok`. `sample_count` counts overlapping five-position active returns;
`horizon_days=5`, `min_samples=10`. `metrics` is null and `points=[]` unless both
portfolio and reference are ok. Metrics fields are `portfolio_return`,
`benchmark_return` (daily constant-weight reference), `excess_return` (their
cumulative difference), `annualized_excess` (difference between separately
annualized returns) and nullable `tracking_error` (annualized sample deviation
of five-day active returns, null below ten samples). `points[]` has `date` and
`excess` (cumulative portfolio return minus cumulative reference return).
`proxy_note` is true when proxy/head-proxy share is positive. `coverage` follows
replay. Overlapping returns are not independent observations.

### Short response examples

These are JSON response excerpts: other envelope fields are omitted for
brevity. Series arrays are explicitly truncated to one illustrative point/bin
below; actual responses return the entire series. Values are illustrative,
not a user's results. Consult each guide for the method and limitations.

[Replay guide](https://portfonia.com/guides/jade-replay):

```json
{"range":"5Y","status":"ok","base_currency":"USD","points":[{"date":"2026-10-08","portfolio":"0.100000","benchmark":"0.120000"}]}
```

[Tail-risk guide](https://portfonia.com/guides/jade-var):

```json
{"status":"ok","portfolio_value":"10000.00","tolerance_status":"no_questionnaire","proxy_understates":false,"histogram":[{"lower":"-0.010000","upper":"-0.005000","count":12}]}
```

[Stress guide](https://portfonia.com/guides/jade-stress), `scenario=covid_2020`:

```json
{"base_currency":"USD","benchmark":"sp500","scenarios":[{"id":"covid_2020","status":"ok","shock_return":"-0.200000","shock_amount":"-2000.00","fx_source":"standard","points":[{"date":"2020-03-23","portfolio":"-0.200000","benchmark":"-0.300000"}]}]}
```

[Style guide](https://portfonia.com/guides/jade-style):

```json
{"status":"ok","horizon_days":3,"min_samples":42,"proxy_inflates_fit":false,"points":[{"date":"2026-10-08","portfolio":"0.040000","style_mix":"0.035000"}]}
```

[Correlation guide](https://portfonia.com/guides/jade-correlation):

```json
{"status":"ok","window_start":"2026-04-20","window_end":"2026-10-09","return_count":120,"threshold":"0.80","included_count":7,"groups":[{"share":"0.500000","members":[{"name":"SPDR S&P 500 ETF Trust","symbol":"SPY","share":"0.250000"},{"name":"Invesco QQQ Trust","symbol":"QQQ","share":"0.150000"},{"name":"iShares Russell 1000 Growth ETF","symbol":"IWF","share":"0.100000"}]},{"share":"0.250000","members":[{"name":"iShares Core U.S. Aggregate Bond ETF","symbol":"AGG","share":"0.200000"},{"name":"iShares 20+ Year Treasury Bond ETF","symbol":"TLT","share":"0.050000"}]}],"not_included":[]}
```

[Tracking guide](https://portfonia.com/guides/jade-tracking):

```json
{"status":"ok","range":"1Y","components":[{"symbol":"SPY","weight":60},{"symbol":"AGG","weight":40}],"benchmark_saved":false,"benchmark_status":"ok","proxy_note":false,"points":[{"date":"2026-10-08","excess":"0.010000"}]}
```

## Verify token permissions

`GET /agent/v1/token` checks the current token without a paid-subscription
requirement or data notice. It uses normal read limits, quiet windows and request
audit. Returns `name`, the stored 12-character `prefix`, `permission`, ET ISO 8601
`created_at`, nullable ET `expires_at`, and `capabilities` booleans. `reports`,
`snapshots`, `intel` and `holdings_read` are always true.
`holdings_write` requires the token's `holdings_write` permission (no
subscription required). A holdings-write token can also sign out web devices
via the session endpoints below without affecting personal API tokens.
`jade` requires active Jade, regardless of token permission, and indicates
full intelligence detail; `intel` alone indicates headline access.
Change history follows `holdings_read`. No quota or plaintext token is returned.

## Holding change history

`GET /agent/v1/holdings/changes?start=YYYY-MM-DD&end=YYYY-MM-DD` requires no
subscription and accepts either token permission. Both inclusive ET dates
are required: `today ET - 29 days <= start <= end <= today ET`; invalid ranges
return 422. Reads use normal read limits and share the daily access notice with
current holdings, snapshots and Jade risk results. Audit item count is the returned group count.

Response: `{start, end, truncated, items}`. Up to 100 groups are returned, ordered
by time descending then ID descending; narrow the range if `truncated` is true.
Each group has `id`, ET ISO 8601 `changed_at`, `source` (`web`, `file`, `agent`, `rollback`),
nullable `token` (`{name, prefix}` for Agent writes), `rollback_to` (nullable ET ISO 8601 target change time), and `rows`. Each row has
`holding_id`, `holding_name`, `kind` (`created`, `updated`, `deleted`) and `fields`.
Each field has `field`, `before`, `after`: strings, integer position, or null.
Amounts are fixed-point decimal strings without fractional trailing zeros.

History records user-input changes from web, file upload, Agent writes and rollbacks,
including row positions. Captured prices and other system fields are excluded.
File replacement records old IDs as deleted and new IDs as created. Empty or
unchanged writes, failed writes and idempotent replays create no history group.
History is encrypted at rest, retained for 30 days and visible only to its user
and their Agent. The signed-in `/holdings` page links to the history page.

## Signed-in web sessions

No subscription is required. Normal Agent request limits and scheduled quiet
windows apply. Signing out web devices never revokes personal API tokens. An
agent must sign devices out only when the user asks for it.

- `GET /agent/v1/sessions` (any personal token): returns active web sign-ins,
  most recent activity first. Each item has `id`, nullable `browser` (`Edge`,
  `Chrome`, `Firefox`, or `Safari`), nullable `os` (`iOS`, `Android`,
  `Windows`, `macOS`, or `Linux`), `signed_in_at`, `last_seen_at`, and
  `remembered` (boolean). Raw session IDs, user-agent strings and IP addresses
  are never returned.
- `DELETE /agent/v1/sessions/{session_id}` (`holdings_write` token): signs out
  one active web session by ID. Returns `204`, or `404` if it is not an active
  session of this user.
- `DELETE /agent/v1/sessions` (`holdings_write` token): signs out every active
  web device for this account. Returns `204`.

## Receiving email and backup address

No subscription is required. Normal Agent request limits and scheduled quiet
windows apply. Change the receiving address or backup email only when the user
asks for it. Only the user can open a verification link. Only the user can
change the account email, at https://portfonia.com/profile. All three write
endpoints return `email_delivery` (`account_email`, `account_email_verified`,
`backup_email`, `backup_email_status`, `recipient`, `paused`, `next_steps`).

- `PUT /agent/v1/email-recipient` (`holdings_write` token) with
  `{"recipient":"account"}` or `{"recipient":"backup"}`: chooses which verified
  address receives briefings and other content emails, and resumes emails if
  paused. Returns `409` `email_not_verified` if that address is not verified.
  When the receiving address changes, a notice is sent to the verified account
  email.
- `POST /agent/v1/backup-email` (`holdings_write` token) with
  `{"email":"backup@example.com"}`: sends a verification link to the backup
  address, replaces a pending backup address, or resends to the same address.
  Once the user opens the link, content emails switch to the backup address
  automatically. Check `GET /agent/v1/account` afterwards. Returns `422`
  `invalid_email` or `same_as_account`, `409` `backup_email_exists` when a
  different backup is already set, `429` `resend_too_soon`, or `502`
  `verification_send_failed`.
- `DELETE /agent/v1/backup-email` (`holdings_write` token, optional query
  `confirm=true|false`, default `false`): removes the backup email, supersedes
  any pending backup verification link, and switches back to the account
  address if the backup was receiving emails. Pass `confirm=true` only when the
  backup is verified and the account email is not; without it, returns `409`
  `confirmation_required` so you can tell the user that no emails will be sent
  until the account email is verified while the subscription still charges.

While `email_delivery.paused` is true, content emails are off because the user
unsubscribed or reported an email as spam, the subscription still charges, and
briefings remain available on the website and through this API. Turn emails
back on only when the user asks.

## Report settings

No subscription is required for the route itself; turning on News Flash and
changing the briefing schedule require an active Jade subscription. Normal
Agent request limits and scheduled quiet windows apply. Change a setting only
when the user asks. No notice email is sent.

Request: `PATCH /agent/v1/settings` (`holdings_write` token). Every field is
optional; `null` means not sent. At least one field must be set, and unknown
fields are rejected (`422`). All sent fields are applied in one transaction,
or none are applied.

- `report_language`: `"en"`, `"zh"` (Simplified Chinese), or `"zh-Hant"`
  (Traditional Chinese).
- `report_currency`: `"USD"`, `"CNY"`, `"CNH"`, `"HKD"`, `"GBP"`, `"EUR"`,
  `"JPY"`, `"SGD"`, `"AUD"`, `"CAD"`, `"CHF"`, `"KRW"`, `"TWD"`, `"MOP"`, or
  `"NZD"`.
- `email_sections`: list of `"key_changes"`, `"portfolio"`, `"macro"`,
  `"calendar"`, `"holdings"`, `"exposure"` (stored in briefing order; an empty
  list turns briefing emails off).
- `news_flash_enabled`: boolean. Setting `true` requires an active Jade
  subscription; `false` does not.
- `cadence`: `"weekly"`, `"mwf"`, or `"daily"`. Requires an active Jade
  subscription; changes the briefing schedule without changing plan charges or
  renewal dates.

Response `200`: the updated `GET /agent/v1/account` object plus top-level
`next_steps` (explaining that language or currency changes take effect from
the next briefing, and that a schedule change may require moving any scheduled
task). When `report_settings.email_sections` is empty,
`report_settings.next_steps` explains that no briefing emails are sent while an
active subscription still charges.

Errors: `403` `holdings_write_required` for a read-only token; `403`
`subscription_required` when setting `news_flash_enabled: true` or `cadence`
without an active Jade subscription (nothing in the request is applied); `422`
for an empty body, unknown field, or invalid value.

## Limits, errors and token security

Limits apply per account across all of its tokens, only to agent endpoints that use a token:

- 20 requests per endpoint per hour (fixed window).
- More than 10 requests across endpoints within one minute locks token
  access for 15 minutes.
- Single-row holdings POST/PUT/PATCH/DELETE use a separate
  shared limit of 30 per minute and 100 per hour instead of the two limits
  above. Request 31 in one minute locks all token access for 15 minutes.
- Requests pause from five minutes before a heavy scheduled job's scheduled
  time until five minutes after it finishes. Heavy jobs include intelligence
  collection and scheduled briefings. Retries keep access paused. A schedule
  window also covers five minutes after the scheduled time while publication
  is pending.

Authentication precedes limits; limits precede entitlement and parameter
validation. On 429, wait for `Retry-After` seconds before retrying. Do not
attempt to bypass account limits by switching tokens.

| HTTP status | Meaning |
| --- | --- |
| 401 | Missing, unknown, expired or revoked token; inactive user; or session JWT used instead of an API token (`unauthorized`). |
| 403 | Required subscription missing (`subscription_required`): Advanced or Jade for technical position; Jade for Jade results, turning on News Flash, or changing the briefing schedule on `PATCH /agent/v1/settings`. A subscription, holdings write, session sign-out, receiving-email change, or `PATCH /agent/v1/settings` call with a read-only token returns structured `holdings_write_required`. |
| 409 | Agent signup address may already exist (`email_unavailable`); subscription errors (`jade_managed`, etc.); holdings conflicts (`version_conflict`, `idempotency_conflict`, `holding_limit`, `last_holding_requires_ui`); or receiving-email conflicts (`email_not_verified`, `backup_email_exists`, `confirmation_required`). |
| 422 | Missing or invalid parameters, including dates, ranges, Jade scenario, or backup email (`invalid_email`, `same_as_account`). |
| 429 | Request limit or burst lock (`too many attempts, try again later`), or scheduled quiet window (`paused for a scheduled system job, not because of your requests; retry after the number of seconds in Retry-After`), both with positive `Retry-After` seconds; backup resend cooldown (`resend_too_soon`, no `Retry-After` header — wait 60 seconds). |
| 502 | External verification email send failed (`verification_send_failed`); nothing local was changed, retry. |
| 503 | Rate-limit protection is unavailable; access fails closed (`temporarily unavailable`). |

At most five active tokens are allowed. A token unused for 60 days expires
automatically; optional chosen expiry dates end at 23:59:59 ET. A token
created on the AI Agent page is read-only unless holdings write is chosen; signup
always issues a holdings-write token. The permission of a token is fixed.
Tokens are shown only once when created.
Keep them secret and revoke any token at the
[AI Agent page](https://portfonia.com/agent).

Requests are audited with time, user/token identifiers, endpoint, requested
dates, status, item count, IP and User-Agent. Audit records are retained for
90 days. Plaintext credentials, holding values and intelligence text are
not recorded in this request audit.

Holdings and related intelligence are private. Handle them only on the
user's behalf, under the user's instructions, and keep their token private.
