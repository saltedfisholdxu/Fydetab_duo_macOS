#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Run all host-side unit tests and static safety checks for Fydetab Duo macOS 27.3.
set -euo pipefail

DEVICE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/fydetab-macos-tests.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

echo "== [1/7] SwPacTests (3-tier Software PAC emulator) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacTests.c" -o "$TMP/swpac-tests"
"$TMP/swpac-tests"

echo "== [2/7] SwPacPatcherTests (Tier-2 userspace patcher) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacPatcherTests.c" -o "$TMP/swpac-patcher-tests"
"$TMP/swpac-patcher-tests"

echo "== [3/7] test-rewrite-arm64e-pac.py (Tier-1 offline de-PAC rewriter) =="
python3 "$DEVICE/scripts/test-rewrite-arm64e-pac.py"

echo "== [4/7] test-sdmmc-host.cpp (RK3588 DW-MSHC + write-range gating + PackedSeed) =="
c++ -std=c++17 -Wall -Wextra -Werror "$DEVICE/package/Rk3588Sdmmc/tests/test-sdmmc-host.cpp" -o "$TMP/test-sdmmc"
"$TMP/test-sdmmc"

echo "== [5/7] Zero-Brick eMMC redline, ADT interrupt rule, ASCII EFI titles, and <1000B cmdline checks =="
python3 - "$DEVICE" <<'PY'
import re, sys, tomllib
from pathlib import Path

dev = Path(sys.argv[1])
dts = (dev / "dts/fydetabduo.dts").read_text()
if not re.search(r'&emmc\s*\{\s*status\s*=\s*"disabled";', dts):
    sys.exit("FAIL: &emmc is not disabled in dts/fydetabduo.dts!")
if re.search(r'\binterrupts\s*=', dts):
    sys.exit("FAIL: ADT interrupt rule violated: 'interrupts =' found in dts/fydetabduo.dts!")

board_text = (dev / "board.toml").read_text(encoding="utf-8")
board = tomllib.loads(board_text)
for field in (board["board"]["description"], board["payload"]["title"], board["payload"]["install"]["title"], board["payload"]["install"]["confirm"]):
    if not field.isascii():
        sys.exit(f"FAIL: non-ASCII character in board.toml EFI/board string (UniXNUAsciiToUnicode drops >0x7F): {field!r}")
args = board["payload"]["kernel_args"]
cmdline = " ".join(args)
if len(cmdline) >= 880:
    sys.exit(f"FAIL: board.toml default kernel_args is {len(cmdline)} bytes (>= 880 budget)")
if not cmdline.isascii():
    sys.exit("FAIL: non-ASCII character in board.toml kernel_args!")

# Static publication-order invariant: gFydetabStoreOwner must be published BEFORE native_emmc_ready in NativeSdmmc::start()
sdmmc_src = (dev / "package/Rk3588Sdmmc/NativeSdmmc.cpp").read_text()
m_start = re.search(r"bool\s+NativeSdmmc::start\s*\([^)]*\)\s*\{.*?\n\}", sdmmc_src, re.S)
if not m_start:
    sys.exit("FAIL: NativeSdmmc::start() not found")
body = re.sub(r"//.*", "", m_start.group(0))
i_owner = body.find("gFydetabStoreOwner")
i_ready = body.find("native_emmc_ready")
if i_owner < 0 or i_ready < 0 or i_owner > i_ready:
    sys.exit(f"FAIL: race invariant violated in NativeSdmmc::start(): gFydetabStoreOwner ({i_owner}) must precede native_emmc_ready ({i_ready})")

print(f"PASS: eMMC disabled, no ADT interrupts, ASCII EFI strings, store-before-ready order OK, default kernel_args={len(cmdline)}/880 bytes")
PY

echo "== [6/7] Darwin Mach-O inline asm ';' guardrail =="
python3 - "$DEVICE/package" <<'PY'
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
    sys.exit("FAIL: forbidden ';' inside Darwin Mach-O inline asm:\n  " + "\n  ".join(bad))
print("PASS: zero ';' separators in package/ inline asm")
PY

echo "== [7/7] LinkStubs.c ABI & non-blocking fence contract test =="
cat > "$TMP/test-link-stubs.c" <<'EOF'
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern bool mali_clean_caches(void);
extern int fydetab_wifi_get_mac(uint8_t mac[6]);
extern int fydetab_wifi_tx_active(void);
extern int fydetab_wifi_tx_mbuf(void *m);
extern bool native_adreno_both_rings_fences(uint32_t *, uint32_t *, uint32_t *, uint32_t *);
extern bool native_adreno_fences(uint32_t *, uint32_t *);
extern bool native_adreno_fences_detail(uint32_t *, uint32_t *, uint32_t *);
extern bool native_adreno_surface_fence(uint64_t, uint64_t, uint64_t, void *);
extern bool native_dpu_ubwc_companion_matches(uint64_t, const void *, bool);
extern int native_gpu_trace_enabled(void);

int main(void) {
    assert(mali_clean_caches() == false);
    uint8_t mac[6] = {0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF};
    assert(fydetab_wifi_get_mac(mac) != 0);
    assert(fydetab_wifi_tx_active() == 0);
    assert(fydetab_wifi_tx_mbuf(NULL) != 0);

    uint32_t a = 9, b = 9, c = 9, d = 9, detail[3] = {9, 9, 9};
    assert(native_adreno_both_rings_fences(&a, &b, &c, &d) == true);
    assert(a == 0 && b == 0 && c == 0 && d == 0);
    a = 9; b = 9;
    assert(native_adreno_fences(&a, &b) == true && a == 0 && b == 0);
    a = 9; b = 9;
    assert(native_adreno_fences_detail(&a, &b, detail) == true && a == 0 && b == 0 && detail[2] == 4);

    uint32_t sfi[9];
    memset(sfi, 0x5A, sizeof(sfi));
    assert(native_adreno_surface_fence(0x1000, 0x2000, 0x3000, sfi) == true);
    for (unsigned i = 0; i < 9; ++i) assert(sfi[i] == 0);

    assert(native_dpu_ubwc_companion_matches(0, NULL, false) == true);
    assert(native_dpu_ubwc_companion_matches(0, NULL, true) == false);
    assert(native_gpu_trace_enabled() == 0);
    puts("PASS: LinkStubs.c ABI & non-blocking fence contract verified");
    return 0;
}
EOF
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/LinkStubs.c" "$TMP/test-link-stubs.c" -o "$TMP/test-link-stubs"
"$TMP/test-link-stubs"

echo "ALL 7 HOST TEST SUITES & GUARDRAILS PASSED!"
