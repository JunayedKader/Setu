# Changelog

All notable changes to Setu are recorded here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). One section per PLAN.md phase.

## [Unreleased]

### Phase 16 — Observability + autoscaling

#### Added
- **Second k3s node for monitoring** (optional, `SETU_NODE2_IP`): Ansible roles `k3s_agent` (joins the server; label
  `setu.io/role=monitoring`, taint `setu.io/dedicated=monitoring:NoSchedule`) and `cluster_network` (firewall rules
  between the nodes, only from their private IPs). Not run on real servers yet.
- **"order placed" log line** with the order number and payment method, written after commit and carrying the request
  and trace IDs. No customer data.
- **ServiceMonitor for the web pods** (chart value `monitoring.enabled`, off by default): Prometheus visits every pod's
  `/metrics` each 30 s. Prometheus and Grafana themselves are installed from `setu-gitops`.
- **Task metrics** (same switch): a small pod counts the background tasks that succeed, fail and retry, and how long
  they take (`config/observability/task_metrics.py`). Our own instead of the celery-exporter image, which has critical
  vulnerabilities and no newer version. The dashboard "Setu shop" is in `setu-gitops`.
- `make grafana-ui`, `make prometheus-ui` (SSH tunnels), `make grafana-password`, `make seal-grafana`.
- Runbook: CPU credits (how to recognise, fix and avoid the 2026-12-25 outage), the two-node cluster, and why an
  instance must never be stopped in this AWS account.

#### Changed
- **Web pods accept their own IP as `Host`**, so Prometheus can scrape `/metrics` on each pod (it can't set `Host`).
- **Latency histogram** has a bucket at 0.3 s, SPEC §4's p95 target, and none above 30 s.
- `make cluster-check` requires *every* server's recap line to be clean; with two servers one clean line used to be
  enough.
- `k3s_version` and the pod/service networks moved to `inventory/group_vars/all.yml`, shared by both nodes.

#### Fixed
- **Helm chart:** web, worker and beat rendered two `env:` blocks per container, so the first (`OTEL_SERVICE_NAME`) was
  dropped silently.
- Comment in `argocd-root.yaml`: deleting a file from `apps/` doesn't delete what the app installed.
- **Argo CD on a new server** ran out of memory while installing monitoring: it now renders one chart at a time, and the
  controller and repo server have higher limits.
- Health checks no longer create traces. Each database and Redis call they made became a trace of its own.

#### Security
- **Secret links are hidden in logs and traces** (`config/observability/redact.py`): the token in email confirmation,
  password-reset and guest order links is written as `***`. Outgoing calls are traced without their query string, which
  can hold the payment provider's password. Found while testing Tempo locally, before any log or trace was collected.

### Phase 15 — GitOps (Argo CD) + secrets

#### Added
- **GitOps repo** [setu-gitops](https://github.com/JunayedKader/setu-gitops) (public): one Argo CD `Application` per
  file in `apps/` (app-of-apps), cluster settings in `platform/`, each environment's Sealed Secrets in `envs/<env>/`.
- **Argo CD** (chart 10.20.14, v3.6.7), slim (no Dex, notifications or ApplicationSet), installed by `make argocd`
  together with the root Application (`deploy/k8s/platform/argocd-root.yaml`); `make argocd-ui` (UI through an SSH
  tunnel only) and `make argocd-password`. Health rules for Applications (waves between apps) and for disks that wait
  for their first pod.
- **Argo CD installs the platform from Git:** Sealed Secrets 0.41.2 (chart 2.22.0, key renewal off), cert-manager
  v1.22.0, the CloudNativePG operator, the `staging`/`prod` namespaces, and per environment `setu-data-<env>` +
  `setu-<env>` (multi-source: the chart from this repo at a commit SHA, the sealed secrets from `setu-gitops`).
- **cert-manager with a local CA:** self-signed root "Setu Local CA" → CA issuer → the gateway's certificate
  (exact hostnames, 90 days, renewed 30 days early).
- **Sealed Secrets tooling:** `make sealing-cert`, `make seal ENV=` (seals the chart's own Secret templates offline),
  `make sealing-key-backup` / `sealing-key-restore`.
- **Smoke test** (`templates/smoke-test.yaml`): an Argo CD PostSync hook (and Helm post-install/upgrade hook) that
  checks `/readyz`, `/`, the `/media/` route to SeaweedFS, a refused upload and the HTTPS redirect through the
  gateway after every deploy.
- **CI job `gitops`:** after `publish` on `main`, commits the new chart + image SHA for staging to `setu-gitops`
  with a deploy key (write access to that repo only); never moves staging backwards.
- **Promotion by PR** (`setu-gitops/.github/workflows/promote.yml`): copies staging's SHA into prod's apps and opens a
  PR; refuses a version whose chart and image differ.
- `docs/learn/phase-15-gitops-secrets.md`; runbook section "GitOps (Argo CD)".

#### Changed
- **Charts:** `secrets.create` (app) and `seaweedfs.s3.createSecret` (data) let the Secrets come from SealedSecrets;
  the schema checks secret values only when the chart makes the Secret. Argo CD sync waves: the migrate Job is a Sync
  hook in wave 1, web/worker/beat are wave 2; the backups disk is never pruned or deleted by Argo CD.
- **Ansible role `gateway`:** no longer makes a certificate (cert-manager does); it removes the Phase 14 openssl
  certificate and points the HTTPS listener at Secret `setu-gateway-cert`.
- **SSH key** for `make cluster` and the remote targets comes from `SETU_SSH_KEY` (no fixed key name in
  `ansible.cfg`).
- **Prod is slim** on the single t3.medium: 1 web replica, worker concurrency 1 (set in `setu-gitops`).
- CI `helm` job also renders both charts the Argo CD way (no Secrets, no secrets file).

#### Security
- No plaintext secret in either repo: Sealed Secrets bound to name + namespace (a copied or tampered one is refused).
- Staging's S3 keys rotated after one was printed in a local session's output (never committed).
- Django 5.2.20 (seven security fixes). `pip-audit` ignores one Pillow finding, CVE-2026-137940: no fixed release yet,
  and Setu never uses the affected `ImageMath` module.

### Phase 14 — Helm chart + deploy to k3s

#### Added
- **Ansible role `gateway`:** opens 80/443 in ufw, makes a self-signed certificate for `*.sslip.io` (once), and
  configures k3s's bundled Traefik through a `HelmChartConfig`: Gateway API provider on, one shared Gateway
  (`kube-system/traefik-gateway`, HTTP and HTTPS listeners open to routes from any namespace), HTTP → HTTPS
  redirect at the entry point, `externalTrafficPolicy: Local` (keeps the visitor's IP), JSON access logs.
- **Ansible role `cluster_tools`:** pinned Helm v4.3.2 and kubectl v1.37.3 (checksum-verified) and a kubeconfig for
  the `ubuntu` user, so cluster commands run on the server (the laptop's link to us-east-1 is too slow for kubectl's
  and Helm's schema downloads).
- **Make targets** (run on the server over one shared SSH connection): `deploy-sync` (rsync `deploy/` to the
  server), `platform` (namespaces `staging`/`prod` + the CloudNativePG operator, chart 0.29.2), `data ENV=`,
  `app ENV=`, `backup-k8s`, `restore-test-k8s`, `load-k8s SCRIPT=` (k6 as a Job inside the cluster,
  `deploy/k8s/load/k6-job.yaml`).
- **Chart `deploy/helm/setu-data`:** PostgreSQL 16.16 as a CloudNativePG `Cluster` (the operator makes the app's
  password Secret), Redis 7.4 as a StatefulSet (`noeviction`, 96 MB cap), SeaweedFS `weed server` as a StatefulSet
  with the app's S3 identity and anonymous read-only access, a hook Job that creates the media bucket, a daily
  backup CronJob (the Phase 11 `backup.sh`, 02:00 Asia/Dhaka, 7 days kept on PVC `setu-backups`, which `helm
  uninstall` keeps) and a weekly restore test that restores the newest backup into a throwaway Postgres sidecar and
  compares every table's row count.
- **Chart `deploy/helm/setu`:** web (2 replicas, rolling update with `maxUnavailable: 0`), worker (concurrency 2),
  beat (exactly one, `Recreate`), the migrate Job as a pre-install/pre-upgrade hook (ConfigMap and Secret are hooks
  too, created first), startup/readiness/liveness probes, non-root read-only pods with a writable `/tmp`, and an
  HTTPRoute (`/media/` GET → the bucket, everything else → web). `values.schema.json` refuses a missing host, a
  short secret key or an image tag that isn't a commit SHA.
- `deploy/k8s/namespaces.yaml`, `deploy/k8s/platform/cloudnative-pg-values.yaml`,
  `deploy/helm/secrets/staging.example.yaml` (the real per-environment secrets files are gitignored until Sealed
  Secrets in Phase 15).
- **CI `helm` job:** lints and renders both charts, and checks that the schema refuses a moving image tag.
- Runbook section "Kubernetes (k3s)" with the expand → deploy → contract migration rule; learning notes in
  `docs/learn/phase-14-helm-k8s.md`.
- Zero-downtime rolling upgrades: `preStop` sleep (5 s) on web. Measured with the new `tests/load/rollout.js`
  during `helm upgrade`: 36 of 12,899 requests failed without it, 0 of 15,765 with it. SPEC p95 on k3s staging,
  from inside the region: detail 39 ms, list 65 ms (target < 300 ms).
- `prod` namespace: `values-prod.yaml` for both charts (backups 02:30, 14 days kept); installed, backed up and
  restore-tested.

#### Changed
- Staging runs on a t3.medium ("slim setup"); `SECURE_HSTS_SECONDS=0` in staging while the certificate is
  self-signed (browsers refuse to bypass certificate errors on HSTS hosts).
- Email on k3s uses Django's console backend (emails appear in the worker log) and payments use the `fake`
  provider until a trusted certificate exists.

### Phase 13 — Server + k3s (Ansible)

#### Added
- **Ansible playbook** (`deploy/ansible/site.yml`) that turns a fresh Ubuntu server into a hardened single-node
  k3s cluster in one run, and changes nothing on a second run. Three roles:
  - `base`: SSH keys only, no root login, only `ubuntu` may log in (checked with `sshd -t` before reload); ufw
    denying all incoming except rate-limited SSH; fail2ban for SSH; daily automatic security updates without
    automatic reboots; timezone Asia/Dhaka.
  - `k3s`: k3s `v1.37.2+k3s1` from the release's own install script, configured through
    `/etc/rancher/k3s/config.yaml` (secrets encryption at rest, the public IP in the API certificate, node name
    `setu-k3s`); opens 6443 and the pod/service networks in ufw; waits until the node is Ready. Re-installs only
    when the pinned version changes.
  - `kubeconfig`: copies the cluster's access file to the laptop as `~/.kube/setu-k3s.yaml` (mode 0600), pointed
    at the server's public IP.
- `make cluster`, `make cluster-check` (fails unless a re-run changes nothing) and `make ansible-lint`.
- **CI `ansible-lint` job:** ansible-lint 26.11.1 (production profile) on the playbook and roles.
- Runbook section "The k3s cluster"; learning notes in `docs/learn/phase-13-k3s-ansible.md`.

#### Changed
- The cluster runs on an AWS EC2 instance instead of a local VM (owner decision; Azure stays in Phase 18).

### Phase 12 — Production images + CI/CD

#### Added
- **Production image** (`Dockerfile`, target `prod`, the default):
  - Multi-stage: a builder installs production packages only and runs `collectstatic`; the final image gets the
    virtualenv, the code and the static files, and no uv or dev tools (99.6 MB download, was 135 MB).
  - Runs as UID 10001 with no home directory; the code is owned by root, so the app can't change it.
  - Works with a read-only root filesystem (only `/tmp` writable), all capabilities dropped and
    `no-new-privileges`. Bytecode is compiled at build time.
  - Prod settings by default. Base images pinned by tag and digest.
- **CI `image` job** on every PR: builds the prod image, runs web and a worker from it locked down against real
  Postgres and Redis (migrate, `/readyz`, home page, a static file, worker ready), then a Trivy gate that fails on
  any CRITICAL vulnerability with a fix, plus a HIGH/CRITICAL report.
- **CI `publish` job** after a merge to `main`: pushes `ghcr.io/junayedkader/setu:<git SHA>` with an SBOM and
  provenance attached. No `latest`; an existing tag is never overwritten. The only job that can push.
- **Dependabot** (`.github/dependabot.yml`): weekly PRs for Python packages, GitHub Actions, Dockerfile and Compose
  images.
- `make image` and `make scan` (the same build and Trivy gate as CI). `.trivyignore` for approved exceptions.
- Runbook section "Production images"; learning notes in `docs/learn/phase-12-images-ci.md`.

#### Changed
- Compose builds the Dockerfile's `dev` target (same dev image as before).
- Gunicorn's control socket is turned off (`gunicorn.conf.py`): it needs a writable home directory and nothing
  uses it.

#### Fixed
- The GHCR package is linked to the repo: `publish` also sets `org.opencontainers.image.source` (and `revision`)
  as annotations on the image index, where GHCR looks for them once SBOM and provenance are attached.

### Phase 11 — App hardening

#### Added
- **JSON logs with a request ID** (`config/observability/`):
  - Every response has an `X-Request-ID`. nginx makes it, Django and nginx both log it, and Celery tasks queued
    by the request log it too, together with their `task_id` and `task_name`.
  - One `setu.request` line per request (method, path, status, duration, user ID). Gunicorn's own lines are JSON
    as well. `LOG_FORMAT=text` switches to plain lines.
- **`/metrics` for Prometheus:**
  - Request latency and status counts from django-prometheus, summed over every Gunicorn worker.
  - `setu_orders_created_total`, `setu_payment_failures_total` and `setu_celery_queue_depth`.
  - Not reachable through nginx.
- **OpenTelemetry tracing** of Django, SQL, Redis, Celery (web → worker in one trace) and the payment providers'
  HTTP calls. On when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Optional Jaeger in Compose
  (`docker compose --profile tracing up -d jaeger`).
- **Security headers:**
  - A strict Content-Security-Policy and a Permissions-Policy on every response.
  - In production: HSTS (1 year, subdomains), HTTPS redirect except the probes, secure cookies.
  - `manage.py check --deploy --fail-level WARNING` passes on prod settings; CI checks it.
- **Rate limits:**
  - Placing an order and "Try again" on a payment: 5 per 10 min per session or account, 30 per IP. A friendly 429
    page.
  - Payment webhooks: 120 a minute per provider and IP, refused before anything is stored.
  - Password-reset emails: 3 an hour per address. Resend-verification: 3 an hour per account.
  - Login limits unchanged.
- **Graceful shutdown:** `gunicorn.conf.py` (worker count and timeouts from env, 30 s to finish running requests).
  Compose waits 35 s for web and 60 s for the worker before killing.
- **pip-audit:** a CI job and `make audit`.
- **Load tests:** k6 scripts in `tests/load/` (`make load-smoke`, `make load`) and `docker-compose.perf.yml`
  (`make perf-up`). Results are in `docs/perf.md`: p95 15 ms on list pages and 7 ms on product pages at 50 users.
- **Daily Postgres backups:** a `backup` service writes into `./backups/` and keeps 7 days. `make backup`,
  `make restore-test` (restores into a scratch database and checks every table's row count) and
  `make restore FILE=… CONFIRM=yes`.
- `docs/runbook.md`: deploy, rollback, backups, restore, logs, metrics, traces, shutdown, rate limits.
- `Payment.failed_at` (migration `payments.0003_payment_failed_at`): when the provider first reported the attempt
  failed. It's never cleared, so the failure count can only grow.
- Tests: logs and request IDs, metrics, every header, prod settings (`check --deploy`, redirect, HSTS), every rate
  limit. 80 new tests (1251 total).

#### Changed
- The Dockerfile's `CMD` and Compose's web command now take their settings from `gunicorn.conf.py`.
- `.env.example` lists `DB_CONN_MAX_AGE`, `EMAIL_BACKEND`, `CELERY_BROKER_URL` and every new variable.
- htmx is configured not to inject inline styles or use eval (`base.html`), as the CSP requires.

### Phase 10 — Staff catalog management

#### Added
- ADM-5 catalog management at `/staff/catalog/` for Staff and Admin, built with the Phase 8 components:
  - Categories: list as a tree with product and subcategory counts; create and edit (the CAT-1 two-level rule
    holds; only top-level categories are offered as parents); delete only an empty category.
  - Products: list with search (name, slug or SKU) and filters (category including its subcategories, active or
    inactive), HTMX like the order list. Create and edit name, slug (made from the name if empty), description,
    category and the active flag. Deactivate and reactivate.
  - Variants: add and edit SKU, size, colour, price and compare-at price. Prices are typed in taka. Other stored
    attributes are kept. Deactivate and reactivate.
  - Stock: an adjustment with an amount (+20 / -3) and a required reason, and the variant's recent adjustments.
    There is no field for typing a new stock number (INV-4).
  - Photos: upload with alt text, replace, delete, move up or down (HTMX swaps the photo list). The first photo is
    the primary one.
- Every change goes through `catalog.services` or `inventory.services` and is written to the staff action log in
  the same transaction, with old and new values for edits (`apps/staff/catalog_services.py`).
- `Variant.is_active` (migration `catalog.0003_variant_is_active`). An inactive variant is hidden from customers,
  can't be added to a cart or ordered, and the cart check removes it ("no longer available").
- Photo checks (website and admin): JPEG, PNG or WebP by content, at most 5 MB and 40 million pixels.
- `catalog.tasks.delete_files`: a replaced or deleted photo's original and thumbnail are removed from storage
  after commit.
- Admins (not Staff) can delete a product that was never ordered, from a confirmation page
  (`/staff/catalog/products/<id>/delete/`) that lists what will go. Its variants, photos (and files), cart
  lines and stock adjustments go with it. The action log keeps the SKUs, the file names and a copy of every
  removed stock adjustment. An ordered product is refused: deactivate it instead. SPEC ADM-5 updated (v0.5).
- "Products" and "Categories" tabs in the staff navigation.
- Tests: the ADM-5 done-when from start to finish, inactive variants everywhere customers look, every page and
  refusal, file cleanup (including no cleanup on rollback), and a role × page matrix for every new URL, and the
  admin-only product delete. 207 new tests (1171 total).

#### Changed
- Customers no longer see a product with no active variant (or no variants at all): it's left out of the list
  and its page is a 404.
- A compare-at price must be higher than the price (`Variant.clean()`, so the admin checks it too).
- New photos go after the existing ones unless a position is given. Stored photo names get the extension of
  their real format.
- The admin shows `is_active` on variants. Replacing a photo in the admin removes the old files and clears the
  old thumbnail.
- The thumbnail task stores its result only if the photo still has the file it read.
- Old Phases 10–19 are renumbered 11–20 in code comments.

### Phase 9 — Staff operations

#### Added
- New app `apps/staff`: the staff pages and the staff action log. It holds no business rules; it calls the
  orders, payments and catalog services/selectors.
- ADM-2 fulfilment view at `/staff/orders/`:
  - The list filters by status, payment method and review flag, and searches by order number, email or phone.
    The filters use HTMX like the product list, and the plain GET form still works.
  - The order page shows lines, address, status history with actor and reason, and internal notes.
  - It shows only the actions ORD-5 allows from the current status: confirm COD, pack, ship, deliver, cancel,
    and refund (only within the 7-day return window). Cancel and refund need a reason and ask for confirmation.
  - Flagged orders can be marked resolved with a note.
- Packing slip at `/staff/orders/<number>/packing-slip/`: address, phone, items with SKU and quantity, no prices.
  COD orders show "Cash to collect". A print stylesheet (`@media print`) hides the site chrome.
- ADM-3 daily sales report at `/staff/reports/sales/` for a date range in Asia/Dhaka (last 7 days by default,
  at most 366):
  - One row per day, plus order count and revenue (order totals, delivery included).
  - The top 10 products by units sold, with sizes and colours of one product grouped together.
  - Counts paid, confirmed, packed, shipped and delivered orders.
- ADM-4 staff vs admin permissions, decided by the role (`apps/accounts/permissions.py`; `User.has_perm`):
  - Staff manage the catalog, add stock adjustments and view orders in the admin.
  - Only admins see users, payments and the action log.
- ADM-4 action log (`StaffAction`): every fulfilment action and every admin add, change and delete. Admin pages
  log through `config.admin.LoggedModelAdmin`. Each entry is written in the same transaction as the action. Admins
  get a read-only admin page for it.
- `OrderNote` (append-only internal notes) and the services `orders.services.add_note` and `resolve_review`.
- Admin pages for staff accounts (create, change role, deactivate; email unique ignoring case), and read-only
  pages for payments and payment events. Admin only.
- A "Staff" link in the header for staff and admins. A staff section in `/styleguide`.
- Tests:
  - A role × page matrix for the admin and the staff pages.
  - Every transition through the view, including paid → delivered and COD confirmation → delivery.
  - Cancel and refund, notes, review, and the packing slip.
  - The sales report against a fixed data set, across the Asia/Dhaka day boundaries.
  - Admin logging, and a guard that fails if any registered admin doesn't log.
  - 144 new tests (964 total).

#### Changed
- The Order admin is read-only with no actions. Each row links to the fulfilment view. Phase 7's stopgap
  transition actions are gone, and their tests now drive the staff pages instead.
- Django's Groups admin is unregistered, because roles decide everything.
- `static/js/setu.js`: `data-confirm` forms ask before they submit, and `data-print` buttons print the page.

### Phase 8 — Design system + UI polish

#### Added
- Design tokens in `static/css/tokens.css` (colour, type, spacing, radius, focus ring) and components in
  `static/css/components.css`: buttons, form fields, radio cards, cards, alerts, badges, tables, breadcrumbs,
  checkout steps, pagination, product cards, empty state, loading spinner. Plain CSS, no build step.
- Template partials in `templates/components/` (field, form, badge, status badge, empty state, pagination,
  radio card, messages) and a form renderer (`config.forms.SetuFormRenderer`) so every `{{ form }}` gets labels,
  required marks, help text and errors linked with `aria-describedby`.
- `/styleguide`: every token and component in each state. Open in DEBUG, staff-only otherwise.
- Product list filters with HTMX: they re-run on change (400 ms after typing in search), swap only the results,
  update the URL and cancel older requests. Pagination swaps the results too. Responses carry `Vary: HX-Request`.
- Loading states (`hx-indicator`, buttons disabled while a request runs), empty states (catalogue, filters, cart,
  orders, address book), and error pages `404.html`, `403.html`, `403_csrf.html` and a standalone `500.html`.
- `static/js/setu.js`: an error alert when an HTMX request fails (server error or no connection).
- Tests: WCAG AA contrast of 23 colour pairs read from `tokens.css`, form rendering, style guide access, the
  HTMX list paths, error pages, and a guard that fails on `.as_p`, inline `style=`/`on*=` or a page that doesn't
  extend `base.html`. 166 new tests (820 total).

#### Changed
- Every customer page uses the new layout and components: header with a skip link, product grid and sidebar
  filters, product page with stock badges, cart with a summary card, checkout with step list and radio cards,
  order list and detail with status badges and a status timeline, account pages, payment pages.
- Cart lines and cart warnings name the variant: "Blue Shirt (Size: M) is out of stock…"
  (`VariantSnapshot.variant_label`, `CartLine.variant_label`, `CartWarning.variant_label`).
- The product page's quantity input allows at most min(stock, 10).

### Phase 7 — Order lifecycle + notifications

#### Added
- ORD-5: the whole state machine in `orders.services._ALLOWED` (packed, shipped, delivered, refunded, customer and
  staff cancels); any other transition raises `InvalidTransition`. New services `pack_order`, `ship_order`,
  `deliver_order`, `cancel_order` (releases reserved or restocks committed stock) and `refund_return`.
- Money-side orchestration in `payments.services`: `cancel_order` (closes pending payments, refunds paid online
  ones, PAY-8), `deliver_order` (a COD Payment succeeds on delivery) and `refund_return`. They lock payments before
  the order, the same order as the webhook path.
- ORD-7: `/orders/` (your orders, 20 per page), `/orders/<number>/` (items, totals, address, status history) and
  "Order these items again" (reorder through the new `CartService.add_lines`, capped and reported like a merge).
- ORD-8: customers cancel their own `pending_payment` / `pending_confirmation` orders; guests do it through a
  signed link in their order emails (`/orders/link/<token>/`, never expires).
- ORD-9: `delivered → refunded` only within 7 days of delivery (`ReturnWindowClosed`). Returned goods aren't
  restocked automatically; a returned COD order's payment is recorded as cash handed back by staff.
- NTF-1: emails "order placed" (online and COD), "payment received", "on its way", "cancelled" (says whether a
  refund is coming) and "refund", queued after commit from the transition itself.
- Order admin actions: confirm COD, pack, ship, deliver, cancel (refunds paid ones), refund a return. A stopgap until
  the Phase 9 fulfilment view.
- "Your orders" link on the account page.
- 162 new tests (654 total), incl. the full 10×10 transition matrix with the email each transition sends, and a
  concurrency test for a customer cancel racing the payment webhook.

#### Changed
- `payments.services.cancel_and_refund` and `orders.services.cancel_paid_order` are replaced by `cancel_order`;
  staff can now cancel any order up to `packed`, not only paid ones. The admin action is now "Cancel selected
  orders (refunds paid ones)".
- `notifications.services.send_email` accepts any JSON-serialisable context (lists, numbers), not only strings.

### Phase 6 — Payments

#### Added
- PAY-1/PAY-2: providers `fake`, `sslcommerz` (sandbox by default) and `cod` behind one `PaymentProvider`
  interface (`create_session`, `verify`, `refund`, plus `query` for reconciliation). Stripe is dropped for v1.
  Provider HTTP goes through one standard-library helper (`providers/http.py`, HTTPS only, 10 s timeout).
- SSLCommerz checkout: online orders are sent to SSLCommerz's hosted page when
  `ONLINE_PAYMENT_PROVIDER=sslcommerz`. If the provider can't be reached, no order is placed and the cart is kept.
- PAY-3/PAY-5: SSLCommerz IPNs at `/payments/webhook/sslcommerz/`. `verify_sign` is checked in the request (a bad one
  → 400, logged). Then a Celery task confirms with the validation API (retried with backoff), and only that reply
  marks the order paid. The return page accepts the provider's cross-site POST and only redirects.
- PAY-6: a mismatched amount or currency sets the payment to `needs_review` and flags the order for staff
  (`Order.needs_review`, `review_reason`; admin column and filter).
- Late or second payments (money for an order that's expired, cancelled or already paid) are refunded
  automatically and the order is flagged.
- PAY-7: Celery beat job `reconcile-payments` (every 10 minutes) queries the provider about online payments pending
  for more than 5 minutes and closes pending payments of expired or cancelled orders.
- PAY-8: `orders.services.cancel_paid_order` (`paid → cancelled`, committed stock back via the new
  `inventory.services.restock`) and `payments.services.cancel_and_refund`. The refund runs in a Celery task (5
  retries, then the order is flagged). New Order admin action: "Cancel selected paid orders and refund them".
- PAY-9: audit payloads keep the provider's verification reply too; secrets are redacted at every nesting level.
- "Try again" on the payment return page while the order still awaits payment.
- COD orders get a pending `cod` Payment when placed (recorded as paid on delivery in Phase 7).
- Optional Compose profile `tunnel` (Cloudflare quick tunnel) to receive sandbox IPNs locally.
- New env vars: `ONLINE_PAYMENT_PROVIDER`, `SITE_URL`, `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWORD`,
  `SSLCOMMERZ_SANDBOX`.
- 86 new tests (492 total), incl. SPEC §3.7 acceptance against recorded sandbox-shaped payloads.

#### Changed
- An amount mismatch no longer closes the payment as `failed`; it's `needs_review` (the provider may hold the money).
- A verified success now also applies to a `failed` or `cancelled` payment; a "failed" event never undoes a success.
- Migrations: `orders.0003` (review flag), `payments.0002` (statuses `needs_review`, `cancelled`).

#### Fixed
- `.env.example` now allows `.trycloudflare.com` in `DJANGO_ALLOWED_HOSTS`. The `.env` copied from it overrode the
  dev default, so requests through the tunnel got 400 (found during the manual sandbox payment).

### Phase 5 — Checkout + inventory

#### Added
- ORD-1: checkout in four steps (address → shipping → payment → review), with a step list and back links. Guests
  give an email and an address; customers pick a saved address (the default one preselected) or type a new one.
- SHP-1/SHP-2: the customer chooses Inside Dhaka (৳60) or Outside Dhaka (৳120); free from ৳3,000. The price
  shown is what `place_order` charges (`orders.services.quote`).
- Cash on delivery: COD orders start `pending_confirmation` and hold their stock for 24 hours (INV-5). COD is
  offered only for totals up to ৳10,000 (PAY-10). A COD order ends on an "order placed" page.
- `orders.services.confirm_cod` (`pending_confirmation → confirmed`, stock committed, INV-3), and a minimal
  read-only Order admin with a "Confirm selected COD orders" action.
- INV-2/INV-5: `inventory.services.release`, and a Celery beat job (`expire-reservations`, every minute) that
  marks unpaid online orders `expired` after 15 minutes and cancels unconfirmed COD orders after 24 hours,
  releasing their stock.
- INV-1 / ORD-3 acceptance: `tests/test_concurrency.py` races real parallel transactions (8 buyers for the last
  unit → exactly one order; overlapping multi-line orders → no oversell, no deadlock; payment vs. expiry → one
  winner; parallel releases → stock returned once). 68 new tests (406 total).

#### Changed
- The single checkout form at `/checkout/` is replaced by the step pages; `/checkout/` now continues at the first
  unfinished step.
- When stock runs out while the order is placed, the message names each line by product name and SKU.
- A customer's order uses their account email as the contact email (it was an editable field).

#### Removed
- `accounts.selectors.checkout_defaults`, replaced by the address step's saved-address choice.

### Phase 4 — Cart

#### Added
- CRT-1: `CartService` (`apps/cart/services.py`), the one entry point to a cart: a session cart for guests, a
  database cart for customers, with the same rules for both.
- CRT-2: on login (including the automatic login after registering) the guest cart merges into the customer's
  cart. Quantities are added together and capped at stock and the per-line limit, and the customer is told what
  was capped or removed.
- CRT-3: each line holds 1 to min(stock, 10). An add or update outside that range is refused with a message.
- CRT-4: line totals and subtotal. Warnings, each shown once, when a price changed, when stock fell below the
  quantity (the line is reduced), or when an item went out of stock or is no longer available (the line is
  removed). Checkout shows these on the cart page before any order is placed.
- CRT-5: add, update and remove without a full page reload (HTMX 2.0.11, served from `static/js/`). Without
  JavaScript the same forms still work.
- Migration `cart.0002` (`CartItem.added_price_paisa`). 89 new tests (338 total).

#### Changed
- When stock runs out during checkout, the message now reads "Some items just sold out or became unavailable"
  instead of "Not enough stock", and the cart page shows the corrected lines.

#### Fixed
- A cart line could get stuck: checkout kept failing on a line whose stock had dropped or whose product had been
  deactivated (Phase 1 code review, #3).

### Phase 3 — Catalog (and object storage for Phase 0)

#### Added
- SeaweedFS (S3-compatible object storage) in Compose: runs as a non-root user, access rules generated from `.env`
  (the app may read/write one bucket; anonymous visitors may only read), bucket created at startup.
- Product images stored through `django-storages` (S3 backend) and served by nginx at `/media/` (read-only,
  cached for a day).
- CAT-1: category tree limited to two levels (service and admin).
- CAT-4: product list filters (category incl. subcategories, price range in ৳, in stock), sorting (newest,
  price low→high / high→low) and pagination (24 per page), all in the query string.
- CAT-5: stock labels "In stock", "Only N left" (N ≤ 5), "Out of stock"; sale prices shown struck through.
- CAT-6: full-text search on name and description (Postgres generated `tsvector` column, GIN index, ranked).
- CAT-7: 400 px JPEG thumbnails made by a Celery task after upload.
- Django admin for categories, products (with variant and image inlines) and variants; a stock-adjustment admin
  that changes stock only through `inventory.services` and keeps a read-only audit log.
- `make seed`: 48 demo products in 6 categories with generated images, every stock state and some sale prices.
- Migration `catalog.0002`; new dependency `django-storages[s3]` (with boto3); new env vars `S3_ENDPOINT_URL`,
  `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET`, `MEDIA_DOMAIN`, `MEDIA_URL_PROTOCOL`. 57 new tests (249 total),
  including query-count checks for the list and detail pages.

#### Changed
- The MinIO placeholder in Compose (and its `MINIO_*` env vars) is replaced by SeaweedFS.

#### Fixed
- nginx answered 502 after `make up` recreated the web container (it kept the old IP); it now re-resolves
  service names.

### Phase 2 — Accounts

#### Added
- Registration with email + password (ACC-1): case-insensitive unique email, Django's password validators; the new
  customer is logged in and emailed a verification link.
- Email verification (ACC-2): signed links valid for 3 days, resend button, "verify your email" banner. Unverified
  customers can't place orders — enforced in `orders.services.place_order` (`EmailNotVerified`) and at checkout.
- Log in / log out (ACC-3): "remember me" keeps the session 2 weeks, otherwise it ends with the browser; safe
  `next` redirects; logout is POST only.
- Password reset (ACC-4): emailed link, 1-hour expiry, single use; same response whether or not the email exists.
- Address book (ACC-5): add, edit, delete, set default; first address is the default; deleting the default
  promotes the newest; BD phone format `01XXXXXXXXX` (migration `accounts.0002`).
- Login rate limits (ACC-6): 5 failed attempts per 15 minutes per account, 5 attempts per minute per IP (HTTP 429).
- `notifications.services.send_email` + `send_email` Celery task: sent after commit, retried with backoff, never
  fails the request (NTF-1, NTF-2); plain-text templates for verification and password reset.
- Checkout pre-fills email and default address for logged-in customers.
- New env vars `TRUSTED_PROXY_COUNT` (client IP behind proxies; required in prod) and `EMAIL_TIMEOUT` (10 s).
  89 new tests (192 total).

#### Changed
- `bd_phone` validator moved from `orders/forms.py` to `apps/accounts/validators.py`; other apps import it from
  `accounts.selectors`.
- Test settings use a local-memory cache, cleared before every test.

#### Fixed (from the Phase 2 code review)
- Parallel login attempts could get more than 5 password guesses past the per-account limit; attempts are now
  counted atomically before the password check.
- Signing up left a 2-week persistent session; it now ends with the browser, like login without "remember me".
- Prod without `TRUSTED_PROXY_COUNT` would have shared one login limit among all visitors; it's now required.
- SMTP had no timeout, so a silent mail server could block a worker and skip the retries.
- Editing an address and making it the default now happen in one transaction.
- A password reset now lifts an active login lockout.

### Phase 1 — Data model + walking skeleton

#### Added
- Custom `accounts.User` (email login, case-insensitive unique email, `role`, `email_verified`) as the first
  migration, and `Address` (one default per user).
- All ERD models with database constraints: `Category`, `Product`, `ProductImage`, `Variant` (unique SKU,
  stock ≥ 0), `Cart`, `CartItem`, `Order` (total = subtotal + shipping), `OrderItem` (name/SKU/price snapshot),
  `OrderStatusEvent`, `StockReservation`, `StockAdjustment`, `Payment` (unique `provider_txn_id`),
  `PaymentEvent` (unique verified event ID). All order-related foreign keys are `PROTECT`.
- Order numbers `SETU-YYYY-NNNNNN` from a Postgres sequence.
- `inventory.services`: `reserve` (atomic conditional `UPDATE`, all-or-nothing), `commit`, `adjust_stock` (logged).
- `orders.services.place_order` / `mark_paid`; minimal flat-rate shipping (৳60 Dhaka, ৳120 outside, free from ৳3,000).
- `fake` payment provider behind a `PaymentProvider` interface: HMAC-signed webhooks, delivered server-side by a
  Celery task; `POST /payments/webhook/<provider>/`; idempotent, rejects bad signatures and amount mismatches,
  secrets redacted in the audit log.
- Bare pages: product list/detail, session cart, guest checkout, fake payment page, "confirming your payment" page.
- `taka` template filter (`৳1,250`).
- `make seed` (`manage.py seed`, idempotent) and `make erd` → `docs/erd.png`.
- Factories for every model; 96 new tests, including the full fake purchase flow.
- Dependencies: `pillow`; `django-extensions` (dev only). New env var `FAKE_PAYMENT_WEBHOOK_SECRET`.

#### Fixed (from the Phase 1 code review)
- A verified payment for an order that is no longer `pending_payment` no longer crashes and erases its audit row.
  It returns `needs_review` (HTTP 200) and keeps the payment and event rows.
- An amount mismatch closes the payment as `failed` and returns `needs_review`, so provider retries stop.
- Checkout creates the order and payment atomically and clears the cart only after both succeed.
- The fake provider rejects event/transaction IDs over 100 characters instead of failing on insert.
- The `taka` filter accepts string values and never raises.
- `adjust_stock` with a negative delta on a missing variant raises `DoesNotExist` instead of `InsufficientStock`.

### Phase 0 — Foundation

#### Added
- Django 5.2 project in `config/` with settings split into `base`, `dev`, `test` and `prod`, all read from
  environment variables through django-environ. Dependencies managed with uv (`pyproject.toml`, `uv.lock`).
- Seven empty apps under `apps/`: accounts, catalog, cart, inventory, orders, payments, notifications.
- `/healthz` (liveness, no dependency checks) and `/readyz` (readiness: Postgres and Redis), with tests.
- Celery app with worker and beat.
- Dev `Dockerfile` (non-root, UID 1000) and `docker-compose.yml` with web, worker, beat, postgres, redis,
  mailpit and nginx (unprivileged), all on pinned image versions. Object storage (minio) is defined but
  commented out: MinIO community images can no longer be pulled (see PLAN.md open issues).
- `Makefile` targets: up, down, logs, test, lint, fmt, migrate, seed, shell.
- ruff, mypy (django-stubs, djangorestframework-stubs, celery-types) and pytest configured in `pyproject.toml`.
- GitHub Actions CI: lint → test (real Postgres and Redis) → image build, plus a gitleaks scan.
  Actions pinned by commit SHA.
- `.env.example`, `.gitignore`, `.dockerignore`, `.gitattributes` (LF line endings).

#### Fixed
- `LICENSE` line endings converted back to LF (CRLF had been introduced when the repo was copied from Windows).
