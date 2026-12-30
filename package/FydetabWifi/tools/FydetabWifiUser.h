// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef FYDETAB_WIFI_USER_H
#define FYDETAB_WIFI_USER_H
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <SystemConfiguration/SystemConfiguration.h>
#include <SystemConfiguration/SCDynamicStoreCopyDHCPInfo.h>
#include <arpa/inet.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <Security/Authorization.h>
#include "../FydetabWifiControl.h"

typedef struct {
    int state, result, aps;
    uint32_t assocGen;
    bool ipv4, dhcp, dhcpConfig, hasDns;
    char ipv4Addr[INET_ADDRSTRLEN];
    char router[INET_ADDRSTRLEN];
} FydetabWifiStatus;

static inline io_service_t FydetabWifiService(void) {
    CFMutableDictionaryRef matching = IOServiceMatching(FY_WIFI_CLASS);
    return matching ? IOServiceGetMatchingService(kIOMainPortDefault, matching) : IO_OBJECT_NULL;
}

static inline IOReturn FydetabWifiSubmit(io_service_t service, FydetabWifiRequest *request) {
    if (!request) return kIOReturnBadArgument;
    IOReturn result = kIOReturnBadArgument;
    if (FydetabWifiValid(request)) {
        if (!service) result = kIOReturnNoDevice;
        else {
            CFDataRef payload = CFDataCreateWithBytesNoCopy(NULL, (const UInt8 *)request,
                                                           sizeof(*request), kCFAllocatorNull);
            result = payload ? IORegistryEntrySetCFProperty(service, CFSTR(FY_WIFI_COMMAND), payload)
                             : kIOReturnNoMemory;
            if (payload) CFRelease(payload);
        }
    }
    FydetabWifiWipe(request, sizeof(*request));
    return result;
}

static inline int FydetabWifiNumber(io_service_t service, CFStringRef key) {
    CFTypeRef n = IORegistryEntryCreateCFProperty(service, key, NULL, 0);
    int value = -1;
    if (n && CFGetTypeID(n) == CFNumberGetTypeID())
        CFNumberGetValue(n, kCFNumberIntType, &value);
    if (n) CFRelease(n);
    return value;
}

static inline size_t FydetabWifiReadAps(io_service_t service, FydetabWifiApInfo *out, size_t maxOut) {
    if (!service || !out || !maxOut) return 0;
    CFTypeRef raw = IORegistryEntryCreateCFProperty(service, CFSTR(FY_WIFI_SCAN_LIST), NULL, 0);
    size_t copied = 0;
    if (raw && CFGetTypeID(raw) == CFDataGetTypeID()) {
        const CFIndex len = CFDataGetLength((CFDataRef)raw);
        if (len > 0 && ((size_t)len % sizeof(FydetabWifiApInfo)) == 0) {
            const uint8_t *bytes = CFDataGetBytePtr((CFDataRef)raw);
            const size_t total = (size_t)len / sizeof(FydetabWifiApInfo);
            for (size_t i = 0; i < total && copied < maxOut; ++i) {
                FydetabWifiApInfo item;
                memcpy(&item, bytes + i * sizeof(item), sizeof(item));
                if (item.ssidLength > 0 && item.ssidLength <= sizeof(item.ssid))
                    out[copied++] = item;
            }
        }
    }
    if (raw) CFRelease(raw);
    return copied;
}

static inline const char *FydetabWifiSecurityLabel(uint8_t flags) {
    if (flags & FY_WIFI_AP_RSN) return (flags & FY_WIFI_AP_WPA) ? "WPA/WPA2" : "WPA2/3";
    if (flags & FY_WIFI_AP_WPA) return "WPA";
    if (flags & FY_WIFI_AP_PRIVACY) return "加密";
    return "开放";
}

// Request a retry of an existing DHCP service only. Do not create a network
// location, modify its configuration, change static addresses or run a shell.
enum { FY_RENEW_OK, FY_RENEW_NOT_UP, FY_RENEW_POLICY, FY_RENEW_DENIED };

static inline bool FydetabWifiDHCPConfig(CFDictionaryRef config) {
    if (!config || CFGetTypeID(config) != CFDictionaryGetTypeID()) return false;
    CFStringRef method = CFDictionaryGetValue(config, kSCPropNetIPv4ConfigMethod);
    return method && (CFEqual(method, kSCValNetIPv4ConfigMethodDHCP) ||
                      CFEqual(method, kSCValNetIPv4ConfigMethodAutomatic));
}

static inline int FydetabWifiRefreshService(io_service_t controller, CFStringRef iface, CFArrayRef services) {
    SCNetworkInterfaceRef candidate = NULL;
    for (CFIndex i = 0; services && i < CFArrayGetCount(services); ++i) {
        SCNetworkServiceRef service = CFArrayGetValueAtIndex(services, i);
        SCNetworkInterfaceRef net = SCNetworkServiceGetInterface(service);
        CFStringRef name = net ? SCNetworkInterfaceGetBSDName(net) : NULL;
        if (!name || !CFEqual(name, iface)) continue;
        CFStringRef type = SCNetworkInterfaceGetInterfaceType(net);
        if (candidate || !type || !CFEqual(type, kSCNetworkInterfaceTypeEthernet) ||
            !SCNetworkServiceGetEnabled(service)) return FY_RENEW_POLICY;
        SCNetworkProtocolRef ipv4 = SCNetworkServiceCopyProtocol(service, kSCEntNetIPv4);
        if (!ipv4) return FY_RENEW_POLICY;
        bool dhcp = SCNetworkProtocolGetEnabled(ipv4) &&
                    FydetabWifiDHCPConfig(SCNetworkProtocolGetConfiguration(ipv4));
        CFRelease(ipv4);
        if (!dhcp) return FY_RENEW_POLICY;
        candidate = net;
    }
    if (!candidate) return FY_RENEW_POLICY;
    if (FydetabWifiNumber(controller, CFSTR(FY_WIFI_STATE)) != NW_STA_UP) return FY_RENEW_NOT_UP;
    return SCNetworkInterfaceForceConfigurationRefresh(candidate) ? FY_RENEW_OK : FY_RENEW_DENIED;
}

static inline int FydetabWifiRenew(io_service_t controller) {
    if (!controller || FydetabWifiNumber(controller, CFSTR(FY_WIFI_STATE)) != NW_STA_UP)
        return FY_RENEW_NOT_UP;
    CFStringRef iface = IORegistryEntryCreateCFProperty(controller, CFSTR(FY_WIFI_INTERFACE), NULL, 0);
    int result = FY_RENEW_POLICY;
    // The board publishes the BSD name from its own IOEthernetInterface.
    // No arbitrary interface argument is accepted from the user.
    if (iface && CFGetTypeID(iface) == CFStringGetTypeID() && CFStringHasPrefix(iface, CFSTR("en"))) {
        AuthorizationRef auth = NULL;
        SCPreferencesRef prefs = NULL;
        if (geteuid() == 0)
            prefs = SCPreferencesCreate(NULL, CFSTR("Fydetab Wi-Fi"), NULL);
        else if (AuthorizationCreate(NULL, kAuthorizationEmptyEnvironment, kAuthorizationFlagDefaults, &auth)
                 == errAuthorizationSuccess)
            prefs = SCPreferencesCreateWithAuthorization(NULL, CFSTR("Fydetab Wi-Fi"), NULL, auth);
        if (prefs) {
            SCNetworkSetRef set = SCNetworkSetCopyCurrent(prefs);
            CFArrayRef services = set ? SCNetworkSetCopyServices(set) : NULL;
            result = FydetabWifiRefreshService(controller, iface, services);
            if (services) CFRelease(services);
            if (set) CFRelease(set);
            CFRelease(prefs);
        } else result = FY_RENEW_DENIED;
        if (auth) AuthorizationFree(auth, kAuthorizationFlagDefaults);
    }
    if (iface) CFRelease(iface);
    return result;
}

static inline const char *FydetabWifiRenewDescription(int result) {
    if (result == FY_RENEW_OK) return "已通知系统重试 DHCP，请稍后查看地址状态。";
    if (result == FY_RENEW_NOT_UP) return "请先连接无线网络。";
    if (result == FY_RENEW_POLICY) return "没有唯一且已启用的 DHCP 服务，保留当前网络配置。";
    return "系统未允许刷新 DHCP，请检查网络设置或以管理员身份运行命令。";
}

// IPv4 must be on our interface. A link-local address, a VPN's DHCP lease or
// another service's default route is not evidence of successful configuration.
static inline bool FydetabWifiCopyUsableIPv4(CFStringRef value, char out[INET_ADDRSTRLEN]) {
    char address[INET_ADDRSTRLEN];
    struct in_addr ip;
    if (!value || CFGetTypeID(value) != CFStringGetTypeID() ||
        !CFStringGetCString(value, address, sizeof(address), kCFStringEncodingASCII) ||
        inet_pton(AF_INET, address, &ip) != 1) return false;
    uint32_t n = ntohl(ip.s_addr);
    if (!(n >> 24) || (n >> 24) == 127 || (n >> 16) == 0xa9feu || (n >> 24) >= 224) return false;
    if (out) memcpy(out, address, sizeof(address));
    return true;
}

static inline bool FydetabWifiUsableIPv4(CFStringRef value) {
    return FydetabWifiCopyUsableIPv4(value, NULL);
}

// Setup and State can briefly refer to different configurations after a
// disconnect. Accept only an enabled IPv4 service bound to our Ethernet NIC.
static inline bool FydetabWifiActiveEntity(CFDictionaryRef entity) {
    return entity && CFGetTypeID(entity) == CFDictionaryGetTypeID() &&
           !CFDictionaryContainsKey(entity, kSCResvInactive);
}

static inline CFDictionaryRef FydetabWifiSetup(SCDynamicStoreRef store, CFStringRef service, CFStringRef entity) {
    CFStringRef key = CFStringCreateWithFormat(NULL, NULL, CFSTR("Setup:/Network/Service/%@%@%@"),
                                              service, entity ? CFSTR("/") : CFSTR(""), entity ? entity : CFSTR(""));
    CFDictionaryRef record = key ? SCDynamicStoreCopyValue(store, key) : NULL;
    if (key) CFRelease(key);
    return record;
}

static inline bool FydetabWifiConfig(SCDynamicStoreRef store, CFStringRef service, CFStringRef iface, bool *dhcp) {
    CFDictionaryRef root = FydetabWifiSetup(store, service, NULL);
    CFDictionaryRef net = FydetabWifiSetup(store, service, kSCEntNetInterface);
    CFDictionaryRef ipv4 = FydetabWifiSetup(store, service, kSCEntNetIPv4);
    CFStringRef device = FydetabWifiActiveEntity(net) ? CFDictionaryGetValue(net, kSCPropNetInterfaceDeviceName) : NULL;
    CFStringRef type = device ? CFDictionaryGetValue(net, kSCPropNetInterfaceType) : NULL;
    bool enabled = (!root || FydetabWifiActiveEntity(root)) && device && CFEqual(device, iface) &&
                   type && CFEqual(type, kSCValNetInterfaceTypeEthernet) && FydetabWifiActiveEntity(ipv4);
    *dhcp = enabled && FydetabWifiDHCPConfig(ipv4);
    if (root) CFRelease(root);
    if (net) CFRelease(net);
    if (ipv4) CFRelease(ipv4);
    return enabled;
}

// Allow bounded backward NTP wall-clock adjustment right after first Wi-Fi join
// (e.g. HYM8563 RTC ahead of NTP), while still rejecting truly future dates and
// expired leases. Also accept DHCPACK/ServerID option presence when LeaseStartTime
// is omitted by a server or IPConfiguration path.
static inline bool FydetabWifiHasDhcpOption(CFDictionaryRef info) {
    CFDataRef msgType = DHCPInfoGetOptionData(info, 53);
    if (msgType && CFGetTypeID(msgType) == CFDataGetTypeID() && CFDataGetLength(msgType) == 1) {
        const UInt8 *bytes = CFDataGetBytePtr(msgType);
        if (bytes && bytes[0] == 5) return true;  // DHCPACK
    }
    CFDataRef serverId = DHCPInfoGetOptionData(info, 54);
    if (serverId && CFGetTypeID(serverId) == CFDataGetTypeID() && CFDataGetLength(serverId) == 4) {
        const UInt8 *bytes = CFDataGetBytePtr(serverId);
        if (bytes && (bytes[0] | bytes[1] | bytes[2] | bytes[3])) return true;
    }
    return false;
}

static inline bool FydetabWifiLeaseRecord(SCDynamicStoreRef store, CFStringRef service) {
    static const CFAbsoluteTime kClockSkewSec = 300.0;
    static const CFAbsoluteTime kExpiryGraceSec = 5.0;
    CFDictionaryRef info = SCDynamicStoreCopyDHCPInfo(store, service);
    if (!info) return false;
    CFDateRef start = DHCPInfoGetLeaseStartTime(info);
    CFDateRef expiry = DHCPInfoGetLeaseExpirationTime(info);
    CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
    bool notExpired = !expiry || CFDateGetAbsoluteTime(expiry) > now - kExpiryGraceSec;
    bool valid = false;
    if (start) {
        valid = CFDateGetAbsoluteTime(start) <= now + kClockSkewSec && notExpired;
    } else if (FydetabWifiHasDhcpOption(info)) {
        valid = notExpired;
    }
    CFRelease(info);
    return valid;
}

static inline bool FydetabWifiDnsPresent(SCDynamicStoreRef store, CFStringRef service) {
    CFStringRef serviceKey = CFStringCreateWithFormat(NULL, NULL, CFSTR("State:/Network/Service/%@/DNS"), service);
    CFStringRef keys[2] = {serviceKey, CFSTR("State:/Network/Global/DNS")};
    bool found = false;
    for (size_t i = 0; i < 2 && !found; ++i) {
        if (!keys[i]) continue;
        CFDictionaryRef dns = SCDynamicStoreCopyValue(store, keys[i]);
        if (FydetabWifiActiveEntity(dns)) {
            CFArrayRef servers = CFDictionaryGetValue(dns, kSCPropNetDNSServerAddresses);
            if (servers && CFGetTypeID(servers) == CFArrayGetTypeID()) {
                for (CFIndex j = 0; j < CFArrayGetCount(servers); ++j) {
                    CFTypeRef entry = CFArrayGetValueAtIndex(servers, j);
                    if (entry && CFGetTypeID(entry) == CFStringGetTypeID() && CFStringGetLength(entry) > 0) {
                        found = true;
                        break;
                    }
                }
            }
        }
        if (dns) CFRelease(dns);
    }
    if (serviceKey) CFRelease(serviceKey);
    return found;
}

static inline void FydetabWifiAddress(CFStringRef iface, FydetabWifiStatus *st) {
    st->ipv4 = st->dhcp = st->dhcpConfig = st->hasDns = false;
    st->ipv4Addr[0] = st->router[0] = '\0';
    SCDynamicStoreRef store = SCDynamicStoreCreate(NULL, CFSTR("FydetabWifi"), NULL, NULL);
    CFArrayRef keys = SCDynamicStoreCopyKeyList(store, CFSTR("State:/Network/Service/[^/]+/IPv4"));
    if (!keys) {
        if (store) CFRelease(store);
        return;
    }
    for (CFIndex i = 0; i < CFArrayGetCount(keys) && !st->dhcp; ++i) {
        CFStringRef key = CFArrayGetValueAtIndex(keys, i);
        CFDictionaryRef ipv4 = SCDynamicStoreCopyValue(store, key);
        if (!ipv4) continue;
        if (FydetabWifiActiveEntity(ipv4)) {
            CFStringRef name = CFDictionaryGetValue(ipv4, kSCPropInterfaceName);
            CFArrayRef addresses = CFDictionaryGetValue(ipv4, kSCPropNetIPv4Addresses);
            if (name && CFEqual(name, iface) && addresses && CFGetTypeID(addresses) == CFArrayGetTypeID()) {
                for (CFIndex j = 0; j < CFArrayGetCount(addresses); ++j) {
                    char addrBuf[INET_ADDRSTRLEN] = {0};
                    if (!FydetabWifiCopyUsableIPv4(CFArrayGetValueAtIndex(addresses, j), addrBuf)) continue;
                    CFArrayRef parts = CFStringCreateArrayBySeparatingStrings(NULL, key, CFSTR("/"));
                    if (parts && CFArrayGetCount(parts) == 5) {
                        CFStringRef service = CFArrayGetValueAtIndex(parts, 3);
                        bool dhcp = false;
                        if (FydetabWifiConfig(store, service, iface, &dhcp)) {
                            bool lease = dhcp && FydetabWifiLeaseRecord(store, service);
                            if (!st->ipv4 || lease) {
                                st->ipv4 = true;
                                st->dhcpConfig = dhcp;
                                st->dhcp = lease;
                                memcpy(st->ipv4Addr, addrBuf, sizeof(st->ipv4Addr));
                                st->router[0] = '\0';
                                CFStringRef router = CFDictionaryGetValue(ipv4, kSCPropNetIPv4Router);
                                FydetabWifiCopyUsableIPv4(router, st->router);
                                st->hasDns = FydetabWifiDnsPresent(store, service);
                            }
                        }
                    }
                    if (parts) CFRelease(parts);
                    break;
                }
            }
        }
        CFRelease(ipv4);
    }
    CFRelease(keys);
    if (store) CFRelease(store);
}

static inline FydetabWifiStatus FydetabWifiRead(io_service_t service) {
    FydetabWifiStatus st = {.state = -1, .result = -1};
    if (!service) return st;
    st.state = FydetabWifiNumber(service, CFSTR(FY_WIFI_STATE));
    st.result = FydetabWifiNumber(service, CFSTR(FY_WIFI_RESULT));
    st.aps = FydetabWifiNumber(service, CFSTR(FY_WIFI_COUNT));
    int gen = FydetabWifiNumber(service, CFSTR(FY_WIFI_ASSOC_GEN));
    st.assocGen = gen > 0 ? (uint32_t)gen : 0u;
    if (st.state == NW_STA_UP) {
        CFStringRef iface = IORegistryEntryCreateCFProperty(service, CFSTR(FY_WIFI_INTERFACE), NULL, 0);
        if (iface && CFGetTypeID(iface) == CFStringGetTypeID())
            FydetabWifiAddress(iface, &st);
        if (iface) CFRelease(iface);
        st.state = FydetabWifiNumber(service, CFSTR(FY_WIFI_STATE));
        if (st.state != NW_STA_UP) {
            st.ipv4 = st.dhcp = st.dhcpConfig = st.hasDns = false;
            st.ipv4Addr[0] = st.router[0] = '\0';
            st.result = FydetabWifiNumber(service, CFSTR(FY_WIFI_RESULT));
        }
    }
    return st;
}

static inline size_t FydetabWifiFormatDescription(FydetabWifiStatus st, char *buf, size_t size) {
    if (!buf || !size) return 0;
    int written = 0;
    switch (st.state) {
        case NW_STA_OFF:
            written = snprintf(buf, size, "%s", st.result ? "无线模块启动失败" : "无线模块正在启动或已停用");
            break;
        case NW_STA_IDLE:
            switch (st.result) {
                case NW_RES_OK: written = snprintf(buf, size, "无线模块已就绪，尚未连接"); break;
                case NW_RES_NOT_FOUND: written = snprintf(buf, size, "未找到网络，请确认名称"); break;
                case NW_RES_TIMEOUT: written = snprintf(buf, size, "操作超时，请重试"); break;
                case NW_RES_REJECTED: written = snprintf(buf, size, "接入点拒绝了连接"); break;
                case NW_RES_BAD_KEY: written = snprintf(buf, size, "认证未通过，请检查密码"); break;
                case NW_RES_UNSUPPORTED: written = snprintf(buf, size, "网络类型不受支持"); break;
                default: written = snprintf(buf, size, "连接失败或已丢失"); break;
            }
            break;
        case NW_STA_SCANNING: written = snprintf(buf, size, "正在扫描附近的接入点"); break;
        case NW_STA_AUTH: case NW_STA_ASSOC: case NW_STA_KEYS:
            written = snprintf(buf, size, "正在关联和认证");
            break;
        case NW_STA_UP:
            if (st.ipv4 && st.dhcp) {
                if (st.ipv4Addr[0] && st.router[0])
                    written = snprintf(buf, size, "已连接（IPv4: %s，网关: %s，DHCP 租约有效）", st.ipv4Addr, st.router);
                else if (st.ipv4Addr[0])
                    written = snprintf(buf, size, "已连接（IPv4: %s，DHCP 租约有效）", st.ipv4Addr);
                else
                    written = snprintf(buf, size, "已连接（DHCP 租约有效）");
            } else if (st.ipv4) {
                if (!st.dhcpConfig) {
                    if (st.ipv4Addr[0] && st.router[0])
                        written = snprintf(buf, size, "已连接（手动 IPv4: %s，网关: %s）", st.ipv4Addr, st.router);
                    else if (st.ipv4Addr[0])
                        written = snprintf(buf, size, "已连接（手动 IPv4: %s）", st.ipv4Addr);
                    else
                        written = snprintf(buf, size, "已连接（手动 IPv4）");
                } else if (st.ipv4Addr[0] && st.router[0]) {
                    written = snprintf(buf, size, "已连接（IPv4: %s，网关: %s，未见 DHCP 租约）", st.ipv4Addr, st.router);
                } else if (st.ipv4Addr[0]) {
                    written = snprintf(buf, size, "已连接（IPv4: %s，未见 DHCP 租约）", st.ipv4Addr);
                } else {
                    written = snprintf(buf, size, "已连接（已获取 IPv4，未见 DHCP 租约）");
                }
            } else {
                written = snprintf(buf, size, "已关联，等待分配 IPv4 地址");
            }
            break;
        default:
            written = snprintf(buf, size, "未找到 AP6275P 控制器");
            break;
    }
    return written > 0 ? (size_t)written : 0;
}

static inline const char *FydetabWifiDescription(FydetabWifiStatus st) {
    static __thread char text[192];
    FydetabWifiFormatDescription(st, text, sizeof(text));
    return text;
}

static inline const char *FydetabWifiError(IOReturn rc) {
    if (rc == kIOReturnNotReady || rc == kIOReturnNoDevice) return "无线模块尚未就绪";
    if (rc == kIOReturnNotPrivileged || rc == kIOReturnNotPermitted) return "请使用当前本机登录会话或管理员权限";
    if (rc == kIOReturnBusy) return "无线模块正在忙或已连接，请先断开";
    if (rc == kIOReturnBadArgument) return "网络名需为 1–32 字节，WPA2 密码需为 8–63 个可打印 ASCII 字符";
    return "无法提交无线请求";
}
#endif
