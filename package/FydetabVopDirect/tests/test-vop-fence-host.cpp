// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host unit tests for fydetab_vop::FenceTracker (VopFenceState.h), covering the exact
// NativeLegacyDisplay::gpuWrote() poll/latch contract and Boot #9 premature-retire regression.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>

#include "../VopFenceState.h"

namespace {

constexpr uint32_t kReady = 1u;
constexpr uint32_t kContended = 3u;

struct MockGpuWrote {
    const void *fenceFor = nullptr;
    uint32_t fenceTarget = 0;
    bool fenceCaptured = false;

    template <typename TakeFn, typename DoneFn, typename DescFn>
    bool poll(fydetab_vop::FenceTracker &tracker, const void *request, uint64_t nowNs,
              bool fenceEnabled, TakeFn &&takeFn, DoneFn &&doneFn, DescFn &&descFn) {
        if (fenceFor != request) {
            fenceFor = request;
            fenceTarget = 0;
            fenceCaptured = false;
        }
        tracker.bindRequest(request);
        uint32_t issued = 0, retired = 0, status = 0;
        const bool known = tracker.query(
            fenceEnabled, nowNs, kReady, kContended,
            &issued, &retired, &status,
            []() {}, []() {},
            takeFn, doneFn, descFn);
        if (known && !fenceCaptured) {
            fenceTarget = issued;
            fenceCaptured = true;
        }
        const bool done = known && fenceCaptured && (static_cast<int32_t>(retired - fenceTarget) >= 0);
        if (done) {
            fenceFor = nullptr;
        }
        return done;
    }
};

}  // namespace

int main() {
    fydetab_vop::FenceTracker tracker;
    MockGpuWrote disp;

    // 1. Regression test for Boot #9 200 us premature retirement:
    //    Swap arrives with 1 in-flight Mali queue (seqno 42). NativeLegacyDisplay polls every 200 us
    //    for 5.0 ms (25 polls). Must NOT retire early on any of the 25 polls, and MUST retire once
    //    Mali finishes at t = 5.0 ms.
    {
        tracker.reset();
        const int reqA = 1;
        uint64_t snap[3] = {100ULL, 42ULL, 0x0100ULL};
        tracker.recordSwap(&reqA, true, 1u, snap, []() {}, []() {});
        assert(tracker.stats().arrivedBusy == 1u);

        uint64_t hwDoneSeq = 41ULL;
        unsigned takeCalls = 0, descCalls = 0;
        auto takeFn = [&](uint64_t *, unsigned) -> int { ++takeCalls; return 0; };
        auto doneFn = [&](const uint64_t *e, unsigned n) -> int {
            assert(n == 1u && e[0] == 100ULL && e[1] == 42ULL);
            return hwDoneSeq >= e[1] ? 1 : 0;
        };
        auto descFn = [&](const uint64_t *, unsigned) { ++descCalls; };

        uint64_t nowNs = 1000000000ULL;
        for (unsigned poll = 0; poll < 25; ++poll) {
            const bool ready = disp.poll(tracker, &reqA, nowNs, true, takeFn, doneFn, descFn);
            assert(!ready);
            assert(tracker.isArmed());
            nowNs += 200000ULL;  // +200 us per fenceTimer tick
        }
        assert(takeCalls == 0u);  // used validateSwap() snapshot, never re-took later jobs!
        hwDoneSeq = 42ULL;
        assert(disp.poll(tracker, &reqA, nowNs, true, takeFn, doneFn, descFn));
        assert(!tracker.isArmed());
        assert(descCalls == 0u);
        assert(tracker.stats().waitedFlips == 1u);
        assert(tracker.stats().doneFlips == 1u);
        assert(tracker.stats().maxWaitUs == 5000u);
    }

    // 2. Lock contention (-1) during validateSwap() AND during first/mid polls must never
    //    drop the fence or falsely retire.
    {
        tracker.reset();
        const int reqB = 2;
        tracker.recordSwap(&reqB, false, 0u, nullptr, []() {}, []() {});

        int takePhase = 0;
        int donePhase = 0;
        auto takeFn = [&](uint64_t *e, unsigned) -> int {
            ++takePhase;
            if (takePhase == 1) return -1;  // contended on first kickOnce()
            e[0] = 200ULL; e[1] = 77ULL; e[2] = 0x0201ULL;
            return 1;
        };
        auto doneFn = [&](const uint64_t *e, unsigned n) -> int {
            assert(n == 1u && e[1] == 77ULL);
            ++donePhase;
            if (donePhase == 1) return -1;  // contended mid-wait
            if (donePhase == 2) return 0;   // still running
            return 1;                       // complete
        };
        auto descFn = [](const uint64_t *, unsigned) { assert(false); };

        uint64_t t = 2000000000ULL;
        assert(!disp.poll(tracker, &reqB, t, true, takeFn, doneFn, descFn));          // take contended
        assert(!disp.poll(tracker, &reqB, t + 200000ULL, true, takeFn, doneFn, descFn)); // armed
        assert(!disp.poll(tracker, &reqB, t + 400000ULL, true, takeFn, doneFn, descFn)); // done contended
        assert(!disp.poll(tracker, &reqB, t + 600000ULL, true, takeFn, doneFn, descFn)); // still busy
        assert(disp.poll(tracker, &reqB, t + 800000ULL, true, takeFn, doneFn, descFn));  // done!
        assert(tracker.stats().contentions == 2u);
        assert(tracker.stats().doneFlips == 1u);
    }

    // 3. Reused request pointer with newer swapSeq must be treated as a new swap, not stale armed state.
    {
        tracker.reset();
        const int reusedReq = 3;
        uint64_t snap1[3] = {300ULL, 10ULL, 0ULL};
        tracker.recordSwap(&reusedReq, true, 1u, snap1, []() {}, []() {});
        auto noTake = [](uint64_t *, unsigned) -> int { assert(false); return 0; };
        auto busyDone = [](const uint64_t *, unsigned) -> int { return 0; };
        auto noDesc = [](const uint64_t *, unsigned) { assert(false); };

        assert(!disp.poll(tracker, &reusedReq, 1000ULL, true, noTake, busyDone, noDesc));
        assert(tracker.isArmed());

        // Simulate swap cancellation + new validateSwap reusing the exact same request address (idle GPU).
        disp.fenceFor = nullptr;
        tracker.recordSwap(&reusedReq, true, 0u, nullptr, []() {}, []() {});
        assert(disp.poll(tracker, &reusedReq, 2000ULL, true, noTake, busyDone, noDesc));
        assert(!tracker.isArmed());
    }

    // 4. 250 ms safety timeout invokes mali_fence_describe() and unblocks display.
    {
        tracker.reset();
        const int reqHung = 4;
        uint64_t snap[3] = {400ULL, 99ULL, 0ULL};
        tracker.recordSwap(&reqHung, true, 1u, snap, []() {}, []() {});
        unsigned descCalls = 0;
        auto noTake = [](uint64_t *, unsigned) -> int { return 0; };
        auto stuckDone = [](const uint64_t *, unsigned) -> int { return 0; };
        auto descFn = [&](const uint64_t *e, unsigned n) {
            assert(n == 1u && e[0] == 400ULL && e[1] == 99ULL);
            ++descCalls;
        };

        assert(!disp.poll(tracker, &reqHung, 1000000000ULL, true, noTake, stuckDone, descFn));
        assert(!disp.poll(tracker, &reqHung, 1249999999ULL, true, noTake, stuckDone, descFn));
        assert(descCalls == 0u);
        assert(disp.poll(tracker, &reqHung, 1250000000ULL, true, noTake, stuckDone, descFn));
        assert(descCalls == 1u);
        assert(tracker.stats().timeouts == 1u);
        assert(!tracker.isArmed());
    }

    // 5. rk3588-vop-fence=0 bypasses waiting immediately.
    {
        tracker.reset();
        const int reqBypass = 5;
        auto noTake = [](uint64_t *, unsigned) -> int { assert(false); return 0; };
        auto noDone = [](const uint64_t *, unsigned) -> int { assert(false); return 0; };
        auto noDesc = [](const uint64_t *, unsigned) { assert(false); };
        assert(disp.poll(tracker, &reqBypass, 0ULL, false, noTake, noDone, noDesc));
    }

    std::puts("PASS: test-vop-fence-host (25-poll 5ms wait, validateSwap snapshot, lock contention, ptr reuse, 250ms timeout, bypass)");
    return 0;
}
