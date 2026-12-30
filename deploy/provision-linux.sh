#!/usr/bin/env bash
set -euo pipefail

RELEASE_TAR="${1:?usage: provision-linux.sh <path/to/pricklypear-os-release.tar.gz>}"
[[ -f "$RELEASE_TAR" ]] || { echo "Missing release tarball: $RELEASE_TAR" >&2; exit 1; }

CHECKSUM_FILE="${RELEASE_TAR}.sha256"
[[ -f "$CHECKSUM_FILE" ]] || { echo "Missing required SHA-256 checksum file: $CHECKSUM_FILE" >&2; exit 1; }

echo "==> 0. Verifying release tarball SHA-256 checksum (fail-closed)..."
(
  cd "$(dirname "$RELEASE_TAR")"
  expected="$(awk '{print $1; exit}' "$(basename "$CHECKSUM_FILE")")"
  [[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || { echo "Invalid SHA-256 format in $CHECKSUM_FILE" >&2; exit 1; }
  printf '%s  %s\n' "$expected" "$(basename "$RELEASE_TAR")" | sha256sum -c -
)

echo "==> 1. Ensuring 2G swapfile on 1GB droplet..."
if ! swapon --show | grep -q '/swapfile'; then
  if [[ ! -f /swapfile ]]; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -w vm.swappiness=10 >/dev/null
  echo 'vm.swappiness=10' > /etc/sysctl.d/99-pricklypear-swap.conf
fi

echo "==> 2. Installing Caddy & dependencies (including git & python3-cryptography)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq caddy curl ca-certificates git python3 python3-cryptography >/dev/null

echo "==> 3. Configuring firewall (ufw: 22, 80, 443)..."
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw --force enable >/dev/null

echo "==> 4. Creating capability-separated users (pricklypear web + pricklypear-worker + pricklypear-suite)..."
if ! id -u pricklypear >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/pricklypear --shell /usr/sbin/nologin pricklypear
fi
if ! id -u pricklypear-worker >/dev/null 2>&1; then
  useradd --system --no-create-home --gid pricklypear --shell /usr/sbin/nologin pricklypear-worker
fi
if ! id -u pricklypear-suite >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /var/lib/pricklypear/suite --shell /usr/sbin/nologin pricklypear-suite
fi
if ! id -u pricklypear-blobs >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /var/lib/pricklypear/blobs --shell /usr/sbin/nologin pricklypear-blobs
fi
mkdir -p /var/lib/pricklypear/store /var/lib/pricklypear/plugins /var/lib/pricklypear/suite /var/lib/pricklypear/blobs /etc/pricklypear
chown root:root /etc/pricklypear
chmod 0755 /etc/pricklypear
chown pricklypear:pricklypear /var/lib/pricklypear
chmod 0755 /var/lib/pricklypear
chown pricklypear:pricklypear /var/lib/pricklypear/store
chmod 2770 /var/lib/pricklypear/store
chown pricklypear-suite:pricklypear-suite /var/lib/pricklypear/suite
chmod 0750 /var/lib/pricklypear/suite
chown pricklypear-blobs:pricklypear-blobs /var/lib/pricklypear/blobs
chmod 0750 /var/lib/pricklypear/blobs
chown root:pricklypear /var/lib/pricklypear/plugins
chmod 0750 /var/lib/pricklypear/plugins

echo "==> 5. Staging, verifying, and atomically installing minimal OS base, showcase suite, and systemd units..."
STAGE_DIR="/opt/pricklypear-os.new"
PREV_DIR="/opt/pricklypear-os.prev"
rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"
tar --no-same-owner -C "$STAGE_DIR" -xzf "$RELEASE_TAR"

REQUIRED_FILES=(
  bin/tcvm
  bin/pp-os-ctl
  bin/pp-horse-worker-run
  bin/pp-horse-worker-bin
  bin/pp-syncd
  bin/pp-syncd-bin
  bin/pp-blobd
  bin/pp-blobd-bin
  bin/seed-showcase.py
  dist/pricklypear-linux-x86_64
  deploy/Caddyfile
  deploy/bt-demo-swarm.py
  deploy/pricklypear-os.service
  deploy/pricklypear-blobs.service
  deploy/pricklypear-horse-worker.service
  deploy/pricklypear-horse-worker.timer
  deploy/tuna-office.service
  deploy/tuna-git.service
  deploy/tuna-maild.service
  deploy/tuna-music.service
  deploy/tuna-bt.service
  deploy/tuna-bt-demo.service
  tpacks/core_std.tpack
  tpacks/core_bytes.tpack
  tpacks/pp_os_runtime.tpack
  suite/bin/tuna-office
  suite/bin/tuna-git
  suite/bin/tuna-maild
  suite/bin/tuna-music
  suite/bin/tuna-bt
)
for rel in "${REQUIRED_FILES[@]}"; do
  if [[ ! -f "$STAGE_DIR/$rel" ]]; then
    echo "Release tarball missing expected file: $rel" >&2
    rm -rf "$STAGE_DIR"
    exit 1
  fi
done

chown -R root:root "$STAGE_DIR"
chmod -R go-w "$STAGE_DIR"
chmod 0755 "$STAGE_DIR" "$STAGE_DIR/suite" "$STAGE_DIR/suite/bin" "$STAGE_DIR/bin" \
           "$STAGE_DIR/dist" "$STAGE_DIR/dist/pricklypear-linux-x86_64" \
           "$STAGE_DIR/tpacks" "$STAGE_DIR/catalog" "$STAGE_DIR/deploy" \
           "$STAGE_DIR/deploy/bt-demo-swarm.py"

rm -rf "$PREV_DIR"
if [[ -d /opt/pricklypear-os ]]; then
  mv /opt/pricklypear-os "$PREV_DIR"
fi
if ! mv "$STAGE_DIR" /opt/pricklypear-os; then
  if [[ -d "$PREV_DIR" ]]; then
    mv "$PREV_DIR" /opt/pricklypear-os
  fi
  echo "Failed to swap /opt/pricklypear-os into place; rolled back." >&2
  exit 1
fi
rm -rf "$PREV_DIR"

install -m 0755 /opt/pricklypear-os/bin/tcvm /usr/local/bin/tcvm
install -m 0755 /opt/pricklypear-os/bin/pp-os-ctl /usr/local/bin/pp-os-ctl
install -m 0755 /opt/pricklypear-os/bin/pp-horse-worker-run /usr/local/bin/pp-horse-worker-run
install -m 0755 /opt/pricklypear-os/bin/pp-horse-worker-bin /usr/local/bin/pp-horse-worker-bin
install -m 0755 /opt/pricklypear-os/bin/pp-syncd /usr/local/bin/pp-syncd
install -m 0755 /opt/pricklypear-os/bin/pp-syncd-bin /usr/local/bin/pp-syncd-bin
install -m 0755 /opt/pricklypear-os/bin/pp-blobd /usr/local/bin/pp-blobd
install -m 0755 /opt/pricklypear-os/bin/pp-blobd-bin /usr/local/bin/pp-blobd-bin
install -m 0755 /opt/pricklypear-os/bin/seed-showcase.py /usr/local/bin/pp-seed-showcase
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-os.service /etc/systemd/system/pricklypear-os.service
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-blobs.service /etc/systemd/system/pricklypear-blobs.service
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-horse-worker.service /etc/systemd/system/pricklypear-horse-worker.service
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-horse-worker.timer /etc/systemd/system/pricklypear-horse-worker.timer
install -m 0644 /opt/pricklypear-os/deploy/tuna-office.service /etc/systemd/system/tuna-office.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-git.service /etc/systemd/system/tuna-git.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-maild.service /etc/systemd/system/tuna-maild.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-music.service /etc/systemd/system/tuna-music.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-bt.service /etc/systemd/system/tuna-bt.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-bt-demo.service /etc/systemd/system/tuna-bt-demo.service
install -m 0644 /opt/pricklypear-os/deploy/Caddyfile /etc/caddy/Caddyfile

# Host fallback llm.env: readable ONLY by pricklypear-worker (web user CANNOT open!)
if [[ ! -f /etc/pricklypear/llm.env ]]; then
  (
    umask 077
    cat > /etc/pricklypear/llm.env <<'EOF'
# Optional host fallback LLM provider keys (0600 pricklypear-worker; NEVER stored in CAS).
# Users can also deploy their own sealed keys at /profile (encrypted to /etc/pricklypear/vault.pub).
# Example:
# TCVM_VAULT_SYNTHETIC_API_KEY=sk-...
# TCVM_VAULT_OPENAI_API_KEY=sk-...
# TCVM_VAULT_ANTHROPIC_API_KEY=sk-ant-...
EOF
  )
fi
chown pricklypear-worker:root /etc/pricklypear/llm.env
chmod 600 /etc/pricklypear/llm.env

# Drive 1:1 raw blob storage config (0600 root:root; loaded by systemd for pricklypear-blobs ONLY)
BLOBS_ENV="/etc/pricklypear/blobs.env"
if [[ ! -f "$BLOBS_ENV" ]]; then
  (
    umask 077
    cat > "$BLOBS_ENV" <<'EOF'
# Pricklypear Drive 1:1 Raw Blob Storage (loaded by pricklypear-blobs.service ONLY).
# Defaults to local disk (/var/lib/pricklypear/blobs) when PP_S3_* vars are empty.
# Uncomment and fill in for DigitalOcean Spaces (keep CDN OFF, File Listing RESTRICTED):
# PP_BLOB_BACKEND=s3
# PP_S3_REGION=nyc3
# PP_S3_ENDPOINT=https://nyc3.digitaloceanspaces.com
# PP_S3_BUCKET=my-pricklypear-drive
# PP_S3_ACCESS_KEY=
# PP_S3_SECRET_KEY=
# PP_BLOB_USER_QUOTA_BYTES=0
EOF
  )
fi
chown root:root "$BLOBS_ENV"
chmod 600 "$BLOBS_ENV"

# Showcase mail credentials: generated randomly (0600 root:root; loaded via systemd EnvironmentFile)
MAIL_ENV="/etc/pricklypear/mail.env"
if [[ ! -f "$MAIL_ENV" ]]; then
  MAIL_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  (
    umask 077
    printf 'PP_MAIL_PASS=%s\n' "$MAIL_PASS" > "$MAIL_ENV"
  )
fi
chown root:root "$MAIL_ENV"
chmod 600 "$MAIL_ENV"

echo "==> 6. Booting minimal Pricklypear OS CAS image..."
/usr/local/bin/pp-os-ctl boot

echo "==> 7. Initializing X25519 sealed-box vault keypair (private key 0600 pricklypear-worker ONLY)..."
/usr/local/bin/pp-os-ctl init-vault

echo "==> 8. Ensuring admin identity..."
CRED_FILE="/etc/pricklypear/admin.credentials"
if [[ ! -f "$CRED_FILE" ]]; then
  ADMIN_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
  ADMIN_TOK="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  (
    umask 077
    cat > "$CRED_FILE" <<EOF
ADMIN_USER=admin
ADMIN_PASS=${ADMIN_PASS}
ADMIN_TOKEN=${ADMIN_TOK}
EOF
  )
  chown root:root "$CRED_FILE"
  chmod 600 "$CRED_FILE"
fi
ADMIN_USER="$(awk -F= '$1=="ADMIN_USER"{sub(/^[^=]*=/,""); print; exit}' "$CRED_FILE")"
ADMIN_PASS="$(awk -F= '$1=="ADMIN_PASS"{sub(/^[^=]*=/,""); print; exit}' "$CRED_FILE")"
ADMIN_TOKEN="$(awk -F= '$1=="ADMIN_TOKEN"{sub(/^[^=]*=/,""); print; exit}' "$CRED_FILE")"
[[ -n "$ADMIN_USER" && -n "$ADMIN_PASS" ]] || { echo "Invalid credentials file: $CRED_FILE" >&2; exit 1; }
/usr/local/bin/pp-os-ctl seed-admin "$ADMIN_USER" "$ADMIN_PASS" "$ADMIN_TOKEN"

echo "==> 9. Seeding Batch 1 showcase stores (as unprivileged pricklypear-suite) & starting all services..."
chown -R pricklypear-suite:pricklypear-suite /var/lib/pricklypear/suite
chmod 0750 /var/lib/pricklypear/suite
runuser -u pricklypear-suite -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/var/lib/pricklypear/suite \
  /usr/local/bin/pp-seed-showcase pre

systemctl disable --now pricklypear-erde-worker.service pricklypear-erde-worker.timer >/dev/null 2>&1 || true
rm -f /etc/systemd/system/pricklypear-erde-worker.service /etc/systemd/system/pricklypear-erde-worker.timer /usr/local/bin/pp-erde-worker-run
systemctl daemon-reload
systemctl disable --now pricklypear-horse-worker.timer >/dev/null 2>&1 || true
systemctl enable pricklypear-os pricklypear-blobs pricklypear-horse-worker tuna-office tuna-git tuna-maild tuna-music tuna-bt-demo tuna-bt caddy >/dev/null
systemctl restart pricklypear-os pricklypear-blobs pricklypear-horse-worker tuna-office tuna-git tuna-maild tuna-music tuna-bt-demo tuna-bt
for _ in $(seq 1 120); do
  if curl -fsS http://127.0.0.1:18080/api/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
runuser -u pricklypear-suite -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/var/lib/pricklypear/suite \
  ADMIN_TOKEN="$ADMIN_TOKEN" /usr/local/bin/pp-seed-showcase post
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl restart caddy

echo "==> 10. Health & isolation check..."
curl -fsS http://127.0.0.1:18080/api/health; echo
curl -fsS -o /dev/null -w "office=%{http_code} " http://127.0.0.1:18081/
curl -fsS -o /dev/null -w "forge=%{http_code} " http://127.0.0.1:18082/health
curl -fsS -o /dev/null -w "mail=%{http_code} " http://127.0.0.1:18083/api/health
curl -fsS -o /dev/null -w "music=%{http_code} " http://127.0.0.1:18084/
curl -fsS -o /dev/null -w "bt=%{http_code} " http://127.0.0.1:18085/api/health
curl -fsS -o /dev/null -w "blobs=%{http_code} " http://127.0.0.1:18086/api/drive/blobs/health
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:18087/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
curl -fsS -o /dev/null -w "horse_worker=%{http_code}\n" http://127.0.0.1:18087/health
ls -la /etc/pricklypear/vault.key /etc/pricklypear/vault.pub /etc/pricklypear/llm.env /etc/pricklypear/mail.env /etc/pricklypear/blobs.env
systemctl is-active pricklypear-os pricklypear-blobs pricklypear-horse-worker tuna-office tuna-git tuna-maild tuna-music tuna-bt caddy
echo "==> Pricklypear OS v0.10.2 (CAS-native Software Factory on Horse lanes, per-reporter auto-approve, /feedback review UI & dev-box CDP worker/merger) is live!"
