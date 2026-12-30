// SPDX-License-Identifier: BSD-2-Clause-Patent
// Offline only. Every network, device, and clock read in the tested path is stubbed.
#import <Foundation/Foundation.h>
#include <IOKit/IOKitLib.h>
#include <SystemConfiguration/SystemConfiguration.h>
#include <SystemConfiguration/SCDynamicStoreCopyDHCPInfo.h>
#include <assert.h>
#include <FydetabWifiControl.h>

static NSMutableDictionary *storeValues, *leases;
static NSMutableArray *stateKeys;
static unsigned misses, total, upReads, storeCreates;
static int firstState, finalState, assocGen;
static SCDynamicStoreRef activeStore;
static const double now = 1000000.0;
static const double joined = 999980.0;
static CFAbsoluteTime fakeTime(void) { return now; }
static CFTypeRef prop(io_service_t service, CFStringRef key, CFAllocatorRef allocator, IOOptionBits options) {
    assert(service == 1 && !allocator && !options);
    if (CFEqual(key, CFSTR(FY_WIFI_STATE))) return CFBridgingRetain(@(upReads++ ? finalState : firstState));
    if (CFEqual(key, CFSTR(FY_WIFI_INTERFACE))) return CFRetain(CFSTR("en0"));
    if (CFEqual(key, CFSTR(FY_WIFI_RESULT))) return CFBridgingRetain(@(NW_RES_OK));
    if (CFEqual(key, CFSTR(FY_WIFI_COUNT))) return CFBridgingRetain(@4);
    if (CFEqual(key, CFSTR(FY_WIFI_ASSOC_GEN))) return CFBridgingRetain(@(assocGen));
    assert(false);
    return NULL;
}
static SCDynamicStoreRef fakeCreate(CFAllocatorRef allocator, CFStringRef name,
                                    SCDynamicStoreCallBack callout, SCDynamicStoreContext *context) {
    assert(!allocator && name && !callout && !context);
    ++storeCreates;
    activeStore = (SCDynamicStoreRef)CFBridgingRetain(@{@"mockStore": @(storeCreates)});
    return activeStore;
}
static CFArrayRef fakeKeys(SCDynamicStoreRef store, CFStringRef pattern) {
    assert(store && store == activeStore && pattern);
    return CFBridgingRetain(stateKeys);
}
static CFTypeRef value(SCDynamicStoreRef store, CFStringRef key) {
    assert(store && store == activeStore && key);
    return CFBridgingRetain(storeValues[(__bridge NSString *)key]);
}
static CFDictionaryRef fakeInfo(SCDynamicStoreRef store, CFStringRef key) {
    assert(store && store == activeStore && key);
    return CFBridgingRetain(leases[(__bridge NSString *)key]);
}
static CFDateRef leaseStart(CFDictionaryRef d) { return CFDictionaryGetValue(d, CFSTR("start")); }
static CFDateRef leaseEnd(CFDictionaryRef d) { return CFDictionaryGetValue(d, CFSTR("expiry")); }
static CFDataRef leaseOpt(CFDictionaryRef d, UInt8 code) {
    NSString *k = [NSString stringWithFormat:@"opt_%u", (unsigned)code];
    return (__bridge CFDataRef)((__bridge NSDictionary *)d)[k];
}
#define IORegistryEntryCreateCFProperty prop
#define SCDynamicStoreCreate fakeCreate
#define SCDynamicStoreCopyKeyList fakeKeys
#define SCDynamicStoreCopyValue value
#define SCDynamicStoreCopyDHCPInfo fakeInfo
#define DHCPInfoGetLeaseStartTime leaseStart
#define DHCPInfoGetLeaseExpirationTime leaseEnd
#define DHCPInfoGetOptionData leaseOpt
#define CFAbsoluteTimeGetCurrent fakeTime
#include <FydetabWifiUser.h>

static void reset(void) {
    storeValues = [NSMutableDictionary new];
    leases = [NSMutableDictionary new];
    stateKeys = [NSMutableArray new];
    upReads = 0;
    storeCreates = 0;
    activeStore = NULL;
    assocGen = 3;
    firstState = finalState = NW_STA_UP;
}
static NSString *setup(NSString *service) {
    return [@"Setup:/Network/Service/" stringByAppendingString:service];
}
static void addEx(NSString *service, NSString *iface, NSArray *addresses, NSString *router,
                  NSArray *dnsServers, NSString *method, double start, double end) {
    NSString *base = setup(service);
    NSString *key = [NSString stringWithFormat:@"State:/Network/Service/%@/IPv4", service];
    NSMutableDictionary *ipDict = [@{@"InterfaceName": iface, @"Addresses": addresses} mutableCopy];
    if (router) ipDict[@"Router"] = router;
    storeValues[key] = ipDict;
    [stateKeys addObject:key];
    if (dnsServers) {
        NSString *dnsKey = [NSString stringWithFormat:@"State:/Network/Service/%@/DNS", service];
        storeValues[dnsKey] = @{@"ServerAddresses": dnsServers};
    }
    if (method) {
        storeValues[base] = @{};
        storeValues[[base stringByAppendingString:@"/Interface"]] = @{@"DeviceName": iface, @"Type": @"Ethernet"};
        storeValues[[base stringByAppendingString:@"/IPv4"]] = @{@"ConfigMethod": method};
    }
    if (start || end) {
        NSMutableDictionary *d = [NSMutableDictionary new];
        if (start) d[@"start"] = [NSDate dateWithTimeIntervalSinceReferenceDate:start];
        if (end) d[@"expiry"] = [NSDate dateWithTimeIntervalSinceReferenceDate:end];
        leases[service] = d;
    }
}
static void add(NSString *service, NSString *iface, NSArray *addresses, NSString *method, double start, double end) {
    addEx(service, iface, addresses, nil, nil, method, start, end);
}
static void check(const char *label, BOOL address, BOOL lease) {
    storeCreates = 0;
    FydetabWifiStatus s = FydetabWifiRead(1);
    const char *description = FydetabWifiDescription(s);
    bool staleWarning = strstr(description, "未确认本次续租") != NULL;
    bool positiveDhcp = strstr(description, "DHCP 租约有效") != NULL;
    bool expectedStore = firstState == NW_STA_UP ? 1u : 0u;
    if (s.ipv4 != address || s.dhcp != lease || (s.dhcp && !s.ipv4) ||
        staleWarning || (lease && !positiveDhcp) || (!lease && positiveDhcp) ||
        storeCreates != expectedStore) {
        ++misses;
        printf("MISMATCH %s address=%u lease=%u stores=%u desc=%s expected=%u/%u\n",
               label, s.ipv4, s.dhcp, storeCreates, description, address, lease);
    }
    if (!strcmp(label, "fresh-router-dns") || !strcmp(label, "fresh") ||
        !strcmp(label, "ntp-backward-step") || !strcmp(label, "manual-stale-lease") ||
        !strcmp(label, "disabled-service") || !strcmp(label, "no-lease") ||
        !strcmp(label, "link-down-mid-read"))
        printf("PANEL %s => %s\n", label, description);
    ++total;
}
int main(void) {
  @autoreleasepool {
    NSArray *valid = @[@"192.0.2.12"];
    reset(); check("no-service", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); check("fresh", YES, YES);
    reset(); addEx(@"A", @"en0", valid, @"192.0.2.1", @[@"1.1.1.1"], @"DHCP", now-5, now+200);
    {
        FydetabWifiStatus s = FydetabWifiRead(1);
        const char *d = FydetabWifiDescription(s);
        assert(s.ipv4 && s.dhcp && s.dhcpConfig && s.hasDns && s.assocGen == 3);
        assert(!strcmp(s.ipv4Addr, "192.0.2.12") && !strcmp(s.router, "192.0.2.1"));
        assert(strstr(d, "192.0.2.12") && strstr(d, "网关: 192.0.2.1") && strstr(d, "DHCP 租约有效"));
        assert(!strstr(d, "未确认"));
        assert(storeCreates == 1);
    }
    reset(); addEx(@"A", @"en0", valid, @"192.0.2.1", @[@"1.1.1.1"], @"DHCP", now-5, now+200); check("fresh-router-dns", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, 0); check("no-expiry", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0); check("no-lease", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, now+100); check("missing-start", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now+45, now+3600); check("ntp-backward-step", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", now+600, now+3600); check("future", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-300, now-10); check("expired", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-300, now-5); check("expired-boundary", YES, NO);
    reset(); add(@"A", @"en0", valid, @"Automatic", now-5, now+200); check("automatic-dhcp", YES, YES);
    // Option 53 (DHCPACK=5) / Option 54 (ServerID) fallback when LeaseStartTime is absent
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0);
    leases[@"A"] = @{@"opt_53": [NSData dataWithBytes:(const uint8_t[]){5} length:1]};
    check("opt53-ack-no-start", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0);
    leases[@"A"] = @{@"opt_53": [NSData dataWithBytes:(const uint8_t[]){6} length:1]};
    check("opt53-nak-rejected", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0);
    leases[@"A"] = @{@"opt_54": [NSData dataWithBytes:(const uint8_t[]){192, 0, 2, 1} length:4]};
    check("opt54-serverid-no-start", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, now-10);
    leases[@"A"][@"opt_53"] = [NSData dataWithBytes:(const uint8_t[]){5} length:1];
    check("opt53-expired-rejected", YES, NO);
    // Global DNS fallback when per-service DNS key is absent
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200);
    storeValues[@"State:/Network/Global/DNS"] = @{@"ServerAddresses": @[@"223.5.5.5"]};
    {
        FydetabWifiStatus s = FydetabWifiRead(1);
        assert(s.ipv4 && s.dhcp && s.hasDns && !s.router[0]);
        assert(strstr(FydetabWifiDescription(s), "192.0.2.12") && !strstr(FydetabWifiDescription(s), "网关:"));
    }
    reset(); add(@"A", @"en0", valid, @"Manual", 0, 0); check("manual", YES, NO);
    reset(); add(@"A", @"en0", valid, @"Manual", now-5, now+200); check("manual-stale-lease", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", joined-80, now+200); check("pre-reconnect-lease", YES, YES);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); finalState = NW_STA_IDLE; check("link-down-mid-read", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); firstState = NW_STA_IDLE; check("offline", NO, NO);
    reset(); add(@"A", @"en7", valid, @"DHCP", now-5, now+200); check("other-nic", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0); add(@"B", @"en7", valid, @"DHCP", now-5, now+200); check("other-nic-lease", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0); leases[@"B"] = @{@"start":[NSDate dateWithTimeIntervalSinceReferenceDate:now-5]}; check("wrong-service-lease", YES, NO);
    reset(); add(@"A", @"en0", valid, nil, now-5, now+200); check("removed-service", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); storeValues[setup(@"A")] = @{@"__INACTIVE__":@1}; check("disabled-service", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); storeValues[[setup(@"A") stringByAppendingString:@"/IPv4"]] = @{@"ConfigMethod":@"DHCP", @"__INACTIVE__":@1}; check("disabled-ipv4", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); storeValues[[setup(@"A") stringByAppendingString:@"/Interface"]] = @{@"Type":@"Ethernet", @"DeviceName":@"en7"}; check("changed-device", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); storeValues[[setup(@"A") stringByAppendingString:@"/Interface"]] = @{@"Type":@"PPP", @"DeviceName":@"en0"}; check("different-interface-type", NO, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200); add(@"B", @"en0", valid, @"Manual", 0, 0); storeValues[setup(@"A")] = @{@"__INACTIVE__":@1}; check("inactive-lease-and-live-static", YES, NO);
    reset(); add(@"A", @"en0", valid, @"DHCP", 0, 0); add(@"B", @"en0", valid, @"DHCP", now-5, now+200); check("second-service-has-lease", YES, YES);
    reset(); add(@"A", @"en0", @[@"169.254.1.2", @"198.51.100.43"], @"DHCP", now-5, now+200); check("mixed", YES, YES);
    for (id v in @[@"0.0.0.0", @"0.1.2.3", @"127.0.0.1", @"169.254.1.2", @"224.0.0.1", @"255.255.255.255", @"", @"bad", @"::1", @1]) {
        reset(); add(@"A", @"en0", @[v], @"DHCP", now-5, now+200); check("invalid-address", NO, NO);
    }
    reset(); add(@"A", @"en0", valid, @"DHCP", now-5, now+200);
    FydetabWifiStatus st = {.state = NW_STA_UP, .ipv4 = true, .dhcp = true, .dhcpConfig = true, .hasDns = true};
    memcpy(st.ipv4Addr, "192.0.2.12", 11);
    memcpy(st.router, "192.0.2.1", 10);
    [stateKeys removeAllObjects];
    FydetabWifiAddress(CFSTR("en0"), &st);
    if (st.ipv4 || st.dhcp || st.dhcpConfig || st.hasDns || st.ipv4Addr[0] || st.router[0]) {
        ++misses; puts("MISMATCH stale-output-reuse");
    }
    ++total;
    printf("TOTAL %u, mismatches %u\n", total, misses);
    assert(total == 42 && !misses);
  }
}
