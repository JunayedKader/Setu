# Phase 12: production images and CI/CD

What this phase built, in plain words, and what you should be able to explain afterwards.

**The result:** every merge to `main` produces one container image in GitHub Container Registry (GHCR), named
after the commit it came from, scanned for known vulnerabilities, with a list of everything inside it attached.

Files: `Dockerfile`, `.github/workflows/ci.yml` (jobs `image` and `publish`), `.github/dependabot.yml`,
`.trivyignore`, `Makefile` (`make image`, `make scan`), `gunicorn.conf.py` (control socket off).

---

## 1. Image layers

**Analogy:** an image is a stack of transparent sheets. Each sheet holds what one Dockerfile step changed. Looking
down through the stack you see one filesystem. You can only add sheets, never erase one below.

- **Image:** a read-only snapshot of a filesystem plus settings (user, start command, env).
- **Layer:** the result of one `RUN`, `COPY` or `ADD`.
- **Container:** a running image plus one thin writable layer on top (thrown away with the container).
- **Build cache:** on rebuild, Docker reuses a step's saved layer if the step and its input files didn't change.
  The first changed step and *every step after it* run again.

Two consequences:
1. **Order for speed.** Copy `pyproject.toml` + `uv.lock`, install, *then* copy the code. Code edits then reuse the
   install layer (1 s instead of 2 min). Changing a dependency changes the lock file, so all three steps rerun.
2. **Deleting doesn't shrink.** Installing 200 MB in one step and deleting it in the next only *hides* it; the
   bytes still ship, and scanners (and attackers) still find them.

## 2. `uv.lock`

`pyproject.toml` is the shopping list ("Django 5.2.x"); `uv.lock` is the receipt: the exact version of all 81
packages (including dependencies of dependencies, the *transitive* ones), where each came from, and a hash
(fingerprint) of each file. `uv sync --frozen` installs exactly the receipt, so the laptop, CI and the image all
have the same versions, and a swapped file on the server fails the hash check.

## 3. Multi-stage builds

**Analogy:** a workshop and a showroom. The carpenter builds the chair in a workshop full of tools; the customer
only gets the chair.

- Every `FROM` starts a new, empty stage. The final image contains only the layers of the stage you build.
- `COPY --from=<stage>` is the only bridge. Nothing crosses unless you copy it.
- Setu's stages: `uv` (the uv binary), `base` (Python + env vars), `builder` (installs production packages,
  runs `collectstatic`, compiles `.pyc`), `dev` (all packages, UID 1000, for Compose), `prod` (only the venv, the
  code and the static files).
- **Targets:** `docker build --target dev` stops at `dev`. With no `--target`, Docker builds the **last** stage,
  so `prod` is last: forgetting the flag gives you the safe image, not the one with test tools in it.

Result: `setu:dev` 571 MB on disk (135 MB download) → `prod` 428 MB (99.6 MB). Most of what's left is Debian and
Python.

**Alternative not taken:** a separate `Dockerfile.dev`. Two files repeat the base setup and slowly drift apart.

## 4. Tags and digests

- A **tag** (`python:3.12.16-slim-trixie`) is a name. The publisher can point it at different content tomorrow.
- A **digest** (`sha256:5b5f…`) is a fingerprint of the content. It can never change.
- The Dockerfile pins both: `FROM python:3.12.16-slim-trixie@sha256:…`. Docker uses the digest; the tag is a label
  for humans. Dependabot bumps both together.

**Our own tags:** CI tags each image with the full 40-character git SHA and nothing else. The tag tells you exactly
which code is inside (`git show <sha>`). No `latest`: `latest` means "whatever was pushed last", so two servers
running "latest" can run different code, and you can't tell which. GHCR can't lock a tag, so the `publish` job
checks first and refuses to push a tag that already exists. That makes tags **immutable by rule**.

## 5. Hardening: non-root, read-only, no capabilities

| Setting | Plain words | Where |
|---|---|---|
| `USER 10001:10001` | The app isn't root. Fixed high UID: Kubernetes can enforce it, never clashes with a host user. | Dockerfile |
| code owned by root | The app can read its code but not change it, *even if* someone forgets `--read-only`. Defence in depth. | Dockerfile (no `--chown`) |
| `--read-only` | Whole filesystem locked: an attacker can't drop a script or edit code. | how it's run |
| `--tmpfs /tmp` | One RAM scratch folder (Gunicorn's Prometheus files). | how it's run |
| `--cap-drop ALL` | Removes every Linux capability (small slices of root power). | how it's run |
| `no-new-privileges` | The process can never gain rights later (no setuid tricks). | how it's run |

Kubernetes (Phase 14) sets the same four: `readOnlyRootFilesystem`, an `emptyDir` on `/tmp`,
`capabilities.drop: [ALL]`, `allowPrivilegeEscalation: false`.

Things the read-only filesystem forced:
- `.pyc` files are compiled at build time (`UV_COMPILE_BYTECODE=1`, `compileall`), since Python can't write them.
- Gunicorn 25.1+ opens a control socket in `~/.gunicorn/`; prod has no home directory, so `gunicorn.conf.py` sets
  `control_socket_disable = True` (nothing uses it).
- Beat needs `--schedule /tmp/celerybeat-schedule` (already so in Compose; the Helm chart must keep it).

**Tried on purpose:** without `--tmpfs /tmp` the container stops with
`Read-only file system: '/tmp/setu-prometheus'`. Writing to `/app` or `/` fails with `Read-only file system`.

## 6. Vulnerability scanning (Trivy)

- **CVE:** a public ID for a known security bug in a specific package version (`CVE-2026-124851` in `libzstd1`).
- **Scanner:** reads the list of packages in the image (Debian's package database, Python's `*.dist-info`) and
  looks each version up in vulnerability databases. It doesn't run the code; it matches versions.
- **Severity:** CRITICAL / HIGH / MEDIUM / LOW, from the CVE's score.
- **Fixed vs unfixed:** a finding is *fixed* when a newer version of the package solves it. *Unfixed* means nobody
  has shipped a fix yet, so there's nothing you can upgrade to.

**Setu's gate:** CI fails on a CRITICAL **with a fix** (`--severity CRITICAL --ignore-unfixed --exit-code 1`).
HIGH and unfixed findings are printed in a report that doesn't fail. Why: failing on unfixable findings would
block every merge with nothing you could do about it, and people learn to ignore a gate that's always red.
Exceptions go in `.trivyignore`, with a reason and an expiry date, in a PR.

First scan (2026-12-02): 0 CRITICAL; 54 HIGH, 53 of them with no fix yet (Debian). The one with a fix is
`libzstd1` (fixed in Debian's `deb13u1`); it disappears when the official Python image is rebuilt and Dependabot
bumps the digest.

**How Trivy runs:** a pinned container (version + digest), reading the image as a tar file (`docker save`) mounted
read-only. Not `trivy-action` (one less third-party action in the supply chain), and not the Docker socket (a
scanner with the socket controls Docker on the machine).

## 7. SBOM and provenance

- **SBOM** (software bill of materials): the list of every package in the image with its version, like the
  ingredients label on food. When the next big vulnerability is announced, you check the SBOMs to see which images
  contain the package, without rebuilding or rescanning.
- **Provenance:** a signed-by-the-builder record of *how* the image was made: which repo, commit, workflow and
  build steps.
- Both are created by BuildKit (`sbom: true`, `provenance: mode=max`) and stored **next to the image in GHCR** as
  attestations, so they travel with it. Phase 17 adds cosign signatures and a cluster that only runs verified
  images.

## 8. The pipeline

```
lint ──► test ──► image ──► publish (main only)
                   │         └ log in → refuse existing tag → push SHA tag + SBOM + provenance
                   └ build prod (load) → smoke run, locked down → Trivy gate → Trivy report
gitleaks, pip-audit in parallel
```

- **`image`** runs on every PR and push. The smoke run starts web and a worker from the prod image with the
  Kubernetes lockdown against real Postgres and Redis: migrate, `/readyz`, the home page, one static file through
  WhiteNoise, and the worker's "ready" line.
- **`publish`** runs only after a merge to `main`, and only this job gets `packages: write`. It rebuilds from the
  shared layer cache (every layer is a cache hit, so it's the image that was tested) and pushes.
- **Least privilege:** the workflow's default token can only read. A PR build can never push an image.
- **Login:** `GITHUB_TOKEN`, a token GitHub makes for this one run, which expires when the run ends. No stored
  password.

## 9. Dependabot

Pinning everything makes builds repeatable, but then nothing updates by itself. Dependabot opens PRs weekly
(Monday 09:00 Dhaka) for four ecosystems: `uv` (Python), `github-actions` (the SHAs), `docker` (Dockerfile base
images, tag + digest) and `docker-compose`. Minor and patch bumps are grouped into one PR per ecosystem; majors come
alone. Ignored on purpose: a Python minor (3.12 → 3.13, a stack decision), and Postgres/Redis majors (they need a
data migration plan). CI decides whether an update is safe; the owner merges.

**Alternative not taken:** Renovate (more flexible, but needs a GitHub App or a runner and its own config).

---

## The 30-second explanation

> "Setu's Dockerfile is multi-stage: a builder installs production packages and builds static files, and the
> final image only receives the virtualenv, the code and the static files, so it has no build tools or test tools.
> It runs as a fixed non-root UID, the code is owned by root, and it's tested with a read-only root filesystem and
> all capabilities dropped, the same settings the Kubernetes pods use. Base images are pinned by digest. In CI,
> every PR builds that image, smoke-runs it locked down against real Postgres and Redis, and Trivy fails the build
> on any critical vulnerability that has a fix. After a merge, a separate job with the only push permission pushes
> it to GHCR tagged with the full commit SHA, refuses to overwrite an existing tag, and attaches an SBOM and
> provenance. Dependabot keeps every pin up to date through PRs that go through the same gates."

## Interview questions

1. **Why multi-stage?** Build tools and dev packages stay in the builder stage; the final image gets only what it
   needs to run. Smaller download, fewer packages for a scanner to flag or an attacker to use.
2. **Why not `latest`?** It's a moving name: you can't tell which code runs, two nodes can pull different images,
   and rollback has nothing to point at. A SHA tag maps to exactly one commit.
3. **Tag vs digest?** A tag is a pointer that can be moved; a digest is the hash of the content and can't change.
   Pin by digest for things you consume, tag your own images immutably.
4. **Why `--ignore-unfixed` in the gate?** A gate that fails on things nobody can fix gets ignored or removed. Fail
   on what's actionable, report the rest, and record exceptions with an expiry.
5. **Read-only root filesystem: what breaks and how do you fix it?** Anything that writes at runtime: `.pyc`
   files (compile at build), temp and metrics files (a tmpfs/emptyDir at `/tmp`), control sockets (turn off or
   move), beat's schedule file (point it at `/tmp`).
6. **Why is the code owned by root if the filesystem is read-only anyway?** Defence in depth: read-only is a
   runtime setting that someone can forget; file ownership is baked into the image.
7. **What is an SBOM for?** Answering "are we affected?" the day a new CVE is announced, and proving what shipped.
8. **How do you make sure the pushed image is the tested one?** Same commit, same Dockerfile and the same layer
   cache, so the push job's build is all cache hits; the push job also only runs after the `image` job passed.
   (A stricter way, for later: push once to a staging tag by digest, then promote that digest.)
9. **Why does only one job get `packages: write`?** Least privilege. PR code (and lint/test) runs without a token
   that can push to the registry.

## Commands

```bash
docker build --target prod -t setu:prod-test .     # build one stage
docker history setu:dev                            # layers and their sizes
docker images setu                                 # sizes
make image && make scan                            # CI's build and Trivy gate, locally
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  --env-file .env -e DJANGO_SETTINGS_MODULE=config.settings.prod setu:prod-local
docker buildx imagetools inspect ghcr.io/junayedkader/setu:<sha>   # a pushed image + attestations
```
