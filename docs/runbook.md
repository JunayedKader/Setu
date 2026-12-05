# Runbook

How to deploy, roll back, back up and restore Setu, and where to look when something is wrong.

**Current environment: Docker Compose** (dev, laptop or VM). Kubernetes sections arrive with Phase 14 (Helm,
expand → deploy → contract migrations) and Phase 15 (Argo CD). Commands run from the repo root in WSL.

---

## Deploy

```bash
git switch main && git pull           # the commit to run
make up                               # rebuilds the image, starts everything, waits until healthy
make migrate                          # apply new migrations
curl -s localhost/readyz              # {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}
make load-smoke                       # 30 s smoke test: must end with every check passed
```

- `make up` recreates only the containers whose image or config changed. On SIGTERM, web finishes its running
  requests (up to 30 s) and the worker finishes its running tasks before stopping (see Graceful shutdown below).
- In Compose, web runs as one container, so a recreate has a few seconds with no web process, and nginx answers 502
  meanwhile. Zero-downtime rolling deploys need several replicas behind a gateway (Phase 14).
- If nginx's config changed (`deploy/docker/nginx/default.conf`), recreate it:
  `docker compose up -d --force-recreate nginx`. A plain restart keeps the old file: it's a single-file bind
  mount, and editors and rsync replace the file instead of rewriting it.

## Roll back

```bash
git log --oneline -10                 # find the last good commit
git switch --detach <good-sha>
make up
curl -s localhost/readyz
```

**Migrations decide whether a rollback is safe.**
- If the bad release added no migrations, the old code runs on the current schema. Done.
- If it added only *expanding* migrations (new nullable columns, new tables), the old code ignores them. Keep
  them. Rolling them back would only lose data.
- If it removed or renamed something the old code uses, roll the schema back first, then the code. Run
  `docker compose run --rm web python manage.py migrate <app> <previous_migration>` while the new code is still
  checked out, then switch commits. If that migration can't be reversed, restore the backup taken before the
  deploy (below).

The CLAUDE.md rule (expand → backfill → contract, never edit an applied migration) exists so that rollback stays
the first case. Take a backup before any deploy with migrations: `make backup`.

---

## Production images (Phase 12)

Every merge to `main` pushes one image: `ghcr.io/junayedkader/setu:<full git SHA>`. There is no `latest`, and a tag
is never overwritten (CI refuses), so a tag always means the same bytes. Compose still builds its own `dev`
image; the pushed image is what Kubernetes runs from Phase 14.

```bash
# Which code is in an image? The tag is the commit.
git show --stat <sha>

# Everything recorded about a pushed image: digest, platforms, SBOM and provenance attestations
docker buildx imagetools inspect ghcr.io/junayedkader/setu:<sha>
docker buildx imagetools inspect ghcr.io/junayedkader/setu:<sha> --format '{{ json .SBOM }}' | head -c 600

# The same build and the same Trivy gate as CI, locally
make image                           # → setu:prod-local
make scan                            # HIGH/CRITICAL report, then fail on a fixable CRITICAL
```

- **Rolling back** to an earlier release means running an earlier SHA tag. Nothing has to be rebuilt.
- **CI's `image` job fails on Trivy:** a CRITICAL vulnerability with a fix. Usually the fix is a newer base image
  (wait for or merge Dependabot's digest bump) or a newer package (`uv lock --upgrade-package <name>`). If it really
  can't be fixed yet, add its ID to `.trivyignore` with a reason and an expiry date, in a PR.
- **CI's `publish` job fails with "already exists":** that SHA was pushed before (for example, a re-run of an old
  workflow). By design. Make a new commit.
- **Running the image by hand:** it runs as UID 10001 with prod settings and expects a read-only root filesystem
  with a writable `/tmp` (Gunicorn's Prometheus files):
  `docker run --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --env-file <file> <image>`.
  Without `/tmp` it stops at start with `Read-only file system: '/tmp/setu-prometheus'`. Prod settings refuse to
  start if a required variable is missing (`KeyError` / `ImproperlyConfigured` naming it).

---

## The k3s cluster (Phase 13)

One Ubuntu server on AWS EC2 (us-east-1, t3.medium, security group `setu-k3s-sg`: 22 and 6443 from the owner's IP)
runs a single-node k3s cluster. Ansible (`deploy/ansible/`) builds it; everything below runs in WSL from the WSL
copy of the repo (`~/setu`; Ansible ignores `ansible.cfg` under `/mnt/d`).

```bash
export SETU_NODE_IP=<public IPv4 from the EC2 console>
make cluster                          # build a fresh server, or repair drift on an existing one
make cluster-check                    # re-run; fails unless the run changed nothing
export KUBECONFIG=~/.kube/setu-k3s.yaml
kubectl get nodes; kubectl get pods -A
```

- **New server:** launch Ubuntu Server LTS (24.04 and 26.04 both tested), t3.medium, key pair `setu-ec2`, security
  group `setu-k3s-sg`, 30 GiB gp3, credit specification **Standard**; then the commands above. About 2.5 minutes.
  The first connection trusts the new SSH fingerprint (`accept-new`); a *changed* fingerprint is refused.
- **After a stop/start** the public IP is new: set `SETU_NODE_IP` and run `make cluster`. It rewrites `tls-san`
  (k3s restarts with a new certificate) and the kubeconfig; nothing else changes.
- **SSH hangs / kubectl times out:** the home IP probably changed. Security group → edit inbound rules → **My IP**
  on both rules.
- **`Host key verification failed`:** the server's fingerprint differs from `~/.ssh/known_hosts`. Expected after
  terminating an instance and getting the same IP for a new one: `ssh-keygen -R <ip>`, then retry. Unexpected
  otherwise: stop and find out why.
- **Upgrade k3s:** change `k3s_version` in `deploy/ansible/roles/k3s/defaults/main.yml` (one minor version at a
  time), `make cluster`. Keep kubectl within one minor version.
- **Someone changed the server by hand:** `ansible-playbook site.yml --check --diff` (in `deploy/ansible`) shows the
  difference without touching anything; `make cluster` puts the repo's version back.
- **Access:** `~/.kube/setu-k3s.yaml` is the cluster-admin credential (mode 0600). Never commit or share it.
  On the server: `sudo k3s kubectl …`.
- **Cost:** stop the instance when not in use (the disk still costs ~$3/month); terminate it when done, and check
  EC2 → Volumes is empty. A monthly AWS budget alert is set.

---

## Backups

- **What:** the whole Postgres database, every day (`backup` service, `deploy/docker/backup/backup.sh`).
- **Where:** `./backups/` on the host, gitignored and kept out of images. Each backup is a `setu-<UTC time>.dump`
  (pg_dump custom format) and a `.counts` file with every table's row count, taken from the same snapshot.
- **How long:** 7 days (`BACKUP_KEEP_DAYS`). At start, the service takes a backup if the newest one is over a day
  old, then one every 24 h.
- **Check it ran:** `ls -l backups/` and `docker compose logs backup` (one JSON line per backup).
- **Not backed up:** product photos in SeaweedFS (only Postgres is in SPEC §4); Redis (cache, rate-limit counters
  and the Celery queue, all rebuildable or short-lived). See PLAN.md Open issues.
- Copy `./backups/` somewhere else if the laptop is the only copy. A backup on the same disk doesn't survive the
  disk.

```bash
make backup                           # one backup now (before a risky change)
make restore-test                     # prove the newest backup restores (see below)
```

## Restore

### Test a restore (safe, any time)

```bash
make restore-test                     # newest backup
make restore-test FILE=backups/setu-20261201T175906Z.dump
```

This restores the backup into a scratch database (`setu_restore_test`) and compares every table's row count with
the counts recorded at backup time. Then it drops the scratch database. The live database isn't touched. Expected
output: `restore test OK: 26 tables, 524 rows, every count matches`. Any difference, or any `pg_restore` error,
fails the run (exit code 1) and prints the difference.

SPEC §4 asks for the restore to be re-tested in every phase from Phase 11 on. Run `make restore-test` before
calling a phase done.

### Restore over the live database (destructive)

Use this when data is lost or damaged. Everything written after the backup is lost: orders, payments, stock
changes.

```bash
make backup                           # first, keep a copy of the current state, even if damaged
make restore FILE=backups/setu-<time>.dump CONFIRM=yes
```

`make restore`:
1. stops web, worker and beat (nothing writes during the restore);
2. runs `pg_restore --clean --if-exists --single-transaction`. Every object is dropped and recreated in one
   transaction, so a failure leaves the database as it was;
3. runs `migrate`, in case the backup predates the current code's migrations;
4. starts web, worker and beat again.

Then check it:
```bash
curl -s localhost/readyz
docker compose exec -T postgres psql -U setu -d setu -c "SELECT max(number), count(*) FROM orders_order"
```

**After a restore, also check:**
- **Online payments:** an order paid at the provider after the backup now looks unpaid. PAY-7 reconciliation
  (every 10 min) asks the provider about pending payments and fixes them. Look in the provider's panel too.
- **Order numbers:** the order number sequence is restored with the data, so new orders continue from the backup's
  last number. Numbers issued after the backup will be issued again. Tell support, because customers may hold
  emails with those numbers.
- **Photos:** photos uploaded after the backup are still in SeaweedFS, but no row points to them (harmless). Photos
  deleted after the backup now have a row but no file (broken images; re-upload them).

Tested 2026-12-01 (Phase 11): `make restore-test` passed. The restore command ran into a separate database twice
(clean + single transaction). Order count, latest order number, migrations and the order-number sequence matched
the live database. A backup with a wrong `.counts` file was caught (exit 1).

---

## Where to look

### Logs
Every line is JSON (set `LOG_FORMAT=text` in `.env` for plain lines).

```bash
docker compose logs -f web worker     # app
docker compose logs -f nginx          # access log, JSON, same request_id as Django
docker compose logs web | grep <request_id>
docker compose logs web worker | grep '"level": "ERROR"'
```

- Every response has an `X-Request-ID` header. nginx makes the ID, Django logs it, and any Celery task the request
  queued logs it too. One `grep` shows the whole story.
- `setu.request` lines show method, path, status, duration and user ID. Probe paths (`/healthz`, `/readyz`,
  `/metrics`) aren't logged.
- Celery task lines carry `task_id` and `task_name`. Task arguments are never logged: email tasks carry reset
  links.

### Metrics
`/metrics` (Prometheus format) answers only inside the network. nginx returns 404 for it.

```bash
docker compose exec -T web python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/metrics').read().decode())" \
  | grep -E '^(setu_|django_http_responses_total_by_status_total)'
```

- `setu_orders_created_total{payment_method}`: orders placed, ever.
- `setu_payment_failures_total{provider}`: payment attempts the provider reported failed, ever.
- `setu_celery_queue_depth{queue}`: tasks waiting. Growing without falling means the worker is down or too slow.
- `django_http_*`: request counts, latency histograms and responses by status (django-prometheus), summed over
  every Gunicorn worker.

Grafana dashboards and alerts on these come in Phase 16.

### Traces
Off by default. To follow one request through Django, SQL, Redis and the Celery task it queued:

```bash
docker compose --profile tracing up -d jaeger
echo "OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318" >> .env     # or edit the existing line
make up
# use the shop, then open http://localhost:16686 → service setu-web
```

Log lines written inside a traced request carry `trace_id`. Search for it in Jaeger. To turn tracing off again,
empty the variable and run `make up`.

### Health
- `curl -s localhost/healthz`: liveness, the process is up (no dependency checks).
- `curl -s localhost/readyz`: readiness, database and Redis reachable (503 with which one failed).
- `docker compose ps`: every service should be `healthy`, or `Up` for beat and backup, which have no healthcheck.

---

## Graceful shutdown (what to expect on `docker compose stop`)

| Service | On SIGTERM | Grace period |
|---|---|---|
| web | Gunicorn stops accepting connections, lets running requests finish (≤ 30 s, `GUNICORN_GRACEFUL_TIMEOUT`), exits 0 | 35 s |
| worker | Celery warm shutdown: takes no new tasks, finishes running ones, exits 0. A task killed anyway stays in Redis (`acks_late`) and runs again | 60 s |
| beat | stops at once; its jobs (every 60 s and 10 min) run again from the next start, and each is idempotent | 10 s |
| backup | stops at once (the wait between backups is interrupted) | 10 s |

Tested 2026-12-01 (Phase 11):
- web: a request whose body was still arriving when SIGTERM came got its full response (400 for the deliberately
  bad body), and web exited 0 about 5 s later.
- worker: an email task stuck on a frozen SMTP server finished (timed out and was scheduled for retry) before
  the worker exited 0. The retry was delivered after the restart.

---

## Rate limits (why a customer sees "Too many attempts")

| What | Limit | Reset |
|---|---|---|
| Login (ACC-6) | 5 failed per account per 15 min; 5 attempts per IP per minute | success or password reset clears the account counter |
| Placing an order, payment "Try again" | 5 per session/account per 10 min; 30 per IP per 10 min | window ends |
| Password-reset email | 3 per email per hour; 10 per IP per hour | window ends |
| Resend verification | 3 per account per hour; 10 per IP per hour | window ends |
| Payment webhooks / IPN | 120 per provider per IP per minute (429, no row written) | window ends; PAY-7 reconciliation catches a refused real IPN |

Counters live in Redis (`rl:*` keys, hashed). To lift a limit for one customer by hand, find the key in Redis
(`redis-cli --scan --pattern ':1:rl:*'`) and delete it. That needs the key's hash, so clearing them all is often
simpler in dev: `docker compose exec redis sh -c "redis-cli --scan --pattern ':1:rl:*' | xargs -r redis-cli del"`.
