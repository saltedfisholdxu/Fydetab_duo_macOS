#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the board's manual PWM14 path with MMIO, halt and IORegistry mocks."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
src = (root / "package/FydetabPower/FydetabPower.cpp").read_text()
probe = (root / "package/LegacyDisplayProbe.cpp").read_text()
assert probe.index("if (eth) fydetab_ethernet_probe();") < probe.index("if (&fydetab_power_start) fydetab_power_start();")
startup = src[src.index('extern "C" void fydetab_power_start(void) {'):]
assert startup.index("if (!gPwm3)") < startup.index("if (powerOn)") < startup.index("brightnessStart(")
off = src[src.index('extern "C" void fydetab_backlight_off(void) {'):src.index('extern "C" bool fydetab_rk806_dvfs_begin')]
code = src[src.index("// ---- Manual PWM14"):src.index('extern "C" void fydetab_rtc_early_init(void) {')]
head = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>
using IOReturn = int;
enum { kIOReturnSuccess, kIOReturnBusy, kIOReturnBadArgument, kIOReturnError,
       kIOReturnNotReady, kIOReturnNoMemory };
static uint32_t regs[16];
static volatile uint32_t *gPwm3;
static unsigned calls, haltAt, writes, delayUs, failedWrite, nestedAt;
static bool refusePublish, halting;
static unsigned gSpi2State;
static constexpr unsigned kSpiHalting=2;
static volatile int haltState, *haltGuard;
#define fydetab_halting_system (*haltGuard)
struct IOService;
extern "C" void fydetab_backlight_off(void);
extern "C" IOReturn fydetab_brightness_set(IOService *, unsigned);
static void step();
struct IOService {
    unsigned value;
    bool setProperty(const char *name, unsigned long long n, unsigned bits) {
        assert(!strcmp(name,"FydetabBrightness") && bits==32 && n>=10 && n<=100);
        step();
        if (refusePublish) return false;
        value = n;
        return true;
    }
    void removeProperty(const char *name) {
        assert(!strcmp(name,"FydetabBrightness"));
        value=0;
    }
};
static IOService service;
static void step() {
    if (halting) return;
    ++calls;
    if (calls==haltAt) {
        halting=true; haltState=1;
        fydetab_backlight_off();
    }
    if (calls==nestedAt)
        assert(fydetab_brightness_set(&service,43)==kIOReturnBusy);
}
static uint32_t rd32(volatile uint32_t *base,uint32_t off) {
    assert(base==regs && (off==0x24 || off==0x28 || off==0x2c));
    auto value=base[off/4];
    step();
    return value;
}
static void wr32(volatile uint32_t *base,uint32_t off,uint32_t value) {
    assert(base==regs && (off==0x28 || off==0x2c));
    if (!halting) {
        assert(off==0x28 && value>=97 && value<=600 && base[11]==11);
    }
    if (++writes!=failedWrite) base[off/4]=value;
    step();
}
static void IODelay(unsigned us) { delayUs+=us;step(); }
"""
tail = r"""
static unsigned duty(unsigned percent) {
    // Same board curve used in the iPadOS port, derived independently at 600 ticks.
    return 42+(((1024*percent+50)/100-1)*558+511)/1023;
}
static void reset(unsigned period=600,unsigned value=480,unsigned ctrl=11) {
    calls=haltAt=writes=delayUs=failedWrite=nestedAt=service.value=0;
    refusePublish=halting=false;
    gBrightnessReady=gSpi2State=0;
    haltState=0; haltGuard=&haltState;
    gPwm3=regs;
    regs[9]=period;regs[10]=value;regs[11]=ctrl;
}
static void start() {
    reset();
    brightnessStart(&service);
    assert(service.value==79 && !writes && regs[10]==480);
    calls=0;
}
int main() {
    reset();
    assert(fydetab_brightness_set(&service,25)==kIOReturnNotReady && !calls);
    brightnessStart(nullptr);
    haltGuard=nullptr;
    brightnessStart(&service);
    assert(!calls && !service.value);
    haltGuard=&haltState;
    gPwm3=nullptr;
    brightnessStart(&service);
    assert(!calls && !service.value && fydetab_brightness_set(&service,25)==kIOReturnNotReady);
    start();
    for(unsigned n:{0u,1u,9u,101u,~0u})
        assert(fydetab_brightness_set(&service,n)==kIOReturnBadArgument && !writes);
    for(unsigned i=0;i<3;i++) {
        for(unsigned n:{0u,1u,10u,75u,601u,0x4bu,~0u}) {
            reset();regs[9+i]=n;
            brightnessStart(&service);
            assert(!service.value && !writes);
            start();regs[9+i]=n;
            assert(fydetab_brightness_set(&service,36)==kIOReturnNotReady && !writes && !service.value);
        }
    }
    for(unsigned n=10;n<=100;n++) {
        start();
        assert(fydetab_brightness_set(&service,n)==kIOReturnSuccess);
        assert(service.value==n && regs[9]==600 && regs[10]==duty(n) && regs[11]==11);
        assert(writes==1 && delayUs>=25 && delayUs<100);
        reset(600,duty(n),11);
        brightnessStart(&service);
        assert(service.value==n && !writes);
    }
    start();
    refusePublish=true;
    assert(fydetab_brightness_set(&service,50)==kIOReturnNoMemory && !service.value);
    start();failedWrite=1;
    assert(fydetab_brightness_set(&service,50)!=kIOReturnSuccess && regs[10]==480 && regs[11]==11);
    assert(!service.value);
    start();gSpi2State=kSpiHalting;
    assert(fydetab_brightness_set(&service,50)==kIOReturnNotReady && !writes);
    start();haltState=1;
    assert(fydetab_brightness_set(&service,50)==kIOReturnNotReady && !writes);
    start();regs[10]=duty(50);
    assert(fydetab_brightness_set(&service,50)==kIOReturnSuccess && !writes && service.value==50);
    start();
    assert(fydetab_brightness_set(&service,50)==kIOReturnSuccess);
    unsigned steps=calls;
    for(unsigned i=1;i<=steps;i++) {
        start();nestedAt=i;
        assert(fydetab_brightness_set(&service,50)==kIOReturnSuccess && service.value==50);
        start();haltAt=i;
        assert(fydetab_brightness_set(&service,50)!=kIOReturnSuccess);
        assert(halting && !(regs[11]&0x41) && !regs[10] && !service.value);
        unsigned count=writes;
        assert(fydetab_brightness_set(&service,80)==kIOReturnNotReady && writes==count);
    }
    reset(); halting=true; fydetab_backlight_off(); brightnessStart(&service);
    assert(!service.value && !regs[10] && !(regs[11]&0x41));
    printf("PASS ASan/UBSan PWM14: UEFI seed, 91 levels, invalid modes, publication errors, %u halt and busy interleavings\n",steps);
}
"""
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "brightness.cpp"
    path.write_text(head + off + code + tail)
    subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    path, "-o", path.with_suffix("")], check=True)
    subprocess.run([path.with_suffix("")], check=True)
