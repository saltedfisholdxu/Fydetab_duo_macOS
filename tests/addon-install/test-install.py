#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay the built macOS addon's installation using XNU source and memory-only vnodes."""
from pathlib import Path
import argparse
import struct
import sys
import subprocess
import tempfile
import zlib


def section(src, marker):
    start = src.index(marker)
    return src[start:src.index("\n}", start) + 2] + "\n"


def contents(blob):
    signature, count, flags, size = struct.unpack_from("<8sIIQ", blob)
    assert signature == b"NGPUADD2" and flags == 0 and size == len(blob)
    at = 24
    files = {}
    for _ in range(count):
        n, mode, raw, length = struct.unpack_from("<IIQQ", blob, at)
        at += 24
        name = blob[at:at+n-1].decode()
        assert 2 <= n <= 160 and blob[at+n-1] == 0 and name not in files
        at += (n + 7) & ~7
        data = zlib.decompress(blob[at:at+length])
        at += (length + 7) & ~7
        assert len(data) == raw
        files[name] = (mode, data)
    assert at == size and len(files) == count
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true", help="include simulated VFS diagnostics")
    parser.add_argument("--source", type=Path, required=True, help="staged XNU bsd/kern/kern_exec.c")
    parser.add_argument("--esp", type=Path, required=True, help="regular dual-boot ESP image file")
    parser.add_argument("--previous", type=Path, action="append", default=[], help="prior 8- or 14-file add-on")
    args = parser.parse_args()
    base = Path(__file__).resolve().parent
    for path in [args.esp, args.source, *args.previous]:
        if not path.is_file() or path.is_symlink():
            parser.error("use regular files only for the ESP, built XNU source and previous add-ons")
    if len(args.previous) > 4:
        parser.error("provide up to four prior versions per run")
    target = subprocess.check_output(["mcopy", "-i", args.esp, "::/EFI/UniXNU/Payloads-macos27/kernel.macho.gpuaddon", "-"])
    reference = contents(target)
    assert len(reference) == 19
    src = args.source.read_text()
    helpers = src[src.index("static voidpf\nnative_gpu_addon_zalloc"):src.index("/* Creates the missing parent directories of an addon path")]
    fragments = [helpers] + [section(src, marker) for marker in (
        "static int\nnative_gpu_addon_parents(proc_t p, user_addr_t scratch, const char *path)\n{",
        "static void\nnative_gpu_addon_install(proc_t p, user_addr_t scratch)\n{")]
    with tempfile.TemporaryDirectory(prefix="fyde-install-") as wd:
        tmp = Path(wd)
        unit = tmp / "replay.c"
        exe = tmp / "replay"
        unit.write_text('#include "vfs.h"\n'+"\n".join(fragments)+'\n#include "exercise.h"\n')
        subprocess.run(["clang", "-std=gnu11", "-g", "-O1", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I", base, unit, "-lz", "-o", exe], check=True)
        imports = {line.split()[-1] for line in subprocess.check_output(["nm","-u",exe],text=True).splitlines() if line.strip()}
        assert not imports.intersection({"_open", "_openat", "_fopen", "_mkdir", "_rename", "_unlink",
                                         "_mount", "_system", "_execve", "_connect"})
        for path in [None, *args.previous]:
            old = path.read_bytes() if path else b""
            previous = contents(old) if old else {}
            assert not previous or len(previous) in (8, 14, 19)
            changes = sum(v != previous.get(k) for k,v in reference.items())
            packet = struct.pack("<IIQ", len(previous), changes, len(target)) + target
            if old:
                packet += struct.pack("<Q",len(old)) + old
            print("Testing",path.name if path else "fresh install", "expected changes", changes, flush=True)
            result = subprocess.run([exe], input=packet, stdout=subprocess.PIPE, timeout=55)
            if result.returncode:
                sys.stderr.buffer.write(result.stdout)
                result.check_returncode()
            lines = result.stdout.decode().splitlines()
            # Routine installs/upgrades must never emit ENOENT "failed (2)" noise before parent creation.
            assert not any("failed (2)" in line for line in lines), f"unexpected ENOENT failure log: {lines}"
            expected_eio_logs = 1 if path is None else 0
            eio_logs = [line for line in lines if "in-place rewrite failed" in line]
            assert len(eio_logs) == expected_eio_logs, f"unexpected rewrite-failure logs ({len(eio_logs)} != {expected_eio_logs}): {eio_logs}"
            if expected_eio_logs:
                assert "failed (5), unlink+recreate failed (5)" in eio_logs[0], f"expected EIO(5) on fault=2: {eio_logs[0]}"
            for line in lines:
                if line.startswith(("files=", "PASS ")):
                    print(line)
                elif args.verbose:
                    print("simulated VFS", line)
        print("PASS actual XNU installer and zlib with memory-only file operations, mode and content, fault recovery and repeat boot")


if __name__ == "__main__":
    main()
