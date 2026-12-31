#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the CW90 scanout reuse guard against simulated Esmart and MMU registers."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
src = (root / "package/FydetabVopDirect/FydetabVopDirect.cpp").read_text()
slots = src.index("constexpr uint32_t kIovaSlotBase")
start = src.index('extern "C" bool fydetab_vop_scanout_available(')
code = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <initializer_list>
""" + src[slots:src.index(";", slots)+1] + r"""
// boot-82: firmware GOP, Esmart2 MST and post-init MMU status.
constexpr uint32_t boot=0xeda40000U, mst=0x1c14, ready=0x19;
uint32_t vopSlotCount[kIovaSlots], vopFlipIova, vopShownIova, vopSavedGuiIova;
uint32_t vopWinMst=mst, live=boot, status[2]={ready,ready};
bool vopDirectReady=true, changing=false;
volatile uint8_t raw, *vopRegs=&raw;
uint32_t vopRead(uint32_t off) {
    assert(vopRegs && off==mst);
    if (changing) live ^= 0x400;
    return live;
}
uint32_t mmuRead(unsigned b, uint32_t off) {
    assert(vopRegs && b<2 && off==4);
    return status[b];
}
""" + src[start:src.index("\n}", start)+2] + r"""
int main() {
    unsigned checks=0;
    auto check=[&](uint32_t addr, bool expected) {
        ++checks;
        assert(fydetab_vop_scanout_available(addr)==expected);
    };
    check(0,false); check(boot,false); check(UINT32_MAX,false);
    for (unsigned s=0; s<kIovaSlots; ++s) {
        const uint32_t a=kIovaSlotBase+kIovaSlotBytes*s;
        check(a,false);
        vopSlotCount[s]=3999; check(a,false);
        vopSlotCount[s]=8193; check(a,false);
        vopSlotCount[s]=8192; check(a,true);
        changing=true; check(a,false); changing=false; live=boot;
        vopSlotCount[s]=4000; check(a+4,false); check(a,true);
        for (unsigned j=0; j<kIovaSlots; ++j) {
            for (auto *reg : {&live,&vopShownIova,&vopFlipIova,&vopSavedGuiIova}) {
                const uint32_t old=*reg;
                *reg=kIovaSlotBase+kIovaSlotBytes*j; check(a,s!=j);
                *reg+=4096; check(a,s!=j);
                *reg=old;
            }
        }
        vopDirectReady=false; check(a,false); vopDirectReady=true;
        vopRegs=nullptr; check(a,false); vopRegs=&raw;
        vopWinMst=0; check(a,false); vopWinMst=mst;
        live=0; check(a,false); live=UINT32_MAX; check(a,false); live=boot;
        for (auto &bank : status) {
            for (bank=0; bank<8; ++bank) check(a,bank==1);
            bank=ready;
        }
    }
    // Pending GUI flip, then F12 console with the new GUI frame saved.
    live=vopShownIova=0xf0000000U;
    vopSavedGuiIova=vopFlipIova=0xf2000000U;
    check(0xf0000000U,false); check(0xf2000000U,false); check(0xf4000000U,true);
    live=boot; vopShownIova=vopFlipIova;
    check(0xf0000000U,true); check(0xf2000000U,false);
    printf("PASS ASan/UBSan CW90 VOP: %u slot, latch, F12 and MMU checks\n",checks);
}
"""
with tempfile.TemporaryDirectory(prefix="fydetab-vop-") as d:
    exe = Path(d) / "scanout"
    subprocess.run(["clang++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-x", "c++", "-", "-o", exe], input=code, text=True, check=True)
    subprocess.run([exe], check=True)
