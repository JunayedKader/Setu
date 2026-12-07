# Phase 14: Helm charts and the shop on k3s

What this phase built, in plain words, and what you should be able to explain afterwards.

**The result:** the shop runs on the k3s cluster from Phase 13, in its own namespace, behind HTTPS. Two Helm charts
describe everything: `setu-data` (PostgreSQL, Redis, SeaweedFS, backups) and `setu` (web, worker, beat, database
migrations, the HTTP route). One command installs or upgrades each: `make data ENV=staging`, `make app ENV=staging`.

Files: `deploy/ansible/roles/gateway/`, `deploy/ansible/roles/cluster_tools/`, `deploy/k8s/` (namespaces, the
CloudNativePG operator's values), `deploy/helm/setu-data/`, `deploy/helm/setu/`,
`deploy/helm/secrets/staging.example.yaml`, `Makefile` (`deploy-sync`, `platform`, `data`, `app`, `backup-k8s`,
`restore-test-k8s`), `.github/workflows/ci.yml` (job `helm`).

---

## 1. Helm

**Analogy:** a form letter. You write the letter once with blanks ("Dear ___, your order ___"). For each customer you
fill in the blanks from a small answer sheet, and out comes a finished letter. The letter with blanks is the
**templates**; the answer sheet is the **values**; the finished letter is the YAML Kubernetes receives.

The problem it solves: Setu needs about 15 Kubernetes objects per environment. Copying them for staging and prod
means two sets that slowly drift apart; `kubectl apply` doesn't know they belong together; and there's no undo for
"the whole app as it was an hour ago".

| Word | Meaning | Setu example |
|---|---|---|
| **Chart** | a folder of templates + default values: the package | `deploy/helm/setu/` |
| **Values** | the answers; defaults in `values.yaml`, overridden per environment | `values-staging.yaml`, the secrets file, `--set host=…` |
| **Release** | one installed copy of a chart, with a name, in a namespace | release `setu` in namespace `staging` |
| **Revision** | every install/upgrade/rollback gets the next number | `helm history setu` |

**One chart, many releases:** staging and prod are two releases of the same chart, so they can't drift; only the
values differ.

- `helm template` renders the YAML and prints it, touching nothing. The best way to learn what a chart does.
- `helm upgrade --install`: install if missing, upgrade if present, so it's safe to re-run.
- **Revisions:** `helm upgrade` always records a new revision, even when nothing changed (unlike Ansible's
  `changed=0`). `helm rollback setu 1` doesn't delete history: it records revision 3 with revision 1's contents.
- **A failed upgrade doesn't break what's running.** Our first HTTPRoute was refused by the API server; Helm marked
  that revision failed and the pods of the previous revision kept serving.
- **Later `-f` wins:** `values.yaml` < `values-staging.yaml` < `secrets/staging.yaml` < `--set`.

### Making mistakes loud

- **`required "…" .Values.x`** in a template: rendering stops with that message when the value is missing. Used for
  the S3 keys and the backup script.
- **`values.schema.json`**: Helm checks all values against a JSON Schema before rendering. Ours refuses an image tag
  that isn't a 40-character commit SHA (`latest`, `main`, a short SHA), a hostname with `https://`, and a Django
  secret key under 50 characters. CI checks that `latest` is still refused.
- **The trap: Helm silently ignores keys a chart doesn't know.** Step 1 set `logs.access.enabled` for Traefik; this
  chart version calls it `accessLog.enabled`. No error anywhere, and Traefik ran without access logs. Lesson:
  after a config change, check it took effect (here: Traefik's command-line arguments), and read the chart's own
  `values.yaml` for its version.

### Hooks

A **hook** is an object Helm creates at a fixed moment instead of together with the rest:

- **`pre-install,pre-upgrade`** on the migrate Job: Helm runs it, waits for success, and only then sends the new
  Deployments. If the migration fails, the upgrade stops and the old pods keep running.
- **Weights** order hooks: the ConfigMap and Secret are hooks at weight **-10** (the Job needs them, and normal
  objects only appear after the pre-hooks), the Job at **0**. Trade-off: hook objects aren't part of the release,
  so `helm uninstall` leaves them behind.
- **`post-install,post-upgrade`** on the bucket Job in `setu-data`: runs after the other objects exist.
- **`hook-delete-policy: before-hook-creation`**: delete the previous copy just before making the new one (a Job's
  spec can't be changed in place). The last migrate Job stays, so its log can be read.

**Why two charts:** the migrate hook runs before the release's other objects exist. A database in the same release
wouldn't be there yet. `setu-data` is installed first, as its own release.

## 2. Operators and CRDs: PostgreSQL with CloudNativePG

**Analogy:** a Deployment is a cleaner who knows one job ("keep 2 cashiers at the till"). An operator is a specialist
you hire: you say "I want a Postgres", and they set it up and look after it.

- A **CRD** (CustomResourceDefinition) teaches Kubernetes a new kind of object. Installing the CloudNativePG
  operator (`make platform`, chart 0.29.2) added 11 kinds; the one we use is `Cluster`.
- The **operator** is a program in the cluster (a pod) that watches those objects and does the work: the same
  reconciliation loop as Kubernetes itself, for one specialised job.
- We write ~30 lines (`kind: Cluster`, 1 instance, 2 GiB, Postgres 16.16). The operator creates the pod and its
  disk, the database and the user `setu`, a random password in the Secret **`setu-db-app`** (with a ready-made
  `uri`), and the Service **`setu-db-rw`** (always the primary).
- The app reads `DATABASE_URL` straight from `setu-db-app`: **nobody ever types or stores the database password**.
- Helm sends only the description; the operator does the work.

## 3. Pods that keep data: StatefulSet, PVC, PV

**Analogy:** a Deployment pod is a hotel guest: any room, nothing stays behind. A StatefulSet pod is a tenant with a
flat of their own: they leave and come back, their things are still there.

- **Deployment:** interchangeable pods, random names, no disk. Right for web, worker and beat: their data lives
  elsewhere.
- **StatefulSet:** stable names (`setu-redis-0`) and, through `volumeClaimTemplates`, **one disk per pod**.
- **PVC** (PersistentVolumeClaim): "I need 1 GiB". **PV** (PersistentVolume): the actual disk that fulfils it. k3s's
  **local-path** makes it a folder on the server's disk.
- The disk belongs to the PVC, not the pod. Tested: write a key to Redis, delete the pod, the new pod reads it back.
- **WaitForFirstConsumer:** local-path creates the disk only when a pod first mounts it (it must know which node).
  The backups PVC's first user is the 02:00 CronJob, so `helm --wait` (which waits for every PVC to be Bound) hung
  for 10 minutes. The `data` target now skips `--wait` and waits explicitly for Postgres and the StatefulSets.

**Redis:** a StatefulSet we wrote ourselves (no operator needed for one instance). `maxmemory 96mb` with
`noeviction`: when full, refuse writes instead of silently deleting keys, because a deleted key could be a queued
order email or refund.

**SeaweedFS:** `weed server` runs master, volume server, filer and S3 gateway in one process (Compose used
`weed mini`, a dev mode). Two bugs found and fixed:
- **`-ip=127.0.0.1`** seemed right ("all parts are in one process"), but the master *hands that address out* to
  clients. `weed shell` from another pod was sent to its own localhost. Fix: the pod's own IP, given to the
  container by the **downward API** (`status.podIP`).
- **`weed shell` exits 0 even when it fails.** The first bucket Job "succeeded" without creating anything. Fix: check
  the output, and list the buckets again after creating one; fail unless it's there.

## 4. The app's pods

- **Same image, different commands:** web (`gunicorn`, the image's default), worker (`celery … worker`), beat
  (`celery … beat`), migrate (`python manage.py migrate`). Settings come from one ConfigMap and one Secret
  (`envFrom`) plus two Secrets of `setu-data` (`setu-db-app`, `setu-s3`).
- **Config checksum annotations:** a hash of the ConfigMap and Secret templates is put on each pod template. Change a
  setting → the hash changes → Kubernetes rolls out new pods (environment variables are read only at start).
  Unchanged → nothing restarts: in step 5 the web pods stayed while worker and beat were added.
- **Hardening** (as tested with `docker run` in Phase 12): UID 10001, read-only root filesystem with an `emptyDir` on
  `/tmp`, all capabilities dropped, no privilege escalation, RuntimeDefault seccomp, no service-account token.

### Probes: three questions the kubelet asks

| Probe | Question | Setu | On failure |
|---|---|---|---|
| startup | "finished starting?" | `/healthz`, up to 60 s | the other two wait |
| readiness | "may it get traffic?" | `/readyz` (Postgres + Redis) | taken out of the Service, **not** restarted |
| liveness | "is it stuck?" | `/healthz` (process only) | container restarted |

- **Why liveness must not use `/readyz`:** if Postgres restarts for 30 seconds, every web pod would fail liveness and
  be restarted, adding cold starts to the outage, and with a longer outage a restart loop (CrashLoopBackOff).
  Restarting web doesn't fix the database. Readiness just stops traffic until it's back.
- **The Host header:** the kubelet calls the pod's IP, and Django refuses hosts not in `ALLOWED_HOSTS` (400), even
  for `/healthz`: `CommonMiddleware` checks every request. The probes send the real hostname.
- The worker's liveness is `celery inspect ping` to itself through Redis, every 60 s (it starts a Python process).
  Beat has no probe: if it dies, the container exits and is restarted.

### Rolling update vs Recreate

- **web, worker:** `RollingUpdate` with `maxSurge: 1, maxUnavailable: 0`: one new pod first, an old one removed only
  when a new one is Ready. Capacity never drops. Old and new code run side by side for a moment, which is fine
  because each request is handled by one pod and migrations are backwards-compatible (runbook: expand → deploy →
  contract).
- **beat:** `replicas: 1` and `Recreate`: the old pod stops before the new one starts. Two beats would send every
  scheduled task twice. Cost: a few seconds without a scheduler during an upgrade.

## 5. Traffic in: Gateway API

**Analogy:** the Gateway is the building's front door with a receptionist; each app's HTTPRoute is a line in the
receptionist's book: "visitors for *this name*, going to *these rooms*, send them to *this office*".

- **GatewayClass:** which controller handles Gateways (k3s's Traefik, `traefik.io/gateway-controller`).
- **Gateway:** the door: listeners (ports, protocols, the TLS certificate). **One shared Gateway**,
  `kube-system/traefik-gateway`, owned by the platform (Ansible role `gateway`), open to routes from any namespace.
- **HTTPRoute:** owned by the app chart: hostname, paths, backends. Ours: `/media/` (GET) → SeaweedFS with a path
  rewrite `/media/` → `/setu-media/` and a one-day cache header; everything else → `setu-web`.
- **The API server validates routes:** a path rewrite (`ReplacePrefixMatch`) is allowed only on a rule with exactly
  one PathPrefix match. GET + HEAD as two matches was refused, so the rule matches GET only.
- **Why not Ingress:** the Ingress API is frozen and ingress-nginx is retired; Gateway API is the successor and also
  works on AKS (Phase 18).

How it's switched on: k3s installs Traefik from its own HelmChart. We never edit that object (k3s overwrites it);
a **HelmChartConfig** with the same name adds our values on top, and k3s upgrades Traefik by itself whenever that
file changes. Ours turns on the Gateway API provider, defines the two listeners, redirects HTTP to HTTPS at the
entry point, sets `externalTrafficPolicy: Local` and turns on JSON access logs.

- **`externalTrafficPolicy: Local`** keeps the visitor's IP on its way to Traefik. Checked in Traefik's access log:
  `ClientHost` was the owner's real public IP, so Django's per-IP rate limits (`TRUSTED_PROXY_COUNT=1`) see real
  visitors.
- **Hostnames:** sslip.io answers DNS with the IP written in the name: `staging-3-95-216-9.sslip.io` →
  `3.95.216.9`. The dash form keeps the IP in the first label, so one certificate for `*.sslip.io` fits every IP.
- **Self-signed certificate** (made once by Ansible with `openssl`, `creates:` makes it idempotent): encrypted, but
  untrusted, so browsers warn. Without HTTPS the shop wouldn't work at all (`prod.py` marks cookies Secure).
  Staging sets `SECURE_HSTS_SECONDS=0`: with HSTS on, browsers don't allow clicking through a certificate warning.
  cert-manager replaces it in Phase 15.

## 6. Working through a slow link

The owner's connection to AWS us-east-1 moves ~30 KB/s (measured: laptop ← EC2 over SSH 5 MB in 191 s; laptop ←
internet ~2.7 MB/s; EC2 ← internet ~66 MB/s; ap-south-1 Mumbai ~1.26 MB/s). Small requests are fine; `kubectl
apply` and Helm first download the cluster's API schema (megabytes) and time out.

- **Owner's choice:** stay in us-east-1 and run the heavy commands **on the server**.
- Ansible role **`cluster_tools`**: pinned Helm and kubectl (checksum-verified) and a kubeconfig for `ubuntu`.
  kubectl goes into `/opt/kubectl-<version>/` and only the link `/usr/local/bin/kubectl` is switched: that path was
  a link to the k3s binary, and downloading "into" a link could overwrite k3s itself.
- **`make deploy-sync`** rsyncs `deploy/` to the server; `platform`/`data`/`app` then run `helm` there over SSH.
- **ufw's `limit` rule** (6 SSH connections in 30 s) blocked us after a burst of rsync + ssh calls ("Connection
  refused"). The brute-force brake from Phase 13 working as designed. Fix: SSH **connection sharing**
  (`ControlMaster`, `ControlPersist=60s`), as Ansible does by default.
- This is close to GitOps anyway (Phase 15): Argo CD runs inside the cluster and pulls; nothing big is pushed from a
  laptop.

## 7. What a container really is

Layers, outside in: EC2 server → k3s → namespace → pod → container (started by **containerd**, not Docker) →
ordinary Linux processes. On the server, `ps` shows gunicorn six times (2 pods × 1 master + 2 workers) as user
10001. Inside a container, the same master is **PID 1**: a **PID namespace** makes the container see only its own
processes. A container isn't a small virtual machine: it's processes with walls around them (namespaces) and limits
(cgroups: the memory limit that OOM-kills).

## 8. Backups on k3s

- **CronJob `setu-backup`:** daily at 02:00 in `timeZone: Asia/Dhaka`, the Phase 11 `backup.sh once` (one file, passed
  with `helm --set-file`), as the `postgres` user, credentials from `setu-db-app`, into PVC `setu-backups`
  (`helm.sh/resource-policy: keep`, so `helm uninstall` never deletes backups). `concurrencyPolicy: Forbid`: never
  two at once.
- **CronJob `setu-restore-test`:** weekly. The script needs `createdb`, which the app's user deliberately lacks. So
  the Job brings its **own throwaway Postgres** as a **native sidecar** (an init container with
  `restartPolicy: Always`: it keeps running beside the main container and is stopped when the main one is done; its
  startup probe must pass first). The backup is restored into that, never into the live database: the honest test
  of a disaster restore.
- First run: backup 88 KB, 26 tables; restore test "26 tables, 373 rows, every count matches".
- Broken on purpose: one recorded count changed (`catalog_product|49` → `999`). The restore test **failed** and
  printed the difference (`< catalog_product|999` recorded, `> catalog_product|49` restored). After putting the
  original file back it passed again. A test that can't fail proves nothing.
- Two traps on the way: `helm --wait` hung on the new backups PVC (local-path binds a disk only when a pod first
  uses it, and the first user is the 02:00 CronJob), so `make data` no longer uses `--wait` and waits for the
  database and StatefulSets with `kubectl` instead; and `kubectl wait --for=condition=complete` never returns for
  a *failed* Job, so the Make targets now wait for "Complete or Failed".

## 9. Zero-downtime upgrade (measured)

**The test:** k6 runs as a Job *inside* the cluster (`make load-k8s SCRIPT=rollout.js`), going through Traefik like
a visitor, 20 users for 3 minutes. 40 seconds in, `helm upgrade` changes one config value, which replaces every
web, worker and beat pod. Threshold: **not one** failed request.

| | Failed requests | Slowest request |
|---|---|---|
| Run 1: no `preStop` | **36 of 12,899** | 30.3 s |
| Run 2: `preStop: sleep 5` | **0 of 15,765** | 2.0 s |

**Why run 1 failed:** when a pod is deleted, two things start at the same moment: the pod gets SIGTERM (Gunicorn
stops accepting new connections), and the pod is removed from the Service's endpoints. Traefik learns about the
second one a moment *later*. In that gap it still sends requests to a pod that no longer accepts them.

**The fix, one setting:** `lifecycle.preStop.sleep.seconds: 5` on web. Kubernetes runs it *before* SIGTERM, so the
pod keeps serving for 5 seconds while everyone stops sending to it; then Gunicorn shuts down gracefully.
`terminationGracePeriodSeconds: 40` covers the 5 s plus Gunicorn's 30 s graceful timeout.

The other pieces that make zero downtime possible: `maxUnavailable: 0` + `maxSurge: 1` (a new pod is Ready before an
old one goes), the readiness probe (no traffic until `/readyz` passes), and backwards-compatible migrations (old
pods run on the new schema for a minute: see the runbook's expand → deploy → contract).

**SPEC p95 target, measured inside the region** (`make load-k8s SCRIPT=load.js`, 50 users, 4.5 min): product
detail p95 **39 ms**, list p95 **65 ms** (target < 300 ms), 0 of 11,037 requests failed. From the laptop the
Dhaka → us-east-1 link alone adds ~250 ms per round trip, which is why the test runs in the cluster.

## 10. prod

The same two charts, installed again with `ENV=prod`: `values-prod.yaml` holds only the differences (environment
name; backups at 02:30 instead of 02:00 so the two never run at once; 14 days kept instead of 7) and
`secrets/prod.yaml` has its own random keys. Prod got its own database, Redis, bucket, secrets and hostname
(`prod-<ip>.sslip.io`, its own HTTPRoute on the same shared Gateway). It was **not** seeded: staging has 49 demo
products, prod 0. Its first backup and restore test passed ("26 tables, 144 rows").

Both environments together: 38 pods, 2.6 GiB of the t3.medium's 3.9 GiB.

Namespaces separate names, not network: a pod in `staging` can still reach `prod`'s Postgres Service. Phase 17's
NetworkPolicies close that.

## 11. Decisions and trade-offs

| Decision | Why | Alternative not taken |
|---|---|---|
| Two charts (`setu-data`, `setu`) | The migrate hook runs before the release's other objects exist | One chart; a subchart (same release, same problem) |
| ConfigMap/Secret as pre-hooks (weight -10) | The migrate Job needs them before normal objects exist | Inline env in the Job (secrets visible in the Job spec) |
| DB URL from CloudNativePG's Secret | Nobody types or stores the password | Password in our values file |
| CloudNativePG | Knows Postgres: users, passwords, failover, backups later | Hand-written StatefulSet; Bitnami chart (free images gone) |
| SeaweedFS `weed server`, one pod | Production command, sized for one node | Official chart (4+ pods per environment) |
| Shared Gateway owned by the platform | Gateway API's role split; one certificate | A Gateway per namespace |
| `*.sslip.io` dash hostnames, self-signed cert | No domain to buy; cert survives IP changes | Dotted form (cert per IP); plain HTTP (login breaks) |
| Secrets in a gitignored values file | Sealed Secrets come in Phase 15 | Secrets in the repo |
| Backups: `backup.sh` CronJob + sidecar restore test | Reuses the tested Phase 11 script | CloudNativePG Barman plugin (needs cert-manager, Phase 15) |
| Console email, `fake` payments on k3s | No SMTP; SSLCommerz can't reach a self-signed IPN URL | Mailpit in the cluster |
| helm/kubectl on the server | ~30 KB/s laptop ↔ us-east-1 | Another region (owner stayed); `--validate=false` (loses checks) |
| t3.medium "slim setup" | t3.large not possible for the owner | Bigger instance |

---

## The 30-second explanation

"Setu runs on k3s from two Helm charts. `setu-data` describes the data services: Postgres as a CloudNativePG
`Cluster` (the operator creates the database, the user and a random password in a Secret), Redis and SeaweedFS as
StatefulSets with their own disks, and daily backups with a weekly restore test into a throwaway Postgres. `setu`
runs web, worker and beat from the same immutable image, tagged with a commit SHA. Database migrations are a Helm
pre-upgrade hook, so they finish before any new pod starts, and a failure leaves the old version running. Probes
separate 'ready for traffic' from 'stuck', rolling updates never drop below full capacity, and only one beat ever
runs. Traffic comes in through a shared Gateway API gateway on Traefik, with an HTTPRoute per app. A JSON schema
rejects bad values, like a `latest` tag, before anything reaches the cluster, and CI renders both charts on every
pull request."

## Interview questions

**What's the difference between a Helm chart and a release?**
The chart is the package (templates and default values). A release is one installed copy of it, with a name, in a
namespace. Staging and prod are two releases of one chart, so they can't drift apart.

**How do you run database migrations on Kubernetes, and why not in an initContainer?**
As a Job with a `pre-install,pre-upgrade` Helm hook: it runs once, before new pods start, and a failure stops the
upgrade. An initContainer runs once per pod, so two replicas run two migrations at the same time.

**What does `helm rollback` do to the database?**
Nothing: migrations only run forward. That's why migrations must be backwards-compatible (expand → deploy →
contract): the old code must still work on the new schema.

**What's an operator?**
A program in the cluster that manages one kind of software through custom resources. We write a short `Cluster`
object; CloudNativePG creates and looks after Postgres, including the user and a password Secret.

**StatefulSet or Deployment?**
Deployment for interchangeable, stateless pods (web, worker). StatefulSet when each pod needs a stable identity and
its own disk (Redis, SeaweedFS). The disk belongs to the PVC, so it survives the pod being replaced.

**Readiness vs liveness?**
Readiness decides whether a pod gets traffic; failing it removes the pod from the Service without restarting it.
Liveness decides whether it's stuck; failing it restarts the container. Liveness must not check dependencies, or a
database blip restarts every pod.

**How does a rolling update stay zero-downtime?**
`maxUnavailable: 0` and `maxSurge: 1` keep full capacity; readiness keeps unready pods out of the Service; a short
`preStop` sleep lets the endpoint leave the load balancer before the pod stops accepting; the grace period lets
running requests finish; and migrations stay backwards-compatible.

**Why does Celery beat use the Recreate strategy?**
Exactly one scheduler may run. A rolling update would briefly run two, and every scheduled task would be sent twice.

**Gateway API vs Ingress?**
Ingress is frozen and its most common controller (ingress-nginx) is retired. Gateway API splits roles: the platform
owns the Gateway (ports, certificates), each app owns its HTTPRoutes. It also has typed features (rewrites, header
changes, method matches) instead of controller-specific annotations.

**How do you keep secrets out of the repo here, and what's next?**
A gitignored values file per environment, plus Secrets generated in the cluster (the database password). Phase 15
replaces the file with Sealed Secrets: encrypted in git, decrypted only in the cluster.

**How do you stop a bad value reaching the cluster?**
`values.schema.json` (types and patterns, e.g. the image tag must be a 40-hex SHA), `required` in templates, and a CI
job that lints and renders the charts, including a negative test that a `latest` tag is refused.

**A backup that has never been restored...**
...isn't a backup. The weekly restore test restores into a fresh Postgres and compares every table's row count with
the counts taken in the same snapshot as the dump. We broke a backup on purpose to see the test fail.

## Commands

```bash
# from the WSL copy, ~/setu
export SETU_NODE_IP=<public IPv4>
make cluster && make platform           # server, gateway, tools; namespaces + CloudNativePG operator
make data ENV=staging                   # Postgres, Redis, SeaweedFS, backups
make app  ENV=staging                   # migrate hook, web, worker, beat, HTTPRoute
make backup-k8s ENV=staging             # a backup now
make restore-test-k8s ENV=staging       # restore the newest into a throwaway Postgres, compare counts

# render without installing (no cluster needed)
helm template setu deploy/helm/setu -f deploy/helm/setu/values-staging.yaml \
  -f deploy/helm/secrets/staging.example.yaml --set host=staging-1-2-3-4.sslip.io

# look (laptop: small reads are fine)
export KUBECONFIG=~/.kube/setu-k3s.yaml
kubectl -n staging get pods -o wide
kubectl -n staging describe pod <pod>
kubectl -n staging logs deploy/setu-web -f
kubectl -n staging exec -it deploy/setu-web -- sh

# on the server (ssh -i ~/.ssh/setu_ec2 ubuntu@$SETU_NODE_IP; export KUBECONFIG=~/.kube/config)
helm -n staging history setu
helm -n staging rollback setu <revision>
sudo k3s crictl ps                      # containers as containerd sees them
```
