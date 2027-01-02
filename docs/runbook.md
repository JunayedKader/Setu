# Runbook

How to deploy, roll back, back up and restore Setu, and where to look when something is wrong.

**Environments: Docker Compose** (dev, laptop or VM) and, from Phase 14, **k3s on EC2** (`staging` and `prod`
namespaces, see "GitOps (Argo CD)" and "Kubernetes (k3s)" below). Commands run from the repo root in WSL.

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

One or two Ubuntu servers on AWS EC2 (us-east-1, 2 CPUs and 4 GiB each, security group `setu-k3s-sg`) run a k3s
cluster. Ansible (`deploy/ansible/`) builds it; everything below runs in WSL from the WSL copy of the repo (`~/setu`;
Ansible ignores `ansible.cfg` under `/mnt/d`).

| Node | Runs | Needed |
|---|---|---|
| `setu-k3s` (server) | control plane, Traefik, Argo CD, the shop | always |
| `setu-monitoring` (agent, Phase 16) | only pods that tolerate its taint: monitoring | optional |

```bash
export SETU_NODE_IP=<public IPv4 from the EC2 console>
export SETU_NODE2_IP=<public IPv4 of the second server>   # leave unset for a single-node cluster
make cluster                          # build fresh servers, or repair drift on existing ones
make cluster-check                    # re-run; fails unless the run changed nothing
export KUBECONFIG=~/.kube/setu-k3s.yaml
kubectl get nodes; kubectl get pods -A
```

- **New server:** launch Ubuntu Server LTS 24.04 with your key pair, security group `setu-k3s-sg` and 30 GiB; then the
  commands above (2.5 to 10 minutes). The first connection trusts the new SSH fingerprint (`accept-new`); a *changed*
  fingerprint is refused. For the type, see "CPU credits" below.
- **Security group `setu-k3s-sg`:** 22, 6443, 80 and 443 from the owner's IP. With two servers also **All traffic**
  from **`setu-k3s-sg` itself** (the group as its own source): the servers may talk to each other, nobody else gains
  access. On top of that ufw opens only the ports in `roles/cluster_network/defaults/main.yml`, only to the other
  node's private IP.
- **The second node doesn't join** (`make cluster` stops at "Wait for this node to be Ready"): on that server
  `sudo journalctl -u k3s-agent -n 50`. A timeout to `https://172.31.x.x:6443` means the security-group rule above is
  missing.
- **If a server's public IP changed:** set `SETU_NODE_IP` and run `make cluster`. It rewrites `tls-san`
  (k3s restarts with a new certificate) and the kubeconfig; nothing else changes.
- **SSH hangs / kubectl times out:** the home IP probably changed. Security group → edit inbound rules → **My IP**
  on both rules.
- **`Host key verification failed`:** the server's fingerprint differs from `~/.ssh/known_hosts`. Expected after
  terminating an instance and getting the same IP for a new one: `ssh-keygen -R <ip>`, then retry. Unexpected
  otherwise: stop and find out why.
- **Upgrade k3s:** change `k3s_version` in `deploy/ansible/inventory/group_vars/all.yml` (one minor version at a
  time), `make cluster`: the server first, then the agent. Keep kubectl within one minor version.
- **Someone changed the server by hand:** `ansible-playbook site.yml --check --diff` (in `deploy/ansible`) shows the
  difference without touching anything; `make cluster` puts the repo's version back.
- **Access:** `~/.kube/setu-k3s.yaml` is the cluster-admin credential (mode 0600). Never commit or share it.
  On the server: `sudo k3s kubectl …`.
- **Cost:** terminate the instances when done, and check EC2 → Volumes is empty. A monthly AWS budget alert is set.
- **Never "Stop" an instance in this AWS account:** its rules turn Stop into Terminate, so the disk goes too. Build new
  servers instead ("New server" under GitOps): Git and the two key backups are enough; test orders and monitoring
  history are lost.

### CPU credits: slow pods, probes timing out, k3s restarting

t2/t3 servers may use only 20 % of their CPUs all the time (t2.medium, t3.medium). Using less earns *credits*, using more
spends them; at zero credits AWS holds the server at 20 %. On 2026-12-25 a staging rollout with both environments running
used them up: probes timed out, pods and k3s restarted in a loop, staging and prod answered 503 for about half an hour.

- **Recognise it:** `vmstat 1 5` on the server, last columns. `st` (steal: CPU time AWS held back) was 80 %; it should be
  close to 0. Memory was fine and nothing was OOM-killed, so check `st` **before** looking for a bug in the app.
- **Fix:** stop causing work and wait: no syncs, no restarts. The cluster recovers by itself once it needs less than 20 %.
- **Avoid:** one rollout at a time, about 30 minutes apart; prod off while building. Setting the credit specification
  to Unlimited didn't help in this account, and types without credits (m5, m7i-flex) aren't allowed in it.

---

## GitOps (Argo CD) — Phase 15

**On k3s, deploys happen through Git, not `make app`.** Argo CD in the cluster reads
[setu-gitops](https://github.com/JunayedKader/setu-gitops) and makes the cluster match it. The Phase 14 `make data` /
`make app` targets still work, but Argo CD's self-heal undoes anything they change that Git doesn't say: use them
only on a cluster without Argo CD. Laptop setup (WSL, `~/.bashrc`): `export SETU_SSH_KEY=~/.ssh/<key>`; per server:
`export SETU_NODE_IP=<public IPv4>`.

### Deploy

- **Staging:** merge a PR to Setu's `main`. CI builds and scans the image, `publish` pushes it, and the job `gitops`
  commits the new SHA (chart + image) to `setu-gitops`. Argo CD deploys it within ~3 min: SealedSecrets → migration
  (Sync hook, must succeed) → web/worker/beat → smoke test (PostSync). Nothing to run by hand.
- **Prod:** in `setu-gitops`, **Actions → Promote staging to prod → Run workflow**. It opens a PR copying staging's
  SHA into `apps/setu-prod.yaml` + `apps/setu-data-prod.yaml`. Check that `setu-staging`'s last sync **Succeeded**
  (smoke test included), then merge. Argo CD deploys prod.
- **Watch it:** `make argocd-ui` → http://localhost:8080 (user `admin`), or on the server
  `kubectl -n argocd get applications` and `kubectl -n <env> logs job/setu-smoke-test`.
- **A smoke test failure** marks the sync Failed (Argo CD UI, red). Nothing is rolled back automatically: decide,
  then roll back (below) or fix forward.

### Roll back

```bash
# in setu-gitops: revert the commit that deployed the bad version (CI's "deploy(staging): …" or the prod PR's merge)
git revert <sha> && git push
```

- If the failed sync is still **retrying** the bad commit, it keeps that revision: terminate it (UI: Terminate, or
  `kubectl -n argocd exec argocd-application-controller-0 -- argocd app terminate-op argocd/<app> --core` on the
  server) so the revert deploys.
- **Migrations are not undone** by a revert (same rule as Compose above): safe when the bad release only expanded
  the schema; otherwise restore a backup.
- CI never moves staging backwards on its own; after a revert, the next merge to `main` moves it forward again.

### Change a secret

Edit `deploy/helm/secrets/<env>.yaml` (gitignored), then `make seal ENV=<env>` (needs the `setu-gitops` clone next to
this repo and kubeseal 0.41.2), commit + push `setu-gitops`. The controller updates the Secret, but **running pods keep
the old values**: `kubectl -n <env> rollout restart deploy/setu-web deploy/setu-worker deploy/setu-beat` (and
`statefulset/setu-seaweedfs` for the S3 keys).

### New server (rebuild from Git)

```bash
make cluster && make cluster-check          # k3s, hardening, gateway; changed=0 on the second run
make sealing-key-restore                    # BEFORE argocd: the Sealed Secrets key (deploy/helm/secrets/sealing-key.yaml)
# the local CA, also BEFORE argocd (so the browser's trusted CA stays the same):
ssh -i $SETU_SSH_KEY ubuntu@$SETU_NODE_IP 'export KUBECONFIG=~/.kube/config; kubectl create namespace cert-manager' \
  && ssh -i $SETU_SSH_KEY ubuntu@$SETU_NODE_IP 'export KUBECONFIG=~/.kube/config; kubectl apply -f -' \
     < deploy/helm/secrets/local-ca.yaml
# in setu-gitops: the new IP (dashes) in apps/setu-staging.yaml, apps/setu-prod.yaml (host) and
# platform/cert-manager/gateway-certificate.yaml (dnsNames); commit + push
make argocd                                 # Argo CD + root app; everything else comes from Git
```

- Check from outside: `https://staging-<ip-dashed>.sslip.io` (the AWS security group must allow 80/443).
- Without the key backups: a new sealing key → re-run `make sealing-cert` and `make seal` for every environment; a
  new CA → import the new one into Windows.
- Watch Postgres's first start (`kubectl -n <env> logs setu-db-1 -c postgres`): once it hung "in recovery mode"
  and the app user had no password (Open issues in PLAN.md). Fix: delete the pod; then set the password from
  `setu-db-app` (`ALTER ROLE setu PASSWORD …`, piped into `psql`, never printed).

### Monitoring (Phase 16)

Prometheus + Grafana (`setu-gitops/apps/monitoring.yaml`) run on the second server only. Without it their pods stay
`Pending`; the shop is not affected.

```bash
make grafana-password     # user: admin
make grafana-ui           # http://localhost:3000  → Dashboards → "Setu shop"
make prometheus-ui        # http://localhost:9090  → Status → Target health: every target should be UP
```

- **No shop numbers:** in Target health look for `serviceMonitor/staging/setu-web`. Missing: `monitoring.enabled` is off in
  `apps/setu-staging.yaml`. There but DOWN: read the error next to it (400 = Django refused the pod's IP as `Host`).
- **No numbers about tasks:** `kubectl -n staging logs deploy/setu-task-metrics`. It needs Redis, and the worker needs
  the flag `--task-events` (both come with `monitoring.enabled`).
- **New Grafana password:** `make seal-grafana`, commit `setu-gitops`, then on the server
  `kubectl -n monitoring rollout restart deploy/monitoring-grafana`.
- **Upgrade:** `apps/monitoring.yaml` and `apps/prometheus-crds.yaml` together (same operator version in both charts).
- History is kept for 3 days, on the second server's disk: it's gone when that server is terminated.

### Backups of the cluster's keys

`make sealing-key-backup` (Sealed Secrets) and the CA (`kubectl -n cert-manager get secret setu-local-ca -o yaml`
without `uid`/`resourceVersion`/`creationTimestamp`, into `deploy/helm/secrets/local-ca.yaml`). Both files are
gitignored and must never be printed or shared. Re-take them only if the keys change (renewal is off).

---

## Kubernetes (k3s) — Phase 14

Two Helm releases per namespace (`staging`, `prod`): **`setu-data`** (Postgres via CloudNativePG, Redis, SeaweedFS,
backups) and **`setu`** (web, worker, beat, migrations, HTTPRoute). The shop is at
`https://<env>-<ip-with-dashes>.sslip.io` (self-signed certificate until Phase 15: the browser warns once).

### Deploy order (a fresh server)

```bash
export SETU_NODE_IP=<public IPv4>
cd ~/setu                                  # the WSL copy
make cluster                               # OS hardening, k3s, the gateway, helm + kubectl on the server
make platform                              # namespaces + the CloudNativePG operator (once per cluster)
cp deploy/helm/secrets/staging.example.yaml deploy/helm/secrets/staging.yaml   # then put real random values in
make data ENV=staging                      # Postgres, Redis, SeaweedFS, backup CronJobs
make app  ENV=staging                      # migrations (hook) → web, worker, beat, HTTPRoute
```

- Every step is safe to re-run. `make app` is also the **upgrade**: change `image.tag` in
  `deploy/helm/setu/values-<env>.yaml` (a full commit SHA from GHCR) and run it again.
- **Where commands run:** `platform`, `data`, `app`, `backup-k8s` and `restore-test-k8s` copy `deploy/` to the
  server (`~/setu/deploy`, rsync) and run `helm`/`kubectl` **there** over SSH. The link from Dhaka to us-east-1
  moves ~30 KB/s, and kubectl/Helm download megabytes of API schema before applying anything. Small reads work
  from the laptop (below).
- **"Connection refused" on SSH** right after several commands: ufw's `limit` rule (6 connections in 30 s). The
  Makefile shares one connection (`ControlMaster`); wait 30 s if it still happens.
- **Secrets** live in `deploy/helm/secrets/<env>.yaml` (gitignored, never printed). Losing the file means new
  keys: a new `djangoSecretKey` logs everyone out and breaks old order links; new S3 keys need `make data` and
  `make app` together.

### Look around

```bash
export KUBECONFIG=~/.kube/setu-k3s.yaml           # from the laptop: small reads are fine
kubectl -n staging get pods -o wide                 # every pod, its IP and node
kubectl -n staging describe pod <pod>               # details + recent events: why it isn't starting
kubectl -n staging logs deploy/setu-web -f          # live logs (JSON); deploy/setu-worker, deploy/setu-beat
kubectl -n staging logs job/setu-migrate            # the last migration run (kept until the next upgrade)
kubectl -n staging exec -it deploy/setu-web -- sh   # a shell in a web container
kubectl -n staging get cluster                      # Postgres health ("Cluster in healthy state")
kubectl -n staging get httproute setu -o yaml       # status.parents: Accepted / ResolvedRefs
kubectl top pod -A                                  # memory and CPU per pod
kubectl -n kube-system logs deploy/traefik --since=5m   # gateway access log (ClientHost = visitor IP)
```

On the server (`ssh -i ~/.ssh/setu_ec2 ubuntu@$SETU_NODE_IP`): `export KUBECONFIG=~/.kube/config` first;
`sudo k3s crictl ps` shows the containers as containerd sees them.

### Autoscaling (web) — Phase 16

Staging runs 2 to 4 web pods. The HorizontalPodAutoscaler (`deploy/helm/setu/templates/web-hpa.yaml`) adds one when the
pods use more than 70 % of the CPU they request, and removes one a minute after 5 quiet minutes.

```bash
kubectl -n staging get hpa setu-web --watch         # CPU used / target, and the number of pods, live
kubectl -n staging describe hpa setu-web            # why it did, or didn't, scale: read Conditions and Events
kubectl -n staging get pods -l app.kubernetes.io/component=web -o wide
make load-k8s SCRIPT=scale.js                       # the load test that makes it scale (~13 min)
```

| You see | It means | Do |
|---|---|---|
| `cpu: <unknown>/70%` | no CPU numbers yet: normal for about a minute after an install | longer: `kubectl top pods -n staging`, then the logs of `metrics-server` in `kube-system` |
| a new pod stays `Pending` | no server has enough unrequested CPU or memory | `kubectl describe pod <pod>` names what is missing. Add a server or lower `maxReplicas` |
| 4 pods and still above 70 % | the maximum is reached | more servers, then a higher `maxReplicas`. More pods on a full server don't help |

Change the limits in Git (`web.autoscaling` in `values-staging.yaml`), not with `kubectl scale`: the autoscaler sets the
number again within seconds.

### Roll back (Helm)

```bash
# on the server, in ~/setu
helm -n staging history setu                # every revision: chart, status, description
helm -n staging rollback setu <revision>    # back to that revision's objects (a NEW revision is recorded)
```

- A failed upgrade (a refused object, a failed migrate hook) leaves the running pods on the previous revision; fix
  and re-run `make app`.
- A rollback does **not** undo migrations: the migrate hook only runs forward. It's safe when the bad release's
  migrations were expanding only (see below). Otherwise restore a backup.
- `helm rollback` puts back the old image tag too, but `values-<env>.yaml` still says the new one: fix the file,
  or the next `make app` deploys the bad tag again.

### Backups on k3s

- **CronJob `setu-backup`:** every day at 02:00 **Asia/Dhaka**, the Phase 11 `backup.sh once` (passed to the chart
  with `--set-file`, the same file as Compose) → `.dump` + `.counts` on PVC **`setu-backups`**, 7 days kept.
- **CronJob `setu-restore-test`:** every Sunday at 03:00, restores the newest backup into a **throwaway Postgres
  running beside it in the same pod** (never the live database) and compares every table's row count.
- Run either now: `make backup-k8s ENV=staging`, `make restore-test-k8s ENV=staging` (one-off Jobs made from the
  CronJob template; the log is printed).
- `helm uninstall setu-data` **keeps** the `setu-backups` PVC (`helm.sh/resource-policy: keep`). Deleting backups is
  a deliberate `kubectl -n <env> delete pvc setu-backups`.
- The PVC is a folder on the server's own disk (local-path): it doesn't survive losing the server. Off-server
  copies arrive with Velero (Phase 17). Product photos (SeaweedFS) aren't backed up.

### Restore over the live database on k3s (destructive, untested)

Not yet rehearsed on k3s; test it on staging before relying on it.

```bash
# on the server, ENV=staging (or prod)
kubectl -n staging scale deploy/setu-web deploy/setu-worker deploy/setu-beat --replicas=0   # nobody writes
kubectl -n staging run restore --rm -it --restart=Never --image=postgres:16.16-trixie \
  --overrides='{"spec":{"securityContext":{"runAsUser":999,"runAsGroup":999,"fsGroup":999},
   "containers":[{"name":"restore","image":"postgres:16.16-trixie","stdin":true,"tty":true,
    "command":["bash","/opt/backup/backup.sh","restore","/backups/setu-<UTC time>.dump"],
    "env":[{"name":"PGHOST","value":"setu-db-rw"},{"name":"PGDATABASE","value":"setu"},
           {"name":"PGUSER","valueFrom":{"secretKeyRef":{"name":"setu-db-app","key":"username"}}},
           {"name":"PGPASSWORD","valueFrom":{"secretKeyRef":{"name":"setu-db-app","key":"password"}}}],
    "volumeMounts":[{"name":"b","mountPath":"/backups"},{"name":"s","mountPath":"/opt/backup"}]}],
   "volumes":[{"name":"b","persistentVolumeClaim":{"claimName":"setu-backups"}},
              {"name":"s","configMap":{"name":"setu-backup-script"}}]}}'
kubectl -n staging scale deploy/setu-web --replicas=2
kubectl -n staging scale deploy/setu-worker deploy/setu-beat --replicas=1
```

List the backups first with the same pod and `ls -l /backups` as the command. `restore` runs in one transaction:
a failure leaves the database as it was. The next `make app` resets the replica counts from the chart anyway.

### Zero-downtime migrations: expand → deploy → contract

**Why:** on `make app`, the migrate hook changes the schema **first**; then web pods are replaced one at a time.
For about a minute, **old pods run against the new schema**, next to new pods. And a Helm rollback brings old code
back onto the new schema for good. So every release's migrations must work with the previous release's code.

**The rule:** never remove or rename something in the same release that stops using it.

1. **Expand** (release N): add only. New tables, new **nullable** columns (or with a default), new indexes
   (`AddIndexConcurrently` on big tables). The new code writes both the old and the new place.
2. **Backfill:** copy old data into the new place (a data migration or a one-off task, in batches on big tables).
3. **Deploy** (release N+1): code reads the new place only and stops touching the old one.
4. **Contract** (release N+2, after N+1 has run cleanly): drop the old column/table.

**Example, renaming `Order.phone` to `contact_phone`:** N adds `contact_phone` (nullable) and writes both; a
backfill copies `phone` → `contact_phone`; N+1 reads only `contact_phone`; N+2 drops `phone`. A rollback from any
release to the one before it still finds every column it uses.

**Never in one release:** dropping or renaming a column or table that running code uses; adding a `NOT NULL`
column without a default (old pods' inserts fail); changing a column's type in place on a big table (long lock);
a data migration that needs the new code to be running.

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
- Tokens in links are written as `***` (`/orders/link/***/`), in logs and in traces. A new link with a token must be
  added to `config/observability/redact.py`; a test fails if it's missing. One exception: without a mail server the
  worker prints whole emails, links included, to its own log. Alloy doesn't send those lines to Loki.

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
