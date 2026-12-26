#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build 3-tier Software PAC kernel module (PipaSwPac + PipaSwPacPatcher) for Fydetab Duo RK3588S."""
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

recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
record = json.loads(recipe.read_text().strip().rstrip(','))

swpac_dir = DEVICE / 'package/SwPac'
out = ROOT / 'build/fydetab-swpac'
out.mkdir(parents=True, exist_ok=True)


def build_one(src: Path, dst: Path) -> None:
    args = record['arguments']
    cmd = []
    i = 0
    while i < len(args):
        v = args[i]
        if v == record['file']:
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
        '-mno-implicit-float',
        '-I', str(swpac_dir),
        '-I', str(ROOT / '.cache/xnu-work/osfmk'),
    ])
    res = subprocess.run(cmd, cwd=record['directory'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (out / f'{src.stem}.log').write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f'{src}:\n' + res.stdout[-4000:])
    check_object(dst.read_bytes(), src.stem)


objs = []
for name in ('PipaSwPacPatcher.cpp', 'PipaSwPac.cpp'):
    src = swpac_dir / name
    dst = out / (src.stem + '.o')
    build_one(src, dst)
    objs.append(dst)

ar = shutil.which('llvm-ar') or '/opt/unixnu-linux/llvm/bin/llvm-ar'
archive = out / 'libFydetabSwPac.a'
archive.unlink(missing_ok=True)
subprocess.run([ar, 'rcs', str(archive), *[str(o) for o in objs]], check=True)
print(f'FydetabSwPac: -Werror build and {TRIPLE} audit passed -> {archive}')
