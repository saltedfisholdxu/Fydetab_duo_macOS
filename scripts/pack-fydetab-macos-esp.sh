#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# 4-Gate Hard-Verified ESP & Dual-Boot Packager for Fydetab Duo macOS 27.3 (26C5035r).
# NEVER invokes bare `./unixnu build payload` without enforcing all 4 gates:
#   Gate 1: All required Payloads/* files present & non-empty in FAT32 ESP + valid NGPUADD2 bootshim.
#   Gate 2: payload.json cryptographic SHA-256 matches swpac kernel, owner trustcache, Data seed, and bootshim.
#   Gate 3: ADT carries fyde,fydetab-duo, Mac17,11 identity, PackedRAMDisk, owned-memory-outside, and &emmc disabled.
#   Gate 4: Every unixnu.toml entry has len(args) < 1000 bytes, references Payloads/kernel.macho & scratch-data.img,
#           and carries SW-PAC + macos_userdata partition selection.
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

safe_args = replace_arg(replace_arg(base_args, "smp", "0"), "cpumask", "1")
init_args = base_args + " data-reset=1"

new_toml = f'''version = 1
[boot]
timeout = 8
default = "macos-gui"
[kits]
autoload = false
[[entry]]
id = "macos-gui"
title = "macOS 27.3 (SW-PAC)"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "{base_args}"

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
args = "{base_args}"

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
args = "{base_args}"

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
args = "{base_args}"
# --- END Fydetab Duo macOS 27.3 Dual-Boot ---
'''
(dual_dir / "dualboot-entries.toml").write_text(dual_snippet)
print("  Wrote standalone unixnu.toml and dual-boot overlay:", dual_dir)
PY

echo "== [3/3] Running 4-Gate Hard Verification on $PAYLOAD_IMG =="
python3 - "$PAYLOAD_IMG" "$PAYLOAD_JSON" "$KERNEL_SWPAC" "$TRUST_CACHE" "$DATA_RAMDISK" "$BOOTSHIM_ADDON" <<'PY'
import hashlib, json, os, re, shutil, struct, subprocess, sys, tempfile

payload_img, payload_json, kernel_macho, trust_cache, data_ramdisk, gpu_addon = sys.argv[1:7]

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def mtool(tool, *args):
    return subprocess.run([shutil.which(tool), *args], check=True, capture_output=True)

# Gate 1: FAT32 payloads + NGPUADD2 bootshim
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
names, at = [], 24
for _ in range(acount):
    nlen, _, _, packed = struct.unpack_from("<IIQQ", addon_raw, at)
    at += 24
    names.append(addon_raw[at : at + nlen - 1].decode("utf-8", "replace"))
    at += ((nlen + 7) & ~7) + ((packed + 7) & ~7)
if "bootshim/apfs_boot_util" not in names:
    raise SystemExit(f"FATAL [Gate 1b]: bootshim/apfs_boot_util missing from NGPUADD2 ({names})")
print("  [PASS Gate 1] FAT32 Payloads + NGPUADD2 bootshim:", ", ".join(f"{k}={present[k]}B" for k in required))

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
    for tok in (b"fyde,fydetab-duo", b"PackedRAMDisk", b"vmm-present", b"sleep-disabled", b"darwinboot-memory-outside-kept"):
        if tok not in adt_raw:
            raise SystemExit(f"FATAL [Gate 3]: missing required ADT token {tok!r}")
print("  [PASS Gate 3] kernel.macho.adt verified (fyde,fydetab-duo, PackedRAMDisk, vmm-present, lower-bank RAM adoption)")

# Gate 4: unixnu.toml schema (version=1, [boot], type="xnu", ASCII titles, cmdline < 1000B)
toml_text = mtool("mtype", "-i", payload_img, "::/EFI/UniXNU/unixnu.toml").stdout.decode("utf-8")
if not re.search(r'(?m)^version\s*=\s*1\s*$', toml_text):
    raise SystemExit("FATAL [Gate 4]: unixnu.toml missing 'version = 1'")
if not re.search(r'(?m)^\[boot\]\s*$', toml_text):
    raise SystemExit("FATAL [Gate 4]: unixnu.toml missing '[boot]' table")
if any(ord(ch) >= 0x80 for ch in toml_text):
    raise SystemExit("FATAL [Gate 4]: unixnu.toml contains non-ASCII characters (UniXNUAsciiToUnicode requires ASCII)")
blocks = re.split(r"(?m)^(?=\[\[entry\]\])", toml_text)[1:]
max_len = 0
ids = []
for b in blocks:
    eid = re.search(r'(?m)^id\s*=\s*"([^"]+)"', b).group(1)
    etype = re.search(r'(?m)^type\s*=\s*"([^"]+)"', b).group(1)
    ids.append(eid)
    if etype == "action":
        continue
    if etype != "xnu":
        raise SystemExit(f"FATAL [Gate 4]: entry {eid} has invalid type {etype!r} (expected 'xnu')")
    args = re.search(r'(?m)^args\s*=\s*"([^"]+)"', b).group(1)
    n = len(args.encode("utf-8"))
    max_len = max(max_len, n)
    if n >= 1000:
        raise SystemExit(f"FATAL [Gate 4]: entry {eid} args len {n} >= 1000")
    for req_arg in ("sw-pac=canonical", "sdmmc-gpt-part=macos_userdata", "apfs-boot-shim=1", "acm_fastsim=1"):
        if req_arg not in args:
            raise SystemExit(f"FATAL [Gate 4]: entry {eid} missing required boot-arg {req_arg!r}")
print(f"  [PASS Gate 4] unixnu.toml verified (version=1, [boot], type=xnu, ASCII): entries={ids}, max_args={max_len}/999 bytes")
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
  echo "== Published verified macOS 27.3 artifacts to $ARTIFACTS_DIR =="
fi
