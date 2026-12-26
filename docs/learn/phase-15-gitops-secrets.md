# Phase 15: GitOps with Argo CD, Sealed Secrets and cert-manager

What changed in one sentence: **nobody deploys with `helm` or `kubectl` any more. Git says what runs, Argo CD (inside
the cluster) makes the cluster match it, and a deploy is a commit.**

Two repos now:

| Repo | Holds | Analogy |
|---|---|---|
| `Setu` | code, Dockerfile, Helm charts, CI | the recipe book |
| `setu-gitops` (public) | WHICH version runs WHERE, and the sealed passwords | the order board |

```
merge to Setu main ──CI──► image in GHCR ──CI job `gitops`──► commit in setu-gitops (staging = <sha>)
                                                                   │  Argo CD reads Git every ~3 min
                                                                   ▼
                              staging: secrets → migration → pods → smoke test
"Promote staging to prod" (button) ──► PR in setu-gitops ──you merge──► Argo CD deploys prod
```

---

## 1. GitOps and Argo CD

**The problem with pushing** (Phase 14: `make app` → `helm upgrade`): a person pushes changes into the cluster. No
record of who changed what, hand-made changes stay hidden ("drift"), and the laptop needs the cluster's admin keys.

**GitOps** = Git is the single source of truth. **Argo CD** runs inside the cluster and loops forever:
read Git (desired state) → look at the cluster (live state) → if different, change the cluster. The cluster
**pulls**; nobody pushes.

| Word | Meaning |
|---|---|
| Application | one Argo CD object: "this chart/folder from Git → that namespace" |
| Synced / OutOfSync | cluster matches Git / doesn't |
| Healthy | the objects actually work (pods Ready, Jobs succeeded, ...) |
| Self-heal | a hand-made change in the cluster is put back to what Git says |
| Prune | something removed from Git is removed from the cluster |
| App-of-apps | one parent Application (`root`) whose folder holds the other Applications |

**What we saw:** CNPG scaled to 0 by hand → back to 1 in ~2 s; `setu-web` scaled to 5 → back to 2 in ~2 s.
Drift is fixed almost at once (Argo CD watches the cluster live); only reading **Git** is on a timer (~2–3 min,
`timeout.reconciliation`), because a GitHub webhook would need the Argo CD API open to the internet.

**Bootstrap (the chicken-and-egg):** Argo CD can't install itself from Git before it exists. So exactly one thing is
installed by hand, `make argocd`: the chart (slim: no Dex, no notifications, no ApplicationSet), then the root
Application (`deploy/k8s/platform/argocd-root.yaml`). Everything else comes from `setu-gitops/apps/`.
*Found on a fresh server:* the root was first inside the chart (`extraObjects`); Helm refused the whole install
because the type "Application" only exists after the chart's CRDs. Fix: apply the root after the chart.

**UI without exposing it:** `make argocd-ui` = `ssh -L 8080:localhost:8080` + `kubectl port-forward` on the server.
Your browser talks to `localhost:8080`, the bytes travel inside SSH. Port 8080 is open nowhere.

## 2. Sync phases, waves and hooks: the deploy order

A deploy must happen in order: **secrets/settings → migration → new pods**. Argo CD has **phases** (`PreSync`,
`Sync`, `PostSync`) and numbered **waves** inside a phase; it waits for each wave to be **healthy** before the next.

**The trap:** Argo CD turns Helm's `pre-install` hooks into `PreSync`, which runs before every normal resource,
including the SealedSecret that becomes `setu-secrets`. On a first deploy the migration would wait forever for a
password that only comes after it. **Fix:** Argo CD's own annotations on the chart (Helm ignores them):

```
PreSync  ConfigMap setu-config (Helm hook)
Sync     wave 0  SealedSecret → setu-secrets, Services, HTTPRoute
         wave 1  migration Job (argocd.argoproj.io/hook: Sync) – must succeed
         wave 2  web, worker, beat
PostSync smoke test
```

**Between apps** the root uses waves too: -1 platform (Sealed Secrets, cert-manager, CNPG, `platform`), 0
`setu-data-<env>`, 1 `setu-<env>`. That only works with a health rule for Applications (Argo CD removed the
built-in one in v1.8): `resource.customizations.health.argoproj.io_Application` in `argocd-values.yaml`.

**Disks that wait for their first pod:** k3s's local-path disks bind only when the first pod using them starts.
The backups disk's first pod is the 02:00 CronJob, and Argo CD's built-in rule ("Pending = Progressing") made the
staging deploy wait for it, the same trap `helm --wait` hit in Phase 14. Our rule: Pending with no pod placed yet
(no `volume.kubernetes.io/selected-node` annotation) = Healthy.

**Hooks only run during a sync.** Adding a hook (the smoke test) doesn't make an app OutOfSync, so nothing ran
until a real change (or a manual Sync). And **a failed sync keeps retrying the revision it started with**: after
a `git revert`, terminate the stuck operation (UI: Terminate) so the revert deploys.

## 3. Multi-source Applications: recipe + order slip

Each environment has two Applications (`setu-data-<env>`, `setu-<env>`), each with two sources:

1. the **chart** from the `Setu` repo at a **fixed commit SHA** (never a branch: the chart can't change under a
   running environment without a commit in `setu-gitops`);
2. the environment's **sealed secrets** from `setu-gitops` (`directory.include` picks the right file).

What differs per deploy lives in `setu-gitops` (`valuesObject`): image tag, hostname, `secrets.create: false`,
prod's slim sizes. Everything else stays in `values-<env>.yaml` in `Setu`, where CI checks it. The backup script
(shared with Compose) reaches the data chart through `fileParameters` (Argo CD's `--set-file`).

## 4. Sealed Secrets

**Problem:** `setu-gitops` is public, and a Kubernetes Secret is only base64 (encoding, not encryption).

**Idea:** a locked mailbox with a slot. The controller in the cluster makes a key pair; `kubeseal` on the laptop
locks a Secret with the **public** key (the slot) into a **SealedSecret** that is safe to publish; only the
controller's **private** key opens it, inside the cluster.

- `make sealing-cert` saves the public certificate into `setu-gitops` (anyone may lock with it).
- `make seal ENV=` renders the chart's OWN Secret template (`helm template --show-only`), strips Helm-only
  metadata, and seals it offline: the plain values never leave the laptop.
- **Scope "strict"**: a SealedSecret unlocks only under its own name AND namespace. Staging's copied into another
  namespace → `no key could decrypt secret`. One changed character → same refusal.
- **The catch: the private key lives in the cluster.** A new server = a new key = nothing in Git unlocks.
  `make sealing-key-backup` saves it (gitignored, never printed); `make sealing-key-restore` puts it back **before**
  `make argocd`. Automatic key renewal is off (`keyrenewperiod: "0"`) so one backup stays valid.
- A changed Secret does **not** restart the pods that read it (env vars are read at start): after rotating
  staging's S3 keys we restarted SeaweedFS and the shop by hand. (Reloader would automate it.)

## 5. cert-manager and our own CA

**HTTPS basics:** a certificate is a website's ID card; a CA signs it; the browser trusts a list of CAs.
Phase 14's certificate was self-signed by Ansible (browser warning, expires, renewed by hand).

**cert-manager** is a robot clerk: you order a `Certificate` (names, issuer, Secret name), it makes the key, gets
it signed, stores it, **renews it before it expires**. Our chain: `selfsigned` issuer → root CA "Setu Local CA" (5
years) → CA issuer `setu-local-ca` → the gateway's certificate (exact hostnames, 90 days, renew 30 days early, new key
each time). Import the root CA into Windows once → lock, no warning. Deleting the certificate's Secret → re-issued in
1 s. The CA key is backed up like the sealing key, so a new server keeps the CA your browser trusts.
**Honest limit:** only computers that imported the CA trust it; and that CA could sign any name, so remove it from
Windows when the project ends (`certmgr.msc`). A public CA (Let's Encrypt) would remove both limits.

## 6. Smoke test after every deploy

Argo CD's "Healthy" = every pod passes its own probe. It doesn't prove a visitor can use the shop. The PostSync Job
(`templates/smoke-test.yaml`, pinned `curl` image) goes **through the gateway with the real hostname**
(`--connect-to` Traefik's Service): `/readyz` 200, `/` 200, a missing photo → 404 **from SeaweedFS** (`NoSuchKey`),
`PUT /media/` refused, `http://` → 301.

**Broken on purpose:** the route attached to the HTTP listener (`gateway.listener: web`). Argo CD: Synced + Healthy.
Smoke test: FAILED (404s). `git revert` → deployed → PASSED. No automatic rollback on purpose: the migration has
already changed the database, so going back is a person's decision.

## 7. CI writes the version; prod moves by PR

- Setu CI job **`gitops`** (after `publish`, on `main` only): checks out `setu-gitops` with a **deploy key** (an SSH
  key that can write to that ONE repo; a personal token would reach every repo), sets the staging chart's
  `targetRevision` AND the image tag to the merged commit, commits as `github-actions[bot]`, pushes (rebase and
  retry if needed). **Never backwards:** if staging already runs a newer commit (ours is its ancestor), it does
  nothing. The SHA reaches the shell through `env`, never pasted into the script (script-injection guard).
- `setu-gitops` workflow **Promote staging to prod** (button): copies staging's SHA into prod's apps on a branch and
  opens a PR; refuses if staging's chart and image differ (not a CI-deployed version). It never merges. Prod runs
  the exact image staging tested; the PR is the approval and the audit record; rollback = revert its merge.
- **Prod is slim** on the t3.medium: 1 web replica (a rolling update still starts the new pod before removing the
  old one, but there's no spare pod if one crashes) and worker concurrency 1.

## 8. What went wrong (and what it taught)

| What happened | Lesson |
|---|---|
| Root app inside the Argo CD chart → fresh install refused | CRDs before their objects; test the bootstrap on an empty server |
| Staging data app "Progressing" forever | Argo CD's health rules are opinions; local-path disks wait for a pod |
| Postgres's first start stuck "in recovery mode", then user `setu` had no password | an operator's bootstrap can be interrupted; a pod restart + setting the password from CNPG's Secret fixed it; it did not recur on two later fresh servers |
| A check script printed a (base64) secret | never print `.data` of a Secret; list key NAMES only; rotate what leaked |
| Sealed Secrets chart moved (`bitnami-labs` → `bitnami.github.io`) | pinned versions still depend on the address staying alive |
| Security group lost 80/443 | the cluster can be perfect and still unreachable; check from outside |
| Staging's rollout took staging AND prod down (503 for ~30 min), k3s restarted 6 times | the t3.medium was out of **CPU credits**: AWS held it at 20 % CPU (`vmstat`: steal 80 %). Every probe timed out, and each restart cost more CPU: a loop. Look at the machine before the app; one rollout at a time |
| The log of the "new" smoke test was the old one | a Job keeps its name between runs: check its creation time before trusting its log |
| We wrote "delete a file from `apps/` and the app goes away" | wrong without the `resources-finalizer`: only the Application object goes, its pods and data keep running, unmanaged |

## The 30-second explanation

"Setu deploys with GitOps. CI builds and scans an image, then commits its SHA to a separate gitops repo. Argo CD in
the cluster sees the commit and syncs: secrets first, then the migration as a Sync hook, then the pods, then a smoke
test through the gateway. Secrets live in Git encrypted with Sealed Secrets, and cert-manager issues and renews the
HTTPS certificate from our own CA. Staging updates on every merge; prod only through a promotion PR that copies
staging's tested SHA. Drift is undone in seconds, and a rollback is a git revert."

## Interview questions

1. **Push vs pull deployment?** Push: CI/people run `kubectl`/`helm` against the cluster (needs cluster credentials
   outside). Pull (GitOps): an agent in the cluster reads Git and applies; credentials stay inside; Git is the audit log.
2. **What does self-heal do, and when would you turn it off?** Reverts manual changes to match Git. Off while
   debugging live (or use a sync window), because it undoes your experiment within seconds.
3. **Why a separate gitops repo?** Deploy commits would trigger the full CI and fight the `main` ruleset; deploy
   history stays clean; CI gets write access to one small repo only.
4. **How do you order resources in Argo CD?** Phases (PreSync/Sync/PostSync) and sync waves; Argo waits for health
   per wave. Helm hooks map to Argo hooks; Argo's annotations win.
5. **Why can't Sealed Secrets alone handle a new cluster?** The private key is per cluster; back it up (and restore
   before the controller starts) or re-seal everything.
6. **Sealed Secrets vs External Secrets Operator vs SOPS?** Sealed: encrypted objects in Git, key in-cluster, no
   external service. ESO: Git holds references, values live in a vault (Key Vault, Phase 18). SOPS: encrypted files,
   decrypted by a plugin/CI with KMS/age keys.
7. **What does cert-manager do that a script doesn't?** Declarative certificates, automatic renewal, a key rotation
   policy, and issuers you can swap (CA → Let's Encrypt) without touching the apps.
8. **Why a smoke test if Argo says Healthy?** Health is per object; the smoke test checks the user path through the
   gateway (we proved it: Healthy app, failed smoke test).
9. **Why no automatic rollback?** Migrations are one-way; old code on a new schema must be a decision. Expand →
   migrate → contract keeps old and new code compatible so a revert is safe.
10. **Why is re-running Django migrations after a failure safe?** Each migration is recorded in `django_migrations`
    only after it succeeds; on PostgreSQL a failed migration's transaction is rolled back; a re-run skips the
    recorded ones.
11. **How does prod get a new version?** Promotion PR copying staging's SHA (same bytes, already tested); merge =
    deploy; revert = rollback.
12. **How would you rebuild everything on a new server?** `make cluster` → restore the sealing key + CA → new IP in
    `setu-gitops` → `make argocd`. Measured: platform + staging from Git in ~2.5–9 min after Argo CD starts.

## Commands

```bash
# WSL, from ~/setu (export SETU_NODE_IP=<ip>; export SETU_SSH_KEY=~/.ssh/setu_k3s)
make cluster && make cluster-check        # k3s + gateway, idempotent
make sealing-key-restore                   # BEFORE argocd, on a new server
make argocd                                # Argo CD + root app; the rest comes from setu-gitops
make argocd-password; make argocd-ui       # UI at http://localhost:8080 (Ctrl+C to close the tunnel)
make sealing-cert; make seal ENV=staging   # (re)seal after changing deploy/helm/secrets/<env>.yaml
make sealing-key-backup                    # after the controller's key changes (renewal is off)

# on the server (ssh -i $SETU_SSH_KEY ubuntu@$SETU_NODE_IP; export KUBECONFIG=~/.kube/config)
kubectl -n argocd get applications
kubectl -n staging logs job/setu-smoke-test
kubectl -n argocd exec argocd-application-controller-0 -- argocd app get argocd/setu-staging --core
kubectl -n argocd exec argocd-application-controller-0 -- argocd app terminate-op argocd/setu-staging --core
```
