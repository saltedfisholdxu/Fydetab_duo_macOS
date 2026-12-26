// SPDX-License-Identifier: BSD-2-Clause-Patent
// Strong definitions for optional hooks not linked in this CPU-present build.
// Note: arm64e static kernel builds with -fixup_chains emit N_WEAK_DEF functions referenced
// through __auth_ptr/GOT slots as chained-fixup imports, which XnuPrelink rejects; therefore
// these board-scoped stubs are non-weak (guarded out when the real driver archive is enabled).

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define STUB

/* Boot progress screen (not used on Fydetab Duo) */
STUB int boot_progress_prepare_scanout(void) { return 1; }
STUB void boot_progress_cancel_scanout(void) {}
STUB void boot_progress_stage(const char *message) { (void)message; }
STUB char boot_progress_ext[8][48];
STUB int boot_progress_pulse_anchor(uintptr_t address, uint64_t bytes, unsigned width, unsigned height, unsigned row) {
    (void)address; (void)bytes; (void)width; (void)height; (void)row;
    return 0;
}

/* Optional process exit trace hook in bsd/kern/kern_exit.c */
STUB void native_exit_trace(int pid, const char *name, int status) {
    (void)pid; (void)name; (void)status;
}

/* Optional Mali cache flush hook (overridden when Ken-u/Mali is linked in Milestone 2).
 * Must match FydetabVopDirect.cpp (`extern "C" bool mali_clean_caches(void)`). */
STUB bool mali_clean_caches(void) { return false; }

/* Optional AP6275P Wi-Fi data-plane hooks (overridden when FydetabWifi is linked in Milestone 2).
 * fydetab_wifi_get_mac returns 0 ONLY on success (FydetabEthernet.cpp:123), so stub must return -1. */
STUB int fydetab_wifi_get_mac(uint8_t mac[6]) { (void)mac; return -1; }
STUB int fydetab_wifi_tx_active(void) { return 0; }
STUB int fydetab_wifi_tx_mbuf(void *m) { (void)m; return -1; }

/* Qualcomm DPU / Adreno / sheng weak_import hooks in NativeLegacyDisplay (inert on RK3588S).
 * IMPORTANT: Because arm64e static kernel builds require non-weak definitions here, `&native_adreno_*`
 * evaluates non-NULL in NativeLegacyDisplay::gpuWrote() / gpuWroteLayers(). Returning false would
 * cause an infinite 200 us fenceTimer spin on any direct-scanout path; returning true with retired==0
 * and submitted==0 reports immediate completion (zero pending GPU work). */
STUB volatile uint32_t native_ufs_dpu_state;
STUB uint32_t native_ufs_dpu_map(unsigned slot, const uint64_t *pages, unsigned count) {
    (void)slot; (void)pages; (void)count;
    return 0;
}
STUB bool native_adreno_both_rings_fences(uint32_t *r0_sub, uint32_t *r0_hw, uint32_t *r1_sub, uint32_t *r1_hw) {
    if (r0_sub) *r0_sub = 0;
    if (r0_hw) *r0_hw = 0;
    if (r1_sub) *r1_sub = 0;
    if (r1_hw) *r1_hw = 0;
    return true;
}
STUB bool native_adreno_fences(uint32_t *submitted, uint32_t *retired) {
    if (submitted) *submitted = 0;
    if (retired) *retired = 0;
    return true;
}
STUB bool native_adreno_fences_detail(uint32_t *submitted, uint32_t *retired, uint32_t *detail) {
    if (submitted) *submitted = 0;
    if (retired) *retired = 0;
    if (detail) { detail[0] = 0; detail[1] = 0; detail[2] = 4; }
    return true;
}
STUB bool native_adreno_surface_fence(uint64_t a, uint64_t b, uint64_t c, void *info) {
    (void)a; (void)b; (void)c;
    if (info) {
        uint32_t *w = (uint32_t *)info;
        for (unsigned i = 0; i < 9; ++i) w[i] = 0;
    }
    return true;
}
STUB void native_adreno_register_display_wake(void (*cb)(void *), void *ctx) { (void)cb; (void)ctx; }
STUB void native_adreno_arm_display_watch(uint32_t a, uint32_t b, uint32_t c, bool d) {
    (void)a; (void)b; (void)c; (void)d;
}
STUB void native_adreno_disarm_display_watch(void) {}
STUB bool native_adreno_ring_done_lockfree(uint32_t ring_done[2], uint32_t *epoch) {
    (void)ring_done; (void)epoch;
    return false;
}
STUB void native_adreno_scanout_released(void) {}

STUB bool native_dpu_ubwc_ready(void) { return false; }
STUB void native_dpu_set_scanout_slot(unsigned slot, uint64_t phys) { (void)slot; (void)phys; }
STUB bool native_dpu_retain_ubwc_companion(uint64_t a, void **b, uint32_t *c, uint32_t *d, uint32_t *e, uint32_t *f) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
    return false;
}
STUB bool native_dpu_query_ubwc_surface(uint64_t a, uint32_t *b, uint32_t *c, uint32_t *d, uint32_t *e) {
    (void)a; (void)b; (void)c; (void)d; (void)e;
    return false;
}
STUB bool native_dpu_ubwc_companion_matches(uint64_t a, const void *b, bool cur_active) {
    (void)a; (void)b;
    return !cur_active;
}

STUB int native_gpu_trace_enabled(void) { return 0; }
STUB void native_gpu_trace_record(uint32_t event, uint32_t pid, const uint64_t *values, uint32_t count) {
    (void)event; (void)pid; (void)values; (void)count;
}

STUB int qcom_dsi_backlight_set_level(int32_t level_q16) { (void)level_q16; return 0; }
STUB int qcom_dsi_backlight_set_nits(int32_t nits_q16) { (void)nits_q16; return 0; }
STUB int sheng_backlight_set_level(int32_t level_q16) { (void)level_q16; return 0; }

STUB void sheng_display_standby_notify(bool off) { (void)off; }
STUB void sheng_display_standby_wait_awake(void) {}
STUB int sheng_dpu_vblank_register(void (*cb)(void *), void *ctx) { (void)cb; (void)ctx; return -1; }
STUB void sheng_dpu_vblank_arm(bool enable) { (void)enable; }
STUB uint64_t sheng_dpu_vblank_last_abs(void) { return 0; }
STUB void sheng_gpu_note_display_wait(void) {}
