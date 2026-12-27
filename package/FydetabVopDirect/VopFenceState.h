// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure, host-testable Mali-G610 <-> NativeLegacyDisplay swap fence tracker for RK3588 VOP2 direct scanout.
//
// Design invariants (fixing Boot #9 200 us premature fence retirement):
//   1. Snapshots are captured at validateSwap() arrival (noteSwap), keyed by (request, monotonic swapSeq)
//      so jobs submitted AFTER swap arrival are never captured and reused request pointers are never aliased.
//   2. Polling a pending fence NEVER keys off NativeLegacyDisplay's mutable DirectSlot::used (`mappingSerial`),
//      which increments on every 200 us fenceTimer kickOnce() -> directSlot() call.
//   3. While a swap's Mali jobs are still running (mali_fence_done == 0 and elapsed < 250 ms), `gen` does NOT
//      advance and `retired == gen - 1` stays strictly behind `fenceTarget == gen`.
//   4. Lock contention (mali_fence_take/done == -1) returns false + kContended without dropping the snapshot
//      or advancing `gen`.
//   5. A 250 ms safety timeout invokes mali_fence_describe() and releases the flip so a hung GPU job never
//      deadlocks the display work loop.
#pragma once
#include <stdint.h>
#include <string.h>

namespace fydetab_vop {

constexpr unsigned kFenceCap = 16;
constexpr unsigned kSwapRingSize = 8;
constexpr uint64_t kFenceTimeoutNs = 250000000ULL;

struct SwapSnapshot {
    const void *request = nullptr;
    uint64_t seq = 0;
    bool valid = false;
    bool taken = false;
    uint32_t count = 0;
    uint64_t entries[kFenceCap * 3] = {};
};

struct FenceStats {
    uint32_t arrivedBusy = 0;
    uint32_t waitedFlips = 0;
    uint32_t doneFlips = 0;
    uint32_t timeouts = 0;
    uint32_t contentions = 0;
    uint32_t maxWaitUs = 0;
};

class FenceTracker {
    SwapSnapshot ring_[kSwapRingSize] = {};
    unsigned ringWrite_ = 0;
    uint64_t nextSwapSeq_ = 0;

    const void *activeRequest_ = nullptr;
    bool armed_ = false;
    const void *armedRequest_ = nullptr;
    uint64_t armedSeq_ = 0;
    uint32_t armedCount_ = 0;
    uint64_t armedEntries_[kFenceCap * 3] = {};
    uint64_t armedStartNs_ = 0;
    uint32_t gen_ = 1;

    FenceStats stats_ = {};

    int findRingLocked(const void *request) const {
        if (!request) return -1;
        for (unsigned i = 0; i < kSwapRingSize; ++i) {
            if (ring_[i].valid && ring_[i].request == request) return static_cast<int>(i);
        }
        return -1;
    }

 public:
    void reset() {
        memset(ring_, 0, sizeof(ring_));
        ringWrite_ = 0;
        nextSwapSeq_ = 0;
        activeRequest_ = nullptr;
        armed_ = false;
        armedRequest_ = nullptr;
        armedSeq_ = 0;
        armedCount_ = 0;
        memset(armedEntries_, 0, sizeof(armedEntries_));
        armedStartNs_ = 0;
        gen_ = 1;
        stats_ = {};
    }

    const FenceStats &stats() const { return stats_; }
    bool isArmed() const { return armed_; }
    uint32_t currentGen() const { return gen_; }

    // Called from validateSwap() (client thread) with the snapshot taken OUTSIDE the ring lock.
    template <typename LockFn, typename UnlockFn>
    void recordSwap(const void *request, bool taken, uint32_t count, const uint64_t *entries,
                    LockFn &&lockRing, UnlockFn &&unlockRing) {
        if (!request) return;
        lockRing();
        int idx = findRingLocked(request);
        if (idx < 0) {
            idx = static_cast<int>(ringWrite_ & (kSwapRingSize - 1u));
            ++ringWrite_;
        }
        SwapSnapshot &s = ring_[idx];
        s.request = request;
        s.seq = ++nextSwapSeq_;
        s.valid = true;
        s.taken = taken;
        s.count = count;
        if (taken && entries && count > 0 && count != ~0u) {
            const unsigned copyN = count < kFenceCap ? count : kFenceCap;
            memcpy(s.entries, entries, copyN * 3u * sizeof(uint64_t));
        }
        if (taken && count != 0u) {
            stats_.arrivedBusy = stats_.arrivedBusy + 1u;
        }
        unlockRing();
    }

    // Called on the display work loop right before query().
    void bindRequest(const void *request) { activeRequest_ = request; }

    template <typename LockFn, typename UnlockFn, typename TakeFn, typename DoneFn, typename DescFn>
    bool query(bool fenceEnabled, uint64_t nowNs, uint32_t readyStatus, uint32_t contendedStatus,
               uint32_t *issued, uint32_t *retired, uint32_t *status,
               LockFn &&lockRing, UnlockFn &&unlockRing,
               TakeFn &&takeFn, DoneFn &&doneFn, DescFn &&descFn) {
        if (!fenceEnabled) {
            if (issued) *issued = gen_;
            if (retired) *retired = gen_;
            if (status) *status = readyStatus;
            return true;
        }

        // Peek at any swap-arrival snapshot for activeRequest_.
        bool found = false;
        SwapSnapshot snap = {};
        if (activeRequest_) {
            lockRing();
            const int idx = findRingLocked(activeRequest_);
            if (idx >= 0) {
                found = true;
                snap = ring_[idx];
            }
            unlockRing();
        }
        const uint64_t curSeq = found ? snap.seq : 0ULL;

        // Same swap already armed: poll mali_fence_done() without ever bumping gen_.
        if (armed_ && activeRequest_ == armedRequest_ && (!found || curSeq == armedSeq_)) {
            const int done = doneFn(armedEntries_, armedCount_);
            if (done == -1) {
                stats_.contentions = stats_.contentions + 1u;
                if (status) *status = contendedStatus;
                return false;
            }
            if (done == 1) {
                if (nowNs >= armedStartNs_) {
                    const uint32_t waitUs = static_cast<uint32_t>((nowNs - armedStartNs_) / 1000ULL);
                    if (waitUs > stats_.maxWaitUs) stats_.maxWaitUs = waitUs;
                }
                armed_ = false;
                stats_.doneFlips = stats_.doneFlips + 1u;
                if (issued) *issued = gen_;
                if (retired) *retired = gen_;
                if (status) *status = readyStatus;
                return true;
            }
            if (nowNs >= armedStartNs_ && (nowNs - armedStartNs_) >= kFenceTimeoutNs) {
                descFn(armedEntries_, armedCount_);
                armed_ = false;
                stats_.timeouts = stats_.timeouts + 1u;
                if (issued) *issued = gen_;
                if (retired) *retired = gen_;
                if (status) *status = readyStatus;
                return true;
            }
            if (issued) *issued = gen_;
            if (retired) *retired = gen_ - 1u;
            if (status) *status = readyStatus;
            return true;
        }

        auto consumeRing = [&]() {
            if (!found || !activeRequest_) return;
            lockRing();
            const int idx = findRingLocked(activeRequest_);
            if (idx >= 0 && ring_[idx].seq == curSeq) {
                ring_[idx].valid = false;
            }
            unlockRing();
        };

        // New swap with a validateSwap()-captured Mali snapshot.
        if (found && snap.taken) {
            if (snap.count == 0u) {
                consumeRing();
                armed_ = false;
                if (issued) *issued = gen_;
                if (retired) *retired = gen_;
                if (status) *status = readyStatus;
                return true;
            }
            const int done = doneFn(snap.entries, snap.count);
            if (done == -1) {
                stats_.contentions = stats_.contentions + 1u;
                if (status) *status = contendedStatus;
                return false;
            }
            consumeRing();
            if (done == 1) {
                armed_ = false;
                stats_.doneFlips = stats_.doneFlips + 1u;
                if (issued) *issued = gen_;
                if (retired) *retired = gen_;
                if (status) *status = readyStatus;
                return true;
            }
            armed_ = true;
            armedRequest_ = activeRequest_;
            armedSeq_ = curSeq;
            armedCount_ = snap.count;
            if (snap.count != ~0u) {
                const unsigned copyN = snap.count < kFenceCap ? snap.count : kFenceCap;
                memcpy(armedEntries_, snap.entries, copyN * 3u * sizeof(uint64_t));
            }
            armedStartNs_ = nowNs;
            stats_.waitedFlips = stats_.waitedFlips + 1u;
            ++gen_;
            if (issued) *issued = gen_;
            if (retired) *retired = gen_ - 1u;
            if (status) *status = readyStatus;
            return true;
        }

        // Fallback when validateSwap() saw lock contention (taken==false) or swap wasn't recorded.
        uint64_t tmp[kFenceCap * 3] = {};
        const int n = takeFn(tmp, kFenceCap);
        if (n == -1) {
            stats_.contentions = stats_.contentions + 1u;
            if (status) *status = contendedStatus;
            return false;
        }
        consumeRing();
        if (n == 0) {
            armed_ = false;
            if (issued) *issued = gen_;
            if (retired) *retired = gen_;
            if (status) *status = readyStatus;
            return true;
        }
        armed_ = true;
        armedRequest_ = activeRequest_;
        armedSeq_ = curSeq;
        armedCount_ = (n < 0) ? ~0u : static_cast<uint32_t>(n);
        if (n > 0) {
            const unsigned copyN = static_cast<unsigned>(n) < kFenceCap ? static_cast<unsigned>(n) : kFenceCap;
            memcpy(armedEntries_, tmp, copyN * 3u * sizeof(uint64_t));
        }
        armedStartNs_ = nowNs;
        stats_.waitedFlips = stats_.waitedFlips + 1u;
        ++gen_;
        if (issued) *issued = gen_;
        if (retired) *retired = gen_ - 1u;
        if (status) *status = readyStatus;
        return true;
    }
};

}  // namespace fydetab_vop
