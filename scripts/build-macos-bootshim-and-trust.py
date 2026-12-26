#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build Fydetab Duo macOS 27.3 (26C5035r) bootshim NGPUADD2 addon and owner TrustCache bundle.

Produces:
  - <out>/macos-bootshim.addon     (NGPUADD2 containing bootshim/apfs_boot_util, 4 KiB page-signed)
  - <out>/macos-owner-trust.bundle (v2 TrustCache bundle: owner module [apfs_boot_util CDHash] +
                                    IPSW StaticTrustCache + Cryptex1,SystemTrustCache + Cryptex1,AppTrustCache)
  - <out>/macos-bootshim.json      (SHA-256 + CDHash audit manifest)
"""
import argparse
import hashlib
import json
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path


def der_read(data: bytes, at: int):
    tag = data[at]
    size = data[at + 1]
    at += 2
    if size & 0x80:
        n = size & 0x7F
        size = int.from_bytes(data[at : at + n], "big")
        at += n
    if at + size > len(data):
        raise SystemExit("DER exceeds input")
    return tag, data[at : at + size], at + size


def unwrap_im4p_v2_trust(raw: bytes, label: str) -> tuple[bytes, int]:
    data = raw
    if data[:1] == b"\x30":
        _, seq, _ = der_read(data, 0)
        fields = []
        at = 0
        while at < len(seq):
            kind, value, at = der_read(seq, at)
            fields.append((kind, value))
        if len(fields) < 4 or fields[0][1] != b"IM4P" or fields[3][0] != 4:
            raise SystemExit(f"{label}: invalid IM4P trustcache")
        data = fields[3][1]
    version, = struct.unpack_from("<I", data, 0)
    count, = struct.unpack_from("<I", data, 20)
    if version != 2 or len(data) != 24 + count * 24:
        raise SystemExit(f"{label}: not a v2 trustcache module (version={version}, len={len(data)}, count={count})")
    return data, count


def valid_darwinboot_trust_bundle(data: bytes) -> bool:
    """Matches DarwinBoot.c ValidTrustCaches structural validation."""
    if len(data) < 8:
        return False
    count, = struct.unpack_from("<I", data, 0)
    if not 0 < count <= 128:
        return False
    for index in range(count):
        start, = struct.unpack_from("<I", data, 4 + 4 * index)
        end = struct.unpack_from("<I", data, 8 + 4 * index)[0] if index + 1 < count else len(data)
        if start < 4 + 4 * count or (start & 3) or end > len(data) or end - start < 24:
            return False
        if struct.unpack_from("<I", data, start)[0] != 2:
            return False
        entries, = struct.unpack_from("<I", data, start + 20)
        if end - start != 24 + entries * 24:
            return False
        for entry in range(entries):
            at = start + 24 + entry * 24
            if not 1 <= data[at + 20] <= 4:
                return False
            if entry and data[at - 24 : at - 4] >= data[at : at + 20]:
                return False
    return True


def pad8(data: bytes) -> bytes:
    return data + bytes(-len(data) % 8)


def find_ipsw_trustcaches(ipsw_path: Path, device_class: str = "k114cap") -> list[tuple[str, str, bytes]]:
    with zipfile.ZipFile(ipsw_path) as zf:
        bm = plistlib.loads(zf.read("BuildManifest.plist"))
        ident = None
        for bi in bm.get("BuildIdentities", []):
            info = bi.get("Info", {})
            if info.get("DeviceClass") == device_class:
                ident = bi
                break
        if ident is None:
            raise SystemExit(f"DeviceClass {device_class!r} not found in {ipsw_path}")
        manifest = ident["Manifest"]
        out = []
        for comp in ("StaticTrustCache", "Cryptex1,SystemTrustCache", "Cryptex1,AppTrustCache"):
            entry = manifest.get(comp)
            if not entry:
                raise SystemExit(f"Manifest component {comp!r} missing for {device_class}")
            rel = entry["Info"]["Path"]
            out.append((comp, rel, zf.read(rel)))
        return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ipsw", type=Path, required=True)
    p.add_argument("--unixnu", type=Path, required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--pagesize", type=int, default=4096)
    args = p.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    shim_src = args.unixnu / "scripts/macos-boot-shims/apfs_boot_util.c"
    if not shim_src.is_file():
        raise SystemExit(f"missing {shim_src}")

    with tempfile.TemporaryDirectory(prefix="fydetab-bootshim-") as td:
        exe = Path(td) / "apfs_boot_util"
        sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
        # Plain arm64 avoids PAC instructions while running natively under arm64e macOS 27.3.
        subprocess.run([
            "xcrun", "--sdk", "macosx", "clang",
            "-target", "arm64-apple-macos15.0",
            "-isysroot", sdk,
            "-O2", "-Wall", "-Wextra", "-Werror",
            str(shim_src), "-o", str(exe),
        ], check=True)
        subprocess.run([
            "codesign", "--force", "--sign", "-",
            "--pagesize", str(args.pagesize),
            "--identifier", "org.unixnu.apfs_boot_util",
            str(exe),
        ], check=True)
        subprocess.run(["codesign", "--verify", "--strict", str(exe)], check=True)
        detail = subprocess.run(
            ["codesign", "--display", "--verbose=4", str(exe)],
            check=True, capture_output=True, text=True,
        ).stderr
        m = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
        if not m:
            raise SystemExit(f"failed to extract CDHash from codesign output:\n{detail}")
        cdhash_hex = m.group(1)
        exe_bytes = exe.read_bytes()

    # Pack NGPUADD2 with bootshim/apfs_boot_util (0755)
    rel_name = b"bootshim/apfs_boot_util\x00"
    packed = zlib.compress(exe_bytes, 9)
    entry_blob = struct.pack("<IIQQ", len(rel_name), 0o755, len(exe_bytes), len(packed)) + pad8(rel_name) + pad8(packed)
    addon_blob = b"NGPUADD2" + struct.pack("<IIQ", 1, 0, 24 + len(entry_blob)) + entry_blob
    addon_path = args.out_dir / "macos-bootshim.addon"
    addon_path.write_bytes(addon_blob)

    # Assemble v2 TrustCache bundle: owner module (apfs_boot_util) + 3 IPSW modules
    own_hash = bytes.fromhex(cdhash_hex)
    own_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"org.fydetabduo.macos27.bootshim:{cdhash_hex}")
    own_mod = struct.pack("<I16sI", 2, own_uuid.bytes, 1) + own_hash + bytes([2, 0, 0, 0])

    ipsw_mods = []
    meta_mods = []
    for comp, rel, raw in find_ipsw_trustcaches(args.ipsw):
        mod_bytes, cnt = unwrap_im4p_v2_trust(raw, f"{comp} ({rel})")
        ipsw_mods.append(mod_bytes)
        meta_mods.append({"component": comp, "path": rel, "entries": cnt, "sha256": hashlib.sha256(mod_bytes).hexdigest()})

    modules = [own_mod, *ipsw_mods]
    cursor = 4 + 4 * len(modules)
    starts = []
    for mod in modules:
        starts.append(cursor)
        cursor += len(mod)
    bundle = struct.pack(f"<{1 + len(modules)}I", len(modules), *starts) + b"".join(modules)
    if not valid_darwinboot_trust_bundle(bundle):
        raise SystemExit("FATAL: generated TrustCache bundle failed DarwinBoot ValidTrustCaches check!")

    trust_path = args.out_dir / "macos-owner-trust.bundle"
    trust_path.write_bytes(bundle)

    manifest = {
        "addon_path": str(addon_path),
        "addon_sha256": hashlib.sha256(addon_blob).hexdigest(),
        "addon_bytes": len(addon_blob),
        "apfs_boot_util_cdhash": cdhash_hex,
        "pagesize": args.pagesize,
        "trust_bundle_path": str(trust_path),
        "trust_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "trust_bundle_bytes": len(bundle),
        "trust_modules": [{"component": "OwnerBootShim", "entries": 1, "cdhashes": [cdhash_hex]}, *meta_mods],
    }
    (args.out_dir / "macos-bootshim.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"PASS: {addon_path} ({len(addon_blob)} B, cdhash={cdhash_hex})")
    print(f"PASS: {trust_path} ({len(bundle)} B, {len(modules)} v2 modules, DarwinBoot ValidTrustCaches OK)")


if __name__ == "__main__":
    main()
