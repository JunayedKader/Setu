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
        cluster cluster-check ansible-lint deploy-sync platform data app load-k8s backup-k8s restore-test-k8s \
        argocd argocd-ui argocd-password grafana-ui grafana-password prometheus-ui seal-grafana \
        sealing-cert seal sealing-key-backup sealing-key-restore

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
# Accepted findings: keep in step with the pip-audit job in ci.yml, which says why.
PIP_AUDIT_IGNORE := --ignore-vuln CVE-2026-137940
audit: .env ## Check locked dependencies for known vulnerabilities (pip-audit)
	$(RUN) sh -c "uv export --frozen --all-groups --no-emit-project --format requirements-txt -o /tmp/requirements-audit.txt && uvx $(PIP_AUDIT) --strict --disable-pip --require-hashes -r /tmp/requirements-audit.txt --progress-spinner off $(PIP_AUDIT_IGNORE)"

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
# Cluster (Phase 13): turn an Ubuntu server into a hardened k3s cluster with
# Ansible; with SETU_NODE2_IP set, a second server joins as the monitoring
# node (Phase 16). Runs on the laptop (WSL), not in a container: Ansible
# needs your SSH key and writes the kubeconfig to ~/.kube.
# Needs: ansible-core (uv tool install ansible-core==2.22.1, same pin as
#        ANSIBLE_CORE below) and
#        SETU_NODE_IP=<the server's public IP> in your shell, and the SSH key in
#        SETU_SSH_KEY (see SSH_KEY below).
# Ansible ignores ansible.cfg in a world-writable folder, and /mnt/<drive>
# looks world-writable from WSL: run these from the WSL copy (~/setu).
# --private-key: Ansible uses the same key as every other target here.
# -----------------------------------------------------------------------------
ANSIBLE_DIR  := deploy/ansible
CLUSTER_LOG  := /tmp/setu-cluster-check.log
ANSIBLE_LINT := ansible-lint==26.11.1
ANSIBLE_CORE := ansible-core==2.22.1
# No second server: leave its group out, or Ansible would try to connect to an empty address.
CLUSTER_LIMIT := $(if $(strip $(SETU_NODE2_IP)),,--limit k3s_servers)

cluster: ## Turn SETU_NODE_IP (and SETU_NODE2_IP, optional) into a hardened k3s cluster (safe to re-run)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	cd $(ANSIBLE_DIR) && ansible-galaxy collection install -r requirements.yml
	cd $(ANSIBLE_DIR) && ansible-playbook site.yml --private-key $(SSH_KEY) $(CLUSTER_LIMIT)

cluster-check: ## Re-run the playbook; fail unless it changes nothing (idempotency)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	cd $(ANSIBLE_DIR) && ansible-playbook site.yml --private-key $(SSH_KEY) $(CLUSTER_LIMIT) | tee $(CLUSTER_LOG)
	@# One recap line per server, and EVERY one must be clean: count the lines, then the clean ones.
	@total=$$(grep -Ec ' changed=[0-9]+ ' $(CLUSTER_LOG) || true); \
	  clean=$$(grep -Ec 'changed=0 +unreachable=0 +failed=0' $(CLUSTER_LOG) || true); \
	  test "$$total" -gt 0 && test "$$total" = "$$clean" \
	  || { echo "NOT idempotent: the second run changed something (see PLAY RECAP above)."; exit 1; }
	@echo "Idempotent: the second run changed nothing."

# uvx runs a pinned ansible-lint in a throwaway environment (nothing installed for good).
ansible-lint: ## Lint the Ansible playbook and roles (ansible-lint, pinned)
	cd $(ANSIBLE_DIR) && uvx --from $(ANSIBLE_LINT) --with $(ANSIBLE_CORE) ansible-lint site.yml

# -----------------------------------------------------------------------------
# Platform (Phase 14): what the cluster needs before any app is installed:
# the staging/prod namespaces and the CloudNativePG operator.
#
# These commands run ON THE SERVER, not on the laptop: the link from Dhaka to
# us-east-1 moves only ~30 KB/s, and kubectl/helm download megabytes of API
# schema before they apply anything (they time out). On the server the API is
# local. The laptop sends only the repo's deploy/ folder (a few KB, rsync) and
# the command (ssh). Helm and the ubuntu user's kubeconfig on the server come
# from the Ansible role cluster_tools (`make cluster`).
# Small reads (kubectl get/logs) still work from the laptop with
# ~/.kube/setu-k3s.yaml.
#
# `helm upgrade --install` = install if missing, upgrade if present, so it is
# safe to re-run (the Helm equivalent of Ansible's idempotency).
# `--repo URL` instead of `helm repo add`: nothing is stored in Helm's local
# config, and the chart's source is visible right here.
# `--wait` returns only when the operator's pod is Ready.
# Argo CD takes this over in Phase 15.
# -----------------------------------------------------------------------------
# The SSH private key for the server (WSL path). A setting, not a fixed name:
# put `export SETU_SSH_KEY=~/.ssh/<key>` in ~/.bashrc once; a new key pair then
# needs no edit here. `make … SSH_KEY=<path>` still overrides it for one run.
# Default: the Phase 13 key name.
SSH_KEY         ?= $(or $(SETU_SSH_KEY),$(HOME)/.ssh/setu_ec2)
REMOTE          := ubuntu@$${SETU_NODE_IP}
# Connection sharing: the first ssh/rsync opens one connection and keeps it for 60 s; the following ones reuse
# it. Without it, `make platform` and friends open several connections in a few seconds, and the server's ufw
# `limit` rule on port 22 (6 connections in 30 s, Phase 13) blocks the laptop for a while ("Connection refused").
# Ansible does the same by default (ControlPersist), which is why `make cluster` never trips it.
SSH_OPTS        := -i $(SSH_KEY) -o StrictHostKeyChecking=accept-new \
                   -o ControlMaster=auto -o ControlPath=$(HOME)/.ssh/cm-%r@%h:%p -o ControlPersist=60s
REMOTE_SSH      := ssh $(SSH_OPTS) $(REMOTE)
REMOTE_DIR      := setu
# Start of every remote command. The ubuntu user's kubeconfig (cluster_tools role); set explicitly so it never
# depends on which kubectl is on the PATH. (`:=` expands right away, so REMOTE_DIR must be defined above.)
REMOTE_ENV      := set -eu; export KUBECONFIG=$$HOME/.kube/config; cd $(REMOTE_DIR)
CNPG_CHART_REPO := https://cloudnative-pg.github.io/charts
CNPG_CHART_VER  := 0.29.2
# Remote shell snippet: wait until Job $$J has finished, successfully OR not. (`kubectl wait
# --for=condition=complete` alone waits until its timeout when the Job fails: a failed Job never completes.)
JOB_WAIT        := for i in $$(seq 1 400); do \
                     kubectl -n $(ENV) get job $$J -o jsonpath="{.status.conditions[*].type}" | grep -qE "Complete|Failed" && break; \
                     sleep 3; done

# Copy deploy/ (and the k6 scripts) to ~/setu on the server, same paths as in the repo.
# --delete removes files deleted here, so the server never runs a stale file.
# --mkpath creates ~/setu/deploy on a fresh server (rsync otherwise makes only the last folder).
deploy-sync: ## Copy deploy/ and tests/load/ to the server (~/setu) for the remote helm/kubectl targets
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	rsync -az --delete --mkpath --chmod=D700,F600 -e "ssh $(SSH_OPTS)" \
	  deploy/ $(REMOTE):$(REMOTE_DIR)/deploy/
	rsync -az --delete --mkpath --chmod=D700,F600 -e "ssh $(SSH_OPTS)" \
	  tests/load/ $(REMOTE):$(REMOTE_DIR)/tests/load/

platform: deploy-sync ## Create the staging/prod namespaces and install the CloudNativePG operator (safe to re-run)
	$(REMOTE_SSH) '$(REMOTE_ENV); \
	  kubectl apply -f deploy/k8s/namespaces.yaml; \
	  helm upgrade --install cnpg cloudnative-pg --repo $(CNPG_CHART_REPO) \
	    --version $(CNPG_CHART_VER) --namespace cnpg-system --create-namespace \
	    -f deploy/k8s/platform/cloudnative-pg-values.yaml --wait --timeout 5m; \
	  kubectl -n cnpg-system get pods'

# -----------------------------------------------------------------------------
# Argo CD (Phase 15): the one thing installed by hand. After it, everything is
# installed BY Argo CD from the setu-gitops repo (GitOps). Runs on the server,
# like `platform`, for the same slow-link reason.
# Values: deploy/k8s/platform/argocd-values.yaml (slim: no Dex, no
# notifications, no ApplicationSet).
# -----------------------------------------------------------------------------
ARGOCD_CHART_REPO := https://argoproj.github.io/argo-helm
ARGOCD_CHART_VER  := 10.20.14

# Two steps, in this order: (1) the chart, which also installs the CRDs that
# define the type "Application"; (2) the root Application, which can only be
# created once that type exists. From then on Argo CD installs the rest from Git.
argocd: deploy-sync ## Install/upgrade Argo CD in namespace argocd, then its root app (safe to re-run)
	$(REMOTE_SSH) '$(REMOTE_ENV); \
	  helm upgrade --install argocd argo-cd --repo $(ARGOCD_CHART_REPO) \
	    --version $(ARGOCD_CHART_VER) --namespace argocd --create-namespace \
	    -f deploy/k8s/platform/argocd-values.yaml --wait --timeout 10m; \
	  kubectl apply -f deploy/k8s/platform/argocd-root.yaml; \
	  kubectl -n argocd get pods'

# Open the Argo CD web UI at http://localhost:8080 WITHOUT exposing it to the
# internet. Two hops, both private:
#   laptop:8080 --(ssh -L, encrypted)--> server:8080 --(kubectl port-forward)--> argocd-server Service:80
# Stop with Ctrl+C. Log in as `admin`; the first password is in the Secret
# argocd-initial-admin-secret (`make argocd-password`).
# (Alternative not taken: an HTTPRoute on the public gateway.)
argocd-ui: ## Open the Argo CD UI on http://localhost:8080 through an SSH tunnel (Ctrl+C to stop)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	@echo "Argo CD UI: http://localhost:8080  (user: admin; password: make argocd-password)"
	ssh $(SSH_OPTS) -L 8080:localhost:8080 $(REMOTE) \
	  'export KUBECONFIG=$$HOME/.kube/config; kubectl -n argocd port-forward svc/argocd-server 8080:80'

# Prints the generated first admin password to YOUR terminal. Change it in the
# UI (User Info -> Update password), then delete this Secret: Argo CD doesn't
# need it after the first login.
argocd-password: ## Print the first Argo CD admin password
	@$(REMOTE_SSH) 'export KUBECONFIG=$$HOME/.kube/config; \
	  kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | base64 -d; echo'

# -----------------------------------------------------------------------------
# Monitoring (Phase 16): Grafana and Prometheus are reached like Argo CD's UI,
# through an SSH tunnel. They have no public address: Prometheus has no login
# at all, and both show a lot about the shop.
# -----------------------------------------------------------------------------
grafana-ui: ## Open Grafana on http://localhost:3000 through an SSH tunnel (Ctrl+C to stop)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	@echo "Grafana: http://localhost:3000  (user: admin; password: make grafana-password)"
	ssh $(SSH_OPTS) -L 3000:localhost:3000 $(REMOTE) \
	  'export KUBECONFIG=$$HOME/.kube/config; kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80'

prometheus-ui: ## Open Prometheus on http://localhost:9090 through an SSH tunnel (Ctrl+C to stop)
	@test -n "$${SETU_NODE_IP:-}" || { echo "Set SETU_NODE_IP=<server public IP> first."; exit 1; }
	@echo "Prometheus: http://localhost:9090  (Status -> Target health: what it visits)"
	ssh $(SSH_OPTS) -L 9090:localhost:9090 $(REMOTE) \
	  'export KUBECONFIG=$$HOME/.kube/config; kubectl -n monitoring port-forward svc/prometheus-operated 9090:9090'

grafana-password: ## Print Grafana's admin password (to YOUR terminal)
	@$(REMOTE_SSH) 'export KUBECONFIG=$$HOME/.kube/config; \
	  kubectl -n monitoring get secret grafana-admin -o jsonpath="{.data.admin-password}" | base64 -d; echo'

# A random password, made here and locked at once: it is never printed or
# written to disk unencrypted. Run it again for a new password, then commit
# setu-gitops and restart Grafana (it reads the password only at its start).
seal-grafana: ## Make a new random Grafana password and seal it into setu-gitops
	@test -f $(SEALING_CERT) || { echo "Missing $(SEALING_CERT): run make sealing-cert first."; exit 1; }
	@kubeseal --version | grep -q '$(KUBESEAL_VER)' || { echo "kubeseal $(KUBESEAL_VER) needed (same version as the controller)."; exit 1; }
	@mkdir -p $(GITOPS_DIR)/platform/monitoring
	@openssl rand -hex 24 | tr -d '\n' \
	  | kubectl create secret generic grafana-admin --namespace monitoring --dry-run=client -o yaml \
	      --from-literal=admin-user=admin --from-file=admin-password=/dev/stdin \
	  | kubeseal --cert $(SEALING_CERT) --format yaml > $(GITOPS_DIR)/platform/monitoring/grafana-admin.yaml
	@echo "Sealed into $(GITOPS_DIR)/platform/monitoring/grafana-admin.yaml: review and commit it in setu-gitops."

# -----------------------------------------------------------------------------
# Sealed Secrets (Phase 15): secrets go into the PUBLIC setu-gitops repo only
# encrypted. The controller in the cluster holds the private key; we lock with
# its public certificate on the laptop, so plain secrets never leave it.
#
#   make sealing-cert           save the controller's PUBLIC cert into setu-gitops (safe to commit)
#   make seal ENV=staging       secrets/<env>.yaml -> envs/<env>/sealed/*.yaml in setu-gitops
#   make sealing-key-backup     save the PRIVATE key to the laptop (gitignored)
#   make sealing-key-restore    put it back on a NEW server, BEFORE `make argocd`
#
# Needs kubeseal $(KUBESEAL_VER) and helm on the laptop (WSL), and the
# setu-gitops clone at GITOPS_DIR (default: next to this repo).
# -----------------------------------------------------------------------------
KUBESEAL_VER := 0.41.2
GITOPS_DIR   ?= ../setu-gitops
SEALING_CERT  = $(GITOPS_DIR)/sealed-secrets-cert.pem
# The private key backup. deploy/helm/secrets/*.yaml is gitignored (only the .example file is committed).
SEALING_KEY  := deploy/helm/secrets/sealing-key.yaml
# The controller's key pairs are Secrets in kube-system with this label.
SEALING_LABEL := sealedsecrets.bitnami.com/sealed-secrets-key

# Only the certificate (tls.crt), never the key (tls.key). Read with kubectl on
# the server, so the laptop needs no kubeseal-to-cluster connection.
sealing-cert: ## Save the Sealed Secrets controller's PUBLIC certificate into setu-gitops (safe to commit)
	$(REMOTE_SSH) 'export KUBECONFIG=$$HOME/.kube/config; \
	  kubectl -n kube-system get secret -l $(SEALING_LABEL)=active -o jsonpath="{.items[0].data.tls\.crt}" | base64 -d' \
	  > $(SEALING_CERT)
	openssl x509 -in $(SEALING_CERT) -noout -subject -enddate

# Each Secret is rendered by the chart's OWN template (helm template
# --show-only), so its shape is defined in one place, then locked by kubeseal
# with the public cert. Scope "strict" (kubeseal's default): the result unlocks
# only under the same name AND namespace, so staging's can't be replayed in prod.
# host=seal.invalid: the app chart's schema needs some host; the Secret doesn't use it.
# STRIP_HELM drops Helm-only metadata before sealing: hook annotations (a hook
# means nothing outside `helm install`) and the chart/version labels (they'd be
# frozen into the SealedSecret and go stale on the next release).
STRIP_HELM := sed -E '/helm\.sh\/|app\.kubernetes\.io\/(version|managed-by)/d'
seal: ## Encrypt secrets/<ENV>.yaml into SealedSecrets in setu-gitops (ENV=staging|prod)
	@test -f deploy/helm/secrets/$(ENV).yaml || { echo "Missing deploy/helm/secrets/$(ENV).yaml (see staging.example.yaml)."; exit 1; }
	@test -f $(SEALING_CERT) || { echo "Missing $(SEALING_CERT): run make sealing-cert first."; exit 1; }
	@kubeseal --version | grep -q '$(KUBESEAL_VER)' || { echo "kubeseal $(KUBESEAL_VER) needed (same version as the controller)."; exit 1; }
	mkdir -p $(GITOPS_DIR)/envs/$(ENV)/sealed
	helm template setu-data deploy/helm/setu-data --namespace $(ENV) \
	    -f deploy/helm/setu-data/values-$(ENV).yaml -f deploy/helm/secrets/$(ENV).yaml \
	    --set-file backup.script=deploy/docker/backup/backup.sh \
	    --show-only templates/seaweedfs-config.yaml \
	  | $(STRIP_HELM) \
	  | kubeseal --cert $(SEALING_CERT) --namespace $(ENV) --format yaml \
	  > $(GITOPS_DIR)/envs/$(ENV)/sealed/setu-s3.yaml
	helm template setu deploy/helm/setu --namespace $(ENV) \
	    -f deploy/helm/setu/values-$(ENV).yaml -f deploy/helm/secrets/$(ENV).yaml \
	    --set host=seal.invalid \
	    --show-only templates/secret.yaml \
	  | $(STRIP_HELM) \
	  | kubeseal --cert $(SEALING_CERT) --namespace $(ENV) --format yaml \
	  > $(GITOPS_DIR)/envs/$(ENV)/sealed/setu-secrets.yaml
	@echo "Sealed into $(GITOPS_DIR)/envs/$(ENV)/sealed/: review, commit and push setu-gitops."

# The key pair(s) as YAML, minus the fields that tie them to THIS cluster
# (uid, resourceVersion, creationTimestamp), so they can be applied to a new
# one. umask 077: the file is readable by you only. Never print or commit it.
sealing-key-backup: ## Save the Sealed Secrets PRIVATE key to the laptop (gitignored)
	umask 077; $(REMOTE_SSH) 'export KUBECONFIG=$$HOME/.kube/config; \
	  kubectl -n kube-system get secret -l $(SEALING_LABEL) -o yaml' \
	  | grep -vE '^\s+(resourceVersion|uid|creationTimestamp):' > $(SEALING_KEY)
	@echo "Saved $$(grep -c 'kind: Secret' $(SEALING_KEY)) key(s) to $(SEALING_KEY) (never commit or share it)."

# On a new server: run after `make cluster` and BEFORE `make argocd`. The
# controller then starts with the old key and unlocks everything in Git. (If
# it's already running, the pod restart makes it load the restored key.)
sealing-key-restore: ## Put the backed-up Sealed Secrets key on the server (new server: before make argocd)
	@test -f $(SEALING_KEY) || { echo "Missing $(SEALING_KEY): no backup to restore."; exit 1; }
	$(REMOTE_SSH) 'export KUBECONFIG=$$HOME/.kube/config; \
	  kubectl apply -f - && kubectl -n kube-system delete pod -l app.kubernetes.io/name=sealed-secrets --ignore-not-found' \
	  < $(SEALING_KEY)

# The data services of one environment: `make data ENV=staging` (or ENV=prod).
# Values: the chart's defaults, then values-<env>.yaml, then the secrets file;
# a later -f wins over an earlier one.
# No `helm --wait` here: it also waits for every PVC to be Bound, and k3s's
# local-path disks bind only when a pod first mounts them. The backups PVC's
# first user is the 02:00 CronJob, so --wait would hang until it timed out.
# Instead: Helm waits for its hooks (the bucket Job waits for SeaweedFS by
# itself), then kubectl waits for exactly what matters.
ENV ?= staging
data: deploy-sync ## Install/upgrade Postgres, Redis and SeaweedFS in namespace ENV (default staging)
	@test -f deploy/helm/secrets/$(ENV).yaml || { echo "Missing deploy/helm/secrets/$(ENV).yaml (see staging.example.yaml)."; exit 1; }
	$(REMOTE_SSH) '$(REMOTE_ENV); \
	  helm upgrade --install setu-data deploy/helm/setu-data --namespace $(ENV) \
	    -f deploy/helm/setu-data/values-$(ENV).yaml -f deploy/helm/secrets/$(ENV).yaml \
	    --set-file backup.script=deploy/docker/backup/backup.sh \
	    --timeout 10m; \
	  kubectl -n $(ENV) wait --for=condition=Ready cluster/setu-db --timeout=10m; \
	  kubectl -n $(ENV) rollout status statefulset/setu-redis --timeout=5m; \
	  kubectl -n $(ENV) rollout status statefulset/setu-seaweedfs --timeout=5m; \
	  kubectl -n $(ENV) get cluster,statefulset,cronjob,pod,pvc'

# Run the daily backup / the weekly restore test NOW, as a one-off Job made from
# the CronJob's own template (exactly what the schedule would run), then show
# its log. Backups land on the PVC setu-backups in namespace ENV.
# k6 inside the cluster against ENV's hostname (deploy/k8s/load/k6-job.yaml).
#   make load-k8s SCRIPT=rollout.js   zero-downtime test: 0 failed requests allowed
#   make load-k8s SCRIPT=load.js      SPEC p95 test (50 users, ~5 min)
#   make load-k8s SCRIPT=scale.js     autoscaling test: pods are added and removed (~13 min)
SCRIPT ?= smoke.js
load-k8s: deploy-sync ## Run a k6 script from tests/load inside the cluster (SCRIPT=..., ENV=...)
	$(REMOTE_SSH) '$(REMOTE_ENV); J=k6-$$(date +%s); \
	  kubectl -n $(ENV) create configmap k6-scripts --from-file=tests/load --dry-run=client -o yaml | kubectl -n $(ENV) apply -f - >/dev/null; \
	  sed -e "s/__NAME__/$$J/" -e "s/__SCRIPT__/$(SCRIPT)/" -e "s/__HOST__/'"$(APP_HOST)"'/" deploy/k8s/load/k6-job.yaml | kubectl -n $(ENV) apply -f -; \
	  $(JOB_WAIT); kubectl -n $(ENV) logs job/$$J | tail -45'

backup-k8s: ## Take a Postgres backup now in namespace ENV (k3s)
	$(REMOTE_SSH) '$(REMOTE_ENV); J=setu-backup-manual-$$(date +%s); \
	  kubectl -n $(ENV) create job $$J --from=cronjob/setu-backup; \
	  $(JOB_WAIT); kubectl -n $(ENV) logs job/$$J'

restore-test-k8s: ## Restore the newest backup into a throwaway Postgres and check every row count (k3s)
	$(REMOTE_SSH) '$(REMOTE_ENV); J=setu-restore-test-manual-$$(date +%s); \
	  kubectl -n $(ENV) create job $$J --from=cronjob/setu-restore-test; \
	  $(JOB_WAIT); kubectl -n $(ENV) logs job/$$J -c restore-test'

# The app itself in namespace ENV (needs `make data ENV=...` first).
# The host is the sslip.io name with the server's IP inside, for example
# staging-3-95-216-9.sslip.io. Computed here because the IP changes on every
# stop/start, so nothing in the repo has to be edited for a new IP.
# --wait: return once the new pods are Ready (the migrate hook ran before them).
APP_HOST = $(ENV)-$$(echo $${SETU_NODE_IP} | tr . -).sslip.io
app: deploy-sync ## Install/upgrade the app (web, worker, beat, migrations) in namespace ENV (default staging)
	@test -f deploy/helm/secrets/$(ENV).yaml || { echo "Missing deploy/helm/secrets/$(ENV).yaml (see staging.example.yaml)."; exit 1; }
	$(REMOTE_SSH) '$(REMOTE_ENV); \
	  helm upgrade --install setu deploy/helm/setu --namespace $(ENV) \
	    -f deploy/helm/setu/values-$(ENV).yaml -f deploy/helm/secrets/$(ENV).yaml \
	    --set host='"$(APP_HOST)"' $(HELM_EXTRA) --wait --timeout 10m; \
	  kubectl -n $(ENV) get deploy,pod -l app.kubernetes.io/name=setu'
