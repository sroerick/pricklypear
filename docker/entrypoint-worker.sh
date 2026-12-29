#!/usr/bin/env bash
set -euo pipefail

umask 0007

STORE_DIR="${PP_STORE_DIR:-/data/store}"
VAULT_KEY="${PP_VAULT_KEY:-/secrets/vault.key}"
VAULT_PUB="${PP_VAULT_PUB:-/secrets/vault.pub}"
INTERVAL="${PP_WORKER_INTERVAL:-3}"

echo "==> Horse worker waiting for CAS store (${STORE_DIR}/.pp_booted)..."
for _ in $(seq 1 120); do
  [[ -f "$STORE_DIR/.pp_booted" ]] && break
  sleep 0.5
done
if [[ ! -f "$STORE_DIR/.pp_booted" ]]; then
  echo "ERROR: CAS store was not booted in time." >&2
  exit 1
fi

echo "==> Initializing X25519 sealed-box vault keypair (private key isolated in worker container)..."
python3 /usr/local/bin/pp-horse-worker-run --init-vault "$VAULT_KEY" "$VAULT_PUB"

if [[ -x /usr/local/bin/pp-syncd ]]; then
  echo "==> Starting capability-separated pp-syncd sidecar..."
  PP_TCVM_BIN="${PP_TCVM_BIN:-/usr/local/bin/tcvm}" \
  PP_STORE_DIR="$STORE_DIR" \
  PP_SECRETS_DIR="$(dirname "$VAULT_KEY")" \
  PP_VAULT_KEY="$VAULT_KEY" \
  PP_SYNC_INTERVAL="${PP_SYNC_INTERVAL:-2}" \
    python3 /usr/local/bin/pp-syncd &
fi

echo "==> Starting Horse streaming worker (bind=${PP_WORKER_BIND:-0.0.0.0}:${PP_WORKER_PORT:-18087}, sweep=${INTERVAL}s)..."
export PP_WORKER_BIND="${PP_WORKER_BIND:-0.0.0.0}"
export PP_WORKER_PORT="${PP_WORKER_PORT:-18087}"
export PP_WORKER_INTERVAL="$INTERVAL"
exec python3 /usr/local/bin/pp-horse-worker-run --serve
