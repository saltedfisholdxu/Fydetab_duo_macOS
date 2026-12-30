// SPDX-License-Identifier: BSD-2-Clause-Patent
// Transient commands only. Never put a request in the IORegistry property table.
#ifndef FYDETAB_WIFI_CONTROL_H
#define FYDETAB_WIFI_CONTROL_H

#include <stdint.h>
#include <stddef.h>
#include "nw_abi.h"

#define FY_WIFI_CLASS "FydetabEthernetController"
#define FY_WIFI_COMMAND "FydetabWifiRequest"
#define FY_WIFI_STATE "FydetabWifiState"
#define FY_WIFI_RESULT "FydetabWifiResult"
#define FY_WIFI_COUNT "FydetabWifiAPCount"
#define FY_WIFI_INTERFACE "FydetabWifiInterfaceName"
#define FY_WIFI_SCAN_LIST "FydetabWifiScanList"
#define FY_WIFI_ASSOC_GEN "FydetabWifiAssocGen"
#define FY_WIFI_MAX_APS 32u
enum { FY_WIFI_V1 = 1, FY_WIFI_WPA2 = 1, FY_WIFI_OPEN, FY_WIFI_DISCONNECT, FY_WIFI_SCAN };
enum { FY_WIFI_AP_PRIVACY = 1u << 0, FY_WIFI_AP_RSN = 1u << 1, FY_WIFI_AP_WPA = 1u << 2 };
typedef struct {
    uint8_t version, op, ssidLength, passLength;
    uint8_t ssid[32], pass[63];
} FydetabWifiRequest;
typedef struct {
    uint8_t ssidLength, flags, reserved[2];
    int8_t rssi;
    uint8_t channelBand;
    uint16_t freqMhz;
    uint8_t ssid[32];
} FydetabWifiApInfo;

static inline void FydetabWifiWipe(void *ptr, size_t size) {
    volatile uint8_t *p = (volatile uint8_t *)ptr;
    while (size--) *p++ = 0;
}

static inline int FydetabWifiValid(const FydetabWifiRequest *r) {
    if (!r || r->version != FY_WIFI_V1) return 0;
    if (r->op == FY_WIFI_DISCONNECT || r->op == FY_WIFI_SCAN)
        return !r->ssidLength && !r->passLength;
    if (!r->ssidLength || r->ssidLength > sizeof r->ssid) return 0;
    if (r->op == FY_WIFI_OPEN) return !r->passLength;
    if (r->op != FY_WIFI_WPA2 || r->passLength < 8 || r->passLength > sizeof r->pass) return 0;
    for (unsigned i = 0; i < r->passLength; ++i)
        if (r->pass[i] < 32 || r->pass[i] > 126) return 0;
    return 1;
}

static inline int FydetabWifiCanControl(int root, int consoleUser, int consoleSession) {
    return root || (consoleUser && consoleSession);
}

static inline uint8_t FydetabWifiParseSecurity(uint16_t caps, const uint8_t *ie, size_t ieLen) {
    uint8_t flags = (caps & 0x0010u) ? FY_WIFI_AP_PRIVACY : 0u;
    size_t off = 0;
    while (ie && off + 2u <= ieLen) {
        const uint8_t id = ie[off];
        const uint8_t len = ie[off + 1u];
        off += 2u;
        if (len > ieLen - off) break;
        if (id == 48u && len >= 2u) {
            flags |= FY_WIFI_AP_RSN;
        } else if (id == 221u && len >= 4u &&
                   ie[off] == 0x00u && ie[off + 1u] == 0x50u &&
                   ie[off + 2u] == 0xf2u && ie[off + 3u] == 0x01u) {
            flags |= FY_WIFI_AP_WPA;
        }
        off += len;
    }
    return flags;
}

static inline uint8_t FydetabWifiBand(uint32_t freqMhz) {
    if (freqMhz >= 5925u) return 6u;
    if (freqMhz >= 4900u) return 5u;
    if (freqMhz >= 2400u && freqMhz <= 2500u) return 2u;
    return 0u;
}

static inline int FydetabWifiApBetter(const FydetabWifiApInfo *cand, const FydetabWifiApInfo *cur) {
    const int effCand = (int)cand->rssi + (cand->channelBand >= 5u ? 5 : 0);
    const int effCur = (int)cur->rssi + (cur->channelBand >= 5u ? 5 : 0);
    if (effCand != effCur) return effCand > effCur;
    return cand->rssi > cur->rssi;
}

static inline void FydetabWifiAddAp(const struct nw_bss_info *raw,
                                    FydetabWifiApInfo *out, size_t *count, size_t maxOut) {
    if (!raw || !out || !count || !maxOut) return;
    if (!raw->ssid_len || raw->ssid_len > sizeof(raw->ssid)) return;
    int anyNz = 0;
    for (unsigned i = 0; i < raw->ssid_len; ++i) {
        if (raw->ssid[i]) { anyNz = 1; break; }
    }
    if (!anyNz) return;

    FydetabWifiApInfo cand;
    cand.ssidLength = raw->ssid_len;
    const size_t ieLen = raw->ie_len <= sizeof(raw->ie) ? raw->ie_len : sizeof(raw->ie);
    cand.flags = FydetabWifiParseSecurity(raw->caps, raw->ie, ieLen);
    cand.reserved[0] = 0;
    cand.reserved[1] = 0;
    cand.rssi = raw->signal_dbm;
    cand.channelBand = FydetabWifiBand(raw->freq_mhz);
    cand.freqMhz = raw->freq_mhz <= 0xffffu ? (uint16_t)raw->freq_mhz : 0u;
    for (unsigned i = 0; i < sizeof(cand.ssid); ++i)
        cand.ssid[i] = i < cand.ssidLength ? raw->ssid[i] : 0u;

    for (size_t i = 0; i < *count; ++i) {
        if (out[i].ssidLength != cand.ssidLength) continue;
        int same = 1;
        for (unsigned j = 0; j < cand.ssidLength; ++j) {
            if (out[i].ssid[j] != cand.ssid[j]) { same = 0; break; }
        }
        if (same) {
            const uint8_t merged = (uint8_t)(out[i].flags | cand.flags);
            if (FydetabWifiApBetter(&cand, &out[i])) out[i] = cand;
            out[i].flags = merged;
            return;
        }
    }
    if (*count < maxOut) {
        out[(*count)++] = cand;
        return;
    }
    size_t minIdx = 0;
    for (size_t i = 1; i < *count; ++i) {
        if (out[i].rssi < out[minIdx].rssi) minIdx = i;
    }
    if (cand.rssi > out[minIdx].rssi) out[minIdx] = cand;
}

static inline int FydetabWifiApOrder(const FydetabWifiApInfo *a, const FydetabWifiApInfo *b) {
    if (a->rssi != b->rssi) return a->rssi > b->rssi;
    if (a->channelBand != b->channelBand) return a->channelBand > b->channelBand;
    const unsigned minLen = a->ssidLength < b->ssidLength ? a->ssidLength : b->ssidLength;
    for (unsigned i = 0; i < minLen; ++i) {
        if (a->ssid[i] != b->ssid[i]) return a->ssid[i] < b->ssid[i];
    }
    return a->ssidLength < b->ssidLength;
}

static inline void FydetabWifiSortAps(FydetabWifiApInfo *out, size_t count) {
    for (size_t i = 1; i < count; ++i) {
        const FydetabWifiApInfo key = out[i];
        size_t j = i;
        while (j > 0 && FydetabWifiApOrder(&key, &out[j - 1])) {
            out[j] = out[j - 1];
            --j;
        }
        out[j] = key;
    }
}

static inline size_t FydetabWifiCollectAps(const struct nw_bss_info *raw, size_t rawCount,
                                           FydetabWifiApInfo *out, size_t maxOut) {
    size_t count = 0;
    if (!raw || !out || !maxOut) return 0;
    for (size_t i = 0; i < rawCount; ++i)
        FydetabWifiAddAp(&raw[i], out, &count, maxOut);
    FydetabWifiSortAps(out, count);
    return count;
}
#endif
