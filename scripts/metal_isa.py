"""Reject unscaled RCpc2 atomics in the macOS arm64e Metal plugin."""
from pathlib import Path
import runpy
import struct


def rcpc2(word: int) -> bool:
    # size:2 011001 opc:2 0 imm9:9 00 Rn:5 Rt:5. Exclude reserved variants.
    if word & 0x3F200C00 != 0x19000000:
        return False
    size, op = word >> 30, (word >> 22) & 3
    return op < 2 or (op == 2 and size < 3) or (op == 3 and size < 2)


def check_metal_isa(binary: bytes) -> None:
    reader = runpy.run_path(str(Path(__file__).with_name("rewrite-arm64e-pac.py")))
    _, slices = reader["_collect_slices"](binary, allow_arm64=False)
    if len(slices) != 1 or not slices[0]["is_arm64e"]:
        raise ValueError("expected a single arm64e Metal plugin")
    image = slices[0]
    text = [s for s in image["sections"] if (s["segname"], s["sectname"]) == ("__TEXT", "__text")]
    if len(text) != 1:
        raise ValueError("missing or ambiguous plugin __text")
    start, size = text[0]["fileoff"], text[0]["size"]
    if size < 4 or size % 4 or start + size > len(binary):
        raise ValueError("invalid plugin code range")
    code = memoryview(binary)[start:start + size]
    hits = []
    for i, (word,) in enumerate(struct.iter_unpack("<I", code)):
        if rcpc2(word):
            offset = start + i * 4
            if not any(a <= offset < b for a, b in image["data_in_code"]):
                hits.append(offset)
    if hits:
        raise ValueError(f"NativeMaliMetal has {len(hits)} RCpc2 sites (first at {hits[0]:#x}). "
                         "Rebuild with scripts/build-macos-bridge.sh")
