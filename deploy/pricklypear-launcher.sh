#!/usr/bin/env bash
set -euo pipefail

# Pricklypear OS — Self-Contained Single-File Executable (Linux x86-64)
#
# Double-click or run `./pricklypear-linux-x86_64` to spin up a local Pricklypear OS
# server on 127.0.0.1 and open your browser straight into the Studio (no password prompt,
# authenticated via a single-use 60-second loopback bootstrap token).
#
# Supports BOTH:
#   - Flow 1 (Fresh base OS): boots the 22 base .tpack bundles locally
#   - Flow 2 (Cloud-forked personal OS): restores your embedded CAS snapshot & Drive blobs,
#     mints fresh local X25519 vault keys, and launches straight into YOUR workspace!

PORT=""
DATA_DIR=""
NO_BROWSER=0
RESET=0
PRINT_URL_FILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --dir) DATA_DIR="$2"; shift 2 ;;
    --no-browser) NO_BROWSER=1; shift ;;
    --reset) RESET=1; shift ;;
    --write-url) PRINT_URL_FILE="$2"; shift 2 ;;
    -h|--help)
      cat <<'EOF'
Pricklypear OS — Self-Contained Executable (Linux x86-64)

Usage:
  ./pricklypear [options]

Options:
  --port PORT         Loopback HTTP port (default: auto-select starting at 18080)
  --dir PATH          Persistent data directory (default: ~/.local/share/pricklypear/<instance>)
  --no-browser        Start server and print the one-time login URL without opening a browser
  --reset             Re-extract embedded runtime/snapshot fresh into --dir
EOF
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

OS="$(uname -s)"
ARCH="$(uname -m)"
if [[ "$OS" != "Linux" || ( "$ARCH" != "x86_64" && "$ARCH" != "aarch64" && "$ARCH" != "arm64" ) ]]; then
  echo "Error: This self-contained Pricklypear executable targets Linux x86_64/aarch64 (detected ${OS} ${ARCH})." >&2
  echo "On macOS / Windows, run Pricklypear via Docker: curl -fsSL https://pricklypear.rocks/install.sh | sh" >&2
  exit 1
fi

SELF="$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")"
PAYLOAD_LINE="$(awk '/^__PRICKLYPEAR_PAYLOAD_BELOW__$/{print NR + 1; exit 0}' "$SELF")"
if [[ -z "$PAYLOAD_LINE" ]]; then
  echo "Error: Corrupt Pricklypear executable (missing embedded payload marker)." >&2
  exit 1
fi

SELF_SIG="$(sha256sum "$SELF" | awk '{print substr($1,1,12)}')"
if [[ -z "$DATA_DIR" ]]; then
  BASE_NAME="$(basename "$SELF")"
  SAFE_NAME="$(printf '%s' "${BASE_NAME%.run}" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//')"
  [[ -n "$SAFE_NAME" ]] || SAFE_NAME="default"
  DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/pricklypear/${SAFE_NAME}-${SELF_SIG}"
fi

if [[ "$RESET" -eq 1 && -d "$DATA_DIR" ]]; then
  rm -rf "$DATA_DIR"
fi

RUNTIME_DIR="$DATA_DIR/runtime"
STORE_DIR="$DATA_DIR/store"
BLOBS_DIR="$DATA_DIR/blobs"
SECRETS_DIR="$DATA_DIR/secrets"
mkdir -p "$DATA_DIR" "$STORE_DIR" "$BLOBS_DIR" "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"

if [[ ! -f "$RUNTIME_DIR/.extracted-${SELF_SIG}" ]]; then
  echo "==> Unpacking Pricklypear OS runtime into ${DATA_DIR}..."
  rm -rf "$RUNTIME_DIR"
  mkdir -p "$RUNTIME_DIR"
  tail -n "+${PAYLOAD_LINE}" "$SELF" | tar -xzf - -C "$RUNTIME_DIR"
  chmod 0755 "$RUNTIME_DIR/bin/tcvm" 2>/dev/null || true
  chmod 0755 "$RUNTIME_DIR/bin/pp-blobd" "$RUNTIME_DIR/bin/pp-horse-worker-run" "$RUNTIME_DIR/bin/pp-syncd" 2>/dev/null || true
  touch "$RUNTIME_DIR/.extracted-${SELF_SIG}"
fi

TCVM="$RUNTIME_DIR/bin/tcvm"
TPACKS_DIR="$RUNTIME_DIR/tpacks"

if [[ "$ARCH" != "x86_64" ]]; then
  if ("$TCVM" 2>&1 || true) | grep -q "usage: tcvm"; then
    : # kernel binfmt_misc already handles x86_64 ELF execution transparently
  else
    EMU=""
    for cand in qemu-x86_64-static qemu-x86_64 box64; do
      if command -v "$cand" >/dev/null 2>&1; then
        EMU="$(command -v "$cand")"
        break
      fi
    done
    if [[ -z "$EMU" ]]; then
      echo "Error: Running x86_64 tcvm on ${ARCH} requires qemu-x86_64-static (or box64)." >&2
      echo "Install it on Arch/Omarchy: sudo pacman -S qemu-user-static qemu-user-static-binfmt" >&2
      echo "Install it on Debian/Ubuntu: sudo apt-get install -y qemu-user-static" >&2
      exit 1
    fi
    WRAP="$RUNTIME_DIR/bin/tcvm-emu"
    printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$EMU" "$TCVM" > "$WRAP"
    chmod 0755 "$WRAP"
    TCVM="$WRAP"
  fi
fi

USER_NAME="admin"
if [[ -f "$RUNTIME_DIR/snapshot/user" ]]; then
  SNAP_U="$(tr -d ' \t\r\n' < "$RUNTIME_DIR/snapshot/user")"
  [[ -n "$SNAP_U" ]] && USER_NAME="$SNAP_U"
fi

# First-time CAS initialization (idempotent: preserves local edits on subsequent launches)
if [[ ! -f "$STORE_DIR/.pp_local_initialized" ]]; then
  if [[ -d "$RUNTIME_DIR/snapshot/store" ]]; then
    echo "==> Restoring your personal Pricklypear snapshot (user: ${USER_NAME})..."
    cp -a "$RUNTIME_DIR/snapshot/store/." "$STORE_DIR/"
    if [[ -d "$RUNTIME_DIR/snapshot/blobs" ]]; then
      cp -a "$RUNTIME_DIR/snapshot/blobs/." "$BLOBS_DIR/"
    fi
    if [[ -f "$RUNTIME_DIR/snapshot/sync-remote.json" && ! -f "$SECRETS_DIR/sync.json" ]]; then
      (
        umask 077
        cp "$RUNTIME_DIR/snapshot/sync-remote.json" "$SECRETS_DIR/sync.json"
      )
      chmod 600 "$SECRETS_DIR/sync.json"
    fi
  fi

  # Boot system/main from bundled base .tpacks if not already present in store
  if [[ ! -f "$STORE_DIR/roots/system_2fmain.root" ]]; then
    echo "==> Booting Pricklypear OS base image (22 .tpack bundles)..."
    "$TCVM" boot "$STORE_DIR" \
      "$TPACKS_DIR/core_std.tpack" \
      "$TPACKS_DIR/core_bytes.tpack" \
      "$TPACKS_DIR/core_crypto.tpack" \
      "$TPACKS_DIR/core_llm.tpack" \
      "$TPACKS_DIR/compiler.tpack" \
      "$TPACKS_DIR/compiler-package.tpack" \
      "$TPACKS_DIR/tcvm_crypto_aead.tpack" \
      "$TPACKS_DIR/pp_cas_sync.tpack" \
      "$TPACKS_DIR/pp_bugs.tpack" \
      "$TPACKS_DIR/pp_factory.tpack" \
      "$TPACKS_DIR/pp_drive.tpack" \
      "$TPACKS_DIR/pp_htmx.tpack" \
      "$TPACKS_DIR/pp_docs.tpack" \
      "$TPACKS_DIR/tcvm_pricklypear.tpack" \
      "$TPACKS_DIR/pp_os_runtime.tpack" \
      "$TPACKS_DIR/core_journal.tpack" \
      "$TPACKS_DIR/core_grants.tpack" \
      "$TPACKS_DIR/tcvm_horse_prompt.tpack" \
      "$TPACKS_DIR/tcvm_horse_turn.tpack" \
      "$TPACKS_DIR/tcvm_horse_park.tpack" \
      "$TPACKS_DIR/tcvm_horse_schedule.tpack" \
      "$TPACKS_DIR/tcvm_horse_thread.tpack" \
      "$TPACKS_DIR/tcvm_horse_runner.tpack" \
      "$TPACKS_DIR/pp_os_horse_worker.tpack" >/dev/null
  fi

  # Seed local sovereign admin account (random password stored 0600 for optional later VPS/login use)
  LOCAL_PASS="$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24 || true)"
  [[ ${#LOCAL_PASS} -ge 16 ]] || LOCAL_PASS="pp-local-$(date +%s)-$$"
  SEED_JSON="{\"user\":\"${USER_NAME}\",\"password\":\"${LOCAL_PASS}\",\"token\":\"\"}"
  "$TCVM" call "$STORE_DIR" --authority data pp_os_boot_admin "$SEED_JSON" >/dev/null
  (
    umask 077
    printf 'ADMIN_USER=%s\nADMIN_PASSWORD=%s\n' "$USER_NAME" "$LOCAL_PASS" > "$DATA_DIR/admin.credentials"
  )
  chmod 600 "$DATA_DIR/admin.credentials"

  # Mint a brand-new local X25519 vault keypair in pure Tuna (zero Python dependency!)
  if [[ ! -f "$SECRETS_DIR/vault.key" ]]; then
    KG_JSON="$("$TCVM" call "$STORE_DIR" --authority data pp_os_vault_keygen_cli "")"
    PRIV_HEX="$(printf '%s' "$KG_JSON" | sed -n 's/.*"priv_hex":"\([0-9a-f]\{64\}\)".*/\1/p')"
    PUB_HEX="$(printf '%s' "$KG_JSON" | sed -n 's/.*"pub_hex":"\([0-9a-f]\{64\}\)".*/\1/p')"
    if [[ -n "$PRIV_HEX" && -n "$PUB_HEX" ]]; then
      (
        umask 077
        printf '%s\n' "$PRIV_HEX" > "$SECRETS_DIR/vault.key"
      )
      chmod 600 "$SECRETS_DIR/vault.key"
      printf '%s\n' "$PUB_HEX" > "$SECRETS_DIR/vault.pub"
      chmod 644 "$SECRETS_DIR/vault.pub"
    fi
  fi

  touch "$STORE_DIR/.pp_local_initialized"
fi

# Pick an open loopback port starting at 18080 unless explicitly passed
pick_port() {
  local cand="${1:-18080}"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$cand" <<'PY'
import socket, sys
start = int(sys.argv[1])
for p in range(start, start + 100):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", p))
            print(p)
            raise SystemExit(0)
        except OSError:
            continue
raise SystemExit(1)
PY
  else
    printf '%s\n' "$cand"
  fi
}

if [[ -z "$PORT" ]]; then
  PORT="$(pick_port 18080)"
fi

PIDS=()
cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

# Start Pricklypear OS web VM strictly on loopback
"$TCVM" serve "$STORE_DIR" --authority data --port "$PORT" &
PIDS+=("$!")

# Wait for health check on 127.0.0.1:$PORT
READY=0
for _ in $(seq 1 60); do
  if ! kill -0 "${PIDS[0]}" 2>/dev/null; then
    echo "Error: Pricklypear OS exited during startup." >&2
    exit 1
  fi
  if command -v curl >/dev/null 2>&1; then
    if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      READY=1; break
    fi
  elif command -v python3 >/dev/null 2>&1; then
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/api/health', timeout=1)" >/dev/null 2>&1; then
      READY=1; break
    fi
  else
    sleep 0.5
    READY=1; break
  fi
  sleep 0.15
done

if [[ "$READY" -ne 1 ]]; then
  echo "Error: Timed out waiting for Pricklypear OS on http://127.0.0.1:${PORT}" >&2
  exit 1
fi

# Start capability-separated local pp-syncd sidecar if python3 is available
if [[ -x "$RUNTIME_DIR/bin/pp-syncd" ]] && command -v python3 >/dev/null 2>&1; then
  PP_TCVM_BIN="$TCVM" PP_STORE_DIR="$STORE_DIR" PP_SECRETS_DIR="$SECRETS_DIR" \
    PP_VAULT_KEY="$SECRETS_DIR/vault.key" PP_SYNC_INTERVAL="${PP_SYNC_INTERVAL:-2}" \
    python3 "$RUNTIME_DIR/bin/pp-syncd" >/dev/null 2>&1 &
  PIDS+=("$!")
fi

# Start local streaming Horse worker (zero external Python deps — uses stdlib X25519+ChaCha20-Poly1305)
HORSE_NOTE=""
if [[ -x "$RUNTIME_DIR/bin/pp-horse-worker-run" && -f "$SECRETS_DIR/vault.key" ]] && command -v python3 >/dev/null 2>&1; then
  WORKER_PORT="$(pick_port 18087)"
  PP_TCVM_BIN="$TCVM" \
    PP_STORE_DIR="$STORE_DIR" \
    PP_VAULT_KEY="$SECRETS_DIR/vault.key" \
    PP_VAULT_PUB="$SECRETS_DIR/vault.pub" \
    PP_TRUSTED_TPACKS_DIR="$TPACKS_DIR" \
    PP_WORKER_BIND="127.0.0.1" \
    PP_WORKER_PORT="$WORKER_PORT" \
    PP_WORKER_INTERVAL="${PP_WORKER_INTERVAL:-1}" \
    python3 "$RUNTIME_DIR/bin/pp-horse-worker-run" --serve >>"$DATA_DIR/horse-worker.log" 2>&1 &
  PIDS+=("$!")
  HORSE_NOTE="running (http://127.0.0.1:${WORKER_PORT}, log: ${DATA_DIR}/horse-worker.log)"
else
  HORSE_NOTE="disabled (missing python3 or vault.key)"
fi

# Mint single-use 60-second loopback bootstrap login token
TOK_JSON="$("$TCVM" call "$STORE_DIR" --authority data pp_os_mint_local_token "$USER_NAME")"
BOOT_TOK="$(printf '%s' "$TOK_JSON" | sed -n 's/.*"token":"\([0-9a-f]\{64\}\)".*/\1/p')"
if [[ -n "$BOOT_TOK" ]]; then
  LOGIN_URL="http://127.0.0.1:${PORT}/auth/local?token=${BOOT_TOK}"
else
  LOGIN_URL="http://127.0.0.1:${PORT}/login"
fi

if [[ -n "$PRINT_URL_FILE" ]]; then
  (umask 077; printf '%s\n' "$LOGIN_URL" > "$PRINT_URL_FILE")
fi

echo ""
echo "=================================================================="
echo "  Pricklypear OS is running locally! (user: ${USER_NAME})"
echo "  Data:  ${DATA_DIR}"
echo "  Horse: ${HORSE_NOTE}"
echo "  Open:  ${LOGIN_URL}"
echo "  Stop:  Press Ctrl+C"
echo "=================================================================="
echo ""

if [[ "$NO_BROWSER" -eq 0 && ( -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ) ]]; then
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$LOGIN_URL" >/dev/null 2>&1 &
  elif command -v sensible-browser >/dev/null 2>&1; then
    sensible-browser "$LOGIN_URL" >/dev/null 2>&1 &
  fi
fi

wait "${PIDS[0]}"
exit 0
__PRICKLYPEAR_PAYLOAD_BELOW__
