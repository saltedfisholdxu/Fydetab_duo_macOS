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

/* Optional Mali cache flush hook (overridden when Ken-u/Mali is linked in Milestone 2) */
STUB void mali_clean_caches(void) {}

/* Optional AP6275P Wi-Fi data-plane hooks (overridden when FydetabWifi is linked in Milestone 2) */
STUB int fydetab_wifi_get_mac(uint8_t mac[6]) { (void)mac; return 0; }
STUB int fydetab_wifi_tx_active(void) { return 0; }
STUB int fydetab_wifi_tx_mbuf(void *m) { (void)m; return -1; }

/* Qualcomm DPU / Adreno / sheng weak_import hooks in NativeLegacyDisplay (inert on RK3588S) */
STUB volatile uint32_t native_ufs_dpu_state;
STUB uint32_t native_ufs_dpu_map(unsigned slot, const uint64_t *pages, unsigned count) {
    (void)slot; (void)pages; (void)count;
    return 0;
}
STUB bool native_adreno_both_rings_fences(uint32_t *a, uint32_t *b, uint32_t *c, uint32_t *d) {
    (void)a; (void)b; (void)c; (void)d;
    return false;
}
STUB bool native_adreno_fences(uint32_t *submitted, uint32_t *retired) {
    (void)submitted; (void)retired;
    return false;
}
STUB bool native_adreno_fences_detail(uint32_t *a, uint32_t *b, uint32_t *c) {
    (void)a; (void)b; (void)c;
    return false;
}
STUB bool native_adreno_surface_fence(uint64_t a, uint64_t b, uint64_t c, void *info) {
    (void)a; (void)b; (void)c; (void)info;
    return false;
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
STUB bool native_dpu_ubwc_companion_matches(uint64_t a, const void *b, bool c) {
    (void)a; (void)b; (void)c;
    return false;
}

STUB bool native_gpu_trace_enabled(void) { return false; }
STUB void native_gpu_trace_record(uint32_t a, uint64_t b, uint64_t c, uint64_t d) {
    (void)a; (void)b; (void)c; (void)d;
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
