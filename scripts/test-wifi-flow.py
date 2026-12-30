#!/usr/bin/env python3
"""Compile the real AP6275P TX paths with host-memory rings, no device access."""
from pathlib import Path
import argparse
import os
import subprocess
import tempfile

PRELUDE = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
static uint64_t clockMs;
static uint64_t nowMs() { return clockMs; }
static bool held;
static int gLock;
static void IOLockLock(int) { assert(!held); held = true; }
static void IOLockUnlock(int) { assert(held); held = false; }
static void dmaFlush(const void *, size_t) {}
static void writeRingIdx(uint8_t *, uint32_t, uint16_t) {}
static int nwLog(const char *, ...) { return 0; }
#define printf nwLog
"""
STUBS = r"""
static unsigned creates, deletes, posts;
static bool full;
static uint8_t ctrl[40];
static uint8_t wire[kFlowRingDepth * sizeof(MsgTxPost)];
static uint8_t packets[kNumTxDataBufs][kPktBufSize];
static constexpr unsigned NW_STA_UP = 6;
static struct { unsigned state; uint8_t bssid[6]; } gSt;
static uint8_t gMac[6];
static unsigned ringAvailWrite(MsgRing &ring) {
    return &ring == gRings ? !full : 1u;
}
static uint8_t *ringReserveWrite(MsgRing &ring) {
    if (!ringAvailWrite(ring)) return nullptr;
    if (&ring == gRings) return ctrl;
    assert(&ring == &gTxFlowRing);
    uint8_t *slot = ring.buf + ring.wPtr * ring.itemLen;
    ring.wPtr = (ring.wPtr + 1u) % ring.depth;
    return slot;
}
static void ringCommitWrite(MsgRing &ring, const void *slot) {
    assert(!held);
    auto *hdr = static_cast<const MsgCommonHdr *>(slot);
    if (&ring == gRings) {
        assert(!full);
        if (hdr->msgtype == kMsgFlowRingCreate) {
            assert(static_cast<const MsgFlowRingCreate *>(slot)->flow_ring_id == 2);
            ++creates;
        } else {
            assert(hdr->msgtype == kMsgFlowRingDelete);
            assert(static_cast<const MsgFlowRingDelete *>(slot)->flow_ring_id == 2);
            ++deletes;
        }
    } else {
        assert(hdr->msgtype == kMsgTxPost && hdr->request_id >= 1 &&
               hdr->request_id <= kNumTxDataBufs && gTxInUse[hdr->request_id - 1]);
        ++posts;
    }
}
static void processMsg(const uint8_t *buf) {
    const auto *hdr = reinterpret_cast<const MsgCommonHdr *>(buf);
    switch (hdr->msgtype) {
"""
TAIL = r"""
    default: assert(false);
    }
}
"""
CASES = r"""
#undef printf
static void reply(uint8_t type, uint16_t status = 0, uint16_t ring = 2) {
    MsgFlowRingResp response = {};
    response.msg.msgtype = type;
    response.compl_hdr.status = status;
    response.compl_hdr.flow_ring_id = ring;
    processMsg(reinterpret_cast<const uint8_t *>(&response));
}
static void complete(unsigned id) {
    MsgTxStatus tx = {};
    tx.msg.msgtype = kMsgTxStatus;
    tx.msg.request_id = id;
    tx.compl_hdr.flow_ring_id = 2;
    processMsg(reinterpret_cast<const uint8_t *>(&tx));
}
static void reset() {
    gRings[0].itemLen = sizeof(ctrl);
    gTxFlowRing = {};
    gTxFlowRing.buf = wire;
    gTxFlowRing.depth = kFlowRingDepth;
    gTxFlowRing.itemLen = sizeof(MsgTxPost);
    memset(wire, 0x57, sizeof(wire));
    memset(gTxInUse, 0, sizeof(gTxInUse));
    for (unsigned i = 0; i < kNumTxDataBufs; ++i) gTxVirt[i] = packets[i];
    clockMs = 100;
    gTxIn = gTxOut = gTxFreeCursor = creates = deletes = posts = 0;
    gStatTxCmplt = gStatTxPost = 0;
    full = false;
    gFlowState = kFlowClosed;
    gSt.state = NW_STA_UP;
}
static void enqueue() {
    assert(gTxIn - gTxOut < kTxSlots);
    auto &pkt = gTxQ[gTxIn++ % kTxSlots];
    pkt.length = 64;
    memset(pkt.data, 0x5a, pkt.length);
}
static void openAndPost(unsigned n) {
    reset();
    for (unsigned i = 0; i < n; ++i) enqueue();
    assert(txPump() && gFlowState == kFlowCreating && creates == 1);
    reply(kMsgFlowRingCreateCmplt);
    assert(gFlowState == kFlowOpen);
    assert(txPump() && posts == n && gTxInUse[0]);
}
#ifdef CHECK_OLD
int main() {
    unsigned hazards = 0;
    openAndPost(1);
    full = true;
    deleteTxFlowRing();
    if (!deletes && !gTxInUse[0] && gFlowState == kFlowClosed) ++hazards;
    full = false;
    enqueue();
    (void)txPump();
    if (creates == 2 && !deletes) ++hazards;
    reset(); enqueue(); (void)txPump();
    deleteTxFlowRing();
    reply(kMsgFlowRingCreateCmplt);
    if (gFlowState == kFlowOpen) ++hazards;
    reset(); enqueue(); (void)txPump(); clockMs += 3001;
    (void)txPump(); (void)txPump();
    if (creates == 2 && !deletes) ++hazards;
    openAndPost(1); deleteTxFlowRing();
    reply(kMsgFlowRingDeleteCmplt, 1);
    if (gFlowState == kFlowClosed) ++hazards;
    complete(1);
    assert(hazards == 5);
    puts("BASELINE reproduced 5 unsafe flow transitions");
}
#else
static void blocked() {
    const unsigned nc = creates, nd = deletes, np = posts;
    assert(gFlowState == kFlowBlocked && retiringTxFlow());
    const bool owned = txOwned();
    reply(kMsgFlowRingCreateCmplt);
    reply(kMsgFlowRingDeleteCmplt);
    complete(1);
    deleteTxFlowRing();
    full = false;
    advanceTxFlow();
    enqueue();
    assert(!txPump() && creates == nc && deletes == nd && posts == np &&
           gFlowState == kFlowBlocked && txOwned() == owned);
}
static void expire() {
    clockMs += kFlowTimeoutMs;
    advanceTxFlow();
    blocked();
}
int main() {
    // A blocked control queue must not reset DMA or consume a TX payload.
    reset(); enqueue(); full = true;
    for (int i = 0; i < 3; ++i) assert(!txPump());
    assert(!creates && gFlowState == kFlowWantCreate && wire[0] == 0x57 && !gTxOut);
    deleteTxFlowRing();
    assert(!deletes && gFlowState == kFlowClosed);
    (void)txPump(); full = false;
    assert(txPump() && creates == 1 && gFlowState == kFlowCreating);
    reply(kMsgFlowRingCreateCmplt, 0, 7);
    assert(gFlowState == kFlowCreating);
    deleteTxFlowRing(); deleteTxFlowRing();
    advanceTxFlow();
    assert(gFlowState == kFlowCancelling && !deletes && !txPump());
    reply(kMsgFlowRingCreateCmplt);
    assert(gFlowState == kFlowWantDelete && !txPump());
    advanceTxFlow();
    advanceTxFlow();
    assert(gFlowState == kFlowDeleting && deletes == 1);
    reply(kMsgFlowRingDeleteCmplt);
    assert(gFlowState == kFlowClosed && !posts);
    puts("PASS control saturation, cancellation before and after CREATE, late CREATE");
    // Both legal orders of independent control and TX completion queues.
    for (unsigned ackAt = 0; ackAt <= 8; ++ackAt) {
        openAndPost(8);
        full = true;
        deleteTxFlowRing(); advanceTxFlow();
        assert(!deletes && txOwned() && gFlowState == kFlowWantDelete);
        enqueue();
        assert(!txPump() && creates == 1 && posts == 8);
        full = false;
        advanceTxFlow();
        deleteTxFlowRing();
        assert(deletes == 1 && gFlowState == kFlowDeleting);
        reply(kMsgFlowRingDeleteCmplt, 0, 7);
        reply(kMsgFlowRingCreateCmplt);
        assert(gFlowState == kFlowDeleting);
        uint8_t oldWire[sizeof wire];
        memcpy(oldWire, wire, sizeof wire);
        for (unsigned pos = 0; pos <= 8; ++pos) {
            assert(retiringTxFlow() && !txPump());
            assert(!memcmp(oldWire, wire, sizeof wire) && creates == 1 && posts == 8);
            if (pos == ackAt) reply(kMsgFlowRingDeleteCmplt);
            else {
                unsigned id = pos + (pos < ackAt);
                complete(id); complete(id);
            }
        }
        assert(gStatTxCmplt == 8 && !txOwned() && gFlowState == kFlowClosed);
        assert(txPump() && creates == 2);
        reply(kMsgFlowRingDeleteCmplt);
        assert(gFlowState == kFlowCreating && !txPump());
        reply(kMsgFlowRingCreateCmplt);
        assert(txPump() && posts == 9);
    }
    puts("PASS 9 DELETE/TX interleavings, saturated delete, wrong ring and duplicate completions");
    reset(); enqueue(); full = true; (void)txPump(); expire();
    reset(); enqueue(); (void)txPump(); expire();
    reset(); enqueue(); (void)txPump(); deleteTxFlowRing(); expire();
    openAndPost(1); deleteTxFlowRing(); full = true; expire();
    openAndPost(1); deleteTxFlowRing(); advanceTxFlow(); expire();
    openAndPost(1); deleteTxFlowRing(); advanceTxFlow();
    reply(kMsgFlowRingDeleteCmplt); assert(gFlowState == kFlowDraining); expire();
    reset(); enqueue(); (void)txPump(); reply(kMsgFlowRingCreateCmplt, 1); blocked();
    openAndPost(1); deleteTxFlowRing(); advanceTxFlow(); reply(kMsgFlowRingDeleteCmplt, 2); blocked();
    reset(); gTxInUse[2] = true; enqueue(); (void)txPump(); blocked();
    puts("PASS 6 timeouts, CREATE/DELETE errors, late callbacks and outstanding DMA quarantine");
}
#endif
"""


def section(src, start, end):
    assert src.count(start) == 1, start
    at = src.index(start)
    return src[at:src.index(end, at)]


def run(source, tmp, baseline=False):
    w = source.read_text()
    if not baseline:
        worker = section(w, "void stationMain() {", "void wifiStationThread(")
        assert worker.index("advanceTxFlow();") < worker.index("if (!retiringTxFlow()) busy |= handleRequests();")
        assert worker.index("if (gFlowState == kFlowBlocked) break;") < worker.index("busy |= txPump();")
    unit = "\n".join([
        PRELUDE,
        section(w, "enum : uint8_t {\n  kMsgGenStatus", "// ---- Little/Big endian"),
        section(w, "constexpr unsigned kRingCtrlSubDepth", "uint16_t readRingIdx("),
        section(w, "enum FlowState {", "void processMsg("),
        section(w, "constexpr unsigned kTxSlots", "nw_wifi_events gEv"),
        STUBS,
        section(w, "    case kMsgTxStatus: {", "    case kMsgGenStatus:"),
        TAIL,
        section(w, "void deleteTxFlowRing() {", "void finishConnect("),
        section(w, "int allocTxSlot() {", "void onData("),
        CASES,
    ])
    cpp = tmp / ("old.cpp" if baseline else "new.cpp")
    cpp.write_text(unit)
    binary = cpp.with_suffix("")
    flags = ["-DCHECK_OLD"] if baseline else []
    subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-const-variable", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", *flags, cpp, "-o", binary],
                   env={**os.environ, "TMPDIR": str(tmp)}, check=True)
    subprocess.run([binary], check=True, timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="unfixed original source for negative replay")
    args = parser.parse_args()
    d = Path(__file__).resolve().parent
    source = d.parent / "package/FydetabWifi/FydetabWifi.cpp"
    with tempfile.TemporaryDirectory() as temp:
        if args.baseline:
            run(args.baseline, Path(temp), baseline=True)
        run(source, Path(temp))


if __name__ == "__main__":
    main()
