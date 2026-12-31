// SPDX-License-Identifier: BSD-2-Clause-Patent
// RK3588 VOP2 zero-copy scanout for Fyde Innovations Fydetab Duo (1600x2560 MIPI DSI0 + DSC0).
// Derived from UniXNU-rk3588-common Rk3588VopDirect.cpp with two Fydetab Duo upgrades:
//   1. 32 MiB IOVA slots (8 x 32 MiB = 0xF0000000..0xFFFFFFFF) so 1600x2560x4 (15.625 MiB + any GPU alignment) fits with headroom.
//   2. Automatic Esmart0..3 + VP2/VP3 detection from live UEFI VOP2 registers (MST == video.v_baseAddr, DSP_IF_EN bit 20 MIPI0_MUX),
//      overridable via rk3588-vop-esmart / rk3588-vop-vp.
#include "FydetabVopDirect.h"
#include "VopFenceState.h"
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <pexpert/pexpert.h>
#include <kern/clock.h>
#include <mach/vm_param.h>
#if defined(FYDETAB_MACOS27)
#include "NativeDpuBackend.h"
#endif
extern "C" void pmap_set_cache_attributes(unsigned int pn, unsigned int attributes);

extern "C" vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern "C" unsigned int ml_phys_read_word(vm_offset_t paddr);
extern "C" void flush_dcache64(unsigned long long addr, unsigned count, int phys);
extern "C" bool mali_clean_caches(void);
extern "C" int mali_fence_take(uint64_t *entries, unsigned cap);
extern "C" int mali_fence_done(const uint64_t *entries, unsigned count);
extern "C" void mali_fence_describe(const uint64_t *entries, unsigned count);
extern "C" uint64_t evb10_fb_base;
extern "C" uint32_t evb10_fb_row;
extern "C" int (*evb10_direct_pixel_hook)(uint64_t byteOffset, uint32_t *value);

namespace {

constexpr uint64_t kVopPhys = 0xfdd90000ULL;
constexpr uint32_t kVopSize = 0x10000, kMmuBank[2] = {0x7e00, 0x7f00};
// 960 x 4 MiB = 0x00000000..0xEFFFFFFF identity map (covers UEFI GOP at 0xE6C20000).
// Remaining 64 DTEs (0xF0000000..0xFFFFFFFF) = 8 slots x 32 MiB (8192 pages/slot).
constexpr uint32_t kIovaSlotBase = 0xf0000000U, kIovaSlotBytes = 0x02000000U, kIovaSlots = 8;
constexpr uint32_t kIdentityTables = 960;
// VOP2 registers: CFG_DONE @ 0x000, DSP_IF_EN @ 0x028 (MIPI0_EN=bit 6, MIPI0_MUX=bit 20: 0=VP2, 1=VP3).
// Esmart0 REGION0 CTRL @ 0x1810, YRGB_MST @ 0x1814, VIR @ 0x181c; each Esmart is +0x200.
constexpr uint32_t kVopCfgDone = 0x000;
constexpr uint32_t kVopDspIfEn = 0x028;
constexpr uint32_t kEsmart0Ctrl = 0x1810, kEsmart0Mst = 0x1814, kEsmart0Vir = 0x181c;

volatile uint8_t *vopRegs;
IOBufferMemoryDescriptor *vopTables;
uint32_t *vopDt, *vopPt;
uint64_t vopTablesPhys;
bool vopDirectReady, vopDirectTried;
uint32_t vopWinMst, vopWinVir, vopCommit, vopVpLineReg;
uint32_t vopFlipIova, vopFlipStride, vopShownIova, vopShownStride;
bool vopFlipSameIova = false, vopFlipSawLineMove = false;
uint32_t vopFlipStartLine = 0;
uint64_t vopFlipStartAbs = 0;
volatile bool vopConsoleView = false;
bool vopConsoleToggleAllowed = false;
uint32_t vopSavedGuiIova = 0, vopSavedGuiStride = 0;
uint64_t vopSlotPages[kIovaSlots][kIovaSlotBytes / 4096];
uint32_t vopSlotCount[kIovaSlots];

inline uint32_t vopRead(uint32_t off) { return *reinterpret_cast<volatile uint32_t *>(vopRegs + off); }
inline void vopWrite(uint32_t off, uint32_t value) { *reinterpret_cast<volatile uint32_t *>(vopRegs + off) = value; }
inline uint32_t mmuRead(unsigned bank, uint32_t off) { return vopRead(kMmuBank[bank] + off); }
inline void mmuWrite(unsigned bank, uint32_t off, uint32_t value) { vopWrite(kMmuBank[bank] + off, value); }
void mmuCommand(uint32_t command) { for (unsigned b = 0; b < 2; ++b) mmuWrite(b, 0x08, command); }

bool mmuWait(uint32_t mask, uint32_t value) {
	for (unsigned i = 0; i < 10000; ++i) {
		if ((mmuRead(0, 0x04) & mask) == value && (mmuRead(1, 0x04) & mask) == value) return true;
		IODelay(10);
	}
	return false;
}

inline uint32_t mmuEntry(uint64_t pa, uint32_t flags) {
	uint64_t v = (pa & 0xfffff000ULL) | ((pa & 0xf00000000ULL) >> 24) | ((pa & 0xf000000000ULL) >> 32);
	return uint32_t(v & 0xfffffff0ULL) | flags;
}
inline uint64_t tablePhys(uint32_t index) { return vopTablesPhys + 4096ULL * (1 + index); }

// CFG_DONE_EN | BIT(vp) | (BIT(vp) << 16)
inline uint32_t cfgDoneForVp(unsigned vp) {
	return 0x8000U | (1U << vp) | (1U << (vp + 16));
}

void selectWindow(void) {
	PE_Video video = {};
	const uint32_t gopBase = (!PE_current_console(&video) && video.v_baseAddr) ? uint32_t(video.v_baseAddr) : 0;
	const uint32_t ifEn = vopRead(kVopDspIfEn);

	unsigned autoEsmart = 2;
	bool foundExact = false, foundEnabled = false;
	for (unsigned e = 0; e < 4; ++e) {
		const uint32_t ctrl = vopRead(kEsmart0Ctrl + e * 0x200);
		const uint32_t mst = vopRead(kEsmart0Mst + e * 0x200);
		const uint32_t vir = vopRead(kEsmart0Vir + e * 0x200);
		printf("fydetab: vop-direct: Esmart%u ctrl=%08x mst=%08x vir=%08x\n", e, ctrl, mst, vir);
		if ((ctrl & 1U) && gopBase && mst == gopBase) {
			autoEsmart = e;
			foundExact = true;
		} else if (!foundExact && !foundEnabled && (ctrl & 1U) && mst != 0) {
			autoEsmart = e;
			foundEnabled = true;
		}
	}
	// RK3588 DSP_IF_EN (0x028): MIPI0_EN = bit 6, MIPI0_MUX = bit 20 (0 -> VP2, 1 -> VP3)
	unsigned autoVp = 2;
	if (ifEn & (1U << 6)) {
		autoVp = ((ifEn >> 20) & 1U) ? 3U : 2U;
	}

	unsigned esmart = autoEsmart, vp = autoVp;
	const bool forcedEsmart = PE_parse_boot_argn("rk3588-vop-esmart", &esmart, sizeof(esmart));
	const bool forcedVp = PE_parse_boot_argn("rk3588-vop-vp", &vp, sizeof(vp));
	if (esmart > 3) esmart = autoEsmart;
	if (vp > 3) vp = autoVp;
	vopWinMst = kEsmart0Mst + esmart * 0x200;
	vopWinVir = kEsmart0Vir + esmart * 0x200;
	vopCommit = cfgDoneForVp(vp);
	// RK3588 VOP2 live scanline registers (bits 28:16): VP2 = 0x68, VP3 = 0x6c.
	vopVpLineReg = (vp == 2u) ? 0x68u : (vp == 3u) ? 0x6cu : 0u;
	printf("fydetab: vop-direct: IF_EN=%08x gop=%08x -> Esmart%u(%s) MST %#x VIR %#x VP%u(%s) cfg_done %#x\n",
		ifEn, gopBase, esmart, forcedEsmart ? "arg" : (foundExact ? "match" : "auto"),
		vopWinMst, vopWinVir, vp, forcedVp ? "arg" : "auto", vopCommit);
}

static int vopDirectPixel(uint64_t byteOffset, uint32_t *value);

} // namespace

volatile uint32_t evb10_vop_direct_stats[8];
volatile uint32_t evb10_vop_fence_stats[6];
volatile uint32_t evb10_vop_check[8];
volatile uint64_t evb10_vop_check_at;

extern "C" bool evb10_vop_direct_init(void) {
	if (vopDirectReady) return true;
	if (vopDirectTried) return false;
	vopDirectTried = true;
	vopRegs = reinterpret_cast<volatile uint8_t *>(ml_io_map(kVopPhys, kVopSize));
	if (!vopRegs) {
		evb10_vop_direct_stats[0] = 2;
		printf("fydetab: vop-direct: no mapping of the VOP\n");
		return false;
	}
	selectWindow();
	const uint32_t before[2] = {mmuRead(0, 0x04), mmuRead(1, 0x04)};
	const uint64_t bytes = 4096ULL * (1 + 1024);
	vopTables = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,
		static_cast<IOOptionBits>(kIODirectionInOut) | static_cast<IOOptionBits>(kIOMemoryMapperNone) |
			kIOMemoryPhysicallyContiguous | kIOMapInhibitCache,
		bytes, 0x000000ffffffffffULL & ~0xfffULL);
	if (!vopTables) {
		vopTables = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,
			static_cast<IOOptionBits>(kIODirectionInOut) | static_cast<IOOptionBits>(kIOMemoryMapperNone) |
				kIOMemoryPhysicallyContiguous | kIOMapInhibitCache,
			bytes, 0x00000000fffff000ULL);
	}
	if (!vopTables) {
		evb10_vop_direct_stats[0] = 2;
		printf("fydetab: vop-direct: no %llu contiguous bytes for the page tables\n", bytes);
		return false;
	}
	IOByteCount length = 0;
	if (vopTables->prepare() != kIOReturnSuccess) {
		evb10_vop_direct_stats[0] = 2;
		printf("fydetab: vop-direct: the page tables could not be wired\n");
		return false;
	}
	vopTablesPhys = vopTables->getPhysicalSegment(0, &length, kIOMemoryMapperNone);
	vopDt = static_cast<uint32_t *>(vopTables->getBytesNoCopy());
	if (!vopDt || !vopTablesPhys || length < bytes || (vopTablesPhys & 0xfff) || vopTablesPhys + bytes > (1ULL << 40)) {
		evb10_vop_direct_stats[0] = 2;
		printf("fydetab: vop-direct: tables at %#llx, %llu contiguous bytes of %llu: not usable\n",
			vopTablesPhys, (uint64_t)length, bytes);
		return false;
	}
	vopPt = vopDt + 1024;
	for (uint64_t i = 0; i < bytes >> PAGE_SHIFT; ++i)
		pmap_set_cache_attributes((unsigned int)((vopTablesPhys >> PAGE_SHIFT) + i), 0x6U);
	for (uint32_t d = 0; d < 1024; ++d) {
		vopDt[d] = mmuEntry(tablePhys(d), 1);
		uint32_t *pt = vopPt + 1024ULL * d;
		for (uint32_t i = 0; i < 1024; ++i)
			pt[i] = d < kIdentityTables ? mmuEntry((uint64_t(d) << 22) | (uint64_t(i) << 12), 3) : 0;
	}
	__asm__ volatile("dsb sy\n\tisb" ::: "memory");
	if ((before[0] & 1) && (before[1] & 1)) {
		mmuCommand(2);
		if (!mmuWait(0x4, 0x4)) {
			printf("fydetab: vop-direct: stall timed out (status %08x %08x)\n", mmuRead(0, 0x04), mmuRead(1, 0x04));
			evb10_vop_direct_stats[0] = 2;
			return false;
		}
	}
	mmuCommand(6);
	IODelay(100);
	for (unsigned b = 0; b < 2; ++b) {
		mmuWrite(b, 0x00, mmuEntry(vopTablesPhys, 1));
		mmuWrite(b, 0x08, 4);
		mmuWrite(b, 0x1c, 0);
		mmuWrite(b, 0x24, mmuRead(b, 0x24) | 0x80000000U);
	}
	mmuCommand(0);
	const bool paging = mmuWait(0x1, 0x1);
	for (unsigned b = 0; b < 2; ++b)
		if (mmuRead(b, 0x04) & 0x4) mmuWrite(b, 0x08, 3);
	mmuWait(0x4, 0);
	evb10_vop_direct_stats[1] = mmuRead(0, 0x04);
	evb10_vop_direct_stats[2] = mmuRead(1, 0x04);
	printf("fydetab: vop-direct: IOMMU status %08x %08x -> %08x %08x (paging %s), tables %#llx, win %08x vir %08x\n",
		before[0], before[1], mmuRead(0, 0x04), mmuRead(1, 0x04), paging ? "on" : "NOT ON", vopTablesPhys,
		vopRead(vopWinMst), vopRead(vopWinVir));
	if (!paging) {
		evb10_vop_direct_stats[0] = 2;
		return false;
	}
	vopDirectReady = true;
	evb10_vop_direct_stats[0] = 1;
	evb10_direct_pixel_hook = &vopDirectPixel;
	unsigned keep = 0;
	if (!PE_parse_boot_argn("fydetab-vc-keep", &keep, sizeof(keep)) || !keep)
		PE_parse_boot_argn("opi5-vc-keep", &keep, sizeof(keep));
	vopConsoleToggleAllowed = (keep != 0);
	if (vopConsoleToggleAllowed)
		printf("fydetab: vop-direct: press PrtScr/F12 anytime to toggle live console log\n");
	return true;
}

extern "C" void evb10_vop_direct_boot(uint32_t *iova, uint32_t *stride) {
	if (evb10_fb_base && evb10_fb_row) {
		*iova = uint32_t(evb10_fb_base);
		*stride = evb10_fb_row;
		return;
	}
	PE_Video video = {};
	if (!PE_current_console(&video) && video.v_baseAddr && video.v_rowBytes) {
		*iova = uint32_t(video.v_baseAddr);
		*stride = uint32_t(video.v_rowBytes);
		return;
	}
	*iova = 0;
	*stride = 0;
}

extern "C" uint32_t evb10_vop_direct_map(unsigned slot, const uint64_t *pages, unsigned count) {
	if (!vopDirectReady || slot >= kIovaSlots || !count || count > kIovaSlotBytes / 4096) return 0;
	const uint32_t iova = kIovaSlotBase + slot * kIovaSlotBytes;
	uint32_t *pt = vopPt + 1024ULL * (iova >> 22);
	for (unsigned i = 0; i < kIovaSlotBytes / 4096; ++i)
		pt[i] = i < count ? mmuEntry(pages[i], 3) : 0;
	for (unsigned i = 0; i < count; ++i) vopSlotPages[slot][i] = pages[i];
	vopSlotCount[slot] = count;
	__asm__ volatile("dsb sy" ::: "memory");
	mmuCommand(2);
	if (!mmuWait(0x4, 0x4)) evb10_vop_direct_stats[4] = evb10_vop_direct_stats[4] + 1;
	mmuCommand(4);
	mmuCommand(3);
	evb10_vop_direct_stats[3] = evb10_vop_direct_stats[3] + 1;
	return iova;
}

extern "C" void evb10_vop_direct_flip(uint32_t iova, uint32_t stride) {
	if (iova >= kIovaSlotBase) {
		vopSavedGuiIova = iova;
		vopSavedGuiStride = stride;
	}
	if (__atomic_load_n(&vopConsoleView, __ATOMIC_RELAXED)) {
		vopFlipIova = iova;
		vopFlipStride = stride;
		vopFlipSameIova = false;
		return;
	}
	vopFlipSameIova = (iova != 0u && iova == vopShownIova);
	vopFlipSawLineMove = false;
	vopFlipStartAbs = mach_absolute_time();
	vopFlipStartLine = vopVpLineReg ? ((vopRead(vopVpLineReg) >> 16) & 0x1fffu) : 0u;
	vopWrite(vopWinMst, iova);
	vopWrite(vopWinVir, stride / 4);
	__asm__ volatile("dsb sy" ::: "memory");
	vopFlipIova = iova;
	vopFlipStride = stride;
	if (iova < kIovaSlotBase) vopShownIova = iova;
	vopWrite(kVopCfgDone, vopCommit);
	__asm__ volatile("dsb sy" ::: "memory");
}

extern "C" bool evb10_vop_direct_latched(void) {
	if (__atomic_load_n(&vopConsoleView, __ATOMIC_RELAXED)) {
		vopShownStride = vopFlipStride;
		vopShownIova = vopFlipIova;
		vopFlipSameIova = false;
		return true;
	}
	bool latched = false;
	if (vopFlipSameIova) {
		// When WindowServer flips the same IOSurface twice in a row, the active MST register
		// already equals vopFlipIova before VSync. Wait for VP2/VP3 scanline wrap (or 17 ms
		// fallback) so the flip retires at a real VBlank boundary rather than at 500 us.
		uint64_t ns = 0;
		absolutetime_to_nanoseconds(mach_absolute_time() - vopFlipStartAbs, &ns);
		if (vopVpLineReg) {
			const uint32_t curLine = (vopRead(vopVpLineReg) >> 16) & 0x1fffu;
			if (curLine != vopFlipStartLine) vopFlipSawLineMove = true;
			latched = (vopFlipSawLineMove && curLine < vopFlipStartLine) || (ns >= 17000000ULL);
		} else {
			latched = (ns >= 17000000ULL);
		}
		if (latched) vopFlipSameIova = false;
	} else {
		latched = (vopRead(vopWinMst) == vopFlipIova);
	}
	if (latched) {
		vopShownStride = vopFlipStride;
		vopShownIova = vopFlipIova;
	}
	return latched;
}

// Called by the serialized CW90 presenter after directSlot maps a whole
// portrait frame. A latch timeout can leave the old and queued frames live.
// F12 can also restore the last GUI slot while the console is on screen.
extern "C" bool fydetab_vop_scanout_available(uint32_t iova) {
	if (!vopDirectReady || !vopRegs || !vopWinMst || iova < kIovaSlotBase) return false;
	const uint32_t slot = (iova - kIovaSlotBase) / kIovaSlotBytes;
	constexpr uint32_t framePages = 1600u * 2560u * 4u / 4096u;
	if (slot >= kIovaSlots || iova != kIovaSlotBase + slot * kIovaSlotBytes ||
	    vopSlotCount[slot] < framePages || vopSlotCount[slot] > kIovaSlotBytes / 4096u) return false;

	// Both MMUs must be paging, with neither a page fault nor a stall.
	for (unsigned b = 0; b < 2; ++b)
		if ((mmuRead(b, 0x04) & 7u) != 1u) return false;
	const uint32_t active = vopRead(vopWinMst);
	if (!active || (active & 3u)) return false;
	// Match even an offset within the slot. Unsigned subtraction avoids
	// wrapping the end address of the final 32 MiB slot at 4 GiB.
	const auto overlaps = [iova](uint32_t address) { return address - iova < kIovaSlotBytes; };
	return !overlaps(active) && !overlaps(vopShownIova) && !overlaps(vopFlipIova) &&
	       !overlaps(vopSavedGuiIova) && vopRead(vopWinMst) == active;
}

// Sample the software console override only. Do not touch VOP registers here:
// flips can be virtually retired while the boot console is selected.
extern "C" bool fydetab_vop_console_requested(void) {
    return __atomic_load_n(&vopConsoleView, __ATOMIC_RELAXED);
}

extern "C" void fydetab_vop_console_toggle(void) {
	if (!vopDirectReady || !vopConsoleToggleAllowed) return;
	const bool show = !__atomic_load_n(&vopConsoleView, __ATOMIC_RELAXED);
	__atomic_store_n(&vopConsoleView, show, __ATOMIC_RELAXED);
	__asm__ volatile("dmb ish" ::: "memory");
	uint32_t targetIova = 0, targetStride = 0;
	if (show) {
		evb10_vop_direct_boot(&targetIova, &targetStride);
	} else if (vopSavedGuiIova && vopSavedGuiStride) {
		targetIova = vopSavedGuiIova;
		targetStride = vopSavedGuiStride;
	} else {
		evb10_vop_direct_boot(&targetIova, &targetStride);
	}
	if (!targetIova || !targetStride) return;
	vopWrite(vopWinMst, targetIova);
	vopWrite(vopWinVir, targetStride / 4);
	__asm__ volatile("dsb sy" ::: "memory");
	vopWrite(kVopCfgDone, vopCommit);
	__asm__ volatile("dsb sy" ::: "memory");
}

// Lockless panic-context console restore: flips VOP2 Esmart window back to the UEFI GOP
// framebuffer (0xE6C20000) before panic text prints so panics are never hidden behind a
// frozen direct-scanout IOSurface.
extern "C" void fydetab_vop_panic_show_console(void) {
	if (!vopDirectReady || !vopRegs || !vopWinMst || !vopWinVir) return;
	uint32_t targetIova = 0, targetStride = 0;
	evb10_vop_direct_boot(&targetIova, &targetStride);
	if (!targetIova || !targetStride) return;
	__atomic_store_n(&vopConsoleView, true, __ATOMIC_RELAXED);
	vopWrite(vopWinMst, targetIova);
	vopWrite(vopWinVir, targetStride / 4);
	__asm__ volatile("dsb sy" ::: "memory");
	vopWrite(kVopCfgDone, vopCommit);
	__asm__ volatile("dsb sy" ::: "memory");
}

#if defined(FYDETAB_MACOS27)
// Strong definitions consumed by NativeLegacyDisplay::startDirect() / directSlot().
extern "C" volatile uint32_t native_ufs_dpu_state = 0;
extern "C" uint32_t native_ufs_dpu_map(unsigned slot, const uint64_t *pages, unsigned count) {
	return evb10_vop_direct_map(slot, pages, count);
}

namespace {

uint32_t vopPanelW = 0, vopPanelH = 0;
bool vopFenceEnabled = true;
IOSimpleLock *vopFenceRingLock = nullptr;
fydetab_vop::FenceTracker vopFenceTracker;

void mirrorFenceStats(void) {
	const auto &s = vopFenceTracker.stats();
	evb10_vop_fence_stats[0] = s.arrivedBusy;
	evb10_vop_fence_stats[1] = s.waitedFlips;
	evb10_vop_fence_stats[2] = s.doneFlips;
	evb10_vop_fence_stats[3] = s.timeouts;
	evb10_vop_fence_stats[4] = s.contentions;
	evb10_vop_fence_stats[5] = s.maxWaitUs;
}

bool vopDpuStart(void *, uint32_t width, uint32_t height, uint32_t) {
	vopPanelW = width;
	vopPanelH = height;
	unsigned fence = 1;
	PE_parse_boot_argn("rk3588-vop-fence", &fence, sizeof(fence));
	vopFenceEnabled = (fence != 0);
	if (!vopFenceRingLock) vopFenceRingLock = IOSimpleLockAlloc();
	vopFenceTracker.reset();
	mirrorFenceStats();
	return evb10_vop_direct_init();
}

void vopDpuStop(void *) {
	vopFenceTracker.reset();
	mirrorFenceStats();
}

bool vopDpuCanScanout(void *, const native_dpu::LayerDesc *layers, uint32_t count) {
	if (!vopDirectReady || !layers || count != 1u) return false;
	const auto &l = layers[0];
	if (!l.active || !l.iova || (l.stride & 3u) != 0) return false;
	if (l.format != native_dpu::kFmtBgra8 || l.ubwc.active || l.video.enabled()) return false;
	if (l.geom.scaled() || l.geom.sx || l.geom.sy || l.geom.dx || l.geom.dy) return false;
	if (vopPanelW && vopPanelH && (l.geom.sw != vopPanelW || l.geom.sh != vopPanelH)) return false;
	return l.stride >= l.geom.sw * 4u;
}

bool vopDpuPresent(void *, const native_dpu::LayerDesc *layers, uint32_t count, bool, uint64_t *) {
	if (!vopDpuCanScanout(nullptr, layers, count)) return false;
	evb10_vop_direct_flip(layers[0].iova, layers[0].stride);
	return true;
}

bool vopDpuPollLatched(void *, uint64_t *outConfirmAbs) {
	const bool latched = evb10_vop_direct_latched();
	if (latched && outConfirmAbs) *outConfirmAbs = mach_absolute_time();
	return latched;
}

bool vopDpuQuerySurfaceFences(void *, const native_dpu::SurfaceKey *, uint32_t,
                              uint32_t *issued, uint32_t *retired, uint32_t *status) {
	uint64_t nowNs = 0;
	absolutetime_to_nanoseconds(mach_absolute_time(), &nowNs);
	auto lockRing = []() {
		if (vopFenceRingLock) IOSimpleLockLock(vopFenceRingLock);
	};
	auto unlockRing = []() {
		if (vopFenceRingLock) IOSimpleLockUnlock(vopFenceRingLock);
	};
	const bool ok = vopFenceTracker.query(
		vopFenceEnabled, nowNs,
		native_dpu::kFenceReadyGlobal, native_dpu::kFenceLockContended,
		issued, retired, status,
		lockRing, unlockRing,
		[](uint64_t *entries, unsigned cap) { return mali_fence_take(entries, cap); },
		[](const uint64_t *entries, unsigned count) { return mali_fence_done(entries, count); },
		[](const uint64_t *entries, unsigned count) { mali_fence_describe(entries, count); });
	mirrorFenceStats();
	return ok;
}

static const NativeDpuBackendOps gFydetabVopDpuOps = {
	native_dpu::kBackendAbiVersion,
	offsetof(NativeDpuBackendOps, presentWithBackground),
	0ULL,  // 1-layer linear BGRA direct scanout via VOP2 IOMMU
	"rk3588-vop2-direct",
	nullptr,
	&vopDpuStart,
	&vopDpuStop,
	&vopDpuCanScanout,
	&vopDpuPresent,
	nullptr,
	&vopDpuPollLatched,
	&vopDpuQuerySurfaceFences,
	nullptr,
	nullptr,
	nullptr,
	nullptr,
	nullptr,
	nullptr,
};

} // namespace

extern "C" void fydetab_vop_note_swap(const void *request) {
	if (!vopDirectReady || !vopFenceEnabled || !request || !vopFenceRingLock) return;
	uint64_t entries[fydetab_vop::kFenceCap * 3] = {};
	const int n = mali_fence_take(entries, fydetab_vop::kFenceCap);
	const bool taken = (n != -1);
	const uint32_t count = (n == -2) ? ~0u : (n > 0 ? static_cast<uint32_t>(n) : 0u);
	vopFenceTracker.recordSwap(
		request, taken, count, entries,
		[]() { IOSimpleLockLock(vopFenceRingLock); },
		[]() { IOSimpleLockUnlock(vopFenceRingLock); });
	mirrorFenceStats();
}

extern "C" void fydetab_vop_bind_request(const void *request) {
	vopFenceTracker.bindRequest(request);
}

extern "C" bool fydetab_vop_dpu_backend_init(void) {
	unsigned direct = 1;
	PE_parse_boot_argn("rk3588-vop-direct", &direct, sizeof(direct));
	if (!direct) {
		printf("fydetab: vop-direct: disabled by boot-arg (rk3588-vop-direct=0)\n");
		return false;
	}
	if (!vopFenceRingLock) vopFenceRingLock = IOSimpleLockAlloc();
	if (!evb10_vop_direct_init()) return false;
	if (&native_dpu_register_backend && native_dpu_register_backend(&gFydetabVopDpuOps) == 0) {
		__atomic_store_n(&native_ufs_dpu_state, 0x80000000u, __ATOMIC_RELEASE);
		printf("fydetab: vop-direct: registered NativeDpuBackendOps (rk3588-vop2-direct, 8x32MiB slots)\n");
		return true;
	}
	printf("fydetab: vop-direct: native_dpu_register_backend failed\n");
	return false;
}
#else
extern "C" void fydetab_vop_note_swap(const void *) {}
extern "C" void fydetab_vop_bind_request(const void *) {}
extern "C" bool fydetab_vop_dpu_backend_init(void) { return false; }
#endif

namespace {
static int vopDirectPixel(uint64_t byteOffset, uint32_t *value) {
	const uint32_t iova = vopShownIova, rowBytes = evb10_fb_row ? evb10_fb_row : vopShownStride;
	if (iova < kIovaSlotBase || !rowBytes || !vopShownStride) return 0;
	const uint32_t slot = (iova - kIovaSlotBase) / kIovaSlotBytes;
	if (slot >= kIovaSlots) return 0;
	const uint64_t at = uint64_t(iova - kIovaSlotBase - slot * kIovaSlotBytes) +
		(byteOffset / rowBytes) * vopShownStride + byteOffset % rowBytes;
	if ((at >> 12) >= vopSlotCount[slot]) return 0;
	*value = ml_phys_read_word(vm_offset_t(vopSlotPages[slot][at >> 12] + (at & 0xfff)));
	return 1;
}
} // namespace

extern "C" void evb10_vop_direct_check(uint32_t iova) {
	if (!vopDirectReady || iova < kIovaSlotBase) return;
	const uint32_t slot = (iova - kIovaSlotBase) / kIovaSlotBytes;
	if (slot >= kIovaSlots || !vopSlotCount[slot]) return;
	constexpr unsigned kSamples = 512;
	static uint32_t before[kSamples];
	static uint64_t where[kSamples];
	const uint64_t bytes = uint64_t(vopSlotCount[slot]) * 4096;
	const uint64_t step = (bytes / kSamples) & ~uint64_t(3);
	const uint64_t shift = (uint64_t(evb10_vop_check[0]) * 52) & 0x3f;
	for (unsigned i = 0; i < kSamples; ++i) {
		const uint64_t at = ((uint64_t(i) * step + shift) % bytes) & ~uint64_t(3);
		const uint64_t pa = vopSlotPages[slot][at >> 12] + (at & 0xfff);
		where[i] = pa;
		flush_dcache64(pa & ~63ULL, 64, 1);
		before[i] = ml_phys_read_word(vm_offset_t(pa));
	}
	const bool cleaned = mali_clean_caches();
	uint32_t changed = 0;
	for (unsigned i = 0; i < kSamples; ++i) {
		flush_dcache64(where[i] & ~63ULL, 64, 1);
		const uint32_t after = ml_phys_read_word(vm_offset_t(where[i]));
		if (after != before[i]) {
			if (!changed && !evb10_vop_check[2]) {
				evb10_vop_check[3] = before[i];
				evb10_vop_check[4] = after;
				evb10_vop_check_at = where[i];
			}
			++changed;
		}
	}
	evb10_vop_check[0] = evb10_vop_check[0] + 1;
	evb10_vop_check[1] = evb10_vop_check[1] + kSamples;
	evb10_vop_check[2] = evb10_vop_check[2] + changed;
	if (!cleaned) evb10_vop_check[5] = evb10_vop_check[5] + 1;
}
