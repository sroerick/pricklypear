#!/usr/bin/env bash
set -euo pipefail

umask 0007

TCVM="/usr/local/bin/tcvm"
BASE_DIR="/opt/pricklypear-os"
STORE_DIR="${PP_STORE_DIR:-/data/store}"
PLUGINS_DIR="${PP_PLUGINS_DIR:-/data/plugins}"
PORT="${PP_PORT:-18080}"

mkdir -p "$STORE_DIR" "$PLUGINS_DIR"

validate_pkg_name() {
  local name="$1"
  if [[ ! "$name" =~ ^[A-Za-z0-9._-]+$ ]] || [[ "$name" == .* ]] || [[ "$name" == *..* ]]; then
    echo "ERROR: invalid catalog package name: $name" >&2
    return 1
  fi
}

# Install any comma-separated opt-in catalog packages declared via PP_INSTALL_PACKAGES
if [[ -n "${PP_INSTALL_PACKAGES:-}" ]]; then
  IFS=',' read -r -a req_pkgs <<< "$PP_INSTALL_PACKAGES"
  for pkg in "${req_pkgs[@]}"; do
    pkg="${pkg// /}"
    [[ -n "$pkg" ]] || continue
    validate_pkg_name "$pkg"
    base="${pkg%.tpack}.tpack"
    validate_pkg_name "$base"
    src="$BASE_DIR/catalog/$base"
    if [[ -f "$src" ]]; then
      "$TCVM" verify "$src"
      cp -f "$src" "$PLUGINS_DIR/$base"
    else
      echo "WARN: catalog package not found: $pkg" >&2
    fi
  done
fi

boot_image() {
  local tpacks=(
    "$BASE_DIR/tpacks/core_std.tpack"
    "$BASE_DIR/tpacks/core_bytes.tpack"
    "$BASE_DIR/tpacks/core_crypto.tpack"
    "$BASE_DIR/tpacks/core_llm.tpack"
    "$BASE_DIR/tpacks/compiler.tpack"
    "$BASE_DIR/tpacks/compiler-package.tpack"
    "$BASE_DIR/tpacks/tcvm_crypto_aead.tpack"
    "$BASE_DIR/tpacks/pp_cas_sync.tpack"
    "$BASE_DIR/tpacks/pp_bugs.tpack"
    "$BASE_DIR/tpacks/pp_factory.tpack"
    "$BASE_DIR/tpacks/pp_drive.tpack"
    "$BASE_DIR/tpacks/pp_htmx.tpack"
    "$BASE_DIR/tpacks/pp_docs.tpack"
    "$BASE_DIR/tpacks/pp_plans.tpack"
    "$BASE_DIR/tpacks/tcvm_pricklypear.tpack"
    "$BASE_DIR/tpacks/pp_os_runtime.tpack"
    "$BASE_DIR/tpacks/core_journal.tpack"
    "$BASE_DIR/tpacks/core_grants.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_prompt.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_turn.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_park.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_schedule.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_thread.tpack"
    "$BASE_DIR/tpacks/tcvm_horse_runner.tpack"
    "$BASE_DIR/tpacks/pp_os_horse_worker.tpack"
    "$BASE_DIR/tpacks/pp_horse_worker.tpack"
    "$BASE_DIR/tpacks/pp_horse_server.tpack"
  )
  shopt -s nullglob
  for p in "$PLUGINS_DIR"/*.tpack; do
    tpacks+=("$p")
  done
  shopt -u nullglob

  echo "==> Booting Pricklypear OS CAS image (${#tpacks[@]} .tpack bundles)..."
  "$TCVM" boot "$STORE_DIR" "${tpacks[@]}"
  touch "$STORE_DIR/.pp_booted"
}

if [[ ! -f "$STORE_DIR/.pp_booted" || "${PP_REBOOT_ON_START:-1}" == "1" ]]; then
  boot_image
fi

# Optional base domain for subdomain cookie & auth scoping (e.g. pricklypear.example.com)
if [[ -n "${PP_DOMAIN:-}" ]]; then
  "$TCVM" call "$STORE_DIR" --authority data pp_os_set_domain "$PP_DOMAIN" >/dev/null
  echo "==> Configured base domain: ${PP_DOMAIN}"
fi

# Optional upstream feedback mothership URL (default: https://pricklypear.rocks; "off" to disable)
if [[ -n "${PP_MOTHERSHIP_URL:-}" ]]; then
  "$TCVM" call "$STORE_DIR" --authority data pp_os_set_mothership "$PP_MOTHERSHIP_URL" >/dev/null
  echo "==> Configured feedback mothership URL: ${PP_MOTHERSHIP_URL}"
fi

# Opt-in public mothership intake endpoint (POST /api/feedback/intake); default off
if [[ -n "${PP_MOTHERSHIP_INTAKE:-}" ]]; then
  "$TCVM" call "$STORE_DIR" --authority data pp_os_set_mothership_intake "$PP_MOTHERSHIP_INTAKE" >/dev/null
  echo "==> Configured mothership intake: ${PP_MOTHERSHIP_INTAKE}"
fi

# Opt-in public signups (/signup) with hourly rate limit & total user cap; default off
if [[ -n "${PP_SIGNUPS_ENABLED:-}" ]]; then
  su_en=false
  case "${PP_SIGNUPS_ENABLED,,}" in
    1|on|true|yes) su_en=true ;;
  esac
  su_hr="${PP_SIGNUPS_MAX_PER_HOUR:-10}"
  su_cap="${PP_SIGNUPS_MAX_USERS:-250}"
  su_payload="$(jq -cn --argjson e "$su_en" --argjson h "$su_hr" --argjson u "$su_cap" \
    '{enabled:$e, max_per_hour:$h, max_users:$u}')"
  "$TCVM" call "$STORE_DIR" --authority data pp_os_set_signups "$su_payload" >/dev/null
  echo "==> Configured public signups: enabled=${su_en} max_per_hour=${su_hr} max_users=${su_cap}"
fi

# Opt-in per-tier plan/quota enforcement (default off = unlimited self-hosted)
if [[ -n "${PP_PLANS_ENFORCED:-}" ]]; then
  pl_en=false
  case "${PP_PLANS_ENFORCED,,}" in
    1|on|true|yes) pl_en=true ;;
  esac
  pl_def="${PP_DEFAULT_PLAN:-free}"
  pl_bill="${PP_BILLING_URL:-}"
  pl_payload="$(jq -cn --argjson e "$pl_en" --arg d "$pl_def" --arg b "$pl_bill" \
    '{enforced:$e, default_plan:$d, billing_url:$b}')"
  "$TCVM" call "$STORE_DIR" --authority data pp_os_set_plans_cfg "$pl_payload" >/dev/null
  echo "==> Configured plans: enforced=${pl_en} default_plan=${pl_def} billing_url=${pl_bill}"
fi

# Seed initial admin user (idempotent — skipped automatically if user already exists)
ADMIN_USER="${PP_ADMIN_USER:-admin}"
ADMIN_PASS="${PP_ADMIN_PASS:-}"
ADMIN_TOKEN="${PP_ADMIN_TOKEN:-}"
GENERATED_PASS=0

if [[ -z "$ADMIN_PASS" && ! -f "$STORE_DIR/.pp_admin_seeded" ]]; then
  ADMIN_PASS="$(openssl rand -base64 18 | tr -d '/+=' | head -c 20)"
  GENERATED_PASS=1
fi

if [[ -n "$ADMIN_PASS" ]]; then
  payload="$(jq -cn --arg u "$ADMIN_USER" --arg p "$ADMIN_PASS" --arg t "$ADMIN_TOKEN" \
    '{user:$u, password:$p, token:$t}')"
  res="$("$TCVM" call "$STORE_DIR" --authority data pp_os_boot_admin "$payload")"
  touch "$STORE_DIR/.pp_admin_seeded"
  if [[ "$GENERATED_PASS" == "1" && "$res" == *'"status":"seeded"'* ]]; then
    CRED_OUT="${PP_INITIAL_CRED_FILE:-/data/.initial-admin-creds}"
    (
      umask 077
      printf 'ADMIN_USER=%s\nADMIN_PASS=%s\n' "$ADMIN_USER" "$ADMIN_PASS" > "$CRED_OUT"
    )
    chmod 600 "$CRED_OUT"
    echo "=================================================================="
    echo "  Pricklypear OS initial admin account seeded (user: ${ADMIN_USER})."
    echo "  Generated password written (mode 0600) to: ${CRED_OUT}"
    echo "  Retrieve via: docker compose exec pricklypear cat ${CRED_OUT}"
    echo "  Tip: Set PP_ADMIN_PASS in .env to choose your own password."
    echo "=================================================================="
  else
    echo "==> Admin bootstrap: ${res}"
  fi
fi

# Ensure group-writable permissions so the isolated horse-worker (same GID 1000) can
# access CAS objects while web stays completely isolated from /secrets/vault.key.
chmod -R g+rwX "$STORE_DIR" 2>/dev/null || true

INTERNAL_PORT="${PP_INTERNAL_PORT:-18081}"
echo "==> Serving Pricklypear OS on 0.0.0.0:${PORT} -> 127.0.0.1:${INTERNAL_PORT} (authority=data)..."

"$TCVM" serve "$STORE_DIR" --authority data --port "$INTERNAL_PORT" &
TCVM_PID=$!

# Wait briefly for tcvm to bind loopback before opening external listener
for _ in $(seq 1 40); do
  if ! kill -0 "$TCVM_PID" 2>/dev/null; then
    wait "$TCVM_PID"
    exit $?
  fi
  if curl -fsS "http://127.0.0.1:${INTERNAL_PORT}/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

socat "TCP-LISTEN:${PORT},bind=0.0.0.0,reuseaddr,fork,max-children=128" "TCP:127.0.0.1:${INTERNAL_PORT}" &
SOCAT_PID=$!

cleanup_procs() {
  kill "$SOCAT_PID" "$TCVM_PID" 2>/dev/null || true
  wait "$SOCAT_PID" "$TCVM_PID" 2>/dev/null || true
}
trap cleanup_procs TERM INT

wait -n "$TCVM_PID" "$SOCAT_PID"
rc=$?
cleanup_procs
exit "$rc"
