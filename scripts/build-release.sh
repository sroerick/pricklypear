#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/.." && pwd)"
TUNA_NATIVE="${TUNA_NATIVE:-$REPO_ROOT/tuna-native}"
TPACK_REPOS="${TPACK_REPOS:-$REPO_ROOT/tpack-repos}"
ERDE_BUNDLES="$TPACK_REPOS/tcvm-erde/bundles"
SEED="$TUNA_NATIVE/seed"
LIBS="$TUNA_NATIVE/libraries"
TSH_V0="$REPO_ROOT/tsh-v0"

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/pp-release-XXXXXX")"
chmod 755 "$STAGE"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/bin" "$STAGE/deploy" "$STAGE/tpacks" "$STAGE/catalog" "$STAGE/suite/bin"

echo "==> Packaging core VM, controls, and scripts..."
install -m 0755 "$TUNA_NATIVE/bin/tcvm" "$STAGE/bin/tcvm"
install -m 0755 "$ROOT/deploy/pp-os-ctl" "$STAGE/bin/pp-os-ctl"
install -m 0755 "$ROOT/deploy/pp-erde-worker-run" "$STAGE/bin/pp-erde-worker-run"
install -m 0755 "$ROOT/deploy/seed-showcase.py" "$STAGE/bin/seed-showcase.py"

echo "==> Packaging deploy configs and systemd units..."
for f in Caddyfile nginx.conf pricklypear-os.service pricklypear-erde-worker.service pricklypear-erde-worker.timer \
         tuna-office.service tuna-git.service tuna-maild.service tuna-music.service tuna-bt.service; do
  install -m 0644 "$ROOT/deploy/$f" "$STAGE/deploy/$f"
done

echo "==> Packaging 16 minimal base .tpack bundles..."
for f in \
  "$LIBS/core_std.tpack" \
  "$LIBS/core_llm.tpack" \
  "$SEED/compiler.tpack" \
  "$SEED/compiler-package.tpack" \
  "$ROOT/bundles/tcvm_crypto_aead.tpack" \
  "$TPACK_REPOS/tcvm-pricklypear/bundles/tcvm_pricklypear.tpack" \
  "$ROOT/bundles/pp_os_runtime.tpack" \
  "$ERDE_BUNDLES/core_journal.tpack" \
  "$ERDE_BUNDLES/core_grants.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_prompt.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_turn.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_park.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_schedule.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_thread.tpack" \
  "$ERDE_BUNDLES/tcvm_erde_runner.tpack" \
  "$ROOT/bundles/pp_os_erde_worker.tpack"
do
  cp -f "$f" "$STAGE/tpacks/$(basename "$f")"
done

echo "==> Packaging opt-in catalog .tpack bundles..."
for f in \
  "$ROOT/bundles/pp_app_inspector.tpack" \
  "$TSH_V0/plugins/demo_plugin.tpack" \
  "$TPACK_REPOS/tcvm-lang-forth/bundles/tcvm_lang_forth.tpack" \
  "$TPACK_REPOS/tcvm-utf8/bundles/tcvm_utf8.tpack" \
  "$TPACK_REPOS/tcvm-doc-barcode/bundles/tcvm_doc_barcode.tpack" \
  "$TPACK_REPOS/tcvm-crypto-hash/bundles/tcvm_crypto_hash.tpack" \
  "$TPACK_REPOS/tcvm-gis-proj/bundles/tcvm_gis_proj.tpack" \
  "$TPACK_REPOS/tcvm-gfx-polyclip/bundles/tcvm_gfx_polyclip.tpack" \
  "$TPACK_REPOS/tcvm-lang-jq/bundles/tcvm_lang_jq.tpack" \
  "$TPACK_REPOS/tcvm-sql-planner/bundles/tcvm_sql_planner.tpack"
do
  [[ -f "$f" ]] && cp -f "$f" "$STAGE/catalog/$(basename "$f")"
done

echo "==> Packaging Batch 1 showcase suite binaries (tuna-office, tuna-git, tuna-maild, tuna-music, tuna-bt)..."
install -m 0755 "$REPO_ROOT/tuna-office/tuna-office" "$STAGE/suite/bin/tuna-office"
install -m 0755 "$REPO_ROOT/tuna-git/tuna-git" "$STAGE/suite/bin/tuna-git"
install -m 0755 "$TPACK_REPOS/tcvm-mail-mta/tuna-maild" "$STAGE/suite/bin/tuna-maild"
install -m 0755 "$REPO_ROOT/tuna-music/tuna-music" "$STAGE/suite/bin/tuna-music"
install -m 0755 "$TPACK_REPOS/tcvm-bt-client/tuna-bt" "$STAGE/suite/bin/tuna-bt"

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/pricklypear-os-release.tar.gz"
tar -C "$STAGE" -czf "$OUT" .
ls -lh "$OUT"
