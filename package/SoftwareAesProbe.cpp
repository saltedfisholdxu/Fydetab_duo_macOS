// SPDX-License-Identifier: BSD-2-Clause-Patent
// macOS 27.3 (26C5035r): registers UniXNU's software AES-CBC provider (NativeAES,
// subclassing IOCryptoAcceleratorFamily::IOAESAccelerator) so AppleImage4 finishes
// matching /defaults and IOKit goes quiet for WindowServer/TimeSync.
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <kern/thread.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSMetaClass.h>

extern kmod_info_t g_kernel_kmod_info;
extern "C" void native_aes_static_init(void) __asm__("__GLOBAL__sub_I_NativeAES.cpp");
extern "C" volatile int fydetab_software_aes_state = 0;

namespace {

void fail(int step) {
    fydetab_software_aes_state = -step;
    IOLog("SoftwareAES: not started (%d)\n", -step);
    thread_terminate(current_thread());
}

void worker(void *, wait_result_t) {
    const OSReturn loaded = OSKextLoadKextWithIdentifier("com.apple.iokit.IOCryptoAcceleratorFamily");
    if (loaded != kOSReturnSuccess && loaded != kOSKextReturnStartStopError) fail(1);
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) fail(2);
    native_aes_static_init();
    if (OSMetaClass::postModLoad(handle)) fail(3);
    OSObject *object = OSMetaClass::allocClassWithName("NativeAES");
    IOService *aes = OSDynamicCast(IOService, object);
    IOService *parent = IOService::getResourceService();
    if (!aes || !parent || !aes->init()) { OSSafeReleaseNULL(object); fail(4); }
    if (!aes->attach(parent)) { aes->release(); fail(5); }
    if (!aes->start(parent)) { aes->detach(parent); aes->release(); fail(6); }
    aes->release();
    fydetab_software_aes_state = 1;
    IOLog("SoftwareAES: IOAESAccelerator registered\n");
    thread_terminate(current_thread());
}

}  // namespace

extern "C" void fydetab_software_aes_probe(void) {
    thread_t thread = nullptr;
    if (kernel_thread_start(worker, nullptr, &thread) == KERN_SUCCESS) thread_deallocate(thread);
    else fydetab_software_aes_state = -7;
}
