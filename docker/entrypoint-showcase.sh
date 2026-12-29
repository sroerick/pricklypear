#!/usr/bin/env bash
set -euo pipefail

APP="${1:-}"
SUITE_DIR="${PP_SUITE_DIR:-/suite}"
BIN_DIR="/opt/pricklypear-os/suite/bin"
DOMAIN="${PP_DOMAIN:-localhost}"
MAIL_USER="${PP_MAIL_USER:-admin}"

mkdir -p "$SUITE_DIR"

case "$APP" in
  office)
    exec "$BIN_DIR/tuna-office" --store "$SUITE_DIR/office.store" \
      --caps store,tcp,cli,host.now_ns,host.random_bytes \
      serve --host 0.0.0.0 --port 18081
    ;;
  forge)
    exec "$BIN_DIR/tuna-git" --store "$SUITE_DIR/git.store" serve --host 0.0.0.0 --port 18082 --auto-create
    ;;
  mail)
    MAIL_PASS="${PP_MAIL_PASS:-}"
    if [[ -z "$MAIL_PASS" ]]; then
      mkdir -p "$SUITE_DIR/mail"
      PASS_FILE="$SUITE_DIR/mail/.mail-pass"
      if [[ -f "$PASS_FILE" ]]; then
        MAIL_PASS="$(tr -d '\r\n' < "$PASS_FILE")"
      else
        MAIL_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
        (
          umask 077
          printf '%s\n' "$MAIL_PASS" > "$PASS_FILE"
        )
        chmod 600 "$PASS_FILE"
        echo "==> Generated random mail password (mode 0600) at ${PASS_FILE}"
      fi
    fi
    # Note: tuna-maild currently accepts the initial mailbox password only via CLI --password (not an env var).
    exec "$BIN_DIR/tuna-maild" --store "$SUITE_DIR/mail.store" \
      --caps store,tcp,cli,host.now_ns,host.random_bytes serve \
      --host 0.0.0.0 --http-port 18083 --smtp-port 12525 --imap-port -1 --pop3-port -1 \
      --domain "$DOMAIN" --user "$MAIL_USER" --password "$MAIL_PASS"
    ;;
  music)
    mkdir -p "$SUITE_DIR/music-lib"
    exec "$BIN_DIR/tuna-music" --host 0.0.0.0 --dir "$SUITE_DIR/music-lib" --port 18084 --no-auth
    ;;
  bt)
    mkdir -p "$SUITE_DIR/bt-downloads" "$SUITE_DIR/bt-torrents"
    exec "$BIN_DIR/tuna-bt" --caps store,tcp,fs,http,cli,host.now_ns,host.random_bytes \
      ui --host 0.0.0.0 --port 18085 \
      --dir "$SUITE_DIR/bt-downloads" --torrents "$SUITE_DIR/bt-torrents"
    ;;
  *)
    echo "Usage: entrypoint-showcase.sh <office|forge|mail|music|bt>" >&2
    exit 2
    ;;
esac
