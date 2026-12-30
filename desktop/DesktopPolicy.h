// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>

// A persisted LaunchAgent must do nothing on another machine or an older ESP.
// Duplicate and truncated options fail closed, including conflicting copies.
static bool fyde_exact_option(const char *line, const char *wanted) {
    const size_t key = strcspn(wanted, "=");
    const size_t length = strlen(wanted);
    bool found = false;
    if (!line || key == length) return false;
    while (*line) {
        line += strspn(line, " \t");
        size_t n = strcspn(line, " \t");
        if (n >= key && !memcmp(line,wanted,key) && (n == key || line[key] == '=')) {
            if (found || n != length || memcmp(line,wanted,n)) return false;
            found = true;
        }
        line += n;
    }
    return found;
}

static bool fyde_session(const char *line, uid_t realUser, uid_t effectiveUser) {
    return realUser && realUser == effectiveUser &&
           fyde_exact_option(line,"fydetab-usb=5") && fyde_exact_option(line,"fyde-ui=1");
}

// These are observations, never hardware or app identifiers. See the boot notes.
enum {
    FySession = 1<<0, FyToolsKey = 1<<1, FyPowerKey = 1<<2, FyMenuProcess = 1<<3,
    FyTopInset = 1<<4, FyKickStarted = 1<<5, FyKickOK = 1<<6, FyOpenMenu = 1<<7,
    FyWallpaperSet = 1<<8, FyWallpaperMatch = 1<<9, FyWallpaperFallback = 1<<10,
    FyWallpaperKept = 1<<11, FyTerminalRequested = 1<<12, FyTerminalOpened = 1<<13,
    FyPowerRequested = 1<<14, FyPowerSent = 1<<15,
};

static uint16_t fyde_observe(uint16_t old, bool running, bool inset) {
    return (old & ~(FyMenuProcess | FyTopInset)) |
           (running ? FyMenuProcess : 0) | (inset ? FyTopInset : 0);
}

enum { FyMenuMaxAttempts = 3 };

static bool fyde_repair_menu(bool active, bool present, bool busy, unsigned attempts) {
    return active && !present && !busy && attempts < FyMenuMaxAttempts;
}

typedef enum { FyKeep, FyInstall, FyRestore } FyBackdropAction;
static FyBackdropAction fyde_backdrop(bool automatic, bool alreadyTried, bool currentIsOurs,
                                     bool systemDefault, bool wantRestore, bool canRestore) {
    if (wantRestore) return !automatic && canRestore ? FyRestore : FyKeep;
    if (currentIsOurs || (automatic && (alreadyTried || !systemDefault))) return FyKeep;
    return FyInstall;
}
