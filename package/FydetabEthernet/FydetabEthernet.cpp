// SPDX-License-Identifier: BSD-2-Clause-Patent
// Real IONetworkingFamily IOEthernetController subclass (en0) for macOS 27.3 (26C5035r)
// on Fyde Innovations Fydetab Duo (RK3588S).
//
// Publishes IOBuiltin=true + valid IOMACAddress on boot so IOTimeSyncClockManager derives
// its TimeSync clock ID and never stalls WindowServer/QuartzCore startup. AP6275P
// attaches asynchronously to that very same interface. Carrier follows association.
#include "../FydetabWifi/FydetabWifiControl.h"
#include <IOKit/IOKitKeysPrivate.h>
#include <IOKit/IOUserClient.h>
#include <kern/task.h>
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

void fydetab_wifi_start(void);
}

extern kmod_info_t g_kernel_kmod_info;
extern "C" void fydetab_ethernet_static_init(void) __asm__("__GLOBAL__sub_I_FydetabEthernet.cpp");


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
    uint32_t fAssocGen = 0;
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
    IOReturn setProperties(OSObject *properties) override;
    void updateLink(bool up);
    void refreshLink();
    void updateMacProperty(const uint8_t mac[6]);
    IONetworkInterface *iface() const { return fIface; }
};

OSDefineMetaClassAndStructors(FydetabEthernetController, IOEthernetController)

namespace {
FydetabEthernetController *gEthCtrl = nullptr;
// Initial, locally administered address for early TimeSync enumeration.
uint64_t gEthMac = 0x01008835fd02ULL;
volatile uint32_t gEthRxEnqueued = 0;
volatile uint32_t gEthRxDropped = 0; // link or interface down
volatile uint32_t gEthRxInvalid = 0;
volatile uint32_t gEthRxNoBuf = 0;
volatile uint32_t gEthTxAccepted = 0;
volatile uint32_t gEthTxRefused = 0;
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
    const uint64_t initial = __atomic_load_n(&gEthMac, __ATOMIC_ACQUIRE);
    setProperty(FY_WIFI_STATE, static_cast<unsigned long long>(NW_STA_OFF), 32);
    setProperty(FY_WIFI_RESULT, static_cast<unsigned long long>(NW_RES_OK), 32);
    setProperty(FY_WIFI_COUNT, static_cast<unsigned long long>(0), 32);
    setProperty(FY_WIFI_ASSOC_GEN, static_cast<unsigned long long>(0), 32);
    setProperty("IOBuiltin", kOSBooleanTrue);
    setProperty("IOPrimaryInterface", kOSBooleanTrue);
    updateMacProperty(reinterpret_cast<const uint8_t *>(&initial));

    if (OSDictionary *media = OSDictionary::withCapacity(1)) {
        IONetworkMedium *any = IONetworkMedium::medium(IOMediumType(kIOMediumEthernetAuto), 0ULL);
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
    refreshLink();
    IOLog("FydetabEthernet: attached en0 IOBuiltin, awaiting AP6275P\n");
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
    if (!m) return EINVAL;
    UInt32 error = ENETDOWN;
    if (__atomic_load_n(&fEnabled, __ATOMIC_ACQUIRE) && __atomic_load_n(&fLinkUp, __ATOMIC_ACQUIRE)) {
        // The mbuf may be chained. nw_wifi_tx copies before returning and never owns it.
        uint8_t frame[1600];
        const size_t len = mbuf_pkthdr_len(m);
        if (len < 14 || len > sizeof(frame)) error = EMSGSIZE;
        else if (mbuf_copydata(m, 0, len, frame)) error = EINVAL;
        else error = nw_wifi_tx(frame, len) ? ENOBUFS : 0;
    }
    __atomic_fetch_add(error ? &gEthTxRefused : &gEthTxAccepted, 1u, __ATOMIC_RELAXED);
    freePacket(m, 0);
    return error;
}

const OSString *FydetabEthernetController::newVendorString() const {
    return OSString::withCString("Fyde Innovations");
}

const OSString *FydetabEthernetController::newModelString() const {
    return OSString::withCString("Fydetab Duo AP6275P");
}

IOReturn FydetabEthernetController::enable(IONetworkInterface *netif) {
    (void)netif;
    __atomic_store_n(&fEnabled, true, __ATOMIC_RELEASE);
    IOLog("FydetabEthernet: BSD interface enabled\n");
    refreshLink();
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::disable(IONetworkInterface *netif) {
    (void)netif;
    __atomic_store_n(&fEnabled, false, __ATOMIC_RELEASE);
    IOLog("FydetabEthernet: BSD interface disabled\n");
    setLinkStatus(kIONetworkLinkValid, nullptr, 0, nullptr);
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::getHardwareAddress(IOEthernetAddress *addrP) {
    if (!addrP) return kIOReturnBadArgument;
    const uint64_t address = __atomic_load_n(&gEthMac, __ATOMIC_ACQUIRE);
    memcpy(addrP->bytes, &address, sizeof(addrP->bytes));
    return kIOReturnSuccess;
}

IOReturn FydetabEthernetController::setMulticastMode(bool) { return kIOReturnSuccess; }
IOReturn FydetabEthernetController::setMulticastList(IOEthernetAddress *, UInt32) { return kIOReturnSuccess; }
IOReturn FydetabEthernetController::setPromiscuousMode(bool) { return kIOReturnSuccess; }

void FydetabEthernetController::deliverRxMbuf(__mbuf *m, UInt32 len) {
    if (!m) return;
    if (!__atomic_load_n(&fEnabled, __ATOMIC_ACQUIRE) || !fIface || !fIface->getIfnet() ||
        !__atomic_load_n(&fLinkUp, __ATOMIC_ACQUIRE)) {
        mbuf_freem(m);
        __atomic_fetch_add(&gEthRxDropped, 1u, __ATOMIC_RELAXED);
        return;
    }
    // Push directly. The firmware can go idle after a single DHCP or ARP reply.
    (void)fIface->inputPacket(m, len, 0);
    __atomic_fetch_add(&gEthRxEnqueued, 1u, __ATOMIC_RELAXED);
}

void FydetabEthernetController::refreshLink() {
    // The carrier event can be needed to make configd bring up the BSD
    // interface in the first place. TX and RX still require enable().
    const bool up = __atomic_load_n(&fLinkUp, __ATOMIC_ACQUIRE);
    setLinkStatus(up ? kIONetworkLinkValid | kIONetworkLinkActive : kIONetworkLinkValid,
                  up ? fMedium : nullptr, 0, nullptr);
}

void FydetabEthernetController::updateLink(bool up) {
    if (__atomic_exchange_n(&fLinkUp, up, __ATOMIC_ACQ_REL) == up) return;
    if (up) setProperty(FY_WIFI_ASSOC_GEN, static_cast<unsigned long long>(++fAssocGen), 32);
    refreshLink();
    IOLog("FydetabEthernet: AP6275P carrier %s enabled=%u\n", up ? "up" : "down",
          static_cast<unsigned>(__atomic_load_n(&fEnabled, __ATOMIC_ACQUIRE)));
}

// USB is optional on diagnostic builds. This call only arms a fixed,
// non-renewable window of aggregate Control delivery checks.
extern "C" void fydetab_kbd_session(int) __attribute__((weak_import));
static void beginKeyboardCheck() {
    if (&fydetab_kbd_session) fydetab_kbd_session(1);
}

extern "C" void fydetab_hid_screen_aspect(unsigned) __attribute__((weak_import));
extern "C" IOReturn fydetab_brightness_set(IOService *, unsigned) __attribute__((weak_import));

// The board probe starts this retained singleton synchronously before power.
extern "C" IOService *fydetab_brightness_controller(void) { return gEthCtrl; }

IOReturn FydetabEthernetController::setProperties(OSObject *properties) {
    OSDictionary *dict = OSDynamicCast(OSDictionary, properties);
    if (!dict || dict->getCount() != 1) return kIOReturnBadArgument;
    task_t task = current_task();
    const bool root = IOUserClient::clientHasPrivilege(task, kIOClientPrivilegeAdministrator) == kIOReturnSuccess;
    if (!root && !FydetabWifiCanControl(root,
            IOUserClient::clientHasPrivilege(task, kIOClientPrivilegeConsoleUser) == kIOReturnSuccess,
            IOUserClient::clientHasPrivilege(task, kIOClientPrivilegeConsoleSession) == kIOReturnSuccess))
        return kIOReturnNotPrivileged;

    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabBrightness"))) {
        const uint64_t percent = n->unsigned64BitValue();
        if (n->numberOfBits() != 32 || percent < 10 || percent > 100) return kIOReturnBadArgument;
        if (!&fydetab_brightness_set) return kIOReturnNotReady;
        return fydetab_brightness_set(this, static_cast<unsigned>(percent));
    }
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabDesktopStatus"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() > 0xffffu) return kIOReturnBadArgument;
        static unsigned reports;
        unsigned seen = __atomic_load_n(&reports, __ATOMIC_RELAXED);
        while (seen < 16) {
            if (__atomic_compare_exchange_n(&reports, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                if (n->unsigned32BitValue() & (1u << 12)) beginKeyboardCheck(); // FyTerminalRequested
                printf("fydetab: desktop state=%#x\n", n->unsigned32BitValue());
                break;
            }
        }
        return kIOReturnSuccess;
    }
    if (OSNumber *m = OSDynamicCast(OSNumber, dict->getObject("FydetabMenuDiag"))) {
        if ((m->numberOfBits() != 32 && m->numberOfBits() != 64) ||
            m->unsigned64BitValue() > 0x00ffffffffffffffULL) return kIOReturnBadArgument;
        static unsigned diagReports;
        unsigned seen = __atomic_load_n(&diagReports, __ATOMIC_RELAXED);
        while (seen < 16) {
            if (__atomic_compare_exchange_n(&diagReports, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                const uint64_t v = m->unsigned64BitValue();
                printf("fydetab: menu-diag k1=%u en=%u bs=%u k2=%u fb=%u fbk=%u ex=%u\n",
                       static_cast<unsigned>(v & 0xffu),
                       static_cast<unsigned>((v >> 8) & 0xffu),
                       static_cast<unsigned>((v >> 16) & 0xffu),
                       static_cast<unsigned>((v >> 32) & 0xffu),
                       static_cast<unsigned>((v >> 24) & 0xffu),
                       static_cast<unsigned>((v >> 40) & 0xffu),
                       static_cast<unsigned>((v >> 48) & 0xffu));
                break;
            }
        }
        return kIOReturnSuccess;
    }

    // A separate bounded budget keeps display probes out of the 16 power/menu transitions.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabConsoleStage"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() >= 15) return kIOReturnBadArgument;
        static unsigned reported;
        const unsigned stage = n->unsigned32BitValue();
        const unsigned bit = 1u << stage;
        if (!(__atomic_fetch_or(&reported, bit, __ATOMIC_RELAXED) & bit)) {
            if (stage == 0) beginKeyboardCheck(); // FyConsoleRequest
            printf("fydetab: console-stage=%u\n", stage);
        }
        return kIOReturnSuccess;
    }
    // Only fixed flags for the three system widgets. Never accept text,
    // extension identifiers, or consume a menu/terminal event slot.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabWidgetTrace"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() > 0xffffffu) return kIOReturnBadArgument;
        static unsigned reports;
        unsigned seen = __atomic_load_n(&reports, __ATOMIC_RELAXED);
        while (seen < 4) {
            if (__atomic_compare_exchange_n(&reports, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                printf("fydetab: widget-trace=%#x\n", n->unsigned32BitValue());
                break;
            }
        }
        return kIOReturnSuccess;
    }
    // Accept only the current screen aspect from the privileged desktop session.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabScreenAspect"))) {
        const uint64_t value = n->unsigned64BitValue();
        if (n->numberOfBits() != 32 || (value != 1 && value != 2)) return kIOReturnBadArgument;
        if (!&fydetab_hid_screen_aspect) return kIOReturnNotReady;
        static unsigned reports;
        unsigned seen = __atomic_load_n(&reports, __ATOMIC_RELAXED);
        while (seen < 8) {
            if (__atomic_compare_exchange_n(&reports, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                const unsigned aspect = static_cast<unsigned>(value);
                fydetab_hid_screen_aspect(aspect);
                printf("fydetab: screen-aspect=%u\n", aspect);
                return kIOReturnSuccess;
            }
        }
        return kIOReturnBusy;
    }
    // One fixed snapshot of the explicitly requested Weather application.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabWeatherState"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() >= 64) return kIOReturnBadArgument;
        static unsigned reported;
        if (!__atomic_exchange_n(&reported, 1u, __ATOMIC_RELAXED))
            printf("fydetab: weather-state=%#x\n", n->unsigned32BitValue());
        return kIOReturnSuccess;
    }
    // Upper bits select one independent snapshot per source (automatic,
    // Weather, Calendar). The low 15 bits encode query status and classes.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabWidgetLog"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() >= 0x18000u ||
            !(n->unsigned32BitValue() & 0x7000u)) return kIOReturnBadArgument;
        static unsigned reported;
        const unsigned value = n->unsigned32BitValue();
        const unsigned bit = 1u << (value >> 15);
        if (!(__atomic_fetch_or(&reported, bit, __ATOMIC_RELAXED) & bit))
            printf("fydetab: widget-log=%#x\n", value);
        return kIOReturnSuccess;
    }
    // Independent 15-bit metadata probe. No paths, contents or user identifiers.
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabWidgetState"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() > 0x7fffu) return kIOReturnBadArgument;
        static unsigned reports;
        unsigned seen = __atomic_load_n(&reports, __ATOMIC_RELAXED);
        while (seen < 4) {
            if (__atomic_compare_exchange_n(&reports, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                printf("fydetab: widget-state=%#x\n", n->unsigned32BitValue());
                break;
            }
        }
        return kIOReturnSuccess;
    }
    if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("FydetabMenuTrace"))) {
        if (n->numberOfBits() != 32 || n->unsigned64BitValue() > 0x7fffffffu) return kIOReturnBadArgument;
        static unsigned traces;
        unsigned seen = __atomic_load_n(&traces, __ATOMIC_RELAXED);
        while (seen < 16) {
            if (__atomic_compare_exchange_n(&traces, &seen, seen + 1, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                printf("fydetab: menu-trace=%#x\n", n->unsigned32BitValue());
                break;
            }
        }
        return kIOReturnSuccess;
    }

    // Never call setProperty() on a request or hand it to the base class.
    OSData *data = OSDynamicCast(OSData, dict->getObject(FY_WIFI_COMMAND));
    if (!data || data->getLength() != sizeof(FydetabWifiRequest)) return kIOReturnBadArgument;
    auto *r = static_cast<const FydetabWifiRequest *>(data->getBytesNoCopy());
    if (!FydetabWifiValid(r)) return kIOReturnBadArgument;
    nw_wifi_status st = {};
    nw_wifi_status_get(&st);
    if (st.state == NW_STA_OFF) return kIOReturnNotReady;
    if (st.state == NW_STA_SCANNING) return kIOReturnBusy;
    if (r->op == FY_WIFI_DISCONNECT) {
        nw_wifi_disconnect();
        return kIOReturnSuccess;
    }
    if (r->op == FY_WIFI_SCAN) return nw_wifi_scan(nullptr, 0) ? kIOReturnBusy : kIOReturnSuccess;
    const int rc = nw_wifi_connect(r->ssid, r->ssidLength, nullptr,
        reinterpret_cast<const char *>(r->pass), r->passLength);
    return rc ? kIOReturnBusy : kIOReturnSuccess;
}

void FydetabEthernetController::updateMacProperty(const uint8_t mac[6]) {
    if (OSData *macData = OSData::withBytes(mac, 6u)) {
        setProperty("IOMACAddress", macData);
        macData->release();
    }
}

extern "C" void fydetab_eth_rx_frame(const uint8_t *eth, size_t len) {
    FydetabEthernetController *ctrl = gEthCtrl;
    if (!ctrl || !eth || len < 14u || len > 2048u) {
        __atomic_fetch_add(&gEthRxInvalid, 1u, __ATOMIC_RELAXED);
        return;
    }
    // IONetworkInterface removes the 14 byte Ethernet header itself.
    // Align the following IP header without extending the wire length.
    mbuf_t m = nullptr;
    unsigned int maxchunks = 1u;
    if (mbuf_allocpacket(MBUF_DONTWAIT, len + 3u, &maxchunks, &m) == 0 && m) {
        auto *base = static_cast<uint8_t *>(mbuf_datastart(m));
        const size_t pad = (0u - (reinterpret_cast<uintptr_t>(base) + 14u)) & 3u;
        if (base && !mbuf_next(m) && mbuf_maxlen(m) >= len + pad &&
            mbuf_setdata(m, base + pad, len) == 0) {
            memcpy(base + pad, eth, len);
            mbuf_pkthdr_setlen(m, len);
            ctrl->deliverRxMbuf(m, static_cast<UInt32>(len));
            return;
        }
        mbuf_freem(m);
    }
    __atomic_fetch_add(&gEthRxNoBuf, 1u, __ATOMIC_RELAXED);
}

// Sample at the radio heartbeat and on carrier changes, never per packet.
// RX counts handoffs to IONetworkInterface. TX counts queue admissions.
// Neither counter claims successful delivery to an application or a peer.
extern "C" void fydetab_eth_stats(void) {
    printf("FydetabEthernet: bridge rx=%u down=%u invalid=%u nobuf=%u tx=%u refused=%u\n",
           __atomic_load_n(&gEthRxEnqueued, __ATOMIC_RELAXED),
           __atomic_load_n(&gEthRxDropped, __ATOMIC_RELAXED),
           __atomic_load_n(&gEthRxInvalid, __ATOMIC_RELAXED),
           __atomic_load_n(&gEthRxNoBuf, __ATOMIC_RELAXED),
           __atomic_load_n(&gEthTxAccepted, __ATOMIC_RELAXED),
           __atomic_load_n(&gEthTxRefused, __ATOMIC_RELAXED));
}

extern "C" bool fydetab_eth_sync_mac(const uint8_t mac[6]) {
    FydetabEthernetController *ctrl = gEthCtrl;
    if (!ctrl || !ctrl->iface()) return false;
    ifnet_t net = ctrl->iface()->getIfnet();
    uint8_t actual[6] = {};
    if (!net || ifnet_set_lladdr(net, mac, 6) ||
        ifnet_lladdr_copy_bytes(net, actual, 6) || memcmp(actual, mac, 6)) return false;
    uint64_t address = 0;
    memcpy(&address, mac, 6);
    __atomic_store_n(&gEthMac, address, __ATOMIC_RELEASE);
    ctrl->updateMacProperty(mac);
    if (OSData *addr = OSData::withBytes(mac, 6u)) {
        ctrl->iface()->setProperty("IOMACAddress", addr);
        addr->release();
    }
    char name[16] = {};
    snprintf(name, sizeof(name), "%s%u", ctrl->iface()->getNamePrefix(), ctrl->iface()->getUnitNumber());
    ctrl->setProperty(FY_WIFI_INTERFACE, name);
    return true;
}

extern "C" void fydetab_eth_wifi_status(unsigned state, unsigned result, unsigned aps) {
    if (FydetabEthernetController *ctrl = gEthCtrl) {
        if (state == NW_STA_IDLE || state == NW_STA_UP) {
            // Stream one nw_bss_info at a time (~440 B) to keep XNU kernel stack usage < 2 KiB.
            FydetabWifiApInfo list[FY_WIFI_MAX_APS];
            size_t count = 0;
            const int total = nw_wifi_bss_count();
            const int limit = total > 64 ? 64 : (total > 0 ? total : 0);
            struct nw_bss_info raw;
            for (int i = 0; i < limit; ++i) {
                if (nw_wifi_bss_get(i, &raw) == 0)
                    FydetabWifiAddAp(&raw, list, &count, FY_WIFI_MAX_APS);
            }
            FydetabWifiSortAps(list, count);
            if (OSData *scanData = count ? OSData::withBytes(list, static_cast<unsigned int>(count * sizeof(list[0])))
                                         : OSData::withCapacity(0)) {
                ctrl->setProperty(FY_WIFI_SCAN_LIST, scanData);
                scanData->release();
            }
        } else if (state == NW_STA_OFF) {
            ctrl->removeProperty(FY_WIFI_SCAN_LIST);
        }
        ctrl->updateLink(state == NW_STA_UP);
        ctrl->setProperty(FY_WIFI_COUNT, aps, 32);
        ctrl->setProperty(FY_WIFI_RESULT, result, 32);
        ctrl->setProperty(FY_WIFI_STATE, state, 32);
    }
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
    fydetab_wifi_start();
}
