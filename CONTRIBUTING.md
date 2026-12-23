# Contributing to Portfonia

## Run it locally

Portfonia runs PostgreSQL 16 and Redis as backing services (either via Docker Compose or natively on your machine), with the FastAPI backend and Next.js frontend running on the host. `docker compose up` with no service names is the production layout and expects the project's own domains.

### Prerequisites

- Python 3.12
- [Bun](https://bun.sh/) (the only frontend package manager used in this repository; do not use `npm`)
- Make
- Docker with the Compose plugin (starts Colima automatically if `colima` is installed) **or** native PostgreSQL 16 and Redis
- A Supabase project (the free plan is enough) configured with asymmetric JWT signing keys (`ES256` or `RS256`), because the backend verifies tokens against JWKS

### Setup and start

1. Clone the repository:

   ```bash
   git clone https://github.com/portfonia/portfonia.git
   cd portfonia
   ```

2. Create the backend virtual environment and install dependencies, then install frontend dependencies:

   ```bash
   python3.12 -m venv backend/venv
   backend/venv/bin/pip install -r backend/requirements.txt
   (cd frontend && bun install --frozen-lockfile)
   ```

3. Copy the environment template:

   ```bash
   cp .env.example .env.local
   ```

4. Generate the required local secrets and identifiers, and paste them into `.env.local`:

   ```bash
   # APP_SECRET_KEY and DB_PASSWORD
   openssl rand -hex 32

   # ADMIN_API_TOKEN
   backend/venv/bin/python -c "import secrets; print(secrets.token_urlsafe(32))"

   # HOLDINGS_ENCRYPTION_KEY (required Fernet key)
   backend/venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

   # ADMIN_ID (UUID)
   backend/venv/bin/python -c "import uuid; print(uuid.uuid4())"
   ```

5. In `.env.local`, fill in your Supabase project values:

   - `SUPABASE_URL=https://<project-ref>.supabase.co`
   - `SUPABASE_PROJECT_HOST=<project-ref>.supabase.co`
   - `SUPABASE_ANON_KEY=<your-publishable-key>`
   - `SUPABASE_SERVICE_ROLE_KEY=<your-secret-key>`

   For a first run without paid APIs, leave the required placeholder values for LLM, search, and email in place, and comment out or remove `PADDLE_ENVIRONMENT`, `PADDLE_API_KEY`, `PADDLE_CLIENT_SIDE_TOKEN`, `PADDLE_WEBHOOK_SECRET`, and `PADDLE_CREDIT_PACKS` (payments stay disabled when `PADDLE_ENVIRONMENT` is unset).

6. Create `frontend/.env.local` with the three frontend variables, pointing `NEXT_PUBLIC_SUPABASE_URL` at your own Supabase project rather than the `auth.portfonia.com` default:

   ```bash
   cat > frontend/.env.local <<'EOF'
   NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
   NEXT_PUBLIC_SUPABASE_ANON_KEY=<your-publishable-key>
   BACKEND_URL=http://localhost:8000
   EOF
   ```

7. Start PostgreSQL and Redis with Docker (the command returns once both services are healthy):

   ```bash
   make infra-up
   ```

   If you run them natively instead, skip that command and create the role and database that `.env.local` names. The backend tests create their own databases, so the role needs `CREATEDB`:

   ```bash
   psql -d postgres -c "CREATE ROLE portfonia LOGIN CREATEDB PASSWORD '<DB_PASSWORD>'"
   psql -d postgres -c "CREATE DATABASE portfonia_dev OWNER portfonia"
   ```

8. Apply database migrations:

   ```bash
   make migrate
   ```

9. Start the backend and frontend in separate terminals:

   ```bash
   make backend    # http://127.0.0.1:8000 (health check: /health)
   make frontend   # http://localhost:3000
   ```

10. Open `http://localhost:3000/signup` and create an account. Signup uses your Supabase project's admin API and does not require an invitation.

11. Add a holding on the web UI (manual single-row entry works without background workers).

### Optional background processes

Both are optional for a first run:

- `make worker` runs the Celery worker for asynchronous jobs (bulk holdings file uploads, on-demand report generation, Jade computations, and email delivery).
- `make scheduler` runs Celery Beat for scheduled price capture, FX updates, intelligence collection, and recurring briefings.

### External keys and placeholder behavior

Required LLM, search, and email keys can be inert placeholders for local startup. Only the features that call them fail:

| Key | Features that need it | Behavior with placeholder / unset |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | Holdings file parsing, briefing generation (Pass 2), report translation, headline cleaning | App starts; those LLM calls fail |
| `TAVILY_API_KEY` | Scheduled intelligence search | App starts; Tavily search calls fail |
| `EXA_API_KEY` (optional) | Paid deep-research search slot | Skipped when unset |
| `PARALLEL_API_KEY` (optional) | Alternate paid search slot | Skipped when unset |
| `RESEND_API_KEY` | Sending briefings, verification emails, alerts, and notices | App starts; outbound email sends fail |
| `RESEND_ALL_ACCESS_API_KEY` (optional) | Polling Resend delivery status | Delivery-status polling skipped |
| `FRED_API_KEY` (optional) | US macro release dates in the forward calendar | Falls back to FOMC and earnings only |
| `FINNHUB_API_KEY` (optional) | News and US price-fetch fallback | Fallback skipped |
| `MASSIVE_API_KEY` (optional) | US end-of-day price fallback | Fallback skipped |
| `TWELVEDATA_API_KEY` (optional) | FX next-day recovery fallback | Fallback skipped |
| `PADDLE_ENVIRONMENT` / `PADDLE_API_KEY` / `PADDLE_CLIENT_SIDE_TOKEN` / `PADDLE_WEBHOOK_SECRET` (optional) | Credit pack checkout and webhooks | Payments disabled when `PADDLE_ENVIRONMENT` is unset |
| `BACKUP_OCI_NAMESPACE` (optional) | Scheduled database backups to object storage | Backup task disabled when empty |

## Before you change code

- Read the matching subsystem document under [`docs/mechanisms/`](docs/mechanisms/) before editing that area.
- Respect the product boundary: Portfonia stops at Layer 3 (facts, contextual mapping, and signals worth watching). Never emit investment advice (Layer 4: buy, sell, hold, recommend, target price, or equivalents) in prompts, UI, or API output.
- Open an issue first for anything beyond a small fix.

## Checks before a pull request

Run the checks for the areas you changed (`docs`-only changes can skip them):

```bash
# Backend (from backend/)
venv/bin/ruff format .
venv/bin/ruff check --fix .
venv/bin/mypy .
venv/bin/pytest -q

# Frontend (from frontend/)
bun run lint:fix
bun run typecheck
bun run test
bun run build   # mandatory for any frontend/ code change; requires NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY (placeholders work)
```

`Makefile` provides matching targets (`make lint`, `make lint-fix`, `make typecheck`, `make test-backend`, `make test-frontend`, `make test`). GitHub Actions CI runs `ruff format --check .` and `ruff check .` on pull requests that touch `backend/`.

`CLAUDE.md` rules about the maintainer's own machines, tokens, and private notes do not apply to outside contributors.

## Pull requests

- Branch from `main`.
- Use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages and PR titles.
- Keep all repository content (code, comments, docs, commits, PRs) in English.
- The maintainer decides on merges.
