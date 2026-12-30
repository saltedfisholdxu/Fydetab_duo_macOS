#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise only the board halt decision. All I/O, threads and power are mocked."""
from pathlib import Path
import ast
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT/"patches/xnu-12377/24-fydetab-halt-watchdog.patch"
FUNC = "fydetab_arm_halt_after_drain"
PRE = r"""
#include <assert.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define RB_NOSYNC 0x04
#define RB_HALT 0x08
#define RB_UPSDELAY 0x200
#define RB_QUICK 0x400
#define RB_PANIC 0x800
#define HOST_REBOOT_HALT 0x08
#define HOST_REBOOT_UPSDELAY 0x100
#define KERN_SUCCESS 0
#define THREAD_NULL 0
typedef unsigned thread_t;
static int fydetab_halting_system, attempted, started, stopped, checked, names, fail;
static uint32_t busy;
static uint32_t count_busy_buffers(void) { checked++; return busy; }
static void fydetab_halt_watchdog(void) { assert(0 && "do not simulate actual power switching"); }
static int kernel_thread_start_priority(void (*fn)(void), void *arg, int p, unsigned *task) {
    assert(fn==fydetab_halt_watchdog && !arg && p==95 && *task==0);
    assert(checked==1 && !busy && fydetab_halting_system);
    attempted++;
    if (fail) return -1;
    *task=17; started++;
    return 0;
}
static void thread_set_thread_name(unsigned task, const char *n) {
    assert(task==17 && !strcmp(n,"fydetab-halt-wdt")); names++;
}
static void thread_deallocate(unsigned task) { assert(task==17); stopped++; }
#define printf(...) ((void)0)
"""
POST = r"""
#undef printf
int main(void) {
    int cases=0;
    for (unsigned flags=0; flags<64; flags++)
    for (int host=0; host<3; host++)
    for (int counter=0; counter<3; counter++)
    for (int error=0; error<2; error++) {
        busy=(uint32_t[]){0,1,UINT_MAX}[counter]; fail=error;
        int howto=(flags&1 ? RB_HALT : 0) | (flags&2 ? RB_NOSYNC : 0) |
            (flags&4 ? RB_PANIC : 0) | (flags&8 ? RB_QUICK : 0) |
            (flags&16 ? RB_UPSDELAY : 0) | (flags&32 ? 0x80 : 0);
        int option=(int[]){0, HOST_REBOOT_HALT, HOST_REBOOT_UPSDELAY}[host];
        int eligible=(flags&31)==1 && host==1;
        int expected=eligible && !busy;
        fydetab_halting_system=attempted=started=stopped=checked=names=0;
        fydetab_arm_halt_after_drain(howto,option);
        assert(checked==eligible && attempted==expected && fydetab_halting_system==expected);
        assert(started==(expected && !fail) && names==started && stopped==started);
        cases++;
    }
    printf("PASS %d shutdown combinations including quick, no-sync, panic, UPS, busy buffers and thread failure\n",cases);
    return 0;
}
"""


def verify_order(code):
    proc = code.split("\nreboot_kernel(int howto, char *message)\n",1)[1].split("\n}\n",1)[0]
    # Test both unmount passes and the final reboot ownership check.
    tokens = ["proc_shutdown(TRUE);", "sync((proc_t)", "vfs_unmountall(TRUE);",
              "proc_shutdown(FALSE);", "vfs_unmountall(FALSE);", "nbusy = count_busy_buffers();",
              "if_down_all();", "force_reboot:", "&final_shutdown_stage", FUNC+"(howto, hostboot_option);",
              "host_reboot(host_priv_self(), hostboot_option);"]
    after = 0
    for token in tokens:
        at = proc.find(token, after)
        assert at >= 0, f"out of order or missing: {token}"
        after = at + len(token)
    assert proc.count(FUNC+"(")==1
    assert not any(token in proc for token in ("fydetab_halting_system =", "kernel_thread_start_priority(", "fydetab_rk806_dev_off("))


def main():
    pack = (ROOT/"scripts/pack-fydetab-macos-esp.sh").read_text()
    markers = ast.literal_eval("(" + pack.split("for marker in (",1)[1].split("):\n        if kernel.find(marker)",1)[0] + ")")
    assert {b"fydetab: widget-state=", b"PhotosReliveWidget\0", b"fydetab: desktop state=", b"fydetab-bt: cu.BLTH ready",
            b"fydetab: macOS b19.8 halt-policy=after-drain", b"view(console=%u blank=%u pm=%u/%u touch=%u mouse=%u)",
            b"fydetab-bt: HYM8563 CLKOUT %s\n", b"32768-inherited\0", b"32768-enabled\0",
            b"other-rate-preserved\0", b"read-failed\0", b"write-failed\0",
            b"readback-failed\0", b"readback-mismatch\0",
            b"registered=%u off_ms=%u\n", b"late_ack=%u",
            b"fydetab: halt watchdog armed after drain (6s)",
            b"fydetab: halt watchdog skipped busy="} <= set(markers)
    patch = PATCH.read_text()
    # Materialize the newly added function instead of maintaining a second C implementation.
    additions = "\n".join(l[1:] for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++"))
    assert additions.count(FUNC+"(")==2 and additions.count("fydetab_halting_system = 1;")==1
    begin = additions.index("static __attribute__((noinline)) void\n"+FUNC+"(")
    helper = additions[begin:additions.index("\n}",begin)+2]
    assert helper.index("count_busy_buffers()") < helper.index("fydetab_halting_system = 1;")
    assert helper.index("fydetab_halting_system = 1;") < helper.index("kernel_thread_start_priority(")
    assert patch.index("vfs_unmountall(FALSE);") < patch.index(FUNC+"(howto, hostboot_option);") < patch.index("host_reboot(host_priv_self()")
    if len(sys.argv)>1:
        src = Path(sys.argv[1]).read_text()
        assert helper in src
        verify_order(src)
        marker = "\t"+FUNC+"(howto, hostboot_option);"
        bad = src.replace(marker, "").replace("\tproc_shutdown(TRUE);", marker+"\n\tproc_shutdown(TRUE);")
        try:
            verify_order(bad)
        except AssertionError:
            pass
        else:
            raise AssertionError("an early power timer was accepted")
        print("PASS applied XNU shutdown order, early power timer rejected")
    with tempfile.TemporaryDirectory(prefix="fyde-halt-") as td:
        file=Path(td)/"halt.c"
        file.write_text(PRE+helper+"\n"+POST)
        binary=Path(td)/"halt"
        subprocess.run(["cc","-std=c11","-O1","-Wall","-Wextra","-Werror",
                        "-fsanitize=address,undefined","-fno-sanitize-recover=all",
                        file,"-o",binary],check=True)
        subprocess.run([binary],check=True)


if __name__=="__main__":
    main()
