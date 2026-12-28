#!/usr/bin/env bash
set -euo pipefail

RELEASE_TAR="${1:-/tmp/pricklypear-os-release.tar.gz}"
[[ -f "$RELEASE_TAR" ]] || { echo "Missing release tarball: $RELEASE_TAR" >&2; exit 1; }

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

echo "==> 3. Configuring firewall (ufw: 22, 80, 443, 8081:8085)..."
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw allow 8081:8085/tcp >/dev/null
ufw --force enable >/dev/null

echo "==> 4. Creating capability-separated users (pricklypear web + pricklypear-worker)..."
if ! id -u pricklypear >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/pricklypear --shell /usr/sbin/nologin pricklypear
fi
if ! id -u pricklypear-worker >/dev/null 2>&1; then
  useradd --system --no-create-home --gid pricklypear --shell /usr/sbin/nologin pricklypear-worker
fi
mkdir -p /opt/pricklypear-os /var/lib/pricklypear/store /var/lib/pricklypear/plugins /var/lib/pricklypear/suite /etc/pricklypear
chmod 755 /etc/pricklypear

echo "==> 5. Installing minimal OS base, showcase suite binaries, opt-in catalog, and systemd units..."
rm -rf /opt/pricklypear-os/tpacks /opt/pricklypear-os/catalog /opt/pricklypear-os/bin /opt/pricklypear-os/deploy /opt/pricklypear-os/suite
tar -C /opt/pricklypear-os -xzf "$RELEASE_TAR"
chmod 755 /opt/pricklypear-os /opt/pricklypear-os/suite /opt/pricklypear-os/suite/bin /opt/pricklypear-os/bin /opt/pricklypear-os/tpacks /opt/pricklypear-os/catalog /opt/pricklypear-os/deploy
install -m 0755 /opt/pricklypear-os/bin/tcvm /usr/local/bin/tcvm
install -m 0755 /opt/pricklypear-os/bin/pp-os-ctl /usr/local/bin/pp-os-ctl
install -m 0755 /opt/pricklypear-os/bin/pp-erde-worker-run /usr/local/bin/pp-erde-worker-run
install -m 0755 /opt/pricklypear-os/bin/seed-showcase.py /usr/local/bin/pp-seed-showcase
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-os.service /etc/systemd/system/pricklypear-os.service
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-erde-worker.service /etc/systemd/system/pricklypear-erde-worker.service
install -m 0644 /opt/pricklypear-os/deploy/pricklypear-erde-worker.timer /etc/systemd/system/pricklypear-erde-worker.timer
install -m 0644 /opt/pricklypear-os/deploy/tuna-office.service /etc/systemd/system/tuna-office.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-git.service /etc/systemd/system/tuna-git.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-maild.service /etc/systemd/system/tuna-maild.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-music.service /etc/systemd/system/tuna-music.service
install -m 0644 /opt/pricklypear-os/deploy/tuna-bt.service /etc/systemd/system/tuna-bt.service
install -m 0644 /opt/pricklypear-os/deploy/Caddyfile /etc/caddy/Caddyfile

# Host fallback llm.env: readable ONLY by pricklypear-worker (web user CANNOT open!)
if [[ ! -f /etc/pricklypear/llm.env ]]; then
  umask 077
  cat > /etc/pricklypear/llm.env <<'EOF'
# Optional host fallback LLM provider keys (0600 pricklypear-worker; NEVER stored in CAS).
# Users can also deploy their own sealed keys at /profile (encrypted to /etc/pricklypear/vault.pub).
# Example:
# TCVM_VAULT_SYNTHETIC_API_KEY=sk-...
# TCVM_VAULT_OPENAI_API_KEY=sk-...
# TCVM_VAULT_ANTHROPIC_API_KEY=sk-ant-...
EOF
fi
chown pricklypear-worker:root /etc/pricklypear/llm.env
chmod 600 /etc/pricklypear/llm.env

echo "==> 6. Booting minimal Pricklypear OS CAS image..."
/usr/local/bin/pp-os-ctl boot

echo "==> 7. Initializing X25519 sealed-box vault keypair (private key 0600 pricklypear-worker ONLY)..."
/usr/local/bin/pp-os-ctl init-vault

echo "==> 8. Ensuring admin identity..."
CRED_FILE="/etc/pricklypear/admin.credentials"
if [[ ! -f "$CRED_FILE" ]]; then
  ADMIN_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
  ADMIN_TOK="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  umask 077
  cat > "$CRED_FILE" <<EOF
ADMIN_USER=admin
ADMIN_PASS=${ADMIN_PASS}
ADMIN_TOKEN=${ADMIN_TOK}
EOF
  chmod 600 "$CRED_FILE"
fi
# shellcheck disable=SC1090
source "$CRED_FILE"
/usr/local/bin/pp-os-ctl seed-admin "$ADMIN_USER" "$ADMIN_PASS" "$ADMIN_TOKEN"

echo "==> 9. Seeding Batch 1 showcase stores & starting all services..."
/usr/local/bin/pp-seed-showcase pre
chown -R pricklypear:pricklypear /var/lib/pricklypear/suite
chmod -R g+rwX /var/lib/pricklypear/suite

systemctl daemon-reload
systemctl enable pricklypear-os pricklypear-erde-worker.timer tuna-office tuna-git tuna-maild tuna-music tuna-bt caddy >/dev/null
systemctl restart pricklypear-os pricklypear-erde-worker.timer tuna-office tuna-git tuna-maild tuna-music tuna-bt
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:18080/api/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
ADMIN_TOKEN="$ADMIN_TOKEN" /usr/local/bin/pp-seed-showcase post
chown -R pricklypear:pricklypear /var/lib/pricklypear/suite
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl restart caddy

echo "==> 10. Health & isolation check..."
curl -fsS http://127.0.0.1:18080/api/health; echo
curl -fsS -o /dev/null -w "office=%{http_code} " http://127.0.0.1:18081/
curl -fsS -o /dev/null -w "forge=%{http_code} " http://127.0.0.1:18082/health
curl -fsS -o /dev/null -w "mail=%{http_code} " http://127.0.0.1:18083/api/health
curl -fsS -o /dev/null -w "music=%{http_code} " http://127.0.0.1:18084/
curl -fsS -o /dev/null -w "bt=%{http_code}\n" http://127.0.0.1:18085/api/health
ls -la /etc/pricklypear/vault.key /etc/pricklypear/vault.pub /etc/pricklypear/llm.env
systemctl is-active pricklypear-os pricklypear-erde-worker.timer tuna-office tuna-git tuna-maild tuna-music tuna-bt caddy
echo "==> Pricklypear OS v0.7.0 + Filmstrip Batch 1 (6-App Showcase) + Universal Feedback Drawer is live!"
