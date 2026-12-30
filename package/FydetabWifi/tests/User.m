// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <AppKit/AppKit.h>
#include <IOKit/IOKitLib.h>
#include <SystemConfiguration/SystemConfiguration.h>
#include <SystemConfiguration/SCDynamicStoreCopyDHCPInfo.h>
#include <assert.h>
#include "FydetabWifiControl.h"
static unsigned sends;
static IOReturn stubSubmit(io_service_t service, CFStringRef key, CFTypeRef data) {
    assert(service == 1 && CFEqual(key, CFSTR(FY_WIFI_COMMAND)));
    assert(CFDataGetLength(data) == sizeof(FydetabWifiRequest));
    ++sends;
    return kIOReturnNotPrivileged;
}
static SCDynamicStoreRef stubStore;
static SCDynamicStoreRef stubCreate(CFAllocatorRef allocator, CFStringRef name,
                                    SCDynamicStoreCallBack callout, SCDynamicStoreContext *context) {
    assert(!allocator && name && !callout && !context);
    stubStore = (SCDynamicStoreRef)CFBridgingRetain(@{});
    return stubStore;
}
static CFArrayRef stubKeys(SCDynamicStoreRef store, CFStringRef pattern) {
    assert(store && store == stubStore && pattern);
    CFStringRef keys[] = {CFSTR("State:/Network/Service/alpha/IPv4")};
    return CFArrayCreate(NULL, (const void **)keys, 1, &kCFTypeArrayCallBacks);
}
static CFTypeRef stubValue(SCDynamicStoreRef store, CFStringRef key) {
    assert(store && store == stubStore && key);
    if (CFEqual(key, CFSTR("Setup:/Network/Service/alpha"))) return CFBridgingRetain(@{});
    if (CFEqual(key, CFSTR("Setup:/Network/Service/alpha/Interface")))
        return CFBridgingRetain(@{@"DeviceName":@"en9", @"Type":@"Ethernet"});
    if (CFEqual(key, CFSTR("Setup:/Network/Service/alpha/IPv4")))
        return CFBridgingRetain(@{@"ConfigMethod":@"DHCP"});
    if (CFEqual(key, CFSTR("State:/Network/Service/alpha/DNS")))
        return CFBridgingRetain(@{@"ServerAddresses": @[@"192.0.2.53"]});
    if (CFEqual(key, CFSTR("State:/Network/Global/DNS"))) return NULL;
    return CFBridgingRetain(@{@"InterfaceName": @"en9", @"Addresses": @[@"192.0.2.1"], @"Router": @"192.0.2.254"});
}
static CFDictionaryRef stubDHCP(SCDynamicStoreRef store, CFStringRef service) {
    assert(store && store == stubStore && CFEqual(service, CFSTR("alpha")));
    return CFBridgingRetain(@{});
}
static CFDateRef lease;
static CFDateRef stubStart(CFDictionaryRef dict) { assert(dict); return lease; }
static CFDateRef stubExpiry(CFDictionaryRef dict) { assert(dict); return NULL; }
static CFDataRef stubOption(CFDictionaryRef dict, UInt8 code) { (void)dict; (void)code; return NULL; }
#include <IOKit/IOCFSerialize.h>
static unsigned renewals;
static bool disabled, manual, busy, inactive;
static SCNetworkInterfaceRef fakeInterface(SCNetworkServiceRef service) {
    return (SCNetworkInterfaceRef)service;
}
static CFStringRef fakeName(SCNetworkInterfaceRef net) { return (CFStringRef)net; }
static CFStringRef fakeType(SCNetworkInterfaceRef net) { assert(net); return kSCNetworkInterfaceTypeEthernet; }
static Boolean fakeEnabled(SCNetworkServiceRef service) { assert(service); return !disabled; }
static SCNetworkProtocolRef fakeProtocol(SCNetworkServiceRef service, CFStringRef type) {
    assert(service && CFEqual(type, kSCEntNetIPv4));
    NSDictionary *properties = @{@"ConfigMethod": manual ? @"Manual" : @"DHCP"};
    return (SCNetworkProtocolRef)CFBridgingRetain(properties);
}
static CFDictionaryRef fakeConfig(SCNetworkProtocolRef protocol) { return (CFDictionaryRef)protocol; }
static Boolean fakeProtocolEnabled(SCNetworkProtocolRef protocol) { assert(protocol); return !inactive; }
static Boolean fakeRefresh(SCNetworkInterfaceRef net) {
    assert(CFEqual((CFStringRef)net, CFSTR("en9")));
    ++renewals;
    return true;
}
static CFDataRef fakeScanData;
static CFTypeRef fakeProperty(io_service_t service, CFStringRef name, CFAllocatorRef allocator, IOOptionBits options) {
    assert(service == 1 && !allocator && !options);
    if (CFEqual(name, CFSTR(FY_WIFI_SCAN_LIST))) return fakeScanData ? CFRetain(fakeScanData) : NULL;
    if (CFEqual(name, CFSTR(FY_WIFI_ASSOC_GEN))) {
        int32_t gen = 2;
        return CFNumberCreate(NULL, kCFNumberSInt32Type, &gen);
    }
    assert(CFEqual(name, CFSTR(FY_WIFI_STATE)));
    int32_t state = busy ? NW_STA_AUTH : NW_STA_UP;
    return CFNumberCreate(NULL, kCFNumberSInt32Type, &state);
}
#define IORegistryEntryCreateCFProperty fakeProperty
#define SCNetworkServiceGetInterface fakeInterface
#define SCNetworkInterfaceGetBSDName fakeName
#define SCNetworkInterfaceGetInterfaceType fakeType
#define SCNetworkServiceGetEnabled fakeEnabled
#define SCNetworkServiceCopyProtocol fakeProtocol
#define SCNetworkProtocolGetConfiguration fakeConfig
#define SCNetworkProtocolGetEnabled fakeProtocolEnabled
#define SCNetworkInterfaceForceConfigurationRefresh fakeRefresh
#define IORegistryEntrySetCFProperty stubSubmit
#define SCDynamicStoreCreate stubCreate
#define SCDynamicStoreCopyKeyList stubKeys
#define SCDynamicStoreCopyValue stubValue
#define SCDynamicStoreCopyDHCPInfo stubDHCP
#define DHCPInfoGetLeaseStartTime stubStart
#define DHCPInfoGetLeaseExpirationTime stubExpiry
#define DHCPInfoGetOptionData stubOption
#import "../tools/WifiPanel.m"

int main(void) {
    @autoreleasepool {
        _Static_assert(sizeof(FydetabWifiRequest) == 99, "wifi ABI");
        FydetabWifiRequest req = {.version = FY_WIFI_V1};
        for (unsigned op = 0; op <= 5; ++op) {
            req.op = op;
            for (unsigned n = 0; n <= 33; ++n) {
                req.ssidLength = n;
                for (unsigned p = 0; p <= 64; ++p) {
                    req.passLength = p;
                    memset(req.pass, 0x21, sizeof req.pass);
                    bool join = n >= 1 && n <= 32;
                    bool expected = (op == FY_WIFI_WPA2 && join && p >= 8 && p <= 63) ||
                                    (op == FY_WIFI_OPEN && join && !p) ||
                                    ((op == FY_WIFI_SCAN || op == FY_WIFI_DISCONNECT) && !n && !p);
                    assert(FydetabWifiValid(&req) == expected);
                }
            }
        }
        req.op = FY_WIFI_WPA2; req.passLength = 8;
        assert(!CopyInput(@"", req.ssid, 32, &req.ssidLength));
        assert(!CopyInput(@"测试", req.ssid, 5, &req.ssidLength));
        assert(CopyInput(@"测试", req.ssid, 6, &req.ssidLength) && req.ssidLength == 6);
        req.pass[1] = 0;
        assert(!FydetabWifiValid(&req));
        req.pass[1] = 33;
        assert(FydetabWifiSubmit(1, &req) == kIOReturnNotPrivileged && sends == 1);
        for (size_t i = 0; i < sizeof req; ++i) assert(!((uint8_t *)&req)[i]);
        assert(FydetabWifiSubmit(1, &req) == kIOReturnBadArgument && sends == 1);
        assert(!FydetabWifiUsableIPv4(CFSTR("169.254.1.1")));
        assert(!FydetabWifiUsableIPv4(CFSTR("127.0.0.1")));
        assert(!FydetabWifiUsableIPv4(CFSTR("0.0.0.0")));
        FydetabWifiStatus status = {.state = NW_STA_UP};
        FydetabWifiAddress(CFSTR("en0"), &status);
        assert(!status.ipv4 && !status.dhcp);
        FydetabWifiAddress(CFSTR("en9"), &status);
        assert(status.ipv4 && !status.dhcp && status.dhcpConfig && status.hasDns);
        assert(!strcmp(status.ipv4Addr, "192.0.2.1") && !strcmp(status.router, "192.0.2.254"));
        assert(strstr(FydetabWifiDescription(status), "未见 DHCP 租约"));
        lease = CFDateCreate(NULL, CFAbsoluteTimeGetCurrent() - 1);
        FydetabWifiAddress(CFSTR("en9"), &status);
        assert(status.ipv4 && status.dhcp);
        const char *desc = FydetabWifiDescription(status);
        assert(strstr(desc, "192.0.2.1") && strstr(desc, "网关: 192.0.2.254") && strstr(desc, "DHCP 租约有效"));
        assert(!strstr(desc, "未确认"));
        CFRelease(lease);
        // The standard binary IOKit serializer must retain a 32-bit desktop sample width.
        const int32_t boundaries[] = {0, 1, 2, 16, 255, 0x7fff, 0x8000, 65535};
        for (size_t j = 0; j < sizeof boundaries / sizeof *boundaries; ++j) {
            CFNumberRef word = CFNumberCreate(NULL, kCFNumberSInt32Type, &boundaries[j]);
            NSDictionary *dict = @{@"FydetabDesktopStatus": (__bridge NSNumber *)word};
            CFDataRef data = IOCFSerialize((__bridge CFDictionaryRef)dict, kIOCFSerializeToBinary);
            assert(data && CFDataGetLength(data) >= 12);
            uint32_t suffix[3];
            memcpy(suffix, CFDataGetBytePtr(data) + CFDataGetLength(data) - 12, sizeof suffix);
            assert(suffix[0] == 0x84000020 && suffix[1] == (uint32_t)boundaries[j] && !suffix[2]);
            CFRelease(data);
            CFRelease(word);
        }
        CFStringRef board = CFSTR("en9");
        NSArray *services = @[@"en0", @"en9"];
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)@[@"en0"]) == FY_RENEW_POLICY);
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)@[@"en9", @"en9"]) == FY_RENEW_POLICY);
        manual = true;
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)services) == FY_RENEW_POLICY);
        manual = false; disabled = true;
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)services) == FY_RENEW_POLICY);
        disabled = false; inactive = true;
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)services) == FY_RENEW_POLICY);
        inactive = false; busy = true;
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)services) == FY_RENEW_NOT_UP);
        busy = false;
        assert(renewals == 0);
        assert(FydetabWifiRefreshService(1, board, (__bridge CFArrayRef)services) == FY_RENEW_OK);
        assert(renewals == 1);
        puts("PASS native IOCFSerialize 32-bit samples, DHCP static/duplicate/disabled/offline guards and scoped mock refresh");

        _Static_assert(sizeof(FydetabWifiApInfo) == 40, "wifi ap abi");
        const uint8_t rsnIe[] = {48, 2, 1, 0};
        const uint8_t wpaIe[] = {221, 6, 0x00, 0x50, 0xf2, 0x01, 1, 0};
        const uint8_t bothIe[] = {0, 3, 'a', 'b', 'c', 48, 2, 1, 0, 221, 4, 0x00, 0x50, 0xf2, 0x01};
        const uint8_t corruptIe[] = {48, 50, 1, 0};
        assert(FydetabWifiParseSecurity(0, NULL, 0) == 0);
        assert(FydetabWifiParseSecurity(0x0010, NULL, 0) == FY_WIFI_AP_PRIVACY);
        assert(FydetabWifiParseSecurity(0x0010, rsnIe, sizeof rsnIe) == (FY_WIFI_AP_PRIVACY | FY_WIFI_AP_RSN));
        assert(FydetabWifiParseSecurity(0x0010, wpaIe, sizeof wpaIe) == (FY_WIFI_AP_PRIVACY | FY_WIFI_AP_WPA));
        assert(FydetabWifiParseSecurity(0x0010, bothIe, sizeof bothIe) == (FY_WIFI_AP_PRIVACY | FY_WIFI_AP_RSN | FY_WIFI_AP_WPA));
        assert(FydetabWifiParseSecurity(0x0010, corruptIe, sizeof corruptIe) == FY_WIFI_AP_PRIVACY);
        struct nw_bss_info raw[40];
        memset(raw, 0, sizeof raw);
        // 0: hidden empty; 1: all-zero hidden
        raw[1].ssid_len = 4;
        // 2: 2.4GHz -58 dBm, 3: same SSID 5GHz -62 dBm (within 5 dBm -> 5GHz wins & merges RSN+WPA)
        raw[2].ssid_len = 4; memcpy(raw[2].ssid, "Home", 4); raw[2].freq_mhz = 2437; raw[2].signal_dbm = -58; raw[2].caps = 0x10;
        memcpy(raw[2].ie, wpaIe, sizeof wpaIe); raw[2].ie_len = sizeof wpaIe;
        raw[3].ssid_len = 4; memcpy(raw[3].ssid, "Home", 4); raw[3].freq_mhz = 5220; raw[3].signal_dbm = -62; raw[3].caps = 0x10;
        memcpy(raw[3].ie, rsnIe, sizeof rsnIe); raw[3].ie_len = sizeof rsnIe;
        // 4: 2.4GHz -45 dBm vs 5: same SSID 5GHz -70 dBm (2.4GHz clearly stronger -> wins)
        raw[4].ssid_len = 6; memcpy(raw[4].ssid, "Office", 6); raw[4].freq_mhz = 2412; raw[4].signal_dbm = -45;
        raw[5].ssid_len = 6; memcpy(raw[5].ssid, "Office", 6); raw[5].freq_mhz = 5745; raw[5].signal_dbm = -70;
        // 6..39: 34 additional distinct SSIDs to test >32 strongest eviction
        for (unsigned k = 6; k < 40; ++k) {
            raw[k].ssid_len = (uint8_t)snprintf((char *)raw[k].ssid, sizeof raw[k].ssid, "AP-%02u", k);
            raw[k].freq_mhz = 2462;
            raw[k].signal_dbm = (int8_t)(-95 + (int)k);
        }
        FydetabWifiApInfo collected[FY_WIFI_MAX_APS];
        size_t nAps = FydetabWifiCollectAps(raw, 40, collected, FY_WIFI_MAX_APS);
        assert(nAps == FY_WIFI_MAX_APS);
        assert(collected[0].ssidLength == 6 && !memcmp(collected[0].ssid, "Office", 6) && collected[0].channelBand == 2 && collected[0].rssi == -45);
        bool foundHome = false;
        for (size_t i = 0; i < nAps; ++i) {
            if (i) assert(collected[i - 1].rssi >= collected[i].rssi);
            if (collected[i].ssidLength == 4 && !memcmp(collected[i].ssid, "Home", 4)) {
                foundHome = true;
                assert(collected[i].channelBand == 5 && collected[i].rssi == -62);
                assert(collected[i].flags == (FY_WIFI_AP_PRIVACY | FY_WIFI_AP_RSN | FY_WIFI_AP_WPA));
            }
        }
        assert(foundHome);
        fakeScanData = CFDataCreate(NULL, (const UInt8 *)collected, (CFIndex)(nAps * sizeof(FydetabWifiApInfo)));
        FydetabWifiApInfo readBack[FY_WIFI_MAX_APS];
        assert(FydetabWifiReadAps(1, readBack, FY_WIFI_MAX_APS) == nAps);
        assert(!memcmp(readBack, collected, nAps * sizeof(FydetabWifiApInfo)));
        CFRelease(fakeScanData);
        const uint8_t oddBytes[7] = {1, 2, 3, 4, 5, 6, 7};
        fakeScanData = CFDataCreate(NULL, oddBytes, sizeof oddBytes);
        assert(FydetabWifiReadAps(1, readBack, FY_WIFI_MAX_APS) == 0);
        CFRelease(fakeScanData); fakeScanData = NULL;
        puts("PASS Wi-Fi AP security TLV parsing, 5GHz dedup, top-32 RSSI sort and CFData bounds");

        puts("PASS 13260 request combinations, secure submit, UTF-8 bounds and stubbed DHCP status");
    }
}
