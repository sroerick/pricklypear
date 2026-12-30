#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained, single-file Pricklypear OS executable (Linux x86-64).
#
# Flow 1 (Fresh base OS):
#   ./scripts/build-selfcontained.sh
#   -> dist/pricklypear-linux-x86_64
#
# Flow 2 (Pre-seeded with a user's personal CAS snapshot & Drive blobs):
#   ./scripts/build-selfcontained.sh \
#     --snapshot-store /path/to/store --user alice [--snapshot-blobs /path/to/blobs] \
#     -o dist/pricklypear-alice-linux-x86_64

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/.." && pwd)"
TUNA_NATIVE="${TUNA_NATIVE:-$REPO_ROOT/tuna-native}"
TPACK_REPOS="${TPACK_REPOS:-$REPO_ROOT/tpack-repos}"
HORSE_BUNDLES="$TPACK_REPOS/tcvm-horse/bundles"
SEED="$TUNA_NATIVE/seed"
LIBS="$TUNA_NATIVE/libraries"
VENDOR="$ROOT/vendor"
LAUNCHER_STUB="$ROOT/deploy/pricklypear-launcher.sh"

OUT="$ROOT/dist/pricklypear-linux-x86_64"
SNAP_STORE=""
SNAP_BLOBS=""
SNAP_USER=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -o|--out) OUT="$2"; shift 2 ;;
    --snapshot-store) SNAP_STORE="$2"; shift 2 ;;
    --snapshot-blobs) SNAP_BLOBS="$2"; shift 2 ;;
    --user) SNAP_USER="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [-o dist/pricklypear-linux-x86_64] [--snapshot-store DIR --user NAME [--snapshot-blobs DIR]]"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

pick_file() {
  local p
  for p in "$@"; do
    if [[ -n "$p" && -f "$p" ]]; then
      echo "$p"
      return 0
    fi
  done
  echo "Missing required input (tried: $*)" >&2
  return 1
}

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/pp-selfcontained-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/bin" "$STAGE/tpacks"

install -m 0755 "$(pick_file "$TUNA_NATIVE/bin/tcvm" "$VENDOR/bin/tcvm")" "$STAGE/bin/tcvm"
install -m 0755 "$ROOT/deploy/pp-blobd" "$STAGE/bin/pp-blobd"
install -m 0755 "$ROOT/bundles/pp-blobd-bin" "$STAGE/bin/pp-blobd-bin"
install -m 0755 "$ROOT/deploy/pp-horse-worker-run" "$STAGE/bin/pp-horse-worker-run"
install -m 0755 "$ROOT/bundles/pp-horse-worker-bin" "$STAGE/bin/pp-horse-worker-bin"
install -m 0755 "$ROOT/deploy/pp-syncd" "$STAGE/bin/pp-syncd"
install -m 0755 "$ROOT/bundles/pp-syncd-bin" "$STAGE/bin/pp-syncd-bin"

copy_base() {
  local name="$1"; shift
  install -m 0644 "$(pick_file "$@")" "$STAGE/tpacks/$name"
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

if [[ -n "$SNAP_STORE" ]]; then
  mkdir -p "$STAGE/snapshot/store"
  cp -a "$SNAP_STORE/." "$STAGE/snapshot/store/"
  if [[ -n "$SNAP_USER" ]]; then
    printf '%s\n' "$SNAP_USER" > "$STAGE/snapshot/user"
  fi
  if [[ -n "$SNAP_BLOBS" && -d "$SNAP_BLOBS" ]]; then
    mkdir -p "$STAGE/snapshot/blobs"
    cp -a "$SNAP_BLOBS/." "$STAGE/snapshot/blobs/"
  fi
fi

mkdir -p "$(dirname "$OUT")"
TMP_TAR="$STAGE.tar.gz"
tar -C "$STAGE" --owner=0 --group=0 --numeric-owner -czf "$TMP_TAR" .

cat "$LAUNCHER_STUB" "$TMP_TAR" > "$OUT"
chmod 0755 "$OUT"
rm -f "$TMP_TAR"
(cd "$(dirname "$OUT")" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
ls -lh "$OUT" "${OUT}.sha256"
