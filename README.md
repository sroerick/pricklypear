# Pricklypear

[![Platform: Linux x86-64](https://img.shields.io/badge/platform-linux%20x86__64-0ea5e9?style=flat-square)](#quick-start-docker)
[![Docker Ready](https://img.shields.io/badge/docker-compose%20ready-2496ed?style=flat-square&logo=docker&logoColor=white)](#quick-start-docker)
[![Built on Tuna](https://img.shields.io/badge/built%20on-Tuna%20%2F%20TCVM-10b981?style=flat-square)](https://github.com/sroerick/tuna)
[![License: Source-Available](https://img.shields.io/badge/license-Source--Available%20(No%20AI%20Training)-f59e0b?style=flat-square)](LICENSE)

**Self-hosted Pi + Roam on a better architecture — a personal knowledge workspace and agentic OS that can edit itself.**

Get a rose-tree outliner (`/notes`), a Niri-style **Filmstrip** workspace (`/`), CAS-native **Sync, Time-Travel & 3-Way Merge** (`/sync`), multi-user accounts with 1-click invite links (`/users`), and **Horse** — a capability-separated AI agent that reads/writes your Roam graph and compiles + self-tests new persistent web apps live into your running OS at `/live/<you>/<app>` with zero restarts.

---

## Install in 10 Seconds

### Option 1 — Tell Your Agent
Paste this into Claude Code, Codex, Antigravity, Cursor, or OpenCode:

> `Read https://pricklypear.rocks/llms.txt and install Pricklypear OS locally on my machine (using https://pricklypear.rocks/install.sh for Docker, or the 19 MB single-file binary on Linux), verify it's healthy, and give me the login URL and admin password.`

### Option 2 — One-Line Docker Install (macOS, Linux, Windows WSL2)
```sh
curl -fsSL https://pricklypear.rocks/install.sh | sh
```
Boots Pricklypear on **`http://127.0.0.1:8080`** and prints your generated `admin` password. Pass `--domain example.com` for automatic Let's Encrypt HTTPS or `--showcase` for the 5 pure-Tuna showcase apps.

### Option 3 — 19 MB Single-File Binary (Linux, No Docker)
```sh
curl -fsSL https://pricklypear.rocks/download/pricklypear-linux-x86_64 -o pricklypear && chmod +x pricklypear && ./pricklypear
```
Zero external database, no Node, no Electron — auto-opens your browser with a single-use loopback login token. *(On Linux `aarch64`, installs cleanly with `qemu-user-static` / `box64`.)*

---

```mermaid
flowchart LR
  User["Browser / Multi-User"] -->|"Studio (Notes + Live Apps + Horse)"| Web["pricklypear container (38 MB)<br/>tcvm serve (--authority data)<br/>caps: [store] ONLY · X25519 pubkey"]
  Web -->|"CAS trees<br/>(notes, live apps, ciphertext)"| Store[("Shared CAS Store<br/>/data/store")]
  Worker["horse-worker container (58 MB)<br/>tcvm call (--authority worker)<br/>caps: [store, http, compile, image]"] -->|"Notes + Tuna compile + live_test"| Store
  Vault[("Isolated Secrets Volume<br/>/secrets/vault.key (0600)")] -->|"Sole reader"| Worker
  Worker -->|"Law-2 $VAULT<br/>scrubbed HTTP"| LLM["LLM Providers"]
```

---

## Why This Architecture?

Most "AI workspace / PKM" stacks bolt Electron, Node, Postgres, Redis, and raw API keys in `.env` together. Pricklypear is built from scratch on [Tuna](https://github.com/sroerick/tuna) and Barry Jay's Tree Calculus VM (`tcvm`):

1. **Roam Outliner in Content-Addressed Trees (`/notes`)**
   - Multi-document rose-tree outlines with folding, `TODO`/`DONE` states, `#tags`, and immutable CAS history — stored directly in a 300 KB static x86-64 VM (`tcvm`) with zero external database.
2. **Pi-Style Self-Extending OS (`/`, `/repl`, `/browser`, `/live/<user>/<app>`)**
   - Drops you into the **Filmstrip OS** shell with your Roam notes, live apps, Smalltalk System Browser (`/browser`), and **Horse** side-by-side.
   - Horse ships with 17 built-in tools (`docs_read`, `image_browse`, `notes_*`, `tuna_compile`, `live_test`, `live_list`, `live_delete`, `app_install`, `open_pane`, `tuna_eval`, `cas_get`, etc.) and auto-binds `core/std` + `core/json` so it compiles, tests, and mounts persistent TEA web apps at `/live/<user>/<app>` with zero restarts.
   - **CAS Sync, Time-Travel & 3-Way Merge (`/sync`):** Download a 19 MB pre-paired personal binary of just your workspace, work offline, time-travel both state & UI code, Push & Promote to your own server, and visually 3-way merge diverged apps.
   - Extend the OS further at runtime with opt-in `.tpack` bundles without rebuilding.
3. **True Multi-User Isolation (`/users`, `/invites/redeem`)**
   - Admins mint 1-click invite links (`/invites/redeem?token=...`).
   - Every user gets their own isolated `/notes` graph, `<user>/personal` code branch, `/live/<user>/*` app namespace, Horse thread, and X25519 sealed key vault — enforced at the VM capability layer.
4. **Capability-Separated Secret Vault (`/profile`)**
   - The public web container (`38 MB`) holds `caps [store]` and **only the X25519 public key** — plaintext API keys never touch CAS disk or the web process.
   - Only the isolated `horse-worker` container (`58 MB`) owns `/secrets/vault.key` (`0600`), unsealing keys in memory solely for Law-2 `$VAULT` scrubbed LLM calls.

---

## Quick Start (Docker)

> **Platform note:** `tcvm` is a static Linux `x86_64` binary. On Apple Silicon Macs, Docker Desktop / OrbStack runs `platform: linux/amd64` automatically via Rosetta.

```sh
git clone https://github.com/sroerick/pricklypear.git
cd pricklypear
cp .env.example .env
docker compose up -d
docker compose logs pricklypear   # prints the generated admin password on first boot
```

1. Open **`http://localhost:8080`** and sign in (`admin` + generated password, or set `PP_ADMIN_PASS` in `.env`).
2. Add a Fireworks / Synthetic / OpenAI / Anthropic / OpenRouter key at **Keys (`/profile`)** (sealed with X25519 and auto-wired to Horse) — or set `TCVM_VAULT_*` in `.env`.
3. Ask Horse in the Studio: *"Build a personal habit tracker app"* or *"Create a daily Roam note"*.
4. Invite friends/teammates at **Users (`/users`)** → **Create Invite Link**.

### Opt-In Automatic HTTPS (`--profile tls`)

Set `PP_DOMAIN=pricklypear.example.com` in `.env` and start Caddy with automatic Let's Encrypt TLS:

```sh
docker compose --profile tls up -d
```

### Opt-In Pure-Tuna Showcase Suite (`--profile showcase`)

Add the 5 standalone pure-Tuna showcase apps (**Office**, **Git Forge**, **Webmail/JMAP**, **Music**, and **BitTorrent**), auth-gated behind Caddy `forward_auth` (viewable in the Filmstrip Showcase at `/review`):

```sh
docker compose --profile showcase up -d
```

| App | Local Port (via Caddy `forward_auth`) | Description |
| --- | --- | --- |
| **Pricklypear Studio** | `:8080` (or `:80` / `:443`) | Pi + Roam workspace: Notes, Horse, live self-built apps, multi-user |
| **Tuna Office** | `:8081` | Docs & motion-graphics decks studio |
| **Tuna Forge** | `:8082` | Git forge, commit diffs, pull requests |
| **Tuna Mail** | `:8083` | Clay webmail & JMAP server |
| **Tuna Music** | `:8084` | Audio web player & OpenSubsonic server |
| **Tuna BT** | `:8085` | BitTorrent Web UI, piece map & stack tools |

---

## Installing Opt-In `.tpack` Packages

Install additional pure-Tuna packages into the live CAS image without rebuilding Pricklypear (all user data is preserved):

```sh
# List base, installed, and available catalog packages
docker compose exec pricklypear pp-ctl catalog

# Install an opt-in package (e.g., Forth, jq, SQL planner, Inspector web app)
docker compose exec pricklypear pp-ctl install tcvm_lang_forth
docker compose restart pricklypear
```

Or pre-install catalog packages via `.env`:

```sh
PP_INSTALL_PACKAGES=pp_app_inspector,tcvm_lang_forth,tcvm_lang_jq
```

---

## Building from Source (Local Dev)

Requires a local [Tuna](https://github.com/sroerick/tuna) SDK (`TUNA_NATIVE=/path/to/tuna`):

```sh
./scripts/pricklypear-os build        # pack & verify OS .tpack bundles
./scripts/pricklypear-os test         # run Pi+Roam, Horse tools, multi-user & vault suite
./scripts/build-release.sh            # build dist/pricklypear-os-release.tar.gz
docker compose build                  # build web, worker, and showcase images locally
```

## Bare-Metal Linux Deployment (Systemd + Caddy)

Systemd units and a one-shot Debian/Ubuntu provisioning script are included under [`deploy/`](deploy/):

```sh
sudo ./deploy/provision-linux.sh /path/to/pricklypear-os-release.tar.gz
```

## License

Source-available with **No Unlicensed AI / ML Training** — see [`LICENSE`](LICENSE) for full terms.
