#!/usr/bin/env python3
"""Exercise the Aqua widget probe with Foundation and fake child processes only."""
from pathlib import Path
import subprocess as sp
import tempfile

desktop = Path(__file__).resolve().parents[1] / "desktop"
source = r'''
#import <Foundation/Foundation.h>
#include <assert.h>

static BOOL active;
static NSString *mockHome;
static unsigned dirReports, mask, logReports, logMask, logReads;
static NSString *messages;
static BOOL streamNoise, noHeader;
static BOOL loseBeforeReply;
static void immediate(dispatch_queue_t queue, dispatch_block_t block) {
    if (loseBeforeReply && queue == dispatch_get_main_queue()) active = NO;
    block();
}
#define dispatch_async immediate
#define NSHomeDirectory() mockHome
static void (^duringQuery)(void);
static int lose, reads, writes, reports, queryError, writeError;
static NSString *first, *second;
static uint32_t trace, targets;
static void enqueueDesktopNumber(CFStringRef key, uint32_t value) {
    if (CFEqual(key, CFSTR("FydetabWidgetLog"))) {
        assert(active && value < 0x18000);
        ++logReports;
        logMask = value;
        return;
    }
    if (CFEqual(key, CFSTR("FydetabWidgetState"))) {
        assert(active && value <= 0x7fff);
        ++dirReports;
        mask = value;
        return;
    }
    assert(active && CFEqual(key, CFSTR("FydetabWidgetTrace")));
    assert(value < (1u << 24) && ++reports == 1);
    trace = value;
}
static void after(NSTimeInterval delay, dispatch_block_t block) {
    assert(delay > 0 && delay <= 5);
    if (lose == 3) active = NO;
    block();
}
static void runChildOutput(NSString *path, NSArray *args, void (^done)(int, NSString *)) {
    if ([path isEqual:@"/usr/bin/log"]) {
        assert(active && args.count == 9 && [args[3] isEqual:@"--style"] && [args[4] isEqual:@"ndjson"] &&
               [args[5] isEqual:@"--predicate"]);
        NSString *predicate = args[6];
        assert([predicate containsString:@"process == \"chronod\" AND ("] &&
               [predicate containsString:@"formatString CONTAINS"] &&
               [predicate containsString:@"reload: failed during preparation."] &&
               [predicate containsString:@"reload: failed with bad archive"] &&
               ![predicate containsString:@"eventMessage"]);
        BOOL calendarQuery = [predicate containsString:@"process == \"Calendar\""];
        BOOL weatherQuery = [predicate containsString:@"process == \"Weather\""];
        assert(!(calendarQuery && weatherQuery));
        assert([predicate containsString:@"process == \"WeatherWidget\""] == weatherQuery);
        assert([predicate containsString:@"process == \"NotificationCenter\""] == weatherQuery);
        assert([predicate containsString:@"reloaded timelines of kind"] == weatherQuery);
        assert([predicate containsString:@"No keys to reload"]);
        assert([predicate containsString:@"reload: succeeded with"] == weatherQuery);
        assert([predicate containsString:@"No hosts to schedule reloads for."]);
        assert([predicate containsString:@"No matching descriptors found"]);
        assert([predicate containsString:@"Content load successful:"] == weatherQuery);
        assert([predicate containsString:@"Failed to open database"] == !weatherQuery);
        assert([predicate containsString:@"Reloading widget timeline in response to:"] == calendarQuery);
        if (calendarQuery) {
            assert([args[0] isEqual:@"show"] && [args[1] isEqual:@"--last"] &&
                   [args[2] hasSuffix:@"s"] && [args[2] intValue] <= 60 && [args[2] intValue] > 0 &&
                   [args[7] isEqual:@"--info"] && [args[8] isEqual:@"--debug"]);
        } else {
            assert([args[0] isEqual:@"stream"] && [args[1] isEqual:@"--timeout"] &&
                   [args[2] isEqual:(weatherQuery ? @"65" : @"25")] && [args[7] isEqual:@"--level"] && [args[8] isEqual:@"debug"]);
        }
        ++logReads;
        // log stream echoes the normalized NSPredicate, not the exact
        // argument string. On boot-84 a one-item OR group lost its parens.
        NSString *canonical = [NSPredicate predicateWithFormat:predicate argumentArray:@[]].predicateFormat;
        NSString *banner = [NSString stringWithFormat:@"Filtering the log data using \"%@\"\n",
                            streamNoise ? @"unexpected" : canonical];
        done(0, (calendarQuery || noHeader) ? messages : [banner stringByAppendingString:messages]);
        return;
    }
    assert(active && reads < 2);
    assert([path isEqual:@"/usr/bin/pluginkit"]);
    assert(([args isEqual:@[@"-m", @"-P", @"native", @"-P", @"maccatalyst",
                             @"-p", @"com.apple.widgetkit-extension"]]));
    ++reads;
    if (duringQuery) duringQuery();
    if (lose == 1) active = NO;
    done(queryError, reads == 1 ? first : second);
}
static void runChild(NSString *path, NSArray *args, void (^done)(int)) {
    assert(active && reads == 1);
    assert([path isEqual:@"/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"]);
    assert(args.count == 2 && [args[0] isEqual:@"-f"]);
    NSArray *apps = @[@"/System/Applications/Calendar.app", @"/System/Applications/Clock.app",
                       @"/System/Applications/Weather.app"];
    NSUInteger i = [apps indexOfObject:args[1]];
    assert(i < 3 && !(targets & (1u << i)));
    targets |= 1u << i;
    ++writes;
    if (lose == 2) active = NO;
    done(writeError);
}
#import "WidgetRegistration.h"
static unsigned checkWeatherLog(int code, NSString *text) {
    return fyde_widget_decode(code, text, FyLogWeather);
}
static NSString *const calendar = @"     com.apple.iCal.CalendarWidgetExtension(1.0)\n";
static NSString *const clockRow = @"     com.apple.clock.WorldClockWidget(1.1)\n";
static NSString *const weather = @"     com.apple.weather.widget(6.0)\n";
static NSString *const other = @"     org.example.other((null))\n";
static NSString *all;
static uint32_t test(NSString *output, int rc, NSString *recheck, int update, int drop) {
    first = output; second = recheck; lose = drop;
    active = drop != 4;
    queryError = rc; writeError = update;
    trace = targets = reads = writes = reports = 0;
    fyde_probe_widgets(^BOOL{ return active; });
    assert(!FyWidgetBusy);
    assert(reports == (drop ? 0 : 1));
    if (!drop) {
        assert(reads == 1 + !!writes);
        assert(((trace >> 6) & 7) == targets);
    }
    return trace;
}
static void skip(NSString *output, int rc, unsigned status) {
    assert(test(output, rc, nil, 0, 0) == status << 18);
    assert(!writes);
}
int main(int argc, char **argv) { @autoreleasepool {
    assert(argc == 2);
    mockHome = [NSString stringWithUTF8String:argv[1]];
    all = [@[calendar, clockRow, weather, other] componentsJoinedByString:@""];
    assert(test(all, 0, nil, 0, 0) == ((1u << 18) | 7u));
    skip(nil, -1, 2);
    skip(calendar, 1, 2);
    skip(@"", 0, 3);
    skip([@"x" stringByPaddingToLength:65536 withString:@"x" startingAtIndex:0], 0, 4);
    skip([all substringToIndex:all.length-1], 0, 5);
    skip([calendar stringByAppendingString:@"error: partial result\n"], 0, 5);
    skip([clockRow stringByAppendingString:@"     missing.version\n"], 0, 5);
    skip([calendar stringByAppendingString:@"\n"], 0, 5);
    skip(other, 0, 6);
    NSString *notes = @"     com.apple.Notes.WidgetExtension(1.0)\n";
    NSString *reminders = @"     com.apple.reminders.WidgetExtension(1.0)\n";
    skip([other stringByAppendingString:notes], 0, 6);
    skip([notes stringByAppendingString:notes], 0, 6);
    skip([reminders stringByAppendingString:other], 0, 6);
    assert(test([notes stringByAppendingString:reminders], 0, all, 0, 0) ==
           ((1u<<18) | (1u<<21) | (7u<<6) | (7u<<9) | (7u<<12)) && writes == 3);
    skip(@"     com.apple.iCal.CalendarWidgetExtension.extra(1.0)\n", 0, 6);
    for (NSString *mark in @[@"-", @"!", @"=", @"?"]) {
        NSString *list = [mark stringByAppendingString:all];
        assert(test(list, 0, nil, 0, 0) == ((1u << 18) | 7u | (1u << 3)));
        assert(!writes);
    }
    for (unsigned mask = 1; mask < 7; ++mask) {
        NSMutableString *rows = other.mutableCopy;
        if (mask & 1) [rows appendString:calendar];
        if (mask & 2) [rows appendString:clockRow];
        if (mask & 4) [rows appendString:weather];
        unsigned missing = 7 ^ mask;
        unsigned expected = (1u<<18) | (1u<<21) | mask | (missing<<6) | (missing<<9) | (7u<<12);
        assert(test(rows, 0, all, 0, 0) == expected && targets == missing);
    }
    NSString *two = [clockRow stringByAppendingString:weather];
    assert(test(two, 0, two, 1, 0) == ((1u<<18)|(1u<<21)|6u|(1u<<6)|(6u<<12)));
    assert(test(two, 0, @"", 0, 0) == ((1u<<18)|(3u<<21)|6u|(1u<<6)|(1u<<9)));
    test(calendar, 0, all, 0, 1); assert(!writes && reads==1);
    test(calendar, 0, all, 0, 2); assert(writes==1 && reads==1);
    test(calendar, 0, all, 0, 3); assert(writes==2 && reads==1);
    test(calendar, 0, all, 0, 4); assert(!writes && !reads);
    FyWidgetActive current = ^BOOL{ return active; };
    duringQuery = ^{ fyde_refresh_calendar(current); };
    test(all, 0, nil, 0, 0);
    assert(!FyWidgetManualUsed && !writes && reads == 1);
    duringQuery = ^{ fyde_probe_widgets(current); };
    for (NSString *mark in @[@"-", @"!", @"=", @"?"]) {
        FyWidgetManualUsed = NO;
        first = [mark stringByAppendingString:all];
        reads = writes = reports = 0;
        fyde_refresh_calendar(current);
        assert(trace == ((1u<<18)|7u|8u) && !writes && reads == 1 && !FyWidgetBusy);
    }
    for (NSString *listing in @[all, two]) {
        FyWidgetManualUsed = NO;
        first = listing; second = all;
        trace = reads = writes = reports = targets = 0;
        fyde_refresh_calendar(current);
        int missing = listing == two;
        assert(trace == (missing ? ((1u<<18)|(1u<<21)|(1u<<6)|(1u<<9)|(7u<<12)|6u) : ((1u<<18)|7u)));
        assert(writes == missing && reads == 1 + missing && targets == (unsigned)missing && !FyWidgetBusy);
        fyde_refresh_calendar(current);
        assert(writes == missing && reads == 1 + missing && reports == 1);
    }
    duringQuery = nil;
    dirReports = mask = 0;
    NSString *photos = @"     com.apple.Photos.PhotosReliveWidget(1.0)\n";
    unsigned stages = 5 | (2<<3) | (1<<6); // Weather = unknown because of a parent symlink.
    test([all stringByAppendingString:photos], 0, nil, 0, 0);
    assert(dirReports == 1 && mask == (stages | (3 << 12)) && !writes);
    test([all stringByAppendingFormat:@"-%@",photos], 0, nil, 0, 0);
    assert(mask == (stages | (2 << 12)) && !writes);
    test([all stringByAppendingFormat:@"-%@%@",photos,photos], 0, nil, 0, 0);
    assert(mask == (stages | (2 << 12)) && !writes);
    test(all, 0, nil, 0, 0);
    assert(mask == (stages | (1 << 12)) && !writes);
    test(all, 9, nil, 0, 0);
    assert(mask == stages && !writes);
    test(two, 0, [all stringByAppendingString:photos], 0, 0);
    assert(mask == (stages | (3 << 12)) && writes == 1);
    FyWidgetManualUsed = NO;
    trace = reads = writes = reports = targets = 0; first = all;
    fyde_refresh_calendar(current);
    assert(!writes && mask == (stages | (1 << 12) | (1 << 14)));
    loseBeforeReply = YES;
    dirReports = 0;
    test(all, 0, nil, 0, 0);
    assert(!dirReports);
    loseBeforeReply = NO;
    active = YES;
    NSString *footer = @"{\"finished\":true,\"count\":0}\n";
    NSString *(^row)(NSString *) = ^NSString *(NSString *fmt) {
        NSDictionary *d = @{@"processImagePath":@"/System/Library/PrivateFrameworks/ChronoCore.framework/Support/chronod",
                            @"formatString":fmt, @"eventMessage":@"Blocked because of keybag PRIVATE"};
        NSData *json = [NSJSONSerialization dataWithJSONObject:d options:0 error:nil];
        return [[[NSString alloc] initWithData:json encoding:NSUTF8StringEncoding] stringByAppendingString:@"\n"];
    };
    assert(checkWeatherLog(0, footer) == 0x1000);
    assert(checkWeatherLog(1, footer) == 0x3000);
    assert(checkWeatherLog(-1, @"") == 0x3000);
    assert(checkWeatherLog(-2, @"") == 0x6000);
    assert(checkWeatherLog(0, @"") == 0x5000);
    assert(checkWeatherLog(0, @"[]\n") == 0x5000);
    assert(checkWeatherLog(0, @"{\"finished\":1,\"count\":42}\n") == 0x5000);
    assert(checkWeatherLog(0, [@"x" stringByPaddingToLength:65536 withString:@"x" startingAtIndex:0]) == 0x4000);
    NSString *entry = row(@"%{public}s Reload cannot be scheduled as store is blocked");
    assert(checkWeatherLog(0, entry) == 0x5000);
    NSString *one = [entry stringByAppendingString:@"{\"finished\":true,\"count\":1}\n"];
    assert(checkWeatherLog(0, one) == 0x2800);
    assert(checkWeatherLog(0, [one stringByReplacingOccurrencesOfString:@"chronod" withString:@"other"]) == 0x5000);
    assert(checkWeatherLog(0, [one stringByAppendingString:@"PRIVATE"]) == 0x5000);
    assert(checkWeatherLog(0, [row(@"Unknown") stringByAppendingString:footer]) == 0x5000);
    // Actual 26C5035r format strings. A positive hit requires the correct
    // process AND a fixed template, regardless of rendered eventMessage.
    NSString *(^example)(NSString *,NSString *) = ^NSString *(NSString *proc, NSString *fmt) {
        return [row(fmt) stringByReplacingOccurrencesOfString:@"chronod" withString:proc];
    };
    NSArray *manual = @[
        @[@"Weather", @"%{public}s - error reloading timelines of kind '%{public}s': %{public}@"],
        @[@"WeatherWidget", @"Request began for %{public}s - to archive: %{public}s"],
        @[@"chronod", @"Reload %{public}@: No keys to reload"],
        @[@"chronod", @"%{public}s reload: succeeded with %{public}ld entries"],
        @[@"NotificationCenter", @"Content load successful: loading content for key: %{public}s"],
        @[@"chronod", @"Reload timelines of kind: %{public}s containedIn: %{public}s, reason: %{public}s"],
        @[@"Weather", @"%{public}s - reloaded timelines of kind '%{public}s'"],
        @[@"chronod", @"%{public}s reload: failed with error %{public}s)"],
        @[@"chronod", @"%{public}s reload: failed with bad archive"],
        @[@"NotificationCenter", @"Content load failed: unable to find or unarchive file for key: %{public}s."],
        @[@"chronod", @"[WidgetCenter] Unable to reload widgets because it is not a valid widget extension identity."],
        @[@"chronod", @"Reload cannot be scheduled as store is blocked"]
    ];
    NSArray *legacy = @[@"could not resolve a SystemData URL", @"Blocked because of keybag",
        @"Failed to open database", @"Failed to read the descriptor cache",
        @"waiting for descriptor cache", @"reload widgets requested from",
        @"Reloading widget timeline in response to:", @"reload: failed during preparation.",
        @"Failed to create any archive file promises", @"rejected because not yet unlocked from boot",
        @"restricted before first launch", @"Reload cannot be scheduled as store is blocked"];
    NSString *end = @"{\"finished\":true,\"count\":1}\n";
    NSMutableString *many = [NSMutableString string];
    for (unsigned i = 0; i < 12; ++i) {
        NSString *proc = manual[i][0], *fmt = manual[i][1];
        NSString *s = example(proc, fmt);
        [many appendString:s];
        assert(checkWeatherLog(0, [s stringByAppendingString:end]) == (0x2000u | (1u << i)));
        NSString *otherProc = [proc isEqual:@"chronod"] ? @"Weather" : @"chronod";
        assert(checkWeatherLog(0, [example(otherProc,fmt) stringByAppendingString:end]) == 0x5000);
        assert(checkWeatherLog(0, [example([proc stringByAppendingString:@"Helper"],fmt) stringByAppendingString:end]) == 0x5000);
        NSString *old = [example(i==6?@"Calendar":@"chronod", legacy[i]) stringByAppendingString:end];
        assert(fyde_widget_decode(0,old,FyLogCalendar) == (0x2000u | (1u << i)));
        assert(fyde_widget_decode(0,old,FyLogAuto) == (i==6 ? 0x5000u : (0x2000u | (1u << i))));
    }
    [many appendString:@"{\"finished\":true,\"count\":12}\n"];
    assert(checkWeatherLog(0, many) == 0x2fff);
    for (NSString *fmt in @[@"Finished widget timeline reload", @"%{public}s - reloaded all timelines"]) {
        NSString *line = [example(@"Weather",fmt) stringByAppendingString:end];
        assert(checkWeatherLog(0,line)==0x2040);
        assert(fyde_widget_decode(0,line,FyLogAuto)==0x5000);
        assert(fyde_widget_decode(0,line,FyLogCalendar)==0x5000);
    }
    assert(checkWeatherLog(0,[row(@"reload widgets requested from %{public}s - not authorized")
                                stringByAppendingString:end])==0x2420);
    assert(checkWeatherLog(0,[row(@"Blocked because of keybag") stringByAppendingString:end])==0x2800);
    assert(checkWeatherLog(0,[example(@"Weather",@"unknown") stringByAppendingString:end])==0x5000);
    puts("PASS Weather 65s live sample, 12 process-scoped stages, legacy auto/Calendar masks");
    logReports = logReads = 0;
    messages = one;
    test(all, 0, nil, 0, 0);
    assert(logReports == 0 && logReads == 0);
    fyde_widget_log(current, FyLogAuto);
    assert(logReports == 1 && logReads == 1 && logMask == 0x2800);
    FyWidgetManualUsed = NO;
    first = all; reads = reports = 0;
    fyde_refresh_calendar(current);
    assert(logReports == 2 && logReads == 2 && logMask == 0x12800);
    NSString *sample = [row(@"Reloading widget timeline in response to: %{public}@")
                        stringByAppendingString:@"{\"finished\":true,\"count\":1}\n"];
    sample = [sample stringByReplacingOccurrencesOfString:@"chronod" withString:@"Calendar"];
    assert(checkWeatherLog(0, sample) == 0x5000);
    assert(fyde_widget_decode(0, sample, FyLogCalendar) == 0x2040);
    assert(fyde_widget_decode(0, sample, FyLogWeather) == 0x5000);
    assert(fyde_widget_decode(0, [sample stringByReplacingOccurrencesOfString:@"Calendar" withString:@"CalendarHelper"], FyLogCalendar) == 0x5000);
    fyde_widget_log(current, FyLogWeather);
    fyde_widget_directories(current, 0, FyLogWeather);
    assert(logReports == 3 && logReads == 3 && logMask == 0xa800);
    streamNoise = YES;
    fyde_widget_log(current, FyLogAuto);
    assert(logReports == 4 && logReads == 4 && logMask == 0x5000);
    streamNoise = NO;
    messages = [row(@"%{public}s reload: failed during preparation.")
                stringByAppendingString:@"{\"finished\":1,\"count\":1}\n"];
    fyde_widget_log(current, FyLogWeather);
    assert(logReports == 5 && logReads == 5 && logMask == 0xa080);
    messages = [row(@"%{public}s reload: failed with bad archive")
                stringByAppendingString:@"{\"finished\":1,\"count\":1}\n"];
    fyde_widget_log(current, FyLogAuto);
    assert(logReports == 6 && logReads == 6 && logMask == 0x2100);
    loseBeforeReply = YES;
    fyde_widget_log(current, FyLogWeather);
    assert(!active && logReports == 6 && logReads == 7);
    fyde_widget_log(current, FyLogAuto);
    test(all, 0, nil, 0, 1);
    assert(logReports == 6 && logReads == 7);
    loseBeforeReply = NO;
    active = YES;
    messages = footer;
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0x9000);
    noHeader = YES;
    fyde_widget_log(current, FyLogAuto);
    assert(logMask == 0x1000);
    noHeader = NO;
    messages = [row(@"Reload %{public}@: No keys to reload") stringByAppendingString:end];
    fyde_widget_log(current, FyLogAuto);
    assert(logMask == 0x2080);
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0xa004);
    messages = [row(@"No hosts to schedule reloads for.") stringByAppendingString:end];
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0xa004);
    fyde_widget_log(current, FyLogAuto);
    assert(logMask == 0x2010);
    messages = [row(@"[WidgetCenter] No matching descriptors found for %{public}s in %{public}s")
                 stringByAppendingString:end];
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0xa004);
    fyde_widget_log(current, FyLogCalendar);
    assert(logMask == 0x12008);
    messages = [row(@"%{public}s Failed to write placeholder archive: %{public}@") stringByAppendingString:end];
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0xa100);
    messages = [row(@"%{public}s Cache miss for live archive; fell back to placeholder") stringByAppendingString:end];
    fyde_widget_log(current, FyLogWeather);
    assert(logMask == 0xa100);
    puts("PASS boot-84 canonical stream banner and missing host/descriptor/live archive");
    puts("PASS bounded live Chrono samples, exact stream header, unchanged Calendar history, logout");
    puts("PASS Chrono template masks, protected data excluded, bounded NDJSON and inactive sessions");
    puts("PASS fixed directory metadata, parent symlink refusal, session loss, Photos query");
    puts("PASS widget probe: manual Calendar once, session guard, shared exclusion, Apple witnesses");
    puts("PASS widget probe: known apps only, selection states, bounded verification, invalid output and logout");
} }
'''
with tempfile.TemporaryDirectory(prefix="fyde-widget-") as temp:
    root = Path(temp)
    test = root / "test.m"
    binary = root / "test"
    test.write_text(source)
    sp.run(["/usr/bin/clang", "-O1", "-Wall", "-Wextra", "-Werror", "-fobjc-arc", "-fblocks",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            "-I", desktop, test, "-framework", "Foundation", "-o", binary], check=True)
    imports = sp.check_output(["/usr/bin/nm", "-u", binary], text=True)
    assert "ubsan" in imports and "asan" in imports
    for symbol in ("_posix_spawn", "_system", "_popen", "_$_NSTask", "_IORegistryEntrySetCFProperty"):
        assert symbol not in imports, symbol
    folders = root / "Library/Containers"
    calendar = folders / "com.apple.iCal.CalendarWidgetExtension/Data"
    (calendar / "SystemData/com.apple.chrono/timelines").mkdir(parents=True)
    (folders / "com.apple.Photos.PhotosReliveWidget/Data").mkdir(parents=True)
    (folders / "com.apple.weather.widget").symlink_to(calendar.parent, target_is_directory=True)
    sp.run([binary, root.resolve()], check=True)
