#!/usr/bin/env sh
set -eu

# Pricklypear OS — One-Click Self-Hosted Installer (Linux, macOS, Windows WSL2 via Docker)
#
# Usage:
#   curl -fsSL https://pricklypear.rocks/install.sh | sh
#   sh install.sh [--dir ~/pricklypear] [--port 8080] [--domain example.com] [--showcase] [--signups] [--quota-mb 512] [--dry-run]

REPO="${PP_REPO:-sroerick/pricklypear}"
REF="${PP_REF:-main}"
INSTALL_DIR="${PP_DIR:-$HOME/pricklypear}"
PORT="${PP_PORT:-8080}"
DOMAIN="${PP_DOMAIN:-}"
SHOWCASE=0
ENABLE_SIGNUPS=0
QUOTA_MB=0
DRY_RUN=0
LOCAL_SRC=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir) INSTALL_DIR="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    --showcase) SHOWCASE=1; shift ;;
    --signups) ENABLE_SIGNUPS=1; shift ;;
    --quota-mb) QUOTA_MB="$2"; shift 2 ;;
    --ref) REF="$2"; shift 2 ;;
    --from-dir) LOCAL_SRC="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help)
      cat <<'EOF'
Pricklypear OS — One-Click Self-Hosted Installer

Usage:
  curl -fsSL https://pricklypear.rocks/install.sh | sh
  sh install.sh [options]

Options:
  --dir PATH        Install directory (default: ~/pricklypear)
  --port PORT       Local HTTP port (default: 8080)
  --domain DOMAIN   Public domain for automatic HTTPS via Caddy (--profile tls)
  --showcase        Enable opt-in pure-Tuna showcase suite (Office, Forge, Mail, Music, BT)
  --signups         Enable opt-in public signups (rate-limited, non-admin)
  --quota-mb N      Per-user Drive blob quota in MiB (e.g. 512 or 1024; default: 0 unlimited)
  --from-dir PATH   Copy compose.yml & configs from a local checkout instead of GitHub
  --dry-run         Stage compose.yml and .env without starting Docker containers
EOF
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

case "$INSTALL_DIR" in
  ""|"/"|"$HOME"|"$HOME/")
    echo "Error: Refusing to install into unsafe directory '${INSTALL_DIR}'." >&2
    exit 1
    ;;
esac

if [ "$DRY_RUN" -eq 0 ]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "Error: Docker is required for the 1-click installer." >&2
    echo "Install Docker Desktop (macOS/Windows) or Docker Engine (Linux): https://docs.docker.com/get-docker/" >&2
    echo "For bare-metal Linux without Docker, see: https://pricklypear.rocks/llms.txt" >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "Error: 'docker compose' plugin is required." >&2
    exit 1
  fi
fi

RAW_BASE="https://raw.githubusercontent.com/${REPO}/${REF}"
mkdir -p "$INSTALL_DIR/docker" "$INSTALL_DIR/scripts"

fetch_file() {
  rel="$1"
  dst="$INSTALL_DIR/$rel"
  if [ -n "$LOCAL_SRC" ]; then
    cp -f "$LOCAL_SRC/$rel" "$dst"
  else
    curl -fsSL "${RAW_BASE}/${rel}" -o "$dst"
  fi
}

echo "==> Fetching Pricklypear OS deployment files into ${INSTALL_DIR}..."
fetch_file "compose.yml"
fetch_file ".env.example"
fetch_file "docker/Caddyfile.docker"
fetch_file "scripts/pp-drive"
fetch_file "scripts/pp-sync"
chmod +x "$INSTALL_DIR/scripts/pp-drive" "$INSTALL_DIR/scripts/pp-sync"

if [ ! -f "$INSTALL_DIR/.env" ]; then
  cp "$INSTALL_DIR/.env.example" "$INSTALL_DIR/.env"
fi

set_env() {
  key="$1"
  val="$2"
  file="$INSTALL_DIR/.env"
  if grep -q "^${key}=" "$file" 2>/dev/null; then
    awk -v k="$key" -v v="$val" 'BEGIN{FS=OFS="="} $1==k{$0=k"="v} {print}' "$file" > "${file}.tmp"
    mv "${file}.tmp" "$file"
  else
    printf '%s=%s\n' "$key" "$val" >> "$file"
  fi
}

set_env "PP_PORT" "$PORT"
if [ -n "$DOMAIN" ]; then
  set_env "PP_DOMAIN" "$DOMAIN"
fi
if [ "$ENABLE_SIGNUPS" -eq 1 ]; then
  set_env "PP_SIGNUPS_ENABLED" "1"
fi
if [ "$QUOTA_MB" -gt 0 ] 2>/dev/null; then
  QUOTA_BYTES=$((QUOTA_MB * 1024 * 1024))
  set_env "PP_BLOB_USER_QUOTA_BYTES" "$QUOTA_BYTES"
fi

PROFILES=""
if [ -n "$DOMAIN" ]; then
  PROFILES="$PROFILES --profile tls"
fi
if [ "$SHOWCASE" -eq 1 ]; then
  PROFILES="$PROFILES --profile showcase"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "==> Dry run complete. Files staged in ${INSTALL_DIR}."
  echo "    Start manually: cd \"${INSTALL_DIR}\" && docker compose${PROFILES} up -d"
  exit 0
fi

echo "==> Pulling prebuilt Pricklypear OS images (platform: linux/amd64)..."
(cd "$INSTALL_DIR" && docker compose $PROFILES pull)

echo "==> Starting Pricklypear OS..."
(cd "$INSTALL_DIR" && docker compose $PROFILES up -d)

echo "==> Waiting for Pricklypear OS health check..."
i=0
while [ "$i" -lt 40 ]; do
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 1
done

echo ""
echo "=================================================================="
echo "  Pricklypear OS is running!"
echo "=================================================================="
if [ -n "$DOMAIN" ]; then
  echo "  URL:   https://${DOMAIN}"
else
  echo "  URL:   http://localhost:${PORT}"
fi
echo "  Dir:   ${INSTALL_DIR}"
echo ""
if (cd "$INSTALL_DIR" && docker compose exec -T pricklypear test -f /data/.initial-admin-creds 2>/dev/null); then
  echo "  Initial admin credentials:"
  (cd "$INSTALL_DIR" && docker compose exec -T pricklypear cat /data/.initial-admin-creds | sed 's/^/    /')
else
  echo "  Sign in with your configured PP_ADMIN_USER / PP_ADMIN_PASS in ${INSTALL_DIR}/.env"
fi
echo ""
echo "  Next steps:"
echo "    1. Open the URL above, sign in, and seal an LLM key at /profile"
echo "    2. Sync your Drive & OS offline anytime:"
echo "         ${INSTALL_DIR}/scripts/pp-drive init http://localhost:${PORT} ~/Pricklypear --user admin"
echo "    3. Invite teammates at /users or fork/graduate a sovereign server with scripts/pp-sync"
echo "=================================================================="
