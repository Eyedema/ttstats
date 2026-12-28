---
paths:
  - "package.json"
  - "tailwind.config.js"
  - "scripts/**"
  - "docker/**"
  - "compose*.yml"
  - ".github/workflows/**"
  - "ttstats/ttstats/settings/**"
  - "ttstats/ttstats/client_ip.py"
  - "ttstats/pingpong/tests/test_client_ip.py"
  - "requirements.txt"
  - ".env*"
---

# Build, vendoring and deployment

## Frontend build

- Tailwind v3 is **compiled**. Source `pingpong/assets/app.css` (outside
  `static/` so collectstatic never copies raw `@tailwind`), output
  `static/pingpong/css/app.css` (gitignored). Config: `tailwind.config.js`.
- **A class Tailwind cannot see is silently dropped.** `content` globs cover all
  templates, `pingpong/*.py` (forms.py builds class strings) and
  `templatetags/*.py` (the icon sizes). Moving class names into a new Python
  module means adding it to the globs *and* to `PYTHON` in
  `scripts/check_css_coverage.py`. `test_css_sources.py`.
- Tests don't need the built CSS; the browser does (`npm run build:css`).
- Docker: the `node:20-alpine AS assets` stage builds the CSS, and its
  `COPY --from=assets` must stay **after** `COPY ttstats/ .`. `compose.dev.yml`
  bind-mounts `./ttstats`, hence the separate `assets` watcher service.
- **Static storage is `STORAGES`**, not `STATICFILES_STORAGE`. `prod.py` and
  `e2e.py` (the Playwright server: dev plus prod's static pipeline, hashed
  URLs forced under DEBUG) use WhiteNoise's manifest storage; dev and tests don't.
- **`brotli` in `requirements.txt` is what makes WhiteNoise write `.br`**
  beside each `.gz` at `collectstatic`; without it static silently falls back
  to gzip. Check: `curl -sI -H 'Accept-Encoding: br' .../static/<hashed>.css`
  shows `content-encoding: br`.

## Vendored JavaScript

- htmx, Alpine, Chart.js and Tom Select are served from `self`. `npm run vendor`
  copies builds into `static/pingpong/js/vendor/` and `css/vendor/` (gitignored).
  Versions are pinned in `package-lock.json`.
- **No source maps are vendored; the `sourceMappingURL` comment is stripped
  instead.** Manifest storage hard-fails `collectstatic` on a missing map
  target, and `entrypoint.sh` runs it under `set -e`, so a kept comment
  without its map breaks the deploy. Sentry is server-side only and uploads
  no maps. The script also deletes stale `.map` files from the vendor dirs.

## Environments

- **Dev:** `DEBUG=True`, SQLite, console email, `ttstats.settings.dev`.
- **`DATABASE_URL` opts dev into the Supabase clone of prod** (session pooler,
  port 5432; the 6543 transaction pooler breaks Django). Tests are unaffected:
  `settings/test.py` overrides `DATABASES` after `from .dev import *`.
- **Prod:** `DEBUG=False`, PostgreSQL, Mailgun, HTTPS, WhiteNoise,
  `ttstats.settings.prod`. Production is the `db` service in `compose.prod.yml`;
  Supabase is only a dev clone.
- Optional `.env.prod` vars (see `.env.prod.example`): `VAPID_*` for push,
  `SENTRY_*` for Sentry. Unset, both are no-ops. `DB_CONN_MAX_AGE` (default 60,
  `0` = close per request) sets persistent connections, with `CONN_HEALTH_CHECKS`.
- **Gunicorn runs gthread workers** (`entrypoint.sh`, KAN-168):
  `GUNICORN_WORKERS` (3) x `GUNICORN_THREADS` (8), `--timeout 60` (must stay
  above `LIVE_LONGPOLL_WAIT` + 5). Connections are per thread: at most 24
  persistent ones against Postgres's default `max_connections` of 100 (the
  `db` service is ours alone), so `CONN_MAX_AGE` stays 60. Raising
  workers x threads means revisiting it in the same change.
- **`--worker-connections` defaults to the thread count**
  (`GUNICORN_WORKER_CONNECTIONS`): gthread's default 1000 queues connections
  behind busy threads; equal, a saturated worker stops accepting and another
  takes the connection. Cost: no keep-alive (the boot warning "No keepalived
  connections" is expected). **gunicorn is pinned** (`==25.0.1`): that
  accept/keep-alive behaviour was read from its source; re-read on upgrade.
- **Rate limits key on `ttstats.client_ip.client_ip`** (`RATELIMIT_IP_META_KEY`
  in prod.py): the right-most `X-Forwarded-For` hop, which Pangolin's Traefik
  appends, else `REMOTE_ADDR`. gunicorn's `REMOTE_ADDR` is always the proxy
  (`--forwarded-allow-ips` covers only the scheme), so `key="ip"` was one
  bucket for the whole site. Assumes one proxy of ours; a CDN in front means
  skipping its hop too. Dev/test have no proxy and keep `REMOTE_ADDR`.
- **Never a bare `dcp up -d web` on the VPS**: `compose.prod.yml` defaults
  `WEB_IMAGE` to the stale `:latest` (the deploy job sets it to the SHA), so a
  restart for an env change silently swaps in old code. Pin the running image:
  `docs/runbooks/disaster-recovery.md` "Restarting web".
- **Never ASGI while tenancy is a `threading.local`**: sync code from two
  requests can share an executor thread there. Path out:
  `docs/decisions/kan-148-shared-scoring.md`.
- The e2e server (`scripts/e2e_server.sh`) stays on `runserver`, not gthread:
  under gthread its one SQLite file serialized writes (lock errors, then ~300 ms
  busy waits that opened CSRF-cookie races in the specs). gthread is covered by
  pytest (`test_live_longpoll.py`, `test_middleware.py`), the held long-poll by
  the two-phone e2e on runserver's unbounded threads.
- **CI/CD** (`.github/workflows/main.yml`): tests with coverage on push/PR; SSH
  deploy on master via `deploy/deploy.sh` (health, smoke test, rollback:
  `ops.md`). `.py` changes gate tests, frontend extensions gate the asset
  build. `npm run test:js` (`node --test tests/js/*.test.mjs`, no deps) runs
  in the test job whenever either changed. The e2e job is gated on
  `e2e_needed` (frontend, or `.py` outside `tests/`/`conftest.py`) and split
  into 4 `--shard` runners, each with its own server and SQLite file, since
  the suite is `workers: 1` within a runner.
- Tenancy cutover runbook: `docs/tenancy-rollout.md`.
