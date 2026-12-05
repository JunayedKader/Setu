# =============================================================================
# Setu — developer commands. Run `make help` for the list.
#
# Everything runs inside containers, so your machine needs only Docker and
# make: same Python, same Postgres, same Redis as CI.
# =============================================================================

# Fail a recipe on the first error, including errors inside pipes.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

# `run --rm` starts a throwaway web container (plus postgres/redis through
# depends_on) and removes it afterwards. Works whether or not `make up` ran.
# Alternative not taken: `exec web`, which fails if the stack isn't up.
COMPOSE := docker compose
RUN     := $(COMPOSE) run --rm web

# None of these targets are files; without .PHONY, a file called `test` would
# stop `make test` from running.
.PHONY: help up down logs test lint fmt audit migrate seed erd shell \
        backup restore-test restore perf-up load-smoke load image scan \
        cluster cluster-check ansible-lint

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'

# .env is created from the template on first run; it's gitignored, so real
# secrets never get committed. Delete it to reset to the defaults.
.env:
	cp .env.example .env
	@echo "Created .env from .env.example"

# The backup service writes into ./backups. Created here, as you, before Compose
# starts: a bind-mount folder Docker creates itself is owned by root.
backups:
	mkdir -p backups

up: .env backups ## Start the full stack; returns once every service is healthy
	$(COMPOSE) up -d --build --wait

down: ## Stop the stack (data volumes are kept)
	$(COMPOSE) down

logs: ## Follow logs from all services
	$(COMPOSE) logs -f --tail=100

test: .env ## Run pytest inside the app container (real Postgres + Redis)
	$(RUN) pytest $(ARGS)

lint: .env ## ruff check, ruff format --check, mypy
	$(RUN) sh -c "ruff check . && ruff format --check . && mypy"

fmt: .env ## Auto-fix lint issues and format code
	$(RUN) sh -c "ruff check --fix . && ruff format ."

# Known-vulnerability check of every locked dependency (Phase 11), the same as CI's
# pip-audit job: uv exports the exact locked versions with hashes, and a pinned
# pip-audit runs in a throwaway environment (uvx), so it's not a project dependency.
PIP_AUDIT := pip-audit@2.10.1
audit: .env ## Check locked dependencies for known vulnerabilities (pip-audit)
	$(RUN) sh -c "uv export --frozen --all-groups --no-emit-project --format requirements-txt -o /tmp/requirements-audit.txt && uvx $(PIP_AUDIT) --strict --disable-pip --require-hashes -r /tmp/requirements-audit.txt --progress-spinner off"

migrate: .env ## Apply database migrations
	$(RUN) python manage.py migrate

seed: .env ## Load demo data (safe to re-run)
	$(RUN) python manage.py seed

# ERD from the models in two steps:
#  1. graph_models (django-extensions, dev-only) writes Graphviz source (.dot)
#     inside the app container. --dot means it needs no Python Graphviz binding.
#  2. A throwaway, pinned Alpine container installs Graphviz and renders the PNG,
#     then hands the file back to your user (apk needs root inside the container).
# Alternatives not taken: Graphviz in the dev image (bigger image for a rarely
# used tool); `sudo apt install graphviz` on the host (not reproducible).
ERD_APPS   := accounts catalog cart inventory orders payments
ERD_RENDER := alpine:3.24.4
erd: .env ## Regenerate docs/erd.png from the models
	mkdir -p docs
	$(RUN) python manage.py graph_models $(ERD_APPS) --group-models --dot -o docs/erd.dot
	docker run --rm -v "$(CURDIR)/docs:/docs" $(ERD_RENDER) sh -c \
	  "apk add --no-cache --quiet graphviz font-dejavu && dot -Tpng /docs/erd.dot -o /docs/erd.png && chown $$(id -u):$$(id -g) /docs/erd.png"

shell: .env ## Open a Django shell
	$(RUN) python manage.py shell

# ---------------------------------------------------------------- backups (Phase 11)
# All three run the backup service's script (deploy/docker/backup/backup.sh) in a
# throwaway container. docs/runbook.md has the full restore procedure.
BACKUP := $(COMPOSE) run --rm --no-deps -T backup

backup: .env backups ## Take a Postgres backup now (into ./backups)
	$(BACKUP) once

restore-test: .env backups ## Restore the newest backup into a scratch DB and check every row count
	$(BACKUP) restore-test $(if $(FILE),/backups/$(notdir $(FILE)))

# Replaces the live database. Asks for CONFIRM=yes, stops everything that writes
# to the database first, and starts it again afterwards (migrations included, in
# case the backup is from an older release).
restore: .env ## Restore FILE=backups/<name>.dump over the live DB (needs CONFIRM=yes)
	@test -n "$(FILE)" || { echo "usage: make restore FILE=backups/setu-<time>.dump CONFIRM=yes"; exit 1; }
	@test "$(CONFIRM)" = yes || { echo "This replaces the live database. Re-run with CONFIRM=yes."; exit 1; }
	$(COMPOSE) stop web worker beat
	$(BACKUP) restore /backups/$(notdir $(FILE))
	$(RUN) python manage.py migrate
	$(COMPOSE) up -d --wait web worker beat

# ---------------------------------------------------------------- load tests (Phase 11)
# k6 in a pinned container on the Compose network, aimed at nginx; scripts in
# tests/load/, results recorded in docs/perf.md. Alternative not taken:
# installing k6 on the host (one more tool to keep at the right version).
K6       := grafana/k6:2.4.0
K6_RUN   := docker run --rm -i --network setu_default -v "$(CURDIR)/tests/load:/scripts:ro" $(K6) run
PERF     := $(COMPOSE) -f docker-compose.yml -f docker-compose.perf.yml

perf-up: .env backups ## Run the stack as for a perf test: DEBUG off, no --reload, 4 workers
	$(PERF) up -d --build --wait

load-smoke: ## k6 smoke test: 1 user, 30 s, no errors allowed
	$(K6_RUN) /scripts/smoke.js

load: ## k6 load test: 50 users, ~5 min; fails if p95 >= 300 ms (run `make perf-up` first)
	$(K6_RUN) /scripts/load.js

# ---------------------------------------------------------------- production image (Phase 12)
# The same prod image CI builds, and the same Trivy gate CI applies, on your machine.
# The image is exported to a tar file and Trivy reads only that (read-only), instead of
# being handed the Docker socket. Trivy's vulnerability database is cached in a volume.
PROD_IMAGE := setu:prod-local
TRIVY      := aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
SCAN_DIR   := /tmp/setu-scan
TRIVY_RUN  := docker run --rm -v $(SCAN_DIR):/scan:ro -v "$(CURDIR)/.trivyignore:/.trivyignore:ro" \
              -v setu-trivy-cache:/root/.cache $(TRIVY) image --input /scan/image.tar --scanners vuln \
              --ignorefile /.trivyignore --no-progress

image: ## Build the production image (target prod) as setu:prod-local
	docker build --target prod -t $(PROD_IMAGE) .

scan: image ## Trivy: report HIGH/CRITICAL, then CI's gate (fail on a fixable CRITICAL)
	mkdir -p $(SCAN_DIR)
	docker save $(PROD_IMAGE) -o $(SCAN_DIR)/image.tar
	$(TRIVY_RUN) --severity HIGH,CRITICAL --exit-code 0
	$(TRIVY_RUN) --severity CRITICAL --ignore-unfixed --exit-code 1
	@echo "Trivy gate passed: no fixable CRITICAL vulnerabilities."

# -----------------------------------------------------------------------------
# Cluster (Phase 13): turn an Ubuntu server into a hardened single-node k3s
# cluster with Ansible. Runs on the laptop (WSL), not in a container: Ansible
# needs your SSH key and writes the kubeconfig to ~/.kube.
# Needs: ansible-core (uv tool install ansible-core==2.22.1, same pin as
#        ANSIBLE_CORE below) and
#        SETU_NODE_IP=<the server's public IP> in your shell.
# Ansible ignores ansible.cfg in a world-writable folder, and /mnt/<drive>
# looks world-writable from WSL: run these from the WSL copy (~/setu).
# -----------------------------------------------------------------------------
ANSIBLE_DIR  := deploy/ansible
CLUSTER_LOG  := /tmp/setu-cluster-check.log
ANSIBLE_LINT := ansible-lint==26.11.1
ANSIBLE_CORE := ansible-core==2.22.1

cluster: ## Turn the server at SETU_NODE_IP into a hardened k3s node (safe to re-run)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	cd $(ANSIBLE_DIR) && ansible-galaxy collection install -r requirements.yml
	cd $(ANSIBLE_DIR) && ansible-playbook site.yml

cluster-check: ## Re-run the playbook; fail unless it changes nothing (idempotency)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	cd $(ANSIBLE_DIR) && ansible-playbook site.yml | tee $(CLUSTER_LOG)
	@grep -Eq 'changed=0 +unreachable=0 +failed=0' $(CLUSTER_LOG) \
	  || { echo "NOT idempotent: the second run changed something (see PLAY RECAP above)."; exit 1; }
	@echo "Idempotent: the second run changed nothing."

# uvx runs a pinned ansible-lint in a throwaway environment (nothing installed for good).
ansible-lint: ## Lint the Ansible playbook and roles (ansible-lint, pinned)
	cd $(ANSIBLE_DIR) && uvx --from $(ANSIBLE_LINT) --with $(ANSIBLE_CORE) ansible-lint site.yml
