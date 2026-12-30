// SPDX-License-Identifier: BSD-2-Clause-Patent
// AppleKeyStoreState software keybag probe for Fydetab Duo macOS 27.3.
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <kern/clock.h>
#include <libkern/OSAtomic.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSKext.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>
#if defined(KERNEL) && __has_include("NativeKeyStoreIdentityFile.h")
#include "NativeKeyStoreIdentityFile.h"
#define FYDETAB_HAVE_AKS_IDENTITY_FILE 1
#endif
#if defined(KERNEL) && __has_include("NativeKeyStoreKeybagFile.h")
#include "NativeKeyStoreKeybagFile.h"
#define FYDETAB_HAVE_AKS_KEYBAG_FILE 1
#endif

extern kmod_info_t g_kernel_kmod_info;
#if defined(FYDETAB_HAVE_AKS_IDENTITY_FILE) || defined(FYDETAB_HAVE_AKS_KEYBAG_FILE)
extern "C" volatile dev_t native_owner_data_device __attribute__((weak_import));
extern "C" volatile int native_owner_data_stage __attribute__((weak_import));
extern "C" volatile int native_owner_data_status __attribute__((weak_import));
#endif
extern "C" int32_t native_aks_keybag_load_slots(const uint8_t *slot0, const uint8_t *slot1) __attribute__((weak_import));
extern "C" void native_keyevents_static_init(void) __asm__("__GLOBAL__sub_I_NativeKeyStoreEvents.cpp");
extern "C" IOService *native_keyevents_allocate(void);

extern "C" {
volatile uint32_t native_keyevents_stage = 0, native_keyevents_refused_opens = 0;
volatile int native_keyevents_status = -1;
volatile uint64_t native_keyevents_service = 0;
volatile uint32_t native_aks_opens = 0, native_aks_calls = 0;
volatile uint32_t native_keystore_stage = 0, native_keystore_class_size = 0;
volatile int native_keystore_load_status = -1;
volatile uint64_t native_keystore_service = 0;

void native_keyevents_open_refused(void) {
    native_keyevents_refused_opens = native_keyevents_refused_opens + 1;
}

bool native_aks_state_enabled(void) {
    static int cached = -1;
    if (cached < 0) {
        unsigned value = 0;
        if (PE_parse_boot_argn("aks", &value, sizeof(value))) cached = (value == 1) ? 1 : 0;
        else if (PE_parse_boot_argn("sheng-aks", &value, sizeof(value))) cached = (value == 1) ? 1 : 0;
        else cached = 0;
    }
    return cached == 1;
}

uint32_t native_aks_lock_state(void) {
    static int cached = -1;
    if (cached < 0) {
        unsigned value = 0;
        if (PE_parse_boot_argn("aks-sls", &value, sizeof(value)) && value <= 7) cached = static_cast<int>(value);
        else if (PE_parse_boot_argn("sheng-aks-sls", &value, sizeof(value)) && value <= 7) cached = static_cast<int>(value);
        else cached = 0;
    }
    return static_cast<uint32_t>(cached);
}

int native_aks_ref_key_enabled(void) {
    static int cached = -2;
    if (cached == -2) {
        unsigned value = 0;
        if (PE_parse_boot_argn("aks-refkey", &value, sizeof(value)) ||
            PE_parse_boot_argn("aks-ref-key", &value, sizeof(value))) {
            cached = value != 0 ? 1 : 0;
        } else {
            cached = -1; // Defer to NativeKeyStoreEvents XNU_TARGET_OS_OSX default (false)
        }
    }
    return cached;
}

int native_aks_keybag_enabled(void) {
    static int cached = -2;
    if (cached == -2) {
        unsigned value = 0;
        cached = (PE_parse_boot_argn("aks-keybag", &value, sizeof(value)) && value != 0) ? 1 : 0;
    }
    return cached;
}

int native_aks_passcode_reset(void) {
    static int cached = -2;
    if (cached == -2) {
        unsigned value = 0;
        cached = (PE_parse_boot_argn("passcode-reset", &value, sizeof(value)) && value != 0) ? 1 : 0;
    }
    return cached;
}

#ifdef FYDETAB_HAVE_AKS_KEYBAG_FILE
static IOLock *volatile gKeybagLock = nullptr;
static IOLock *keybag_lock_get(void) {
    IOLock *lk = __atomic_load_n(&gKeybagLock, __ATOMIC_ACQUIRE);
    if (!lk) {
        IOLock *created = IOLockAlloc();
        if (!created) return nullptr;
        IOLock *expected = nullptr;
        if (__atomic_compare_exchange_n(&gKeybagLock, &expected, created, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) lk = created;
        else { IOLockFree(created); lk = expected; }
    }
    return lk;
}

static bool keybag_data_ready(void) {
    return &native_owner_data_device && &native_owner_data_stage && &native_owner_data_status &&
           native_owner_data_stage >= 4 && native_owner_data_status == 0 && native_owner_data_device != NODEV;
}

void native_aks_keybag_lock(void) { if (IOLock *lk = keybag_lock_get()) IOLockLock(lk); }
void native_aks_keybag_unlock(void) { if (IOLock *lk = __atomic_load_n(&gKeybagLock, __ATOMIC_ACQUIRE)) IOLockUnlock(lk); }

extern "C" int fydetab_xnu_copyin(uint64_t uaddr, void *kaddr, size_t len) __asm__("_copyin") __attribute__((weak_import));
int native_aks_keybag_copyin(uint64_t uaddr, void *dst, size_t len) {
    if (!dst || len == 0) return 0;
    if (!&fydetab_xnu_copyin) return 14;
    return fydetab_xnu_copyin(uaddr, dst, len);
}

uint64_t native_aks_keybag_now_seconds(void) {
    clock_sec_t sec = 0;
    clock_nsec_t nsec = 0;
    clock_get_system_nanotime(&sec, &nsec);
    return static_cast<uint64_t>(sec);
}

void *native_aks_keybag_alloc_scratch(size_t bytes) {
    if (!bytes || bytes > (32u * 1024u * 1024u)) return nullptr;
    return IOMallocData(bytes);
}

void native_aks_keybag_free_scratch(void *ptr, size_t bytes) {
    if (!ptr) return;
    if (bytes) {
        volatile uint8_t *p = static_cast<volatile uint8_t *>(ptr);
        for (size_t i = 0; i < bytes; ++i) p[i] = 0;
    }
    IOFreeData(ptr, bytes);
}

bool native_aks_keybag_write_slot(uint32_t slotIndex, const uint8_t slotData[4096]) {
    if (!keybag_data_ready() || !slotData || slotIndex > 1u) return false;
    return unixnu::aks_keybag_file::writeSlot(native_owner_data_device, slotIndex, slotData) == 0;
}

static void native_aks_keybag_try_load(void) {
    static volatile uint32_t gKeybagLoaded = 0;
    if (__atomic_load_n(&gKeybagLoaded, __ATOMIC_ACQUIRE) != 0) return;
    if (native_aks_keybag_enabled() <= 0 || !&native_aks_keybag_load_slots || !keybag_data_ready()) return;
    uint32_t expected = 0;
    if (!__atomic_compare_exchange_n(&gKeybagLoaded, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;
    constexpr size_t kDual = unixnu::aks_keybag::kDualSlotBytes;
    uint8_t *buf = static_cast<uint8_t *>(IOMallocData(kDual));
    if (!buf) { __atomic_store_n(&gKeybagLoaded, 0u, __ATOMIC_RELEASE); return; }
    memset(buf, 0, kDual);
    int err = unixnu::aks_keybag_file::loadDualSlots(native_owner_data_device, buf);
    if (err == 0 || err == ENOENT) (void)native_aks_keybag_load_slots(buf, buf + unixnu::aks_keybag::kSlotSize);
    else __atomic_store_n(&gKeybagLoaded, 2u, __ATOMIC_RELEASE);
    native_aks_keybag_free_scratch(buf, kDual);
}
#endif

size_t native_aks_device_id(uint8_t *out, size_t capacity) {
    if (!out || capacity < 8) return 0;
#ifdef FYDETAB_HAVE_AKS_IDENTITY_FILE
    unsigned mode = 0;
    if (PE_parse_boot_argn("aks-data-identity", &mode, sizeof(mode)) && mode >= 1 &&
        &native_owner_data_device && &native_owner_data_stage && &native_owner_data_status &&
        native_owner_data_stage >= 4 && native_owner_data_status == 0 && native_owner_data_device != NODEV) {
        static uint8_t cachedId[32];
        static size_t cachedLen = 0;
        if (cachedLen == 0) {
            uint8_t idBuf[32] = {};
            if (unixnu::aks_identity::loadOrCreateDataIdentity(native_owner_data_device, idBuf, mode >= 2) == 0) {
                memcpy(cachedId, idBuf, sizeof(idBuf));
                cachedLen = sizeof(idBuf);
            }
        }
        if (cachedLen > 0) {
            const size_t n = cachedLen < capacity ? cachedLen : capacity;
            memcpy(out, cachedId, n);
            return n;
        }
    }
#endif
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    if (!chosen) return 0;
    OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));
    size_t n = 0;
    if (id && id->getLength() > 0) {
        n = id->getLength() < capacity ? id->getLength() : capacity;
        memcpy(out, id->getBytesNoCopy(), n);
    }
    chosen->release();
    return n;
}

void native_aks_opened(void) {
    __atomic_add_fetch(&native_aks_opens, 1u, __ATOMIC_RELAXED);
#ifdef FYDETAB_HAVE_AKS_KEYBAG_FILE
    native_aks_keybag_try_load();
#endif
}

void native_aks_call(uint32_t, int32_t) {
    __atomic_add_fetch(&native_aks_calls, 1u, __ATOMIC_RELAXED);
}

void native_aks_call_detail(uint32_t, uint32_t, uint64_t, int32_t) {}
// Return -1 to defer to NativeKeyStoreEvents XNU_TARGET_OS_OSX defaults (true) for macOS loginwindow / LocalAuthentication.
int native_aks_per_user_not_found(void) { return -1; }
int native_aks_soft_screen_lock(void) { return -1; }

static void native_keyevents_probe(void) {
    unsigned enabled = 0, original = 0, persist = 0;
    if (!PE_parse_boot_argn("offline-key-events", &enabled, sizeof(enabled)) || enabled != 1 || native_keyevents_stage) return;
    native_keyevents_stage = 1;
    PE_parse_boot_argn("offline-keystore", &original, sizeof(original));
    PE_parse_boot_argn("sheng-data-persist", &persist, sizeof(persist));
    native_keyevents_status = kIOReturnNotPermitted;
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    if (!chosen) { native_keyevents_status = kIOReturnNoDevice; return; }
    OSData *data = OSDynamicCast(OSData, chosen->getProperty("ephemeral-storage"));
    uint32_t ephemeral = 0;
    if (data && data->getLength() == sizeof(ephemeral)) memcpy(&ephemeral, data->getBytesNoCopy(), sizeof(ephemeral));
    OSSafeReleaseNULL(chosen);
    if ((ephemeral != 1 && persist == 0) || original) return;
    const OSSymbol *name = OSSymbol::withCString("AppleKeyStore");
    const bool absent = name && !OSMetaClass::getMetaClassWithName(name);
    OSSafeReleaseNULL(name);
    if (!absent) return;
    IOService *provider = IOService::getResourceService();
    if (!provider) return;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return;
    native_keyevents_static_init();
    native_keyevents_status = OSMetaClass::postModLoad(handle);
    if (native_keyevents_status) return;
    native_keyevents_stage = 2;
    IOService *service = native_keyevents_allocate();
    bool initialized = service && service->init();
    bool attached = initialized && service->attach(provider);
    bool started = attached && service->start(provider);
    if (!started) {
        if (attached) service->detach(provider);
        OSSafeReleaseNULL(service);
        native_keyevents_status = kIOReturnError;
        return;
    }
    native_keyevents_service = reinterpret_cast<uintptr_t>(service);
    native_keyevents_status = kIOReturnSuccess;
    native_keyevents_stage = 3;
}

void native_keystore_probe(void) {
    native_keyevents_probe();
    unsigned enabled = 0;
    if (!PE_parse_boot_argn("offline-keystore", &enabled, sizeof(enabled)) || enabled != 1 || native_keystore_stage) return;
    native_keystore_stage = 1;
    native_keystore_load_status = OSKext::loadKextWithIdentifier(
        "com.apple.driver.AppleSEPKeyStore", true, false, kOSKextExcludeNone, kOSKextExcludeNone, nullptr);
    native_keystore_stage = 2;
    if (!native_keystore_load_status) {
        OSDictionary *matching = IOService::serviceMatching("AppleKeyStore");
        IOService *service = matching ? IOService::waitForMatchingService(matching, 5000000000ULL) : nullptr;
        native_keystore_service = reinterpret_cast<uintptr_t>(service);
        if (service) native_keystore_class_size = service->getMetaClass()->getClassSize();
        OSSafeReleaseNULL(service);
        OSSafeReleaseNULL(matching);
    }
    native_keystore_stage = 3;
}
}
