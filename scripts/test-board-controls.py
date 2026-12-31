#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise menu actions without touching host display, audio or power services."""
from pathlib import Path
import subprocess, tempfile

root = Path(__file__).resolve().parents[1]
src = root / 'desktop'
program = (src / 'BoardControls.m').read_text()
assert program.count('#import "SpeakerTest.h"') == 1
assert (src / 'Fydetab.m').read_text().count('[[FydetabBoardControls alloc] initWithMenu:') == 1
mock = (root / 'tests/desktop/board-controls.m').read_text()
with tempfile.TemporaryDirectory() as td:
    t = Path(td)
    code = mock.replace('// IMPLEMENTATION', program.replace('#import "SpeakerTest.h"', ''))
    (t/'test.m').write_text(code)
    subprocess.run(['clang', '-fobjc-arc','-O1','-Wall','-Wextra','-Werror','-Wno-deprecated-declarations',
                    '-fsanitize=address,undefined','-fno-sanitize-recover=all','-I',src,t/'test.m',
                    '-framework','Foundation','-o',t/'test'],check=True)
    linked = subprocess.check_output(['otool','-L',t/'test'], text=True)
    assert not any(x in linked for x in ['IOKit.framework','AppKit.framework','AudioToolbox.framework'])
    subprocess.run([t/'test'],check=True)
