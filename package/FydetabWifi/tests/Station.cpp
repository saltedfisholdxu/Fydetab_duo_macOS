// SPDX-License-Identifier: BSD-2-Clause-Patent
// Offline driver test. station.inc is generated from the same sources as the kernel.
#include "FydetabWifiControl.h"
#include <cassert>
#include <cstdio>
#include <cstdarg>
#include <cstring>
#include <cerrno>
#include <initializer_list>

struct FakeLock { bool held; } storage, *gLock = &storage;
static void IOLockLock(FakeLock *l) { assert(!l->held); l->held = true; }
static void IOLockUnlock(FakeLock *l) { assert(l->held); l->held = false; }
static bool IOLockTryLock(FakeLock *l) { if (l->held) return false; IOLockLock(l); return true; }

static uint64_t clockMs;
static uint64_t nowMs() { return clockMs; }
static int iovarSet(const char *, const uint8_t *, unsigned);
static bool failSetup, failPmk;
static int disassocRc;
static bool loseCarrier;
void linkLost(int);
static void deleteTxFlowRing() {}
static int cmdSetInt(unsigned, unsigned) { return failSetup ? -1 : 0; }
static int bsscfgSetInt(const char *, unsigned) { return 0; }
static int iovarSetInt(const char *, unsigned) { return 0; }
static int bsscfgSet(const char *, const uint8_t *, unsigned) { return 0; }
constexpr unsigned kCmdSetInfra = 20, kCmdSetWsecPmk = 268, kCmdSetSsid = 26, kCmdDisassoc = 52;
static int dcmd(unsigned cmd, bool, const uint8_t *in, unsigned size, uint8_t *, unsigned) {
    assert(!gLock->held);
    if (cmd == kCmdSetWsecPmk) {
        assert(in && size == 132);
        if (failPmk) return -1;
    }
    if (cmd == kCmdDisassoc) {
        if (loseCarrier) linkLost(1);
        return disassocRc;
    }
    return 0;
}
static void refreshStatus(bool) {}

using UInt32 = uint32_t;
struct __mbuf {
    size_t len;
    unsigned freed;
    bool invalid;
    uint8_t first[8], rest[1592];
};
static size_t mbuf_pkthdr_len(__mbuf *m) { return m->len; }
static int mbuf_copydata(__mbuf *m, unsigned offset, unsigned n, void *data) {
    assert(!offset && n >= 14 && n <= 1600);
    if (m->invalid) return EINVAL;
    memcpy(data, m->first, 8);
    memcpy(static_cast<uint8_t *>(data) + 8, m->rest, n - 8);
    return 0;
}

using IOReturn = int;
using task_t = int;
constexpr int kIOReturnSuccess = 0, kIOReturnBadArgument = 1, kIOReturnNotPrivileged = 2;
constexpr int kIOReturnBusy = 3, kIOReturnNotReady = 4;
constexpr int kIOClientPrivilegeAdministrator = 0, kIOClientPrivilegeConsoleUser = 1,
              kIOClientPrivilegeConsoleSession = 2;
static bool privileges[3];
static int current_task() { return 1; }
struct IOUserClient {
    static int clientHasPrivilege(int task, int privilege) {
        assert(task == 1);
        return privileges[privilege] ? kIOReturnSuccess : kIOReturnNotPrivileged;
    }
};
struct OSObject { virtual ~OSObject() = default; };
#define OSDynamicCast(type, expr) dynamic_cast<type *>(expr)
struct OSNumber : OSObject {
    unsigned bits = 32;
    uint64_t value = 42;
    unsigned numberOfBits() { return bits; }
    uint64_t unsigned64BitValue() { return value; }
    uint32_t unsigned32BitValue() { return static_cast<uint32_t>(value); }
};
struct OSData : OSObject {
    FydetabWifiRequest bytes = {};
    unsigned length = sizeof(bytes);
    unsigned getLength() { return length; }
    const void *getBytesNoCopy() { return &bytes; }
};
struct OSDictionary : OSObject {
    unsigned count = 1;
    OSNumber *desktop = nullptr;
    OSNumber *menuDiag = nullptr, *menuTrace = nullptr, *console = nullptr, *widget = nullptr, *widgetState = nullptr, *widgetLog = nullptr, *weather = nullptr;
    OSObject *screen = nullptr, *brightness = nullptr;
    OSData *data = nullptr;
    unsigned getCount() { return count; }
    OSObject *getObject(const char *key) {
        if (!strcmp(key, FY_WIFI_COMMAND)) return data;
        if (!strcmp(key, "FydetabDesktopStatus")) return desktop;
        if (!strcmp(key, "FydetabMenuDiag")) return menuDiag;
        if (!strcmp(key, "FydetabWeatherState")) return weather;
        if (!strcmp(key, "FydetabScreenAspect")) return screen;
        if (!strcmp(key, "FydetabBrightness")) return brightness;
        if (!strcmp(key, "FydetabWidgetLog")) return widgetLog;
        if (!strcmp(key, "FydetabWidgetState")) return widgetState;
        if (!strcmp(key, "FydetabWidgetTrace")) return widget;
        if (!strcmp(key, "FydetabMenuTrace")) return menuTrace;
        if (!strcmp(key, "FydetabConsoleStage")) return console;
        return nullptr;
    }
};
struct FydetabEthernetController {
    bool fEnabled = false, fLinkUp = false;
    void freePacket(__mbuf *m, unsigned) { assert(m->freed++ == 0); }
    UInt32 outputPacket(__mbuf *, void *);
    IOReturn setProperties(OSObject *);
};
static unsigned sessions, weatherStates;
static void beginKeyboardCheck() { ++sessions; }
static unsigned rx, notifications, menuDiagNotes, traces, stages, widgets, states, widgetLogs;
static void deliver(const uint8_t *frame, size_t length) {
    assert(frame && length == 60 && !gLock->held);
    ++rx;
}
static unsigned aspectCalls, aspectNotes, lastAspect;
static void captureAspect(unsigned aspect) {
    assert(aspect == 1 || aspect == 2);
    lastAspect = aspect;
    ++aspectCalls;
}
static void (*aspectSink)(unsigned) = captureAspect;
static int record(const char *fmt, ...) {
    if (!strcmp(fmt, "fydetab: screen-aspect=%u\n")) {
        va_list args;
        va_start(args, fmt);
        assert(va_arg(args, unsigned) == lastAspect);
        va_end(args);
        ++aspectNotes;
    }
    if (strstr(fmt, "desktop state=")) ++notifications;
    if (strstr(fmt, "menu-diag ")) ++menuDiagNotes;
    if (strstr(fmt, "weather-state=")) ++weatherStates;
    if (strstr(fmt, "widget-log=")) ++widgetLogs;
    if (strstr(fmt, "widget-state=")) ++states;
    if (strstr(fmt, "widget-trace=")) ++widgets;
    if (strstr(fmt, "menu-trace=")) ++traces;
    if (strstr(fmt, "console-stage=")) ++stages;
    return 0;
}
#define printf record
// The optional HID symbol can be absent in a diagnostic build.
#define fydetab_hid_screen_aspect (*aspectSink)
static FydetabEthernetController *brightnessTarget;
static unsigned brightnessWrites;
static IOReturn brightnessResult;
static IOReturn captureBrightness(FydetabEthernetController *ctrl, unsigned percent) {
    assert(ctrl==brightnessTarget && percent==10+brightnessWrites);
    ++brightnessWrites;
    return brightnessResult;
}
static auto brightnessSink = captureBrightness;
#define fydetab_brightness_set (*brightnessSink)
#include "station.inc"
#undef fydetab_brightness_set
#undef fydetab_hid_screen_aspect
#undef printf

static bool completeInline, scanFails;
static uint16_t lastId;
static void scanned(uint16_t id, bool partial, uint8_t iface = 0) {
    uint8_t body[12 + sizeof(BssInfoLe)] = {};
    put16(body + 8, id);
    put16(body + 10, 1);
    put32(body + 16, sizeof(BssInfoLe));
    Event e{};
    e.data = body; e.dataLen = sizeof(body); e.ifidx = iface;
    e.type = kEvEscanResult;
    e.status = partial ? kEvStatusPartial : 0;
    onEscanResult(e);
}
static int iovarSet(const char *key, const uint8_t *buf, unsigned length) {
    assert(!strcmp(key, "escan") && (length == 108 || length == 116));
    lastId = le16(buf + 6);
    if (completeInline) scanned(lastId, false);
    return scanFails ? -1 : 0;
}
static void signalEvent(uint32_t type, uint32_t status=0, uint32_t flags=0, uint8_t index=0) {
    Event e{};
    e.type = type; e.status = status; e.flags = flags; e.ifidx = index;
    onConnEvent(e);
}
static void testScanTransactions() {
    const auto prev = lastId;
    scanned(prev, true); scanned(prev, false);
    assert(!gScanFinished && !gBssCount);
    assert(!nw_wifi_scan(nullptr,0));
    handleRequests();
    assert(lastId && lastId != prev);
    scanned(prev, true); scanned(prev, false);
    scanned(lastId, true, 1); scanned(lastId, false, 1);
    assert(gScanActive && !gScanFinished && !gBssCount);
    scanned(lastId, true); scanned(lastId, false);
    assert(!gScanActive && gScanFinished && gBssCount == 1);
    timers();
    assert(gSt.state == NW_STA_IDLE && !gScanFinished);
    gScanV2 = completeInline = true;
    assert(!nw_wifi_scan(nullptr,0));
    handleRequests();
    assert(gScanFinished && !gScanActive);
    timers();
    assert(gSt.state == NW_STA_IDLE);
    scanFails = true;
    assert(!nw_wifi_scan(nullptr,0));
    handleRequests();
    assert(!gScanFinished && !gScanActive && gSt.result == NW_RES_FAILED && gSt.state == NW_STA_IDLE);
    gScanV2 = completeInline = scanFails = false;
}
static void testLinkEvents() {
    uint8_t name[] = {0x41};
    char sample[8] = {};
    auto begin = [&](bool secure=true) {
        assert(!nw_wifi_connect(name, 1, nullptr, secure ? sample : nullptr, secure ? sizeof(sample) : 0));
        handleRequests();
        assert(gSt.state == NW_STA_AUTH && gConnecting);
    };
    auto leave = [] {
        nw_wifi_disconnect();
        handleRequests();
        assert(gSt.state == NW_STA_IDLE && !gConnecting);
    };
    // AP6275P join observed on this board, including SET_SSID after key completion.
    begin(); signalEvent(kEvAuth); signalEvent(kEvLink,0,1); signalEvent(kEvAssoc);
    signalEvent(kEvPskSup,6); signalEvent(kEvJoin); signalEvent(kEvSetSsid);
    handleRequests();
    assert(gSt.state == NW_STA_UP);
    leave();
    begin();
    signalEvent(kEvPskSup,6); handleRequests();
    assert(gSt.state != NW_STA_UP);
    signalEvent(kEvLink,0,1,1); handleRequests();
    assert(gSt.state != NW_STA_UP);
    signalEvent(kEvLink,0,1); handleRequests();
    assert(gSt.state == NW_STA_UP);
    leave();
    for (uint32_t type : {kEvLink,kEvDeauth,kEvDeauthInd,kEvDisassoc,kEvDisassocInd}) {
        begin(); signalEvent(kEvAuth); signalEvent(kEvLink,0,1);
        signalEvent(type); signalEvent(kEvPskSup,6); signalEvent(kEvSetSsid); handleRequests();
        assert(!gConnecting && gSt.state == NW_STA_IDLE && gSt.result != NW_RES_OK);
    }
    begin(false);
    signalEvent(kEvLink,0,1);
    signalEvent(kEvPskSup,6); handleRequests();
    assert(gSt.state != NW_STA_UP);
    signalEvent(kEvSetSsid); handleRequests();
    assert(gSt.state == NW_STA_UP);
    leave();
    begin();
    signalEvent(kEvPskSup,6);
    clockMs += kConnectTimeoutMs + 1;
    timers(); handleRequests();
    assert(gSt.state == NW_STA_IDLE && gSt.result == NW_RES_TIMEOUT);
    signalEvent(kEvLink,0,1); signalEvent(kEvPskSup,6); handleRequests();
    assert(gSt.state == NW_STA_IDLE && !gLinkUp);
    for (int rc : {0, -1, -1001, -1002}) {
        for (bool down : {false, true}) {
            begin();
            signalEvent(kEvLink, 0, 1);
            signalEvent(kEvPskSup, 6);
            handleRequests();
            assert(gSt.state == NW_STA_UP);
            disassocRc = rc;
            loseCarrier = down;
            leave();
            assert(gSt.result == (rc && !down ? NW_RES_FAILED : NW_RES_OK));
            assert(!gLinkUp && !gReqDisconnect && !gPendingConnectDone && gTxIn == gTxOut);
            disassocRc = 0;
            loseCarrier = false;
        }
    }
    puts("PASS AP6275P 8 disconnect outcomes with and without carrier loss, then reconnect");
    puts("PASS AP6275P boot-64 order, delayed carrier, link loss, scan generation and inline completion");
}

static void testScreenAspect() {
    FydetabEthernetController eth, other;
    OSDictionary d;
    OSNumber n;
    d.screen = &n;
    n.value = 1;
    for (unsigned mask = 0; mask < 3; ++mask) {
        privileges[1] = mask & 1;
        privileges[2] = mask & 2;
        assert(eth.setProperties(&d) == kIOReturnNotPrivileged);
    }
    privileges[1] = privileges[2] = true;
    d.count = 2;
    assert(eth.setProperties(&d) == kIOReturnBadArgument);
    d.count = 1;
    OSData notNumber;
    d.screen = &notNumber;
    assert(eth.setProperties(&d) == kIOReturnBadArgument);
    d.screen = &n;
    for (unsigned bits : {8u, 16u, 64u}) {
        n.bits = bits;
        assert(eth.setProperties(&d) == kIOReturnBadArgument);
    }
    n.bits = 32;
    for (uint64_t value : {0ull, 3ull, 0xffffffffull, 0x100000001ull}) {
        n.value = value;
        assert(eth.setProperties(&d) == kIOReturnBadArgument);
    }
    n.value = 2;
    aspectSink = nullptr;
    assert(eth.setProperties(&d) == kIOReturnNotReady);
    aspectSink = captureAspect;
    assert(!aspectCalls && !aspectNotes);
    for (unsigned i = 0; i < 8; ++i) {
        privileges[0] = i & 1;
        privileges[1] = privileges[2] = !privileges[0];
        n.value = 1 + i % 2;
        assert(eth.setProperties(&d) == kIOReturnSuccess);
        assert(lastAspect == n.value && aspectCalls == i + 1 && aspectNotes == i + 1);
    }
    n.value = 1;
    assert(other.setProperties(&d) == kIOReturnBusy);
    assert(eth.setProperties(&d) == kIOReturnBusy);
    assert(aspectCalls == 8 && aspectNotes == 8 && lastAspect == 2);
    assert(!sessions && !weatherStates && !gReqConnect && !gReqDisconnect && !gReqScan);
    privileges[0] = privileges[1] = privileges[2] = false;
    puts("PASS screen aspect permissions, validation, optional HID and 8 updates per boot");
}

static void testBrightness() {
    FydetabEthernetController eth;
    OSDictionary d;
    OSNumber n;
    d.brightness=&n;
    brightnessTarget=&eth;
    for (unsigned mask=0; mask<3; ++mask) {
        privileges[1]=mask & 1;
        privileges[2]=mask & 2;
        assert(eth.setProperties(&d)==kIOReturnNotPrivileged);
    }
    privileges[1]=privileges[2]=true;
    d.count=2;
    assert(eth.setProperties(&d)==kIOReturnBadArgument);
    d.count=1;
    OSData data;
    d.brightness=&data;
    assert(eth.setProperties(&d)==kIOReturnBadArgument);
    d.brightness=&n;
    for (unsigned bits : {8u,16u,64u}) {
        n.bits=bits;
        assert(eth.setProperties(&d)==kIOReturnBadArgument);
    }
    n.bits=32;
    for (uint64_t value : {0ull,1ull,9ull,101ull,0xffffffffull,0x10000000aull}) {
        n.value=value;
        assert(eth.setProperties(&d)==kIOReturnBadArgument);
    }
    n.value=10;
    brightnessSink=nullptr;
    assert(eth.setProperties(&d)==kIOReturnNotReady && !brightnessWrites);
    brightnessSink=captureBrightness;
    for (unsigned level=10; level<=100; ++level) {
        privileges[0]=level & 1;
        privileges[1]=privileges[2]=!privileges[0];
        n.value=level;
        brightnessResult = level==42 ? kIOReturnBusy : level==59 ? kIOReturnNotReady : kIOReturnSuccess;
        assert(eth.setProperties(&d)==brightnessResult && brightnessWrites==level-9);
    }
    assert(!gReqConnect && !gReqDisconnect && !gReqScan && !sessions && !weatherStates);
    privileges[0]=privileges[1]=privileges[2]=false;
    brightnessTarget=nullptr;
    puts("PASS brightness permissions, request validation, optional power service and result propagation");
}

int main() {
    testBrightness();
    testScreenAspect();
    FydetabEthernetController eth;
    OSDictionary dict;
    OSData data;
    OSNumber num;
    dict.desktop = &num;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[1] = true;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[2] = true;
    num.bits = 64;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    num.bits = 32; num.value = 0x10000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    num.value = 0xFFFF;
    dict.count = 2;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    dict.count = 1;
    assert(sessions == 0);
    num.value = 0xefff;
    assert(eth.setProperties(&dict) == kIOReturnSuccess && sessions == 0);
    num.value = 0xffff;
    assert(eth.setProperties(&dict) == kIOReturnSuccess && sessions == 1);
    for (unsigned i = 0; i < 30; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    sessions = 0;
    assert(notifications == 16 && !gReqConnect && !gReqDisconnect && !gReqScan);
    dict.desktop = nullptr;
    OSNumber diag;
    dict.menuDiag = &diag;
    diag.bits = 16; diag.value = 1;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0x0100000000000000ULL;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0x00010203ff000371ULL;
    for (unsigned i = 0; i < 20; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(menuDiagNotes == 16);
    dict.menuDiag = nullptr;
    dict.console = &diag;
    diag.value = 0;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32; diag.value = 15;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    privileges[1] = false;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[1] = true;
    for (unsigned i = 0; i < 30; ++i) {
        diag.value = i % 15;
        assert(eth.setProperties(&dict) == kIOReturnSuccess);
    }
    assert(stages == 15 && sessions == 1);
    dict.console = nullptr;
    dict.menuTrace = &diag;
    diag.value = 0x80000000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0x12341234;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32;
    for (unsigned i = 0; i < 18; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(traces == 16 && stages == 15 && notifications == 16);
    dict.menuTrace = nullptr;
    dict.widget = &diag;
    diag.value = 0x1000000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0x40007;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32;
    for (unsigned i = 0; i < 7; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(widgets == 4 && traces == 16 && stages == 15 && notifications == 16);
    dict.widget = nullptr;
    dict.widgetState = &diag;
    diag.value = 0x8000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0x7005;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32;
    privileges[1] = false;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[1] = true;
    for (unsigned i = 0; i < 6; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(states == 4 && widgets == 4 && traces == 16 && stages == 15 && notifications == 16);
    dict.widgetState = nullptr;
    dict.widgetLog = &diag;
    diag.value = 0x10000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 0xa123;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32;
    privileges[1] = false;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[1] = true;
    for (unsigned i = 0; i < 5; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(widgetLogs == 1);
    diag.value = 0x1000;
    for (unsigned i = 0; i < 5; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(widgetLogs == 2 && states == 4 && widgets == 4 && traces == 16 && stages == 15);
    diag.value = 0x18000;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.value = 0x12040;
    for (unsigned i = 0; i < 3; ++i) assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(widgetLogs == 3);
    dict.widgetLog = nullptr;
    dict.weather = &diag;
    diag.value = 64;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 64; diag.value = 1;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    diag.bits = 32;
    privileges[1] = false;
    assert(eth.setProperties(&dict) == kIOReturnNotPrivileged);
    privileges[1] = true;
    for (unsigned i = 0; i < 64; ++i) {
        diag.value = i;
        assert(eth.setProperties(&dict) == kIOReturnSuccess);
    }
    assert(weatherStates == 1 && widgetLogs == 3);
    dict.weather = nullptr;
    dict.data = &data;
    data.bytes.version = FY_WIFI_V1; data.bytes.op = FY_WIFI_SCAN;
    data.length--;
    assert(eth.setProperties(&dict) == kIOReturnBadArgument);
    data.length++;
    assert(eth.setProperties(&dict) == kIOReturnNotReady);
    gReady = true; gSt.state = NW_STA_IDLE;
    assert(eth.setProperties(&dict) == kIOReturnSuccess);
    assert(gSt.state == NW_STA_SCANNING && gReqScan);
    assert(eth.setProperties(&dict) == kIOReturnBusy);
    handleRequests();
    clockMs += 15001;
    timers();
    assert(gSt.state == NW_STA_IDLE && gSt.result == NW_RES_TIMEOUT);
    testScanTransactions();
    testLinkEvents();
    auto &req = data.bytes;
    req.op = FY_WIFI_WPA2;
    req.ssidLength = 2; req.passLength = 8;
    memset(req.ssid, 1, sizeof(req.ssid));
    memset(req.pass, 0x21, sizeof(req.pass));
    failSetup = true;
    assert(!eth.setProperties(&dict));
    assert(eth.setProperties(&dict) == kIOReturnBusy);
    handleRequests();
    assert(gSt.state == NW_STA_IDLE && gSt.result == NW_RES_FAILED);
    for (char c : gReqPass) assert(c == 0);
    failSetup = false; failPmk = true;
    assert(!eth.setProperties(&dict));
    handleRequests();
    assert(gSt.state == NW_STA_IDLE && gSt.result == NW_RES_FAILED);
    // The wire-level IOCTL regression checks DMA erasure on success, refusal and timeout.
    failPmk = false;
    assert(!eth.setProperties(&dict));
    nw_wifi_disconnect();
    for (char c : gReqPass) assert(c == 0);
    handleRequests();
    assert(gSt.state == NW_STA_IDLE && !gReqConnect && !gConnecting);
    assert(!eth.setProperties(&dict));
    handleRequests();
    assert(gConnecting);
    clockMs += kConnectTimeoutMs + 1;
    timers();
    handleRequests();
    assert(gSt.state == NW_STA_IDLE && gSt.result == NW_RES_TIMEOUT);
    assert(!eth.setProperties(&dict));
    handleRequests();
    signalEvent(kEvLink,0,1);
    finishConnect(NW_RES_OK);
    linkLost(0);
    handleRequests();
    assert(gSt.state == NW_STA_IDLE);
    assert(!eth.setProperties(&dict));
    handleRequests();
    signalEvent(kEvLink,0,1);
    finishConnect(NW_RES_OK);
    handleRequests();
    assert(gSt.state == NW_STA_UP && eth.setProperties(&dict) == kIOReturnBusy);
    __mbuf m = {};
    assert(eth.outputPacket(&m, nullptr) == ENETDOWN && m.freed == 1);
    assert(!gEthTxAccepted && gEthTxRefused == 1);
    eth.fLinkUp = eth.fEnabled = true;
    for (size_t n = 0; n < 1650; ++n) {
        m = {};
        m.len = n;
        memset(m.first, 2, sizeof(m.first)); memset(m.rest, 7, sizeof(m.rest));
        UInt32 result = eth.outputPacket(&m, nullptr);
        assert(m.freed == 1);
        if (n < 14 || n > 1600) { assert(result == EMSGSIZE); continue; }
        assert(!result);
        const TxSlot &s = gTxQ[gTxOut++ % kTxSlots];
        assert(s.length == n && s.data[7] == 2 && s.data[8] == 7 && s.data[n - 1] == 7);
    }
    m = {}; m.len = 60; m.invalid = true;
    assert(eth.outputPacket(&m, nullptr) == EINVAL && m.freed == 1);
    assert(gEthTxAccepted == 1587 && gEthTxRefused == 65);
    gEv.rx = deliver;
    uint8_t frame[60] = {};
    onData(frame, sizeof frame);
    assert(rx == 1);
    IOLockLock(gLock);
    assert(nw_wifi_tx(frame, sizeof frame) != 0);
    IOLockUnlock(gLock);
    for (unsigned i = 0; i < kTxSlots; ++i) assert(!nw_wifi_tx(frame, sizeof frame));
    assert(nw_wifi_tx(frame, sizeof frame) != 0);
    linkLost(1);
    onData(frame, sizeof frame);
    assert(rx == 1 && gTxOut == gTxIn && nw_wifi_tx(frame, sizeof frame) != 0);
    assert(!gLock->held);
    puts("PASS AP6275P request authorization, loss, timeout, setup failure, request erasure, TX/RX and queue saturation");
}
