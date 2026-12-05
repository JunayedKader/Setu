# Phase 13: a server and a k3s cluster, built by Ansible

What this phase built, in plain words, and what you should be able to explain afterwards.

**The result:** one command (`make cluster`) turns a fresh Ubuntu server on AWS EC2 into a hardened, single-node
Kubernetes cluster (k3s), and copies the access file to the laptop so `kubectl` works from there. Running the same
command again changes nothing (`make cluster-check` proves it).

Files: `deploy/ansible/` (`ansible.cfg`, `inventory/hosts.yml`, `requirements.yml`, `site.yml`, roles `base`,
`k3s`, `kubeconfig`), `Makefile` (`cluster`, `cluster-check`, `ansible-lint`), `.github/workflows/ci.yml`
(job `ansible-lint`).

---

## 1. Kubernetes and k3s

**Analogy:** Docker Compose is you running a small shop yourself. Kubernetes is a manager you hand a written
description to ("always 3 cashiers, always 1 guard"); the manager watches all day and fixes things on their own: a
cashier leaves, a new one is hired; a till breaks, the cashier moves to another.

- **Desired state:** you describe what should exist (YAML); Kubernetes keeps comparing it with what *does* exist
  and fixes the difference. That loop is called **reconciliation**.
- **Control plane:** the "manager" part: the API server (everything talks to it, `kubectl` included, on port 6443),
  the scheduler (decides which machine runs a pod), the controllers (the fix-the-difference loops) and a database
  of the desired state.
- **Node:** a machine that runs workloads. Its agent, the **kubelet**, starts and watches containers through a
  container runtime (**containerd**).
- **Pod:** the smallest thing Kubernetes runs: one or more containers sharing an IP address.
- **Service:** a stable name and virtual IP in front of a changing group of pods.

**k8s** is short for Kubernetes (k + 8 letters + s). **k3s** is a lightweight Kubernetes from Rancher (SUSE): the
name is a joke ("half the size"). It's certified Kubernetes, so `kubectl`, Helm and YAML work the same as on
AKS (Phase 18), but:
- one ~70 MB binary instead of many separately installed components; SQLite instead of etcd on a single server;
- batteries included: **Traefik** (web entry point), **ServiceLB** (`type: LoadBalancer` on a plain VM),
  **local-path** storage (PersistentVolumes as folders on the node's disk), **metrics-server**, **CoreDNS**.

Setu runs a **single-node** cluster: one machine is both control plane and worker. Enough to learn on; a real
production cluster has 3 control-plane nodes so it survives losing one.

## 2. Ansible

**Analogy:** a written checklist for setting up a server, which a robot follows exactly the same way every time,
and which also tells you which items were already done.

- **Control node:** where Ansible runs (WSL on the laptop). **Managed node:** the server (EC2).
- **Agentless:** nothing is installed on the server. Ansible logs in over **SSH**, sends a small Python program for
  each step, runs it with the server's own Python, and removes it. So the server needs only SSH and Python, which
  Ubuntu has.
- **Inventory** (`inventory/hosts.yml`): the servers and their **groups** (`k3s_servers`).
- **Playbook** (`site.yml`): which groups get which roles. **Play** = one "these hosts, these roles" block.
- **Role:** a folder for one job: `tasks/` (the steps), `handlers/`, `templates/` (files with `{{ variables }}`),
  `files/` (copied as-is), `defaults/` (variables you can override).
- **Task:** one step, using one **module** (`apt`, `template`, `ufw`, `service`, ...).
- **Facts:** what Ansible learns about the server at the start ("Gathering Facts": OS, IPs, ...).
- **become: true:** run tasks with sudo (we log in as `ubuntu`, not root).
- **delegate_to: localhost:** run this one task on the laptop instead of the server (saving the kubeconfig).
- **Collection:** a package of extra modules. ansible-core only has `ansible.builtin`; `ufw` and `timezone` come from
  `community.general`, pinned in `requirements.yml`.

## 3. Idempotency, handlers, dry runs, drift

**Idempotent** = running it once or ten times gives the same result. Modules make this possible because they
describe a *state*, not an *action*: `apt: name=ufw state=present` means "ufw must be installed". Already
installed → `ok` (nothing done). Missing → install it → `changed`.

- **The proof:** run twice; the second run's recap must say `changed=0`. `make cluster-check` fails otherwise.
- **`command` tasks can't check anything**, so the roles avoid them; where one is needed (reading the k3s version),
  `changed_when: false` tells Ansible it never changes anything.
- **Handler:** a task that runs only when another task *notifies* it, i.e. only when something actually changed,
  and only once, at the end. SSH is reloaded only when its config file changed; k3s is restarted only when its
  config changed.
- **Dry run:** `ansible-playbook site.yml --check --diff` shows what *would* change, line by line, and changes
  nothing. Gotcha found in this phase: in check mode Ansible *skips* `command` tasks (it can't know what they do), so
  read-only commands need `check_mode: false` or the tasks after them get no answer.
- **Drift:** someone changes the server by hand. Tested on purpose: `secrets-encryption: true` was changed to
  `false` on the server; the next run showed `-false / +true`, put it back and restarted k3s. **The repo is the
  truth; the server is made to match it.**

## 4. Hardening Ubuntu (role `base`)

| What | How | Why |
|---|---|---|
| SSH keys only, no root login, only `ubuntu` | drop-in `/etc/ssh/sshd_config.d/10-setu-hardening.conf` | Passwords can be guessed; root login skips the sudo log |
| Check before reload | handler runs `sshd -t`, then `reload` | A typo stops the play before it can lock you out |
| Firewall (ufw) | deny incoming by default; SSH `limit` (rate-limited) | Anything not listed is closed |
| fail2ban | bans an IP after 5 failed SSH logins in 10 min, for 1 h | Brute-force brake |
| Automatic security updates | `unattended-upgrades`, daily, no automatic reboot | Patches land without anyone remembering |
| Timezone | `Asia/Dhaka` | Logs read in local time (the app stores UTC anyway) |

- **Drop-in instead of editing `sshd_config`:** our settings live in a file only we own; Ubuntu updates can replace
  the main file. sshd keeps the **first** value it reads and reads drop-ins in name order, so `10-` beats Ubuntu's
  `60-cloudimg-settings.conf`.
- **Firewall order matters:** allow SSH *before* turning ufw on, or it cuts the connection Ansible is using.
- **No `apt upgrade` task:** new updates appear daily, so it would report `changed` almost every run and break the
  idempotency check. unattended-upgrades does the patching.
- **Defense in depth:** two firewalls, the AWS security group (outside the machine) and ufw (inside). If one is
  misconfigured, the other still protects.

## 5. Installing k3s (role `k3s`)

- **Pinned:** `k3s_version: v1.37.2+k3s1`. The install script is downloaded from that release's git tag, not from
  `https://get.k3s.io` (always the newest script). The script checks the k3s binary's SHA-256 before installing.
  We don't use `curl … | sh`: that runs whatever the server sends that day.
- **Installer runs only when needed:** a read-only task reads `k3s --version`; the installer runs only if the pinned
  version isn't the installed one. **Upgrading = change one line, re-run.**
- **Config file before install** (`/etc/rancher/k3s/config.yaml`): k3s reads it on its first start.
  - `secrets-encryption: true`: Kubernetes Secrets are encrypted in k3s's database (otherwise only base64). Must be
    on from the first start; turning it on later needs a key-rotation procedure.
  - `tls-san: [<public IP>]`: the API certificate must name the address kubectl connects to, or kubectl refuses it.
  - `node-name: setu-k3s` instead of the EC2 hostname (`ip-172-31-…`, different on every instance).
  - `cluster-cidr` 10.42.0.0/16 (pod IPs) and `service-cidr` 10.43.0.0/16 (Service IPs), written out because the
    firewall rules must match them.
- **Firewall holes, also before install:** 6443 (API) and *from* the two cluster networks. Without them ufw blocks
  pods talking to each other and to the API: CoreDNS and metrics-server crash-loop.
- **Wait for Ready:** `until` + `retries` asks every 5 s (up to 2.5 min) until the node reports `Ready=True`.
- **No restart right after install:** the handler skips itself when the installer just ran; a second restart only
  interrupted the system pods while they were starting.

Normal after a fresh install: `helm-install-traefik` shows 1–2 restarts. It's a one-shot job that retries until
the Traefik definitions (CRDs) installed by the `-crd` job are registered, then shows `Completed`.

## 6. kubeconfig (role `kubeconfig`)

A **kubeconfig** has three parts: **cluster** (API address + the CA certificate to trust it), **user** (a client
certificate + key proving who you are), and **context** (which user talks to which cluster). The role reads the one
k3s wrote (`slurp`), changes the server address from `127.0.0.1` (on the laptop that means the laptop) to the
public IP, renames `default` to `setu-k3s`, and saves it as `~/.kube/setu-k3s.yaml` with mode 0600.

- It's the **cluster-admin** credential: whoever has the file controls the cluster. It never goes into the repo;
  `no_log: true` keeps the key out of Ansible's output (and out of `--diff`).
- A separate file, used with `export KUBECONFIG=~/.kube/setu-k3s.yaml`, instead of merging into `~/.kube/config`:
  one wrong `use-context` can't point commands at the wrong cluster.
- kubectl must be within one minor version of the server: kubectl v1.37.3 for k3s v1.37.2.

## 7. The server: AWS EC2

The plan said "local VM"; the owner chose EC2 instead. Ansible doesn't care: it only needs an Ubuntu machine it can
SSH into, so the same playbook works on a laptop VM, EC2 or an Azure VM.

- **Key pair:** made in WSL (`ssh-keygen -t ed25519`); only the **public** half was imported into AWS. The public key
  is the lock (safe to share); the private key never leaves the laptop. (Letting AWS generate a `.pem` means the
  private key was made elsewhere and downloaded.)
- **Security group `setu-k3s-sg`:** 22 and 6443 from the owner's IP only (`/32` = one address). Web ports open in
  Phase 14. Even with keys only, SSH open to the world gets attacked through SSH bugs and fills logs with bots.
- **t3.medium, credit specification Standard:** t3 runs on CPU credits; "Unlimited" silently bills extra when the
  CPU stays busy, "Standard" slows down instead.
- **Public IP changes** on every stop/start, so the inventory reads it from `SETU_NODE_IP`. After a change: re-run
  `make cluster`; it updates `tls-san` (k3s reissues the certificate) and the kubeconfig.
- **Instance metadata (IMDSv2):** from inside the instance, `169.254.169.254` answers questions about itself
  (security groups, region). v2 needs a short-lived token first, which blocks tricking an app into reading it.
- **Cost:** a budget alert first; stop or terminate the instance when not in use. Region us-east-1 (N. Virginia):
  ~250 ms per round trip from Dhaka, so a run takes 1.5–2.5 minutes.

## 8. Things that broke, and what they taught

| Symptom | Cause | Lesson |
|---|---|---|
| `Host key verification failed` (ssh-askpass) | Ansible can't type "yes" to an unknown fingerprint | Never turn host key checking off; `StrictHostKeyChecking=accept-new` trusts a *new* server once but still refuses a *changed* one |
| `No inventory was parsed` | Ran from `~`, not `deploy/ansible` | `ansible.cfg` is read from the current folder |
| (would happen) config ignored | Ansible ignores `ansible.cfg` in a world-writable folder; `/mnt/d` looks world-writable from WSL | Run from the WSL copy (`~/setu`) |
| Dry run waited 2.5 min, then failed | `--check` skips `command` tasks | `check_mode: false` on read-only commands |
| System pods restarted twice on install | Handler restarted k3s right after the installer started it | Skip the handler when the installer just ran |
| `kubectl: command not found` | `/usr/local/bin/kubectl` was Docker Desktop's link, gone when it's off | Install a pinned, checksum-verified kubectl into `~/.local/bin` |
| Network `ping` answered although the SG had "only 22 and 6443" | A rule is broader than its label suggests (still from the owner's IP only) | Read the rule *type* column, not just the ports |

## 9. Decisions and trade-offs

| Decision | Why | Alternative not taken |
|---|---|---|
| EC2 instead of a local VM | Owner's choice: laptop RAM is tight (15 GB), and real cloud networking (SG, IPs) | Multipass/Hyper-V or VMware (free, local) |
| Ansible from WSL, ansible-core pinned (uv tool) | Ansible has no Windows control node; same version for everyone | The big `ansible` package (~100 collections, can't see what's used) |
| Our own 3 roles | Every line explainable | `k3s-ansible` collection; `devsec.hardening` (black boxes) |
| k3s pinned + config file + script from the release tag | Upgrades are one line; settings visible in `--diff` | `curl get.k3s.io \| sh`; flags in the systemd unit |
| Keep Traefik, ServiceLB, local-path, metrics-server | Phase 14 uses Traefik with the Gateway API | Install ingress-nginx (retired) |
| ufw + SG, fail2ban, unattended-upgrades, no auto-reboot | Defense in depth; a reboot is the owner's call | One firewall only; CIS benchmark (Phase 17, kube-bench) |
| Separate kubeconfig file | No wrong-cluster accidents | Merge into `~/.kube/config` |
| IP from an env var, no Elastic IP | Elastic IPs cost money while stopped; re-running is a good test | Elastic IP |
| CI: ansible-lint (production profile), no Molecule | Fast, catches non-idempotent patterns; the real proof is `make cluster-check` | Molecule (throwaway VM per run; k3s doesn't run in a plain container) |

---

## The 30-second explanation

"The cluster is built by an Ansible playbook with three roles. `base` hardens Ubuntu: SSH keys only and no root,
ufw denying everything but SSH, fail2ban, automatic security updates. `k3s` installs a pinned k3s release from a
config file, with secrets encryption on, opens only the ports and internal networks k3s needs, and waits until the
node is Ready. `kubeconfig` copies the admin access to my laptop, pointed at the server's public IP. Every task
describes a state, so a second run changes nothing; `make cluster-check` fails the build if it does, and CI lints
the roles with ansible-lint's production profile. I tested it on a brand-new EC2 instance: one command, two and a
half minutes, working cluster."

## Interview questions

**What does "agentless" mean for Ansible, and what does the server need?**
Nothing is installed on the server; Ansible connects over SSH and runs small Python programs there. The server needs
SSH access and Python.

**What is idempotency and how do you prove it?**
Running the playbook again gives the same result and changes nothing. Run it twice; the second recap must say
`changed=0`. Modules check the current state before acting; raw shell commands don't, so they're avoided or marked
`changed_when`.

**Why a handler for reloading SSH instead of a normal task?**
A handler runs only when the file it watches changed, and once at the end. A normal task would reload SSH on every
run (and always report `changed`).

**How do you avoid locking yourself out when hardening SSH or the firewall?**
Validate the SSH config (`sshd -t`) before reloading, use reload (keeps the open connection), allow SSH in ufw before
enabling it, and keep a second session open the first time.

**Why write the k3s config and firewall rules before installing?**
k3s reads its config on its first start (secrets encryption can't simply be switched on later), and pod traffic
must already be allowed or CoreDNS crash-loops.

**Why not `curl -sfL https://get.k3s.io | sh -`?**
It runs whatever script the server sends today, unpinned and unreviewed. We download the script from the pinned
release tag, and it verifies the binary's checksum.

**Why is `tls-san` needed?**
The API server's certificate lists the names/IPs it's valid for. kubectl on the laptop connects to the public IP; if
that IP isn't in the certificate, kubectl refuses the connection.

**What's in a kubeconfig, and how do you protect it?**
Cluster (address + CA), user (client cert + key), context (which user on which cluster). This one is cluster-admin:
mode 0600, outside the repo, `no_log` in Ansible.

**The security group already limits SSH to your IP. Why also ufw and fail2ban?**
Defense in depth: if the security group is opened by mistake, the server still protects itself. Each layer covers
the other's mistakes.

**What happens when the EC2 public IP changes?**
Set `SETU_NODE_IP` to the new address and re-run `make cluster`. The template changes `tls-san`, the handler
restarts k3s (new certificate), and the kubeconfig is rewritten. Everything else reports `ok`.

**Monolith or microservices?** (asked along the way)
Setu is a modular monolith. Docker and Kubernetes are packaging and runtime, not architecture: a monolith on
Kubernetes is still a monolith. The split comes in Phase 19.

## Commands

```bash
# once, in WSL
uv tool install ansible-core==2.22.1
ssh-keygen -t ed25519 -f ~/.ssh/setu_ec2 -C setu-ec2      # import the .pub into AWS as key pair "setu-ec2"

# every session (run from the WSL copy, not /mnt/d)
export SETU_NODE_IP=<public IPv4>
cd ~/setu
make cluster            # build or repair the cluster (safe to re-run)
make cluster-check      # second run; fails unless changed=0
make ansible-lint       # same lint as CI

# inside deploy/ansible
ansible-inventory --graph                 # what Ansible thinks the inventory is
ansible k3s_servers -m ping               # SSH + Python check (not ICMP)
ansible-playbook site.yml --check --diff  # dry run: what WOULD change

# use the cluster from the laptop
export KUBECONFIG=~/.kube/setu-k3s.yaml
kubectl get nodes -o wide
kubectl get pods -A
```
