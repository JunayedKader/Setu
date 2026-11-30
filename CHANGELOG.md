# Changelog

All notable changes to Setu are recorded here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). One section per PLAN.md phase.

## [Unreleased]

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
