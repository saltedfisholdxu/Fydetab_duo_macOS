// SPDX-License-Identifier: BSD-2-Clause-Patent
// macOS 27.3 (26C5035r) HID input driver for Fyde Innovations Fydetab Duo (RK3588S):
//   - Primary IOHIDDevice (FydetabMacHidInput):
//       Report 1: Boot Keyboard (8 B)  <- FydetabUsb magnetic folio keyboard (native_usb_kbd)
//       Report 2: Consumer Control     <- FydetabPower SARADC Vol+/Vol- + FydetabUsb folio keys
//       Report 3: Absolute Pointer     <- FydetabPower Himax HX83121A 1600x2560 touch (0..32767)
//       Report 4: Wheel + AC Pan       <- two-finger gestures on the matching pointer
//   - Secondary Relative Mouse IOHIDDevice (FydetabUsbMouseHid):
//       Report 1: Relative Mouse+Wheel <- FydetabUsb folio touchpad ring (native_usb_mouse_ring)
//   - Optional Native Touch Screen IOHIDDevice (offline-hid-input=2):
//       Report 3: 10-finger Digitizer  <- Himax HX83121A multi-touch contacts
#include "OriginalHidDeviceMacABI.h"
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <kern/clock.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include <string.h>

#include "MouseReport.h"

extern "C" void native_hid_input_observed(unsigned, int);
extern "C" void fydetab_kbd_ctrl_hid(void) __attribute__((weak_import));
extern "C" void fydetab_kbd_shift_hid(void) __attribute__((weak_import));
extern "C" void native_touch_set_sink(void (*)(void *), void *) __attribute__((weak_import));
extern "C" void native_buttons_set_sink(void (*)(void *, uint32_t), void *) __attribute__((weak_import));
extern "C" void fydetab_vop_console_toggle(void) __attribute__((weak_import));

extern "C" {
extern volatile uint32_t native_touch_seq, native_touch_count, native_touch_hid_reports;
extern volatile int native_touch_xs[12], native_touch_ys[12], native_touch_ids[12];

extern volatile uint32_t native_usb_kbd_seq __attribute__((weak_import));
extern volatile uint8_t native_usb_kbd[8] __attribute__((weak_import));
extern volatile uint32_t native_usb_kbd_head __attribute__((weak_import));
extern volatile uint32_t native_usb_kbd_tail __attribute__((weak_import));
extern volatile uint8_t native_usb_kbd_ring[fydetabusb::kKbdRingCap][8] __attribute__((weak_import));
extern volatile uint32_t native_usb_consumer_seq __attribute__((weak_import));
extern volatile uint8_t native_usb_consumer_bits __attribute__((weak_import));
extern volatile uint32_t native_usb_mouse_head __attribute__((weak_import));
extern volatile uint32_t native_usb_mouse_tail __attribute__((weak_import));
extern volatile uint32_t native_usb_mouse_ring[fydetabusb::kMouseRingCap] __attribute__((weak_import));
}

namespace {

constexpr int kPanelWidth = 1600;
constexpr int kPanelHeight = 2560;
constexpr unsigned kTouchFingers = 10;

// Primary combined descriptor: Boot Keyboard (ID 1) + Consumer Control (ID 2) + Absolute Mouse/Pointer (ID 3).
static const unsigned char kMacHidReportDescriptor[] = {
    // Report 1: Keyboard
    0x05, 0x01,       // Usage Page (Generic Desktop)
    0x09, 0x06,       // Usage (Keyboard)
    0xa1, 0x01,       // Collection (Application)
    0x85, 0x01,       //   Report ID (1)
    0x05, 0x07,       //   Usage Page (Keyboard/Keypad)
    0x19, 0xe0,       //   Usage Minimum (Left Control)
    0x29, 0xe7,       //   Usage Maximum (Right GUI)
    0x15, 0x00,       //   Logical Minimum (0)
    0x25, 0x01,       //   Logical Maximum (1)
    0x75, 0x01,       //   Report Size (1)
    0x95, 0x08,       //   Report Count (8)
    0x81, 0x02,       //   Input (Data, Var, Abs)
    0x75, 0x08,       //   Report Size (8)
    0x95, 0x01,       //   Report Count (1)
    0x81, 0x03,       //   Input (Const, Var, Abs)
    0x19, 0x00,       //   Usage Minimum (0)
    0x29, 0x65,       //   Usage Maximum (101)
    0x15, 0x00,       //   Logical Minimum (0)
    0x25, 0x65,       //   Logical Maximum (101)
    0x75, 0x08,       //   Report Size (8)
    0x95, 0x06,       //   Report Count (6)
    0x81, 0x00,       //   Input (Data, Array)
    0xc0,             // End Collection

    // Report 2: Consumer Control (Menu/Home, Power, Volume Up, Volume Down)
    0x05, 0x0c,       // Usage Page (Consumer)
    0x09, 0x01,       // Usage (Consumer Control)
    0xa1, 0x01,       // Collection (Application)
    0x85, 0x02,       //   Report ID (2)
    0x09, 0x40,       //   Usage (Menu)
    0x09, 0x30,       //   Usage (Power)
    0x09, 0xe9,       //   Usage (Volume Increment)
    0x09, 0xea,       //   Usage (Volume Decrement)
    0x15, 0x00,       //   Logical Minimum (0)
    0x25, 0x01,       //   Logical Maximum (1)
    0x75, 0x01,       //   Report Size (1)
    0x95, 0x04,       //   Report Count (4)
    0x81, 0x02,       //   Input (Data, Var, Abs)
    0x75, 0x04,       //   Report Size (4)
    0x95, 0x01,       //   Report Count (1)
    0x81, 0x03,       //   Input (Const, Var, Abs)
    0xc0,             // End Collection

    // Report 3: Absolute Mouse / Pointer (touchscreen)
    0x05, 0x01,       // Usage Page (Generic Desktop)
    0x09, 0x02,       // Usage (Mouse)
    0xa1, 0x01,       // Collection (Application)
    0x09, 0x01,       //   Usage (Pointer)
    0xa1, 0x00,       //   Collection (Physical)
    0x85, 0x03,       //     Report ID (3)
    0x05, 0x09,       //     Usage Page (Button)
    0x19, 0x01,       //     Usage Minimum (Button 1)
    0x29, 0x03,       //     Usage Maximum (Button 3)
    0x15, 0x00,       //     Logical Minimum (0)
    0x25, 0x01,       //     Logical Maximum (1)
    0x75, 0x01,       //     Report Size (1)
    0x95, 0x03,       //     Report Count (3)
    0x81, 0x02,       //     Input (Data, Var, Abs)
    0x75, 0x05,       //     Report Size (5)
    0x95, 0x01,       //     Report Count (1)
    0x81, 0x03,       //     Input (Const, Var, Abs)
    0x05, 0x01,       //     Usage Page (Generic Desktop)
    0x09, 0x30,       //     Usage (X)
    0x09, 0x31,       //     Usage (Y)
    0x15, 0x00,       //     Logical Minimum (0)
    0x26, 0xff, 0x7f, //     Logical Maximum (32767)
    0x35, 0x00,       //     Physical Minimum (0)
    0x46, 0xff, 0x7f, //     Physical Maximum (32767)
    0x75, 0x10,       //     Report Size (16)
    0x95, 0x02,       //     Report Count (2)
    0x81, 0x02,       //     Input (Data, Var, Abs)
    // Relative scroll axes on a separate report. Report 3 stays six bytes.
    0x85, 0x04,       //     Report ID (4)
    0x09, 0x38,       //     Usage (Wheel)
    0x15, 0x81,       //     Logical Minimum (-127)
    0x25, 0x7f,       //     Logical Maximum (127)
    0x35, 0x00,       //     Clear inherited physical range of absolute axes
    0x45, 0x00,
    0x75, 0x08,       //     Report Size (8)
    0x95, 0x01,       //     Report Count (1)
    0x81, 0x06,       //     Input (Data, Var, Rel)
    0x05, 0x0c,       //     Usage Page (Consumer)
    0x0a, 0x38, 0x02, //     Usage (AC Pan)
    0x81, 0x06,       //     Input (Data, Var, Rel)
    0xc0,             //   End Collection (Physical)
    0xc0,             // End Collection (Application)
};

// Relative Mouse + Wheel descriptor for Fydetab Duo magnetic folio touchpad.
static const unsigned char kRelMouseDescriptor[] = {
    0x05, 0x01,       // Usage Page (Generic Desktop)
    0x09, 0x02,       // Usage (Mouse)
    0xa1, 0x01,       // Collection (Application)
    0x09, 0x01,       //   Usage (Pointer)
    0xa1, 0x00,       //   Collection (Physical)
    0x05, 0x09,       //     Usage Page (Button)
    0x19, 0x01,       //     Usage Minimum (Button 1)
    0x29, 0x03,       //     Usage Maximum (Button 3)
    0x15, 0x00,       //     Logical Minimum (0)
    0x25, 0x01,       //     Logical Maximum (1)
    0x75, 0x01,       //     Report Size (1)
    0x95, 0x03,       //     Report Count (3)
    0x81, 0x02,       //     Input (Data, Var, Abs)
    0x75, 0x05,       //     Report Size (5)
    0x95, 0x01,       //     Report Count (1)
    0x81, 0x03,       //     Input (Const, Var, Abs)
    0x05, 0x01,       //     Usage Page (Generic Desktop)
    0x09, 0x30,       //     Usage (X)
    0x09, 0x31,       //     Usage (Y)
    0x09, 0x38,       //     Usage (Wheel)
    0x15, 0x81,       //     Logical Minimum (-127)
    0x25, 0x7f,       //     Logical Maximum (127)
    0x75, 0x08,       //     Report Size (8)
    0x95, 0x03,       //     Report Count (3)
    0x81, 0x06,       //     Input (Data, Var, Rel)
    0xc0,             //   End Collection
    0xc0,             // End Collection
};

#define FINGER_DESC \
    0x09, 0x22, 0xa1, 0x02, 0x09, 0x42, 0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x01, 0x81, 0x02, 0x09, 0x47, 0x81, 0x02, \
    0x75, 0x06, 0x95, 0x01, 0x81, 0x03, 0x09, 0x51, 0x75, 0x08, 0x95, 0x01, 0x15, 0x00, 0x26, 0xff, 0x00, 0x81, 0x02, \
    0x05, 0x01, 0x09, 0x30, 0x15, 0x00, 0x26, 0xff, 0x7f, 0x75, 0x10, 0x95, 0x01, 0x81, 0x02, 0x09, 0x31, 0x81, 0x02, \
    0x05, 0x0d, 0xc0,
static const unsigned char kTouchScreenDescriptor[] = {
    0x05, 0x0d, 0x09, 0x04, 0xa1, 0x01, 0x85, 0x03,
    FINGER_DESC FINGER_DESC FINGER_DESC FINGER_DESC FINGER_DESC
    FINGER_DESC FINGER_DESC FINGER_DESC FINGER_DESC FINGER_DESC
    0x09, 0x54, 0x75, 0x08, 0x95, 0x01, 0x15, 0x00, 0x26, 0xff, 0x00, 0x81, 0x02, 0xc0
};

unsigned nativeInputMode(void) {
    unsigned input = 0;
    return PE_parse_boot_argn("offline-hid-input", &input, sizeof(input)) ? input : 0;
}

bool nativeTouchRequested(void) {
    return nativeInputMode() >= 2;
}

bool pointerFlipYRequested(void) {
    unsigned flipY = 0;
    return PE_parse_boot_argn("fydetab-touch-flipy", &flipY, sizeof(flipY)) ? (flipY != 0) : false;
}

uint16_t scaleCoord(int value, int maxVal) {
    if (maxVal <= 1 || value <= 0) return 0;
    const int limit = maxVal - 1;
    if (value >= limit) return 32767;
    return static_cast<uint16_t>((static_cast<uint64_t>(value) * 32767ull) / static_cast<uint64_t>(limit));
}

// Inverse of the CW90 scanout transform, in the shared 15-bit HID range.
void mapPanelPoint(int rawX, int rawY, bool cw, uint16_t &x, uint16_t &y) {
    const uint16_t px = scaleCoord(rawX, kPanelWidth);
    const uint16_t py = scaleCoord(rawY, kPanelHeight);
    x = cw ? py : px;
    y = cw ? static_cast<uint16_t>(32767u - px) : py;
}

// Deterministic RFC 4122 v5 UUID matching NativeLegacyDisplay::containerID() (FNV-1a of
// /chosen/unique-chip-id + "builtin-display-container") so WindowServer's
// WSHIDDisplayEventListener binds kRoleTouchScreen to the framebuffer's IOMFBUUID.
void formatDisplayContainerUUID(uint64_t seed, char out[37]) {
    static const char label[] = "builtin-display-container";
    uint8_t u[16];
    uint64_t h = 0xcbf29ce484222325ull;
    for (unsigned i = 0; i < 8; ++i) h = (h ^ ((seed >> (8 * i)) & 0xffu)) * 0x100000001b3ull;
    for (unsigned half = 0; half < 2; ++half) {
        for (const char *c = label; *c; ++c) h = (h ^ static_cast<uint8_t>(*c)) * 0x100000001b3ull;
        h = (h ^ half) * 0x100000001b3ull;
        for (unsigned i = 0; i < 8; ++i) u[half * 8 + i] = static_cast<uint8_t>(h >> (8 * i));
    }
    u[6] = static_cast<uint8_t>((u[6] & 0x0fu) | 0x50u);
    u[8] = static_cast<uint8_t>((u[8] & 0x3fu) | 0x80u);
    snprintf(out, 37, "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X",
             u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7],
             u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15]);
}

}  // namespace

enum FydetabHidRole : uint8_t {
    kRolePrimary = 0,
    kRoleMouse = 1,
    kRoleTouchScreen = 2,
};

// A requested CW90 display may remain portrait on this OS. Once Aqua
// reports the real aspect, follow it without altering a gesture in flight.
// The unrotated menu and explicit mouse overrides ignore this signal.
static unsigned gFydetabScreenAspect;
extern "C" void fydetab_hid_screen_aspect(unsigned aspect) {
    if (aspect == 1 || aspect == 2) __atomic_store_n(&gFydetabScreenAspect, aspect, __ATOMIC_RELAXED);
}

static inline bool fydetabFolioLandscape() {
    return __atomic_load_n(&gFydetabScreenAspect, __ATOMIC_RELAXED) != 1;
}

static inline int fydetabFolioMouseRotation(int fixed) {
    return fixed < 0 ? (fydetabFolioLandscape() ? 0 : 90) : fixed;
}

class FydetabMacHidInput : public IOHIDDevice {
    OSDeclareDefaultStructors(FydetabMacHidInput)

    IOWorkLoop *inputLoop = nullptr;
    IOTimerEventSource *pollTimer = nullptr;
    FydetabHidRole role = kRolePrimary;

    uint32_t lastTouchSeq = 0;
    bool wasDown = false;
    bool invertPointerY = false;
    bool folioCW = false;
    bool contactCW = false;
    uint16_t lastX = 0, lastY = 0;

    // Only the folio desktop's emulated pointer uses these states. The touch
    // sink and the existing 8 ms timer both run under the same workloop gate.
    enum class Phase { Idle, Pending, Drag, Pair, Tail, Ignore };
    Phase phase = Phase::Idle;
    struct Finger {
        int id, x, y;
        bool moved(int px, int py, int slop) const {
            return px < x - slop || px > x + slop || py < y - slop || py > y + slop;
        }
    };
    Finger first = {}, second = {};
    uint64_t began = 0;
    bool canTap = false;
    enum class Axis { Undecided, Vertical, Horizontal };
    Axis scrollAxis = Axis::Undecided;
    int scrollOffset = 0;
    unsigned releaseRetries = 0;
    unsigned gestureFlags = 0;

    uint32_t lastKbdSeq = 0;
    uint32_t lastConsSeq = 0;
    uint32_t saradcBits = 0;
    uint32_t folioBits = 0;
    bool volumeChordDown = false;
    bool kbdConsoleKeyHeld = false;
    int mouseRot = 90;

    int prevIds[kTouchFingers] = {-1, -1, -1, -1, -1, -1, -1, -1, -1, -1};
    uint16_t prevX[kTouchFingers] = {}, prevY[kTouchFingers] = {};

    IOReturn sendBytes(const unsigned char *bytes, size_t len) {
        IOBufferMemoryDescriptor *buffer = IOBufferMemoryDescriptor::withBytes(bytes, len, kIODirectionNone);
        const IOReturn rc = buffer ? handleReport(buffer, kIOHIDReportTypeInput, 0) : kIOReturnNoMemory;
        OSSafeReleaseNULL(buffer);
        return rc;
    }

    IOReturn sendPointerReport(uint8_t buttons, uint16_t x, uint16_t y) {
        const uint16_t cx = x > 32767u ? 32767u : x;
        const uint16_t cy = y > 32767u ? 32767u : y;
        const uint16_t oy = invertPointerY ? static_cast<uint16_t>(32767u - cy) : cy;
        const unsigned char report[6] = {
            3, buttons,
            static_cast<unsigned char>(cx & 0xffu), static_cast<unsigned char>((cx >> 8) & 0xffu),
            static_cast<unsigned char>(oy & 0xffu), static_cast<unsigned char>((oy >> 8) & 0xffu),
        };
        return sendBytes(report, sizeof(report));
    }

    IOReturn sendButtonsCombined() {
        const uint8_t bits = static_cast<uint8_t>((saradcBits | folioBits) & 0x0fu);
        const unsigned char report[2] = {2, bits};
        const IOReturn rc = sendBytes(report, sizeof(report));
        native_hid_input_observed(4, rc);
        return rc;
    }

    void sendTouchScreen(unsigned count, const int *ids, const int *xs, const int *ys) {
        const unsigned activeCount = count > kTouchFingers ? kTouchFingers : count;
        bool continuing = false;
        int liftIds[kTouchFingers];
        uint16_t liftX[kTouchFingers] = {}, liftY[kTouchFingers] = {};
        unsigned liftCount = 0;
        for (unsigned p = 0; p < kTouchFingers; ++p) {
            if (prevIds[p] < 0) continue;
            bool stillDown = false;
            for (unsigned i = 0; i < activeCount; ++i) {
                if (ids[i] == prevIds[p]) { stillDown = true; break; }
            }
            if (stillDown) {
                continuing = true;
            } else {
                liftIds[liftCount] = prevIds[p];
                liftX[liftCount] = prevX[p];
                liftY[liftCount] = prevY[p];
                ++liftCount;
            }
        }
        // All fingers in one gesture share axes, including fingers added
        // after an aspect change. Lifts above retain their original positions.
        if (activeCount && !continuing) contactCW = folioCW && fydetabFolioLandscape();
        for (unsigned p = 0; p < kTouchFingers; ++p) {
            if (p < activeCount) {
                prevIds[p] = ids[p];
                mapPanelPoint(xs[p], ys[p], contactCW, prevX[p], prevY[p]);
            } else {
                prevIds[p] = -1;
            }
        }
        if (!activeCount && !liftCount) return;

        auto packContact = [](unsigned char *report, unsigned slot, uint8_t flags, int id, uint16_t sx, uint16_t sy) {
            const unsigned off = 1 + slot * 6;
            report[off + 0] = flags;
            report[off + 1] = static_cast<unsigned char>(id & 0xff);
            report[off + 2] = static_cast<unsigned char>(sx & 0xffu);
            report[off + 3] = static_cast<unsigned char>((sx >> 8) & 0xffu);
            report[off + 4] = static_cast<unsigned char>(sy & 0xffu);
            report[off + 5] = static_cast<unsigned char>((sy >> 8) & 0xffu);
        };
        auto emitReport = [&](const unsigned char *report, size_t len) {
            const IOReturn rc = sendBytes(report, len);
            native_hid_input_observed(6, rc);
            native_touch_hid_reports = native_touch_hid_reports + 1;
        };

        unsigned char report[1 + kTouchFingers * 6 + 1];
        if (activeCount + liftCount <= kTouchFingers) {
            memset(report, 0, sizeof(report));
            report[0] = 3;
            unsigned slot = 0;
            for (unsigned i = 0; i < activeCount; ++i) {
                packContact(report, slot++, 0x03, ids[i], prevX[i], prevY[i]);  // Tip Switch + Confidence
            }
            for (unsigned k = 0; k < liftCount; ++k) {
                packContact(report, slot++, 0x02, liftIds[k], liftX[k], liftY[k]);  // Confidence=1, Tip=0 (lift)
            }
            report[1 + kTouchFingers * 6] = static_cast<unsigned char>(slot);
            emitReport(report, sizeof(report));
        } else {
            // Full-10-finger simultaneous lift + touchdown exceeds one 10-slot report:
            // emit all lifts first so no disappeared contact can stick down, then emit active contacts.
            memset(report, 0, sizeof(report));
            report[0] = 3;
            for (unsigned k = 0; k < liftCount; ++k) {
                packContact(report, k, 0x02, liftIds[k], liftX[k], liftY[k]);
            }
            report[1 + kTouchFingers * 6] = static_cast<unsigned char>(liftCount);
            emitReport(report, sizeof(report));

            memset(report, 0, sizeof(report));
            report[0] = 3;
            for (unsigned i = 0; i < activeCount; ++i) {
                packContact(report, i, 0x03, ids[i], prevX[i], prevY[i]);
            }
            report[1 + kTouchFingers * 6] = static_cast<unsigned char>(activeCount);
            emitReport(report, sizeof(report));
        }
    }

    // One cumulative edge per capability per boot, never contact data.
    void markGesture(unsigned flag) {
        if (gestureFlags & flag) return;
        gestureFlags |= flag;
        IOLog("FydetabHid: gestures=0x%x\n", gestureFlags);
    }

    bool pointerResult(IOReturn rc) {
        native_hid_input_observed(6, rc);
        native_touch_hid_reports = native_touch_hid_reports + 1;
        if (rc != kIOReturnSuccess) markGesture(16u);
        return rc == kIOReturnSuccess;
    }

    bool point(uint8_t buttons) {
        return pointerResult(sendPointerReport(buttons, lastX, lastY));
    }

    bool releasePointer() {
        if (point(0)) return true;
        releaseRetries = 3;
        phase = Phase::Ignore;
        return false;
    }

    uint64_t elapsedMS() const {
        uint64_t ns = 0;
        absolutetime_to_nanoseconds(mach_absolute_time() - began, &ns);
        return ns / 1000000;
    }

    void pollPointer() {
        if (releaseRetries) {
            --releaseRetries;
            if (point(0)) releaseRetries = 0;
        } else if (phase == Phase::Pending && elapsedMS() >= 48) {
            phase = point(1) ? Phase::Drag : Phase::Ignore;
        }
    }

    // Both fingers must cross a step in the same direction. Keep the
    // sub-step remainder and drop excessive motion after a delayed IRQ.
    static int commonMotion(int a, int b) {
        if (a > 0 && b > 0) return a < b ? a : b;
        if (a < 0 && b < 0) return a > b ? a : b;
        return 0;
    }

    void scrollPair(int dx0, int dy0, int dx1, int dy1) {
        constexpr int step = 40; // native panel pixels
        if (contactCW) {
            const int x0 = dx0, x1 = dx1;
            dx0 = dy0; dx1 = dy1;
            dy0 = -x0; dy1 = -x1;
        }
        if (scrollAxis == Axis::Undecided) {
            const int x = commonMotion(dx0, dx1);
            const int y = commonMotion(dy0, dy1);
            const int ax = x < 0 ? -x : x, ay = y < 0 ? -y : y;
            if (ax < step && ay < step) return;
            scrollAxis = ax > ay ? Axis::Horizontal : Axis::Vertical;
        }
        const bool horizontal = scrollAxis == Axis::Horizontal;
        int ticks = commonMotion((horizontal ? dx0 : dy0) - scrollOffset,
                                 (horizontal ? dx1 : dy1) - scrollOffset) / step;
        if (!ticks) return;
        scrollOffset += ticks * step;
        if (ticks < -5) ticks = -5;
        if (ticks > 5) ticks = 5;
        const int wheel = horizontal ? 0 : (invertPointerY ? ticks : -ticks);
        const unsigned char report[3] = {4, static_cast<uint8_t>(wheel),
                                         static_cast<uint8_t>(horizontal ? ticks : 0)};
        if (pointerResult(sendBytes(report, sizeof(report)))) markGesture(horizontal ? 4u : 2u);
    }

    void handleFolioPointer(unsigned count, const int *ids, const int *xs, const int *ys) {
        if (!count) {
            // Complete a fast single tap synchronously. A lingering finger
            // after a two-finger action must never start a new left click.
            if (phase == Phase::Pending && point(1)) phase = Phase::Drag;
            if (phase == Phase::Drag) releasePointer();
            if ((phase == Phase::Pair || phase == Phase::Tail) && canTap && elapsedMS() <= 250) {
                if (point(2) && releasePointer()) markGesture(8u);
            }
            phase = Phase::Idle;
            return;
        }
        bool invalid = count > 2 || (count == 2 && ids[0] == ids[1]);
        for (unsigned i = 0; !invalid && i < count; ++i) {
            invalid = static_cast<unsigned>(xs[i]) >= kPanelWidth || static_cast<unsigned>(ys[i]) >= kPanelHeight ||
                      static_cast<unsigned>(ids[i]) >= kTouchFingers;
        }
        if (releaseRetries || phase == Phase::Ignore || invalid) {
            if (phase == Phase::Drag) releasePointer();
            phase = Phase::Ignore;
            return;
        }
        if (phase == Phase::Idle) {
            contactCW = fydetabFolioLandscape();
            began = mach_absolute_time();
            if (count == 1) {
                first = {ids[0], xs[0], ys[0]};
                mapPanelPoint(xs[0], ys[0], contactCW, lastX, lastY);
                phase = point(0) ? Phase::Pending : Phase::Ignore;
                return;
            }
        }
        if (phase == Phase::Pair || phase == Phase::Tail) {
            if (count == 1) {
                if (phase == Phase::Pair && ids[0] == second.id) first = second;
                if (ids[0] != first.id || first.moved(xs[0], ys[0], 16)) canTap = false;
                phase = Phase::Tail;
                return;
            }
            const unsigned i = ids[0] == first.id ? 0 : 1, j = 1 - i;
            if (phase == Phase::Tail || ids[i] != first.id || ids[j] != second.id) {
                phase = Phase::Ignore;
                return;
            }
            if (first.moved(xs[i], ys[i], 16) || second.moved(xs[j], ys[j], 16)) canTap = false;
            scrollPair(xs[i] - first.x, ys[i] - first.y, xs[j] - second.x, ys[j] - second.y);
            return;
        }
        if (count == 2) {
            canTap = phase == Phase::Idle;
            if (phase == Phase::Pending) {
                const unsigned i = ids[0] == first.id ? 0 : 1;
                canTap = ids[i] == first.id && !first.moved(xs[i], ys[i], 16) && elapsedMS() < 48;
            }
            if (phase == Phase::Drag && !releasePointer()) return;
            first = {ids[0], xs[0], ys[0]};
            second = {ids[1], xs[1], ys[1]};
            scrollAxis = Axis::Undecided;
            scrollOffset = 0;
            mapPanelPoint((first.x + second.x) / 2, (first.y + second.y) / 2, contactCW, lastX, lastY);
            phase = point(0) ? Phase::Pair : Phase::Ignore;
            markGesture(1u);
            return;
        }
        if (ids[0] != first.id) {
            if (phase == Phase::Drag) releasePointer();
            phase = Phase::Ignore;
            return;
        }
        if (phase == Phase::Pending) {
            // Press at the original point before the first drag displacement.
            if (!first.moved(xs[0], ys[0], 8) && elapsedMS() < 48) return;
            phase = point(1) ? Phase::Drag : Phase::Ignore;
            if (phase != Phase::Drag) return;
        }
        mapPanelPoint(xs[0], ys[0], contactCW, lastX, lastY);
        point(1);
    }

    void handleTouchFrame() {
        const uint32_t before = native_touch_seq;
        if ((before & 1u) || before == lastTouchSeq) return;
        __asm__ volatile("dmb ish" ::: "memory");
        unsigned count = native_touch_count;
        if (count > 12) count = 12;
        int ids[12], xs[12], ys[12];
        for (unsigned i = 0; i < count; ++i) {
            ids[i] = native_touch_ids[i];
            xs[i] = native_touch_xs[i];
            ys[i] = native_touch_ys[i];
        }
        __asm__ volatile("dmb ish" ::: "memory");
        if (native_touch_seq != before) return;
        lastTouchSeq = before;

        if (role == kRoleTouchScreen) {
            sendTouchScreen(count, ids, xs, ys);
            return;
        }
        if (folioCW) {
            handleFolioPointer(count, ids, xs, ys);
            return;
        }
        IOReturn rc = kIOReturnSuccess;
        bool sent = false;
        if (count > 0) {
            uint16_t x, y;
            mapPanelPoint(xs[0], ys[0], false, x, y);
            if (!wasDown) {
                rc = sendPointerReport(0, x, y);
                if (rc == kIOReturnSuccess) rc = sendPointerReport(1, x, y);
                wasDown = true;
            } else {
                rc = sendPointerReport(1, x, y);
            }
            lastX = x;
            lastY = y;
            sent = true;
        } else if (wasDown) {
            rc = sendPointerReport(0, lastX, lastY);
            wasDown = false;
            sent = true;
        }
        if (sent) {
            native_hid_input_observed(6, rc);
            native_touch_hid_reports = native_touch_hid_reports + 1;
        }
    }

    void emitKeyboardReport(const uint8_t raw[8]) {
        unsigned char report[9] = {1, raw[0], raw[1], 0, 0, 0, 0, 0, 0};
        const bool ctrlHeld = (raw[0] & 0x11u) != 0;
        const bool altHeld = (raw[0] & 0x44u) != 0;
        bool consoleKeyNow = false;
        unsigned outIdx = 0;
        for (unsigned i = 2; i < 8; ++i) {
            const uint8_t key = raw[i];
            // Map F12 (0x45), PrtScr (0x46), or Ctrl+Alt+L (0x0F) to live VOP2 console toggle.
            if (key == 0x45u || key == 0x46u || (ctrlHeld && altHeld && key == 0x0fu)) {
                consoleKeyNow = true;
                continue;
            }
            report[3 + outIdx++] = key;
        }
        if (consoleKeyNow && !kbdConsoleKeyHeld) {
            if (&fydetab_vop_console_toggle) fydetab_vop_console_toggle();
        }
        kbdConsoleKeyHeld = consoleKeyNow;
        const IOReturn rc = sendBytes(report, sizeof(report));
        native_hid_input_observed(3, rc);
        const bool shiftHeld = (raw[0] & 0x22u) != 0;
        if (rc == kIOReturnSuccess && (ctrlHeld || shiftHeld) && fydetabusb::kbdHasOrdinaryKey(report + 1)) {
            if (ctrlHeld && &fydetab_kbd_ctrl_hid) fydetab_kbd_ctrl_hid();
            if (shiftHeld && &fydetab_kbd_shift_hid) fydetab_kbd_shift_hid();
        }
    }

    void pollUsbInputs() {
        if (role == kRoleMouse) {
            if (&native_usb_mouse_ring && &native_usb_mouse_head && &native_usb_mouse_tail) {
                uint8_t btn = 0;
                int8_t rawDx = 0, rawDy = 0, wheel = 0;
                for (unsigned n = 0; n < 64 && fydetabusb::mouseRingPop(native_usb_mouse_ring, &native_usb_mouse_head,
                                                                        &native_usb_mouse_tail, &btn, &rawDx, &rawDy, &wheel); ++n) {
                    int8_t dx = rawDx, dy = rawDy;
                    fydetabusb::rotateMouseDelta(fydetabFolioMouseRotation(mouseRot), rawDx, rawDy, &dx, &dy);
                    const unsigned char report[4] = {
                        static_cast<unsigned char>(btn & 0x07u),
                        static_cast<unsigned char>(dx),
                        static_cast<unsigned char>(dy),
                        static_cast<unsigned char>(wheel),
                    };
                    (void)sendBytes(report, sizeof(report));
                }
            }
            return;
        }
        if (role != kRolePrimary) return;

        // Folio USB Boot Keyboard -> Report 1.
        // Drain the lock-free SPSC ring in FIFO order so every key-down and key-up is delivered intact
        // (native_usb_kbd_seq increments by 1 per report, NOT a +2 seqlock; gating on !(seq & 1) dropped all odd reports!).
        if (&native_usb_kbd_ring && &native_usb_kbd_head && &native_usb_kbd_tail) {
            uint8_t raw[8] = {};
            for (unsigned n = 0; n < 64 && fydetabusb::kbdRingPop(native_usb_kbd_ring, &native_usb_kbd_head,
                                                                  &native_usb_kbd_tail, raw); ++n) {
                emitKeyboardReport(raw);
            }
            if (&native_usb_kbd_seq) lastKbdSeq = __atomic_load_n(&native_usb_kbd_seq, __ATOMIC_ACQUIRE);
        } else if (&native_usb_kbd_seq && &native_usb_kbd) {
            const uint32_t seq = __atomic_load_n(&native_usb_kbd_seq, __ATOMIC_ACQUIRE);
            if (seq != lastKbdSeq) {
                uint8_t raw[8] = {};
                for (unsigned i = 0; i < 8; ++i) raw[i] = native_usb_kbd[i];
                __asm__ volatile("dmb ish" ::: "memory");
                if (__atomic_load_n(&native_usb_kbd_seq, __ATOMIC_ACQUIRE) == seq) {
                    lastKbdSeq = seq;
                    emitKeyboardReport(raw);
                }
            }
        }
        // Folio USB Consumer Keys -> Report 2
        if (&native_usb_consumer_seq && &native_usb_consumer_bits) {
            const uint32_t seq = __atomic_load_n(&native_usb_consumer_seq, __ATOMIC_ACQUIRE);
            if (seq != lastConsSeq) {
                lastConsSeq = seq;
                folioBits = native_usb_consumer_bits & 0x0fu;
                (void)sendButtonsCombined();
            }
        }
    }

    static void pollTick(OSObject *owner, IOTimerEventSource *timer) {
        FydetabMacHidInput *self = OSDynamicCast(FydetabMacHidInput, owner);
        if (!self) return;
        self->pollUsbInputs();
        if (self->role == kRolePrimary && self->folioCW) self->pollPointer();
        timer->setTimeoutMS(8);
    }

    static void touchNotify(void *ctx) {
        FydetabMacHidInput *self = static_cast<FydetabMacHidInput *>(ctx);
        if (self && self->inputLoop) self->inputLoop->runAction(&FydetabMacHidInput::touchAction, self);
    }

    static IOReturn touchAction(OSObject *owner, void *, void *, void *, void *) {
        if (FydetabMacHidInput *self = OSDynamicCast(FydetabMacHidInput, owner)) self->handleTouchFrame();
        return kIOReturnSuccess;
    }

    static void buttonsNotify(void *ctx, uint32_t mask) {
        FydetabMacHidInput *self = static_cast<FydetabMacHidInput *>(ctx);
        if (self && self->inputLoop) {
            self->inputLoop->runAction(&FydetabMacHidInput::buttonsAction, self,
                                       reinterpret_cast<void *>(static_cast<uintptr_t>(mask)));
        }
    }

    static IOReturn buttonsAction(OSObject *owner, void *mask, void *, void *, void *) {
        FydetabMacHidInput *self = OSDynamicCast(FydetabMacHidInput, owner);
        if (!self) return kIOReturnSuccess;
        const uint32_t bits = static_cast<uint32_t>(reinterpret_cast<uintptr_t>(mask)) & 0x0fu;
        // Vol+ & Vol- together -> Option-Command-F5 (Accessibility Shortcuts / On-Screen Keyboard).
        if ((bits & 0x0cu) == 0x0cu && !self->volumeChordDown) {
            self->volumeChordDown = true;
            self->saradcBits = 0;
            (void)self->sendButtonsCombined();
            return kIOReturnSuccess;
        }
        if (self->volumeChordDown) {
            if (bits) return kIOReturnSuccess;
            self->volumeChordDown = false;
            const unsigned char down[9] = {1, 0x0c, 0, 0x3e};
            const unsigned char up[9] = {1, 0, 0, 0};
            (void)self->sendBytes(down, sizeof(down));
            IOSleep(80);
            (void)self->sendBytes(up, sizeof(up));
            return kIOReturnSuccess;
        }
        self->saradcBits = bits;
        (void)self->sendButtonsCombined();
        return kIOReturnSuccess;
    }

    void publishDisplayContainerID() {
        uint64_t seed = 0;
        if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {
            OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));
            if (id && id->getLength() >= sizeof(seed)) memcpy(&seed, id->getBytesNoCopy(), sizeof(seed));
            chosen->release();
        }
        char text[37];
        formatDisplayContainerUUID(seed, text);
        setProperty("kUSBContainerID", text);
        setProperty("displayUUID", text);
    }

public:
    void setRole(FydetabHidRole r) { role = r; }

    IOWorkLoop *getWorkLoop() const override { return inputLoop; }
    OSString *newTransportString() const override { return OSString::withCString(role == kRoleMouse ? "USB" : "I2C"); }
    OSString *newProductString() const override {
        if (role == kRoleMouse) return OSString::withCString("Fydetab Duo Folio Touchpad");
        if (role == kRoleTouchScreen) return OSString::withCString("Fydetab Duo Touch Screen");
        return OSString::withCString("Fydetab Duo Folio & Touch");
    }
    OSNumber *newVendorIDNumber() const override { return OSNumber::withNumber(0x1c4fu, 32); }
    OSNumber *newProductIDNumber() const override {
        return OSNumber::withNumber(role == kRoleMouse ? 0x007du : role == kRoleTouchScreen ? 0x8312u : 0x007cu, 32);
    }

    IOReturn newReportDescriptor(IOMemoryDescriptor **out) const override {
        if (!out) return kIOReturnBadArgument;
        if (role == kRoleMouse) {
            *out = IOBufferMemoryDescriptor::withBytes(kRelMouseDescriptor, sizeof(kRelMouseDescriptor), kIODirectionNone);
        } else if (role == kRoleTouchScreen) {
            *out = IOBufferMemoryDescriptor::withBytes(kTouchScreenDescriptor, sizeof(kTouchScreenDescriptor), kIODirectionNone);
        } else {
            *out = IOBufferMemoryDescriptor::withBytes(kMacHidReportDescriptor, sizeof(kMacHidReportDescriptor), kIODirectionNone);
        }
        return *out ? kIOReturnSuccess : kIOReturnNoMemory;
    }

    bool start(IOService *provider) override {
        inputLoop = IOWorkLoop::workLoop();
        if (!inputLoop) return false;
        if (!setProperty("HIDDefaultBehavior", kOSBooleanTrue)) return false;
        setProperty("Built-In", kOSBooleanTrue);
        if (role != kRoleMouse) setProperty("DisplayIntegrated", kOSBooleanTrue);
        if (role == kRoleTouchScreen) {
            setProperty("DigitizerCollectionDispatch", kOSBooleanTrue);
            publishDisplayContainerID();
        }
        if (!IOHIDDevice::start(provider)) return false;
        registerService();

        invertPointerY = pointerFlipYRequested();
        unsigned cw = 0;
        folioCW = PE_parse_boot_argn("fy-cw", &cw, sizeof(cw)) && cw == 1;
        // Fydetab Duo 1600x2560 portrait panel sits 90 deg CCW above the magnetic folio keyboard,
        // so default mouseRot=90 aligns touchpad X/Y with the physical screen (override via fydetab-mouse-rot=0|90|180|270).
        unsigned mrot = 90u;
        if (PE_parse_boot_argn("fydetab-mouse-rot", &mrot, sizeof(mrot))) {
            mouseRot = (mrot == 0u || mrot == 90u || mrot == 180u || mrot == 270u) ? static_cast<int>(mrot) : 90;
        } else {
            mouseRot = folioCW ? -1 : 90;
        }

        if (role == kRoleTouchScreen) {
            if (&native_touch_set_sink) native_touch_set_sink(&FydetabMacHidInput::touchNotify, this);
            return true;
        }
        if (role == kRolePrimary) {
            if (&native_touch_set_sink && !nativeTouchRequested()) native_touch_set_sink(&FydetabMacHidInput::touchNotify, this);
            if (&native_buttons_set_sink) native_buttons_set_sink(&FydetabMacHidInput::buttonsNotify, this);
        }
        pollTimer = IOTimerEventSource::timerEventSource(this, pollTick);
        if (pollTimer && inputLoop->addEventSource(pollTimer) == kIOReturnSuccess) {
            pollTimer->setTimeoutMS(8);
        } else {
            OSSafeReleaseNULL(pollTimer);
        }
        native_hid_input_observed(2, 0);
        return true;
    }

    void stop(IOService *provider) override {
        if (pollTimer) {
            pollTimer->cancelTimeout();
            inputLoop->removeEventSource(pollTimer);
            OSSafeReleaseNULL(pollTimer);
        }
        if (&native_touch_set_sink && (role == kRoleTouchScreen || (role == kRolePrimary && !nativeTouchRequested()))) {
            native_touch_set_sink(nullptr, nullptr);
        }
        if (role == kRolePrimary && &native_buttons_set_sink) native_buttons_set_sink(nullptr, nullptr);
        IOHIDDevice::stop(provider);
    }

    void free() override {
        OSSafeReleaseNULL(inputLoop);
        IOHIDDevice::free();
    }
};

OSDefineMetaClassAndStructors(FydetabMacHidInput, IOHIDDevice)

extern "C" IOService *native_hid_input_allocate(void) {
    auto *dev = new FydetabMacHidInput;
    if (dev) dev->setRole(kRolePrimary);
    return dev;
}

extern "C" IOService *native_hid_mouse_allocate(void) {
    auto *dev = new FydetabMacHidInput;
    if (dev) dev->setRole(kRoleMouse);
    return dev;
}

extern "C" IOService *native_hid_touch_allocate(void) {
    if (!nativeTouchRequested()) return nullptr;
    auto *dev = new FydetabMacHidInput;
    if (dev) dev->setRole(kRoleTouchScreen);
    return dev;
}
