#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Run all host-side unit tests and static safety checks for Fydetab Duo macOS 27.3.
set -euo pipefail

DEVICE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/fydetab-macos-tests.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

echo "== [1/6] SwPacTests (3-tier Software PAC emulator) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacTests.c" -o "$TMP/swpac-tests"
"$TMP/swpac-tests"

echo "== [2/6] SwPacPatcherTests (Tier-2 userspace patcher) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacPatcherTests.c" -o "$TMP/swpac-patcher-tests"
"$TMP/swpac-patcher-tests"

echo "== [3/6] test-rewrite-arm64e-pac.py (Tier-1 offline de-PAC rewriter) =="
python3 "$DEVICE/scripts/test-rewrite-arm64e-pac.py"

echo "== [4/6] test-sdmmc-host.cpp (RK3588 DW-MSHC + write-range gating + PackedSeed) =="
c++ -std=c++17 -Wall -Wextra -Werror "$DEVICE/package/Rk3588Sdmmc/tests/test-sdmmc-host.cpp" -o "$TMP/test-sdmmc"
"$TMP/test-sdmmc"

echo "== [5/6] Zero-Brick eMMC redline, ADT interrupt rule, and <1000B cmdline checks =="
python3 - "$DEVICE" <<'PY'
import re, sys, tomllib
from pathlib import Path

dev = Path(sys.argv[1])
dts = (dev / "dts/fydetabduo.dts").read_text()
if not re.search(r'&emmc\s*\{\s*status\s*=\s*"disabled";', dts):
    sys.exit("FAIL: &emmc is not disabled in dts/fydetabduo.dts!")
if re.search(r'\binterrupts\s*=', dts):
    sys.exit("FAIL: ADT interrupt rule violated: 'interrupts =' found in dts/fydetabduo.dts!")

board = tomllib.loads((dev / "board.toml").read_text())
args = board["payload"]["kernel_args"]
cmdline = " ".join(args)
if len(cmdline) >= 880:
    sys.exit(f"FAIL: board.toml default kernel_args is {len(cmdline)} bytes (>= 880 budget)")
print(f"PASS: eMMC disabled, no ADT interrupts, default kernel_args={len(cmdline)}/880 bytes")
PY

echo "== [6/6] Darwin Mach-O inline asm ';' guardrail =="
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

echo "ALL 6 HOST TEST SUITES & GUARDRAILS PASSED!"
