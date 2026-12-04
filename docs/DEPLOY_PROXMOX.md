# Deploying on a Proxmox VE server

Proxmox VE is a hypervisor: the application runs in Docker inside a Linux **virtual machine** on it.
Everything below is for that VM. The Docker part (build, start, CDR, IPDR, backup and restore) was tested on a clean start;
the Proxmox VM itself and access from other computers on your network have not been tested yet.

## 1. The virtual machine

* Ubuntu Server 24.04 LTS (or Debian 12), 4 CPUs, 8 GB RAM, 40 GB disk or more (the backend image is large: it contains PyTorch).
* Install Docker Engine and the Compose plugin (https://docs.docker.com/engine/install/ubuntu/), then `sudo usermod -aG docker $USER`
  and log in again. Also `sudo apt install git`.

## 2. The code (git) and the search model (by hand)

The search model is not in git (`backend/models/` is in `.gitignore`: its main file is 128 MB, and GitHub refuses files over 100 MB).

```bash
git clone <your repository address> case-search
cd case-search
```

From the Windows computer that has the project (PowerShell, from the project folder), copy the model folder to the VM. It belongs inside
the backend folder (`backend/models`):

```powershell
scp -r backend/models <user>@<vm address>:~/case-search/backend/
```

Check on the VM that the model is really there (about 128 MB, not a few bytes):

```bash
ls -lh ~/case-search/backend/models/models--BAAI--bge-small-en-v1.5/snapshots/*/model.safetensors
```

Without it the application starts, but "Similar case search" and the search by meaning fail.

## 2b. Using a zip file instead of git

No code change is needed: the zip is simply the project folder. Make it on Windows with `tar` (built into Windows 10/11), which also
leaves out what the server must not receive (run it in the folder that CONTAINS the project folder, and use the project folder's name):

```powershell
tar -a -c -f case-search.zip --exclude=.git --exclude=node_modules --exclude=.venv --exclude=__pycache__ --exclude=.env --exclude=backups --exclude=.dev-credentials.txt --exclude=dist Project_Log_Analyzer-main
```

(`--exclude=dist` skips only folders named exactly `dist`; the built screens `frontend/ipdr-dist` and `frontend/cdr-dist` stay in.) `backend/models/` is inside the zip, so no extra copy is needed.
Do not make the zip with Windows PowerShell's `Compress-Archive` (version 5.1): it stores `\` in file names and Linux then creates
files named like `backendpp\main.py`. Then:

```bash
scp case-search.zip <user>@<vm address>:~/
ssh <user>@<vm address>
sudo apt install unzip && unzip case-search.zip && cd Project_Log_Analyzer-main
```

Continue with step 3 (`.env`; it is left out of the zip on purpose, so the server gets its own secrets).

## 3. `.env` (never in git: create it on the VM)

```bash
cp .env.example .env
nano .env
```

Replace every `change-me` with a long random value (`python3 -c "import secrets; print(secrets.token_urlsafe(40))"`): `POSTGRES_PASSWORD`,
`JWT_SECRET`, `AUDIT_SECRET`, `IPDR_DB_OWNER_PASSWORD`, `IPDR_DB_APP_PASSWORD`, `IPDR_JWT_SECRET`, `IPDR_EMBED_SECRET`.
Compose refuses to start while one is missing.

So that other computers can open it, set (use the VM's address or name):

```
WEB_BIND=0.0.0.0
SITE_ADDRESS=<vm address or name>
APP_PORT=9000
IPDR_EMBED_ORIGINS=http://<vm address or name>:9000
```

The application serves plain HTTP on that port: fine inside a trusted network, but passwords and case data travel unencrypted.
For HTTPS ask your IT team for a certificate (`deploy/certs`, `deploy/Caddyfile`); not tested here. Open port 9000 in the VM's firewall
(`sudo ufw allow 9000/tcp`). PostgreSQL stays on 127.0.0.1 of the VM.

The case assistant needs Ollama: install it on the VM (or elsewhere) and set `DOCKER_OLLAMA_URL`; without it only the assistant is off.

## 4. Start

```bash
docker compose --profile app up -d --build
docker compose ps          # backend must say (healthy); the first start takes about two minutes
```

Open `http://<vm address>:9000/`. The first start creates the CDR databases and IPDR's internal account by itself.

Create the first login:

```bash
echo 'a-strong-password' | docker compose exec -T backend python -m scripts.create_user admin --role admin --clearance confidential --name "Administrator" --password-stdin
```

## 5. Your existing data: restore from the backup file

The backup file `backups/knighthawk-backup-<time>.zip` holds the data of all applications (cases and judgments, IPDR, CDR),
the uploaded files and the web server's state, with checksums (`SHA256SUMS`). The server creates its own empty database at first start; the restore then fills it.

> **One database.** Since the single-database change (`docs/SINGLE_DATABASE.md`) everything lives in `casesdb`, in schemas
> (`public`, `ipdr`, `cdr`; an older backup has `cdr_d1`, `cdr_contract`, `cdr_audit`, `cdr_d3` instead of `cdr`: the next start moves them into it). Older backups hold five separate databases
> (`casesdb`, `ipdr`, `cdr_d1`, `cdr_audit`, `cdr_d3`): restore them as described below, then run
> `deploy/consolidate-databases.sh` once to move the four extra databases into schemas.

1. Do step 4 first (start the application once, so the databases and logins exist). Wait until `docker compose ps` shows the backend `(healthy)`.
2. Copy the zip to the server and unpack it into the project's `backups` folder:
   `mkdir -p backups && unzip knighthawk-backup-<time>.zip -d backups`  (this creates `backups/<time>/`).
3. Stop the application, test the backup, replace the data, start again (the folder name is the `<time>` above):

```bash
docker compose --profile app stop backend worker web
docker compose --profile backup run --rm backup /deploy/restore.sh check <time>
docker compose --profile backup run --rm backup /deploy/restore.sh apply <time>
docker compose --profile app up -d
```

4. Sign in with a login that was in the backup (the existing users, roles and cases come with it). The login you created in step 4 is replaced.

Notes:
* The restore replaces everything in the five databases and the uploads; run it on a new server, not on one holding data you want to keep.
* The server's `.env` may have its own new secrets: the restored data works with them. Keep the same `MFA_KEY` and `CM_CHECKPOINT_KEY` as the old computer if those were set (two-step verification and audit checkpoints depend on them).
* The backup holds all case data and the password hashes, unencrypted. Move it on an encrypted channel (scp) and delete the copies afterwards.
* To make a new backup on any computer: `docker compose --profile backup run --rm backup` (it writes to `backups/<time>/`).
* Tested: a backup of the running application restored onto a completely new empty installation with different secrets; afterwards the login, all cases, CDR Analysis (three services), IPDR Analysis and the search worked.

## 6. Updating later

```bash
cd ~/case-search && git pull && docker compose --profile app up -d --build
```

Data (database, uploads) is in Docker volumes and survives this. Back up with the command in step 5 before bigger updates.

## 7. Demo: who opens it, and how (open source only)

Everything that runs is open source: Proxmox VE, Ubuntu, Docker, PostgreSQL, Caddy and the application's own packages.
Pick how the audience reaches it:

**A. Everyone is on the same network as the VM (simplest, recommended for a room demo)**
Use step 3's `WEB_BIND=0.0.0.0` and `SITE_ADDRESS=<VM's IP address>`; people open `http://<VM IP>:9000/`. Nothing else is needed.
Give the VM a fixed IP (Proxmox or your router) so the address does not change before the demo.

**B. Some people are elsewhere: a private network (VPN)**
Install WireGuard (fully open source) on the VM and on each viewer's laptop, or Tailscale (open-source clients; its coordination
service is a free hosted one, and Headscale is the fully self-hosted version). Viewers then open `http://<VM's VPN address>:9000/`
(set `SITE_ADDRESS` and `IPDR_EMBED_ORIGINS` to that address). Nothing is exposed to the internet.

**C. Anyone on the internet (only if your organisation allows it for this data)**
Caddy can get a free Let's Encrypt certificate by itself, but needs a domain name pointing at the VM, ports 80 and 443 forwarded to it,
and the site address in `deploy/Caddyfile` changed from `http://...:9000` to the domain name. That edit has not been made or tested;
ask before doing it. Cloudflare Tunnel is not open source (its client is, its service is not) and sends the traffic through Cloudflare.

**For the demo itself**
* Restore your current data (step 5) so the demo cases, CDR and IPDR data look the same as here, rather than starting empty.
* Create a demo login per role you want to show (admin, investigator) as in step 4, and keep the passwords out of the slides.
* Do a full run-through on the VM from a second computer the day before: log in, open a case, open CDR Analysis and IPDR Analysis
  from that case, and search.
* Everything stays on the VM; the demo needs no internet except for the optional case assistant, which needs Ollama.

