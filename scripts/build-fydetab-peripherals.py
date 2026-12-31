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
build_cxx_bundle(
    'fydetab-vop-direct',
    'libFydetabVopDirect.a',
    sorted(vop_dir.glob('*.cpp')),
    [vop_dir, ROOT / 'drivers/GopFramebuffer'],
    ['-DFYDETAB_MACOS27=1'],
)

# 4. FydetabAudio
aud_dir = DEVICE / 'package/FydetabAudio'
build_cxx_bundle('fydetab-audio', 'libFydetabAudio.a', [aud_dir / 'FydetabAudio.cpp'], [aud_dir])

def gate_rk806(src: str) -> str:
    """Bracket only the shared driver's SPI2 critical section in the macOS build."""
    signature = 'int rk806Transfer(bool write, uint8_t reg, uint8_t *value) {'
    lock, unlock = '  IOLockLock(gLock);', '  IOLockUnlock(gLock);'
    if src.count(signature) != 1:
        raise ValueError('unexpected RK806 transfer signature')
    head, body = src.split(signature)
    body, end, tail = body.partition('\n}')
    if (not end or body.count(lock) != 1 or body.count(unlock) != 1 or
            not body.index(lock) < body.index('wr(gSpi, kSpiSer,') < body.rindex('wr(gSpi, kSpiSer,') < body.index(unlock)
            or 'return' in body.split(lock)[1].split(unlock)[0]):
        raise ValueError('unexpected RK806 transfer locking or CS lifetime')
    body = body.replace(lock, lock + '\n  if (!fydetab_rk806_dvfs_begin()) { IOLockUnlock(gLock); return -1; }')
    body = body.replace(unlock, '  fydetab_rk806_dvfs_end();\n' + unlock)
    return head + signature + body + end + tail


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
pmic = ROOT / 'build/rk3588-dvfs/Rk3588Pmic.cpp'
pmic.parent.mkdir(parents=True, exist_ok=True)
pmic.write_text('extern "C" bool fydetab_rk806_dvfs_begin(void);\n'
                'extern "C" void fydetab_rk806_dvfs_end(void);\n' +
                gate_rk806((dvfs_src_dir / pmic.name).read_text()))
dvfs_sources = [pmic if src.name == pmic.name else src for src in sorted(dvfs_src_dir.glob('*.cpp'))]
dvfs_sources.append(DEVICE / 'package/Rk3588DvfsBoard.cpp')
build_cxx_bundle('rk3588-dvfs', 'libRk3588Dvfs.a', dvfs_sources, [dvfs_src_dir, DEVICE / 'package'])

# 6. FydetabMali (Mali-G610 CSF kernel driver + build-time mali_csffw.inc generation)
import hashlib
mali_dir = DEVICE / 'package/Mali'
mali_out = ROOT / 'build/fydetab-mali'
mali_out.mkdir(parents=True, exist_ok=True)
fw_candidates = []
if os.environ.get('FYDETAB_MALI_CSFFW'):
    fw_candidates.append(Path(os.environ['FYDETAB_MALI_CSFFW']))
for cand in (
    DEVICE.parent / 'cache/mali_csffw.bin',
    Path(os.environ.get('IPADOS_REPO', Path.home() / 'work/project/fydetab_duo_macOS')) / '.cache/firmware/mali_csffw.bin',
    Path('/mnt/mac/Users') / Path.home().name / 'work/project/fydetab_duo_macOS/.cache/firmware/mali_csffw.bin',
):
    fw_candidates.append(cand)
fw_path = next((p for p in fw_candidates if p.is_file()), None)
if fw_path is None:
    sys.exit(f'build-fydetab-peripherals: missing mali_csffw.bin (checked {[str(p) for p in fw_candidates]})')
fw_bytes = fw_path.read_bytes()
fw_sha = hashlib.sha256(fw_bytes).hexdigest()
EXPECTED_FW_SHA = '8e7c821a55ca1c345cc79f61243616dd25fc35b81f090946f302886d67712df5'
if fw_sha != EXPECTED_FW_SHA:
    sys.exit(f'build-fydetab-peripherals: mali_csffw.bin SHA-256 {fw_sha} != pinned {EXPECTED_FW_SHA}')
fw_inc = mali_out / 'mali_csffw.inc'
header = f'// Generated from {fw_path.name} ({len(fw_bytes)} bytes, sha256 {fw_sha}). Do not edit.\n'
if not fw_inc.is_file() or not fw_inc.read_text(errors='ignore').startswith(header):
    lines = [header]
    for off in range(0, len(fw_bytes), 32):
        lines.append(','.join(f'0x{b:02x}' for b in fw_bytes[off:off + 32]) + ',\n')
    fw_inc.write_text(''.join(lines))
build_cxx_bundle(
    'fydetab-mali',
    'libFydetabMali.a',
    [mali_dir / 'Mali.cpp'],
    [mali_out, mali_dir],
    ['-DFYDETAB_MACOS27=1', '-Wno-overloaded-virtual', '-Wno-unused-function'],
)

# Bluetooth is linked independently of the Wi-Fi NIC. Validate the local
# controller firmware before generating a header in the build tree only.
bt_dir = DEVICE / "package/FydetabBluetooth"
bt_out = ROOT / "build/fydetab-bluetooth"
bt_out.mkdir(parents=True, exist_ok=True)
fw_dir = Path(os.environ.get("FYDETAB_FW_DIR", fw_path.parent))
subprocess.run([sys.executable, str(DEVICE / "scripts/stage-fydetab-bluetooth.py"),
                str(fw_dir / "BCM4362A2.hcd"), str(bt_out / "FydetabBcm4362.h")], check=True)
bsd_recipe = ROOT / "build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/bsd/DEVELOPMENT/kern_sysctl.o.json"
bsd_rec = json.loads(bsd_recipe.read_text().strip().rstrip(","))
bt_flags = ["-I", str(bt_dir), "-I", str(bt_out)]
bt_objs = [bt_out / "FydetabBluetooth.o", bt_out / "FydetabBluetoothTty.o"]
compile_unit(cxx_rec, bt_dir / "FydetabBluetooth.cpp", bt_objs[0], bt_flags, bt_out)
compile_unit(bsd_rec, bt_dir / "FydetabBluetoothTty.c", bt_objs[1], bt_flags, bt_out)
make_archive(bt_out, "libFydetabBluetooth.a", bt_objs)

# 7. LinkStubs
stubs_out = ROOT / 'build/link-stubs'
stubs_out.mkdir(parents=True, exist_ok=True)
stubs_src = DEVICE / 'package/LinkStubs.c'
stubs_obj = stubs_out / 'LinkStubs.o'
compile_unit(c_rec, stubs_src, stubs_obj, [], stubs_out)
make_archive(stubs_out, 'libLinkStubs.a', [stubs_obj])
