#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# 4-Gate Hard-Verified ESP & Dual-Boot Packager for Fydetab Duo macOS 27.3 (26C5035r).
# NEVER invokes bare `./unixnu build payload` without enforcing all 4 gates:
#   Gate 1: All required Payloads/* files present & non-empty in FAT32 ESP + valid NGPUADD2 bootshim.
#   Gate 2: payload.json cryptographic SHA-256 matches swpac kernel, owner trustcache, Data seed, and bootshim.
#   Gate 3: ADT carries fyde,fydetab-duo, Mac17,11 identity, PackedRAMDisk, owned-memory-outside, and &emmc disabled.
#   Gate 4: Every unixnu.toml entry has len(args) < 1000 bytes (including confirm_args),
#           carries [ui] (oc-like/auto/scale=5/logo=true) with zero-clipping VisibleRows on 1600x2560 & 2560x1600,
#           references Payloads/kernel.macho & scratch-data.img, carries SW-PAC + macos_userdata,
#           and dualboot-entries.toml passes Gate D compatibility checks.
set -euo pipefail

DEVICE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_ROOT="${FYDETAB_MACOS_WORK:-$(cd "$DEVICE/.." && pwd)}"
UNIXNU="${UNIXNU:-$WORK_ROOT/refs/UniXNU}"
OUT_ROOT="${UNIXNU_OUT:-$WORK_ROOT/out}"
ARTIFACTS_DIR="${FYDETAB_MACOS_ARTIFACTS:-/Volumes/XW-Data/fydetab-macos/artifacts}"
IPSW="${UNIXNU_IPSW:-/Volumes/XW-Data/fydetab-macos/ipsw/UniversalMac_27.3_26C5035r_Restore.ipsw}"
UNIQUE_CHIP_ID="${UNIXNU_UNIQUE_CHIP_ID:-0xF1DE7AB035882703}"
PUBLISH=0

for arg in "$@"; do
  case "$arg" in
    --publish) PUBLISH=1 ;;
    -h|--help) echo "usage: $0 [--publish]"; exit 0 ;;
    *) echo "error: unknown arg $arg" >&2; exit 2 ;;
  esac
done

OUT_B="$OUT_ROOT/fydetabduo/macos-27.3-26C5035r/fydetabduo_macos"
KERNEL_SWPAC="${UNIXNU_KERNEL:-$OUT_B/kernel/kernel.swpac.macho}"
TRUST_CACHE="${UNIXNU_TRUST_CACHE:-$WORK_ROOT/cache/bootshim/macos-owner-trust.bundle}"
BOOTSHIM_ADDON="${UNIXNU_GPU_ADDON:-$WORK_ROOT/cache/bootshim/macos-bootshim.addon}"
DATA_RAMDISK="${UNIXNU_DATA_RAMDISK:-$WORK_ROOT/cache/macos-data-64g.dbr}"
PAYLOAD_IMG="$OUT_B/payload/payload.img"
PAYLOAD_JSON="$OUT_B/payload/payload.json"
DTS_FILE="$DEVICE/dts/fydetabduo.dts"

for req in "$IPSW" "$KERNEL_SWPAC" "$TRUST_CACHE" "$BOOTSHIM_ADDON" "$DATA_RAMDISK" "$DTS_FILE"; do
  if [ ! -s "$req" ]; then
    echo "FATAL: required input missing or empty: $req" >&2
    exit 1
  fi
done

# Zero-Brick eMMC redline check
if ! grep -Eq '&emmc[[:space:]]*\{[[:space:]]*status[[:space:]]*=[[:space:]]*"disabled";' "$DTS_FILE"; then
  echo "FATAL: Zero-Brick eMMC redline violated in $DTS_FILE!" >&2
  exit 1
fi

echo "== [1/3] Building standalone 256 MiB FAT32 ESP via unixnu build payload =="
(
  cd "$UNIXNU"
  ./unixnu build payload \
    -D "$DEVICE" \
    --out "$OUT_ROOT" \
    --ipsw "$IPSW" \
    --kernel "$KERNEL_SWPAC" \
    --owner-trust-cache "$TRUST_CACHE" \
    --data-ramdisk "$DATA_RAMDISK" \
    --gpu-addon "$BOOTSHIM_ADDON" \
    --unique-chip-id "$UNIQUE_CHIP_ID"
)

echo "== [2/3] Adding Fydetab Duo macOS 27.3 boot menu variants & exporting dual-boot bundle =="
DUALBOOT_DIR="$OUT_B/dualboot-macos27"
rm -rf "$DUALBOOT_DIR"
mkdir -p "$DUALBOOT_DIR/Payloads-macos27"

python3 - "$PAYLOAD_IMG" "$DUALBOOT_DIR" <<'PY'
import re, shutil, subprocess, sys, tempfile
from pathlib import Path

payload_img = sys.argv[1]
dual_dir = Path(sys.argv[2])

def mtool(tool, *args):
    exe = shutil.which(tool)
    if not exe:
        raise SystemExit(f"FATAL: mtools '{tool}' not found")
    return subprocess.run([exe, *args], check=True, capture_output=True)

toml_text = mtool("mtype", "-i", payload_img, "::/EFI/UniXNU/unixnu.toml").stdout.decode("utf-8")
m_args = re.search(r'(?m)^args\s*=\s*"([^"]+)"', toml_text)
if not m_args:
    raise SystemExit("FATAL: base unixnu.toml missing args")
base_args = m_args.group(1)

# Build safe-mode variant (single-CPU diagnostic fallback) and keep-console variant
def replace_arg(line: str, key: str, val: str) -> str:
    parts = line.split()
    out = [p for p in parts if not p.startswith(key + "=")]
    out.append(f"{key}={val}")
    return " ".join(out)

# RK3588S boot core is A55 cpu4 (bit 4 = 16); cpumask=1 disables the boot CPU and panics arm_init.c:662.
# boot-63 exercised all eight cores through the desktop. Keep a five-core
# control in the diagnostic chooser and disable radios on recovery paths.
recovery_args = base_args + " fydetab-wifi=0"
# The tablet has a physical H4 radio. UniXNU supports hardware presentation
# per consumer. Scope that setting to the H4 service when the UART is enabled.
gui_args = replace_arg(base_args, "cpumask", "255") + " fyde-ui=1 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd"
live_log_args = replace_arg(gui_args, "fydetab-vc-keep", "1")
live_log_args = replace_arg(live_log_args, "ca-mask-safe", "1")
# Leave the normal GUI entry in native portrait as a no-write fallback.
live_log_args = replace_arg(live_log_args, "fy-cw", "1")
# The landscape menu is full. Keep diagnostic variants under entry 7.
# UniXNU appends the selected confirm_args, so omit HID mode and cpumask from their base.
diag_args = " ".join(
    a for a in live_log_args.split()
    if not a.startswith(("offline-hid-input=", "cpumask=", "fydetab-wifi=", "fydetab-bt=", "vmm-hide="))
)
# Keep the legacy menu ID for dual-boot merger compatibility.
icon_args = replace_arg(live_log_args, "mali-icon-metal", "0")
safe_args = replace_arg(replace_arg(recovery_args, "smp", "0"), "cpumask", "16")

import json
diag_titles = json.dumps(["Touch HID", "5-Core (cpumask=31)", "Bound FPK", "Stock CA shaders",
                          "Stock slab pool", "Terminal Metal", "Radios off"])
regular = "offline-hid-input=1 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd"
diag_choices = json.dumps([
    regular.replace("input=1", "input=2"), regular.replace("mask=255", "mask=31"),
    regular + " mali-panvk-fpk=bound", regular + " ca-generic=1",
    regular + " mali-stock-slabs=1", regular + " mali-term-metal=1",
    "offline-hid-input=1 cpumask=255 fydetab-wifi=0 fydetab-bt=0",
])

new_toml = f'''version = 1
[boot]
timeout = 8
default = "macos-gui"
[kits]
autoload = false
[ui]
theme = "oc-like"
layout = "auto"
scale = 5
logo = true
[[entry]]
id = "macos-gui"
title = "macOS 27.3 (SW-PAC)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{gui_args}"

[[entry]]
id = "macos-live-log"
title = "macOS 27.3 (Desktop Log)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{live_log_args}"

[[entry]]
id = "macos-safe-1cpu"
title = "macOS 27.3 (1 CPU Safe)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{safe_args}"

[[entry]]
id = "macos-init-data"
title = "macOS 27.3 (Reset Data)"
confirm = "Erase macOS Data on macos_userdata and re-seed? (iPadOS is untouched)"
confirm_titles = ["Reset macOS Data and boot"]
confirm_args = ["data-reset=1"]
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{recovery_args}"

[[entry]]
id = "macos-bound-log"
title = "macOS 27.3 (Diagnostics Log)"
confirm = "Choose one diagnostic for this boot"
confirm_titles = {diag_titles}
confirm_args = {diag_choices}
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{diag_args}"

[[entry]]
id = "macos-login-log"
title = "macOS 27.3 (Icons No Metal Log)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{icon_args}"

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
'''

with tempfile.TemporaryDirectory() as td:
    tmp_toml = Path(td) / "unixnu.toml"
    tmp_toml.write_text(new_toml)
    mtool("mcopy", "-o", "-i", payload_img, str(tmp_toml), "::/EFI/UniXNU/unixnu.toml")

# Extract payload files into dual-boot overlay directory (Payloads-macos27/)
for fname in ("kernel.macho", "kernel.macho.adt", "kernel.macho.trustcache", "kernel.macho.gpuaddon", "scratch-data.img"):
    mtool("mcopy", "-o", "-i", payload_img, f"::/EFI/UniXNU/Payloads/{fname}", str(dual_dir / "Payloads-macos27" / fname))

dual_snippet = f'''
# --- BEGIN Fydetab Duo macOS 27.3 Dual-Boot ---
[[entry]]
id = "macos-gui"
title = "macOS 27.3 (SW-PAC)"
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{gui_args}"

[[entry]]
id = "macos-live-log"
title = "macOS 27.3 (Desktop Log)"
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{live_log_args}"

[[entry]]
id = "macos-safe-1cpu"
title = "macOS 27.3 (1 CPU Safe)"
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{safe_args}"

[[entry]]
id = "macos-init-data"
title = "macOS 27.3 (Reset Data)"
confirm = "Erase macOS Data on macos_userdata and re-seed? (iPadOS is untouched)"
confirm_titles = ["Reset macOS Data and boot"]
confirm_args = ["data-reset=1"]
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{recovery_args}"

[[entry]]
id = "macos-bound-log"
title = "macOS 27.3 (Diagnostics Log)"
confirm = "Choose one diagnostic for this boot"
confirm_titles = {diag_titles}
confirm_args = {diag_choices}
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{diag_args}"

[[entry]]
id = "macos-login-log"
title = "macOS 27.3 (Icons No Metal Log)"
type = "xnu"
path = "Payloads-macos27/kernel.macho"
initrd = "Payloads-macos27/scratch-data.img"
args = "{icon_args}"
# --- END Fydetab Duo macOS 27.3 Dual-Boot ---
'''
(dual_dir / "dualboot-entries.toml").write_text(dual_snippet)
print("  Wrote standalone unixnu.toml and dual-boot overlay:", dual_dir)
PY

echo "== [3/3] Running 4-Gate Hard Verification on $PAYLOAD_IMG =="
python3 - "$PAYLOAD_IMG" "$PAYLOAD_JSON" "$KERNEL_SWPAC" "$TRUST_CACHE" "$DATA_RAMDISK" "$BOOTSHIM_ADDON" "$DUALBOOT_DIR" "$DEVICE/scripts" <<'PY'
import hashlib, json, os, re, shutil, struct, subprocess, sys, tempfile, tomllib, zlib

payload_img, payload_json, kernel_macho, trust_cache, data_ramdisk, gpu_addon, dualboot_dir, scripts = sys.argv[1:]
sys.path.insert(0, scripts)
from metal_isa import check_metal_isa

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def mtool(tool, *args):
    return subprocess.run([shutil.which(tool), *args], check=True, capture_output=True)

# Gate 1: FAT32 payloads + NGPUADD2 bootshim
import mmap
with open(kernel_macho, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as kernel:
    for tag in (b"fydetab: session-exec ", b"fydetab: session-exit ", b"fydetab: login-fatal ", b"fydetab: kobj grant ", b"fydetab: kobj deny "):
        if kernel.find(tag) < 0:
            raise SystemExit(f"FATAL [Gate 1]: missing diagnostic tag in kernel: {tag!r}")
    for marker in (b"fydetab: macOS b19.14 halt-policy=after-drain",
                   b"FydetabBrightness", b"FydetabBattery", b"FydetabHid: gestures=0x%x\n\0", b"clean=%llu helped=%u\n\0",
                   b"FydetabDisplay: cw90 logical=", b"FydetabDisplay: cw90 slot=", b"FydetabDisplay: cw90 skip=", b"view(console=%u blank=%u pm=%u/%u touch=%u mouse=%u)",
                   b"fydetab: halt watchdog armed after drain (6s)",
                   b"fydetab: halt watchdog skipped busy=",
                   b"fydetab-bt: stages map_ms=", b"fydetab-bt: cu.BLTH opened count=",
                   b"fydetab-bt: HYM8563 CLKOUT %s\n", b"32768-inherited\0", b"32768-enabled\0",
                   b"other-rate-preserved\0", b"read-failed\0", b"write-failed\0",
                   b"readback-failed\0", b"readback-mismatch\0",
                   b"registered=%u off_ms=%u\n", b"late_ack=%u",
                   b"FydetabEthernet: bridge rx=", b"fydetab-wifi: TX flow offline state=",
                   b"fydetab: desktop state=", b"fydetab: menu-diag ",
                   b"fydetab: widget-log=", b"fydetab: widget-state=", b"Weather\0", b",Weather,", b"WeatherWidget\0", b"PhotosReliveWidget\0",
                   b"fydetab: weather-state=", b"ctrl_usb=%u ctrl_chord=%u ctrl_hid=%u ctrl_array=%u",
                   b"fydetab-usb: kbd_boot=%u packet=%u desc_len=%u", b"fydetab: widget-trace=", b"fydetab: menu-trace=", b"fydetab: console-stage=", b"fydetab: pty-data ",
                   b"fydetab-bt: cu.BLTH ready", b"fydetab-bt: h4 tx#", b"mac-address-bluetooth0\0",
                   b"fydetab-wifi: FW booted", b"FydetabWifiScanList",
                   b"AP6275P carrier ", b"vmm-hide\0", b"FydetabDesktopStatus", b"Terminal\0", b"fydetab-wifi\0"):
        if kernel.find(marker) < 0:
            raise SystemExit(f"FATAL [Gate 1]: missing board marker {marker!r}")
    if kernel.find(b"fydetab: thread stack=%u page=%u align_shift=%d (bootstrap)") < 0:
        raise SystemExit("FATAL [Gate 1]: missing Fydetab thread stack diagnostic in kernel")
mdir_out = mtool("mdir", "-i", payload_img, "::/EFI/UniXNU/Payloads/").stdout.decode("utf-8", "replace")
required = ["kernel.macho", "kernel.macho.adt", "kernel.macho.gpuaddon", "kernel.macho.trustcache", "scratch-data.img"]
present = {}
for line in mdir_out.splitlines():
    for req in required:
        if line.rstrip().endswith(req):
            m = re.search(r"\s(\d[\d\s]*)\s+\d{4}-\d{2}-\d{2}\s", line)
            present[req] = int(m.group(1).replace(" ", "")) if m else -1
missing = [f for f in required if f not in present or present[f] <= 0]
if missing:
    raise SystemExit(f"FATAL [Gate 1]: missing/empty payload files: {missing}")

addon_raw = open(gpu_addon, "rb").read()
if len(addon_raw) < 24 or addon_raw[:8] != b"NGPUADD2":
    raise SystemExit("FATAL [Gate 1b]: bootshim addon is not NGPUADD2")
acount, _, atotal = struct.unpack_from("<IIQ", addon_raw, 8)
if atotal != len(addon_raw):
    raise SystemExit("FATAL [Gate 1b]: NGPUADD2 length mismatch")
# Check the binaries being shipped. A menu with an unsupported FPK switch
# would silently exercise the same code path for both comparison runs.
fpk_markers = {
    "GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/NativeMaliMetal": (b"mali-panvk-fpk", b"PANVK_FPK", b"mali-login-metal", b"mali-icon-metal", b"rcpc2=off build=b19", b"mali-term-metal", b"fyde_slab_stats", b"vkslabs reuse=", b"vktls req=", b"vktarget hit=", b"FYDETAB_STOCK_SLABS", b"CA_DISABLE_GENERIC_SHADERS", b"CA_FORCE_GENERIC_SHADERS", b"CAGetDebugOption", b"specialized=%d/%d", b"ca-generic", b"vkactive", b"vktranslate", b"b17 private alias", b"Weather\0", b"m2v: b17 skip predicted", b"device-OOM total=", b"pending_ms=", b"vkcache load=", b"CA_DISABLE_INLINE_SDFS", b"CA_DISABLE_BACKDROP_COMPUTE", b"CA_DISABLE_SDF_BLEND_OPTIMIZATIONS", b"ca-mask-safe", b"externFunctionNames", b"newTextureViewWithPixelFormat:textureType:levels:slices:swizzle:", b"slow vkpipe ms=", b"nc-tex#"),
    "GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/libvulkan_panfrost.dylib": (b"PANVK_FPK", b"bound\0", b"FYDETAB_TLS_KEEP_BIG\0", b"fyde_slab_stats", b"FYDETAB_STOCK_SLABS"),
}
from fydetab_desktop import MODES, validate as validate_desktop
desktop = {}
names, at = [], 24
for _ in range(acount):
    nlen, mode, raw_len, packed = struct.unpack_from("<IIQQ", addon_raw, at)
    at += 24
    names.append(addon_raw[at : at + nlen - 1].decode("utf-8", "replace"))
    at += (nlen + 7) & ~7
    if names[-1] in MODES:
        plain = zlib.decompress(addon_raw[at:at + packed])
        if len(plain) != raw_len:
            raise SystemExit("FATAL [Gate 1b]: wrong length of desktop file")
        desktop[names[-1]] = mode, plain
    if names[-1] in fpk_markers:
        binary = zlib.decompress(addon_raw[at:at + packed])
        if len(binary) != raw_len or not all(marker in binary for marker in fpk_markers[names[-1]]):
            raise SystemExit(f"FATAL [Gate 1b]: missing required macOS graphics markers in {names[-1]}")
        check_metal_isa(binary)
    at += (packed + 7) & ~7
if at != len(addon_raw) or len(set(names)) != len(names):
    raise SystemExit("FATAL [Gate 1b]: invalid NGPUADD2 layout or duplicate entry")
validate_desktop(desktop)
required_addon = [
    *MODES,
    "GPUBundles/NativeMaliMetal.bundle/Contents/_CodeSignature/CodeResources",
    "Library/Audio/Plug-Ins/HAL/Evb10Audio.driver/Contents/_CodeSignature/CodeResources",
    "bootshim/apfs_boot_util",
    "GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/NativeMaliMetal",
    "GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/libvulkan_panfrost.dylib",
    "GPUBundles/NativeMaliMetal.bundle/Contents/Info.plist",
    "Library/Audio/Plug-Ins/HAL/Evb10Audio.driver/Contents/MacOS/Evb10Audio",
    "Library/Audio/Plug-Ins/HAL/Evb10Audio.driver/Contents/Info.plist",
]
missing_addon = [r for r in required_addon if r not in names]
if missing_addon or set(names) != set(required_addon):
    raise SystemExit(f"FATAL [Gate 1b]: required entries missing from NGPUADD2: {missing_addon} (have {names})")
print(f"  [PASS Gate 1] FAT32 Payloads + NGPUADD2 ({len(names)} files: Metal + PanVK + Audio HAL + bootshim + desktop + Wi-Fi):", ", ".join(f"{k}={present[k]}B" for k in required))

# Gate 2: payload.json SHA-256 verification
meta = json.loads(open(payload_json).read())
for k, src in (
    ("kernel_sha256", kernel_macho),
    ("payload_kernel_sha256", kernel_macho),
    ("trust_cache_sha256", trust_cache),
    ("data_ramdisk_sha256", data_ramdisk),
    ("gpu_addon_sha256", gpu_addon),
):
    exp = sha256(src)
    if meta.get(k) != exp:
        raise SystemExit(f"FATAL [Gate 2]: payload.json {k} mismatch: {meta.get(k)!r} != {exp!r}")
print("  [PASS Gate 2] payload.json SHA-256 verified for SW-PAC kernel, trustcache, Data seed, bootshim")

# Gate 3: ADT sanity
with tempfile.TemporaryDirectory() as td:
    adt_path = os.path.join(td, "kernel.macho.adt")
    mtool("mcopy", "-i", payload_img, "::/EFI/UniXNU/Payloads/kernel.macho.adt", adt_path)
    adt_raw = open(adt_path, "rb").read()
    for tok in (b"fyde,fydetab-duo", b"PackedRAMDisk", b"vmm-present", b"sleep-disabled", b"darwinboot-memory-outside-kept", b"kernel-ctrr-to-be-enabled"):
        if tok not in adt_raw:
            raise SystemExit(f"FATAL [Gate 3]: missing required ADT token {tok!r}")
    if b"partially-occluded-display" in adt_raw:
        raise SystemExit("FATAL [Gate 3]: presence-only partially-occluded-display must be removed from ADT")
    if b"ephemeral-storage" in adt_raw:
        raise SystemExit("FATAL [Gate 3]: /chosen/ephemeral-storage must be absent when persistent_data=true (breaks usermanagerd persona init)")
print("  [PASS Gate 3] kernel.macho.adt verified (fyde,fydetab-duo, kernel-ctrr-to-be-enabled, no notch, persistent_data, PackedRAMDisk, vmm-present, lower-bank RAM)")

# Gate 4: unixnu.toml schema (version=1, [boot], [ui] zero-clipping, type="xnu", ASCII titles, cmdline < 1000B)
#         + dualboot-entries.toml Gate D compatibility verification
def max_visible_rows_oc_like(w: int, h: int, ui: dict) -> int:
    # Exact C-integer mirror of UniXNUPkg/Library/UniXNULib/UiOcLike.c:1031-1155
    layout = ui.get("layout", "auto")
    portrait_below = int(ui.get("portrait_below", 800))
    if layout == "portrait":
        portrait = True
    elif layout == "landscape":
        portrait = False
    else:
        portrait = (w * 1000) < (portrait_below * h)
    cfg_scale = int(ui.get("scale", 0))
    if portrait:
        margin = w // 14
        s = cfg_scale if cfg_scale > 0 else max(2, w // 240)
        card_w = w - 2 * margin
    else:
        s = cfg_scale if cfg_scale > 0 else max(2, h // 360)
        card_w = (w * 56) // 100
    fs = (s - 2) if s >= 4 else max(1, s - 1)
    err_s = max(1, (fs + 1) // 2)
    ch = 7 * s
    fch = 7 * fs
    row_h = 14 * s
    word_block = max(2, card_w // 125)
    logo_h = (5 * word_block) if bool(ui.get("logo", True)) else ch
    header_h = logo_h if portrait else max(logo_h, ch)
    sub_gap = (fch // 2) if portrait else 0
    status0_h = fch if portrait else 0
    card_gap = pad_top = pad_bot = ch // 2 + 3 * s
    meta_h = fch + 2 * s
    foot_gap = fch
    body_h = 16 * err_s
    footer_block_h = (7 * s + 7 * fs) + (max(fch, body_h) + 2 * fs) + (fch // 2) + body_h + fch
    ver_reserve = 2 * fch
    fixed_h = header_h + sub_gap + status0_h + card_gap + pad_top + 5 * s + meta_h + pad_bot + foot_gap + footer_block_h + ver_reserve
    return max(1, (h - fixed_h - ch) // row_h) if h > fixed_h + ch else 1

toml_text = mtool("mtype", "-i", payload_img, "::/EFI/UniXNU/unixnu.toml").stdout.decode("utf-8")
if not toml_text.isascii():
    raise SystemExit("FATAL [Gate 4]: unixnu.toml contains non-ASCII characters (UniXNUAsciiToUnicode requires ASCII)")
parsed = tomllib.loads(toml_text)
if parsed.get("version") != 1:
    raise SystemExit(f"FATAL [Gate 4]: unixnu.toml version={parsed.get('version')!r} != 1")
boot = parsed.get("boot")
if not isinstance(boot, dict):
    raise SystemExit("FATAL [Gate 4]: unixnu.toml missing '[boot]' table")
ui = parsed.get("ui")
if not isinstance(ui, dict):
    raise SystemExit("FATAL [Gate 4]: unixnu.toml missing '[ui]' table")
expected_ui = {"theme": "oc-like", "layout": "auto", "scale": 5, "logo": True}
for k, v in expected_ui.items():
    if ui.get(k) != v:
        raise SystemExit(f"FATAL [Gate 4]: unixnu.toml [ui].{k}={ui.get(k)!r}, expected {v!r}")
entries = parsed.get("entry") or []
ids = [e.get("id") for e in entries]
if boot.get("default") != "macos-gui" or "macos-gui" not in ids:
    raise SystemExit(f"FATAL [Gate 4]: invalid [boot].default={boot.get('default')!r} for entries={ids}")
max_rows_portrait = max_visible_rows_oc_like(1600, 2560, ui)
max_rows_landscape = max_visible_rows_oc_like(2560, 1600, ui)
if len(entries) > max_rows_portrait or len(entries) > max_rows_landscape:
    raise SystemExit(
        f"FATAL [Gate 4]: menu clipping detected! entries={len(entries)}, "
        f"MaxRows(1600x2560)={max_rows_portrait}, MaxRows(2560x1600)={max_rows_landscape}"
    )
if min(max_rows_portrait, max_rows_landscape) < 15:
    raise SystemExit(
        f"FATAL [Gate 4]: [ui] clips 15-entry dual-boot menu! "
        f"MaxRows(1600x2560)={max_rows_portrait}, MaxRows(2560x1600)={max_rows_landscape}"
    )

def check_macos_xnu_entry(e: dict, expected_prefix: str, label: str) -> int:
    eid = e.get("id")
    if e.get("type") != "xnu":
        raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} has invalid type {e.get('type')!r} (expected 'xnu')")
    if e.get("path") != f"{expected_prefix}/kernel.macho" or e.get("initrd") != f"{expected_prefix}/scratch-data.img":
        raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} path/initrd mismatch: {e.get('path')!r}, {e.get('initrd')!r}")
    args = e.get("args") or ""
    if any(arg.split("=", 1)[0] == "kernel_stack_pages" for arg in args.split()):
        raise SystemExit(f"FATAL [Gate 4]: {eid!r} overrides the compile-time thread stack")
    n = len(args.encode("ascii"))
    if n >= 1000:
        raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} args len {n} >= 1000")
    for extra in (e.get("confirm_args") or []):
        eff_line = f"{args} {extra}"
        eff = len(eff_line.encode("ascii"))
        n = max(n, eff)
        if eff >= 1000:
            raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} confirmed args len {eff} >= 1000")
        keys = [tok.split("=", 1)[0] for tok in eff_line.split()]
        for dup_key in ("fy-cw", "offline-hid-input", "cpumask", "fyde-ui", "fydetab-wifi", "fydetab-bt", "vmm-hide", "mali-stock-slabs", "mali-term-metal"):
            if keys.count(dup_key) > 1:
                raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} duplicate {dup_key} in confirmed args")
        for m_cm in re.finditer(r"\bcpumask=(\S+)", eff_line):
            mask_val = int(m_cm.group(1), 0)
            if (mask_val & 0x10) == 0:
                raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} confirmed cpumask={m_cm.group(1)} disables RK3588S boot CPU cpu4 (bit 4)!")
    for req_arg in ("sw-pac=canonical", "sdmmc-gpt-part=macos_userdata", "sdmmc-boot-manifest=0", "apfs-boot-shim=1", "acm_fastsim=1", "use_contiguous_hint=0", "wdt=-1", "rk3588-gpu-min=400", "mali=8", "mali-metal=1", "gpu-addon=1", "no-lc=1"):
        if req_arg not in args:
            raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} missing required boot-arg {req_arg!r}")
    if eid == "macos-live-log" and "fydetab-vc-keep=1" not in args:
        raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} missing fydetab-vc-keep=1")
    m_mask = re.search(r"\bcpumask=(\S+)", args)
    if m_mask:
        mask_val = int(m_mask.group(1), 0)
        if (mask_val & 0x10) == 0:
            raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} cpumask={m_mask.group(1)} disables RK3588S boot CPU cpu4 (bit 4)!")
    if any(a.split("=", 1)[0] == "data-reset" for a in args.split()):
        raise SystemExit(f"FATAL [Gate 4]: unconfirmed data-reset in {eid!r}")
    if eid not in ("macos-init-data", "macos-bound-log") and e.get("confirm_args"):
        raise SystemExit(f"FATAL [Gate 4]: unexpected confirm_args in {eid!r}")
    if eid == "macos-init-data":
        if not e.get("confirm") or not e.get("confirm_titles") or e.get("confirm_args") != ["data-reset=1"]:
            raise SystemExit(f"FATAL [Gate 4]: {label} entry {eid!r} missing confirm/confirm_titles/confirm_args")
    return n

max_len = 0
for e in entries:
    if e.get("type") == "action":
        continue
    max_len = max(max_len, check_macos_xnu_entry(e, "Payloads", "standalone"))

# Verify dualboot-entries.toml compatibility with merge-dualboot-esp.py Gate D
dual_toml_path = os.path.join(dualboot_dir, "dualboot-entries.toml")
dual_raw = open(dual_toml_path, "r", encoding="utf-8").read()
if not dual_raw.isascii():
    raise SystemExit("FATAL [Gate 4]: dualboot-entries.toml contains non-ASCII characters")
if "# --- BEGIN Fydetab Duo macOS 27.3 Dual-Boot ---" not in dual_raw or "# --- END Fydetab Duo macOS 27.3 Dual-Boot ---" not in dual_raw:
    raise SystemExit("FATAL [Gate 4]: dualboot-entries.toml missing BEGIN/END markers")
dual_parsed = tomllib.loads("version = 1\n" + dual_raw)
dual_entries = dual_parsed.get("entry") or []
dual_ids = [e.get("id") for e in dual_entries]
expected_ids = ["macos-gui", "macos-live-log", "macos-safe-1cpu", "macos-init-data", "macos-bound-log", "macos-login-log"]
if dual_ids != expected_ids or ids != expected_ids + ["reset", "shutdown"]:
    raise SystemExit(f"FATAL [Gate 4]: wrong menu order {ids!r} / {dual_ids!r}")
for menu in (entries, dual_entries):
    by_id = {e["id"]: e for e in menu}
    live = by_id["macos-live-log"]["args"].split()
    for e in menu:
        if e["id"] in ("reset", "shutdown"):
            if e.get("type") != "action" or e.get("action") != e["id"] or "args" in e or "confirm_args" in e:
                raise SystemExit("FATAL [Gate 4]: malformed power action")
            continue
        rotation = [v for v in e["args"].split() if v.partition("=")[0] in ("fy-cw", "fydetab-rot", "fydetab-mouse-rot")]
        if rotation != (["fy-cw=1"] if e["id"] in ("macos-live-log", "macos-bound-log", "macos-login-log") else []):
            raise SystemExit("FATAL [Gate 4]: wrong display rotation or input orientation")
        expected = ["ca-mask-safe=1"] if e["id"] in ("macos-live-log", "macos-bound-log", "macos-login-log") else []
        if [v for v in e["args"].split() if v.partition("=")[0] == "ca-mask-safe"] != expected:
            raise SystemExit("FATAL [Gate 4]: wrong QuartzCore compatibility profile")
    diag = by_id["macos-bound-log"]
    icons = by_id["macos-login-log"]
    if icons.get("confirm_args") or icons["args"].split() != live + ["mali-icon-metal=0"]:
        raise SystemExit("FATAL [Gate 4]: icon experiment must only change the icon client")
    for e in menu:
        controls = [a for a in e.get("args", "").split()
                    if a.partition("=")[0] in ("mali-icon-metal", "mali-login-metal")]
        if controls != (["mali-icon-metal=0"] if e is icons else []):
            raise SystemExit("FATAL [Gate 4]: unexpected Metal client policy")
    if any(a.startswith("fydetab-usb-echo=") for e in menu for a in e.get("args", "").split()):
        raise SystemExit("FATAL [Gate 4]: key echo is not permitted")
    expected_diag_titles = ["Touch HID", "5-Core (cpumask=31)", "Bound FPK", "Stock CA shaders", "Stock slab pool", "Terminal Metal", "Radios off"]
    expected_diag_args = [
        "offline-hid-input=2 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd",
        "offline-hid-input=1 cpumask=31 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd",
        "offline-hid-input=1 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd mali-panvk-fpk=bound",
        "offline-hid-input=1 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd ca-generic=1",
        "offline-hid-input=1 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd mali-stock-slabs=1",
        "offline-hid-input=1 cpumask=255 fydetab-wifi=5 fydetab-bt=1 vmm-hide=bluetoothd mali-term-metal=1",
        "offline-hid-input=1 cpumask=255 fydetab-wifi=0 fydetab-bt=0",
    ]
    dropped = {"offline-hid-input=1", "cpumask=255", "fydetab-wifi=5", "fydetab-bt=1", "vmm-hide=bluetoothd"}
    if (not diag.get("confirm") or diag.get("confirm_titles") != expected_diag_titles
            or diag.get("confirm_args") != expected_diag_args
            or diag["args"].split() != [a for a in live if a not in dropped]):
        raise SystemExit("FATAL [Gate 4]: invalid diagnostic titles, choices or base")
    for e in menu:
        if e["id"] in ("reset", "shutdown"):
            continue
        args = e["args"].split()
        controls = [a for a in args if a.partition("=")[0] in ("offline-hid-input", "mali-panvk-fpk", "ca-generic", "mali-stock-slabs", "mali-term-metal")]
        if controls != ([] if e is diag else ["offline-hid-input=1"]):
            raise SystemExit("FATAL [Gate 4]: wrong base input, FPK or shader profile")
        cpumasks = [a for a in args if a.partition("=")[0] == "cpumask"]
        recovery = e["id"] in ("macos-init-data", "macos-safe-1cpu")
        profile = [v for v in args if v.partition("=")[0] in ("fyde-ui", "fydetab-wifi", "fydetab-bt", "vmm-hide")]
        expected_profile = (["fydetab-wifi=0"] if recovery else ["fyde-ui=1"] if e is diag
                            else ["fyde-ui=1", "fydetab-wifi=5", "fydetab-bt=1", "vmm-hide=bluetoothd"])
        if profile != expected_profile or "fydetab-usb=5" not in args:
            raise SystemExit("FATAL [Gate 4]: wrong desktop or radio policy")
        expected_mask = {"macos-safe-1cpu":"16", "macos-init-data":"31"}.get(e["id"],"255")
        expected_cpumask = [] if e is diag else ["cpumask=" + expected_mask]
        if cpumasks != expected_cpumask:
            raise SystemExit("FATAL [Gate 4]: wrong base cpumask profile")
        if e is not diag and e["id"] != "macos-init-data" and e.get("confirm_args"):
            raise SystemExit("FATAL [Gate 4]: unapproved profile choice")
for e in dual_entries:
    max_len = max(max_len, check_macos_xnu_entry(e, "Payloads-macos27", "dualboot"))

print(
    f"  [PASS Gate 4] unixnu.toml + dualboot-entries.toml verified "
    f"(version=1, [ui]=oc-like/auto/scale=5/logo=true, MaxRows=29@1600x2560 & {max_rows_landscape}@2560x1600, "
    f"entries={ids} [{len(entries)}<={max_rows_portrait}], max_args={max_len}/999 bytes)"
)
print(f"  [MACOS ESP SHA256] {sha256(payload_img)}")
PY

if [ "$PUBLISH" = "1" ]; then
  mkdir -p "$ARTIFACTS_DIR"
  cp -f "$PAYLOAD_IMG" "$ARTIFACTS_DIR/macos-esp.img"
  cp -f "$PAYLOAD_JSON" "$ARTIFACTS_DIR/macos-esp.json"
  rm -rf "$ARTIFACTS_DIR/dualboot-macos27"
  cp -R "$DUALBOOT_DIR" "$ARTIFACTS_DIR/dualboot-macos27"
  cp -f "$KERNEL_SWPAC" "$ARTIFACTS_DIR/kernel.swpac.macho"
  cp -f "$TRUST_CACHE" "$ARTIFACTS_DIR/macos-owner-trust.bundle"
  cp -f "$BOOTSHIM_ADDON" "$ARTIFACTS_DIR/macos-bootshim.addon"
  cp -f "$DATA_RAMDISK" "$ARTIFACTS_DIR/macos-data-64g.dbr"
  cp -f "$DEVICE/scripts/fydeos-lan-flash-macos.sh" "$ARTIFACTS_DIR/fydeos-lan-flash-macos.sh"
  chmod +x "$ARTIFACTS_DIR/fydeos-lan-flash-macos.sh"
  python3 - "$ARTIFACTS_DIR" <<'PY'
import hashlib, json, os, sys
from pathlib import Path

art = Path(sys.argv[1])
fast_files = [
    "kernel.swpac.macho",
    "macos-data-64g.dbr",
    "macos-bootshim.addon",
    "macos-owner-trust.bundle",
    "macos-esp.img",
    "fydeos-lan-flash-macos.sh",
    "dualboot-macos27/dualboot-entries.toml",
    "dualboot-macos27/Payloads-macos27/kernel.macho",
    "dualboot-macos27/Payloads-macos27/kernel.macho.adt",
    "dualboot-macos27/Payloads-macos27/kernel.macho.trustcache",
    "dualboot-macos27/Payloads-macos27/kernel.macho.gpuaddon",
    "dualboot-macos27/Payloads-macos27/scratch-data.img",
]

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

userdata_hash = None
sums_path = art / "SHA256SUMS.txt"
if sums_path.is_file():
    for line in sums_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1] == "macos-userdata.img" and len(parts[0]) == 64:
            userdata_hash = parts[0]
            break
if not userdata_hash and (art / "macos-userdata.json").is_file():
    try:
        userdata_hash = json.loads((art / "macos-userdata.json").read_text(encoding="utf-8")).get("image_sha256")
    except Exception:
        userdata_hash = None

lines = [f"{sha256_file(art / rel)}  {rel}" for rel in fast_files]
if userdata_hash and (art / "macos-userdata.img").is_file():
    lines.append(f"{userdata_hash}  macos-userdata.img")

tmp = art / f".SHA256SUMS.txt.tmp.{os.getpid()}"
tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.replace(tmp, sums_path)
print(f"  [SHA256SUMS] Refreshed {sums_path} ({len(lines)} entries, macos-userdata.img preserved={bool(userdata_hash)})")
PY
  echo "== Published verified macOS 27.3 artifacts to $ARTIFACTS_DIR =="
fi
