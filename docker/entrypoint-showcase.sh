#!/usr/bin/env bash
set -euo pipefail

APP="${1:-}"
SUITE_DIR="${PP_SUITE_DIR:-/suite}"
BIN_DIR="/opt/pricklypear-os/suite/bin"
DOMAIN="${PP_DOMAIN:-localhost}"
MAIL_USER="${PP_MAIL_USER:-admin}"
MAIL_PASS="${PP_MAIL_PASS:-change-me-mail-pass}"

mkdir -p "$SUITE_DIR"

case "$APP" in
  office)
    exec "$BIN_DIR/tuna-office" --store "$SUITE_DIR/office.store" --caps all serve --host 0.0.0.0 --port 18081
    ;;
  forge)
    exec "$BIN_DIR/tuna-git" --store "$SUITE_DIR/git.store" serve --host 0.0.0.0 --port 18082 --auto-create
    ;;
  mail)
    exec "$BIN_DIR/tuna-maild" --store "$SUITE_DIR/mail.store" --caps all serve \
      --host 0.0.0.0 --http-port 18083 --smtp-port 12525 --imap-port -1 --pop3-port -1 \
      --domain "$DOMAIN" --user "$MAIL_USER" --password "$MAIL_PASS"
    ;;
  music)
    mkdir -p "$SUITE_DIR/music-lib"
    exec "$BIN_DIR/tuna-music" --host 0.0.0.0 --dir "$SUITE_DIR/music-lib" --port 18084 --no-auth
    ;;
  bt)
    mkdir -p "$SUITE_DIR/bt-downloads" "$SUITE_DIR/bt-torrents"
    exec "$BIN_DIR/tuna-bt" --caps all ui --host 0.0.0.0 --port 18085 \
      --dir "$SUITE_DIR/bt-downloads" --torrents "$SUITE_DIR/bt-torrents"
    ;;
  *)
    echo "Usage: entrypoint-showcase.sh <office|forge|mail|music|bt>" >&2
    exit 2
    ;;
esac
