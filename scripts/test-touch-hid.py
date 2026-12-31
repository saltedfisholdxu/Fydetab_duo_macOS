#!/usr/bin/env python3
"""Exercise the actual macOS touch HID report builders (mode=1 & mode=2) without a device."""
from pathlib import Path
import platform
import re
import subprocess
import tempfile

repo = Path(__file__).resolve().parents[1]
source = (repo / "package/FydetabHid/FydetabMacHidInput.cpp").read_text()


def region(start, end):
    a = source.index(start)
    return source[a:source.index(end, a)]


# Static invariants on FydetabMacHidInput::start() and publishDisplayContainerID().
start_body = region("    bool start(IOService *provider)", "    void stop(IOService *provider)")
i_pub = start_body.find("publishDisplayContainerID();")
i_start = start_body.find("IOHIDDevice::start(provider)")
assert 0 <= i_pub < i_start, "publishDisplayContainerID() must run before IOHIDDevice::start(provider)"
assert 'setProperty("kUSBContainerID", text);' in source, "missing kUSBContainerID publication"
assert 'setProperty("displayUUID", text);' in source, "missing displayUUID publication"
assert "bool invertPointerY = false;" in source, "invertPointerY must default to false"
assert "invertPointerY = pointerFlipYRequested();" in start_body, "start() must apply pointerFlipYRequested()"

# Cross-check against NativeLegacyDisplay::containerID() in refs/UniXNU when present.
display_cpp = repo.parent / "refs/UniXNU/drivers/GopFramebuffer/NativeLegacyDisplay.cpp"
ref_container_code = ""
if display_cpp.is_file():
    disp_src = display_cpp.read_text()
    m = re.search(
        r'static const char label\[\]="builtin-display-container";.*?'
        r'uuid\[6\]=.*?uuid\[8\]=.*?;',
        disp_src,
        re.S,
    )
    assert m, "NativeLegacyDisplay::containerID() FNV-1a body not found"
    ref_container_code = f"""
static void refNativeLegacyContainerUUID(uint64_t seed, char text[37]) {{
    uint8_t uuid[16] = {{}};
    {m.group(0)}
    snprintf(text, 37, "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X",
             uuid[0], uuid[1], uuid[2], uuid[3], uuid[4], uuid[5], uuid[6], uuid[7],
             uuid[8], uuid[9], uuid[10], uuid[11], uuid[12], uuid[13], uuid[14], uuid[15]);
}}
"""
else:
    ref_container_code = """
static void refNativeLegacyContainerUUID(uint64_t seed, char text[37]) {
    static const char label[] = "builtin-display-container";
    uint8_t uuid[16] = {};
    uint64_t h = 0xcbf29ce484222325ull;
    for (unsigned i = 0; i < 8; ++i) h = (h ^ ((seed >> (8 * i)) & 0xff)) * 0x100000001b3ull;
    for (unsigned half = 0; half < 2; ++half) {
        for (const char *c = label; *c; ++c) h = (h ^ (uint8_t)*c) * 0x100000001b3ull;
        h = (h ^ half) * 0x100000001b3ull;
        for (unsigned i = 0; i < 8; ++i) uuid[half * 8 + i] = (uint8_t)(h >> (8 * i));
    }
    uuid[6] = (uint8_t)((uuid[6] & 0x0f) | 0x50);
    uuid[8] = (uint8_t)((uuid[8] & 0x3f) | 0x80);
    snprintf(text, 37, "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X",
             uuid[0], uuid[1], uuid[2], uuid[3], uuid[4], uuid[5], uuid[6], uuid[7],
             uuid[8], uuid[9], uuid[10], uuid[11], uuid[12], uuid[13], uuid[14], uuid[15]);
}
"""

handle_touch_src = region("    void handleTouchFrame(", "    void emitKeyboardReport(")
if platform.machine().lower() not in ("arm64", "aarch64"):
    handle_touch_src = handle_touch_src.replace(
        '__asm__ volatile("dmb ish" ::: "memory");',
        "std::atomic_thread_fence(std::memory_order_seq_cst);",
    )

code = r"""
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>
#include "MouseReport.h"

static volatile uint32_t native_usb_mouse_head, native_usb_mouse_tail;
static volatile uint32_t native_usb_mouse_ring[fydetabusb::kMouseRingCap];

using IOReturn = int;
constexpr IOReturn kIOReturnSuccess = 0;

static unsigned mode = 0;
static int cwArg = -1, mouseArg = -1;
static bool hasFlipArg = false;
static unsigned flipArgVal = 0;
static volatile uint32_t native_touch_seq = 0, native_touch_count = 0, native_touch_hid_reports = 0;
static volatile int native_touch_xs[12] = {}, native_touch_ys[12] = {}, native_touch_ids[12] = {};

static bool PE_parse_boot_argn(const char *key, unsigned *out, size_t n) {
    assert(n == sizeof(unsigned));
    if (!strcmp(key, "fy-cw") || !strcmp(key, "fydetab-mouse-rot")) {
        int value = !strcmp(key, "fy-cw") ? cwArg : mouseArg;
        if (value < 0) return false;
        *out = static_cast<unsigned>(value);
        return true;
    }
    if (!strcmp(key, "offline-hid-input")) {
        *out = mode;
        return mode != 0;
    }
    if (!strcmp(key, "fydetab-touch-flipy")) {
        if (!hasFlipArg) return false;
        *out = flipArgVal;
        return true;
    }
    assert(false && "unexpected boot-arg key");
    return false;
}

static uint64_t clockNS;
[[maybe_unused]] static uint64_t mach_absolute_time() { return clockNS; }
[[maybe_unused]] static void absolutetime_to_nanoseconds(uint64_t ticks, uint64_t *ns) { *ns = ticks; }
static unsigned observedFlags[32] = {};
[[maybe_unused]] static void IOLog(const char *format, unsigned flags) {
    assert(!strcmp(format, "FydetabHid: gestures=0x%x\n"));
    assert(flags > 0 && flags < 32 && ++observedFlags[flags] == 1);
}
static int failButton = -1;
static std::vector<std::vector<unsigned char>> sentReports;
static int sendBytes(const unsigned char *report, size_t size) {
    assert((size == 3 && report[0] == 4) || size == 4 || size == 6 || size == 62);
    if (size == 6 && report[1] == failButton) {
        failButton = -1;
        return -1;
    }
    sentReports.emplace_back(report, report + size);
    return kIOReturnSuccess;
}
static void native_hid_input_observed(int event, int status) {
    assert(event == 6 && (status == kIOReturnSuccess || status == -1));
}
"""
code += region("constexpr int kPanelWidth", "// Relative Mouse + Wheel")
code += region("#define FINGER_DESC", "}  // namespace")
code += region("enum FydetabHidRole", "class FydetabMacHidInput")
code += ref_container_code
code += "\nstruct Harness {\n"
code += "    FydetabHidRole role = kRolePrimary;\n"
code += region("    uint32_t lastTouchSeq =", "    uint32_t lastKbdSeq =")
code += region("    int prevIds[", "    IOReturn sendBytes(")
code += region("    IOReturn sendPointerReport(", "    IOReturn sendButtonsCombined(")
code += region("    void sendTouchScreen(", "    void handleTouchFrame(")
code += handle_touch_src
code += region("    int mouseRot =", "    int prevIds[")
code += "    void configure() {\n"
code += region("        invertPointerY = pointerFlipYRequested();", "        if (role == kRoleTouchScreen)")
code += "    }\n"
code += region("    void pollUsbInputs()", "        if (role != kRolePrimary) return;")
code += "    }\n"
code += "    void tick() {\n        Harness *self = this;\n"
code += region("        self->pollUsbInputs();", "        timer->setTimeoutMS(8);")
code += "    }\n"
code += "};\n"

code += r"""
static uint16_t u16le(const std::vector<unsigned char> &r, size_t off) {
    return static_cast<uint16_t>(r[off] | (static_cast<uint16_t>(r[off + 1]) << 8));
}

static void publishFrame(unsigned count, const int *ids, const int *xs, const int *ys) {
    native_touch_seq = native_touch_seq + 1;  // odd: writer in progress
    native_touch_count = count;
    for (unsigned i = 0; i < count && i < 12; ++i) {
        native_touch_ids[i] = ids[i];
        native_touch_xs[i] = xs[i];
        native_touch_ys[i] = ys[i];
    }
    native_touch_seq = native_touch_seq + 1;  // even: published
}

int main() {
    // 1. Boot-arg helpers & descriptor sanity.
    for (mode = 0; mode <= 2; ++mode) assert(nativeTouchRequested() == (mode == 2));
    hasFlipArg = false;
    assert(!pointerFlipYRequested());
    hasFlipArg = true;
    flipArgVal = 0;
    assert(!pointerFlipYRequested());
    flipArgVal = 1;
    assert(pointerFlipYRequested());

    assert(kTouchScreenDescriptor[1] == 13 && kTouchScreenDescriptor[3] == 4 && kTouchScreenDescriptor[7] == 3);
    // Verify Report 3 absolute mouse descriptor is present in kMacHidReportDescriptor.
    bool sawReport3AbsMouse = false;
    for (size_t i = 0; i + 6 < sizeof(kMacHidReportDescriptor); ++i) {
        if (kMacHidReportDescriptor[i] == 0x05 && kMacHidReportDescriptor[i + 1] == 0x01 &&
            kMacHidReportDescriptor[i + 2] == 0x09 && kMacHidReportDescriptor[i + 3] == 0x02 &&
            kMacHidReportDescriptor[i + 4] == 0xa1 && kMacHidReportDescriptor[i + 5] == 0x01) {
            sawReport3AbsMouse = true;
        }
    }
    assert(sawReport3AbsMouse);

    // 2. scaleCoord exact bounds & denominator (maxVal - 1).
    assert(scaleCoord(-10, kPanelWidth) == 0);
    assert(scaleCoord(0, kPanelWidth) == 0);
    assert(scaleCoord(1599, kPanelWidth) == 32767);
    assert(scaleCoord(1600, kPanelWidth) == 32767);
    assert(scaleCoord(0, kPanelHeight) == 0);
    assert(scaleCoord(2559, kPanelHeight) == 32767);
    assert(scaleCoord(2560, kPanelHeight) == 32767);
    assert(scaleCoord(800, kPanelWidth) == static_cast<uint16_t>((800ull * 32767ull) / 1599ull));
    assert(scaleCoord(1280, kPanelHeight) == static_cast<uint16_t>((1280ull * 32767ull) / 2559ull));
    assert(scaleCoord(5, 1) == 0 && scaleCoord(5, 0) == 0);

    // 3. mode=1 (kRolePrimary): default invertPointerY==false, 4 physical corners + boot-55 taps + down/drag/up.
    {
        Harness h;
        h.role = kRolePrimary;
        assert(!h.invertPointerY);

        // Odd seqlock must be ignored.
        native_touch_seq = 1;
        h.handleTouchFrame();
        assert(sentReports.empty());
        native_touch_seq = 0;

        struct Corner { int rawX, rawY; uint16_t expX, expY; };
        const Corner corners[4] = {
            {   0,    0,     0,     0},  // Phys-BL (VOP2 top-left)
            {1599,    0, 32767,     0},  // Phys-TL (VOP2 top-right)
            {   0, 2559,     0, 32767},  // Phys-BR (VOP2 bottom-left)
            {1599, 2559, 32767, 32767},  // Phys-TR (VOP2 bottom-right)
        };
        for (const auto &c : corners) {
            sentReports.clear();
            int id = 1, x = c.rawX, y = c.rawY;
            publishFrame(1, &id, &x, &y);
            h.handleTouchFrame();
            // First down emits move (btn=0) + press (btn=1) at exact unflipped coordinates.
            assert(sentReports.size() == 2);
            assert(sentReports[0].size() == 6 && sentReports[0][0] == 3 && sentReports[0][1] == 0);
            assert(u16le(sentReports[0], 2) == c.expX && u16le(sentReports[0], 4) == c.expY);
            assert(sentReports[1].size() == 6 && sentReports[1][0] == 3 && sentReports[1][1] == 1);
            assert(u16le(sentReports[1], 2) == c.expX && u16le(sentReports[1], 4) == c.expY);

            // Lift emits release (btn=0) at last coordinates.
            sentReports.clear();
            publishFrame(0, nullptr, nullptr, nullptr);
            h.handleTouchFrame();
            assert(sentReports.size() == 1 && sentReports[0][0] == 3 && sentReports[0][1] == 0);
            assert(u16le(sentReports[0], 2) == c.expX && u16le(sentReports[0], 4) == c.expY);
        }

        // Logical axes on the keyboard dock. Preserve the mapping through
        // button-up even if the desktop reports a new aspect mid-contact.
        h.folioCW = true;
        assert(fydetabFolioMouseRotation(-1)==0);
        for (const auto &c : corners) {
            sentReports.clear();
            fydetab_hid_screen_aspect(2);
            fydetab_hid_screen_aspect(3);
            int id=1, x=c.rawX, y=c.rawY;
            publishFrame(1,&id,&x,&y);h.handleTouchFrame();
            clockNS += 80000000;
            h.tick();
            fydetab_hid_screen_aspect(1);
            publishFrame(1,&id,&x,&y);h.handleTouchFrame();
            publishFrame(0,nullptr,nullptr,nullptr);h.handleTouchFrame();
            assert(sentReports.size()==4);
            for (auto &r : sentReports)
                assert(u16le(r,2)==c.expY && u16le(r,4)==32767-c.expX);
            assert(fydetabFolioMouseRotation(-1)==90);
            sentReports.clear();
            publishFrame(1,&id,&x,&y);h.handleTouchFrame();
            publishFrame(0,nullptr,nullptr,nullptr);h.handleTouchFrame();
            assert(u16le(sentReports[0],2)==c.expX && u16le(sentReports[0],4)==c.expY);
        }
        fydetab_hid_screen_aspect(2);
        assert(fydetabFolioMouseRotation(-1)==0 && fydetabFolioMouseRotation(90)==90);
        h.folioCW=false;
        // boot-55.log down #2 (832, 592) -> drag to down #3 (679, 2212) -> lift -> idle.
        sentReports.clear();
        int id = 1, x1 = 832, y1 = 592, x2 = 679, y2 = 2212;
        const uint16_t ex1 = scaleCoord(x1, kPanelWidth), ey1 = scaleCoord(y1, kPanelHeight);
        const uint16_t ex2 = scaleCoord(x2, kPanelWidth), ey2 = scaleCoord(y2, kPanelHeight);
        publishFrame(1, &id, &x1, &y1);
        h.handleTouchFrame();
        publishFrame(1, &id, &x2, &y2);
        h.handleTouchFrame();
        publishFrame(0, nullptr, nullptr, nullptr);
        h.handleTouchFrame();
        publishFrame(0, nullptr, nullptr, nullptr);
        h.handleTouchFrame();
        assert(sentReports.size() == 4);
        assert(sentReports[0][1] == 0 && u16le(sentReports[0], 2) == ex1 && u16le(sentReports[0], 4) == ey1);
        assert(sentReports[1][1] == 1 && u16le(sentReports[1], 2) == ex1 && u16le(sentReports[1], 4) == ey1);
        assert(sentReports[2][1] == 1 && u16le(sentReports[2], 2) == ex2 && u16le(sentReports[2], 4) == ey2);
        assert(sentReports[3][1] == 0 && u16le(sentReports[3], 2) == ex2 && u16le(sentReports[3], 4) == ey2);

        // Explicit fydetab-touch-flipy=1 opt-in flips ONLY Y.
        h.invertPointerY = true;
        sentReports.clear();
        publishFrame(1, &id, &x1, &y1);
        h.handleTouchFrame();
        assert(sentReports.size() == 2);
        assert(u16le(sentReports[1], 2) == ex1 && u16le(sentReports[1], 4) == static_cast<uint16_t>(32767u - ey1));
        publishFrame(0, nullptr, nullptr, nullptr);
        h.handleTouchFrame();
    }

    // 4. mode=2 displayUUID / kUSBContainerID byte-for-byte parity with NativeLegacyDisplay::containerID().
    {
        const uint64_t seeds[3] = {0ull, 0xF1DE7AB035882703ull, 0x0123456789abcdefull};
        for (uint64_t s : seeds) {
            char got[37] = {}, ref[37] = {};
            formatDisplayContainerUUID(s, got);
            refNativeLegacyContainerUUID(s, ref);
            assert(strlen(got) == 36);
            assert(got[14] == '5');
            assert(got[19] == '8' || got[19] == '9' || got[19] == 'A' || got[19] == 'B');
            assert(strcmp(got, ref) == 0);
        }
    }

    // 5. mode=2 (kRoleTouchScreen): 2-finger down/lift, 12->10 cap, and full-10-finger simultaneous lift+touchdown.
    {
        Harness h;
        h.role = kRoleTouchScreen;
        sentReports.clear();
        native_touch_hid_reports = 0;

        int ids[12], x[12], y[12];
        for (int i = 0; i < 12; ++i) { ids[i] = i + 1; x[i] = i * 160; y[i] = i * 256; }

        // Idle empty frame sends nothing.
        h.sendTouchScreen(0, ids, x, y);
        assert(sentReports.empty() && native_touch_hid_reports == 0);

        // 2 contacts down (including corner (0,0) and (1599,2559)).
        int cIds[2] = {1, 2}, cX[2] = {0, 1599}, cY[2] = {0, 2559};
        h.sendTouchScreen(2, cIds, cX, cY);
        assert(sentReports.size() == 1 && sentReports[0].size() == 62);
        assert(sentReports[0][0] == 3 && sentReports[0][61] == 2);
        assert(sentReports[0][1] == 0x03 && sentReports[0][2] == 1 && u16le(sentReports[0], 3) == 0 && u16le(sentReports[0], 5) == 0);
        assert(sentReports[0][7] == 0x03 && sentReports[0][8] == 2 && u16le(sentReports[0], 9) == 32767 && u16le(sentReports[0], 11) == 32767);

        // Finger 1 lifts while finger 2 stays down -> single atomic report (1 active + 1 lift).
        sentReports.clear();
        h.sendTouchScreen(1, cIds + 1, cX + 1, cY + 1);
        assert(sentReports.size() == 1 && sentReports[0][61] == 2);
        assert(sentReports[0][1] == 0x03 && sentReports[0][2] == 2);
        assert(sentReports[0][7] == 0x02 && sentReports[0][8] == 1);

        // Finger 2 lifts -> single lift report.
        sentReports.clear();
        h.sendTouchScreen(0, cIds, cX, cY);
        assert(sentReports.size() == 1 && sentReports[0][61] == 1);
        assert(sentReports[0][1] == 0x02 && sentReports[0][2] == 2);

        // 12 contacts passed -> capped to 10 active contacts (IDs 1..10).
        sentReports.clear();
        h.sendTouchScreen(12, ids, x, y);
        assert(sentReports.size() == 1 && sentReports[0][61] == 10);
        assert(sentReports[0][1] == 0x03 && sentReports[0][2] == 1);
        assert(sentReports[0][55] == 0x03 && sentReports[0][56] == 10);

        // Full-10-finger simultaneous swap: fingers 1 and 3 lift AND fingers 11 and 12 touch down in same frame!
        // Must split into 2 reports: lift-first (2 lifts: ID 1 & ID 3 at previous coords), then 10 active contacts.
        sentReports.clear();
        int swapIds[10] = {2, 4, 5, 6, 7, 8, 9, 10, 11, 12};
        int swapX[10]   = {160, 480, 640, 800, 960, 1120, 1280, 1440, 100, 1500};
        int swapY[10]   = {256, 768, 1024, 1280, 1536, 1792, 2048, 2304, 200, 2400};
        h.sendTouchScreen(10, swapIds, swapX, swapY);
        assert(sentReports.size() == 2);
        // Report 0: lifts for IDs 1 and 3
        assert(sentReports[0][0] == 3 && sentReports[0][61] == 2);
        assert(sentReports[0][1] == 0x02 && sentReports[0][2] == 1);
        assert(u16le(sentReports[0], 3) == scaleCoord(x[0], kPanelWidth) && u16le(sentReports[0], 5) == scaleCoord(y[0], kPanelHeight));
        assert(sentReports[0][7] == 0x02 && sentReports[0][8] == 3);
        assert(u16le(sentReports[0], 9) == scaleCoord(x[2], kPanelWidth) && u16le(sentReports[0], 11) == scaleCoord(y[2], kPanelHeight));
        // Report 1: all 10 new active contacts
        assert(sentReports[1][0] == 3 && sentReports[1][61] == 10);
        for (unsigned i = 0; i < 10; ++i) {
            assert(sentReports[1][1 + i * 6] == 0x03);
            assert(sentReports[1][2 + i * 6] == static_cast<unsigned char>(swapIds[i]));
            assert(u16le(sentReports[1], 3 + i * 6) == scaleCoord(swapX[i], kPanelWidth));
            assert(u16le(sentReports[1], 5 + i * 6) == scaleCoord(swapY[i], kPanelHeight));
        }

        // All 10 lift -> exactly swapIds[0..9] lifted (IDs 1 and 3 must NOT reappear).
        sentReports.clear();
        h.sendTouchScreen(0, swapIds, swapX, swapY);
        assert(sentReports.size() == 1 && sentReports[0][61] == 10);
        for (unsigned i = 0; i < 10; ++i) {
            assert(sentReports[0][1 + i * 6] == 0x02);
            assert(sentReports[0][2 + i * 6] == static_cast<unsigned char>(swapIds[i]));
        }
    }

    // 6. Exercise the folio ring and real startup policy before and after the Aqua report.
    {
        Harness h;
        h.role = kRoleMouse;
        hasFlipArg = false;
        auto motion = [&](int dx, int dy) {
            assert(fydetabusb::mouseRingPush(native_usb_mouse_ring, &native_usb_mouse_head,
                                             &native_usb_mouse_tail, 1, 7, -4, -1, true));
            sentReports.clear();
            h.pollUsbInputs();
            assert(sentReports.size() == 1 && sentReports[0].size() == 4);
            const auto &r = sentReports[0];
            assert(r[0] == 1 && int8_t(r[1]) == dx && int8_t(r[2]) == dy && int8_t(r[3]) == -1);
        };
        gFydetabScreenAspect = 0;
        h.configure();
        motion(4, 7);    // Original portrait entry.
        cwArg = 1;
        h.configure();
        motion(7, -4);   // Login window, before Aqua starts.
        fydetab_hid_screen_aspect(1);
        motion(4, 7);
        fydetab_hid_screen_aspect(2);
        motion(7, -4);
        mouseArg = 270;
        h.configure();
        motion(-4, -7);
        mouseArg = -1;
    }

    // 7. A native gesture keeps its axes while any ID survives. Lifts always
    // carry the last logical coordinates, even when the next gesture starts.
    {
        Harness h;
        h.role = kRoleTouchScreen;
        cwArg = 1;
        gFydetabScreenAspect = 0;
        h.configure();
        int ids[] = {0, 1, 2, 3, 4};
        int xs[] = {1599, 1599, 0, 0, 832};
        int ys[] = {0, 2559, 0, 2559, 592};
        auto frame = [&](unsigned first, unsigned count, unsigned expected) {
            sentReports.clear();
            publishFrame(count, ids + first, xs + first, ys + first);
            h.handleTouchFrame();
            assert(sentReports.size() == 1 && sentReports[0].size() == 62);
            assert(sentReports[0][0] == 3 && sentReports[0][61] == expected);
        };
        auto check = [&](unsigned slot, int id, unsigned flags, unsigned x, unsigned y) {
            const auto &r = sentReports[0];
            unsigned off = 1 + slot * 6;
            assert(r[off] == flags && r[off + 1] == id);
            assert(u16le(r, off + 2) == x && u16le(r, off + 4) == y);
        };
        frame(0, 4, 4);
        check(0, 0, 3, 0, 0);
        check(1, 1, 3, 32767, 0);
        check(2, 2, 3, 0, 32767);
        check(3, 3, 3, 32767, 32767);
        fydetab_hid_screen_aspect(1);
        frame(3, 2, 5);
        check(0, 3, 3, 32767, 32767);
        check(1, 4, 3, scaleCoord(592, 2560), 32767 - scaleCoord(832, 1600));
        check(2, 0, 2, 0, 0);
        frame(0, 1, 3);  // Both old fingers lifted, a new portrait contact arrives.
        check(0, 0, 3, 32767, 0);
        check(1, 3, 2, 32767, 32767);
        check(2, 4, 2, scaleCoord(592, 2560), 32767 - scaleCoord(832, 1600));
        fydetab_hid_screen_aspect(2);
        frame(0, 1, 1);
        check(0, 0, 3, 32767, 0);
        frame(0, 0, 1);
        check(0, 0, 2, 32767, 0);
        frame(0, 1, 1);
        check(0, 0, 3, 0, 0);
    }
    // 8. Entry 4 still uses the absolute mouse at login. A second contact
    // within the decision window must not press a control under the first.
    {
        Harness h;
        cwArg = 1;
        mode = 1;
        gFydetabScreenAspect = 0;
        h.configure();
        int ids[] = {0, 2, 5};
        int xs[] = {1200, 1100, 600};
        int ys[] = {1500, 1700, 700};
        auto frame = [&](unsigned n, unsigned ms=8) {
            clockNS += ms * 1000000ull;
            sentReports.clear();
            publishFrame(n, ids, xs, ys);
            h.handleTouchFrame();
            h.handleTouchFrame(); // duplicate seqlock must not duplicate actions
        };
        auto check = [&](unsigned i, unsigned button, int x, int y) {
            assert(i < sentReports.size());
            const auto &r = sentReports[i];
            assert(r.size() == 6 && r[0] == 3 && r[1] == button);
            assert(u16le(r,2) == scaleCoord(y,2560) && u16le(r,4) == 32767 - scaleCoord(x,1600));
        };
        auto wheel = [&](int up, int right) {
            assert(sentReports.size() == 1 && sentReports[0].size() == 3);
            const auto &r = sentReports[0];
            assert(r[0] == 4 && int8_t(r[1]) == up && int8_t(r[2]) == right);
        };
        // boot-84 down #6 started with two contacts. Place the pointer
        // over the window under their midpoint without clicking.
        frame(2);
        assert(sentReports.size() == 1);
        check(0,0,1150,1600);
        frame(1);
        assert(sentReports.empty());
        frame(0);
        assert(sentReports.size() == 2);
        check(0,2,1150,1600);
        check(1,0,1150,1600);
        frame(0);
        assert(sentReports.empty());

        // A quick single tap produces a down/up pair, never a stale timeout.
        frame(1);
        assert(sentReports.size() == 1);
        check(0,0,1200,1500);
        frame(0,20);
        assert(sentReports.size() == 2);
        check(0,1,1200,1500);
        check(1,0,1200,1500);
        clockNS += 80000000;
        h.tick();
        assert(sentReports.size() == 2);

        // Clocked hold and immediate drag. A late second finger releases the
        // drag at its last position and cannot synthesize a secondary click.
        frame(1);
        clockNS += 32000000;
        h.tick();
        assert(sentReports.size() == 1);
        clockNS += 24000000;
        h.tick();
        assert(sentReports.size() == 2);
        check(1,1,1200,1500);
        frame(2);
        assert(sentReports.size() == 2);
        check(0,0,1200,1500);
        check(1,0,1150,1600);
        frame(0);
        assert(sentReports.empty());
        frame(1);
        xs[0] += 14;
        frame(1);
        assert(sentReports.size() == 2);
        check(0,1,1200,1500);
        check(1,1,1214,1500);
        frame(0);
        check(0,0,1214,1500);
        xs[0] -= 14;

        // Slightly staggered placement, jitter, accumulated motion, reversal,
        // orientation pinning, and a surviving finger after a scroll.
        frame(1);
        frame(2,24);
        assert(sentReports.size() == 1);
        check(0,0,1150,1600);
        fydetab_hid_screen_aspect(1);
        for (int i=1; i<=4; ++i) {
            xs[0] += 10; xs[1] += 10;
            frame(2);
            if (i==4) wheel(1,0); else assert(sentReports.empty());
        }
        ys[0] += 120; ys[1] += 120;
        frame(2);
        assert(sentReports.empty()); // vertical axis stays locked
        xs[0] -= 80; xs[1] -= 80;
        frame(2);
        wheel(-2,0);
        frame(1);
        frame(1,80);
        assert(sentReports.empty());
        frame(0);
        assert(sentReports.empty());
        frame(2);
        ys[0] += 40; ys[1] += 40;
        frame(2);
        wheel(-1,0); // portrait fallback
        frame(0);
        fydetab_hid_screen_aspect(2);

        // Horizontal pan, reorder, coalesced large jump (bounded once).
        frame(2);
        for (auto *a : {ids, xs, ys}) { int v=a[1]; a[1]=a[0]; a[0]=v; }
        ys[0] -= 40; ys[1] -= 40;
        frame(2);
        wheel(0,-1);
        ys[0] += 600; ys[1] += 600;
        frame(2);
        wheel(0,5);
        frame(2);
        assert(sentReports.empty());
        frame(0);
        assert(sentReports.empty());

        // Returning through the scroll origin must not unlock the axis.
        frame(2);
        xs[0] += 40; xs[1] += 40;
        frame(2);
        wheel(1,0);
        xs[0] -= 40; xs[1] -= 40;
        frame(2);
        wheel(-1,0);
        ys[0] -= 40; ys[1] -= 40;
        frame(2);
        assert(sentReports.empty());
        frame(0);
        assert(sentReports.empty());

        // Opposite motion, long press, third finger, and contact replacement
        // must not trigger a click or scroll, even if one finger lingers.
        for (unsigned i=0; i<5; ++i) {
            frame(2);
            if (i==0) { xs[0] -= 170; xs[1] += 60; frame(2); }
            if (i==1) frame(2,300);
            if (i==2) frame(3);
            if (i==3) { ids[1] = 4; frame(2); }
            if (i==4) { ys[0] -= 100; frame(1); }
            assert(sentReports.empty());
            frame(1);
            assert(sentReports.empty());
            frame(0);
            assert(sentReports.empty());
        }
        // A bad frame terminates a drag, without clamped coordinates or
        // arithmetic on incoming values that are outside Himax bounds.
        frame(1);
        clockNS += 64000000;
        h.tick();
        failButton = 0;
        int oldX = xs[0];
        xs[0] = INT32_MIN;
        frame(2);
        assert(sentReports.empty() && failButton == -1);
        h.tick();
        assert(sentReports.size() == 1);
        check(0,0,oldX,ys[0]);
        xs[0] = oldX;
        frame(1);
        frame(0);
        assert(sentReports.empty());

        // A tail that changes identity is not a secondary click.
        frame(2);
        frame(1);
        ids[0] = 8;
        frame(1);
        frame(0);
        assert(sentReports.empty());

        // If IOHID rejects the release of a secondary click, the 8 ms
        // workloop retries button-up without pressing a second time.
        frame(2);
        failButton = 0;
        frame(0);
        assert(sentReports.size() == 1 && sentReports[0][1] == 2 && failButton == -1);
        h.tick();
        h.tick();
        assert(sentReports.size() == 2 && sentReports[1][1] == 0);
        assert(observedFlags[31] == 1); // pair, wheel, pan, secondary, IOHID error
        // Report 4 lives inside the mouse collection, leaving the original
        // keyboard, absolute report and folio layout intact.
        constexpr uint8_t scroll[] = {
            0x85,4, 0x09,0x38, 0x15,0x81, 0x25,0x7f, 0x35,0, 0x45,0,
            0x75,8, 0x95,1, 0x81,6, 0x05,0x0c, 0x0a,0x38,0x02, 0x81,6, 0xc0,0xc0
        };
        assert(!memcmp(kMacHidReportDescriptor + sizeof(kMacHidReportDescriptor) - sizeof(scroll),
                       scroll, sizeof(scroll)));
    }
    return 0;
}
"""

with tempfile.TemporaryDirectory(prefix="fydetab-touch-") as d:
    exe = Path(d) / "test"
    subprocess.run(
        [
            "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            # Mouse ring imports are weak in XNU, always linked in this harness.
            "-Wno-pointer-bool-conversion", "-I", str(repo / "package/FydetabUsb"),
            "-x", "c++", "-", "-o", str(exe),
        ],
        input=code,
        text=True,
        check=True,
    )
    subprocess.run([str(exe)], check=True)
print("PASS ASan/UBSan touch HID: mode=1 (CW90 contact pin/portrait fallback/unflipped 4-corner/boot-55/drag/flipy=1), two-finger scroll/pan/secondary/tail/retry, folio ring/overrides, mode=2 (CW90 gestures/displayUUID parity/10-finger swap lifts/cap)")
