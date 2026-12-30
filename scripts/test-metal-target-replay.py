#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run with python3 -B scripts/test-metal-target-replay.py after building the bridge.

Apply the bridge's private patches to a disposable m2v checkout and run the real
allocator against two simulated Vulkan memory calls, offline. No GPU required.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEVICE = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", DEVICE.parent))
M2V = Path(os.environ.get("M2V", "/Volumes/UnixnuWork/malimetal/m2v"))


def stage(root):
    shutil.copytree(M2V / "crates", root / "crates", ignore=shutil.ignore_patterns("target"))
    manifest = (M2V / "Cargo.toml").read_text()
    (root / "Cargo.toml").write_text(manifest.replace('    "crates/metal2vulkan-validation",\n', ""))
    shutil.copyfile(WORK / "cache/malimetal/bridge-out/Cargo.lock", root / "Cargo.lock")
    bridge = (DEVICE / "scripts/build-macos-bridge.sh").read_text()
    ordered = re.findall(
        r'^patch -d "\$M2V" -p1 -F 0 -f -i "\$DEVICE_DIR/patches/malimetal/([\w-]+\.patch)"$',
        bridge, re.MULTILINE,
    )
    if [name[:4] for name in ordered] != ["0006", "0007", "0008", "0009", "0010"]:
        raise RuntimeError("review changed bridge patch sequence before allocator replay")
    for name in ordered:
        subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", DEVICE / "patches/malimetal" / name],
                       cwd=root, check=True)
    with (root / "crates/metal2vulkan-runtime/src/memory/targets.rs").open("a") as dst:
        dst.write("\n" + (DEVICE / "tests/metal/target-replay.rs").read_text())


def main():
    with tempfile.TemporaryDirectory(prefix="m2v-target-replay-") as tmp:
        root = Path(tmp)
        stage(root)
        env = dict(os.environ, CARGO_TARGET_DIR=str(root / "target"),
                   CARGO_PROFILE_DEV_DEBUG="0", CARGO_INCREMENTAL="0")
        output = subprocess.check_output(
            ["cargo", "+1.98.0", "test", "--offline", "--quiet",
             "--config", 'source.crates-io.replace-with="rsproxy-sparse"',
             "--config", 'source.rsproxy-sparse.registry="sparse+https://rsproxy.cn/index/"',
             "-p", "metal2vulkan-runtime", "--lib", "memory::targets::target_allocator_replay",
             "--", "--exact", "--nocapture"],
            cwd=root, env=env, text=True,
        )
        print(output, end="")
        if "test result: ok. 1 passed; 0 failed" not in output:
            raise RuntimeError("allocator replay did not execute")


if __name__ == "__main__":
    main()
