// SPDX-License-Identifier: BSD-2-Clause-Patent
// Offline control-ring replay. The production parser, descriptors, ring
// indexing, service loop and synchronous command are compiled in ioctl.inc.
#include "FydetabWifiControl.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <initializer_list>

static bool gFirmwareHalted, fillOnSubmit, full;
static unsigned submitted, returned[8];
static uint16_t endOfBatch;
static uint64_t ticks;
static uint64_t nowUs() { return ticks += 100; }
static void idle(unsigned &spins) { assert(++spins < 32); }
static void dmaFlush(const void *, size_t) {}
static void ringDoorbell();
static uint16_t readRingIdx(const uint8_t *, uint32_t);
static void writeRingIdx(uint8_t *, uint32_t, uint16_t) {}
static unsigned gBar0;
static struct Reg { unsigned mailboxint, intFn0; } reg, *gReg = &reg;
static uint32_t rd32(unsigned, unsigned) { return 0; }
static void wr32(unsigned, unsigned, unsigned) { assert(false); }
static void handleMbData() { assert(false); }
#include "ioctl.inc"

static uint8_t ctrl[kRingCtrlSubDepth * sizeof(MsgIoctlReq)];
static uint8_t completion[kRingCtrlCplDepth * sizeof(MsgIoctlResp)];
static uint8_t request[kNumIoctlReqBufs][kIoctlBufSize], reply[kNumIoctlRespBufs][kIoctlBufSize];
static_assert(sizeof returned / sizeof *returned == kNumIoctlRespBufs);

static uint16_t readRingIdx(const uint8_t *, uint32_t offset) {
    if (offset == 2) return endOfBatch;
    if (offset != 0) return 0;
    return full ? gRings[0].rPtr : gRings[0].wPtr;
}
static void ringDoorbell() {
    auto &r = gRings[0];
    const auto *m = reinterpret_cast<const MsgCommonHdr *>(r.buf + ((r.wPtr + r.depth - 1) % r.depth) * r.itemLen);
    assert(!full);
    if (m->msgtype == kMsgIoctlRespBufPost) {
        const unsigned idx = m->request_id - kPktIdIoctlBase;
        assert(idx < kNumIoctlRespBufs);
        ++returned[idx];
    } else {
        assert(m->msgtype == kMsgIoctlPtrReq);
        ++submitted;
        if (fillOnSubmit) {
            full = true;
            r.rPtr = (r.wPtr + 1) % r.depth;
        }
    }
}

static void inject(uint32_t pid, uint16_t tid, int status = 0, uint8_t type = kMsgIoctlCmplt) {
    MsgIoctlResp msg{};
    msg.msg.msgtype = type;
    msg.msg.request_id = pid;
    msg.compl_hdr.status = static_cast<uint16_t>(status);
    msg.trans_id = tid;
    msg.resp_len = 1;
    memcpy(completion + endOfBatch * sizeof msg, &msg, sizeof msg);
    endOfBatch = (endOfBatch + 1) % kRingCtrlCplDepth;
    assert(endOfBatch != gRings[2].rPtr);
}

static void configure(unsigned version) {
    struct { unsigned version, dmaIdxSz; } gSh{version, version == 5 ? 0u : 2u};
#include "layout.inc"
    assert(idxStep == (version == 5 ? 4 : 2));
    assert(items[0] == sizeof(MsgIoctlReq) && items[2] == sizeof(MsgIoctlResp));
    for (unsigned i = 0; i < 5; ++i) {
        gRings[i] = {};
        gRings[i].depth = depths[i];
        gRings[i].itemLen = items[i];
        gRings[i].tcmWOff = i;
    }
    gRings[0].buf = ctrl;
    gRings[2].buf = completion;
    for (unsigned i = 0; i < kNumIoctlReqBufs; ++i) {
        gIoctlReqVirt[i] = request[i];
        gIoctlReqPhys[i] = 0x100000u + i * kIoctlBufSize;
        gIoctlReqInUse[i] = false;
        gIoctlReqTimedOut[i] = false;
        gIoctlReqTid[i] = 0;
        gIoctlReqWipe[i] = 0;
        gIoctlReqTimedOutUs[i] = 0;
    }
    gIoctlReqCursor = 0;
    gStatIoctlTimeouts = 0;
    for (unsigned i = 0; i < kNumIoctlRespBufs; ++i) {
        gIoctlRespVirt[i] = reply[i];
        reply[i][0] = 10 + i;
    }
    endOfBatch = gRings[2].rPtr = kRingCtrlCplDepth - 1;
    assert(gIoctlState == kIoctlIdle && !gIoctlReturned);
    gIoctlSeen = 0;
    gTransId = 0xfffe;
}

static void run(unsigned version) {
    configure(version);
    for (bool ack : {false, true}) {
        for (unsigned pos = 0; pos < kNumIoctlRespBufs; ++pos) {
            memset(returned, 0, sizeof returned);
            const uint16_t tid = gTransId + 1;
            if (ack) inject(0xfffe, tid, 0, kMsgIoctlPtrReqAck);
            inject(0, tid);
            inject(0xffffffffu, tid);
            inject(kPktIdEventBase, tid);
            for (unsigned i = 0; i < kNumIoctlRespBufs; ++i)
                inject(kPktIdIoctlBase + i, i == pos ? tid : tid - 20, i == pos ? 0 : -7);
            inject(kPktIdIoctlBase + pos, tid, -8);
            uint8_t out = 0;
            assert(!dcmd(kCmdGetBssid, false, nullptr, 0, &out, 1, 1));
            assert(out == 10 + pos);
            inject(kPktIdIoctlBase + pos, tid);
            service();
            for (unsigned n : returned) assert(n == 1);
        }
    }

    // All slots are valid, but only the first matching completion decides
    // the result. Hold the entire batch until the full H2D ring drains.
    memset(returned, 0, sizeof returned);
    fillOnSubmit = true;
    for (unsigned i = 0; i < kNumIoctlRespBufs; ++i)
        inject(kPktIdIoctlBase + i, gTransId + 1, i ? -7 : 0);
    uint8_t out = 0;
    assert(!dcmd(kCmdGetBssid, false, nullptr, 0, &out, 1, 1) && out == 10);
    service();
    for (unsigned n : returned) assert(!n);
    unsigned before = submitted;
    assert(dcmd(kCmdGetBssid, false, nullptr, 0, &out, 1, 1) == kErrSend && before == submitted);
    fillOnSubmit = full = false;
    service(); service();
    for (unsigned n : returned) assert(n == 1);

    // A timeout quarantines its DMA buffer (keeping in-flight PMK untouched
    // until late completion or reclaim) while resetting gIoctlState to idle
    // so subsequent control IOCTLs never permanently freeze (boot-67 P1).
    uint8_t synthetic[132];
    memset(synthetic, 0xa5, sizeof synthetic);
    const unsigned timedOutSlot = gIoctlReqCursor;
    const uint16_t timedOutTid = static_cast<uint16_t>(gTransId + 1);
    inject(0xfffe, timedOutTid, 0, kMsgIoctlPtrReqAck);
    inject(0, timedOutTid);
    assert(dcmd(kCmdSetWsecPmk, true, synthetic, sizeof synthetic, nullptr, 0, 1) == kErrTimeout);
    assert(gIoctlState == kIoctlIdle && gIoctlReqInUse[timedOutSlot] && gIoctlReqTimedOut[timedOutSlot]);
    assert(!memcmp(synthetic, request[timedOutSlot], sizeof synthetic) && submitted == before + 1);
    // Stale unrelated completion must not release or touch the quarantined slot.
    inject(kPktIdIoctlBase + 1, static_cast<uint16_t>(timedOutTid - 3));
    service();
    assert(gIoctlReqInUse[timedOutSlot] && !memcmp(synthetic, request[timedOutSlot], sizeof synthetic));
    // Follow-on IOCTL must immediately succeed on a fresh slot without touching quarantined DMA.
    inject(kPktIdIoctlBase + 2, static_cast<uint16_t>(gTransId + 1));
    assert(dcmd(kCmdDisassoc, true, nullptr, 0, nullptr, 0, 1) == 0);
    assert(submitted == before + 2);
    assert(gIoctlReqInUse[timedOutSlot] && !memcmp(synthetic, request[timedOutSlot], sizeof synthetic));
    // Late completion for the quarantined tid erases PMK and releases its slot.
    inject(kPktIdIoctlBase, timedOutTid);
    service();
    assert(!gIoctlReqInUse[timedOutSlot] && !gIoctlReqTimedOut[timedOutSlot]);
    for (unsigned i = 0; i < sizeof synthetic; ++i) assert(!request[timedOutSlot][i]);

    // Burst of silent drops (never replied): all slots quarantine safely without
    // overwriting DMA, and after kIoctlQuarantineReclaimUs the oldest slot wipes & recovers.
    for (unsigned s = 0; s < kNumIoctlReqBufs; ++s) {
        assert(dcmd(kCmdSetWsecPmk, true, synthetic, sizeof synthetic, nullptr, 0, 1) == kErrTimeout);
        assert(gIoctlState == kIoctlIdle);
    }
    const unsigned fullBefore = submitted;
    assert(dcmd(kCmdDisassoc, true, nullptr, 0, nullptr, 0, 1) == kErrTimeout);
    assert(submitted == fullBefore);
    ticks += kIoctlQuarantineReclaimUs;
    inject(kPktIdIoctlBase, static_cast<uint16_t>(gTransId + 1));
    assert(dcmd(kCmdDisassoc, true, nullptr, 0, nullptr, 0, 1) == 0);
    assert(submitted == fullBefore + 1);
    // Advance past reclaim for the other 3 quarantined slots and verify full wipe on reclaim.
    for (unsigned s = 0; s + 1 < kNumIoctlReqBufs; ++s) {
        ticks += kIoctlQuarantineReclaimUs;
        inject(kPktIdIoctlBase + s, static_cast<uint16_t>(gTransId + 1));
        assert(dcmd(kCmdDisassoc, true, nullptr, 0, nullptr, 0, 1) == 0);
    }
    for (unsigned s = 0; s < kNumIoctlReqBufs; ++s) {
        assert(!gIoctlReqInUse[s] && !gIoctlReqTimedOut[s] && !gIoctlReqWipe[s]);
        for (unsigned i = 0; i < sizeof synthetic; ++i) assert(!request[s][i]);
    }

    for (int status : {0, -7}) {
        const unsigned pmkSlot = gIoctlReqCursor;
        inject(kPktIdIoctlBase, gTransId + 1, status);
        assert(dcmd(kCmdSetWsecPmk, true, synthetic, sizeof synthetic, nullptr, 0, 1) == status);
        for (unsigned i = 0; i < sizeof synthetic; ++i) assert(!request[pmkSlot][i]);
    }
    assert(gIoctlState == kIoctlIdle && !gIoctlReturned);
    // Reuse a previously seen pair on a real 16-bit transaction rollover.
    const uint16_t start = gTransId;
    const unsigned old = returned[0];
    for (unsigned i = 0; i < 65536; ++i) {
        inject(kPktIdIoctlBase, gTransId + 1);
        assert(!dcmd(kCmdDisassoc, true, nullptr, 0, nullptr, 0, 1));
    }
    assert(gTransId == start && returned[0] == old + 65536);
    std::printf("PASS MsgBuf v%u control ring, 16 batches +/- ACK, saturation, timeout recovery + DMA quarantine/reclaim, 65536 commands\n", version);
}
int main() {
    for (unsigned version : {5u, 6u, 7u}) run(version);
}
