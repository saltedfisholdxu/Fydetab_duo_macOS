// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "NativeLegacyRequest.h"

namespace folio {
constexpr uint32_t panelW = 1600, panelH = 2560;
constexpr uint32_t pitch = panelW * 4, bytes = pitch * panelH;

static inline bool enabled(unsigned flag, uint64_t w, uint64_t h, uint64_t stride,
                           unsigned depth, unsigned rotation) {
    return flag == 1 && w == panelW && h == panelH && stride == pitch && depth == 32 && !rotation;
}

// BGRA full frames only. Each band owns whole physical rows, including all
// their cache lines. No NEON state or unaligned typed accesses on this path.
constexpr unsigned band = 64;
static_assert(panelH % band == 0 && panelW % 16 == 0 && band % 16 == 0, "partial tile");
static inline void rotateBand(uint32_t *out, const uint8_t *in, uint64_t stride, unsigned x0) {
    for (unsigned y = 0; y < panelW; y += 16) {
        for (unsigned x = x0; x < x0 + band; x += 16) {
            for (unsigned i = 0; i < 16; i += 2) {
                const uint8_t *src = in + (y + i) * stride + x * 4;
                uint32_t *dst = out + x * panelW + (panelW - 2 - y - i);
                for (unsigned j = 0; j < 16; j += 2) {
                    uint64_t a, b;
                    __builtin_memcpy(&a, src + j * 4, 8);
                    __builtin_memcpy(&b, src + j * 4 + stride, 8);
                    // Two adjacent pixels from each of two little-endian rows.
                    const uint64_t even = (a << 32) | uint32_t(b);
                    const uint64_t odd = (a & 0xffffffff00000000ULL) | (b >> 32);
                    __builtin_memcpy(dst + j * panelW, &even, 8);
                    __builtin_memcpy(dst + (j + 1) * panelW, &odd, 8);
                }
            }
        }
    }
}

#ifdef FYDETAB_FOLIO_THREADS
// This prelinked board driver has one panel. The pool is kernel-lifetime,
// with no retained display, IOSurface, thread handles or mappings when idle.
// A missing or late helper never owns a reserved band. The caller also pulls
// work and waits only for copies that have already claimed their ranges.
struct BandPool {
    IOLock *lock;
    uint32_t *out;
    const uint8_t *in;
    uint64_t stride;
    unsigned next, busy, helped;

    // Called and returned locked. Copying never needs a display or GPU lock.
    void drain(bool helper) {
        while (next < panelH) {
            const unsigned x = next;
            next += band;
            if (helper) ++helped;
            IOLockUnlock(lock);
            rotateBand(out, in, stride, x);
            IOLockLock(lock);
        }
    }

    static void run(void *arg, wait_result_t) {
        auto &p = *static_cast<BandPool *>(arg);
        IOLockLock(p.lock);
        for (;;) {
            while (!p.out || p.next >= panelH)
                IOLockSleep(p.lock, &p.next, THREAD_UNINT);
            ++p.busy;
            p.drain(true);
            if (--p.busy == 0) IOLockWakeup(p.lock, &p.busy, false);
        }
    }
};
static BandPool pool;
static inline IOLock *poolLock() {
    IOLock *lock = __atomic_load_n(&pool.lock, __ATOMIC_ACQUIRE);
    if (lock) return lock;
    IOLock *fresh = IOLockAlloc();
    if (!fresh) return nullptr;
    if (!__atomic_compare_exchange_n(&pool.lock, &lock, fresh, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        IOLockFree(fresh);
        return lock;
    }
    for (unsigned i = 0; i < 3; ++i) {
        thread_t t = nullptr;
        if (kernel_thread_start(BandPool::run, &pool, &t) != KERN_SUCCESS) break;
        if (t) thread_deallocate(t);
    }
    return fresh;
}
#endif

static __attribute__((noinline)) unsigned rotateFrame(uint32_t *out, const uint8_t *in, uint64_t stride) {
#ifdef FYDETAB_FOLIO_THREADS
    if (IOLock *lock = poolLock()) {
        IOLockLock(lock);
        if (!pool.out) {
            pool.out = out;
            pool.in = in;
            pool.stride = stride;
            pool.next = pool.helped = 0;
            IOLockWakeup(lock, &pool.next, false);
            pool.drain(false);
            while (pool.busy) IOLockSleep(lock, &pool.busy, THREAD_UNINT);
            const unsigned helped = pool.helped;
            pool.out = nullptr;
            pool.in = nullptr;
            IOLockUnlock(lock);
            return helped;
        }
        IOLockUnlock(lock);
    }
#endif
    // No lock, reentrant presentation or non-threaded host reference.
    for (unsigned x = 0; x < panelH; x += band) rotateBand(out, in, stride, x);
    return 0;
}

// Map logical (x,y) to physical (1599-y,x). Match the common presenter's
// center-sampled 32.32 resampling, black bars and linear half-float encoding.
static inline bool rotateCW(uint32_t *out, uint64_t room, const void *source, uint64_t available,
                            uint64_t stride, const uint32_t src[4], const uint32_t dst[4],
                            bool half, const uint8_t *lut, unsigned *helped = nullptr) {
    if (helped) *helped = 0;
    if (!src || !dst || (half && !lut) || !native_legacy_rect_in_bounds(dst, panelH, panelW))
        return false;
    const uint32_t physical[] = {panelW - dst[1] - dst[3], dst[0], dst[3], dst[2]};
    if (!native_legacy_scaled_layout(out, room, pitch, panelW, panelH, source, available,
                                     stride, half ? 8 : 4, src, physical))
        return false;
    const uintptr_t a = reinterpret_cast<uintptr_t>(out), b = reinterpret_cast<uintptr_t>(source);
    if (a < b + available && b < a + bytes) return false;
    const auto *in = static_cast<const uint8_t *>(source);
    if (!half && native_legacy_is_full_rect(src, panelH, panelW) &&
                 native_legacy_is_full_rect(dst, panelH, panelW)) {
        const unsigned completed = rotateFrame(out, in, stride);
        if (helped) *helped = completed;
        return true;
    }
    native_legacy_clear_margins(a, pitch, panelW, panelH, physical, 0xff000000U);
    const uint64_t dx = (uint64_t(src[2]) << 32) / dst[2];
    const uint64_t dy = (uint64_t(src[3]) << 32) / dst[3];
    for (uint32_t x = 0; x < dst[2]; ++x) {
        const uint32_t sx = src[0] + ((dx * x + dx / 2) >> 32);
        uint32_t *row = out + (dst[0] + x) * panelW;
        for (uint32_t y = 0; y < dst[3]; ++y) {
            const uint32_t sy = src[1] + ((dy * y + dy / 2) >> 32);
            const uint8_t *pixel = in + sy * stride + sx * (half ? 8 : 4);
            uint32_t value;
            if (half) {
                uint16_t rgb[3];
                __builtin_memcpy(rgb, pixel, sizeof(rgb));
                const auto byte = [lut](uint16_t v) -> uint32_t { return v & 0x8000 ? 0 : lut[v]; };
                value = 0xff000000U | (byte(rgb[0]) << 16) | (byte(rgb[1]) << 8) | byte(rgb[2]);
            } else {
                __builtin_memcpy(&value, pixel, sizeof(value));
            }
            row[panelW - 1 - dst[1] - y] = value;
        }
    }
    return true;
}
} // namespace folio
