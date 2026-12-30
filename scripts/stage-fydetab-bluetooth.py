#!/usr/bin/env python3
"""Build-only Broadcom HCD header. Keep both firmware and header outside git."""
from hashlib import sha256
from pathlib import Path
import argparse
import struct
import tempfile

SHA256 = "18901a5bef1d418b6895e92d0afae36234f4160b237465dfca3d75e9844e93ef"


def validate(data: bytes) -> None:
    pos = 0
    for record in range(508):
        if pos + 3 > len(data):
            raise ValueError("truncated HCD header")
        op, length = struct.unpack_from("<HB", data, pos)
        pos += 3
        if length < 4 or pos + length > len(data):
            raise ValueError("truncated HCD payload")
        if record == 507:
            if op != 0xfc4e or length != 4 or data[pos:] != b"\xff" * 4:
                raise ValueError("expected terminal Launch_RAM")
        elif op != 0xfc4c or length <= 4:
            raise ValueError(f"unexpected HCD record {record}")
        pos += length
    if len(data) != 80602 or sha256(data).hexdigest() != SHA256:
        raise ValueError("unexpected BCM4362A2 firmware SHA-256")


def stage(source: Path, output: Path) -> None:
    if output.name != "FydetabBcm4362.h" or output.resolve() == source.resolve():
        raise ValueError("expected a separate build/FydetabBcm4362.h file")
    data = source.read_bytes()
    validate(data)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=output.parent, delete=False) as f:
        f.write("// Generated from pinned BCM4362A2.hcd. Do not commit.\n#pragma once\n")
        f.write("static constexpr unsigned char kBcm4362Hcd[] = {\n")
        for offset in range(0, len(data), 16):
            f.write("  " + ", ".join(f"0x{b:02x}" for b in data[offset:offset+16]) + ",\n")
        f.write("};\n")
    Path(f.name).replace(output)
    print(f"BCM4362A2 validated {len(data)} bytes, 508 HCD commands, SHA-256 {SHA256}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hcd", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stage(args.hcd, args.output)
