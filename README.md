# Pricklypear

[![Built on Tuna](https://img.shields.io/badge/built%20on-Tuna%20%2F%20TCVM-10b981?style=flat-square)](https://github.com/sroerick/tuna)
[![Docker Ready](https://img.shields.io/badge/docker-ready-2496ed?style=flat-square&logo=docker&logoColor=white)](#install)
[![License: Source-Available](https://img.shields.io/badge/license-Source--Available%20(No%20AI%20Training)-f59e0b?style=flat-square)](LICENSE)

**A self-extending personal OS in a single 19 MB binary.**

Ask **Horse** to build an app and it compiles straight into your running OS with zero restarts. Click one button to export your entire workspace — VM, compiler, notes, apps, and data — as a single executable you can run offline, time-travel (data *and* UI code), Push & Promote to your own server, and 3-way merge back to the cloud.

No Postgres. No Node. No Electron. Built from scratch on [Tuna](https://github.com/sroerick/tuna) and Barry Jay's Tree Calculus (`tcvm`).

---

## Install

### Tell Your Agent
Paste this into Claude Code, Codex, Antigravity, Cursor, or OpenCode:

```text
Read https://pricklypear.rocks/llms.txt and install Pricklypear OS locally on my machine (using https://pricklypear.rocks/install.sh for Docker, or the 19 MB single-file binary on Linux), verify it's healthy, and give me the login URL and admin password.
```

### One-Line Docker (macOS, Linux, Windows WSL2)
```sh
curl -fsSL https://pricklypear.rocks/install.sh | sh
```
Boots on **`http://127.0.0.1:8080`** and prints your generated `admin` password. *(Add `--domain you.com` for automatic HTTPS.)*

### 19 MB Single-File Binary (Linux, No Docker)
```sh
curl -fsSL https://pricklypear.rocks/download/pricklypear-linux-x86_64 -o pricklypear && chmod +x pricklypear && ./pricklypear
```
Auto-opens your browser with a single-use loopback login token. *(Works on Linux `aarch64` too via `qemu-user-static` or `box64`.)*

---

## What You Get

- **Live Self-Extending Apps (`/live/<you>/<app>`)** — Ask Horse (*"Build a dark-mode to-do app and pin it to my menu"*). It compiles, runs a sandboxed GET/POST self-test, and mounts the app live in your Filmstrip workspace — zero deploys, zero restarts.
- **Roam-Style Outliner (`/notes`)** — Multi-document rose-tree outlines with folding, `TODO`/`DONE` states, `#tags`, and immutable content-addressed history.
- **Take Your Computer With You (`/profile`)** — Export a pre-paired 19 MB executable containing *only your* notes, apps, and data (never cloud secrets or other users).
- **Time Travel & Visual 3-Way Merge (`/sync`)** — Every state change and UI upgrade is an immutable Merkle commit. Scrub backward through state *and* UI code, work offline, Push & Promote to your own server, and visually 3-way merge diverged apps.
- **Capability-Separated Security** — The web process holds zero LLM keys and zero outbound HTTP. User API keys (Fireworks, Synthetic, OpenAI, Anthropic, OpenRouter) are sealed with X25519 + ChaCha20-Poly1305 and only unsealed inside the isolated `horse-worker`.

## First 60 Seconds

1. Open **`http://127.0.0.1:8080`** (or the auto-opened loopback URL from the binary).
2. Add an API key at **Profile & Keys (`/profile`)** and click **Use in Horse**.
3. Open **Horse** (`Alt+H`) and ask it to build your first app or outline a note.

---

<details>
<summary><strong>Architecture & Security Model</strong></summary>

```mermaid
flowchart LR
  User["Browser / Multi-User"] -->|"Filmstrip OS (Notes + Live Apps + Sync + Horse)"| Web["pricklypear (tcvm serve --authority data)<br/>caps: [store, compile, image] · X25519 pubkey only"]
  Web -->|"Content-addressed TPK3 trees"| Store[("CAS Store<br/>/data/store")]
  Worker["horse-worker (tcvm call --authority worker)<br/>caps: [store, http, compile, image]"] -->|"Sandboxed tools + Tuna compile"| Store
  Vault[("vault.key (0600)")] -->|"Sole reader"| Worker
  Worker -->|"Law-2 $VAULT<br/>scrubbed HTTPS"| LLM["Fireworks / Synthetic / OpenAI / Anthropic / OpenRouter"]
```

- **300 KB static VM (`tcvm`)** — everything (notes, app state, compiled functions, UI code commits, encrypted key envelopes) lives in one content-addressed Merkle store.
- **Multi-user isolation** — invite links (`/users`) give each user their own `/notes`, `<user>/personal` branch, `/live/<user>/*` sandbox, Horse thread, and X25519-sealed key vault.
- **Smalltalk System Browser (`/browser`) & REPL (`/repl`)** — inspect every live package, doc guide, and compiled definition directly in the running image.

</details>

<details>
<summary><strong>Docker Options (Automatic HTTPS, Showcase Suite, Opt-In Packages)</strong></summary>

```sh
# Automatic Let's Encrypt HTTPS (set PP_DOMAIN in .env)
docker compose --profile tls up -d

# Opt-in pure-Tuna showcase apps (Office, Git Forge, Mail, Music, BitTorrent)
docker compose --profile showcase up -d

# Install opt-in .tpack packages into the live CAS image without rebuilding
docker compose exec pricklypear pp-ctl catalog
docker compose exec pricklypear pp-ctl install tcvm_lang_forth
docker compose restart pricklypear
```

</details>

<details>
<summary><strong>Building from Source & Bare-Metal Linux Deploy</strong></summary>

Requires a local [Tuna](https://github.com/sroerick/tuna) SDK (`TUNA_NATIVE=/path/to/tuna`):

```sh
./scripts/pricklypear-os build        # pack & verify OS .tpack bundles
./scripts/pricklypear-os test         # run E2E OS, Horse, multi-user & vault suite
./scripts/build-release.sh            # build dist/pricklypear-os-release.tar.gz + dist/pricklypear-linux-x86_64
```

Bare-metal Debian/Ubuntu provisioning (systemd + Caddy):

```sh
sudo ./deploy/provision-linux.sh /path/to/pricklypear-os-release.tar.gz
```

</details>

## License

Source-available with **No Unlicensed AI / ML Training** — see [`LICENSE`](LICENSE) for full terms.
