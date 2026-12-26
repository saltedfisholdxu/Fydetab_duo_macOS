// SPDX-License-Identifier: BSD-2-Clause-Patent
// Real IONetworkingFamily IOEthernetController subclass (en0) for macOS 27.3 (26C5035r)
// on Fyde Innovations Fydetab Duo (RK3588S).
//
// Publishes IOBuiltin=true + valid IOMACAddress on boot so IOTimeSyncClockManager derives
// its TimeSync clock ID and never stalls WindowServer/QuartzCore startup. Exposes weak
// TX/MAC/link hooks ready for future AP6275P Wi-Fi integration.
#include <IOKit/IOLib.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOWorkLoop.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSKext.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <string.h>
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-anon-enum-enum-conversion"
#define __PRIVATE_SPI__
#include <IOKit/network/IOEthernetController.h>
#include <IOKit/network/IOEthernetInterface.h>
#include <IOKit/network/IONetworkMedium.h>
#pragma clang diagnostic pop

static_assert(sizeof(IOEthernetController) == FYDETAB_ETHERNET_CONTROLLER_SIZE, "IOEthernetController ABI size mismatch");
static_assert(sizeof(IOEthernetInterface) == FYDETAB_ETHERNET_INTERFACE_SIZE, "IOEthernetInterface ABI size mismatch");

extern "C" {
#include <sys/errno.h>
#include <sys/kpi_mbuf.h>
#include <net/kpi_interface.h>

int fydetab_wifi_tx_active(void) __attribute__((weak_import));
int fydetab_wifi_tx_mbuf(struct __mbuf *m) __attribute__((weak_import));
int fydetab_wifi_get_mac(uint8_t mac_out[6]) __attribute__((weak_import));
}

extern kmod_info_t g_kernel_kmod_info;
extern "C" void fydetab_ethernet_static_init(void) __asm__("__GLOBAL__sub_I_FydetabEthernet.cpp");

static volatile bool gRadio = false;

class FydetabWifiInterface : public IOEthernetInterface {
    OSDeclareDefaultStructors(FydetabWifiInterface)
public:
    IOReturn attachToDataLinkLayer(IOOptionBits options, void *parameter) override {
        const IOReturn result = IOEthernetInterface::attachToDataLinkLayer(options, parameter);
        if (result == kIOReturnSuccess) {
            char name[16];
            snprintf(name, sizeof(name), "%s%u", getNamePrefix(), getUnitNumber());
            setProperty("IOInterfaceName", name);
        }
        return result;
    }
};

OSDefineMetaClassAndStructors(FydetabWifiInterface, IOEthernetInterface)

class FydetabEthernetController : public IOEthernetController {
    OSDeclareDefaultStructors(FydetabEthernetController)
private:
    IOWorkLoop *fWorkLoop = nullptr;
    IONetworkInterface *fIface = nullptr;
    bool fEnabled = false;
    bool fLinkUp = false;
    UInt64 fSpeedBps = 0;
    const IONetworkMedium *fMedium = nullptr;
public:
    IONetworkInterface *createInterface() override;
    bool createWorkLoop() override;
    IOWorkLoop *getWorkLoop() const override;
    bool start(IOService *provider) override;
    void free() override;
    UInt32 getFeatures() const override { return kIONetworkFeatureNoBSDWait; }
    UInt32 outputPacket(__mbuf *m, void *param) override;
    const OSString *newVendorString() const override;
    const OSString *newModelString() const override;
    IOReturn enable(IONetworkInterface *netif) override;
    IOReturn disable(IONetworkInterface *netif) override;
    IOReturn getHardwareAddress(IOEthernetAddress *addrP) override;
    IOReturn setMulticastMode(bool active) override;
    IOReturn setMulticastList(IOEthernetAddress *addrs, UInt32 count) override;
    IOReturn setPromiscuousMode(bool active) override;

    void deliverRxMbuf(__mbuf *m, UInt32 len);
    void flushRx();
    void updateLink(bool up, UInt64 speedBps);
    void updateMacProperty(const uint8_t mac[6]);
    IONetworkInterface *iface() const { return fIface; }
};

OSDefineMetaClassAndStructors(FydetabEthernetController, IOEthernetController)

namespace {
FydetabEthernetController *gEthCtrl = nullptr;
uint8_t gEthMac[6] = { 0x02, 0xfd, 0x35, 0x88, 0x00, 0x01 };
volatile uint32_t gEthRxEnqueued = 0;
volatile uint32_t gEthRxDropped = 0;
}  // namespace

bool FydetabEthernetController::createWorkLoop() {
    if (!fWorkLoop) fWorkLoop = IOWorkLoop::workLoop();
    return fWorkLoop != nullptr;
}

IONetworkInterface *FydetabEthernetController::createInterface() {
    FydetabWifiInterface *made = OSTypeAlloc(FydetabWifiInterface);
    if (made && !made->init(this)) OSSafeReleaseNULL(made);
    return made;
}

IOWorkLoop *FydetabEthernetController::getWorkLoop() const {
    return fWorkLoop;
}

bool FydetabEthernetController::start(IOService *provider) {
    if (!IOEthernetController::start(provider)) {
        IOLog("FydetabEthernet: IOEthernetController::start failed\n");
        return false;
    }
    uint8_t wifiMac[6];
    if (&fydetab_wifi_get_mac && fydetab_wifi_get_mac(wifiMac) == 0) {
        memcpy(gEthMac, wifiMac, sizeof(gEthMac));
    }
    setProperty("IOBuiltin", kOSBooleanTrue);
    setProperty("IOPrimaryInterface", kOSBooleanTrue);
    updateMacProperty(gEthMac);

    if (OSDictionary *media = OSDictionary::withCapacity(1)) {
        IONetworkMedium *any = IONetworkMedium::medium(IOMediumType(kIOMediumEthernetAuto), 1000ULL * 1000 * 1000);
        if (any && IONetworkMedium::addMedium(media, any) && publishMediumDictionary(media)) {
            fMedium = IONetworkMedium::getMediumWithType(getMediumDictionary(), any->getType());
        }
        OSSafeReleaseNULL(any);
        media->release();
    }
    if (!fMedium || !setSelectedMedium(fMedium)) {
        IOLog("FydetabEthernet: failed to select medium\n");
        return false;
    }
    if (!attachInterface(&fIface, false) || !fIface) {
        IOLog("FydetabEthernet: attachInterface failed\n");
        return false;
    }
    fIface->setProperty("IOBuiltin", kOSBooleanTrue);
    fIface->setProperty("IOPrimaryInterface", kOSBooleanTrue);
    fIface->registerService();
    registerService();
    gEthCtrl = this;
    IOLog("FydetabEthernet: attached en0 %p (MAC %02x:%02x:%02x:%02x:%02x:%02x, IOBuiltin=true)\n",
          fIface, gEthMac[0], gEthMac[1], gEthMac[2], gEthMac[3], gEthMac[4], gEthMac[5]);
    return true;
}

void FydetabEthernetController::free() {
    if (gEthCtrl == this) gEthCtrl = nullptr;
    OSSafeReleaseNULL(fIface);
    OSSafeReleaseNULL(fWorkLoop);
    IOEthernetController::free();
}

UInt32 FydetabEthernetController::outputPacket(__mbuf *m, void *param) {
    (void)param;
    if (!m) return 0;
    if (&fydetab_wifi_tx_active && &fydetab_wifi_tx_mbuf && fydetab_wifi_tx_active()) {
        int rc = fydetab_wifi_tx_mbuf(m);
        if (rc == 0) return 0;
        freePacket(m, 0);
        return static_cast<UInt32>(rc < 0 ? -rc : ENOBUFS);
    }
    freePacket(m, 0);
    return ENOBUFS;
}

const OSString *FydetabEthernetController::newVendorString() const {
    return OSString::withCString("Fyde Innovations");
}

const OSString *FydetabEthernetController::newModelString() const {
    return OSString::withCString("Fydetab Duo Network Controller");
}

IOReturn FydetabEthernetController::enable(IONetworkInterface *netif) {
    (void)netif;
    fEnabled = true;
    if (!gRadio) setLinkStatus(kIONetworkLinkValid | kIONetworkLinkActive, fMedium, 1000000000ULL, nullptr);
    else updateLink(fLinkUp, fSpeedBps);
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::disable(IONetworkInterface *netif) {
    (void)netif;
    fEnabled = false;
    setLinkStatus(kIONetworkLinkValid, nullptr, 0, nullptr);
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::getHardwareAddress(IOEthernetAddress *addrP) {
    if (!addrP) return kIOReturnBadArgument;
    memcpy(addrP->bytes, gEthMac, sizeof(gEthMac));
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::setMulticastMode(bool) { return kIOReturnSuccess; }
IOReturn FydetabEthernetController::setMulticastList(IOEthernetAddress *, UInt32) { return kIOReturnSuccess; }
IOReturn FydetabEthernetController::setPromiscuousMode(bool) { return kIOReturnSuccess; }

void FydetabEthernetController::deliverRxMbuf(__mbuf *m, UInt32 len) {
    if (!m) return;
    if (!fEnabled || !fIface) {
        mbuf_freem(m);
        __atomic_fetch_add(&gEthRxDropped, 1u, __ATOMIC_RELAXED);
        return;
    }
    (void)fIface->inputPacket(m, len, IONetworkInterface::kInputOptionQueuePacket);
    __atomic_fetch_add(&gEthRxEnqueued, 1u, __ATOMIC_RELAXED);
}

void FydetabEthernetController::flushRx() {
    if (fEnabled && fIface) (void)fIface->flushInputQueue();
}

void FydetabEthernetController::updateLink(bool up, UInt64 speedBps) {
    fLinkUp = up;
    fSpeedBps = speedBps;
    if (!fEnabled) return;
    UInt32 flags = up ? (kIONetworkLinkValid | kIONetworkLinkActive) : kIONetworkLinkValid;
    setLinkStatus(flags, fMedium, up ? (speedBps ? speedBps : 150000000ULL) : 0ULL, nullptr);
}

void FydetabEthernetController::updateMacProperty(const uint8_t mac[6]) {
    if (OSData *macData = OSData::withBytes(mac, 6u)) {
        setProperty("IOMACAddress", macData);
        macData->release();
    }
}

extern "C" void fydetab_eth_rx_frame(const uint8_t *eth, size_t len) {
    FydetabEthernetController *ctrl = gEthCtrl;
    if (!ctrl || !eth || len < 14u || len > 2048u) return;
    mbuf_t m = nullptr;
    unsigned int maxchunks = 1u;
    if (mbuf_allocpacket(MBUF_DONTWAIT, len, &maxchunks, &m) != 0 || !m) {
        __atomic_fetch_add(&gEthRxDropped, 1u, __ATOMIC_RELAXED);
        return;
    }
    if (mbuf_copyback(m, 0, len, eth, MBUF_DONTWAIT) != 0) {
        mbuf_freem(m);
        __atomic_fetch_add(&gEthRxDropped, 1u, __ATOMIC_RELAXED);
        return;
    }
    mbuf_pkthdr_setlen(m, len);
    ctrl->deliverRxMbuf(m, static_cast<UInt32>(len));
}

extern "C" void fydetab_eth_rx_flush(void) {
    if (FydetabEthernetController *ctrl = gEthCtrl) ctrl->flushRx();
}

extern "C" void fydetab_eth_set_link(int up, uint64_t speed_bps) {
    __atomic_store_n(&gRadio, true, __ATOMIC_RELEASE);
    if (FydetabEthernetController *ctrl = gEthCtrl) ctrl->updateLink(up != 0, speed_bps);
}

extern "C" void fydetab_ethernet_probe(void) {
    static bool started = false;
    if (started) return;
    started = true;
    const kern_return_t kext = OSKextLoadKextWithIdentifier("com.apple.iokit.IONetworkingFamily");
    if (kext) {
        IOLog("FydetabEthernet: IONetworkingFamily load failed: 0x%x\n", (unsigned)kext);
        return;
    }
    const OSSymbol *sym = OSSymbol::withCString("IOEthernetController");
    const OSMetaClass *parent = sym ? OSMetaClass::getMetaClassWithName(sym) : nullptr;
    OSSafeReleaseNULL(sym);
    if (!parent || parent->getClassSize() != FYDETAB_ETHERNET_CONTROLLER_SIZE) {
        IOLog("FydetabEthernet: IOEthernetController missing or size mismatch (%u)\n",
              parent ? (unsigned)parent->getClassSize() : 0u);
        return;
    }
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return;
    fydetab_ethernet_static_init();
    if (OSMetaClass::postModLoad(handle)) {
        IOLog("FydetabEthernet: postModLoad failed\n");
        return;
    }
    FydetabEthernetController *ctrl = new FydetabEthernetController;
    IOService *platform = IOService::getPlatform();
    if (!ctrl || !platform || !ctrl->init(nullptr) || !ctrl->attach(platform) || !ctrl->start(platform)) {
        IOLog("FydetabEthernet: controller start failed\n");
        if (ctrl) {
            if (platform) ctrl->detach(platform);
            ctrl->release();
        }
        return;
    }
    IOLog("FydetabEthernet: en0 controller started cleanly\n");
}
