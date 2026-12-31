#!/usr/bin/env python3
"""Replay synthetic If0 boot reports through the production USB and macOS HID path."""
from pathlib import Path
import platform
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1] / "package"
usb = (root / "FydetabUsb/NativeUsb.cpp").read_text()
hid = (root / "FydetabHid/FydetabMacHidInput.cpp").read_text()
probe = (root / "FydetabHid/HidInputProbe.cpp").read_text()


def section(src, start, end):
    a = src.index(start)
    return src[a:src.index(end, a)]


# Only emulate the hardware boundary, console switch and IOHID report sink.
# No input device, OS event stream, or captured keystroke data is accessed.
code = r"""
#include <array>
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <deque>
#include "MouseReport.h"
using IOReturn = int;
constexpr IOReturn kIOReturnSuccess = 0;
static unsigned toggles;
static uint64_t tickUs = 1;
static uint64_t nowUs() { return tickUs; }
static void fydetab_vop_console_toggle() { ++toggles; }
static void echoKeyboardReport(const uint8_t *) {}
using Boot = std::array<uint8_t, 8>;
static std::deque<Boot> expected;
static IOReturn result;
static IOReturn sendBytes(const uint8_t *report, size_t length) {
    assert(!expected.empty() && length == 9 && report[0] == 1);
    assert(!memcmp(report + 1, expected.front().data(), 8));
    expected.pop_front();
    return result;
}
"""
code += section(usb, "volatile uint32_t native_usb_hid_reports", "extern volatile uint32_t fydetab_kbd_hid_ok")
code += section(usb, "volatile uint32_t native_usb_mouse_seq", "\n}")
code += section(usb, "using fydetabusb::MouseLayout", "constexpr uint64_t kOhci0Phys")
code += section(usb, "struct HidDev {", "struct DmaPool {")
code += section(usb, "void bumpSeq(", "void mmioWrite32(")
code += section(usb, 'extern "C" void fydetab_kbd_session(', 'extern "C" void fydetab_usb_start(')
code += section(usb, "void publishReport(", "void serviceHid(")
code += section(probe, "volatile uint32_t native_hid_input_events", "static bool startHidChild(")
code += section(hid, "static const unsigned char kMacHidReportDescriptor", "// Relative Mouse + Wheel")
code += section(hid, "enum FydetabHidRole", "class FydetabMacHidInput")
code += """
struct Harness {
    FydetabHidRole role = kRolePrimary;
    IOReturn sendButtonsCombined() { assert(false); return -1; }
"""
code += section(hid, "    uint32_t lastKbdSeq =", "    int prevIds[")
code += section(hid, "    void emitKeyboardReport(", "    static void pollTick(")
code += r"""
};

int main() {
    // Check IOHID's interpretation as well as the emitted bytes. The low bit
    // is Left Control (E0), not Left GUI (E3). Right Control is E4.
    constexpr uint8_t keyboard[] = {
        0x05,1, 0x09,6, 0xa1,1, 0x85,1, 0x05,7, 0x19,0xe0, 0x29,0xe7,
        0x15,0, 0x25,1, 0x75,1, 0x95,8, 0x81,2,
        0x75,8, 0x95,1, 0x81,3,
        0x19,0, 0x29,0x65, 0x15,0, 0x25,0x65, 0x75,8, 0x95,6, 0x81,0, 0xc0
    };
    static_assert(sizeof(kMacHidReportDescriptor) >= sizeof(keyboard));
    assert(!memcmp(kMacHidReportDescriptor, keyboard, sizeof(keyboard)));

    HidDev keyboardIf{};
    keyboardIf.kbdBoot = true;
    Harness h;
    auto push = [&](Boot packet) {
        publishReport(&keyboardIf, packet.data());
        expected.push_back(packet);
    };
    auto drain = [&] {
        h.pollUsbInputs();
        assert(expected.empty() && native_usb_kbd_head == native_usb_kbd_tail);
        assert(h.lastKbdSeq == native_usb_kbd_seq);
    };
    constexpr uint8_t c = 0x06;
    // Exercise the real ring across wraparound. Queue complete chords within
    // one poll, and also poll between individual modifier and key transitions.
    native_usb_kbd_head = UINT32_MAX - 2;
    native_usb_kbd_tail = UINT32_MAX - 2;
    for (unsigned bits = 0; bits <= 255; ++bits) {
        const auto flags = static_cast<uint8_t>(bits);
        push({flags});
        push({flags, 0, c});
        push({flags});
        push({});
        drain();
        push({flags, 0, 4, 5, 7, 8, 9, c});
        drain();
        push({0, 0, c});
        drain();
        push({});
        drain();
    }
    assert(!toggles && !native_usb_kbd_drops && !fydetab_kbd_hid_errors);
    assert(fydetab_kbd_hid_ok == 7 * 256 && native_usb_kbd_seq == fydetab_kbd_hid_ok);

    // The physical array allows explicit Ctrl and Shift, which exceed
    // virtual Report 1's 0x65 array maximum. Only fold unambiguous packets.
    unsigned flags = 0;
    assert(!modifierHeartbeat(tickUs, &flags));
    keyboardIf.kbdBoot = false;
    push({0x02, 0, 0xe0, c, 4, 5, 6, 7}); // no boot ACK, leave untouched
    push({0, 0, 0xe1, 4});
    drain();
    keyboardIf.kbdBoot = true;
    push({0x02, 1, 0xe0, c}); // nonzero reserved byte, ambiguous layout
    push({0, 1, 0xe5, 0x33});
    drain();
    keyboardIf.maxPacket = 16;
    push({0x02, 0, 0xe0, c});
    push({0, 0, 0xe1, 4});
    drain();
    keyboardIf.maxPacket = 8;

    // Both Shift keys, including when the ordinary key is released
    // first. macOS owns character translation for the active layout.
    constexpr uint8_t a = 0x04, semicolon = 0x33;
    for (uint8_t shift : {0xe1, 0xe5}) {
        const uint8_t mask = shift == 0xe1 ? 0x02 : 0x20;
        push({0, 0, shift});
        expected.back() = {mask};
        push({0, 0, shift, a});
        expected.back() = {mask, 0, a};
        push({0, 0, shift});
        expected.back() = {mask};
        drain();
        push({0, 0, semicolon, shift});
        expected.back() = {mask, 0, semicolon};
        push({0, 0, semicolon});
        push({});
        drain();
    }
    push({0x08, 0, 0xe0, 0xe5, 0xe5, c, 0xe1, 0xe4});
    expected.back() = {0x3b, 0, c};
    push({0, 0, 0xe0, c});
    expected.back() = {1, 0, c};
    push({});
    drain();
    fydetab_kbd_session(1);
    assert(modifierHeartbeat(tickUs, &flags) && !flags);
    push({0x02, 0, c});
    push({0x08, 0, c});
    push({});
    drain();
    constexpr unsigned shiftBits = kShiftUsb | kShiftChord | kShiftHid;
    assert(modifierHeartbeat(tickUs, &flags) && flags == shiftBits);
    push({0x10});
    push({0x01, 0, 1, 2, 3, 0x66});
    drain();
    assert(modifierHeartbeat(tickUs, &flags) && flags == (shiftBits | kCtrlUsb));
    result = -1;
    push({0x01, 0, c});
    drain();
    result = kIOReturnSuccess;
    assert(modifierHeartbeat(tickUs, &flags) && flags == (shiftBits | kCtrlUsb | kCtrlChord));
    tickUs += 170000000;
    fydetab_kbd_session(1);
    push({0x02, 0, 0xe0, c, 4, 5, 6, 7});
    expected.back() = {0x03, 0, c, 4, 5, 6, 7};
    push({});
    drain();

    assert(modifierHeartbeat(tickUs, &flags) && flags == (shiftBits | 15));
    push({0x80, 0, 4, 0xe4, 0xe4, 0xe0, 0xe2, 7});
    expected.back() = {0x91, 0, 4, 0xe2, 7};
    push({});
    drain();
    // The physical If0 array is 0..255. All six positions must preserve
    // neighbors, across explicit Ctrl/Shift usages and all modifier masks.
    for (unsigned bits = 0; bits <= 255; ++bits) {
        for (unsigned pos = 2; pos < 8; ++pos) {
            constexpr uint8_t usages[] = {0xe0, 0xe1, 0xe4, 0xe5};
            constexpr uint8_t masks[] = {0x01, 0x02, 0x10, 0x20};
            for (unsigned m = 0; m < 4; ++m) {
                Boot input{static_cast<uint8_t>(bits), 0, 4, 5, 6, 7, 8, 9};
                input[pos] = usages[m];
                push(input);
                auto &want = expected.back();
                want[0] |= masks[m];
                for (unsigned n = pos; n < 7; ++n) want[n] = want[n + 1];
                want[7] = 0;
                push({});
                drain();
            }
        }
    }
    // No ordinary usage or unhandled modifier may turn into Shift or Ctrl.
    for (unsigned usage = 0; usage <= 255; ++usage) {
        if (usage == 0xe0 || usage == 0xe1 || usage == 0xe4 || usage == 0xe5 ||
            usage == 0x45 || usage == 0x46) continue; // console keys tested below
        push({0, 0, static_cast<uint8_t>(usage)});
        push({});
        drain();
    }
    assert(toggles == 0);
    tickUs += 10000000;
    assert(modifierHeartbeat(tickUs, &flags) && flags == 255);
    assert(!modifierHeartbeat(tickUs, &flags));
    fydetab_kbd_session(1);
    assert(!modifierHeartbeat(tickUs, &flags));
    gModifierWindow = 0; // simulate reboot
    fydetab_kbd_session(1);
    // A Ctrl bit and array-form Shift must not claim an array Ctrl.
    push({0x01, 0, 0xe1, a});
    expected.back() = {0x03, 0, a};
    push({});
    drain();
    assert(modifierHeartbeat(tickUs, &flags) && flags == (255u & ~kCtrlArray));
    gModifierWindow = 0;
    fydetab_kbd_session(1);
    push({0, 0, 0xe5});
    expected.back() = {0x20};
    drain();
    assert(modifierHeartbeat(tickUs, &flags) && flags == (kShiftUsb | kShiftArray));
    result = -1;
    push({0, 0, 0xe5, semicolon});
    expected.back() = {0x20, 0, semicolon};
    drain();
    result = kIOReturnSuccess;
    assert(modifierHeartbeat(tickUs, &flags) && flags == (kShiftUsb | kShiftChord | kShiftArray));
    push({0, 0, 0xe5, semicolon});
    expected.back() = {0x20, 0, semicolon};
    push({});
    drain();
    assert(modifierHeartbeat(tickUs, &flags) && flags == (shiftBits | kShiftArray));
    gModifierWindow = 0;
    fydetab_kbd_session(1);
    tickUs += 180000000;
    push({0x01, 0, c});
    push({0, 0, 0xe1, a});
    expected.back() = {0x02, 0, a};
    drain();
    assert(modifierHeartbeat(tickUs, &flags) && !flags);
    gModifierWindow = 0;
    fydetab_kbd_session(1);
    fydetab_kbd_session(0);
    assert(!modifierHeartbeat(tickUs, &flags));

    // The three reserved shortcuts consume only their own usage. Holding
    // the shortcut must not retrigger or remove a simultaneous C.
    for (Boot shortcut : {Boot{0,0,0x45,c}, Boot{0,0,0x46,c},
                          Boot{0x05,0,0x0f,c}, Boot{0x50,0,0x0f,c}}) {
        const auto before = toggles;
        for (unsigned i = 0; i < 2; ++i) {
            push(shortcut);
            expected.back() = {shortcut[0], 0, c};
        }
        push({});
        drain();
        assert(toggles == before + 1);
    }
    push({1, 0, 0x0f});     // Ctrl+L
    push({0x88, 0, c});     // both GUI modifiers
    push({});
    drain();
    assert(toggles == 4);
    result = -1;
    push({0x01, 0, c});
    drain();
    result = kIOReturnSuccess;
    push({});
    drain();
    assert(fydetab_kbd_hid_errors == 3 && fydetab_kbd_hid_ok + 3 == native_usb_kbd_seq);
    assert(native_usb_kbd_drops == 0 && native_hid_input_results[3] == kIOReturnSuccess);
}
"""

if platform.machine().lower() not in ("arm64", "aarch64"):
    for scope in ("ish", "sy"):
        code = code.replace(
            f'__asm__ volatile("dmb {scope}" ::: "memory");',
            "std::atomic_thread_fence(std::memory_order_seq_cst);",
        )

with tempfile.TemporaryDirectory(prefix="fydetab-keyboard-") as d:
    exe = Path(d) / "keyboard"
    subprocess.run([
        "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
        # The linked test definitions are strong, kernel references are weak imports.
        "-Wno-pointer-bool-conversion", "-fsanitize=address,undefined",
        "-fno-sanitize-recover=all", "-I", str(root / "FydetabUsb"),
        "-x", "c++", "-", "-o", str(exe),
    ], input=code, text=True, check=True)
    subprocess.run([str(exe)], check=True)
print("PASS ASan/UBSan USB→HID: 256 modifier masks, Ctrl/Cmd+C, releases, ring wrap, console keys, 6144 array Control/Shift cases, Shift+A and Shift+semicolon, bounded desktop diagnostics, error accounting")
