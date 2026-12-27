// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "CsfJob.h"
#include <cassert>
#include <cstdio>

static void checkJob(unsigned regs, bool postFlush, unsigned waitMask) {
    constexpr uint64_t stream = 0x123456789ab0, sync = 0x7ff00000fed0;
    constexpr uint32_t size = 0x10200, latest = 0xabcdef10;
    uint64_t job[mali_csf::kJobSlots];
    for (auto &word : job) word = ~0ull;
    mali_csf::encodeJob(job, regs, waitMask, stream, size, latest, sync, postFlush);

    // Check every write against the register boundary advertised to PanVK,
    // independently of the order of the waits and sync setup.
    for (auto word : job) {
        const unsigned op = word >> 56;
        if (op != 1 && op != 2) continue;
        const unsigned dst = (word >> 48) & 0xff;
        assert(dst >= regs - 4 && dst < regs);
        if (op == 1) assert(!(dst & 1) && dst + 1 < regs);
    }

    // Decode using the CSF instruction fields, without the driver's packers.
    const uint64_t addr = regs - 4, val = regs - 2;
    const uint64_t operands = (addr << 40) | (val << 32);
    unsigned n = 0;
    auto expect = [&](uint64_t op, uint64_t fields) {
        assert(n < 16);
        assert(job[n] == ((op << 56) | fields));
        ++n;
    };
    expect(2, (val << 48) | latest);
    expect(36, (val << 40) | 0x233);  // pre-flush
    expect(1, (addr << 48) | stream);
    expect(2, (val << 48) | size);
    expect(3, 1u << 16);
    expect(32, operands);             // CALL
    expect(3, uint64_t(waitMask) << 16);
    if (postFlush) {
        expect(2, val << 48);         // zero latest flush ID
        expect(36, (val << 40) | 0x11);
        expect(3, 1u << 16);          // completion must wait for cache clean
    }
    expect(1, (addr << 48) | sync);
    expect(1, (val << 48) | 1);
    expect(51, operands | 1);         // SYNC_ADD64
    expect(47, 0);                    // ERROR_BARRIER
    while (n < 16) expect(0, 0);
}

int main() {
    static_assert(mali_csf::kKernelRegs == 4 && mali_csf::kJobSlots == 16);
    for (unsigned regs = 8; regs <= 256; regs += 2) {
        checkJob(regs, true, 0xff);
        checkJob(regs, false, 0xffff);
    }
    puts("PASS: Mali CSF jobs (250 cases, 4 scratch registers, cache waits, sync, NOP padding)");
}
