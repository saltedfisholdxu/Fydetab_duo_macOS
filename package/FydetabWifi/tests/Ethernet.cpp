// SPDX-License-Identifier: BSD-2-Clause-Patent
// Compile the production en0 receive functions against an mbuf with guard bytes.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
using UInt32 = uint32_t;
constexpr int MBUF_DONTWAIT = 0;
struct __mbuf {
    alignas(8) uint8_t region[2048 + 16];
    uint8_t *base, *data;
    size_t capacity, len, header;
};
using mbuf_t = __mbuf *;
static __mbuf packet;
enum Mode { Good, Fail, Missing, Chain, Short, SetRejected };
static Mode mode;
static unsigned startOffset, allocs, released, received;
static bool outstanding, connected;
static const uint8_t *frame;
static size_t frameLen;

static int mbuf_allocpacket(int how, size_t bytes, unsigned *chunks, mbuf_t *result) {
    assert(!outstanding && how == MBUF_DONTWAIT && chunks && *chunks == 1);
    assert(frameLen <= bytes && bytes <= sizeof(packet.region) - 8);
    ++allocs;
    if (mode == Fail) return 1;
    if (mode == Missing) return 0;
    memset(&packet, 0, sizeof(packet));
    memset(packet.region, 0xa7, sizeof(packet.region));
    packet.base = packet.data = packet.region + 4 + startOffset;
    packet.capacity = mode == Short ? frameLen - 1 : bytes;
    packet.len = packet.header = bytes;
    *result = &packet;
    outstanding = true;
    return 0;
}
static void mbuf_freem(mbuf_t m) {
    assert(outstanding && m == &packet);
    outstanding = false;
    ++released;
}
static mbuf_t mbuf_next(mbuf_t m) { return mode == Chain ? m : nullptr; }
static void *mbuf_datastart(mbuf_t m) { return m->base; }
static size_t mbuf_maxlen(mbuf_t m) { return m->capacity; }
static int mbuf_setdata(mbuf_t m, void *p, size_t n) {
    auto *d = static_cast<uint8_t *>(p);
    if (mode == SetRejected || d < m->base || d+n > m->base+m->capacity) return 1;
    m->data = d;
    m->len = n;
    return 0;
}
static void mbuf_pkthdr_setlen(mbuf_t m, size_t n) { m->header = n; }
struct MockInterface {
    bool getIfnet() { return connected; }
    unsigned inputPacket(mbuf_t m, unsigned n, unsigned options) {
        assert(!options && connected && outstanding);
        assert(m == &packet && m->header == frameLen && m->len == n && n == frameLen);
        assert((reinterpret_cast<uintptr_t>(m->data + 14) & 3u) == 0);
        assert(!memcmp(m->data, frame, frameLen));
        for (auto *b = m->region; b < m->data; ++b) assert(*b == 0xa7);
        for (auto *b = m->data + n; b < m->region + sizeof(m->region); ++b) assert(*b == 0xa7);
        ++received;
        outstanding = false;
        return 1;
    }
};
struct FydetabEthernetController {
    bool fEnabled, fLinkUp;
    MockInterface *fIface;
    void deliverRxMbuf(__mbuf *, UInt32);
};
static FydetabEthernetController *gEthCtrl;
#include "ethernet.inc"
int main() {
    FydetabEthernetController controller{};
    MockInterface iface{};
    uint8_t sample[2049];
    for (unsigned i = 0; i < sizeof sample; ++i) sample[i] = static_cast<uint8_t>(33 * i + 1);
    frame = sample;
    frameLen = 60;
    fydetab_eth_rx_frame(frame, frameLen);
    gEthCtrl = &controller;
    fydetab_eth_rx_frame(nullptr, frameLen);
    assert(!allocs && !outstanding);
    controller.fIface = &iface;
    connected = controller.fEnabled = controller.fLinkUp = true;
    for (startOffset = 0; startOffset < 4; ++startOffset) {
        for (frameLen = 0; frameLen <= sizeof sample; ++frameLen) {
            const bool valid = frameLen >= 14 && frameLen <= 2048;
            const unsigned a = allocs, got = received;
            fydetab_eth_rx_frame(frame, frameLen);
            assert(!outstanding && allocs == a + valid && received == got + valid);
        }
    }
    assert(received == 8140 && gEthRxEnqueued == received && !released);
    frameLen = 1514;
    startOffset = 0;
    for (unsigned k = Fail; k <= SetRejected; ++k) {
        mode = static_cast<Mode>(k);
        unsigned prev = released;
        fydetab_eth_rx_frame(frame, frameLen);
        assert(!outstanding && received == 8140 && released == prev + (k >= Chain));
    }
    mode = Good;
    for (unsigned mask=0;mask<16;++mask) {
        connected = mask & 1;
        controller.fEnabled = mask & 2;
        controller.fLinkUp = mask & 4;
        controller.fIface = mask & 8 ? &iface : nullptr;
        fydetab_eth_rx_frame(frame, frameLen);
        assert(!outstanding && received == 8140u + (mask == 15));
    }
    assert(gEthRxDropped == 15 && gEthRxEnqueued == received);
    assert(gEthRxInvalid == 62 && gEthRxNoBuf == 5);
    fydetab_eth_stats();
    puts("PASS en0 receive alignment and bytes, 8140 frames, 5 buffer faults, 16 interface states");
}
