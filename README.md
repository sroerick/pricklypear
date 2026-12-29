# Pricklypear

[![Platform: Linux x86-64](https://img.shields.io/badge/platform-linux%20x86__64-0ea5e9?style=flat-square)](#quick-start-docker)
[![Docker Ready](https://img.shields.io/badge/docker-compose%20ready-2496ed?style=flat-square&logo=docker&logoColor=white)](#quick-start-docker)
[![Built on Tuna](https://img.shields.io/badge/built%20on-Tuna%20%2F%20TCVM-10b981?style=flat-square)](https://github.com/sroerick/tuna)
[![License: Source-Available](https://img.shields.io/badge/license-Source--Available%20(No%20AI%20Training)-f59e0b?style=flat-square)](LICENSE)

**Self-hosted Pi + Roam on a better architecture — a personal knowledge workspace and agentic OS that can edit itself.**

Deploy it on your own hardware in one command (`docker compose up -d`). You get a rose-tree outliner (`/notes`), structured pads (`/pads`), a live 2-pane **Studio** (`/`), multi-user accounts with 1-click invite links (`/users`), and **Horse** — a capability-separated AI agent that can read/write your Roam graph and compile + self-test new persistent web apps live into your running OS at `/live/<you>/<app>` with zero restarts.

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

1. **Roam Outliner in Content-Addressed Trees (`/notes`, `/pads`)**
   - Multi-document rose-tree outlines with folding, `TODO`/`DONE` states, `#tags`, and immutable CAS history — stored directly in a 293 KB static x86-64 VM (`tcvm`) with zero external database.
2. **Pi-Style Self-Extending OS (`/`, `/repl`, `/live/<user>/<app>`)**
   - Welcome screen drops you into the **Pi + Roam Studio**: your Roam canvas on the left and **Horse** on the right asking *"What do you want to create?"*
   - Horse ships with 10 built-in tools (`notes_list`, `notes_read`, `notes_write`, `tuna_compile`, `live_test`, `live_list`, `tuna_eval`, `image_defs`, `image_call`, `cas_get`) and a built-in Tuna App-Building Protocol: it compiles your app, executes a simulated GET/POST via `live_test` to verify it works, and mounts it immediately at `/live/<user>/<app>`.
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
2. Add an OpenAI / Anthropic / OpenRouter / Synthetic key at **Keys (`/profile`)** (sealed with X25519 and auto-wired to Horse) — or set `TCVM_VAULT_*` in `.env`.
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
