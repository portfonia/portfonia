# seo_monitor

Weekly read-only search and AI-discovery monitor for portfonia.com
(issue #905). Mechanism, rules and setup: `docs/mechanisms/seo-monitor.md`.

```bash
cd tools/seo_monitor
uv sync --frozen
uv run python -m seo_monitor doctor --config ~/.config/portfonia-seo/config.json
uv run python -m seo_monitor run --no-publish --config ~/.config/portfonia-seo/config.json
```

`run` exits 0 (COMPLETE), 1 (PARTIAL) or 2 (FAILED). `--no-publish` writes the
run files only (no Obsidian entry, no email).

Quality gate (inside this directory):

```bash
uv run ruff format --check . && uv run ruff check . && uv run mypy seo_monitor tests && uv run pytest -q
```

Scheduling: `deploy/portfonia-seo.service` and `deploy/portfonia-seo.timer`
are systemd user units (Mondays 09:20 America/New_York, `Persistent=true`):

```bash
cp deploy/portfonia-seo.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now portfonia-seo.timer
```
