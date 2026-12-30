#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Build arm64e-apple-darwin Rust metal2vulkan bridge (libnative_metal_bridge.a) natively on macOS.
# Keeps fat-LTO + codegen-units=1 and Fydetab Duo m2v patches 0003 (no TileReach) + 0004 (8 MiB stacks).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEVICE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_ROOT="${FYDETAB_MACOS_WORK:-$(cd "$DEVICE_DIR/.." && pwd)}"
MALIMETAL_ROOT="${MALIMETAL_ROOT:-$WORK_ROOT/refs/Ken-u-MaliMetal}"
M2V="${M2V:-/Volumes/UnixnuWork/malimetal/m2v}"
OUT="${OUT:-$WORK_ROOT/cache/malimetal/bridge-out}"
LLVM_AS="${LLVM_AS:-/opt/homebrew/opt/llvm/bin/llvm-as}"
BRIDGE_RS="$MALIMETAL_ROOT/metal-plugin/bridge/NativeMetalBridge.rs"
SCANOUT_LL="$MALIMETAL_ROOT/metal-plugin/bridge/scanout_convert.ll"

for req in "$M2V/crates/metal2vulkan/Cargo.toml" "$BRIDGE_RS" "$SCANOUT_LL" "$LLVM_AS"; do
  if [ ! -e "$req" ]; then
    echo "FATAL: missing required input: $req" >&2
    exit 1
  fi
done

# Guardrail (Hard Safety Rule #7): verify 0003 & 0004 are applied in M2V
if ! grep -q 'if !tile_reach_capture_enabled()' "$M2V/crates/metal2vulkan-runtime/src/render/capture.rs"; then
  echo "FATAL: 0003 TileReach capture guard missing in $M2V!" >&2
  exit 1
fi
if ! grep -q "DEFAULT_RUNTIME_STACK_BYTES" "$M2V/crates/metal2vulkan-runtime/src/exit_guard.rs"; then
  echo "FATAL: 0004-apple-8mb-compiler-thread-stack.patch is NOT applied in $M2V!" >&2
  exit 1
fi
if ! grep -q "has_compile_stack" "$M2V/crates/metal2vulkan-runtime/src/device/compiles.rs"; then
  echo "FATAL: 0004 compile stack check missing in $M2V!" >&2
  exit 1
fi

mkdir -p "$OUT"
python3 -B "$SCRIPT_DIR/stage_macos_metal.py" "$MALIMETAL_ROOT/metal-plugin" "$OUT/macos-src"
BRIDGE_RS="$OUT/macos-src/bridge/NativeMetalBridge.rs"
if [ ! -f "$OUT/Cargo.lock" ] && [ -f "/Volumes/UnixnuWork/malimetal/bridge-out/Cargo.lock" ]; then
  cp "/Volumes/UnixnuWork/malimetal/bridge-out/Cargo.lock" "$OUT/Cargo.lock"
fi

unset CCC_OVERRIDE_OPTIONS
"$LLVM_AS" -o "$OUT/runtime_examples.air" "$M2V/crates/metal2vulkan-validation/fixtures/public/examples/runtime_examples.ll"
"$LLVM_AS" -o "$OUT/function_constant.air" "$M2V/crates/metal2vulkan-validation/fixtures/public/kernel_function_constant_gate_fold.ll"
"$LLVM_AS" -o "$OUT/scanout_convert.air" "$SCANOUT_LL"

# The iPadOS build shares the upstream translator. Patch only the private
# build input and fingerprint the actual patched sources for cache invalidation.
M2V_COMMIT=$(git -C "$M2V" rev-parse HEAD)
# Cargo requires this workspace to be a sibling of the bridge workspace.
PRIVATE_M2V=$(mktemp -d "$(dirname "$OUT")/macos-m2v.XXXXXXXX")
trap 'rm -rf -- "$PRIVATE_M2V"' EXIT
cp "$M2V/Cargo.toml" "$PRIVATE_M2V/"
cp -R "$M2V/crates" "$PRIVATE_M2V/"
M2V="$PRIVATE_M2V"
patch -d "$M2V" -p1 -F 0 -f -i "$DEVICE_DIR/patches/malimetal/0006-macos-private-alias.patch"
patch -d "$M2V" -p1 -F 0 -f -i "$DEVICE_DIR/patches/malimetal/0007-macos-rk3588-compiler-throttle-and-gpl-feedback.patch"
patch -d "$M2V" -p1 -F 0 -f -i "$DEVICE_DIR/patches/malimetal/0008-macos-pipeline-progress.patch"
patch -d "$M2V" -p1 -F 0 -f -i "$DEVICE_DIR/patches/malimetal/0009-macos-linked-displacement.patch"
patch -d "$M2V" -p1 -F 0 -f -i "$DEVICE_DIR/patches/malimetal/0010-macos-private-targets.patch"
RUNTIME_ID="$((echo "$M2V_COMMIT"; cd "$M2V" && find crates Cargo.toml -type f -not -path '*/target/*' | sort | xargs shasum -a 256) | shasum -a 256 | cut -c1-32)"
echo "RUNTIME_ID=$RUNTIME_ID"

cat > "$OUT/Cargo.toml" <<TOML
[package]
name = "native-metal-bridge"
version = "0.1.0"
edition = "2024"
rust-version = "1.98"
[workspace]
[lib]
crate-type = ["staticlib"]
path = "$BRIDGE_RS"
[dependencies]
metal2vulkan = { path = "$M2V/crates/metal2vulkan", features = ["ash"] }
metal2vulkan-runtime = { path = "$M2V/crates/metal2vulkan-runtime" }
libc = "0.2"
sha2 = { version = "0.10", features = ["asm"] }
[profile.release]
panic = "unwind"
debug = 1
lto = "fat"
codegen-units = 1
TOML

SDK="$(xcrun --sdk macosx --show-sdk-path)"
export NMB_FIXTURE_AIR="$OUT/runtime_examples.air"
export NMB_FC_AIR="$OUT/function_constant.air"
export NMB_SCANOUT_AIR="$OUT/scanout_convert.air"
export NMB_RUNTIME_ID="$RUNTIME_ID"
export RUSTC_BOOTSTRAP=1
# arm64e-apple-darwin defaults to RCpc2. On RK3588S the unscaled
# acquire/release instructions trap, including in render::Program::drop.
# Keep the Darwin ABI and acquire/release ordering, and build std the same way.
if [[ -n "${CARGO_ENCODED_RUSTFLAGS:-}" ]]; then
  export CARGO_ENCODED_RUSTFLAGS="$CARGO_ENCODED_RUSTFLAGS"$'\x1f''-Ctarget-feature=-rcpc2'
else
  export RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-Ctarget-feature=-rcpc2"
fi
export MACOSX_DEPLOYMENT_TARGET=27.0
export SDKROOT="$SDK"
export CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse

cd "$OUT"
cargo +1.98.0 -Z build-std=std,panic_unwind build --release \
  --config 'source.crates-io.replace-with="rsproxy-sparse"' \
  --config 'source.rsproxy-sparse.registry="sparse+https://rsproxy.cn/index/"' \
  --manifest-path "$OUT/Cargo.toml" \
  --target arm64e-apple-darwin \
  --target-dir "$OUT/target"

LIB="$OUT/target/arm64e-apple-darwin/release/libnative_metal_bridge.a"
ls -lh "$LIB"
echo "=== MACOS27-BRIDGE-DONE: $LIB ==="
