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
static unsigned dirReports, mask;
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
    (calendar / "SystemData/com.apple.chrono/Timelines").mkdir(parents=True)
    (folders / "com.apple.Photos.PhotosReliveWidget/Data").mkdir(parents=True)
    (folders / "com.apple.weather.widget").symlink_to(calendar.parent, target_is_directory=True)
    sp.run([binary, root.resolve()], check=True)
