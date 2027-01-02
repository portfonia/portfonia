<div align="center">

# Portfonia

**Market news, macro events and price moves, mapped onto the holdings you actually own.**

<!-- Badges are static SVGs in docs/assets/badges: GitHub's image proxy often times out on shields.io. -->
[![Website](docs/assets/badges/website.svg)](https://portfonia.com)
[![Releases](docs/assets/badges/releases.svg)](https://github.com/portfonia/portfonia/releases)
[![License: MIT](docs/assets/badges/license.svg)](LICENSE)
![Python 3.12](docs/assets/badges/python.svg)
![FastAPI](docs/assets/badges/fastapi.svg)
![Next.js](docs/assets/badges/nextjs.svg)

[Website](https://portfonia.com) ·
[Pricing](https://portfonia.com/pricing) ·
[Jade guides](https://portfonia.com/guides) ·
[Agent guide](https://portfonia.com/agent/guide) ·
[llms.txt](https://portfonia.com/llms.txt)

</div>

---

Portfonia is a software tool for individual investors. You enter your holdings once, across brokers and markets. Portfonia watches prices, FX, company news and macro events, and sends you a scheduled briefing that explains what changed and how it relates to your own positions. It adds portfolio analytics and risk tools on the web, and lets your own AI agent read your data and keep your holdings up to date through an API.

It stops at "what is worth noticing". It never tells you what to buy, sell or hold.

> **Current plans, prices and capabilities** are defined by [portfonia.com/pricing](https://portfonia.com/pricing) and [portfonia.com/llms.txt](https://portfonia.com/llms.txt). This repository's issues and pull requests record the product as it was at each point in time.

## Contents

- [Why Portfonia](#why-portfonia)
- [What you get](#what-you-get)
- [Plans at a glance](#plans-at-a-glance)
- [How it works](#how-it-works)
- [Output discipline](#output-discipline)
- [Privacy and security](#privacy-and-security)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Forking and contributing](#forking-and-contributing)
- [License](#license)

## Why Portfonia

Most market commentary is written for a generic audience. By the time it reaches an individual investor, two layers of work still remain: filtering for what is relevant to their positions, and translating a generic narrative into something specific to their exposure. Usually neither happens, so people either drown in noise or ignore the market entirely.

Portfonia closes that gap with a deliberately narrow scope: take your real holdings, watch the market, and tell you what is worth noticing, without telling you what to do about it.

## What you get

### Personalized briefings

- A scheduled email briefing: **weekly**, **Monday / Wednesday / Friday**, or **every weekday**. Each one covers what changed since your previous briefing.
- Structured sections:
  - key changes at the top of the briefing, summarizing the main developments across held and watched stocks and following open questions;
  - a portfolio snapshot grouped by custodian;
  - macro events and a forward calendar of US macro releases, FOMC dates and your holdings' earnings dates;
  - holding-specific news context;
  - a code-built price-anomaly table and exposure data.
- Every causal attribution carries an evidence-confidence label (**Established / Probable / Speculative**).
- Briefings in English, Simplified Chinese or Traditional Chinese.
- Every briefing is kept in your web report history, with Markdown and PDF download.

### Holdings and portfolio analytics

- Keep holdings current through your own **AI agent**, edit rows on the web, or bulk import from **CSV, Excel, Markdown or plain text** files (an LLM normalizes the file into structured rows).
- Supported holdings:
  - listings in the **US, Hong Kong, China A-shares, the UK, Europe, Japan and Korea**;
  - public mutual funds;
  - cash and foreign currency, valued across 14 currencies.
- Portfolio overview:
  - allocation by asset class, market, account and group;
  - approximate time-weighted performance against benchmarks (S&P 500, Dow 30, Nasdaq, CSI 300);
  - historical volatility, Beta, and risk and deviation measured against your stated risk preferences.
- A **technical position** page shows each holding's distance to its moving averages, where it sits in its 52-week range, and its volatility.
- Holding change history with rollback, and exports of holdings and portfolio data.

### Jade portfolio risk tools

| Tool | What it answers | Guide |
|---|---|---|
| Holdings replay | How would today's holdings have behaved over the last five years? | [jade-replay](https://portfonia.com/guides/jade-replay) |
| Tail risk (VaR / CVaR) | How large were the worst historical monthly losses for this book? | [jade-var](https://portfonia.com/guides/jade-var) |
| Historical stress scenarios | How would this book have moved through the 2000-2002 and 2008 crises, and the 2020, 2022 and 2025 shocks? | [jade-stress](https://portfonia.com/guides/jade-stress) |
| Style exposure | Which styles and markets does the book's return actually behave like? | [jade-style](https://portfonia.com/guides/jade-style) |
| Correlation groups | Which holdings moved together above 0.80 daily-return correlation over the last 120 trading days? | [jade-correlation](https://portfonia.com/guides/jade-correlation) |
| Tracking against your reference | How far does the book drift from a reference portfolio you define? | [jade-tracking](https://portfonia.com/guides/jade-tracking) |
| Rebalance and what-if | How would up to two edited versions of the book, with rebalancing rules, have compared over past prices? | [jade-what-if](https://portfonia.com/guides/jade-what-if) |

All seven tools use historical data and say so. They describe the past and do not forecast.

### An API for your own AI agent

Create a personal API token, and the agent you already use can work with your Portfonia data:

- **Read** report history, daily holding snapshots, intelligence headlines, technical position and Jade risk results. Without a subscription, an agent can create an account, read and manage current holdings (up to 30 rows), read daily snapshots and read macro headline titles; file import on the web needs a plan. What each plan adds is listed on the Pricing page.
- **Manage current holdings** with or without a subscription, using strict JSON APIs:
  - validation before anything is written;
  - idempotent creation;
  - optimistic versions;
  - field-level change history. Rolling back to an earlier version is done on the web.
- **Handle the account**: check the balance and plans, and subscribe or change plan from credits. Writes need a holdings-write token.
- Every request is audited. You receive data-access and modification notices, and you can revoke a token at any time.

The agent and its tooling log in to your institutions, download statements and schedule runs. Portfonia stores and updates the holdings records, and it never executes trades. Start with the [human guide](https://portfonia.com/agent/guide), [llms.txt](https://portfonia.com/llms.txt) or the [API reference](https://portfonia.com/agent.md).

### Languages

The web app is available in English, Spanish, Simplified Chinese and Traditional Chinese, with light and dark themes.

## Plans at a glance

Plans are paid monthly with prepaid service credits. See [Pricing](https://portfonia.com/pricing) for current prices, row limits and offers.

| | No subscription | Basic | Advanced | Jade |
|---|---|---|---|---|
| Briefing schedule | None | Weekly or Mon / Wed / Fri | Every weekday | Your choice, changeable at any time |
| Holdings management (AI agent, web editor), portfolio overview, report history | Yes (up to 30 rows) | Yes | Yes | Yes |
| File import (web) | | Yes | Yes | Yes |
| Agent: reports, snapshots, macro headlines, holdings management | Yes | Yes | Yes | Yes |
| Agent: holding-related headlines and technical position | | | Yes | Yes |
| Seven Jade tools (six risk tools readable by your agent) and fuller agent intelligence | | | | Yes |

## How it works

```mermaid
flowchart LR
    subgraph Inputs
        H["Your holdings<br/>web upload or Agent API"]
        M["Market data<br/>prices, FX, fund NAVs"]
        N["News and macro<br/>scheduled collection"]
    end
    subgraph Pipeline
        C["Capture and<br/>anomaly detection"]
        R["Holdings-aware<br/>briefing pass"]
        S["Compliance scan<br/>Layer-4 vocabulary"]
    end
    subgraph Outputs
        E["Email briefing"]
        W["Web: reports, portfolio,<br/>Jade tools"]
        A["Your AI agent"]
    end
    H --> C
    M --> C
    N --> R
    C --> R --> S
    S -->|passes| E
    S -->|passes| W
    C --> W
    W <--> A
    H <--> A
```

- **Shared work runs once; personalization comes last.** Price-anomaly detection runs once across every instrument anyone holds, and is then checked against each user's own thresholds. News collection and paid research run once per instrument and macro theme in four scheduled daily rounds (07:30, 13:00, 16:15 and 21:00 ET), so two people holding the same name do not pay for the same research twice.
- **The briefing pass reads, it does not search.** It uses only stored, accepted article text linked to your instruments and themes, together with your own price and exposure data.
- **A report that fails the compliance scan is held for review**, never emailed.

## Output discipline

Every AI-generated sentence stops at Layer 3:

| Layer | Content | Status |
|---|---|---|
| 1 | What happened (fact) | Allowed |
| 2 | How it relates to your holdings (context) | Allowed |
| 3 | Signals worth watching (pointer to observation) | Allowed |
| 4 | What you should do | **Never emitted** |

The model is instructed never to use advisory vocabulary (buy, sell, hold, target price, and similar), and a post-generation scan backs that up. The single disclaimer, in the report's own language, is injected by the template, not written by the model.

What Portfonia deliberately does **not** do:
- no trade execution;
- no tax or capital-gains computation;
- no options or derivatives analytics;
- no plain price-threshold alerts;
- no social or sharing features;
- no stock picks.

## Privacy and security

- **Field-level encryption at rest.** Holdings identity and amount fields, report text, and the inputs each report is built from are encrypted per field. A leaked backup does not expose positions in plaintext.
- **No training on your data.** Every LLM call is routed with no-training data handling (`data_collection=deny`), with no exception.
- **Default-deny identity.** Every request re-verifies a signed session against the auth provider's JWKS, and every service function takes an explicit user id. Sessions expire server-side after 15 idle minutes and after 8 hours at most.
- **Separate admin channel.** Operations run through a token-authenticated `/admin/*` API with scoped agent tokens and audit logging. There is no admin UI.
- **Minimal site logs.** The public website's access log stores no IP addresses or query strings and is kept for 90 days.
- **Secrets stay out of the repository.** Keys load only from untracked `.env` files.

## Architecture

| Layer | Choice |
|---|---|
| Frontend | Next.js (App Router) and shadcn/ui, built with Bun; next-intl in four locales |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy and Alembic |
| Jobs | Celery and Redis, with a Beat schedule for capture, intelligence and briefings |
| Database | PostgreSQL 16, self-hosted |
| Auth | Supabase Auth only (JWKS-verified sessions) |
| LLM | OpenRouter, with a model chosen per call shape (structured extraction, analysis, translation) |
| Email and payments | Resend; Paddle as Merchant of Record for credit packs |
| Hosting | One self-hosted VM running Docker Compose behind Caddy |

## Repository layout

```text
backend/            FastAPI app, Celery tasks, Alembic migrations, tests
frontend/           Next.js app, locale catalogs (frontend/src/locales), public llms.txt and agent.md
docs/mechanisms/    How each subsystem works, one file per area
docs/playbooks/     Procedures: reviews, testing, documentation governance
docs/deployment.md  Production deployment flow
tools/seo_monitor/  Weekly read-only search and AI-discovery monitor
```

## Development

Requirements:
- Python 3.12, PostgreSQL 16 and Redis (Docker or native) for the backend;
- Bun for the frontend. Bun is the only package manager used; do not use npm;
- A Supabase project (free plan is enough) for authentication.

For full local setup steps (environment template, secrets generation, frontend config, starting the app), see [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
# Backend
(cd backend && venv/bin/python -m ruff check . && venv/bin/python -m mypy . && venv/bin/python -m pytest -q)

# Frontend
(cd frontend && bun run lint && bun run typecheck && bun run test && bun run build)
```

Integration tests use a real PostgreSQL database, not a mock. [docs/deployment.md](docs/deployment.md) documents the project's own production deployment procedure. `make help` lists the developer commands.

## Forking and contributing

Portfonia started as an experiment and was then built out in full. The code is MIT-licensed: you are welcome to fork it and adapt it into your own platform. Issues and pull requests are welcome too.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and see [SECURITY.md](SECURITY.md) for reporting security vulnerabilities.

Before you change a subsystem, read its file under [`docs/mechanisms/`](docs/mechanisms/). Commits follow [Conventional Commits](https://www.conventionalcommits.org/).

## License

[MIT](LICENSE)
