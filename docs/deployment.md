# Deployment (three-layer flow + env-only sync)

For the #620/#621/#622 batch, deploy before 16:15 ET on a report weekday when
the first report is expected to use that day's post-close slot. If deployment
is later, the first report intentionally reads the most recent completed slot.
Run the irreversible #622 report-input scrub only after that day's backup and
with explicit owner authorization; do not regenerate existing reports.

### Three-layer deployment flow (MANDATORY)

**Full workflow + production server specs (provider, region, instance name,
IP, SSH user, remote paths) live ONLY in Obsidian `Hermes/Portfonia/Portfonia Environment Config.md`
— never in this repo.** This file (`CLAUDE.md`) is git-tracked, so it must
never carry any traceable identifier for the production host: no IP, no
cloud provider/region, no instance name, no SSH username, no remote
filesystem path. Look those up in the Obsidian doc before running any of the
commands below — they're written here with the specifics deliberately
omitted.

The one hard rule that governs every action here: code authority is
**local → Git only**. Never edit code on the production server, never `git
commit` there, never use it as a sync hub between machines — its only
legitimate local state is `.env` (uploaded via `scp`).

**The free-tier spec ceiling drifts — re-verify before assuming a number.**
The provider has silently cut the free-tier allocation more than once
without notice. Don't hardcode a spec number from memory or from an old note
here — check the provider's console/CLI before planning capacity.

**SSH stays open, guarded by fail2ban only** (`maxretry=10`, `findtime=10m`,
`bantime=10m` — relaxed from defaults after a prior fail2ban lockout on a
different service cost hours to recover from serial console). No source-IP
restriction: the dev machine has no fixed IP, and an agent session's own
egress IP isn't stable across runs either. If a future session gets banned
mid-task, the ban self-clears in 10 minutes — don't burn time trying to
route around it via the provider's serial console unless the task can't
wait.

**The dev-machine → production path is unreliable — not the production
server itself.** The production server has no known network problems on its
own connection to the internet or to OpenRouter. What's flaky is
specifically the link from the local dev machine to it, which routes
through the user's VPN/TUN proxy (confirmed 2026-08-06: SSH from this
machine repeatedly dropped mid-command while the server's own load/network
were fine). This means: **the connection can drop mid-command with no
warning** for anything originating from the dev machine (Claude Code's own
SSH, and likely the user's browser too, if it routes through the same
proxy) — two separate `docker compose up --build` launches died silently
mid-build this way, one via `nohup ... & disown` on the remote side, one via
keeping the SSH session itself alive locally with `run_in_background` —
neither survives an actual network drop, because both still depend on the
TCP/SSH connection staying up long enough to hand off. Don't extrapolate
this to "the production site is unreliable for real users" — a real user
connecting independently over the open internet doesn't go through this
proxy path. **For any remote command expected to run longer than a few
seconds, use `systemd-run` on the server** so the command runs as a
transient unit fully independent of the SSH session — get the exact
host/user/path from the Obsidian doc, then:

```bash
ssh <host-from-obsidian-doc> "sudo systemd-run --unit=portfonia-deploy --working-directory=<path-from-obsidian-doc> -- docker compose up -d --build"
# reconnect any time after, even following a dropped connection, to check on it:
ssh <host-from-obsidian-doc> "systemctl status portfonia-deploy; sudo journalctl -u portfonia-deploy --no-pager"
```

**Watching is the same problem as launching.** After `systemd-run`, drop
the SSH session. Check progress with short reconnects (`systemctl
is-active` / `systemctl show` / `tail` of an on-server log). Do not hold
`ssh '... while systemctl is-active ...'`, a local monitor whose child is
a long-lived SSH, or `run_in_background` on an SSH that stays connected
for the job — those die with the VPN/TUN drop the same way a foreground
`docker compose up` does. A dropped check is not task failure; reconnect
and read the unit and the log. Redirect the job's stdout to a file on the
server when `journalctl` will not carry the full stream (interactive
Python, `docker compose exec`). This applies to every long production
command (deploy, UAT, one-shot `docker compose exec`), not only
`portfonia-deploy`.

Do not trust a `nohup`/`disown`/backgrounded-SSH exit code as proof a long
remote command finished — verify by checking the actual resulting state
(containers running, files present), not just the shell's reported exit
status.

**An explicit, unambiguous request to deploy the currently-merged `main` to
production — in whatever language or phrasing the requester uses — means
execute this procedure** (established 2026-08-06, after the first
successful full-stack deploy). The human workflow ends at PR merge to
`main` (branch → implement → test → PR → review → fix → merge, all local);
production deployment is the one additional step that ships a merged `main`
to the production server:

1. Sanity-check local `main` is clean and matches `origin/main` (don't
   deploy stale/uncommitted state).
2. SSH in (host/user/path from the Obsidian doc), `git pull`.
3. `sudo systemd-run --unit=portfonia-deploy --working-directory=<path> -- docker compose up -d --build`
   — always systemd-run, never a plain foreground/backgrounded SSH command,
   regardless of how small the change looks (a `--build` with no
   dependency changes is fast due to layer caching, but the connection can
   still drop mid-command).
4. Poll for completion, tolerating transient SSH check failures (retry the
   check, don't treat a dropped check-connection as deploy failure) but
   treating an actual `exited (1/2/137/139)` container or a `failed`
   systemd unit as real failure.

   **Use this exact polling script, run locally with `run_in_background`
   (not `Monitor` — this needs exactly one completion notification, not a
   per-line event stream; not a bare foreground `sleep` loop either, the
   harness blocks chained `sleep`s outside `run_in_background`/`Monitor`).
   Do not write a fresh one from scratch** — two hand-rolled attempts have
   already broken on this exact script (both on 2026-08-26, ~13 hours
   apart): first, one that checked `systemctl show -p SubState --value`
   against the literal string `exited`, which a `systemd-run` transient
   unit never actually reaches on success (it goes `running` → `dead`, not
   `exited` — that value applies to oneshot units with `RemainAfterExit`,
   not this unit type) — the loop would have spun forever if not caught and
   killed manually mid-task. Second, a corrected version that named its
   loop variable `status` — the dev machine's default shell is zsh (per
   this environment's own shell setting), where `status` is a builtin
   read-only variable aliased to `$?`; the assignment fails at the
   interpreter level (`read-only variable: status`) and the script exits
   immediately with no useful signal about the deploy itself. Use
   `unit_state`, not `status`, and don't reuse this pitfall on any future
   variant of this script:

   ```bash
   while true; do
     unit_state=$(ssh -o ConnectTimeout=15 -i <key-from-obsidian-doc> \
       <user>@<host> "systemctl is-active portfonia-deploy" 2>/dev/null)
     ssh_exit=$?
     if [ "$ssh_exit" -eq 255 ]; then
       # SSH connection itself failed (the known VPN/TUN drop) — retry,
       # this is not a signal about the unit's state either way.
       sleep 15
       continue
     fi
     if [ "$unit_state" != "active" ] && [ "$unit_state" != "activating" ]; then
       # Unit left the running states — could be "inactive"/"dead" (done,
       # check Result next) or "failed". Either way, stop polling.
       break
     fi
     sleep 15
   done
   ssh -o ConnectTimeout=15 -i <key> <user>@<host> \
     "systemctl show portfonia-deploy -p Result,ExecMainStatus --value"
   # Result=success -> proceed to step 5. Anything else -> real failure,
   # pull the journal (see the systemd-run/journalctl commands above).
   ```

   The `ssh_exit -eq 255` branch is the part that's easy to get wrong: a
   plain `until ! ssh ... ; do sleep; done` treats a dropped SSH connection
   (exit 255) the same as "the remote command ran and said no" — since `!`
   inverts a non-zero exit to true either way, a transient network drop
   would look identical to "the unit finished" and end the loop early on a
   false positive. Distinguishing the two is why this script checks
   `$ssh_exit` before looking at `$unit_state` at all.
5. `curl https://api.portfonia.com/health` — confirm `{"status":"ok",...}`.
6. `./scripts/prune_build_cache_if_needed.sh` — **superseded 2026-09-09
   (issue #396), was unconditional `docker builder prune -f` on every
   deploy.** That original policy traces back to 2026-09-05: no pruning
   had ever been run since the server went live, build cache had
   silently grown to 29GB (28GB reclaimable), pushing `/` to 80% used,
   while the actual running images totaled under 3GB. A production host
   has no local dev workflow to surface this the way Colima's own
   disk-pressure errors do locally, so the fix at the time was "prune
   every deploy, unconditionally" — a reasonable reaction, but never
   re-examined for whether "every deploy" was the right trigger.

   It wasn't. Issue #396's local Colima reproduction confirmed plain
   `docker builder prune -f` (no `-a` needed — this is not the `-af`
   distinction the 2026-09-07 fix below addressed) destroys
   `frontend/Dockerfile`'s `deps`/`builder`-stage cache on every run,
   because those intermediate stages never appear in the final exported
   image and so always read as "unreferenced by any image" to `-f`'s
   dangling-only logic — even immediately after being used to build the
   image that's now running. This turned a free `node_modules` COPY
   cache hit into a real ~100-114s copy on every single deploy, for zero
   disk-safety benefit at normal usage (production sat at 22% used the
   day this was measured).

   The script only prunes when `/` usage is at or above a high-water
   mark (default 75%, `PRUNE_HIGH_WATER_PCT`), and when triggered,
   removes cache oldest-first via increasing `--filter until=<age>`
   cutoffs until usage drops to a low-water mark (default 40%,
   `PRUNE_LOW_WATER_PCT`) or there is nothing left to reclaim — in which
   case it prints a `WARNING` rather than silently declaring success,
   preserving the exact disk-safety guarantee the original every-deploy
   policy existed for. At normal usage the script does nothing, and
   `frontend`/`backend` build-cache hits behave like the 2026-09-05
   baseline again (`node_modules` COPY = `CACHED`, not a real copy).

   **Historical context that stays true regardless of trigger
   condition** (2026-09-07 fix, orthogonal to the above): **without `-a`**
   — plain `prune -f` only removes cache no longer referenced by any
   *image* (as opposed to intermediate build stages, which #396 showed
   are a separate case `-f` does not protect either way) — a layer whose
   content hash didn't change between deploys (e.g. `requirements.txt`
   untouched) stays cached and gets reused by the NEXT deploy's
   `--build`, instead of every deploy reinstalling every dependency from
   scratch regardless of what actually changed. `-a` wiped that cache
   too, which is what originally forced a from-scratch rebuild every
   single deploy (confirmed 2026-09-07: a backend-only code change still
   re-ran the full `pip install`/`bun run build` chain end to end, purely
   because the prior deploy's `-af` had already erased anything
   reusable).

   **Retired 2026-09-09 (issue #399): do not run a manual `docker builder
   prune -af` "reset" at any cache-size threshold.** An earlier version of
   this step said to check `docker system df`'s Build Cache total and run
   `-af` once it exceeded 10GB, written 2026-09-07 before the disk-pressure
   script above existed. That instruction is strictly worse than letting
   the script handle it: `-af` wipes every build-cache entry unconditionally,
   which forces the next deploy back to a fully cold build — recreating the
   exact regression #396 fixed, just recurring every few deploys instead of
   every single one, since build cache (confirmed 2026-09-09: ~6GB after a
   normal deploy, the largest single disk consumer on the host) routinely
   crosses 10GB well before disk usage nears the 75% trigger above. The
   disk-pressure script's oldest-first, age-based pruning is now the only
   sanctioned cache-cleanup mechanism for production deploys — no
   size-based manual check runs alongside it.
7. Report success (what changed) or failure (which step, what the logs
   showed) — don't declare done without step 5 passing.

**Before step 3, check whether the commits being deployed add a new
required `Settings` field** (`app/core/config.py` — no default, not
`| None`). If so, that value must already be in the server's `.env` (or be
added there — a fresh key, never copied from `.env.local`'s dev value)
*before* `docker compose up -d --build` runs, or `migrate`/`backend`/
`celery-worker`/`celery-beat` will all fail Pydantic validation at
container start. `docker-compose.yml`'s `migrate` service (one-shot
`alembic upgrade head`, gated by `depends_on: postgres:
service_healthy`) runs before `backend`/`celery-worker`/`celery-beat`
via `condition: service_completed_successfully` — so a missing required
var fails cleanly (migrate exits non-zero, dependents never start) rather
than partially starting, but it's still a failed deploy. Confirmed this
gate actually encrypts real production rows correctly (issue #31 deploy,
2026-08-09): `docker compose exec backend python -c "..."` reading
`Holding` rows through the live app process, not just `/health`, is the
right depth of check when a migration transforms existing data — a green
`/health` alone doesn't prove the migration ran or that decryption works
against real rows.

**`systemd-run --unit=portfonia-deploy` fails with "Unit ... was already
loaded or has a fragment file" if a previous attempt's unit is still
registered in a `failed` state** (systemd doesn't auto-clean failed
transient units — only successful ones vanish). Hit this 2026-08-09 from a
stale unit left over from the unrelated 2026-08-07 `frontend/public/`
build failure (issue #100/#101, long since fixed). Fix: `sudo systemctl
reset-failed portfonia-deploy` before retrying `systemd-run` with the same
unit name — don't rename the unit to dodge this, the reset is one command
and keeps the naming convention stable for the next session's `systemctl
status portfonia-deploy` check.

**A second, unrelated instance exists in the same cloud tenancy — never
touch it** (stop/resize/reconfigure/reuse) when working on Portfonia infra.
It belongs to a different project and sits in its own isolated network. See
the Obsidian doc to identify it if you need to confirm you're not touching
it.


### Caddy configuration changes

A deployment containing a `Caddyfile` change requires a Caddy reload after
updating the deployed configuration; rebuilding the frontend does not apply
Caddy routing changes. Issue #702 uses this step for the `www.portfonia.com`
301 redirect to `https://portfonia.com`, preserving path and query. The owner
validates Caddy syntax and verifies the redirect after the authorized deploy.

Caddy publishes host ports 80/443 on `CADDY_BIND_IP` (issue #821; unset means
`0.0.0.0`). The production `.env` sets it to the host's primary private address
so another host address can serve 80/443 independently. Changing it requires
recreating only Caddy: `docker compose up -d caddy`.

Changes to a `log` block's `output file` options (issue #905's public-site
access log) take effect only after a Caddy restart, not a reload:
`docker compose restart caddy` (a sub-second interruption of 80/443). After
the restart, request one public page and confirm a record appears with
`docker exec portfonia-caddy tail -n 1 /data/access/portfonia.com.log` and
contains no `remote_ip`, `client_ip`, `headers` or query string.

Caddy is built from `caddy/Dockerfile` (`portfonia-caddy`, `caddy:2.11.9-alpine`
with `mholt/caddy-ratelimit`; issue #986) rather than pulled as a stock image,
so `docker compose up -d --build` builds it alongside the other services.
Production `.env` must define `PROXY_SELF_IP` (the host's public address,
exempt from the `auth.portfonia.com` rate limit) before deploying; recreating
the Caddy container briefly interrupts ports 80 and 443.

### Optional Google sign-in credentials (issue #1000)

`GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are optional. When unset, the
feature is hidden and `/auth/google*` routes return 404. `backend` reads both
from `.env`; `frontend` receives `GOOGLE_CLIENT_ID` only as a runtime
environment variable via `docker-compose.yml` (not a build arg). Changing
either value requires recreating `backend` and `frontend` (`docker compose up
-d --force-recreate backend frontend`), not a rebuild.

### IndexNow submission after public-page changes

Issue #909. After a deploy that changes public pages or their metadata
(anything in the sitemap), notify IndexNow so Bing and other participating
engines re-crawl promptly. Run from a repository checkout, after `/health`
passes:

```bash
python3 scripts/indexnow_submit.py https://portfonia.com/pricing https://portfonia.com/es/pricing
python3 scripts/indexnow_submit.py --all            # sitemap-wide changes, or when unsure
python3 scripts/indexnow_submit.py --all --dry-run  # print the payload only
```

The key is the 32-hex `.txt` file in `frontend/public/` (served at the site
root); the script refuses URLs outside `https://portfonia.com` (exit 2) and
exits 1 unless IndexNow answers 200/202. Deploys that touch no public page
skip this step.

### Env-only sync to production (no code change involved)

**An explicit request to push `.env` changes (secret rotation, config value
change) to the server without an accompanying code change is a separate,
smaller procedure from the code-deploy flow above** — established
2026-08-06, first used to roll out a rotated Resend key:

1. **Before overwriting**, diff key *names* (never values) between the
   server's current `.env` and local `.env.production` — `ssh ... "grep -oE
   '^[A-Z_]+=' .env"` vs `grep -oE '^[A-Z_]+=' .env.production`, both piped
   to `sort -u` and `comm`'d. A var that only ever exists on the server side
   (generated directly during a prior deploy and never echoed back to local
   — e.g. `ADMIN_API_TOKEN`, generated on-server 2026-08-23 for B2) will be
   **silently dropped** by a blind `scp` overwrite, since `scp` replaces the
   whole file rather than merging. If the diff finds one, recover the live
   value from a still-running container's process env
   (`docker compose exec -T <service> printenv <VAR>`) **before** the deploy
   step recreates that container, and append it back to the server `.env`
   before proceeding — don't rely on remembering to check afterward (caught
   2026-08-24 during the B4+B5 deploy: `ADMIN_API_TOKEN` would have been
   lost this way had the diff not been run first).
2. `scp` the local `.env.production` to the server's `.env` (path from the
   Obsidian doc) — `git pull` is irrelevant here, `.env` never travels
   through Git.
3. **`docker compose restart <service>` does NOT reload `env_file` values**
   — Compose only re-reads `env_file` when a container is *recreated*, not
   on a plain restart of an existing one. Recreate explicitly:
   `docker compose up -d --force-recreate <services>` — target only the
   services that actually declare `env_file: .env` in `docker-compose.yml`
   (currently `backend`, `celery-worker`, `celery-beat`; `frontend`/`caddy`
   don't and shouldn't be touched for an env-only change — minimal blast
   radius).
4. If the code-deploy procedure above (`docker compose up -d --build`) is
   running concurrently on the server, wait for it to finish before doing
   this — both operate on the same `docker compose` project and can race
   (`--force-recreate` on the same containers a build is replacing).
5. Verify: `curl https://api.portfonia.com/health`, then a real functional
   check of whatever changed (e.g. for an email-provider key rotation, exec
   into the `backend` container and send a real test message through the
   actual send path — don't just trust a 0 exit code from a function that
   swallows its own exceptions and logs to a stream `docker compose exec`
   won't show you; print the provider's raw HTTP response instead).




## Subscription launch activation (issue #596)

Deploy #595, #596, #597 and #599 together. After deploying, ensure the
Celery worker and Beat containers run the new code. Before the next scheduled
batch (Mon/Wed/Fri 17:00 ET; Weekly Saturday 19:00 ET), run inside the deployed
backend environment:

```sh
python -m app.scripts.activate_existing_subscriptions
python -m app.scripts.activate_existing_subscriptions --apply
```

The first command is a dry run; inspect each email, outcome, plan and amount
before applying. `--apply` commits one user at a time, charges only eligible
inactive accounts and sends no launch notification. A second apply does not
charge again. Investigate any insufficient outcome before the scheduled batch.
Until activation completes, legacy inactive subscriptions receive no scheduled
reports under the new dispatch gate.

Both production dry run and `--apply` require the product owner's explicit
current authorization as separate data operations. PR creation, merge and
deployment approval do not authorize these commands. Never run them against
a non-test database during implementation or tests.
