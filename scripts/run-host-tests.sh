#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Run all host-side unit tests and static safety checks for Fydetab Duo macOS 27.3.
set -euo pipefail

DEVICE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/fydetab-macos-tests.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

echo "== [1/22] SwPacTests (3-tier Software PAC emulator) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacTests.c" -o "$TMP/swpac-tests"
"$TMP/swpac-tests"

echo "== [2/22] SwPacPatcherTests (Tier-2 userspace patcher) =="
cc -std=c11 -O2 -Wall -Wextra -Werror "$DEVICE/package/SwPac/SwPacPatcherTests.c" -o "$TMP/swpac-patcher-tests"
"$TMP/swpac-patcher-tests"

echo "== [3/22] test-rewrite-arm64e-pac.py (Tier-1 offline de-PAC rewriter) =="
python3 "$DEVICE/scripts/test-rewrite-arm64e-pac.py"

echo "== [4/22] test-sdmmc-host.cpp (RK3588 DW-MSHC + write-range gating + PackedSeed) =="
c++ -std=c++17 -Wall -Wextra -Werror "$DEVICE/package/Rk3588Sdmmc/tests/test-sdmmc-host.cpp" -o "$TMP/test-sdmmc"
"$TMP/test-sdmmc"

echo "== [5/22] Zero-Brick eMMC redline, ADT interrupt rule, ASCII EFI titles, and <1000B cmdline checks =="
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
for req in ("use_contiguous_hint=0", "wdt=-1", "debug=0x14e", "sw-pac=canonical", "sdmmc-boot-manifest=0", "rk3588-gpu-min=400", "mali=8", "mali-metal=1", "gpu-addon=1", "no-lc=1"):
    if req not in args:
        sys.exit(f"FAIL: board.toml kernel_args missing required {req!r}")
if board.get("payload", {}).get("dram_size") != "0x1C0000000":
    sys.exit(f"FAIL: board.toml payload.dram_size must be 0x1C0000000 to adopt lower bank RAM")
if "reg = <0 0x40000000 1 0xC0000000>;" not in dts:
    sys.exit("FAIL: dts/fydetabduo.dts memory node must span 0x40000000 + 0x1C0000000")
chosen_u32 = board.get("adt", {}).get("chosen", {}).get("u32", {})
if chosen_u32.get("kernel-ctrr-to-be-enabled") != 0:
    sys.exit(f"FAIL: board.toml missing [adt.chosen.u32] kernel-ctrr-to-be-enabled = 0 (got {chosen_u32!r})")
prod_u32 = board.get("adt", {}).get("product", {}).get("u32", {})
if "partially-occluded-display" in prod_u32:
    sys.exit("FAIL: board.toml must not set presence-only partially-occluded-display")
os_rem = board.get("os_overrides", {}).get("macos-27.3-26C5035r", {}).get("remove", [])
if "adt.product.u32.partially-occluded-display" not in os_rem:
    sys.exit("FAIL: board.toml must remove inherited adt.product.u32.partially-occluded-display in os_overrides")

# Static invariants in NativeSdmmc.cpp:
#  1) gFydetabStoreOwner AND initKlog() must precede native_emmc_ready in NativeSdmmc::start()
#  2) FYDETAB_MACOS27 originalStorageClassMatches() checks kextBase->getSuperClass() == service
sdmmc_src = (dev / "package/Rk3588Sdmmc/NativeSdmmc.cpp").read_text()
m_start = re.search(r"bool\s+NativeSdmmc::start\s*\([^)]*\)\s*\{.*?\n\}", sdmmc_src, re.S)
if not m_start:
    sys.exit("FAIL: NativeSdmmc::start() not found")
body = re.sub(r"//.*", "", m_start.group(0))
i_owner = body.find("gFydetabStoreOwner")
i_klog = body.find("initKlog()")
i_ready = body.find("native_emmc_ready")
if i_owner < 0 or i_klog < 0 or i_ready < 0 or i_owner > i_ready or i_klog > i_ready:
    sys.exit(f"FAIL: race invariant violated in NativeSdmmc::start(): owner={i_owner}, initKlog={i_klog}, ready={i_ready}")
if "kextBase->getSuperClass() == service" not in sdmmc_src:
    sys.exit("FAIL: NativeSdmmc.cpp missing FYDETAB_MACOS27 kext IOBlockStorageDevice parent check")
if "panicResetBus()" not in sdmmc_src or "kernel_debugger_entry_count" not in sdmmc_src:
    sys.exit("FAIL: NativeSdmmc.cpp missing panic-context bus takeover for FYDELOG2")
disp_py = (dev / "scripts/build-fydetab-display.py").read_text()
if "NATIVE_LEGACY_CLEAR_SWAP_QUEUE 1" not in disp_py or "are_timings_enabled() const=0" not in disp_py:
    sys.exit("FAIL: build-fydetab-display.py must use NATIVE_LEGACY_CLEAR_SWAP_QUEUE (26C5035r slot 470=are_timings_enabled, slot 471=clear_up_swap_queue_gated)")

# Static invariants in kernel patches, KeyStoreProbe, and ESP packager
halt_patch = (dev / "patches/xnu-12377/23-fydetab-psci-halt-system-off.patch").read_text()
if "type == kPERestartCPU || type == kPEPanicRestartCPU" in halt_patch or "panic halted on screen" not in halt_patch:
    sys.exit("FAIL: 23-fydetab-psci-halt-system-off.patch must halt on kPEPanicRestartCPU instead of instant reboot")
uct_patch = (dev / "patches/xnu-12377/25-rk3588-sctlr-uct.patch").read_text()
if "SCTLR_OTHER" not in uct_patch:
    sys.exit("FAIL: 25-rk3588-sctlr-uct.patch must patch SCTLR_OTHER (SCTLR_EXTRA is unused on xnu-12377)")
ks_src = (dev / "package/KeyStoreProbe.cpp").read_text()
if "native_aks_per_user_not_found(void) { return -1; }" not in ks_src or "native_aks_soft_screen_lock(void) { return -1; }" not in ks_src:
    sys.exit("FAIL: KeyStoreProbe.cpp must return -1 for macOS 27.3 AKS defaults")
esp_src = (dev / "scripts/pack-fydetab-macos-esp.sh").read_text()
if '"cpumask", "1"' in esp_src or '"cpumask", "16"' not in esp_src:
    sys.exit("FAIL: pack-fydetab-macos-esp.sh safe-1cpu must use cpumask=16 (boot CPU cpu4 bit 4)")
series_lines = [l.strip() for l in (dev / "patches/xnu-12377/series").read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
for req_patch in ("32-rk3588-wcomb-lower-dram.patch", "33-fydetab-vcputc-panic-lockless.patch", "34-fydetab-mali-gpu-bundle.patch", "35-fydetab-cons-ops-index-writable.patch", "36-fydetab-panic-klog-flush.patch", "37-fydetab-range-file-backed.patch", "38-fydetab-login-fatal-signal.patch", "39-fydetab-kernel-stack.patch", "40-fydetab-session-events.patch", "41-fydetab-gpu-sandbox-mig.patch", "42-fydetab-addon-bluetool.patch", "43-fydetab-getattrlist-dataprotect.patch"):
    if req_patch not in series_lines:
        sys.exit(f"FAIL: {req_patch} missing from patches/xnu-12377/series")
stack_patch = (dev / "patches/xnu-12377/39-fydetab-kernel-stack.patch").read_text()
if "+#define KERNEL_STACK_MULTIPLIER (2)" not in stack_patch or any(arg.split("=")[0] == "kernel_stack_pages" for arg in args):
    sys.exit("FAIL: use 32 KiB compile-time thread stacks without a boot override")
# TUNABLES runs before the log lock exists. Keep the banner first for FYDELOG2.
if '+++ b/osfmk/kern/stack.c' in stack_patch or '+++ b/osfmk/kern/startup.c' not in stack_patch or not re.search(
        r'log kernel version \*/\n\+\s*printf\("fydetab: thread stack=', stack_patch):
    sys.exit("FAIL: report thread stack after the Darwin banner, never in early stack_init")

wcomb_patch = (dev / "patches/xnu-12377/32-rk3588-wcomb-lower-dram.patch").read_text()
if "0xF0000000ULL" not in wcomb_patch or "PMAP_MAP_BD_WCOMB" not in wcomb_patch or "VM_WIMG_WCOMB" not in wcomb_patch or "is_dram_addr(addr)" not in wcomb_patch:
    sys.exit("FAIL: 32-rk3588-wcomb-lower-dram.patch must exclude RK3588 MMIO [0xF0000000,0x100000000) in is_dram_addr() and cover WCOMB")
mali_bundle_patch = (dev / "patches/xnu-12377/34-fydetab-mali-gpu-bundle.patch").read_text()
if "NativeMaliMetal.bundle/Contents/Info.plist" not in mali_bundle_patch or "NativeMaliMetal.cache" not in mali_bundle_patch:
    sys.exit("FAIL: 34-fydetab-mali-gpu-bundle.patch must look up NativeMaliMetal.bundle and NativeMaliMetal.cache")
swpac_patcher_src = (dev / "package/SwPac/PipaSwPacPatcher.cpp").read_text()
if 'commEq(comm, "WindowServer")' in swpac_patcher_src:
    sys.exit("FAIL: PipaSwPacPatcher.cpp must NOT rewrite standalone WindowServer Mach-O text (causes AMFI vc=0 respawn kill)")
vc_patch = (dev / "patches/xnu-12377/33-fydetab-vcputc-panic-lockless.patch").read_text()
if "kernel_debugger_entry_count > 0" not in vc_patch or "gc_enabled || lockless" not in vc_patch or "fydetab-vc-keep" not in vc_patch:
    sys.exit("FAIL: 33-fydetab-vcputc-panic-lockless.patch must bypass gc_enabled during panic and honor fydetab-vc-keep in gc_pause")
if "disableConsoleOutput = 0" not in halt_patch:
    sys.exit("FAIL: 23-fydetab-psci-halt-system-off.patch must clear disableConsoleOutput on kPEPanicBegin")
cons_patch = (dev / "patches/xnu-12377/35-fydetab-cons-ops-index-writable.patch").read_text()
if "-SECURITY_READ_ONLY_LATE(uint32_t) cons_ops_index" not in cons_patch or "cons_ops_index != SERIAL_CONS_OPS" not in cons_patch:
    sys.exit("FAIL: 35-fydetab-cons-ops-index-writable.patch must move cons_ops_index out of SECURITY_READ_ONLY_LATE")
if '"macos-live-log"' not in esp_src or '"fydetab-vc-keep"' not in esp_src:
    sys.exit("FAIL: pack-fydetab-macos-esp.sh missing macos-live-log (fydetab-vc-keep=1) boot entry")
klog_patch = (dev / "patches/xnu-12377/29-fydetab-sdmmc-klog.patch").read_text()
if "fydetab_klog_record(str, size)" not in klog_patch or "fydetab_klog_record(&c, 1)" not in klog_patch or "_cnputc(char c, bool poll)" in klog_patch:
    sys.exit("FAIL: 29-fydetab-sdmmc-klog.patch must record in console_write & console_write_unbuffered (not post-ring _cnputc)")
usb_src = (dev / "package/FydetabUsb/NativeUsb.cpp").read_text()
if re.search(r"\b(bzero|memset)\s*\(", usb_src):
    sys.exit("FAIL: package/FydetabUsb/NativeUsb.cpp must not call bzero/memset on DMA pools (use zeroDma to avoid dc zva)")
if "kbdRingPush(" not in usb_src or "native_usb_kbd_ring" not in usb_src:
    sys.exit("FAIL: NativeUsb.cpp must push keyboard reports into lock-free native_usb_kbd_ring")
hid_src = (dev / "package/FydetabHid/FydetabMacHidInput.cpp").read_text()
if "!(seq & 1u) && seq != lastKbdSeq" in hid_src:
    sys.exit("FAIL: FydetabMacHidInput.cpp must NOT gate native_usb_kbd_seq on !(seq & 1u) (drops odd key-downs!)")
if "kbdRingPop(" not in hid_src or "rotateMouseDelta(" not in hid_src or "unsigned mrot = 90u;" not in hid_src:
    sys.exit("FAIL: FydetabMacHidInput.cpp must drain kbdRingPop and default touchpad rotation to 90 deg")
mali_src = (dev / "package/Mali/Mali.cpp").read_text()
if "unsigned mib = 1280;" not in mali_src or "kPoolMax = 768" not in mali_src:
    sys.exit("FAIL: Mali.cpp must default FYDETAB_MACOS27 BO pool to 1280 MiB (kPoolMax=768)")
vop_src = (dev / "package/FydetabVopDirect/FydetabVopDirect.cpp").read_text()
if "fydetab_vop_dpu_backend_init" not in vop_src or "fydetab_vop_panic_show_console" not in vop_src or "fydetab_vop_note_swap" not in vop_src or "fydetab_vop_bind_request" not in vop_src:
    sys.exit("FAIL: FydetabVopDirect.cpp must provide dpu backend, panic console restore, and per-request swap fence hooks")
if "mappingSerial != vopFenceSerial" in vop_src:
    sys.exit("FAIL: FydetabVopDirect.cpp must NOT key fence state on mutable DirectSlot::used (mappingSerial)")
if "static inline boolean_t evb10_range_is_file_backed" in mali_src or "extern \"C\" boolean_t evb10_range_is_file_backed" not in mali_src:
    sys.exit("FAIL: Mali.cpp must link strong evb10_range_is_file_backed from XNU (not stubbed to 0)")
if "postFlush = 1;" not in mali_src:
    sys.exit("FAIL: Mali.cpp must default mali-postflush=1 on FYDETAB_MACOS27 for non-coherent VOP2 direct scanout")
sdmmc_host_h = (dev / "package/Rk3588Sdmmc/SdmmcHost.h").read_text()
if "dmaEnabled_ = false;" not in sdmmc_host_h or "multiBlock_ = false;" not in sdmmc_host_h:
    sys.exit("FAIL: SdmmcHost.h panicResetBus() must force 1-block PIO (dmaEnabled_=false, multiBlock_=false)")
if "commitSlotHeader(pos + rawBytes)" not in sdmmc_src:
    sys.exit("FAIL: NativeSdmmc.cpp flushKlogNow() must commit FYDESLT1 header incrementally per chunk in panic context")
panic_flush_patch = (dev / "patches/xnu-12377/36-fydetab-panic-klog-flush.patch").read_text()
if "panic_spin_forever" not in panic_flush_patch or "paniclog_flush" not in panic_flush_patch or "fydetab_klog_flush_now" not in panic_flush_patch:
    sys.exit("FAIL: 36-fydetab-panic-klog-flush.patch must hook debug.c panic string, nested panic, panic_spin_forever, and model_dep.c paniclog_flush")
file_backed_patch = (dev / "patches/xnu-12377/37-fydetab-range-file-backed.patch").read_text()
if "evb10_range_is_file_backed(" not in file_backed_patch or "vnode_pager_lookup_vnode(" not in file_backed_patch:
    sys.exit("FAIL: 37-fydetab-range-file-backed.patch must implement evb10_range_is_file_backed via vnode_pager_lookup_vnode")
if "fydetab_vop_panic_show_console" not in halt_patch:
    sys.exit("FAIL: 23-fydetab-psci-halt-system-off.patch must restore VOP2 console on kPEPanicBegin")
if "kIOMapWriteCombineCache" not in disp_py or "unsigned v=0;PE_parse_boot_argn(kArg,&v,sizeof v);" not in disp_py or "fydetab_vop_bind_request(request)" not in disp_py:
    sys.exit("FAIL: build-fydetab-display.py must map bootMapping Write-Combine, default legacy-relbuf-info=0, and bind request in gpuWrote()")

print(f"PASS: eMMC disabled, no ADT interrupts, ASCII/CTRR/wdt/panic-halt/UCT/AKS/SDMMC/WCOMB/vcputc/klog/USB/HID/VOP2/Mali invariants OK, default kernel_args={len(cmdline)}/880 bytes")

# Verify fydeos-lan-flash-macos.sh dualboot merge helper (ordering after xnu-gui-log, [ui] upsert, idempotency, hotkeys 1-9)
flasher_src = (dev / "scripts/fydeos-lan-flash-macos.sh").read_text(encoding="utf-8")
m_helper = re.search(r"# --- BEGIN dualboot TOML helper ---\n(.*?)# --- END dualboot TOML helper ---", flasher_src, re.S)
if not m_helper:
    sys.exit("FAIL: dualboot TOML helper markers missing from scripts/fydeos-lan-flash-macos.sh")
ns = {"re": re}
exec(m_helper.group(1), ns)
merge_fn = ns["merge_dualboot_toml"]

# Exercise the actual packer's argument variants and overlay with the board defaults.
menu_ns = {"base_args": cmdline}
exec(esp_src[esp_src.index("def replace_arg("):esp_src.index("new_toml = ")], menu_ns)
exec(esp_src[esp_src.index("dual_snippet = "):esp_src.index('(dual_dir / "dualboot-entries.toml")')], menu_ns)
sample_snippet = menu_ns["dual_snippet"]
mac_ids = ["macos-gui", "macos-live-log", "macos-safe-1cpu", "macos-init-data", "macos-bound-log", "macos-login-log"]
mac_entries = tomllib.loads(sample_snippet)["entry"]
# Exercise Gate 4 with both real templates, including the two argument-free power actions.
exec(esp_src[esp_src.index("new_toml = "):esp_src.index("with tempfile.TemporaryDirectory() as td:")], menu_ns)
standalone = tomllib.loads(menu_ns["new_toml"])["entry"]
gate_src = esp_src[esp_src.index("expected_ids = ["):esp_src.index("for e in dual_entries:")]
def verify_profiles(standalone, overlay):
    exec(gate_src, {"entries": standalone, "dual_entries": overlay,
                    "ids": [e["id"] for e in standalone], "dual_ids": [e["id"] for e in overlay]})
verify_profiles(standalone, mac_entries)
for menu in (standalone, mac_entries):
    for entry in menu:
        cw = [a for a in entry.get("args","").split() if a.partition("=")[0]=="fy-cw"]
        assert cw == (["fy-cw=1"] if entry["id"] in ("macos-live-log", "macos-bound-log", "macos-login-log") else [])
for target, key, change in (("reset", "args", "ca-mask-safe=1"), ("shutdown", "action", "reset"),
                            ("macos-live-log", "args", "fydetab-vc-keep=1"),
                            ("macos-gui", "args", "ca-mask-safe=1"),
                            ("macos-bound-log", "confirm_args", ["data-reset=1", "offline-hid-input=1"]),
                            ("macos-bound-log", "confirm_titles", ["Bound FPK", "Touch HID"]),
                            ("macos-bound-log", "confirm", "")):
    bad = [dict(e) for e in standalone]
    next(e for e in bad if e["id"] == target)[key] = change
    try:
        verify_profiles(bad, mac_entries)
    except SystemExit:
        continue
    sys.exit(f"FAIL: Gate 4 accepted a malformed {target} entry")
for target, override in (("macos-live-log", "fy-cw=0"), ("macos-gui", "fy-cw=1"), ("macos-bound-log", "offline-hid-input=1"), ("macos-bound-log", "cpumask=31"), ("macos-live-log", "offline-hid-input=2"),
                         ("macos-gui", "vmm-hide=other"), ("macos-safe-1cpu", "vmm-hide=bluetoothd"),
                         ("macos-gui", "fyde-ui=1"), ("macos-safe-1cpu", "fydetab-bt=1"),
                         ("macos-live-log", "fydetab-wifi=0"), ("macos-init-data", "fyde-ui=1"),
                         ("macos-gui", "mali-stock-slabs=1"), ("macos-live-log", "mali-term-metal=1"),
                         ("macos-gui", "ca-generic=1"), ("macos-live-log", "ca-generic=1"),
                         ("macos-gui", "mali-panvk-fpk=bound"), ("macos-gui", "mali-login-metal=1"), ("macos-gui", "mali-icon-metal=0"),
                         ("macos-login-log", "mali-icon-metal=0"), ("macos-login-log", "mali-login-metal=1")):
    bad = [dict(e) for e in mac_entries]
    next_entry = next(e for e in bad if e["id"] == target)
    next_entry["args"] += " " + override
    try:
        verify_profiles(standalone, bad)
    except SystemExit:
        continue
    sys.exit(f"FAIL: Gate 4 accepted unintended {target} option {override}")
print("PASS: Gate 4 in standalone and dual menus, 27 invalid profiles rejected")
if [e["id"] for e in mac_entries] != mac_ids:
    sys.exit("FAIL: unexpected macOS menu order")
for e in mac_entries:
    expected = ["ca-mask-safe=1"] if e["id"] in ("macos-live-log", "macos-bound-log", "macos-login-log") else []
    if [v for v in e["args"].split() if v.partition("=")[0] == "ca-mask-safe"] != expected:
        sys.exit(f"FAIL: incompatible QuartzCore options in {e['id']}")
    for extra in [""] + e.get("confirm_args", []):
        if len((e["args"] + " " + extra).strip().encode("ascii")) >= 1000:
            sys.exit(f"FAIL: command line too long for {e['id']}")
if mac_entries[5]["args"].split() != mac_entries[1]["args"].split() + ["mali-icon-metal=0"]:
    sys.exit("FAIL: icon experiment must only opt out the icon client")
for e in mac_entries:
    if any(a.startswith("fydetab-usb-echo=") for a in e["args"].split()):
        sys.exit("FAIL: key echo in macOS menu")
    if e["id"] != "macos-bound-log" and e.get("confirm_args", []) != (["data-reset=1"] if e["id"] == "macos-init-data" else []):
        sys.exit("FAIL: unexpected reset option")
diag = mac_entries[4]
live = mac_entries[1]["args"].split()
for extra, expected in zip(diag["confirm_args"], (
        ["offline-hid-input=2" if a == "offline-hid-input=1" else a for a in live],
        ["cpumask=31" if a == "cpumask=255" else a for a in live],
        live + ["mali-panvk-fpk=bound"], live + ["ca-generic=1"],
        live + ["mali-stock-slabs=1"], live + ["mali-term-metal=1"],
        [{"fydetab-wifi=5":"fydetab-wifi=0", "fydetab-bt=1":"fydetab-bt=0"}.get(a,a) for a in live if a != "vmm-hide=bluetoothd"]), strict=True):
    if sorted(diag["args"].split() + extra.split()) != sorted(expected):
        sys.exit("FAIL: each diagnostic must match its Desktop Log comparison")

legacy_ipados = """version = 1
[boot]
timeout = 8
default = "xnu-gui-log"
[kits]
autoload = false
[[entry]]
id = "xnu"
title = "UniXNU Fydetab Duo"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "-v"
[[entry]]
id = "xnu-gui-log"
title = "iPadOS (GUI + Log)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "-v"
[[entry]]
id = "xnu-diag"
title = "iPadOS (Diag Audio)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "-v"
[[entry]]
id = "reset"
title = "Restart"
type = "action"
action = "reset"
[[entry]]
id = "shutdown"
title = "Power off"
type = "action"
action = "shutdown"
"""

m1 = merge_fn(legacy_ipados, sample_snippet)
p1 = tomllib.loads(m1)
ids1 = [e["id"] for e in p1["entry"]]
if p1["boot"]["default"] != "xnu-gui-log":
    sys.exit(f"FAIL: dualboot merge clobbered default: {p1['boot']!r}")
if p1.get("ui") != {"theme": "oc-like", "layout": "auto", "scale": 5, "logo": True}:
    sys.exit(f"FAIL: dualboot merge unexpected [ui]: {p1.get('ui')!r}")
if ids1 != ["xnu", "xnu-gui-log", *mac_ids, "xnu-diag", "reset", "shutdown"]:
    sys.exit(f"FAIL: dualboot merge wrong entry order: {ids1!r}")
for mac_id in mac_ids:
    slot = ids1.index(mac_id) + 1
    if slot > 9:
        sys.exit(f"FAIL: {mac_id} landed at slot {slot} (>9 hotkey limit)")

# Idempotent re-merge check
m2 = merge_fn(m1, sample_snippet)
if m2 != m1:
    sys.exit("FAIL: dualboot merge is not idempotent on second run")

# Preserve extra [ui] keys (e.g. Phase B rotate = 90) while enforcing Phase A keys
phase_b_ipados = legacy_ipados.replace(
    "[kits]\nautoload = false\n",
    '[kits]\nautoload = false\n[ui]\ntheme = "default"\nscale = 3\nrotate = 90\ntitle = "Fydetab Duo"\n',
)
p3 = tomllib.loads(merge_fn(phase_b_ipados, sample_snippet))
if p3.get("ui") != {"theme": "oc-like", "layout": "auto", "scale": 5, "logo": True, "rotate": 90, "title": "Fydetab Duo"}:
    sys.exit(f"FAIL: dualboot merge failed to preserve extra [ui] keys: {p3.get('ui')!r}")

# Fallback insertion before reset/shutdown when xnu-gui-log absent
no_gui_ipados = legacy_ipados.replace('id = "xnu-gui-log"', 'id = "xnu-other"')
p4 = tomllib.loads(merge_fn(no_gui_ipados, sample_snippet))
ids4 = [e["id"] for e in p4["entry"]]
if ids4[-(len(mac_ids) + 2):] != [*mac_ids, "reset", "shutdown"]:
    sys.exit(f"FAIL: dualboot merge fallback order wrong: {ids4!r}")

print(f"PASS: fydeos-lan-flash-macos.sh dualboot merge verified (order={ids1[:8]}, idempotent, [ui] upsert + extra-key preservation)")
PY

echo "== [6/22] Darwin Mach-O inline asm ';' guardrail =="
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

echo "== [7/22] LinkStubs.c ABI & non-blocking fence contract test =="
cat > "$TMP/test-link-stubs.c" <<'EOF'
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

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

echo "== [8/22] test-usb-hid-host.cpp (USB HID descriptor, Consumer bitmap, 90-deg touchpad, kbd/mouse rings) =="
c++ -std=c++17 -O2 -Wall -Wextra -Werror "$DEVICE/package/FydetabUsb/tests/test-usb-hid-host.cpp" -o "$TMP/test-usb-hid"
"$TMP/test-usb-hid"
python3 -B "$DEVICE/scripts/test-keyboard-hid.py"
python3 -B "$DEVICE/scripts/test-touch-hid.py"

echo "== [9/22] test-vop-fence-host.cpp (VOP2 direct-scanout Mali fence state machine, ASan+UBSan) =="
c++ -std=c++17 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined "$DEVICE/package/FydetabVopDirect/tests/test-vop-fence-host.cpp" -o "$TMP/test-vop-fence"
"$TMP/test-vop-fence"

echo "== [10/22] Mali CSF register and cache-flush contract (ASan+UBSan) =="
c++ -std=c++17 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined -I"$DEVICE/package/Mali" "$DEVICE/tests/test-mali-job.cpp" -o "$TMP/test-mali-job"
"$TMP/test-mali-job"

echo "== [11/22] test-icon-tls.py (PanVK oversized TLS BO drop for all macOS clients, ASan+UBSan) =="
python3 -B "$DEVICE/scripts/test-icon-tls.py"

echo "== [12/22] test-metal-session.py (Metal policy, CA mask options, AIR64 CoreImage external names, ASan+UBSan) =="
python3 -B "$DEVICE/scripts/test-metal-session.py"
python3 -B "$DEVICE/scripts/test-weather-render.py"

echo "== [13/22] test-metal-alias.py (0005 EntryNotFound/specializedName ASan+UBSan + 0006 multi-linked SPIR-V) =="
python3 -B "$DEVICE/scripts/test-metal-alias.py"

echo "== [14/22] test-metal-allowlist.py (Mali/plugin allowlist parity, IOGPU ASan safety, 0006–0009 m2v-runtime) =="
python3 -B "$DEVICE/scripts/test-metal-allowlist.py"

echo "== [15/22] test-mali-pool.py (Mali allocation failures and cache restoration, ASan+UBSan) =="
python3 -B "$DEVICE/scripts/test-mali-pool.py"

echo "== [16/22] PanVK command and TLS slab reuse =="
python3 -B "$DEVICE/scripts/test-boot19-graphics.py"

echo "== [17/22] AP6275P control, data queues, permissions and DHCP handling =="
python3 -B "$DEVICE/scripts/test-macos-wifi.py"
python3 -B "$DEVICE/scripts/test-wifi-flow.py"

echo "== [18/22] Bluetooth H4 controller and TTY =="
c++ -std=c++17 -O2 -Wall -Wextra -Werror -fsanitize=address,undefined "$DEVICE/package/FydetabBluetooth/tests/test-bluetooth-host.cpp" -o "$TMP/test-bt"
"$TMP/test-bt"
python3 -B "$DEVICE/scripts/test-fydetab-bluetooth.py"

echo "== [19/22] Local console PTY, bounded terminal output and input =="
python3 -B "$DEVICE/scripts/test-local-console.py"

echo "== [20/22] Aqua-only desktop controls, shutdown dialog, signed resources =="
python3 -B "$DEVICE/scripts/test-desktop.py"
python3 -B "$DEVICE/scripts/test-board-controls.py"
python3 -B "$DEVICE/scripts/test-speaker-test.py"
python3 -B "$DEVICE/package/FydetabPower/test-brightness.py"
python3 -B "$DEVICE/scripts/test-wallpaper-refresh.py"
python3 -B "$DEVICE/scripts/test-widget-registration.py"

echo "== [21/23] Halt ordering, emergency power delay and display rotation =="
python3 -B "$DEVICE/scripts/test-halt-sequence.py"
python3 -B "$DEVICE/scripts/test-console-rotation.py"
python3 -B "$DEVICE/scripts/test-folio-vop.py"
c++ -std=c++17 -Wall -Wextra -Werror -O2 -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I"$DEVICE/package/FydetabVopDirect" -I"$DEVICE/../refs/UniXNU/drivers/GopFramebuffer" \
    "$DEVICE/package/FydetabVopDirect/tests/test-folio-scanout.cpp" -o "$TMP/test-folio"
"$TMP/test-folio"
c++ -std=c++17 -Wall -Wextra -Werror -O2 -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I"$DEVICE/package/FydetabVopDirect" -I"$DEVICE/../refs/UniXNU/drivers/GopFramebuffer" \
    "$DEVICE/package/FydetabVopDirect/tests/test-folio-workers.cpp" -o "$TMP/test-folio-workers"
for helpers in -1 0 1 3; do
    "$TMP/test-folio-workers" "$helpers"
done

echo "== [22/23] Session telemetry and log privacy =="
python3 -B "$DEVICE/scripts/test-session-report.py"

echo "== [23/23] Data-protect getattrlist/setattrlist & widget session-events patch =="
python3 -B "$DEVICE/scripts/test-dataprotect-patch.py"

echo "ALL 23 HOST TEST SUITES & GUARDRAILS PASSED!"
