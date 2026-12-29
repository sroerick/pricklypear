#!/usr/bin/env bash
set -euo pipefail

umask 0007

STORE_DIR="${PP_STORE_DIR:-/data/store}"
VAULT_KEY="${PP_VAULT_KEY:-/secrets/vault.key}"
VAULT_PUB="${PP_VAULT_PUB:-/secrets/vault.pub}"
INTERVAL="${PP_WORKER_INTERVAL:-3}"

echo "==> Erde worker waiting for CAS store (${STORE_DIR}/.pp_booted)..."
for _ in $(seq 1 120); do
  [[ -f "$STORE_DIR/.pp_booted" ]] && break
  sleep 0.5
done
if [[ ! -f "$STORE_DIR/.pp_booted" ]]; then
  echo "ERROR: CAS store was not booted in time." >&2
  exit 1
fi

echo "==> Initializing X25519 sealed-box vault keypair (private key isolated in worker container)..."
python3 /usr/local/bin/pp-erde-worker-run --init-vault "$VAULT_KEY" "$VAULT_PUB"

stop=0
trap 'stop=1' TERM INT

echo "==> Erde worker running (poll interval: ${INTERVAL}s)..."
while (( ! stop )); do
  rc=0
  out="$(python3 /usr/local/bin/pp-erde-worker-run 2>&1)" || rc=$?
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if (( rc != 0 )); then
    printf '[erde-worker] ts=%s level=error exit_code=%d output=%s\n' "$ts" "$rc" "${out//$'\n'/ | }" >&2
  elif [[ -n "$out" && "$out" != "idle" && "$out" != "busy" ]]; then
    printf '[erde-worker] ts=%s level=info output=%s\n' "$ts" "${out//$'\n'/ | }"
  fi
  # Interruptible sleep
  sleep "$INTERVAL" &
  wait $! || true
done
echo "==> Erde worker stopped cleanly."
