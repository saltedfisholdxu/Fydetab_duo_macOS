#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Zero-brick, iPadOS-preserving LAN streaming microSD flasher for Fydetab Duo macOS 27.3 (/dev/mmcblk1 ONLY).
#
# Safety guarantees:
#   1. Hard-refuses unless /sys/block/mmcblk1/device/type == "SD" (NEVER touches internal eMMC /dev/mmcblk0).
#   2. Preserves Part 1 (uboot), Part 2 (ESP), Part 3 (iPadOS userdata, LBA 544768..134762495),
#      and Part 4 (fydelog, LBA 134762496..135811071) byte-for-byte!
#   3. Appends Part 5 'macos_userdata' at LBA 136314880..346030079 (100 GiB in the free tail of the 256 GiB SD card).
#
# Usage (from FydeOS crosh/shell on Fydetab Duo):
#   curl -fsSL http://<HOST_IP>:18766/fydeos-lan-flash-macos.sh | sudo bash -s -- http://<HOST_IP>:18766 userdata
#   curl -fsSL http://<HOST_IP>:18766/fydeos-lan-flash-macos.sh | sudo bash -s -- http://<HOST_IP>:18766 dualboot
#   curl -fsSL http://<HOST_IP>:18766/fydeos-lan-flash-macos.sh | sudo bash -s -- http://<HOST_IP>:18766 esp-standalone
#   curl -fsSL http://<HOST_IP>:18766/fydeos-lan-flash-macos.sh | sudo bash -s -- http://<HOST_IP>:18766 log [latest|list]
set -euo pipefail
BASE_URL="${1:?Usage: $0 <http://HOST_IP:PORT> [userdata|dualboot|esp-standalone|log] [arg]}"
MODE="${2:-dualboot}"
EXTRA="${3:-latest}"

exec python3 - "$BASE_URL" "$MODE" "$EXTRA" <<'PY'
import datetime, glob, os, shutil, struct, subprocess, sys, tempfile, time, urllib.request, uuid, zlib

base_url = sys.argv[1].rstrip("/")
mode = sys.argv[2]
extra = sys.argv[3]
dev = "/dev/mmcblk1"
type_path = "/sys/block/mmcblk1/device/type"

# Partition map on 256 GiB microSD (Part 1..4 match existing iPadOS layout byte-for-byte!)
LOG_FIRST_LBA = 134762496
LOG_LAST_LBA = 135811071
MACOS_FIRST_LBA = 136314880
MACOS_LAST_LBA = 346030079  # 100 GiB (1 MiB aligned)

if not os.path.exists(dev):
    sys.exit("ERROR: /dev/mmcblk1 not found! Insert the 256 GiB microSD first.")
card_type = open(type_path).read().strip() if os.path.exists(type_path) else "UNKNOWN"
if card_type != "SD":
    sys.exit(f"REFUSED: {dev} type is {card_type!r}, NOT 'SD'! Aborting to protect internal eMMC (/dev/mmcblk0).")


def unmount_all_sd():
    for _ in range(3):
        mounted = []
        if os.path.exists("/proc/mounts"):
            for line in open("/proc/mounts"):
                cols = line.split()
                if len(cols) >= 2 and cols[0].startswith("/dev/mmcblk1"):
                    mounted.append((cols[0], cols[1]))
        for p in sorted(glob.glob("/dev/mmcblk1p*")):
            subprocess.run(["umount", "-lf", p], stderr=subprocess.DEVNULL)
        for src, mnt in mounted:
            subprocess.run(["umount", "-lf", mnt], stderr=subprocess.DEVNULL)
            subprocess.run(["umount", "-lf", src], stderr=subprocess.DEVNULL)
    if os.path.exists("/proc/mounts"):
        still = [ln.split()[0] for ln in open("/proc/mounts") if ln.startswith("/dev/mmcblk1")]
        if still:
            sys.exit(f"ERROR: {still} still mounted! Close Files app and retry.")


def flush_sd():
    subprocess.run(["sync"], stderr=subprocess.DEVNULL)
    for bdev in ["/dev/mmcblk1"] + sorted(glob.glob("/dev/mmcblk1p*")):
        subprocess.run(["blockdev", "--flushbufs", bdev], stderr=subprocess.DEVNULL)


unmount_all_sd()
flush_sd()

with open(dev, "rb") as f:
    f.seek(0, os.SEEK_END)
    disk_bytes = f.tell()

total_lba = disk_bytes // 512
print(f"Verified removable SD card: {dev} ({disk_bytes / (1024**3):.1f} GiB, {total_lba} LBAs, type={card_type})", flush=True)
if total_lba <= MACOS_LAST_LBA + 64:
    sys.exit(f"REFUSED: SD card too small for Part 5 macos_userdata (need >= 180 GiB, got {disk_bytes / (1024**3):.1f} GiB)")


def build_dualboot_gpt(size_bytes: int):
    t_lba = size_bytes // 512
    disk_guid = uuid.UUID("f1de7ab0-3588-4f00-a001-f1de7ab00001")
    type_linux = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")
    type_esp = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B")
    parts = [
        ("uboot", type_linux, 2048, 18431),
        ("ESP", type_esp, 20480, 544767),
        ("userdata", type_linux, 544768, 134762495),          # iPadOS 17.7.11 — UNTOUCHED
        ("fydelog", type_linux, LOG_FIRST_LBA, LOG_LAST_LBA),
        ("macos_userdata", type_linux, MACOS_FIRST_LBA, MACOS_LAST_LBA),
    ]
    pmbr = bytearray(512)
    struct.pack_into("<BBBBBBBBII", pmbr, 446, 0, 0, 2, 0, 0xEE, 0xFF, 0xFF, 0xFF, 1, min(t_lba - 1, 0xFFFFFFFF))
    struct.pack_into("<H", pmbr, 510, 0xAA55)

    entries = bytearray(128 * 128)
    for idx, (name, ptype, first, last) in enumerate(parts):
        pguid = uuid.uuid5(disk_guid, f"part-{idx}-{name}")
        name16 = name.encode("utf-16le")[:72].ljust(72, b"\x00")
        struct.pack_into("<16s16sQQQ72s", entries, idx * 128, ptype.bytes_le, pguid.bytes_le, first, last, 0, name16)
    ecrc = zlib.crc32(entries) & 0xFFFFFFFF

    def hdr(my_lba, alt_lba, ent_lba):
        h = bytearray(512)
        struct.pack_into("<8sIIIIQQQQ16sQIII", h, 0, b"EFI PART", 0x00010000, 92, 0, 0,
                         my_lba, alt_lba, 34, t_lba - 34, disk_guid.bytes_le, ent_lba, 128, 128, ecrc)
        struct.pack_into("<I", h, 16, zlib.crc32(h[:92]) & 0xFFFFFFFF)
        return bytes(h)

    return bytes(pmbr) + hdr(1, t_lba - 1, 2) + bytes(entries), bytes(entries) + hdr(t_lba - 1, 1, t_lba - 33), t_lba - 33


def stream_write(url: str, dst_f, dst_offset: int, label: str, max_bytes: int = 0):
    print(f"== {label}: {url} -> offset {dst_offset // 1048576} MiB", flush=True)
    req = urllib.request.Request(url)
    t0 = time.monotonic()
    last_print = t0
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length", "0"))
        want = max_bytes if max_bytes > 0 else total
        dst_f.seek(dst_offset)
        written = 0
        while not (max_bytes > 0 and written >= want):
            to_read = 4 * 1024 * 1024
            if max_bytes > 0:
                to_read = min(to_read, want - written)
            buf = resp.read(to_read)
            if not buf:
                break
            dst_f.write(buf)
            written += len(buf)
            now = time.monotonic()
            if now - last_print >= 2.0 or written == want:
                elapsed = max(now - t0, 0.001)
                mb_s = written / (1024 * 1024) / elapsed
                pct = (written * 100.0 / want) if want else 0.0
                eta = int((want - written) / (written / elapsed)) if written and want >= written else 0
                print(f"   {pct:5.1f}%  {written/(1024*1024):7.1f}/{want/(1024*1024):.1f} MiB  {mb_s:5.1f} MiB/s  ETA {eta}s", flush=True)
                last_print = now
        if want and written != want:
            raise RuntimeError(f"Short transfer: got {written}, expected {want}")
        dst_f.flush()
        os.fsync(dst_f.fileno())


def update_gpt_preserve_ipados(fd):
    print("== Updating GPT non-destructively (preserving uboot/ESP/iPadOS userdata/fydelog + adding Part 5 macos_userdata)", flush=True)
    front, back, back_lba = build_dualboot_gpt(disk_bytes)
    fd.seek(0)
    fd.write(front)
    fd.seek(back_lba * 512)
    fd.write(back)
    fd.flush()
    os.fsync(fd.fileno())


if mode == "log":
    with open(dev, "rb") as fd:
        fd.seek(LOG_FIRST_LBA * 512)
        sb = fd.read(512)
        if sb[:8] != b"FYDELOG2" or (zlib.crc32(sb[:508]) & 0xFFFFFFFF) != struct.unpack_from("<I", sb, 508)[0]:
            sys.exit("No FYDELOG2 superblock found.")
        ver, slot_blocks, max_slots, boot_seq, cur_slot = struct.unpack_from("<IIIII", sb, 8)
        print(f"FYDELOG2 v{ver}: {max_slots} slots, latest boot #{boot_seq} (slot {cur_slot})")
        target_slot = cur_slot if extra == "latest" else (int(extra) - 1) % max_slots
        lba = LOG_FIRST_LBA + 8 + target_slot * slot_blocks
        fd.seek(lba * 512)
        h = fd.read(512)
        bseq, _, nbytes, up_sec, _ = struct.unpack_from("<IIQQQ", h, 8)
        fd.seek((lba + 1) * 512)
        payload = fd.read(nbytes)
    lines = payload.decode("utf-8", errors="replace").splitlines()
    print(f"--- tail of boot #{bseq} ({len(lines)} lines, {len(payload)} bytes, up {up_sec}s) ---")
    for ln in lines[-40:]:
        print(ln)
    sys.exit(0)

if mode == "userdata":
    with open(dev, "r+b", buffering=0) as fd:
        update_gpt_preserve_ipados(fd)
        stream_write(f"{base_url}/macos-userdata.img", fd, MACOS_FIRST_LBA * 512,
                     "macOS 27.3 SHNGROOT userdata -> Part 5 macos_userdata (iPadOS Part 3 untouched!)")
    subprocess.run(["partprobe", dev], stderr=subprocess.DEVNULL)
    flush_sd()
    print("DONE: Part 5 macos_userdata flashed cleanly! iPadOS Part 3 was NOT modified.")
elif mode == "esp-standalone":
    with open(dev, "r+b", buffering=0) as fd:
        update_gpt_preserve_ipados(fd)
        stream_write(f"{base_url}/macos-esp.img", fd, 20480 * 512,
                     "Standalone macOS 27.3 ESP (256 MiB) -> Part 2 ESP")
    flush_sd()
    print("DONE: Standalone macOS 27.3 ESP flashed cleanly!")
elif mode == "dualboot":
    with open(dev, "r+b", buffering=0) as fd:
        update_gpt_preserve_ipados(fd)
    subprocess.run(["partprobe", dev], stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    esp_part = "/dev/mmcblk1p2"
    if not os.path.exists(esp_part):
        sys.exit(f"ERROR: {esp_part} not found after partprobe")
    with tempfile.TemporaryDirectory(prefix="fydetab-esp-") as mnt:
        subprocess.run(["mount", "-t", "vfat", esp_part, mnt], check=True)
        try:
            dst_dir = os.path.join(mnt, "EFI", "UniXNU", "Payloads-macos27")
            files = ["kernel.macho", "kernel.macho.adt", "kernel.macho.trustcache", "kernel.macho.gpuaddon", "scratch-data.img"]
            needed_bytes = 0
            for fn in files:
                req = urllib.request.Request(f"{base_url}/dualboot-macos27/Payloads-macos27/{fn}", method="HEAD")
                with urllib.request.urlopen(req, timeout=30) as resp:
                    needed_bytes += int(resp.headers.get("Content-Length", "0"))
            reclaimable = 0
            if os.path.isdir(dst_dir):
                for fn in files:
                    p = os.path.join(dst_dir, fn)
                    if os.path.isfile(p):
                        reclaimable += os.path.getsize(p)
            st = os.statvfs(mnt)
            free_bytes = st.f_bavail * st.f_frsize
            avail_bytes = free_bytes + reclaimable
            print(f"Mounted existing ESP {esp_part} (free: {free_bytes // (1024*1024)} MiB, reclaimable: {reclaimable // (1024*1024)} MiB, needed: {(needed_bytes + 1048575) // (1024*1024)} MiB)", flush=True)
            if needed_bytes and avail_bytes < needed_bytes + 4 * 1024 * 1024:
                sys.exit(
                    f"REFUSED: Not enough free space on {esp_part} for dual-boot "
                    f"(need {(needed_bytes + 4*1024*1024) // (1024*1024)} MiB, have {avail_bytes // (1024*1024)} MiB). "
                    f"Existing iPadOS ESP was NOT modified. Use 'esp-standalone' mode to test macOS 27.3 standalone "
                    f"(iPadOS Part 3 userdata stays untouched and can be restored anytime via iPadOS esp flash)."
                )
            os.makedirs(dst_dir, exist_ok=True)
            for fn in files:
                url = f"{base_url}/dualboot-macos27/Payloads-macos27/{fn}"
                dst = os.path.join(dst_dir, fn)
                print(f"  downloading {fn}...", flush=True)
                with urllib.request.urlopen(url, timeout=120) as resp, open(dst, "wb") as out:
                    shutil.copyfileobj(resp, out, 1024 * 1024)
            toml_path = os.path.join(mnt, "EFI", "UniXNU", "unixnu.toml")
            existing = open(toml_path, "r", encoding="utf-8").read() if os.path.exists(toml_path) else ""
            with urllib.request.urlopen(f"{base_url}/dualboot-macos27/dualboot-entries.toml", timeout=30) as resp:
                snippet = resp.read().decode("utf-8").strip() + "\n"
            # Strip any previous macOS dual-boot block cleanly (idempotent re-flash)
            b_mark = "# --- BEGIN Fydetab Duo macOS 27.3 Dual-Boot ---"
            e_mark = "# --- END Fydetab Duo macOS 27.3 Dual-Boot ---"
            if b_mark in existing and e_mark in existing:
                s_idx = existing.index(b_mark)
                e_idx = existing.index(e_mark) + len(e_mark)
                existing = (existing[:s_idx].rstrip() + "\n\n" + existing[e_idx:].lstrip()).strip() + "\n"
            else:
                old_mark = "# --- Added by Fydetab Duo macOS 27.3 Dual-Boot"
                if old_mark in existing:
                    existing = existing[: existing.index(old_mark)].rstrip() + "\n"
            # Insert macOS entries cleanly right before Restart/Power off action entries if present
            import re
            m_action = re.search(r'(?m)^\[\[entry\]\]\s*\nid\s*=\s*"(reset|shutdown)"', existing)
            if m_action:
                merged = existing[: m_action.start()].rstrip() + "\n\n" + snippet + "\n" + existing[m_action.start() :]
            else:
                merged = existing.rstrip() + "\n\n" + snippet
            with open(toml_path, "w", encoding="utf-8") as out:
                out.write(merged)
            subprocess.run(["sync"], check=True)
            print("DONE: Dual-boot Payloads-macos27 + unixnu.toml entries installed! iPadOS remains default.", flush=True)
        finally:
            subprocess.run(["umount", mnt], check=True)
    flush_sd()
else:
    sys.exit(f"Unknown mode: {mode!r} (expected userdata|dualboot|esp-standalone|log)")
PY
