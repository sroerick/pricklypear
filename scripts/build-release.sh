#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/.." && pwd)"
TUNA_NATIVE="${TUNA_NATIVE:-$REPO_ROOT/tuna-native}"
TPACK_REPOS="${TPACK_REPOS:-$REPO_ROOT/tpack-repos}"
HORSE_BUNDLES="$TPACK_REPOS/tcvm-horse/bundles"
SEED="$TUNA_NATIVE/seed"
LIBS="$TUNA_NATIVE/libraries"
TSH_V0="$REPO_ROOT/tsh-v0"
VENDOR="$ROOT/vendor"

pick_file() {
  local p
  for p in "$@"; do
    if [[ -n "$p" && -f "$p" ]]; then
      echo "$p"
      return 0
    fi
  done
  echo "Missing required release input (tried: $*)" >&2
  return 1
}

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/pp-release-XXXXXX")"
chmod 755 "$STAGE"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/bin" "$STAGE/deploy" "$STAGE/tpacks" "$STAGE/catalog" "$STAGE/suite/bin" "$STAGE/dist"

echo "==> Packaging core VM, controls, and scripts..."
TCVM_BIN="$(pick_file "$TUNA_NATIVE/bin/tcvm" "$VENDOR/bin/tcvm")"
install -m 0755 "$TCVM_BIN" "$STAGE/bin/tcvm"
install -m 0755 "$ROOT/deploy/pp-os-ctl" "$STAGE/bin/pp-os-ctl"
install -m 0755 "$ROOT/deploy/pp-horse-worker-run" "$STAGE/bin/pp-horse-worker-run"
install -m 0755 "$ROOT/bundles/pp-horse-worker-bin" "$STAGE/bin/pp-horse-worker-bin"
install -m 0755 "$ROOT/deploy/pp-syncd" "$STAGE/bin/pp-syncd"
install -m 0755 "$ROOT/bundles/pp-syncd-bin" "$STAGE/bin/pp-syncd-bin"
install -m 0755 "$ROOT/deploy/pp-blobd" "$STAGE/bin/pp-blobd"
install -m 0755 "$ROOT/bundles/pp-blobd-bin" "$STAGE/bin/pp-blobd-bin"
install -m 0644 "$ROOT/deploy/pp_stripe_lib.py" "$STAGE/bin/pp_stripe_lib.py"
install -m 0755 "$ROOT/deploy/pp-billing" "$STAGE/bin/pp-billing"
install -m 0755 "$ROOT/deploy/seed-showcase.py" "$STAGE/bin/seed-showcase.py"

echo "==> Packaging deploy configs and systemd units..."
for f in Caddyfile nginx.conf pricklypear-os.service pricklypear-blobs.service pricklypear-billing.service pricklypear-horse-worker.service pricklypear-horse-worker.timer \
         tuna-office.service tuna-git.service tuna-maild.service tuna-music.service tuna-bt.service tuna-bt-demo.service; do
  install -m 0644 "$ROOT/deploy/$f" "$STAGE/deploy/$f"
done
install -m 0755 "$ROOT/deploy/bt-demo-swarm.py" "$STAGE/deploy/bt-demo-swarm.py"

echo "==> Packaging 22 minimal base .tpack bundles..."
copy_base() {
  local name="$1"; shift
  local src
  src="$(pick_file "$@")"
  install -m 0644 "$src" "$STAGE/tpacks/$name"
}

copy_base core_std.tpack         "$LIBS/core_std.tpack"         "$VENDOR/tpacks/core_std.tpack"
copy_base core_bytes.tpack       "$LIBS/core_bytes.tpack"       "$VENDOR/tpacks/core_bytes.tpack"
copy_base core_crypto.tpack      "$LIBS/core_crypto.tpack"      "$VENDOR/tpacks/core_crypto.tpack"
copy_base core_llm.tpack         "$LIBS/core_llm.tpack"         "$VENDOR/tpacks/core_llm.tpack"
copy_base compiler.tpack         "$SEED/compiler.tpack"         "$VENDOR/tpacks/compiler.tpack"
copy_base compiler-package.tpack "$SEED/compiler-package.tpack" "$VENDOR/tpacks/compiler-package.tpack"
copy_base tcvm_crypto_aead.tpack "$ROOT/bundles/tcvm_crypto_aead.tpack"
copy_base pp_cas_sync.tpack      "$ROOT/bundles/pp_cas_sync.tpack"
copy_base pp_bugs.tpack          "$ROOT/bundles/pp_bugs.tpack"
copy_base pp_factory.tpack       "$ROOT/bundles/pp_factory.tpack"
copy_base pp_drive.tpack         "$ROOT/bundles/pp_drive.tpack"
copy_base pp_htmx.tpack          "$ROOT/bundles/pp_htmx.tpack"
copy_base pp_docs.tpack          "$ROOT/bundles/pp_docs.tpack"
copy_base pp_plans.tpack         "$ROOT/bundles/pp_plans.tpack"
copy_base tcvm_pricklypear.tpack "$TPACK_REPOS/tcvm-pricklypear/bundles/tcvm_pricklypear.tpack" "$VENDOR/tpacks/tcvm_pricklypear.tpack"
copy_base pp_os_runtime.tpack    "$ROOT/bundles/pp_os_runtime.tpack"
for ef in core_journal core_grants tcvm_horse_prompt tcvm_horse_turn tcvm_horse_park tcvm_horse_schedule tcvm_horse_thread tcvm_horse_runner; do
  copy_base "${ef}.tpack" "$HORSE_BUNDLES/${ef}.tpack" "$VENDOR/tpacks/${ef}.tpack"
done
copy_base pp_os_horse_worker.tpack "$ROOT/bundles/pp_os_horse_worker.tpack"
copy_base pp_horse_worker.tpack    "$ROOT/bundles/pp_horse_worker.tpack"
copy_base pp_horse_server.tpack    "$ROOT/bundles/pp_horse_server.tpack"

echo "==> Packaging opt-in catalog .tpack bundles..."
install -m 0644 "$ROOT/bundles/pp_app_inspector.tpack" "$STAGE/catalog/pp_app_inspector.tpack"
for pair in \
  "demo_plugin.tpack:$TSH_V0/plugins/demo_plugin.tpack" \
  "tcvm_lang_forth.tpack:$TPACK_REPOS/tcvm-lang-forth/bundles/tcvm_lang_forth.tpack" \
  "tcvm_utf8.tpack:$TPACK_REPOS/tcvm-utf8/bundles/tcvm_utf8.tpack" \
  "tcvm_doc_barcode.tpack:$TPACK_REPOS/tcvm-doc-barcode/bundles/tcvm_doc_barcode.tpack" \
  "tcvm_crypto_hash.tpack:$TPACK_REPOS/tcvm-crypto-hash/bundles/tcvm_crypto_hash.tpack" \
  "tcvm_gis_proj.tpack:$TPACK_REPOS/tcvm-gis-proj/bundles/tcvm_gis_proj.tpack" \
  "tcvm_gfx_polyclip.tpack:$TPACK_REPOS/tcvm-gfx-polyclip/bundles/tcvm_gfx_polyclip.tpack" \
  "tcvm_lang_jq.tpack:$TPACK_REPOS/tcvm-lang-jq/bundles/tcvm_lang_jq.tpack" \
  "tcvm_sql_planner.tpack:$TPACK_REPOS/tcvm-sql-planner/bundles/tcvm_sql_planner.tpack"
do
  cname="${pair%%:*}"
  csrc="${pair#*:}"
  if [[ -f "$csrc" ]]; then
    install -m 0644 "$csrc" "$STAGE/catalog/$cname"
  elif [[ -f "$VENDOR/catalog/$cname" ]]; then
    install -m 0644 "$VENDOR/catalog/$cname" "$STAGE/catalog/$cname"
  fi
done

echo "==> Packaging opt-in showcase suite binaries (tuna-office, tuna-git, tuna-maild, tuna-music, tuna-bt)..."
install -m 0755 "$(pick_file "$REPO_ROOT/tuna-office/tuna-office" "$VENDOR/suite/bin/tuna-office")" "$STAGE/suite/bin/tuna-office"
install -m 0755 "$(pick_file "$REPO_ROOT/tuna-git/tuna-git" "$VENDOR/suite/bin/tuna-git")" "$STAGE/suite/bin/tuna-git"
install -m 0755 "$(pick_file "$TPACK_REPOS/tcvm-mail-mta/tuna-maild" "$VENDOR/suite/bin/tuna-maild")" "$STAGE/suite/bin/tuna-maild"
install -m 0755 "$(pick_file "$REPO_ROOT/tuna-music/tuna-music" "$VENDOR/suite/bin/tuna-music")" "$STAGE/suite/bin/tuna-music"
install -m 0755 "$(pick_file "$TPACK_REPOS/tcvm-bt-client/tuna-bt" "$VENDOR/suite/bin/tuna-bt")" "$STAGE/suite/bin/tuna-bt"

echo "==> Building & packaging single-file self-contained executable (dist/pricklypear-linux-x86_64)..."
TUNA_NATIVE="$TUNA_NATIVE" TPACK_REPOS="$TPACK_REPOS" "$ROOT/scripts/build-selfcontained.sh" -o "$ROOT/dist/pricklypear-linux-x86_64"
install -m 0755 "$ROOT/dist/pricklypear-linux-x86_64" "$STAGE/dist/pricklypear-linux-x86_64"

# Normalize permissions and strip group/other write bits before archiving
chmod -R go-w "$STAGE"

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/pricklypear-os-release.tar.gz"
tar -C "$STAGE" --owner=0 --group=0 --numeric-owner -czf "$OUT" .
(cd "$ROOT/dist" && sha256sum pricklypear-os-release.tar.gz > pricklypear-os-release.tar.gz.sha256)
ls -lh "$OUT" "${OUT}.sha256"
