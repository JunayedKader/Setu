# Performance results

SPEC §4 target: **p95 under 300 ms for product list and product detail pages, at 50 concurrent users** (k6).
SPEC sets the target on the k3s staging environment. Until that exists (Phase 14), it's measured on the Compose
stack. Each run below says where it ran, on what, and how.

## How to run

```bash
make seed        # demo catalog (48 products); safe to re-run
make perf-up     # the stack with DEBUG off, no --reload, 4 Gunicorn workers (docker-compose.perf.yml)
make load-smoke  # 1 user, 30 s: every check must pass, no failed requests
make load        # 50 users, about 4.5 min; exits non-zero if a threshold fails
make up          # back to the normal dev stack
```

The scripts are in `tests/load/`:
- `smoke.js` runs 1 user for 30 s. It calls `/healthz`, `/readyz`, a list page, a product page and the cart, and
  checks the CSP and request-ID headers too.
- `load.js` ramps up to 50 users over 1 min, holds 50 for 3 min, then ramps down over 30 s. Each user loads a list
  page (one of 11 searches, filters and sorts), then 1 to 3 product pages, and waits 0.5 to 1.5 s between pages.
  Every request is read-only. Thresholds: p95 under 300 ms for list pages, and separately for detail pages; under
  1% failed requests.

k6 runs in a container (`grafana/k6:2.4.0`) on the Compose network and sends requests to nginx. So every request
goes through the full path: nginx, Gunicorn, Django (all middleware, including the access log and the metrics),
Postgres and Redis.

## Run 1: Compose on the dev laptop (2026-12-01, Phase 11)

| | |
|---|---|
| Where | Docker Compose, `make perf-up` (DEBUG off, no `--reload`, 4 sync Gunicorn workers) |
| Machine | AMD Ryzen 7 7700 (8 cores / 16 threads), WSL2 with 16 CPUs and 7.3 GiB RAM for Docker, Docker 29.9.2 |
| Commit | branch `feat/phase-11-hardening` (Phase 11) |
| Data | seed catalog: 48 products, 6 categories; 12 orders in the database |
| Tracing | off (no OTLP endpoint) |

**Smoke:** 28 iterations, 143 requests, 0 failed, every check passed. p95 15 ms. The max was 809 ms: the first
request after the stack started, while connections and caches were still cold.

**Load:**

| Requests | Page | avg | median | p90 | **p95** | p99 | max |
|---|---|---|---|---|---|---|---|
| 11,193 total, 42/s | list | 12.0 ms | 11.9 ms | 14.1 ms | **15.2 ms** | 20.8 ms | 79.9 ms |
| | detail | 5.5 ms | 5.4 ms | 6.3 ms | **6.8 ms** | 8.2 ms | 80.1 ms |
| | all | 7.7 ms | 5.9 ms | 12.8 ms | 13.7 ms | 16.3 ms | 80.1 ms |

- Failed requests: 0 of 11,193. Checks: 100%. k6 exit code 0, so every threshold passed.
- **Target met by a wide margin:** p95 is 15 ms for list pages and 7 ms for product pages, against 300 ms.
- List pages cost about twice as much as product pages: full-text search, filters and the price sort each run
  one query over every product and variant.

### Read with care

- **One machine runs everything.** k6, nginx, Django, Postgres and Redis share the same 16 CPUs, and there's no
  network in between. Real numbers will be higher: on k3s (Phase 14), behind a real gateway, with pod CPU limits.
- **The data is small.** 48 products fit in Postgres' memory many times over. With thousands of products, the
  list page's search and sort would cost more. The search uses a GIN index (decision log); the sort has none yet.
- **50 users with think time is a modest load:** about 42 requests a second. The test checks the SPEC target, not
  where the system breaks. A stress test (more users until p95 passes 300 ms) belongs with the HPA work in Phase 16.
- No caching is involved. Every page is rendered per request (no page cache, no CDN), so these numbers are the
  application's own speed.

## Re-runs

From Phase 11 on, re-run `make load-smoke` after changes to the catalog pages, and `make load` in Phase 14 (on
k3s staging, the environment SPEC names) and Phase 16 (with the HPA). Add each run here as a new section, with the
same table.
