// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

namespace mali_csf {
constexpr unsigned kKernelRegs = 4;
constexpr unsigned kJobSlots = 16; // Two cache lines per job, including trailing NOPs.
constexpr uint64_t csMove48(unsigned dst, uint64_t imm) { return (1ull << 56) | (static_cast<uint64_t>(dst) << 48) | (imm & 0xffffffffffffull); }
constexpr uint64_t csMove32(unsigned dst, uint32_t imm) { return (2ull << 56) | (static_cast<uint64_t>(dst) << 48) | imm; }
constexpr uint64_t csWait(unsigned mask) { return (3ull << 56) | (static_cast<uint64_t>(mask) << 16); }
// FLUSH_CACHE2: L2 [3:0], load/store cache [7:4] (1 clean, 3 clean + invalidate), others [11:8] (2 invalidate), latest flush id register [47:40] (a register holding 0 = always flush), signal slot [51:48].
constexpr uint64_t csFlushCaches(unsigned l2, unsigned lsc, unsigned others, unsigned idReg, unsigned signalSlot) {
  return (36ull << 56) | l2 | (lsc << 4) | (others << 8) | (static_cast<uint64_t>(idReg) << 40) | (static_cast<uint64_t>(signalSlot) << 48);
}

// Only the final two register pairs are scratch across a kernel submission.
// PanVK may carry state in every lower register across calls on this queue.
inline void encodeJob(uint64_t (&words)[kJobSlots], unsigned regs, unsigned waitAll,
                      uint64_t csVa, uint32_t csSize, uint32_t latestFlush, uint64_t syncVa, bool postFlush) {
  const unsigned addr = regs - kKernelRegs, value = addr + 2;
  const uint64_t operands = (uint64_t(addr) << 40) | (uint64_t(value) << 32);
  unsigned n = 0;
  words[n++] = csMove32(value, latestFlush);
  words[n++] = csFlushCaches(3, 3, 2, value, 0);
  words[n++] = csMove48(addr, csVa);
  words[n++] = csMove32(value, csSize);
  words[n++] = csWait(1);
  words[n++] = (32ull << 56) | operands; // CALL
  words[n++] = csWait(waitAll);
  if (postFlush) {
    // Reuse the size register after CALL. A flush ID of zero always cleans.
    words[n++] = csMove32(value, 0);
    words[n++] = csFlushCaches(1, 1, 0, value, 0);
    words[n++] = csWait(1);
  }
  words[n++] = csMove48(addr, syncVa);
  words[n++] = csMove48(value, 1);
  words[n++] = (51ull << 56) | operands | 1; // SYNC_ADD64, system scope
  words[n++] = 47ull << 56; // ERROR_BARRIER
  while (n < kJobSlots) words[n++] = 0;
}
} // namespace mali_csf
