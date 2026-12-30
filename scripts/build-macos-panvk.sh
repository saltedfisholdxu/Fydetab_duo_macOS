#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Build arm64e-apple-macos27.0 libvulkan_panfrost.dylib natively on macOS using Apple clang/ld
# and orb-wrapped prebuilt Linux ARM64 Mesa PanVK host compilers (mesa_clc, panfrost_compile, vtn_bindgen2).
# Applies Fydetab Duo darwin-drm virtual-fd patch, self-binds weak imports, strips ARMv8.3+ PAC
# via rewrite-arm64e-pac.py (for RK3588S ARMv8.2-A), and verifies 8-byte LINKEDIT alignment.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEVICE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_ROOT="${FYDETAB_MACOS_WORK:-$(cd "$DEVICE_DIR/.." && pwd)}"
UNIXNU_DIR="${UNIXNU_DIR:-$WORK_ROOT/refs/UniXNU}"
MALIMETAL_ROOT="${MALIMETAL_ROOT:-$WORK_ROOT/refs/Ken-u-MaliMetal}"
IPADOS_REPO="${IPADOS_REPO:-$HOME/work/project/fydetab_duo_macOS}"
PATCH_DIR="$IPADOS_REPO/UniXNU-fydetabduo/patches/malimetal"
MESA_SRC="${MESA_SRC:-/Volumes/UnixnuWork/malimetal/src/mesa}"
HOST_BIN_LINUX="${HOST_BIN_LINUX:-/mnt/mac/Volumes/UnixnuWork/malimetal/prefix/mesa-host/bin}"
MALI_DIR="$DEVICE_DIR/package/Mali"

OUT_ROOT="${OUT_ROOT:-$WORK_ROOT/cache/malimetal}"
VENV="$OUT_ROOT/venv"
WRAP_BIN="$OUT_ROOT/host-tools-wrap"
SHIM_OUT="$OUT_ROOT/darwin-drm"
MESA_OUT="$OUT_ROOT/mesa-macos27"
J="${JOBS:-6}"

for req in "$MESA_SRC/meson.build" "$MALIMETAL_ROOT/darwin-drm/drm_darwin.c" "$MALI_DIR/mali_uapi.h"; do
  if [ ! -e "$req" ]; then
    echo "FATAL: missing required input: $req" >&2
    exit 1
  fi
done

mkdir -p "$OUT_ROOT" "$WRAP_BIN" "$SHIM_OUT/pkgconfig"

# 1. Host macOS Python venv with Meson + Mako + PyYAML
if [ ! -x "$VENV/bin/meson" ]; then
  echo "=== Creating macOS Meson venv at $VENV ==="
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q -i https://pypi.tuna.tsinghua.edu.cn/simple \
    meson mako pyyaml packaging ply
fi
"$VENV/bin/meson" --version

ORB_BIN="$(command -v orb || echo /usr/local/bin/orb)"
if [ ! -x "$ORB_BIN" ]; then
  echo "FATAL: orb CLI not found" >&2
  exit 1
fi

# 2. Create orb wrappers for Linux ARM64 host Mesa tools (mesa_clc, panfrost_compile, vtn_bindgen2)
for tool in mesa_clc panfrost_compile vtn_bindgen2; do
  cat > "$WRAP_BIN/$tool" <<EOF
#!/usr/bin/env python3
import os, re, subprocess, sys

MAC_PREFIXES = ("/Volumes/", "/Users/", "/Library/", "/private/", "/tmp/", "/var/")
def xlate(arg: str) -> str:
    for p in MAC_PREFIXES:
        if arg.startswith(p):
            return "/mnt/mac" + arg
    # Handle -I/Volumes/..., -o/Volumes/..., --out=/Volumes/..., -fmacro-prefix-map=/Volumes/...
    m = re.match(r'^(-[A-Za-z0-9_-]+=|-[IoL]|-isystem|-include)(/(?:Volumes|Users|Library|private|tmp|var)/.*)$', arg)
    if m:
        return m.group(1) + "/mnt/mac" + m.group(2)
    return arg

cwd = os.getcwd()
linux_cwd = "/mnt/mac" + cwd if any(cwd.startswith(p) for p in MAC_PREFIXES) else cwd
cmd = [
    "$ORB_BIN", "-m", "unixnu-build", "bash", "-c",
    'cd "\$1" && shift && exec "\$@"', "_",
    linux_cwd, "$HOST_BIN_LINUX/$tool",
    *[xlate(a) for a in sys.argv[1:]],
]
raise SystemExit(subprocess.call(cmd))
EOF
  chmod +x "$WRAP_BIN/$tool"
done

SDK="$(xcrun --sdk macosx --show-sdk-path)"
CLANG="$(xcrun --sdk macosx --find clang)"
CLANGXX="$(xcrun --sdk macosx --find clang++)"
AR="$(xcrun --sdk macosx --find ar)"
RANLIB="$(xcrun --sdk macosx --find ranlib)"
STRIP="$(xcrun --sdk macosx --find strip)"
PKGCFG="$(command -v pkg-config)"

# 3. Stage & patch darwin-drm shim without mutating refs/, compile for arm64e-apple-macos27.0
echo "=== Building staged darwin-drm (arm64e-apple-macos27.0) ==="
SHIM="$SHIM_OUT/staged"
rm -rf "$SHIM"
mkdir -p "$SHIM"
cp -a "$MALIMETAL_ROOT/darwin-drm/." "$SHIM/"
DRM_PATCH="$PATCH_DIR/0006-darwin-drm-virtual-fd-and-sysinfo-fallback.patch"
if [ -f "$DRM_PATCH" ]; then
  patch -d "$SHIM" -p1 < "$DRM_PATCH"
fi

"$CLANG" -target arm64e-apple-macos27.0 -isysroot "$SDK" -O2 -Wall -Wextra -fPIC \
  -I"$SHIM/include" -I"$MESA_SRC/include" -I"$MALI_DIR" \
  -c "$SHIM/drm_darwin.c" -o "$SHIM_OUT/drm_darwin.o"
rm -f "$SHIM_OUT/libdrm_darwin.a"
"$AR" rcs "$SHIM_OUT/libdrm_darwin.a" "$SHIM_OUT/drm_darwin.o"
if strings "$SHIM_OUT/drm_darwin.o" | grep -q '/dev/null'; then
  echo "FATAL: /dev/null still present in drm_darwin.o!" >&2
  exit 1
fi
sed -e "s|@PREFIX@|$SHIM|" -e "s|@LIBDIR@|$SHIM_OUT|" "$SHIM/pkgconfig/libdrm.pc.in" > "$SHIM_OUT/pkgconfig/libdrm.pc"

# 4. Cross-file targeting arm64e-apple-macos27.0 with Apple clang/ld (-Wl,-fixup_chains)
CROSS="$OUT_ROOT/mesa-macos27.cross"
FLAGS="'-target', 'arm64e-apple-macos27.0', '-isysroot', '$SDK', '-I$SHIM/include', '-UHAVE___BUILTIN_ADD_OVERFLOW_P', '-UHAVE___BUILTIN_SUB_OVERFLOW_P'"
LFLAGS="$FLAGS, '-Wl,-fixup_chains', '-Wl,-S'"
cat > "$CROSS" <<EOF
[binaries]
c = '$CLANG'
cpp = '$CLANGXX'
objc = '$CLANG'
ar = '$AR'
ranlib = '$RANLIB'
strip = '$STRIP'
pkg-config = '$PKGCFG'
[host_machine]
system = 'darwin'
cpu_family = 'aarch64'
cpu = 'arm64'
endian = 'little'
[properties]
needs_exe_wrapper = true
pkg_config_libdir = ['$SHIM_OUT/pkgconfig']
[built-in options]
c_args = [$FLAGS]
cpp_args = [$FLAGS, '-stdlib=libc++']
objc_args = [$FLAGS]
c_link_args = [$LFLAGS]
cpp_link_args = [$LFLAGS, '-stdlib=libc++']
objc_link_args = [$LFLAGS]
EOF

echo "=== Configuring & building Mesa PanVK (arm64e-apple-macos27.0) ==="
export PATH="$WRAP_BIN:$VENV/bin:/opt/homebrew/bin:/usr/bin:/bin"
unset PKG_CONFIG_PATH PKG_CONFIG_LIBDIR LLVM_CONFIG CLANG_BIN CC CXX CCC_OVERRIDE_OPTIONS

OPTS=(
  -Dvulkan-drivers=panfrost -Dgallium-drivers= -Dplatforms=
  -Dllvm=disabled -Dmesa-clc=system -Dprecomp-compiler=system
  -Dglx=disabled -Degl=disabled -Dgbm=disabled -Dopengl=false -Dgles1=disabled -Dgles2=disabled
  -Dshared-glapi=disabled -Dtools= -Dvideo-codecs= -Dvulkan-layers= -Dxmlconfig=disabled -Dshader-cache=disabled
  -Dvalgrind=disabled -Dlibunwind=disabled -Dlmsensors=disabled -Dzstd=disabled -Dexpat=disabled -Dbuild-tests=false
  -Dbuildtype=release -Db_ndebug=true
)
if [ ! -f "$MESA_OUT/build.ninja" ] || grep -q "HAVE_SECURE_GETENV" "$MESA_OUT/build.ninja"; then
  rm -rf "$MESA_OUT"
  "$VENV/bin/meson" setup "$MESA_OUT" "$MESA_SRC" --cross-file "$CROSS" --wrap-mode=nodownload "${OPTS[@]}"
fi
# Pass -Wl,-undefined,dynamic_lookup ONLY at ninja build/link time (never during meson configure probes)
export CCC_OVERRIDE_OPTIONS='# +-Wl,-undefined,dynamic_lookup'
# Run Meson's regeneration first, then substitute CSF and mempool compile inputs in
# a private build graph. The iPadOS build uses the same unmodified Mesa checkout.
ninja -C "$MESA_OUT" build.ninja
CSF="$MESA_SRC/src/panfrost/vulkan/csf/panvk_vX_cmd_buffer.c"
python3 -B "$SCRIPT_DIR/stage-icon-tls.py" "$CSF" "$MESA_OUT/fydetab-csf/panvk_vX_cmd_buffer.c"
python3 -B "$SCRIPT_DIR/stage-panvk-ninja.py" "$MESA_OUT" "$CSF"
python3 -B "$SCRIPT_DIR/stage-boot19-graphics.py" "$MESA_OUT" "$MESA_SRC/src/panfrost/vulkan/panvk_mempool.c"
ninja -C "$MESA_OUT" -f fydetab.ninja -j"$J" src/panfrost/vulkan/libvulkan_panfrost.dylib
unset CCC_OVERRIDE_OPTIONS

RAW_ICD="$MESA_OUT/src/panfrost/vulkan/libvulkan_panfrost.dylib"
OUT_ICD="$OUT_ROOT/libvulkan_panfrost.macos27.dylib"
cp -f "$RAW_ICD" "$OUT_ICD"

# Self-bind weak flat-namespace Vulkan entrypoint imports (LC_DYLD_CHAINED_FIXUPS)
python3 "$UNIXNU_DIR/scripts/macho-self-bind-weak-imports.py" "$OUT_ICD"

# Tier-1 offline SW-PAC rewrite for ARMv8.2-A RK3588S (DO NOT run llvm-strip -x!)
python3 "$DEVICE_DIR/scripts/rewrite-arm64e-pac.py" "$OUT_ICD" --in-place --verify --stats

# Verify arm64e Mach-O header and 8-byte LINKEDIT symoff/stroff alignment
python3 - "$OUT_ICD" <<'PY'
import struct, sys
data = open(sys.argv[1], "rb").read()
magic, cputype, subtype, _, ncmds = struct.unpack_from("<IIIII", data, 0)
assert (magic, cputype, subtype & 0xFFFFFF) == (0xFEEDFACF, 0x0100000C, 2), f"bad Mach-O header: {magic:#x} {cputype:#x} {subtype:#x}"
at = 32
symoff = stroff = None
has_fixups = False
for _ in range(ncmds):
    cmd, sz = struct.unpack_from("<II", data, at)
    if cmd == 0x2:  # LC_SYMTAB
        symoff, _, stroff, _ = struct.unpack_from("<4I", data, at + 8)
    elif cmd == 0x80000034:  # LC_DYLD_CHAINED_FIXUPS
        has_fixups = True
    at += sz
assert has_fixups, "missing LC_DYLD_CHAINED_FIXUPS"
assert symoff is not None and symoff % 8 == 0 and stroff % 8 == 0, f"misaligned LINKEDIT: symoff={symoff:#x} stroff={stroff:#x}"
print(f"PASS: {sys.argv[1]} arm64e + fixup_chains + 8B-aligned LINKEDIT (symoff={symoff:#x} stroff={stroff:#x})")
PY

ls -lh "$OUT_ICD"
echo "=== PANVK-MACOS27-DONE: $OUT_ICD ==="
