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
.PHONY: help up down logs test lint fmt audit migrate seed erd shell

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'

# .env is created from the template on first run; it's gitignored, so real
# secrets never get committed. Delete it to reset to the defaults.
.env:
	cp .env.example .env
	@echo "Created .env from .env.example"

up: .env ## Start the full stack; returns once every service is healthy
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
