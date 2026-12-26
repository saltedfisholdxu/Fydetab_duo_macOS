#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile Fydetab Duo RK3588S board peripheral archives for macOS 27.3 (arm64e-apple-ios27.0):
  - build/fydetab-usb/libFydetabUsb.a            (OHCI + GL852G Hub + 1c4f:007c folio keyboard/touchpad)
  - build/fydetab-power/libFydetabPower.a        (HX83121A touch + SARADC Vol+/Vol- + SBS battery + HYM8563 RTC + RK806 DEV_OFF)
  - build/fydetab-vop-direct/libFydetabVopDirect.a (VOP2 IOMMU zero-copy direct scanout)
  - build/fydetab-audio/libFydetabAudio.a        (ES8323 I2C7 + I2S0 audio service)
  - build/rk3588-dvfs/libRk3588Dvfs.a            (RK806/RK860x CPU DVFS)
  - build/link-stubs/libLinkStubs.a              (minimal link stubs)
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd().resolve() if (Path.cwd() / 'build/xnu').is_dir() else Path(__file__).resolve().parents[1]
DEVICE = Path(os.environ.get('UNIXNU_DEVICE', Path(__file__).resolve().parents[1])).expanduser().resolve()
sys.path.insert(0, str(ROOT / 'scripts'))
from kernel_target import TRIPLE, check_object

cxx_recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
c_recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
cxx_rec = json.loads(cxx_recipe.read_text().strip().rstrip(','))
c_rec = json.loads(c_recipe.read_text().strip().rstrip(','))
AR = shutil.which('llvm-ar') or '/opt/unixnu-linux/llvm/bin/llvm-ar'


def compile_unit(rec: dict, src: Path, dst: Path, extra_flags: list[str], log_dir: Path) -> None:
    args = rec['arguments']
    cmd = []
    i = 0
    while i < len(args):
        v = args[i]
        if v == rec['file']:
            cmd.append(str(src))
        elif v in ('-o', '-MF', '-MT', '-MJ'):
            if v == '-o':
                cmd.extend(['-o', str(dst)])
            i += 1
        elif v == '-Xclang' and i + 1 < len(args) and args[i + 1].startswith('-W'):
            i += 1
        elif not v.startswith('-W') and v not in ('-MD', '-MP'):
            cmd.append(v)
        i += 1
    cmd.extend([
        '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
        '-Wno-c99-designator', '-Wno-reorder-init-list',
        '-Wno-deprecated-enum-enum-conversion', '-Wno-unnecessary-virtual-specifier',
        '-Wno-error=unknown-warning-option',
        '-mgeneral-regs-only',
        '-I', str(ROOT / '.cache/xnu-work/osfmk'),
        *extra_flags,
    ])
    res = subprocess.run(cmd, cwd=rec['directory'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (log_dir / f'{src.stem}.log').write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f'{src}:\n' + res.stdout[-4000:])
    check_object(dst.read_bytes(), src.stem)


def make_archive(out_dir: Path, name: str, objs: list[Path]) -> None:
    archive = out_dir / name
    archive.unlink(missing_ok=True)
    subprocess.run([AR, 'rcs', str(archive), *[str(o) for o in objs]], check=True)
    print(f'{name}: -Werror build and {TRIPLE} audit passed -> {archive}')


def build_cxx_bundle(out_rel: str, archive_name: str, sources: list[Path], includes: list[Path], extra: list[str] = ()) -> None:
    out = ROOT / 'build' / out_rel
    out.mkdir(parents=True, exist_ok=True)
    flags = []
    for inc in includes:
        flags.extend(['-I', str(inc)])
    flags.extend(extra)
    objs = []
    for src in sources:
        dst = out / (src.stem + '.o')
        compile_unit(cxx_rec, src, dst, flags, out)
        objs.append(dst)
    make_archive(out, archive_name, objs)


# 1. FydetabUsb
usb_dir = DEVICE / 'package/FydetabUsb'
build_cxx_bundle('fydetab-usb', 'libFydetabUsb.a', [usb_dir / 'NativeUsb.cpp'], [usb_dir])

# 2. FydetabPower
pwr_dir = DEVICE / 'package/FydetabPower'
build_cxx_bundle('fydetab-power', 'libFydetabPower.a', [pwr_dir / 'FydetabPower.cpp'], [pwr_dir])

# 3. FydetabVopDirect
vop_dir = DEVICE / 'package/FydetabVopDirect'
build_cxx_bundle('fydetab-vop-direct', 'libFydetabVopDirect.a', sorted(vop_dir.glob('*.cpp')), [vop_dir])

# 4. FydetabAudio
aud_dir = DEVICE / 'package/FydetabAudio'
build_cxx_bundle('fydetab-audio', 'libFydetabAudio.a', [aud_dir / 'FydetabAudio.cpp'], [aud_dir])

# 5. Rk3588Dvfs (shared RK3588 SoC driver + Fydetab Duo rail table)
dvfs_src_dir = next(
    (p for p in (
        ROOT / 'scripts/data/Rk3588Dvfs',
        DEVICE / '../refs/UniXNU-rk3588-common/scripts/data/Rk3588Dvfs',
    ) if p.is_dir()),
    None,
)
if dvfs_src_dir is None:
    sys.exit('build-fydetab-peripherals: missing Rk3588Dvfs sources')
dvfs_sources = sorted(dvfs_src_dir.glob('*.cpp')) + [DEVICE / 'package/Rk3588DvfsBoard.cpp']
build_cxx_bundle('rk3588-dvfs', 'libRk3588Dvfs.a', dvfs_sources, [dvfs_src_dir, DEVICE / 'package'])

# 6. LinkStubs
stubs_out = ROOT / 'build/link-stubs'
stubs_out.mkdir(parents=True, exist_ok=True)
stubs_src = DEVICE / 'package/LinkStubs.c'
stubs_obj = stubs_out / 'LinkStubs.o'
compile_unit(c_rec, stubs_src, stubs_obj, [], stubs_out)
make_archive(stubs_out, 'libLinkStubs.a', [stubs_obj])
