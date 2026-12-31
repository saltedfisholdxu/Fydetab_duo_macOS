// SPDX-License-Identifier: BSD-2-Clause-Patent
// Include after the Aqua agent's asynchronous child and telemetry helpers.
#pragma once
#import <Foundation/Foundation.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <errno.h>

typedef BOOL (^FyWidgetActive)(void);
#import "WidgetLog.h"
enum {
    FyWidgetValid = 1, FyWidgetCommandError, FyWidgetEmpty,
    FyWidgetTooLong, FyWidgetMalformed, FyWidgetUnconfirmed
};

// Keep the identifiers and the only permitted registration paths together.
// Native Calendar and Catalyst Clock/Weather use the same extension point.
static const struct {
    NSString *identifier;
    NSString *application;
} FyWidgetApps[] = {
    {@"com.apple.iCal.CalendarWidgetExtension", @"/System/Applications/Calendar.app"},
    {@"com.apple.clock.WorldClockWidget", @"/System/Applications/Clock.app"},
    {@"com.apple.weather.widget", @"/System/Applications/Weather.app"},
};

static NSString *const FyPhotosWidget = @"com.apple.Photos.PhotosReliveWidget";

// Probe fixed directory metadata only, without opening, enumerating or
// creating any container. Reject symlinks anywhere, including parents.
// 0 unknown (denied, unsupported, unexpected type, ...), 1..4 first
// missing directory, 5 timelines exists. Directory presence alone says
// nothing about an archive's contents or what the desktop displayed.
static unsigned fyde_widget_stage(NSString *containers, NSString *identifier) {
    NSString *path = [containers stringByAppendingPathComponent:identifier];
    unsigned stage = 1;
    for (NSString *part in @[@"Data", @"SystemData", @"com.apple.chrono", @"timelines"]) {
        path = [path stringByAppendingPathComponent:part];
        const char *raw = path.fileSystemRepresentation;
        if (!raw) return 0;
        struct stat st;
        if (fstatat(AT_FDCWD, raw, &st, AT_SYMLINK_NOFOLLOW_ANY) != 0) return errno == ENOENT ? stage : 0;
        if (!S_ISDIR(st.st_mode)) return 0;
        ++stage;
    }
    return stage;
}

// Four 3-bit directory stages, 2 bits for Photos in the final pluginkit
// query (unknown, absent, protected, present), and one manual-action flag.
static void fyde_widget_directories(FyWidgetActive active, unsigned photos, enum FyWidgetLogSource source) {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        NSString *home = NSHomeDirectory();
        NSString *containers = [home stringByAppendingPathComponent:@"Library/Containers"];
        uint32_t state = (photos << 12) | (source != FyLogAuto ? (1u << 14) : 0);
        if (home.isAbsolutePath && home.length > 1) {
            state |= fyde_widget_stage(containers, FyWidgetApps[0].identifier);
            state |= fyde_widget_stage(containers, FyPhotosWidget) << 3;
            state |= fyde_widget_stage(containers, FyWidgetApps[1].identifier) << 6;
            state |= fyde_widget_stage(containers, FyWidgetApps[2].identifier) << 9;
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!active()) return;
            enqueueDesktopNumber(CFSTR("FydetabWidgetState"), state);
            // Live samples start before the request, never after the directory check.
            if (source == FyLogCalendar) fyde_widget_log(active, source);
        });
    });
}

// Decode only complete, non-verbose pluginkit -m listings. Fail closed for
// stderr mixed into stdout, unsupported formats, truncation or no known ID.
// The low three bits mean present (including opted out), the next three
// mean ignored, superseded, debug-only or unknown. Never change elections.
static unsigned fyde_widget_rows(int rc, NSString *text, uint32_t *bits, unsigned *photos) {
    *photos = 0;
    *bits = 0;
    if (rc != 0) return FyWidgetCommandError;
    if (!text.length) return FyWidgetEmpty;
    if ([text lengthOfBytesUsingEncoding:NSUTF8StringEncoding] >= 65536) return FyWidgetTooLong;
    if (![text hasSuffix:@"\n"]) return FyWidgetMalformed;
    NSRegularExpression *pattern = [NSRegularExpression regularExpressionWithPattern:
        @"^ *([+!?=-]?) *([A-Za-z0-9_.-]+)\\((?:[A-Za-z0-9_.-]+|\\([A-Za-z0-9_.-]+\\))\\) *$"
        options:0 error:nil];
    uint32_t found = 0;
    unsigned witnesses = 0, photoState = 1;
    NSString *body = [text substringToIndex:text.length - 1];
    for (NSString *row in [body componentsSeparatedByString:@"\n"]) {
        if (!row.length || row.length > 512) return FyWidgetMalformed;
        NSRange whole = NSMakeRange(0, row.length);
        NSTextCheckingResult *match = [pattern firstMatchInString:row options:0 range:whole];
        if (!match || !NSEqualRanges(match.range, whole)) return FyWidgetMalformed;
        NSString *identifier = [row substringWithRange:[match rangeAtIndex:2]];
        if ([identifier isEqual:@"com.apple.Notes.WidgetExtension"]) witnesses |= 1;
        if ([identifier isEqual:@"com.apple.reminders.WidgetExtension"]) witnesses |= 2;
        NSString *mark = [row substringWithRange:[match rangeAtIndex:1]];
        BOOL optedOut = mark.length && ![mark isEqual:@"+"];
        if ([identifier caseInsensitiveCompare:FyPhotosWidget] == NSOrderedSame && photoState != 2)
            photoState = optedOut ? 2 : 3;
        for (unsigned i = 0; i < 3; ++i) {
            if ([identifier caseInsensitiveCompare:FyWidgetApps[i].identifier] != NSOrderedSame) continue;
            found |= 1u << i;
            if (optedOut) found |= 8u << i;
        }
    }
    // A registry with none of the targets is actionable only with evidence
    // from two other independent built-in widget IDs on this release.
    if (!found && witnesses != 3) return FyWidgetUnconfirmed;
    *bits = found;
    *photos = photoState;
    return FyWidgetValid;
}

// The agent dispatches both entry points and all completions on the main queue.
static BOOL FyWidgetBusy, FyWidgetManualUsed;
static BOOL fyde_widget_continue(FyWidgetActive active) {
    if (active()) return YES;
    FyWidgetBusy = NO;
    return NO;
}
static void fyde_widget_finish(FyWidgetActive active, BOOL manual, uint32_t trace, unsigned photos) {
    enqueueDesktopNumber(CFSTR("FydetabWidgetTrace"), trace);
    fyde_widget_directories(active, photos, manual ? FyLogCalendar : FyLogAuto);
    FyWidgetBusy = NO;
}
static void fyde_widget_query(FyWidgetActive active, void (^done)(unsigned, uint32_t, unsigned)) {
    if (!fyde_widget_continue(active)) return;
    runChildOutput(@"/usr/bin/pluginkit", @[@"-m", @"-P", @"native", @"-P", @"maccatalyst",
                                          @"-p", @"com.apple.widgetkit-extension"],
                   ^(int rc, NSString *output) {
        if (!fyde_widget_continue(active)) return;
        uint32_t bits;
        unsigned photos;
        unsigned state = fyde_widget_rows(rc, output, &bits, &photos);
        done(state, bits, photos);
    });
}

// Serial, bounded to one pass and one follow-up query. Never construct a
// path from pluginkit output, open a UI, remove a cache or restart an agent.
static void fyde_register_widgets(FyWidgetActive active, BOOL manual, unsigned pending, uint32_t trace) {
    if (!fyde_widget_continue(active)) return;
    if (!pending) {
        after(2, ^{
            fyde_widget_query(active, ^(unsigned state, uint32_t bits, unsigned photos) {
                fyde_widget_finish(active, manual, trace | (bits << 12) | (state << 21), photos);
            });
        });
        return;
    }
    unsigned index = (unsigned)__builtin_ctz(pending);
    uint32_t attempted = trace | (1u << (6 + index));
    runChild(@"/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister",
             @[@"-f", FyWidgetApps[index].application], ^(int rc) {
        uint32_t next = rc == 0 ? attempted | (1u << (9 + index)) : attempted;
        fyde_register_widgets(active, manual, rc == 0 ? pending & ~(1u << index) : 0, next);
    });
}

// 24-bit report. At shifts 0/3/6/9/12/15: present, protected, attempted,
// successful command, present again, protected again. Shifts 18/21 encode
// initial and final query state, with zero reserved for a skipped recheck.
static void fyde_widget_start(FyWidgetActive active, BOOL manual) {
    if (FyWidgetBusy || (manual && FyWidgetManualUsed) || !active()) return;
    FyWidgetBusy = YES;
    if (manual) FyWidgetManualUsed = YES;
    fyde_widget_query(active, ^(unsigned state, uint32_t bits, unsigned photos) {
        uint32_t trace = bits | (state << 18);
        // Manual action is restricted to Calendar, even if also missing
        // other widgets. '+' is an explicit opt-in, never set by us.
        unsigned pending = ~bits & (manual ? 1u : 7u);
        if (state == FyWidgetValid && pending) fyde_register_widgets(active, manual, pending, trace);
        else fyde_widget_finish(active, manual, trace, photos);
    });
}
static void fyde_probe_widgets(FyWidgetActive active) {
    fyde_widget_start(active, NO);
}
static void fyde_refresh_calendar(FyWidgetActive active) {
    fyde_widget_start(active, YES);
}
