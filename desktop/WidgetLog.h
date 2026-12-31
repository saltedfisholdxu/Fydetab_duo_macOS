// SPDX-License-Identifier: BSD-2-Clause-Patent
// 26C5035r ChronoCore/ChronoKit static log formats. Keep the query and
// decoder in sync. No interpolation of application, widget or user data.
#pragma once
#import <Foundation/Foundation.h>

enum FyWidgetLogSource { FyLogAuto = 0, FyLogWeather = 1, FyLogCalendar = 2 };

// Each row maps one bit to a process followed by fixed format fragments.
// Daemon and host evidence may cover unrelated widgets in the same window.
// Do not filter on rendered messages, user data, locations or widget IDs.
static NSArray<NSArray<NSString *> *> *fyde_widget_templates(enum FyWidgetLogSource source) {
    if (source == FyLogWeather) {
        // Boot 19.12, source 1 only. Keep the order in report-macos-session.py.
        return @[
            @[@"Weather", @" - error reloading all timelines", @" - error reloading timelines of kind",
              @"Unable to deliver timeline reload request"],
            @[@"WeatherWidget", @" - to archive:", @"Unable to fetch entries for intent"],
            @[@"chronod", @"No keys to reload", @"Failed to find widgetEnvironment provider",
              @"Not scheduling timeline reload. Cannot find host", @"No descriptors available",
              @"No matching descriptors found", @"No hosts to schedule reloads for.",
              @"No active placeholders exist because no hosts exist",
              @"Unable to update placeholders because no hosts exist"],
            @[@"chronod", @"reload: succeeded with"],
            @[@"NotificationCenter", @"Content load successful: loading content for key:"],
            @[@"chronod", @"reload widgets requested from", @"Reload timelines of kind:"],
            @[@"Weather", @"Finished widget timeline reload", @" - reloaded all timelines",
              @" - reloaded timelines of kind"],
            @[@"chronod", @"reload: failed with error", @"reload: failed during preparation.",
              @"reload: failed during processing.", @"Disallowing reloads due to extensive failures"],
            @[@"chronod", @"reload: failed with bad archive", @"reload: failed with too large timeline archive",
              @"Failed to create any archive file promises", @"reload: missing file promise",
              @"reload: could not create file handle", @"Failed to write placeholder archive",
              @"Cache miss for live archive; fell back to placeholder"],
            @[@"NotificationCenter", @"Content load failed: unable to find or unarchive file",
              @"Content load failed: initial search for an existing archive was not found",
              @"Encountered an error reading the view archive for"],
            @[@"chronod", @"restricted before first launch", @"Ignoring restricted or unknown extension",
              @"not a valid widget extension identity", @" - not authorized",
              @"isRequestorAuthorized - NOT AUTHORIZED", @"Reload not permitted"],
            @[@"chronod", @"Reload cannot be scheduled as store is blocked",
              @"Abandoning completed reload for blocked entry", @"Blocked because of keybag",
              @"Will be blocked (requiredProtectionLevel:", @"Pending task due to data protection level requirements",
              @"rejected because not yet unlocked from boot", @"Chrono Services are unavailable before first unlock"]
        ];
    }
    // The original auto and Calendar layout, including reserved bit 6 for auto.
    return @[
        @[@"chronod", @"could not resolve a SystemData URL", @"isSupported=false: resolved="],
        @[@"chronod", @"Blocked because of keybag", @"Will be blocked (requiredProtectionLevel:",
          @"Pending task due to data protection level requirements"],
        @[@"chronod", @"Failed to open database", @"Failed to create RelevanceCacheManager with access permission error"],
        @[@"chronod", @"Failed to read the descriptor cache", @"Failed to update the descriptor cache",
          @"No descriptors available", @"No matching descriptors found"],
        @[@"chronod", @"waiting for descriptor cache", @"Error creating extension with",
          @"No hosts to schedule reloads for.", @"No active placeholders exist because no hosts exist",
          @"Unable to update placeholders because no hosts exist"],
        @[@"chronod", @"reload widgets requested from"],
        source == FyLogCalendar ? @[@"Calendar", @"Reloading widget timeline in response to:"] : @[],
        @[@"chronod", @"Not scheduling timeline reload. Cannot find host",
          @"reload: failed during preparation.", @"reload: failed during processing.",
          @"Reload cannot be scheduled as system is migrating", @"Disallowing reloads due to extensive failures",
          @"Reload not permitted.", @"No keys to reload", @"Failed to find widgetEnvironment provider"],
        @[@"chronod", @"Failed to create any archive file promises", @"Failed to write placeholder archive",
          @"reload: failed with bad archive", @"reload: failed with too large timeline archive",
          @"Cache miss for live archive; fell back to placeholder"],
        @[@"chronod", @"rejected because not yet unlocked from boot", @"Chrono Services are unavailable before first unlock"],
        @[@"chronod", @"restricted before first launch", @"Ignoring restricted or unknown extension", @"not a valid widget extension identity", @" - not authorized",
          @"isRequestorAuthorized - NOT AUTHORIZED"],
        @[@"chronod", @"Reload cannot be scheduled as store is blocked", @"Abandoning completed reload for blocked entry"]
    ];
}

// 1 = complete with no matching rows, 2 = matching templates, 3 = command
// unavailable, 4 = capped, 5 = unexpected or incomplete response, 6 = timeout.
// A hit applies to the daemon, not necessarily any particular widget.
static unsigned fyde_widget_decode(int rc, NSString *text, enum FyWidgetLogSource source) {
    if (rc == -2) return 6u << 12;
    if ([text lengthOfBytesUsingEncoding:NSUTF8StringEncoding] >= 65536) return 4u << 12;
    if (rc != 0) return 3u << 12;
    const unsigned unknown = 5u << 12;
    if (![text hasSuffix:@"\n"]) return unknown;
    unsigned bits = 0, rows = 0;
    BOOL finished = NO;
    NSArray<NSArray<NSString *> *> *groups = fyde_widget_templates(source);
    for (NSString *line in [text componentsSeparatedByString:@"\n"]) {
        if (!line.length) continue;
        if (finished) return unknown;
        NSData *data = [line dataUsingEncoding:NSUTF8StringEncoding];
        if (!data) return unknown;
        id item = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
        if (![item isKindOfClass:NSDictionary.class]) return unknown;
        if (item[@"finished"]) {
            if (![item[@"finished"] isEqual:@1] || ![item[@"count"] isEqual:@(rows)]) return unknown;
            finished = YES;
            continue;
        }
        NSString *path = item[@"processImagePath"], *format = item[@"formatString"];
        if (![path isKindOfClass:NSString.class] || ![format isKindOfClass:NSString.class]) return unknown;
        NSString *process = path.lastPathComponent;
        unsigned hit = 0;
        for (NSUInteger i = 0; i < groups.count; ++i) {
            NSArray<NSString *> *rule = groups[i];
            if (![process isEqual:rule.firstObject]) continue;
            for (NSUInteger j = 1; j < rule.count; ++j) {
                if ([format containsString:rule[j]]) hit |= 1u << i;
            }
        }
        if (!hit) return unknown;
        bits |= hit;
        ++rows;
    }
    if (!finished) return unknown;
    return (bits ? 2u : 1u) << 12 | bits;
}

static void fyde_widget_log(FyWidgetActive active, enum FyWidgetLogSource source) {
    if (!active()) return;
    NSMutableArray *queries = [NSMutableArray array];
    for (NSArray<NSString *> *rule in fyde_widget_templates(source)) {
        if (rule.count < 2) continue;
        NSMutableArray *terms = [NSMutableArray array];
        for (NSUInteger j = 1; j < rule.count; ++j)
            [terms addObject:[NSString stringWithFormat:@"formatString CONTAINS \"%@\"", rule[j]]];
        // log stream prints the canonical NSPredicate. Parentheses around
        // a single term disappear there, breaking exact header validation.
        NSString *condition = terms.count == 1 ? terms.firstObject :
            [NSString stringWithFormat:@"(%@)", [terms componentsJoinedByString:@" OR "]];
        [queries addObject:[NSString stringWithFormat:@"(process == \"%@\" AND %@)",
                            rule.firstObject, condition]];
    }
    NSString *predicate = [queries componentsJoinedByString:@" OR "];
    // Boot-82's first Weather render retries occurred 48s after launch.
    // Extend only the explicit Weather stream, still bounded to 64 KiB.
    // Calendar alone needs history because its action precedes the click.
    BOOL live = source != FyLogCalendar;
    NSArray *args;
    if (live) {
        args = @[@"stream", @"--timeout", source == FyLogWeather ? @"65" : @"25", @"--style", @"ndjson",
                 @"--predicate", predicate, @"--level", @"debug"];
    } else {
        int seconds = (int)MIN(60., MAX(1., NSProcessInfo.processInfo.systemUptime));
        args = @[@"show", @"--last", [NSString stringWithFormat:@"%ds", seconds],
                 @"--style", @"ndjson", @"--predicate", predicate, @"--info", @"--debug"];
    }
    runChildOutput(@"/usr/bin/log", args, ^(int rc, NSString *output) {
        if (!active()) return;
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            // log stream may prepend its own predicate to stdout. Only
            // strip our exact banner, never arbitrary non-JSON output.
            NSString *payload = output;
            if (live && [output lengthOfBytesUsingEncoding:NSUTF8StringEncoding] < 65536) {
                NSString *banner = [NSString stringWithFormat:@"Filtering the log data using \"%@\"\n", predicate];
                if ([output hasPrefix:banner]) payload = [output substringFromIndex:banner.length];
            }
            unsigned word = fyde_widget_decode(rc, payload, source) | ((unsigned)source << 15);
            dispatch_async(dispatch_get_main_queue(), ^{
                if (active()) enqueueDesktopNumber(CFSTR("FydetabWidgetLog"), word);
            });
        });
    });
}
