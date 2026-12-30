// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "FydetabWifiUser.h"
#include <readpassphrase.h>
#include <stdio.h>
#include <unistd.h>

static bool prompt(const char *label, uint8_t *dest, size_t capacity, uint8_t *length) {
    // One extra byte detects overlong input instead of silently truncating it.
    char line[65] = {0};
    bool ok = readpassphrase(label, line, sizeof(line), RPP_REQUIRE_TTY | RPP_ECHO_OFF) != NULL;
    const size_t n = strlen(line);
    ok = ok && n > 0 && n <= capacity;
    if (ok) {
        memcpy(dest, line, n);
        *length = (uint8_t)n;
    }
    FydetabWifiWipe(line, sizeof(line));
    return ok;
}

int main(int argc, char **argv) {
    FydetabWifiRequest req = {.version = FY_WIFI_V1};
    const bool renew = argc == 2 && !strcmp(argv[1], "renew");
    const bool list = argc == 2 && !strcmp(argv[1], "list");
    if (argc == 2 && !strcmp(argv[1], "join")) req.op = FY_WIFI_WPA2;
    else if (argc == 2 && !strcmp(argv[1], "join-open")) req.op = FY_WIFI_OPEN;
    else if (argc == 2 && !strcmp(argv[1], "disconnect")) req.op = FY_WIFI_DISCONNECT;
    else if (argc == 2 && !strcmp(argv[1], "scan")) req.op = FY_WIFI_SCAN;
    else if (!renew && !list && (argc != 2 || strcmp(argv[1], "status"))) {
        fputs("用法  fydetab-wifi status | list | scan | join | join-open | disconnect | renew\n", stderr);
        return 2;
    }
    io_service_t service = FydetabWifiService();
    if (!service) {
        fputs("未找到 AP6275P 控制器\n", stderr);
        return 1;
    }
    int rc = 1;
    const unsigned op = req.op;
    if (renew) {
        int result = FydetabWifiRenew(service);
        puts(FydetabWifiRenewDescription(result));
        rc = result != FY_RENEW_OK;
        goto out;
    }
    if (list) {
        FydetabWifiApInfo aps[FY_WIFI_MAX_APS];
        const size_t n = FydetabWifiReadAps(service, aps, FY_WIFI_MAX_APS);
        if (!n) puts("当前未扫描到可见无线网络。");
        for (size_t i = 0; i < n; ++i) {
            char safe[33];
            for (unsigned j = 0; j < aps[i].ssidLength; ++j) {
                const uint8_t b = aps[i].ssid[j];
                safe[j] = (b >= 0x20 && b != 0x7f) ? (char)b : '?';
            }
            safe[aps[i].ssidLength] = 0;
            const char *band = aps[i].channelBand == 5 ? "5GHz" : aps[i].channelBand == 6 ? "6GHz" : aps[i].channelBand == 2 ? "2.4G" : "----";
            printf("%-32s  %-4s  %4d dBm  %s\n", safe, band, (int)aps[i].rssi, FydetabWifiSecurityLabel(aps[i].flags));
        }
        rc = 0;
        goto out;
    }
    if (op == FY_WIFI_WPA2 || op == FY_WIFI_OPEN) {
        if (!prompt("网络名（不回显） ", req.ssid, sizeof(req.ssid), &req.ssidLength) ||
            (op == FY_WIFI_WPA2 && !prompt("WPA2 密码（不回显） ", req.pass, sizeof(req.pass), &req.passLength))) {
            fputs("输入无效，请在本机终端内交互输入\n", stderr);
            goto out;
        }
    }
    if (op) {
        const IOReturn result = FydetabWifiSubmit(service, &req);
        if (result != kIOReturnSuccess) {
            fprintf(stderr, "%s (0x%x)\n", FydetabWifiError(result), (unsigned)result);
            goto out;
        }
    }
    for (int i = 0; i < 45; ++i) {
        if (op) sleep(1);
        const FydetabWifiStatus s = FydetabWifiRead(service);
        if (!op) rc = s.state < 0;
        else if (op == FY_WIFI_SCAN || op == FY_WIFI_DISCONNECT) {
            if (s.state != NW_STA_IDLE && i < 20) continue;
            rc = s.state != NW_STA_IDLE || s.result != NW_RES_OK;
        } else {
            if ((s.state == NW_STA_AUTH || s.state == NW_STA_ASSOC || s.state == NW_STA_KEYS ||
                 (s.state == NW_STA_UP && !s.ipv4)) && i < 44) continue;
            rc = s.state != NW_STA_UP || !s.ipv4;
        }
        char desc[192];
        FydetabWifiFormatDescription(s, desc, sizeof(desc));
        printf("%s。扫描记录 %d 个接入点。\n", desc, s.aps);
        break;
    }
out:
    FydetabWifiWipe(&req, sizeof(req));
    IOObjectRelease(service);
    return rc;
}
