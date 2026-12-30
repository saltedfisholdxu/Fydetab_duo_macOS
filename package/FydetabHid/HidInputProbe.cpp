// SPDX-License-Identifier: BSD-2-Clause-Patent
// macOS 27.3 (26C5035r) HID probe for Fydetab Duo: registers FydetabMacHidInput
// (folio keyboard + SARADC/folio consumer keys + Himax touch pointer), a dedicated
// relative mouse IOHIDDevice for the folio touchpad, and an optional 10-finger digitizer.
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <libkern/c++/OSKext.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>

extern kmod_info_t g_kernel_kmod_info;
extern "C" void native_hid_static_init(void) __asm__("__GLOBAL__sub_I_NativeHidInput.cpp");
extern "C" IOService *native_hid_input_allocate(void);
extern "C" IOService *native_hid_mouse_allocate(void);
extern "C" IOService *native_hid_touch_allocate(void);

extern "C" {
extern kern_return_t OSKextLoadKextWithIdentifier(const char *);
volatile uint32_t native_hid_stage = 0, native_hid_resource_found = 0;
volatile int native_hid_load_status = -1, native_hid_matching_load_status = -1;
volatile uint32_t native_hid_class_sizes[5] = {};
volatile int native_hid_input_meta_status = -1;
volatile uint64_t native_hid_input_object = 0;
volatile uint32_t native_hid_input_events[8] = {};
// Aggregate Report 1 delivery only. Do not retain key usages or modifiers.
volatile uint32_t fydetab_kbd_hid_ok = 0, fydetab_kbd_hid_errors = 0;
volatile int native_hid_input_results[8] = {-1, -1, -1, -1, -1, -1, -1, -1};

void native_hid_input_observed(unsigned event, int result) {
    if (event == 3) {
        volatile uint32_t *counter = result == kIOReturnSuccess ? &fydetab_kbd_hid_ok : &fydetab_kbd_hid_errors;
        __atomic_fetch_add(counter, 1u, __ATOMIC_RELAXED);
    }
    if (event < 8) {
        native_hid_input_events[event] = native_hid_input_events[event] + 1;
        native_hid_input_results[event] = result;
    }
}

static bool startHidChild(IOService *dev, IOService *resource) {
    if (!dev) return false;
    bool ok = dev->metaCast("IOHIDDevice") && dev->init() && dev->attach(resource) && dev->start(resource);
    if (!ok) {
        dev->detach(resource);
        dev->release();
    }
    return ok;
}

void native_hid_input_probe(void) {
    unsigned enabled = 0;
    if (!PE_parse_boot_argn("offline-hid-input", &enabled, sizeof(enabled)) || enabled < 1 || enabled > 3) return;
    if (native_hid_stage) return;
    native_hid_stage = 1;
    native_hid_load_status = OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDFamily");
    if (!native_hid_load_status) {
        native_hid_matching_load_status = OSKext::loadKextWithIdentifier(
            "com.apple.iokit.IOHIDEventDriver", true, false, kOSKextExcludeNone, kOSKextExcludeNone, nullptr);
    }
    native_hid_stage = 2;
    const char *names[] = {"IOHIDUserDevice", "IOHIDEventDriver", "IOHIDEventService", "IOHIDResourceDeviceUserClient", "IOHIDDevice"};
    for (unsigned i = 0; i < 5; ++i) {
        const OSSymbol *name = OSSymbol::withCString(names[i]);
        const OSMetaClass *meta = name ? OSMetaClass::getMetaClassWithName(name) : nullptr;
        if (meta) native_hid_class_sizes[i] = meta->getClassSize();
        OSSafeReleaseNULL(name);
    }
    if (native_hid_load_status == 0) {
        OSDictionary *match = IOService::serviceMatching("IOHIDResource");
        IOService *resource = match ? IOService::waitForMatchingService(match, 5000000000ULL) : nullptr;
        native_hid_resource_found = resource != nullptr;
        if (resource && native_hid_class_sizes[4] == 208) {
            void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
            if (handle) {
                native_hid_static_init();
                native_hid_input_meta_status = OSMetaClass::postModLoad(handle);
                if (!native_hid_input_meta_status) {
                    IOService *primary = native_hid_input_allocate();
                    if (startHidChild(primary, resource)) {
                        native_hid_input_object = reinterpret_cast<uintptr_t>(primary);
                        native_hid_input_observed(0, 0);
                        (void)startHidChild(native_hid_mouse_allocate(), resource);
                        if (enabled >= 2) (void)startHidChild(native_hid_touch_allocate(), resource);
                        IOLog("FydetabHid: primary + folio mouse HID devices started (mode=%u)\n", enabled);
                    } else {
                        native_hid_input_observed(7, kIOReturnError);
                    }
                }
            }
        }
        OSSafeReleaseNULL(resource);
        OSSafeReleaseNULL(match);
    }
    native_hid_stage = 3;
}
}
