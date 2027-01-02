#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CRATE="$ROOT/rust/unihome_core"
NATIVE_DIR="$ROOT/custom_components/unihome/_native"

OS="$(uname -s)"
ARCH="$(uname -m)"

case "${OS}:${ARCH}" in
  Darwin:arm64|Darwin:aarch64)
    RUST_TARGET="aarch64-apple-darwin"
    TAG="darwin_arm64"
    EXT="dylib"
    export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}"
    ;;
  Darwin:x86_64)
    RUST_TARGET="x86_64-apple-darwin"
    TAG="darwin_x86_64"
    EXT="dylib"
    export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}"
    ;;
  Linux:x86_64)
    if ldd --version 2>&1 | grep -qi musl; then
      RUST_TARGET="x86_64-unknown-linux-musl"
      TAG="linux_x86_64_musl"
    else
      RUST_TARGET="x86_64-unknown-linux-gnu"
      TAG="linux_x86_64_gnu"
    fi
    EXT="so"
    ;;
  Linux:aarch64|Linux:arm64)
    if ldd --version 2>&1 | grep -qi musl; then
      RUST_TARGET="aarch64-unknown-linux-musl"
      TAG="linux_aarch64_musl"
    else
      RUST_TARGET="aarch64-unknown-linux-gnu"
      TAG="linux_aarch64_gnu"
    fi
    EXT="so"
    ;;
  Linux:armv7l)
    RUST_TARGET="armv7-unknown-linux-musleabihf"
    TAG="linux_armv7l_musl"
    EXT="so"
    ;;
  *)
    echo "Unsupported host platform: ${OS} ${ARCH}" >&2
    exit 1
    ;;
esac

if [ -n "${PYO3_PYTHON:-}" ] && [ -x "${PYO3_PYTHON}" ]; then
  PY="${PYO3_PYTHON}"
elif [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
elif [ -x "/opt/homebrew/bin/python3.14" ]; then
  PY="/opt/homebrew/bin/python3.14"
else
  PY="$(command -v python3.14)"
fi

export CARGO_NET_GIT_FETCH_WITH_CLI="${CARGO_NET_GIT_FETCH_WITH_CLI:-true}"
export PYO3_PYTHON="$PY"

CARGO_HOME_DIR="${CARGO_HOME:-$HOME/.cargo}"
REMAP_FLAGS="--remap-path-prefix=${HOME}=/home --remap-path-prefix=${CARGO_HOME_DIR}/registry/src=/cargo-registry --remap-path-prefix=${CARGO_HOME_DIR}/git/checkouts=/cargo-git --remap-path-prefix=${ROOT}=/src"
case "$RUST_TARGET" in
  aarch64-apple-darwin)
    TARGET_FLAGS="-C link-arg=-undefined -C link-arg=dynamic_lookup -C target-feature=+aes,+sha2 --cfg aes_armv8 --cfg polyval_armv8"
    ;;
  x86_64-apple-darwin)
    TARGET_FLAGS="-C link-arg=-undefined -C link-arg=dynamic_lookup"
    ;;
  aarch64-unknown-linux-musl)
    TARGET_FLAGS="-C target-feature=-crt-static --cfg aes_armv8 --cfg polyval_armv8"
    ;;
  x86_64-unknown-linux-musl|armv7-unknown-linux-musleabihf)
    TARGET_FLAGS="-C target-feature=-crt-static"
    ;;
  aarch64-unknown-linux-gnu)
    TARGET_FLAGS="--cfg aes_armv8 --cfg polyval_armv8"
    ;;
  *)
    TARGET_FLAGS=""
    ;;
esac
export RUSTFLAGS="${TARGET_FLAGS}${TARGET_FLAGS:+ }${REMAP_FLAGS}${RUSTFLAGS:+ $RUSTFLAGS}"

echo "[build_local_native] Building unihome_core ($RUST_TARGET -> $TAG.abi3.so)"
(cd "$CRATE" && cargo build --locked --release --target "$RUST_TARGET")

SRC="$CRATE/target/$RUST_TARGET/release/libunihome_core.$EXT"
DST="$NATIVE_DIR/$TAG.abi3.so"
mkdir -p "$NATIVE_DIR"
cp -f "$SRC" "$DST"
if [ "$OS" = "Darwin" ]; then
  strip -x "$DST"
  install_name_tool -id "@loader_path/$TAG.abi3.so" "$DST"
  codesign --force --sign - "$DST" 2>/dev/null || true
else
  strip --strip-unneeded "$DST" 2>/dev/null || true
fi
chmod 755 "$DST"
ls -lh "$DST"

echo "[build_local_native] Running ExtensionFileLoader smoke test..."
"$PY" - "$DST" <<'PY'
import importlib.machinery, importlib.util, sys
so = sys.argv[1]
loader = importlib.machinery.ExtensionFileLoader("unihome_core", so)
spec = importlib.util.spec_from_file_location("unihome_core", so, loader=loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)
assert m.BACKEND == "rust-native-abi3"
assert m.CatalogEngine().stats()["total_entries"] > 10000
assert m.BleMeshEngine(256).stats()["capacity"] >= 256
assert set(m.CORE_BUILD_INFO["smartcore_modules"]) == {"omni", "hap", "matter", "gemini"}
sb = m.OmniSwitchboard(1500)
assert sb.is_runtime_running() is False
sb.shutdown()
pairing = m.matter_generate_pairing_py(20202021, 3840)
assert pairing["qr_code"].startswith("MT:")
mem = m.HomeMemoryStore(16)
mem.upsert_json("preference", "bedroom", "睡觉25度", ["ac"], 1.0, "m1", 100.0)
assert len(mem) == 1
assert "25度" in mem.render_prompt_context("卧室睡觉", "bedroom", 100.0, 2, 120)
te = m.HouseholdTaskEngine(32, 5.0, 300.0)
assert te.try_acquire_device_slot("d1", "r1", 1.0, 5.0) is True
assert te.release_device_slot("d1", "r1") is True
vd = m.vision_analyze_luma_diff_py(bytes(64), bytes([200] * 64), 8, 8)
assert vd["triggered"] is True and vd["crop"] is not None
print("Smoke OK:", m.SMARTHOME_CORE_VERSION, m.CORE_BUILD_INFO)
PY
