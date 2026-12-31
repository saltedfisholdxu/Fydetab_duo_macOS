# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage the same macOS Metal ABI for both the Rust bridge and the plugin."""
from pathlib import Path
import shutil
import subprocess
import sys

PATCHES = Path(__file__).resolve().parents[1] / "patches/malimetal"
SOURCES = ("frontend/NativeBridgeMetalFrontend.mm", "frontend/NativeBridgeMetalFrontend.h",
           "frontend/bridge/NativeMetalObjects.h", "frontend/bridge/NativeMetalBridge.h",
           "bridge/NativeMetalBridge.rs", "bridge/NativeMetalObjects.rs")


def stage(source: Path, output: Path) -> None:
    for relative in SOURCES:
        dst = output / relative
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source / relative, dst)
    for name in ("0001-macos-texture-swizzle.patch", "0002-macos-extern-functions.patch",
                 "0004-macos-device-oom-log-rate.patch", "0005-macos-specialized-name.patch",
                 "0011-macos-weather-render-constants.patch"):
        subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", str(PATCHES / name)],
                       cwd=output, check=True)


if __name__ == "__main__":
    stage(Path(sys.argv[1]), Path(sys.argv[2]))
