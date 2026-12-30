#!/usr/bin/env python3
"""Build an AP6275P firmware include in the macOS build tree. No network profiles."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import tempfile

# Only vendor radio inputs from the supported Fydetab Duo image. Reject stale files.
BLOBS = (
    ("kWifiFirmware", "fw_bcm43752a2_pcie_ag.bin", "6a2dbe01e72221defba91a52e158768d973a3c85ca2d881c924379e35ad36b23"),
    ("kWifiNvram", "nvram_AP6275P.txt", "b4780f7b86a5680dbe496815dbe07aa22010701de2d8c60570b8274a42db215b"),
    ("kWifiClm", "clm_bcm43752a2_pcie_ag.blob", "d81ba8adc8b3bc0a5589146b31bc318122693d8a116a5028d3fe826556c5a92a"),
)


def nvram_blob(raw):
    if len(raw) > 40000 or b'\0' in raw:
        raise ValueError("invalid AP6275P NVRAM")
    lines = [line.partition(b'#')[0].strip() for line in raw.splitlines()]
    entries = [line for line in lines if b'=' in line]
    if not entries:
        raise ValueError("empty AP6275P NVRAM")
    data = b'\0'.join(entries) + b'\0\0'
    data += b'\0' * (-len(data) % 4)
    n = len(data) // 4
    return data + struct.pack('<I', ((~n & 0xffff) << 16) | n)


def build(src, dst):
    arrays = []
    for name, filename, digest in BLOBS:
        path = src / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 << 20:
            raise ValueError("missing or invalid firmware file " + filename)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("unexpected SHA-256 for " + filename)
        if name == "kWifiNvram":
            data = nvram_blob(data)
        arrays.append((name, data))
    if dst.name != "wifi_fw.inc" or dst.is_symlink():
        raise ValueError("expected generated wifi_fw.inc")
    dst.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile("w", dir=dst.parent, delete=False) as out:
        out.write("// Generated AP6275P firmware for local builds only.\n")
        for name, data in arrays:
            out.write(f"alignas(4) static const unsigned char {name}[] = {{\n")
            for i in range(0, len(data), 32):
                out.write(",".join(map(str, data[i:i + 32])) + ",\n")
            out.write(f"}};\nstatic const unsigned {name}Size = sizeof({name});\n")
    os.replace(out.name, dst)
    print("PASS AP6275P pinned vendor blobs", *(len(data) for _, data in arrays))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    if os.environ.get("FYDETAB_FW_DIR"):
        root = Path(os.environ["FYDETAB_FW_DIR"])
    elif os.environ.get("FYDETAB_MALI_CSFFW"):
        root = Path(os.environ["FYDETAB_MALI_CSFFW"]).parent
    else:
        parser.error("set FYDETAB_FW_DIR to the AP6275P firmware directory")
    build(root, opts.out)
