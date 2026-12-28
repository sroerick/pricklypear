# Pricklypear OS

[![Platform: Linux x86-64](https://img.shields.io/badge/platform-linux%20x86__64-0ea5e9?style=flat-square)](#quick-start-docker)
[![Docker Ready](https://img.shields.io/badge/docker-compose%20ready-2496ed?style=flat-square&logo=docker&logoColor=white)](#quick-start-docker)
[![Built on Tuna](https://img.shields.io/badge/built%20on-Tuna%20%2F%20TCVM-10b981?style=flat-square)](https://github.com/sroerick/tuna)
[![License: Source-Available](https://img.shields.io/badge/license-Source--Available%20(No%20AI%20Training)-f59e0b?style=flat-square)](LICENSE)

**Pricklypear OS** is a minimal, self-hosted agentic web OS built on [Tuna](https://github.com/sroerick/tuna) and Barry Jay's Tree Calculus VM (`tcvm`). It combines a live in-VM compiler, a content-addressed storage (CAS) habitat, a Miller-column **Filmstrip** shell, and **Erde** — a capability-separated AI agent runtime with an X25519 sealed-box key vault.

```mermaid
flowchart LR
  User["Browser / Client"] -->|"HTTP / HTMX"| Web["pricklypear container<br/>tcvm serve (--authority data)<br/>caps: [store] ONLY"]
  Web -->|"CAS read/write<br/>(ciphertext only)"| Store[("Shared CAS Store<br/>/data/store")]
  Worker["erde-worker container<br/>tcvm call (--authority worker)<br/>caps: [store, http, compile, image]"] -->|"Drains pending threads"| Store
  Vault[("Isolated Secrets Volume<br/>/secrets/vault.key (0600)")] -->|"Sole reader"| Worker
  Worker -->|"Law-2 $VAULT<br/>scrubbed HTTP"| LLM["LLM Providers"]
```

---

## What's Inside the Minimal Base

1. **Tree Calculus VM + In-VM Compiler (`tcvm` + `core/compiler`)**
   - 293 KB self-hosted static x86-64 ELF VM with BEAM-style actors, 4-primitive CAS store (`store.*`), live `tuna.compile` (ML & Lisp), fuel-bounded `tree.step`, and zero-rebuild `image.resolve`.
2. **Thin Habitat Kernel (`pp_os_runtime` + `tcvm_pricklypear`)**
   - HTTP/HTMX router, multi-user auth/sessions/invites, per-user `<user>/personal` CAS code branches, `/repl`, `/api/eval`, `/api/compile` (persistent live web handlers at `/live/<user>/<def>`), dynamic package/app runner (`/os`, `/packages`, `/api/call`, `/apps/<name>`), JSON-RPC 2.0 (`/rpc`), CAS sync (`/api/sync/*`), and `/.well-known/agent.json`.
3. **Filmstrip Shell (`/`)**
   - Miller-column multi-pane workspace, left rail, virtual desktops, keyboard hotkeys, and atomic HTMX OOB swaps.
4. **Capability-Separated Erde Agent Runtime (`/erde` + `/profile`)**
   - **Web (`pricklypear` container):** holds `caps [store]` and only the X25519 **public** key. Plaintext API keys never touch the web process or CAS disk.
   - **Worker (`erde-worker` container):** isolated user & secrets volume holding `vault.key` (`0600`) and optional host fallback keys (`TCVM_VAULT_*`). Unseals user keys in memory only for Law-2 `$VAULT` LLM calls.

Everything else ships as **opt-in `.tpack` bundles** or **opt-in Docker Compose profiles**.

---

## Quick Start (Docker)

> **Platform note:** `tcvm` is a static Linux `x86_64` binary. On Apple Silicon Macs, Docker Desktop / OrbStack runs `platform: linux/amd64` automatically via Rosetta.

```sh
cp .env.example .env
docker compose up -d
docker compose logs pricklypear   # prints the generated admin password on first boot
```

Open **`http://localhost:8080`** and sign in with `admin` and the generated password (or set `PP_ADMIN_PASS` in `.env` beforehand).

### Opt-In Automatic HTTPS (`--profile tls`)

Set `PP_DOMAIN=pricklypear.example.com` in `.env` and start Caddy with automatic Let's Encrypt TLS:

```sh
docker compose --profile tls up -d
```

### Opt-In Pure-Tuna Showcase Suite (`--profile showcase`)

Add the 5 standalone pure-Tuna showcase apps (**Office**, **Git Forge**, **Webmail/JMAP**, **Music**, and **BitTorrent**), auth-gated behind Caddy `forward_auth`:

```sh
docker compose --profile showcase up -d
```

| App | Local Port (via Caddy `forward_auth`) | Description |
| --- | --- | --- |
| **Pricklypear OS** | `:8080` (or `:80` / `:443`) | Filmstrip shell, REPL, Erde agents, dynamic apps |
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

You can also pre-install catalog packages automatically on startup via `.env`:

```sh
PP_INSTALL_PACKAGES=pp_app_inspector,tcvm_lang_forth,tcvm_lang_jq
```

---

## Building from Source (Local Dev)

Requires a local [Tuna](https://github.com/sroerick/tuna) SDK (`TUNA_NATIVE=/path/to/tuna`):

```sh
./scripts/pricklypear-os build        # pack & verify OS .tpack bundles
./scripts/pricklypear-os test         # run full integration + vault isolation suite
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
