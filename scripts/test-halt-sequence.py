#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise board halt decisions and SPI2 ownership. All I/O, threads and power are mocked."""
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


SPI_MOCK = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
static uint32_t regs[1024], *gSpi2 = regs, *gPwm3 = nullptr;
static unsigned writes, pending, early, txDelay = 3;
static bool holdRxBusy;
static uint64_t us;
static uint64_t nowUs() { return us; }
static void IODelay(unsigned delay) {
  us += delay;
  if (pending && !--pending) regs[0x24 / 4] = 0x4c;
}
static uint32_t rd32(volatile uint32_t *base, uint32_t off) {
  if (holdRxBusy && off == 0x800) regs[0x24 / 4] = 0x4d;
  return base[off / 4];
}
static void wr32(volatile uint32_t *base, uint32_t off, uint32_t value) {
  ++writes;
  if (off == 0x400) {
    // Queued but not busy yet. The transmit FIFO empties a little later.
    pending = txDelay;
    regs[0x24 / 4] = 0x48;
  }
  if (off == 8 && !value && pending) ++early;
  base[off / 4] = value;
}
namespace {
"""
# Inject the same build-time hook into a minimal governor transfer. Interrupt it
# after CS has been asserted, before the caller has released its normal lock.
DVFS_MOCK = """
static unsigned gLock;
static uint32_t *gSpi = regs;
static bool interrupt;
static void IOLockLock(unsigned &lock) { assert(!lock++); }
static void IOLockUnlock(unsigned &lock) { assert(--lock == 0); }
static void wr(uint32_t *base, unsigned off, unsigned value) {
  assert(gLock && off == kSpiSer);
  base[off / 4] = value;
}
int rk806Transfer(bool write, uint8_t reg, uint8_t *value) {
  IOLockLock(gLock);
  wr(gSpi, kSpiSer, 1);
  if (interrupt) assert(fydetab_rk806_raw_rw(write, reg, value) == -2);
  wr(gSpi, kSpiSer, 0);
  IOLockUnlock(gLock);
  return 0;
}
"""
SPI_TEST = r"""
int main() {
  // A stuck controller must not have the live transfer reprogrammed.
  uint8_t value = 0x41;
  // Simulate the old overlap between a governor transaction and raw shutdown.
  assert(rk806Transfer(0, 0x5a, &value) == 0);
  interrupt = true;
  assert(rk806Transfer(0, 0x5a, &value) == 0);
  assert(rk806Transfer(0, 0x5a, &value) == -1);
  assert(!gLock && !writes && !us);
  regs[kSpiSer / 4] = 1;
  assert(fydetab_rk806_raw_rw(1, 0x72, &value) == -3 && !writes);
  regs[kSpiSer / 4] = 0;
  regs[kSpiStatus / 4] = 1;
  assert(fydetab_rk806_raw_rw(1, 0x72, &value) == -3);
  assert(writes == 0 && us <= 100005u);
  regs[kSpiStatus / 4] = 0x4c;
  assert(fydetab_rk806_raw_rw(1, 0x72, &value) == 0);
  assert(!pending && !early);
  assert(writes > 0 && regs[kSpiTxData / 4] == 0x41 && !regs[kSpiSer / 4]);
  regs[kSpiRxLevel / 4] = 1;
  regs[kSpiRxData / 4] = 0x80;
  assert(fydetab_rk806_raw_rw(0, 0x5a, &value) == 0 && value == 0x80);
  assert(!regs[kSpiEnable / 4] && !regs[kSpiSer / 4]);
  assert(!fydetab_rk806_dvfs_begin());
  // XNU uses the ID bytes to validate the PMIC. Do not publish a failed read.
  holdRxBusy = true;
  value = 0;
  assert(fydetab_rk806_raw_rw(0, 0x5a, &value) == -5 && value == 0);
  assert(!regs[kSpiEnable / 4] && !regs[kSpiSer / 4]);
  holdRxBusy = false;
  regs[kSpiStatus / 4] = 0x4c;
  regs[kSpiRxLevel / 4] = 0;
  assert(fydetab_rk806_raw_rw(0, 0x5a, &value) < 0);
  assert(!regs[kSpiEnable / 4] && !regs[kSpiSer / 4]);
  regs[kSpiRxLevel / 4] = 1;
  assert(fydetab_rk806_raw_rw(0, 0x5b, &value) == 0);
  txDelay = 200000;
  assert(fydetab_rk806_raw_rw(1, 0x72, &value) == -4);
  assert(!regs[kSpiEnable / 4] && !regs[kSpiSer / 4]);
  puts("PASS SPI2 halt handoff, busy rejection, TX drain, RX timeout and recovery");
}
"""

def verify_spi(td):
    build = (ROOT/"scripts/build-fydetab-peripherals.py").read_text()
    hook = next(n for n in ast.parse(build).body if isinstance(n, ast.FunctionDef) and n.name == "gate_rk806")
    namespace = {}
    exec(ast.get_source_segment(build, hook), namespace)
    gate = namespace["gate_rk806"]
    # Reject upstream drift that could bypass the handoff or leak ownership.
    for bad in (DVFS_MOCK.replace("IOLockLock(gLock);", ""),
                DVFS_MOCK.replace("IOLockUnlock(gLock);", "return -1; IOLockUnlock(gLock);")):
        try:
            gate(bad)
        except ValueError:
            continue
        raise AssertionError("unsafe SPI2 transfer was accepted")
    src = (ROOT/"package/FydetabPower/FydetabPower.cpp").read_text()
    block = src[src.index("// ---- Shutdown/panic"):src.index('extern "C" void fydetab_pmic_pwrctrl1_high')]
    file, binary = Path(td)/"spitest.cpp", Path(td)/"spitest"
    file.write_text(SPI_MOCK+block+gate(DVFS_MOCK)+SPI_TEST)
    subprocess.run(["c++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    file, "-o", binary], check=True)
    subprocess.run([binary], check=True)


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
    assert {b"fydetab: widget-log=", b"fydetab: widget-state=", b"Weather\0", b",Weather,", b"WeatherWidget\0", b"PhotosReliveWidget\0", b"fydetab: weather-state=", b"ctrl_usb=%u ctrl_chord=%u ctrl_hid=%u ctrl_array=%u", b"fydetab: desktop state=", b"fydetab-bt: cu.BLTH ready",
            b"fydetab: macOS b19.14 halt-policy=after-drain", b"view(console=%u blank=%u pm=%u/%u touch=%u mouse=%u)",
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
        verify_spi(td)
        file=Path(td)/"halt.c"
        file.write_text(PRE+helper+"\n"+POST)
        binary=Path(td)/"halt"
        subprocess.run(["cc","-std=c11","-O1","-Wall","-Wextra","-Werror",
                        "-fsanitize=address,undefined","-fno-sanitize-recover=all",
                        file,"-o",binary],check=True)
        subprocess.run([binary],check=True)


if __name__=="__main__":
    main()
