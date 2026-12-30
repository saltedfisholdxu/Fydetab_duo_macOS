#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Build Fydetab Duo (RK3588S) macOS 27.3 (26C5035r / xnu-12377.121.6) arm64e kernel:
#   1. Guardrail: check inline asm in package/ for forbidden Darwin Mach-O ';' separators.
#   2. Run `./unixnu build kernel` (XNU + all board archives + XnuPrelink against 26C5035r).
#   3. Tier-1 offline SW-PAC rewrite (rewrite-arm64e-pac.py --verify --stats).
#   4. Re-seal com.apple.kec.corecrypto __fips_hmacs (seal-fileset-fips-hmacs.py).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEVICE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_ROOT="${FYDETAB_MACOS_WORK:-$(cd "$DEVICE_DIR/.." && pwd)}"
UNIXNU_DIR="${UNIXNU_DIR:-$WORK_ROOT/refs/UniXNU}"
OUT_DIR="${UNIXNU_OUT:-$WORK_ROOT/out}"
CACHE_DIR="${FYDETAB_MACOS_CACHE:-$WORK_ROOT/cache}"
IPSW_PATH="${UNIXNU_IPSW:-/mnt/mac/Volumes/XW-Data/fydetab-macos/ipsw/UniversalMac_27.3_26C5035r_Restore.ipsw}"
KC_DEC="${FYDETAB_MACOS_KERNELCACHE:-$CACHE_DIR/kernelcache.26C5035r.decompressed}"

export PATH="/opt/unixnu-linux/bin:/opt/unixnu-linux/llvm/bin:/opt/unixnu-linux/XcodeDefault.xctoolchain/usr/bin:$PATH"
if [[ -z "${UNIXNU_LLVM_OBJCOPY:-}" ]]; then
  if [[ -x /usr/bin/llvm-objcopy-20 ]]; then
    export UNIXNU_LLVM_OBJCOPY=/usr/bin/llvm-objcopy-20
  elif [[ -x /usr/bin/llvm-objcopy-19 ]]; then
    export UNIXNU_LLVM_OBJCOPY=/usr/bin/llvm-objcopy-19
  else
    export UNIXNU_LLVM_OBJCOPY=/usr/bin/llvm-objcopy
  fi
fi
export UNIXNU_TOOLCHAIN="${UNIXNU_TOOLCHAIN:-/opt/unixnu-linux}"
export FYDETAB_MACOS_KERNELCACHE="$KC_DEC"
export FYDETAB_IONETWORKING_FAMILY="${FYDETAB_IONETWORKING_FAMILY:-$CACHE_DIR/IONetworkingFamily-188}"
export FYDETAB_MACOS_SDK_KERNEL_HEADERS="${FYDETAB_MACOS_SDK_KERNEL_HEADERS:-$CACHE_DIR/macos-sdk-kernel-headers}"
export FYDETAB_MALI_CSFFW="${FYDETAB_MALI_CSFFW:-${IPADOS_REPO:-/mnt/mac/Users/$(id -un)/work/project/fydetab_duo_macOS}/.cache/firmware/mali_csffw.bin}"
export UNIXNU_KERNELCACHE="$KC_DEC"
export UNIXNU_IPSW="$IPSW_PATH"
export JOBS="${JOBS:-6}"

echo "== [1/4] Darwin Mach-O inline asm ';' guardrail =="
python3 - "$DEVICE_DIR/package" <<'PY'
import re, sys
from pathlib import Path

root = Path(sys.argv[1])
bad = []
asm_re = re.compile(r'\b(?:__asm__|asm)\s*(?:volatile\s*)?\(([^)]*)\)', re.S)
str_re = re.compile(r'"((?:\\.|[^"\\])*)"')
for ext in ("*.c", "*.cpp", "*.h"):
    for path in root.rglob(ext):
        if "tests" in path.parts or "Tests" in path.name:
            continue
        text = path.read_text(errors="ignore")
        for m in asm_re.finditer(text):
            body = m.group(1).split(":")[0]
            for sm in str_re.finditer(body):
                if ";" in sm.group(1):
                    line = text.count("\n", 0, m.start()) + 1
                    bad.append(f"{path}:{line}: {sm.group(1)!r}")
if bad:
    sys.exit("ERROR: Darwin Mach-O inline asm uses ';' comment separator:\n  " + "\n  ".join(bad))
print("PASS: zero ';' separators in package/ inline asm")
PY

if [[ ! -f "$KC_DEC" ]]; then
  echo "ERROR: decompressed 26C5035r kernelcache missing: $KC_DEC" >&2
  exit 1
fi

echo "== [2/4] Building XNU 12377.121.6 + archives + prelink (JOBS=$JOBS) =="
cd "$UNIXNU_DIR"
./unixnu defconfig -D "$DEVICE_DIR" --out "$OUT_DIR" fydetabduo_macos_defconfig
nice -n 15 ./unixnu build kernel \
  -D "$DEVICE_DIR" \
  --out "$OUT_DIR" \
  --kernelcache "$KC_DEC" \
  --ipsw "$IPSW_PATH" \
  --jobs "$JOBS"

RAW_KERNEL="$OUT_DIR/fydetabduo/macos-27.3-26C5035r/fydetabduo_macos/kernel/kernel.macho"
SWPAC_KERNEL="$OUT_DIR/fydetabduo/macos-27.3-26C5035r/fydetabduo_macos/kernel/kernel.swpac.macho"
if [[ ! -f "$RAW_KERNEL" ]]; then
  echo "ERROR: prelinked kernel not produced: $RAW_KERNEL" >&2
  exit 1
fi

# Guard against a stale genassym after changing the thread stack size.
XNU_OBJ="${RAW_KERNEL%/kernel/*}/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837"
ASSYM="$XNU_OBJ/osfmk/DEVELOPMENT/assym.s"
if ! grep -qx 0 "$XNU_OBJ/.page-size-mode"; then
  echo "ERROR: the Fydetab macOS stack layout requires 4 KiB pages" >&2
  exit 1
fi
for define in KERNEL_STACK_SIZE KERNEL_STACK_SIZE_NUM INTSTACK_SIZE EXCEPSTACK_SIZE; do
  expected=16384
  if [[ "$define" == KERNEL_STACK_SIZE* ]]; then expected=32768; fi
  if ! grep -Eq "^#define[[:space:]]+$define[[:space:]]+$expected[[:space:]]*$" "$ASSYM"; then
    echo "ERROR: expected $define=$expected in $ASSYM" >&2
    exit 1
  fi
done
echo "PASS: thread stack 32 KiB, interrupt and exception stacks 16 KiB"

echo "== [3/4] Tier-1 offline SW-PAC rewrite (ARMv8.2-A no-PAC) =="
python3 "$DEVICE_DIR/scripts/rewrite-arm64e-pac.py" \
  "$RAW_KERNEL" -o "$SWPAC_KERNEL" --verify --stats

echo "== [4/4] Re-sealing com.apple.kec.corecrypto __fips_hmacs =="
python3 "$DEVICE_DIR/scripts/seal-fileset-fips-hmacs.py" "$SWPAC_KERNEL"

echo "== DONE: $SWPAC_KERNEL =="
ls -lh "$RAW_KERNEL" "$SWPAC_KERNEL"
sha256sum "$RAW_KERNEL" "$SWPAC_KERNEL"
