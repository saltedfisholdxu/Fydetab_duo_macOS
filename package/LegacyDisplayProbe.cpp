// SPDX-License-Identifier: BSD-2-Clause-Patent
// macOS 27.3 (26C5035r) platform probe & GOP/VOP2 display bring-up for Fyde Innovations Fydetab Duo (RK3588S).
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOUserClient.h>
#include <kern/clock.h>
#include <kern/task.h>
#include <kern/thread.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSKext.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSSerialize.h>
#include <mach/kmod.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <sys/proc.h>

extern "C" kmod_info_t g_kernel_kmod_info;
extern "C" void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");
extern "C" IOService *native_legacy_display_allocate(void);
extern "C" void native_gop_presenter_static_init(void) __asm__("__GLOBAL__sub_I_NativeGOPPresenter.cpp");
extern "C" IOService *native_gop_presenter_create(void);
extern "C" bool native_gop_gpu_offer(IOService *, void *, IOMemoryDescriptor *, uint64_t, uint32_t, uint32_t, uint32_t);
extern "C" void native_gop_presenter_set_source(IOService *, IOService *);
extern "C" bool console_mirror __attribute__((weak_import));
extern "C" volatile uint64_t fydetab_mali_submits __attribute__((weak_import));
extern "C" volatile uint32_t fydetab_mali_bo_live __attribute__((weak_import));
extern "C" volatile uint64_t fydetab_mali_bo_bytes __attribute__((weak_import));
extern "C" uint64_t fydetab_klog_flushed_bytes(void) __attribute__((weak_import));
extern "C" volatile uint32_t native_legacy_direct[14] __attribute__((weak_import));
extern "C" volatile uint32_t evb10_vop_fence_stats[6] __attribute__((weak_import));
extern "C" bool fydetab_vop_dpu_backend_init(void) __attribute__((weak_import));
extern "C" void fydetab_vop_note_swap(const void *request) __attribute__((weak_import));

extern "C" bool fydetab_vop_console_requested(void);
extern "C" volatile uint32_t native_legacy_panel_off;
extern "C" volatile uint32_t native_touch_hid_reports, native_usb_mouse_seq;

// Board probes & drivers linked into kernel.macho
extern "C" {
void fydetab_software_aes_probe(void);
void native_keystore_probe(void);
void native_hid_input_probe(void);
void pipa_swpac_patcher_init(void);
void pipa_swpac_probe(void);
void fydetab_source_storage_probe(void);
void fydetab_ethernet_probe(void);
void fydetab_power_start(void) __attribute__((weak_import));
void fydetab_bluetooth_start(void);
void mali_start(void);
void fydetab_audio_start(void) __attribute__((weak_import));
void rk3588_dvfs_start(void) __attribute__((weak_import));
}

static IOService *pendingLegacyDisplay = nullptr;
static IOService *activeGOPPresenter = nullptr, *activeGOPNub = nullptr;
static IOService *gpuHandoffPresenter = nullptr;
static IOService *activeLegacyDisplay = nullptr;
static IORegistryEntry *unitScaleChosen = nullptr;
static bool unitScaleAdded = false, unitRotationAdded = false;

static void finishUnitScalePolicy(bool keep) {
    if (unitScaleChosen && !keep) {
        if (unitScaleAdded) unitScaleChosen->removeProperty("display-scale");
        if (unitRotationAdded) unitScaleChosen->removeProperty("display-rotation");
    }
    OSSafeReleaseNULL(unitScaleChosen);
    unitScaleAdded = false;
    unitRotationAdded = false;
}

static bool publishOrMatchWord(IORegistryEntry *entry, const char *key, uint32_t value, bool &added) {
    OSObject *previous = entry->getProperty(key);
    if (previous) {
        OSData *data = OSDynamicCast(OSData, previous);
        uint32_t word = 0;
        if (!data || data->getLength() != sizeof(word)) return false;
        memcpy(&word, data->getBytesNoCopy(), sizeof(word));
        return word == value;
    }
    OSData *data = OSData::withBytes(&value, sizeof(value));
    bool ok = data && entry->setProperty(key, data);
    OSSafeReleaseNULL(data);
    added = ok;
    return ok;
}

extern "C" {
volatile uint32_t native_legacy_stage = 0;
volatile int native_legacy_meta_status = -1;
volatile uint32_t native_legacy_init_result = 0, native_legacy_start_result = 0, native_legacy_probe_match = 0;
volatile uint32_t native_legacy_parent_match = 0, native_legacy_object_size = 0, native_legacy_released = 0;
volatile uint64_t native_legacy_object = 0, native_legacy_nub = 0, native_legacy_workloop = 0;
volatile uint32_t native_legacy_guard_slot = 0;
volatile uint64_t native_legacy_guard_object = 0, native_legacy_guard_caller = 0;
volatile int native_legacy_surface_status = -1;
volatile uint32_t native_legacy_surface_found = 0;
volatile uint64_t native_legacy_video_base = 0, native_legacy_video_bytes = 0;
volatile uint64_t native_legacy_gop_map = 0, native_legacy_gop_virtual = 0, native_legacy_gop_physical = 0, native_legacy_gop_bytes = 0;
volatile uint32_t native_legacy_gop_width = 0, native_legacy_gop_height = 0;
volatile uint32_t native_legacy_registration_calls = 0, native_legacy_properties_length = 0;
volatile uint32_t native_legacy_dt_attached = 0;
volatile int native_legacy_unit_scale_status = -1;
volatile uint32_t native_legacy_unit_scale_calls = 0, native_legacy_chosen_scale = 0, native_legacy_chosen_rotation = 0;
volatile uint32_t native_legacy_pm_stage = 0, native_legacy_pm_calls = 0, native_legacy_pm_callbacks = 0, native_legacy_pm_ordinal = 0;
volatile int native_legacy_pm_status = -1;
volatile uint32_t native_legacy_swap_validation_calls = 0, native_legacy_swap_validation_result = 0, native_legacy_swap_validation_reason = 0;
volatile uint64_t native_legacy_swap_request = 0, native_legacy_swap_surface = 0;
volatile uint32_t native_legacy_transfer_calls = 0;
volatile int native_legacy_transfer_status = -1;
volatile uint64_t native_legacy_transfer_bytes = 0, native_legacy_transfer_request = 0;
volatile uint32_t native_legacy_retirement_calls = 0, native_legacy_retired_generation = 0, native_legacy_presented_generation = 0, native_legacy_retired_frames = 0;
volatile uint64_t native_legacy_retired_current = 0, native_legacy_retired_pending = 0;
volatile uint32_t native_legacy_client_calls = 0, native_legacy_client_type = 0;
volatile int native_legacy_client_pid = 0, native_legacy_client_status = -1;
volatile uint64_t native_legacy_client_task = 0, native_legacy_client_object = 0;
volatile uint32_t native_legacy_gpu_fallbacks = 0, native_legacy_gpu_last_status = 0;
volatile uint64_t native_legacy_copy_n = 0, native_legacy_copy_last = 0, native_legacy_copy_max = 0, native_legacy_copy_sum = 0;
volatile uint64_t native_legacy_copy_bytes_last = 0, native_legacy_copy_bytes_sum = 0;
volatile uint32_t native_legacy_swap_accepted_count = 0, native_legacy_swap_rejected_count = 0;
char native_legacy_client_class[64] = {};
char native_legacy_properties[4096] = {};

// Console / VOP2 shared globals expected by FydetabVopDirect
uint64_t evb10_fb_base = 0;
uint32_t evb10_fb_row = 0;
int (*evb10_direct_pixel_hook)(uint64_t, uint32_t *) = nullptr;

bool native_legacy_prepare_scanout(void) { return true; }
void native_legacy_pm_observed(unsigned stage, IOReturn status, unsigned long ordinal) {
    native_legacy_pm_stage = stage;
    native_legacy_pm_status = status;
    native_legacy_pm_ordinal = static_cast<uint32_t>(ordinal);
    native_legacy_pm_calls = native_legacy_pm_calls + 1;
    if (stage == 3) native_legacy_pm_callbacks = native_legacy_pm_callbacks + 1;
}
void native_legacy_surface_rejected(uint64_t, uint64_t, uint32_t, uint32_t, uint64_t, uint64_t, uint64_t) {}
void native_legacy_frame_observed(unsigned, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t) {}
void native_legacy_frame_colors_observed(const uint32_t *, const uint64_t *, uint64_t) {}
void native_legacy_swap_stage(unsigned) {}
void native_legacy_vsync_observed(unsigned, unsigned) {}
void native_legacy_swap_validation_observed(bool accepted, unsigned reason, const void *request, const void *surface) {
    if (accepted) {
        native_legacy_swap_accepted_count = native_legacy_swap_accepted_count + 1;
        // Snapshot in-flight WindowServer Mali queues at swap arrival (before kickOnce())
        // so VOP2 direct scanout waits for THIS swap's GPU work, not later swaps.
        if (request && &fydetab_vop_note_swap) fydetab_vop_note_swap(request);
    } else {
        native_legacy_swap_rejected_count = native_legacy_swap_rejected_count + 1;
    }
    const uint32_t n = __atomic_add_fetch(&native_legacy_swap_validation_calls, 1u, __ATOMIC_RELAXED);
    native_legacy_swap_validation_result = accepted;
    native_legacy_swap_validation_reason = reason;
    native_legacy_swap_request = reinterpret_cast<uintptr_t>(request);
    native_legacy_swap_surface = reinterpret_cast<uintptr_t>(surface);
    if (n <= 6) {
        IOLog("FydetabDisplay: swap val #%u accepted=%u reason=%u surf=%p\n",
              static_cast<unsigned>(n), accepted ? 1u : 0u, reason, surface);
    }
}
void native_legacy_copy_timing_observed(uint64_t ticks, uint64_t bytes) {
    native_legacy_copy_bytes_last = bytes;
    native_legacy_copy_bytes_sum = native_legacy_copy_bytes_sum + bytes;
    native_legacy_copy_n = native_legacy_copy_n + 1;
    native_legacy_copy_last = ticks;
    native_legacy_copy_sum = native_legacy_copy_sum + ticks;
    if (ticks > native_legacy_copy_max) native_legacy_copy_max = ticks;
}
void native_legacy_transfer_observed(IOReturn status, const void *request, uint64_t bytes) {
    const uint32_t n = __atomic_add_fetch(&native_legacy_transfer_calls, 1u, __ATOMIC_RELAXED);
    native_legacy_transfer_status = status;
    native_legacy_transfer_request = reinterpret_cast<uintptr_t>(request);
    native_legacy_transfer_bytes = bytes;
    if (n <= 6) {
        IOLog("FydetabDisplay: transfer #%u status=0x%x bytes=%llu\n",
              static_cast<unsigned>(n), static_cast<unsigned>(status), static_cast<unsigned long long>(bytes));
    }
    if (n == 1 && status == kIOReturnSuccess && &console_mirror) {
        unsigned keep = 0;
        PE_parse_boot_argn("fydetab-vc-keep", &keep, sizeof(keep));
        if (!keep) console_mirror = false;
    }
}
bool native_legacy_gpu_offer(void *display, IOMemoryDescriptor *memory, uint64_t stride, uint32_t width, uint32_t height, uint32_t format) {
    return gpuHandoffPresenter && native_gop_gpu_offer(gpuHandoffPresenter, display, memory, stride, width, height, format);
}
void native_legacy_gpu_fallback_observed(int status) {
    native_legacy_gpu_last_status = static_cast<uint32_t>(status);
    native_legacy_gpu_fallbacks = native_legacy_gpu_fallbacks + 1;
}
void native_legacy_retirement_observed(IOService *display) {
    const unsigned char *bytes = reinterpret_cast<const unsigned char *>(display);
    uint64_t current = 0, pending = 0;
    uint32_t completed = 0, presented = 0, frames = 0;
    // 26C5035r IOMobileFramebufferLegacy: kLegacyCurrentSwap=8192, pending head=8200.
    memcpy(&current, bytes + 8192, 8);
    memcpy(&pending, bytes + 8200, 8);
    memcpy(&completed, bytes + 5820, 4);
    memcpy(&presented, bytes + 5824, 4);
    memcpy(&frames, bytes + 252, 4);
    native_legacy_retired_current = current;
    native_legacy_retired_pending = pending;
    native_legacy_retired_generation = completed;
    native_legacy_presented_generation = presented;
    native_legacy_retired_frames = frames;
    native_legacy_retirement_calls = native_legacy_retirement_calls + 1;
}
void native_legacy_registration_observed(IOService *display) {
    native_legacy_registration_calls = native_legacy_registration_calls + 1;
    OSSerialize *xml = OSSerialize::withCapacity(2048);
    if (xml && display->serializeProperties(xml)) {
        unsigned size = xml->getLength();
        if (size >= sizeof(native_legacy_properties)) size = sizeof(native_legacy_properties) - 1;
        memcpy(native_legacy_properties, xml->text(), size);
        native_legacy_properties[size] = 0;
        native_legacy_properties_length = size;
    }
    OSSafeReleaseNULL(xml);
}
void native_legacy_client_enter(task_t task, uint32_t type) {
    native_legacy_client_calls = native_legacy_client_calls + 1;
    native_legacy_client_task = reinterpret_cast<uintptr_t>(task);
    native_legacy_client_type = type;
    native_legacy_client_pid = task ? proc_pid(static_cast<proc_t>(get_bsdtask_info(task))) : 0;
    IOLog("FydetabDisplay: client open #%u pid=%d type=0x%x\n",
          static_cast<unsigned>(native_legacy_client_calls), native_legacy_client_pid, static_cast<unsigned>(type));
}
void native_legacy_client_observed(IOReturn status, IOUserClient *client) {
    native_legacy_client_status = status;
    native_legacy_client_object = reinterpret_cast<uintptr_t>(client);
    if (client) strlcpy(native_legacy_client_class, client->getMetaClass()->getClassName(), sizeof(native_legacy_client_class));
    IOLog("FydetabDisplay: client #%u pid=%d -> status=0x%x class=%s\n",
          static_cast<unsigned>(native_legacy_client_calls), native_legacy_client_pid, static_cast<unsigned>(status),
          client ? native_legacy_client_class : "(null)");
}
// In folio mode the presenter already rotates the pixels. Keep both
// the nub and /chosen neutral to prevent a second OS transform.
static uint32_t folioDisplayRotation() {
    unsigned cw = 0;
    if (PE_parse_boot_argn("fy-cw", &cw, sizeof(cw)) && cw == 1) return 0;
    unsigned degrees = 0;
    if (PE_parse_boot_argn("fydetab-rot", &degrees, sizeof(degrees))) {
        return degrees == 90 || degrees == 180 || degrees == 270 ? degrees : 0;
    }
    return 0;
}

bool native_legacy_gop_mapping_observed(IOService *object, IOMemoryMap *mapping, uint32_t width, uint32_t height) {
    if (reinterpret_cast<uintptr_t>(object) != native_legacy_object) panic("NativeLegacyDisplay: wrong mapping owner");
    native_legacy_gop_map = reinterpret_cast<uintptr_t>(mapping);
    native_legacy_gop_virtual = mapping->getVirtualAddress();
    native_legacy_gop_physical = mapping->getPhysicalAddress();
    native_legacy_gop_bytes = mapping->getLength();
    native_legacy_gop_width = width;
    native_legacy_gop_height = height;
    unsigned enabled = 0;
    PE_parse_boot_argn("offline-legacy-unit-scale", &enabled, sizeof(enabled));
    if (!enabled) return true;
    native_legacy_unit_scale_calls = native_legacy_unit_scale_calls + 1;
    native_legacy_unit_scale_status = 1;
    unsigned phase = 0;
    PE_parse_boot_argn("offline-legacy-phase", &phase, sizeof(phase));
    PE_Video video = {};
    if (enabled < 1 || enabled > 3 || phase != 4 || unitScaleChosen || PE_current_console(&video) ||
        video.v_width != width || video.v_height != height || video.v_rotate ||
        mapping->getPhysicalAddress() != video.v_baseAddr) return false;
    const uint32_t desiredRotation = folioDisplayRotation();
    unitScaleChosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    if (!unitScaleChosen || !publishOrMatchWord(unitScaleChosen, "display-scale", enabled, unitScaleAdded) ||
        !publishOrMatchWord(unitScaleChosen, "display-rotation", desiredRotation, unitRotationAdded)) {
        finishUnitScalePolicy(false);
        return false;
    }
    native_legacy_chosen_scale = enabled;
    native_legacy_chosen_rotation = desiredRotation;
    native_legacy_unit_scale_status = 0;
    IOLog("FydetabDisplay: display-scale=%u display-rotation=%u\n", enabled, desiredRotation);
    return true;
}
__attribute__((noreturn, noinline)) void native_legacy_backend_guard(unsigned slot, void *object, void *caller) {
    native_legacy_guard_slot = slot;
    native_legacy_guard_object = reinterpret_cast<uintptr_t>(object);
    native_legacy_guard_caller = reinterpret_cast<uintptr_t>(caller);
    panic("NativeLegacyDisplay: leaf=%u caller=%llx stage=%u PM=%u",
          slot, static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(caller)), native_legacy_stage, native_legacy_pm_stage);
}

static void fydetabHeartbeatThread(void *, wait_result_t) {
    unsigned keep = 0;
    PE_parse_boot_argn("fydetab-vc-keep", &keep, sizeof(keep));
    const uint32_t periodMs = keep ? 3000u : 5000u;
    uint64_t startAbs = mach_absolute_time();
    for (;;) {
        IOSleep(periodMs);
        const uint32_t xfers = __atomic_load_n(&native_legacy_transfer_calls, __ATOMIC_RELAXED);
        const uint32_t vopFlips = (&native_legacy_direct) ? native_legacy_direct[0] : 0u;
        if (!keep && (xfers > 0 || vopFlips > 0)) {
            if (&console_mirror) console_mirror = false;
            thread_terminate(current_thread());
            return;
        }
        uint64_t ns = 0;
        absolutetime_to_nanoseconds(mach_absolute_time() - startAbs, &ns);
        const uint64_t secs = ns / 1000000000ull;
        const uint64_t subs = (&fydetab_mali_submits) ? __atomic_load_n(&fydetab_mali_submits, __ATOMIC_RELAXED) : 0ull;
        const uint32_t boLive = (&fydetab_mali_bo_live) ? __atomic_load_n(&fydetab_mali_bo_live, __ATOMIC_RELAXED) : 0u;
        const uint64_t boMib = (&fydetab_mali_bo_bytes) ? (__atomic_load_n(&fydetab_mali_bo_bytes, __ATOMIC_RELAXED) >> 20) : 0ull;
        const uint64_t klogBytes = (&fydetab_klog_flushed_bytes) ? fydetab_klog_flushed_bytes() : 0ull;
        const uint32_t vopSlots = (&native_legacy_direct) ? native_legacy_direct[1] : 0u;
        const uint32_t vopLate = (&native_legacy_direct) ? native_legacy_direct[3] : 0u;
        const uint32_t vopFb = (&native_legacy_direct) ? native_legacy_direct[7] : 0u;
        const uint32_t fWait = (&evb10_vop_fence_stats) ? evb10_vop_fence_stats[1] : 0u;
        const uint32_t fTo = (&evb10_vop_fence_stats) ? evb10_vop_fence_stats[3] : 0u;
        const uint32_t fMaxUs = (&evb10_vop_fence_stats) ? evb10_vop_fence_stats[5] : 0u;
        printf("[fydetab +%llus] disp(val=%u/%u xfer=%u ret=%u vop=%u/%u fb=%u late=%u fw=%u/%uus to=%u) mali(sub=%llu bo=%u/%lluM) klog=%lluB\n",
               static_cast<unsigned long long>(secs),
               static_cast<unsigned>(native_legacy_swap_accepted_count),
               static_cast<unsigned>(native_legacy_swap_rejected_count),
               static_cast<unsigned>(xfers),
               static_cast<unsigned>(native_legacy_retirement_calls),
               static_cast<unsigned>(vopFlips),
               static_cast<unsigned>(vopSlots),
               static_cast<unsigned>(vopFb),
               static_cast<unsigned>(vopLate),
               static_cast<unsigned>(fWait),
               static_cast<unsigned>(fMaxUs),
               static_cast<unsigned>(fTo),
               static_cast<unsigned long long>(subs),
               static_cast<unsigned>(boLive),
               static_cast<unsigned long long>(boMib),
               static_cast<unsigned long long>(klogBytes));
        // A flat retirement counter cannot identify a blanked panel or lack of
        // input. Duplicate only uptime so a missing/torn sample stays unknown.
        // No register reads, keyboard events, coordinates or device identifiers.
        if (keep) {
            printf("[fydetab +%llus] view(console=%u blank=%u pm=%u/%u touch=%u mouse=%u)\n",
                   static_cast<unsigned long long>(secs),
                   fydetab_vop_console_requested() ? 1u : 0u,
                   __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE),
                   native_legacy_pm_ordinal, native_legacy_pm_callbacks,
                   native_touch_hid_reports, native_usb_mouse_seq);
        }
    }
}

static void attachAppleDisplayObject(void *context, wait_result_t) {
    IOService *parent = static_cast<IOService *>(context);
    const OSReturn loaded = OSKextLoadKextWithIdentifier("com.apple.iokit.IOGraphicsFamily");
    OSObject *object = (loaded == kOSReturnSuccess || loaded == kOSKextReturnStartStopError)
                           ? OSMetaClass::allocClassWithName("AppleDisplay")
                           : nullptr;
    IOService *iodisp = OSDynamicCast(IOService, object);
    OSData *edid = OSDynamicCast(OSData, parent->getProperty("NativeDisplayEDID"));
    bool attached = false;
    if (iodisp && edid && edid->getLength() >= 12 && iodisp->init()) {
        const uint8_t *bytes = static_cast<const uint8_t *>(edid->getBytesNoCopy());
        iodisp->setProperty("IODisplayEDID", edid);
        iodisp->setProperty("DisplayVendorID", static_cast<unsigned long long>((bytes[8] << 8) | bytes[9]), 32);
        iodisp->setProperty("DisplayProductID", static_cast<unsigned long long>(bytes[10] | (bytes[11] << 8)), 32);
        iodisp->setName("NativeDisplay");
        attached = iodisp->attach(parent);
    }
    IOLog("FydetabDisplay: AppleDisplay (IODisplay) %s (kext %d)\n", attached ? "attached" : "not attached", static_cast<int>(loaded));
    OSSafeReleaseNULL(object);
    parent->release();
    thread_terminate(current_thread());
}

void native_legacy_display_probe(void) {
    if (native_legacy_stage) return;
    native_legacy_stage = 1;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return;
    native_legacy_display_static_init();
    native_gop_presenter_static_init();
    native_legacy_meta_status = OSMetaClass::postModLoad(handle);
    if (native_legacy_meta_status) return;
    PE_Video video = {};
    native_legacy_stage = 2;
    if (PE_current_console(&video) || !video.v_baseAddr || !video.v_width || !video.v_height || video.v_depth != 32 ||
        video.v_rotate || video.v_width > 16384 || video.v_height > 16384 || video.v_rowBytes < video.v_width * 4 ||
        video.v_rowBytes > UINT64_MAX / video.v_height) return;
    evb10_fb_base = video.v_baseAddr;
    evb10_fb_row = static_cast<uint32_t>(video.v_rowBytes);
    IOService *display = native_legacy_display_allocate();
    native_legacy_object = reinterpret_cast<uintptr_t>(display);
    if (!display) return;
    native_legacy_object_size = display->getMetaClass()->getClassSize();
    native_legacy_parent_match = (display->metaCast("IOMobileFramebufferLegacy") && display->metaCast("IOMobileFramebuffer") && display->metaCast("IOService"));
    native_legacy_stage = 3;
    native_legacy_init_result = display->init();
    unsigned phase = 1;
    PE_parse_boot_argn("offline-legacy-phase", &phase, sizeof(phase));
    if (native_legacy_init_result && (phase == 2 || phase == 3 || phase == 4)) {
        pendingLegacyDisplay = display;
        return;
    }
    native_legacy_stage = 7;
    display->release();
    native_legacy_released = 1;
    native_legacy_stage = 8;
}

void native_legacy_display_late_probe(void) {
    fydetab_software_aes_probe();
    native_keystore_probe();
    native_hid_input_probe();
    pipa_swpac_patcher_init();
    pipa_swpac_probe();
    fydetab_source_storage_probe();

    printf("fydetab: macOS b19.14 halt-policy=after-drain\n");
    unsigned eth = 1;
    PE_parse_boot_argn("fydetab-eth", &eth, sizeof(eth));
    if (eth) fydetab_ethernet_probe();

    if (&fydetab_power_start) fydetab_power_start();
    fydetab_bluetooth_start();
    // Initialize RK3588 VOP2 IOMMU (4 MiB contiguous page tables) BEFORE Mali's 1280 MiB pool
    // so VOP2 zero-copy direct scanout always secures unfragmented contiguous tables cleanly.
    if (&fydetab_vop_dpu_backend_init) (void)fydetab_vop_dpu_backend_init();
    mali_start();
    if (&rk3588_dvfs_start) rk3588_dvfs_start();
    if (&fydetab_audio_start) fydetab_audio_start();

    IOService *display = pendingLegacyDisplay;
    if (!display) return;
    pendingLegacyDisplay = nullptr;

    native_legacy_surface_status = OSKextLoadKextWithIdentifier("com.apple.iokit.IOSurface");
    OSDictionary *matching = IOService::nameMatching("IOSurfaceRoot");
    IOService *surface = matching ? IOService::waitForMatchingService(matching, 5000000000ULL) : nullptr;
    native_legacy_surface_found = surface != nullptr;
    OSSafeReleaseNULL(surface);
    OSSafeReleaseNULL(matching);

    PE_Video video = {};
    if (!native_legacy_surface_status && native_legacy_surface_found && !PE_current_console(&video) &&
        video.v_baseAddr && video.v_width && video.v_height && video.v_depth == 32 && !video.v_rotate &&
        video.v_width <= 16384 && video.v_height <= 16384 && video.v_rowBytes >= video.v_width * 4 &&
        video.v_rowBytes <= UINT64_MAX / video.v_height) {
        native_legacy_video_base = video.v_baseAddr;
        native_legacy_video_bytes = video.v_rowBytes * video.v_height;
        native_legacy_stage = 4;
        IOPlatformDevice *nub = new IOPlatformDevice;
        native_legacy_nub = reinterpret_cast<uintptr_t>(nub);
        bool nubAttached = false, nubStarted = false, attached = false, started = false, dtAttached = false;
        IORegistryEntry *displayTreeParent = nullptr;
        IOService *parent = IOService::getResourceService();
        IODeviceMemory *memory = IODeviceMemory::withRange(video.v_baseAddr, video.v_rowBytes * video.v_height);
        OSArray *ranges = OSArray::withCapacity(1);
        if (nub && memory && ranges && parent && nub->init()) {
            ranges->setObject(memory);
            nub->setDeviceMemory(ranges);
            nub->setName("NativeGOPFramebuffer");
            // Fydetab Duo 12.35" 1600x2560 panel: 244 PPI.
            const uint32_t dotsPerInch = 244;
            if (OSData *pitch = OSData::withBytes(&dotsPerInch, sizeof(dotsPerInch))) {
                nub->setProperty("dot-pitch", pitch);
                pitch->release();
            }
            const uint32_t nubRot = folioDisplayRotation();
            if (OSData *rotData = OSData::withBytes(&nubRot, sizeof(nubRot))) {
                nub->setProperty("display-rotation", rotData);
                rotData->release();
            }
            nubAttached = nub->attach(parent);
            if (nubAttached) nubStarted = nub->start(parent);
            if (nubStarted) {
                unsigned phase = 0;
                PE_parse_boot_argn("offline-legacy-phase", &phase, sizeof(phase));
                if (phase == 4) {
                    displayTreeParent = IORegistryEntry::fromPath("/arm-io", gIODTPlane);
                    const char type[] = "display-subsystem";
                    OSData *data = OSData::withBytes(type, sizeof(type));
                    if (displayTreeParent && data && nub->setProperty("device_type", data)) {
                        nub->setName("gop-display", gIODTPlane);
                        dtAttached = nub->attachToParent(displayTreeParent, gIODTPlane);
                    }
                    OSSafeReleaseNULL(data);
                    native_legacy_dt_attached = dtAttached;
                }
                if (phase == 3) {
                    IOService *presenter = native_gop_presenter_create();
                    bool presenterAttached = false;
                    if (presenter && presenter->init() && (presenterAttached = presenter->attach(nub)) && presenter->start(nub)) {
                        activeGOPPresenter = presenter;
                        activeGOPNub = nub;
                        nub = nullptr;
                        nubAttached = false;
                        nubStarted = false;
                    } else {
                        if (presenterAttached) presenter->detach(nub);
                        OSSafeReleaseNULL(presenter);
                    }
                } else {
                    SInt32 score = 0;
                    native_legacy_probe_match = (phase != 4 || dtAttached) && display->probe(nub, &score) == display;
                    if (native_legacy_probe_match) attached = display->attach(nub);
                    if (attached) {
                        native_legacy_stage = 5;
                        started = display->start(nub);
                        native_legacy_start_result = started;
                    }
                    if (started && phase == 4) {
                        activeLegacyDisplay = display;
                        activeGOPNub = nub;
                        native_legacy_stage = 10;
                        // 26C5035r IOMobileFramebufferLegacy power state fields (+8652/+8656).
                        unsigned char *base = reinterpret_cast<unsigned char *>(display);
                        uint32_t req = *reinterpret_cast<volatile uint32_t *>(base + 8652);
                        uint32_t pow = *reinterpret_cast<volatile uint32_t *>(base + 8656);
                        if (!req) *reinterpret_cast<volatile uint32_t *>(base + 8652) = 1;
                        if (!pow) *reinterpret_cast<volatile uint32_t *>(base + 8656) = 1;
                        __asm__ volatile("dsb ishst" ::: "memory");
                        IOLog("FydetabDisplay: power state req=%u->1 pow=%u->1 (26C5035r)\n", req, pow);
                        display->retain();
                        thread_t dt = nullptr;
                        if (kernel_thread_start(attachAppleDisplayObject, display, &dt) == KERN_SUCCESS) thread_deallocate(dt);
                        else display->release();
                        thread_t hb = nullptr;
                        if (kernel_thread_start(fydetabHeartbeatThread, nullptr, &hb) == KERN_SUCCESS) thread_deallocate(hb);
                        finishUnitScalePolicy(true);
                        OSSafeReleaseNULL(displayTreeParent);
                        return;
                    }
                }
            }
        }
        native_legacy_stage = 6;
        finishUnitScalePolicy(false);
        if (started) display->stop(nub);
        if (attached) display->detach(nub);
        if (dtAttached) nub->detachFromParent(displayTreeParent, gIODTPlane);
        if (nubStarted) nub->stop(parent);
        if (nubAttached) nub->detach(parent);
        OSSafeReleaseNULL(ranges);
        OSSafeReleaseNULL(memory);
        OSSafeReleaseNULL(nub);
        OSSafeReleaseNULL(displayTreeParent);
    }
    native_legacy_stage = 7;
    display->release();
    native_legacy_released = 1;
    native_legacy_stage = 8;
}
}
