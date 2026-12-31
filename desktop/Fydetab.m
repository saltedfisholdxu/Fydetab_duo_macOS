// SPDX-License-Identifier: BSD-2-Clause-Patent
// Aqua-only board controls. No privileged helper, keyboard listener, or automatic shutdown.
#import <AppKit/AppKit.h>
#import <Carbon/Carbon.h>
#import <CoreGraphics/CGSession.h>
#import <IOKit/IOKitLib.h>
#import <SystemConfiguration/SystemConfiguration.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdlib.h>
#include <sys/stat.h>
#import <sys/sysctl.h>
#import <unistd.h>
#import "DesktopPolicy.h"
#import "WifiPanel.h"
#import "LocalConsole.h"
#import "BoardControls.h"

static NSString *const BoardMenuAgentID = @"com.apple.MenuBarAgent";
static NSString *const FallbackMenuAgentID = @"org.fydetabduo.menubar-fallback";
static NSString *const MenuApp = @"/System/Library/CoreServices/MenuBarAgent.app";
static NSString *const SystemMenuPlist = @"/System/Library/LaunchAgents/com.apple.MenuBarAgent.plist";
static NSString *const FallbackMenuPlist = @"/Library/FydetabDuo/org.fydetabduo.menubar-fallback.plist";
static NSString *const SystemStaticWallpaper = @"/System/Library/Wallpapers/.default/DefaultAerial.jpg";
static NSString *const LegacySunrisePath = @"/Applications/Fydetab.app/Contents/Resources/Sunrise.jpg";
static NSString *const TerminalApp = @"/System/Applications/Utilities/Terminal.app";
static NSString *const AlreadyTried = @"InstalledSystemStaticV2";
static NSString *const Previous = @"PreviousSystemImage";
static const OSType Signature = 'FyDu';

static BOOL activeSession(void) {
    uid_t user = (uid_t)-1;
    CFStringRef name = SCDynamicStoreCopyConsoleUser(NULL, &user, NULL);
    if (!name) return NO;
    CFRelease(name);
    if (!user || user != getuid()) return NO;
    // The console UID can arrive before Aqua finishes logging in. Honor an
    // explicit negative answer without requiring optional Quartz fields for
    // access to the power dialog. These flags do not establish lock state.
    CFDictionaryRef session = CGSessionCopyCurrentDictionary();
    if (!session) return YES;
    BOOL ready = CFDictionaryGetValue(session,kCGSessionOnConsoleKey) != kCFBooleanFalse &&
                 CFDictionaryGetValue(session,kCGSessionLoginDoneKey) != kCFBooleanFalse;
    CFRelease(session);
    return ready;
}

static BOOL agentPresent(void) {
    for (NSRunningApplication *app in [NSRunningApplication runningApplicationsWithBundleIdentifier:BoardMenuAgentID])
        if (!app.terminated) return YES;
    return NO;
}

static NSString *systemImage(NSURL *url) {
    if (!url.isFileURL || (url.host.length && ![url.host.lowercaseString isEqual:@"localhost"])) return nil;
    NSString *s = url.URLByStandardizingPath.path;
    // 26C5035r returns either the CoreServices symlink or its target under
    // Wallpapers/.default. Never replace an arbitrary path with a similar name.
    if ([s isEqual:@"/System/Library/CoreServices/DefaultDesktop.heic"] ||
        [s hasPrefix:@"/System/Library/Wallpapers/.default/"] ||
        [s hasPrefix:@"/System/Library/Desktop Pictures/"] ||
        [s hasPrefix:@"/System/Library/Wallpaper/"] ||
        [s hasPrefix:@"/System/Library/PrivateFrameworks/WallpaperKit.framework/"] ||
        [s hasPrefix:@"/Library/Application Support/com.apple.idleassetsd/Customer/"]) return s;
    return nil;
}

static NSURL *fallbackImageURL(void) {
    return [NSBundle.mainBundle URLForResource:@"Sunrise" withExtension:@"jpg"];
}

static NSURL *imageURL(void) {
    NSURL *official = [NSURL fileURLWithPath:SystemStaticWallpaper];
    if ([official checkResourceIsReachableAndReturnError:nil]) return official;
    return fallbackImageURL();
}

// Use the native dialog event only. The request has no path to an immediate power-off.
static NSAppleEventDescriptor *shutdownDialog(void) {
    ProcessSerialNumber system = {0, kSystemProcess};
    NSAppleEventDescriptor *recipient = [NSAppleEventDescriptor descriptorWithDescriptorType:typeProcessSerialNumber
        bytes:&system length:sizeof system];
    return [NSAppleEventDescriptor appleEventWithEventClass:kCoreEventClass eventID:kAEShowShutdownDialog
        targetDescriptor:recipient returnID:kAutoGenerateReturnID transactionID:kAnyTransactionID];
}

// The driver stores up to 16 observations per boot. Only deliver transitions,
// in order. Do not suppress a retry after a failed service lookup or write.
static void sendStatus(uint16_t bits) {
    static uint32_t delivered = UINT32_MAX; // Only accessed on statusQueue().
    if (bits == delivered) return;
    io_service_t s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("FydetabEthernetController"));
    if (!s) return;
    int32_t raw = bits;
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberSInt32Type, &raw);
    if (n) {
        if (IORegistryEntrySetCFProperty(s, CFSTR("FydetabDesktopStatus"), n) == kIOReturnSuccess)
            delivered = bits;
        CFRelease(n);
    }
    IOObjectRelease(s);
}

static dispatch_queue_t statusQueue(void) {
    static dispatch_queue_t queue;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0);
        queue = dispatch_queue_create("org.fydetabduo.desktop.status", attr);
    });
    return queue;
}
static void sendMenuDiag(uint64_t packed) {
    static uint64_t delivered = UINT64_MAX; // Only accessed on statusQueue().
    if (packed == delivered) return;
    io_service_t s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("FydetabEthernetController"));
    if (!s) return;
    int64_t raw = (int64_t)(packed & 0x00ffffffffffffffULL);
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberSInt64Type, &raw);
    if (n) {
        if (IORegistryEntrySetCFProperty(s, CFSTR("FydetabMenuDiag"), n) == kIOReturnSuccess)
            delivered = packed;
        CFRelease(n);
    }
    IOObjectRelease(s);
}
// Only numeric observations leave the user session. Never send launchctl
// output, labels, PIDs, arguments or environment through this property.
static void enqueueDesktopNumber(CFStringRef property, uint32_t trace) {
    dispatch_async(statusQueue(), ^{
        io_service_t service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("FydetabEthernetController"));
        if (!service) return;
        int32_t raw = (int32_t)trace;
        CFNumberRef value = CFNumberCreate(NULL, kCFNumberSInt32Type, &raw);
        if (value) {
            IORegistryEntrySetCFProperty(service, property, value);
            CFRelease(value);
        }
        IOObjectRelease(service);
    });
}
static void enqueueMenuTrace(uint32_t trace) {
    enqueueDesktopNumber(CFSTR("FydetabMenuTrace"), trace);
}
void FydetabConsoleNote(unsigned stage) {
    if (stage < 15) enqueueDesktopNumber(CFSTR("FydetabConsoleStage"), stage);
}
static void enqueueStatus(uint16_t bits) {
    dispatch_async(statusQueue(), ^{ sendStatus(bits); });
}
static void enqueueMenuDiag(uint64_t packed) {
    dispatch_async(statusQueue(), ^{ sendMenuDiag(packed); });
}

// NSWorkspace can wait for a hung wallpaper extension. Isolate it in a child, so
// menu controls and shutdown remain responsive. No paths are passed over argv.
enum { SetOK = 0, Kept = 10, Confirmed = 11, Unavailable = 12, Personal = 13, LocalOnly = 14 };
// Parent and image helper use the same monotonic clock. A timeout cannot
// retract a request already accepted by NSWorkspace, but a helper that starts
// or finishes a slow lookup after the parent's deadline must not start one.
static NSString *const PictureDeadline = @"FYDETAB_PICTURE_DEADLINE";
static const NSTimeInterval ChildTimeout = 12;
static BOOL pictureAllowed(void) {
    if (!activeSession()) return NO;
    NSProcessInfo *process = NSProcessInfo.processInfo;
    NSString *limit = process.environment[PictureDeadline];
    return !limit || process.systemUptime < limit.doubleValue;
}
static const uint64_t MenuDiagEmpty = 0x00ffffffffffffffULL;
static uint8_t clampCode(int rc) {
    return rc < 0 ? 254u : (rc > 253 ? 253u : (uint8_t)rc);
}
static uint64_t packMenuDiagByte(uint64_t word, unsigned shift, int rc) {
    return (word & ~(0xffULL << shift)) | ((uint64_t)clampCode(rc) << shift);
}
// launchctl print includes nested coalition and endpoint dictionaries.
// Count only job fields. A managed PID can still be xpcproxy before exec.
static uint32_t menuJobFlags(NSString *output) {
    uint32_t flags = 0;
    for (NSString *raw in [output componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        if ([raw hasPrefix:@"\t\t"]) continue;
        NSString *line = [raw stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if ([line isEqual:@"state = running"]) flags |= 1;
        else if ([line hasPrefix:@"pid = "] && [line substringFromIndex:6].integerValue > 0) flags |= 2;
        else if ([line hasPrefix:@"execs = "] && [line substringFromIndex:8].integerValue > 0) flags |= 4;
        else if ([line hasPrefix:@"runs = "] && [line substringFromIndex:7].integerValue > 0) flags |= 8;
    }
    return flags;
}
// Boot 70 only recorded runs>0. Keep finer states local to this OS build,
// using them for diagnostics only. Never forward arbitrary launchctl text.
static uint32_t menuJobDetail(NSString *output) {
    NSArray *states = @[@"", @"not running", @"spawn scheduled", @"spawning",
                        @"running", @"SIGTERMed", @"SIGKILLed", @"languishing", @"exited"];
    uint32_t detail = 0;
    for (NSString *raw in [output componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        if ([raw hasPrefix:@"\t\t"]) continue;
        NSString *s = [raw stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if ([s hasPrefix:@"state = "]) {
            NSUInteger state = [states indexOfObject:[s substringFromIndex:8]];
            if (state != NSNotFound) detail |= (uint32_t)state << 12;
        } else if ([s isEqual:@"last exit code = (never exited)"]) detail |= 1u<<16;
        else if ([s isEqual:@"last exit code = (abandoned)"]) detail |= 2u<<16;
        else if ([s isEqual:@"last exit code = (failed reap)"]) detail |= 3u<<16;
        else if ([s isEqual:@"last exit code = (extension watchdogged)"]) detail |= 4u<<16;
        else if ([s hasPrefix:@"last exit code = "] && ![s hasPrefix:@"last exit code = ("]) detail |= 5u<<16;
        else if ([s hasPrefix:@"last terminating signal = "]) detail |= 6u<<16;
        else if ([s hasPrefix:@"pended spawn = "] || [s hasPrefix:@"pended nondemand spawn = "]) detail |= 1u<<20;
        else if ([s isEqual:@"started suspended = 1"]) detail |= 1u<<21;
        else if ([s isEqual:@"proxy started suspended = 1"]) detail |= 1u<<22;
        else if ([s hasPrefix:@"successive crashes = "] && [s substringFromIndex:21].integerValue > 0) detail |= 1u<<23;
    }
    return detail;
}
static BOOL parseMenuDiagExitCode(NSString *output, int *outCode) {
    if (!output.length) return NO;
    BOOL foundAny = NO;
    int best = 0;
    for (NSString *rawLine in [output componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        if ([rawLine hasPrefix:@"\t\t"]) continue;
        NSString *line = [rawLine stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if ([line hasPrefix:@"last exit code = "]) {
            const char *s = [line substringFromIndex:17].UTF8String;
            if (!s || !*s) continue;
            char *end = NULL;
            long val = strtol(s, &end, 10);
            if (end == s) continue;
            int code = val < 0 ? -1 : (val > 253 ? 253 : (int)val);
            if (code != 0) {
                if (outCode) *outCode = code;
                return YES;
            }
            foundAny = YES;
            best = 0;
        } else if ([line hasPrefix:@"last terminating signal = "]) {
            NSString *rest = [line substringFromIndex:26];
            NSRange colon = [rest rangeOfString:@":" options:NSBackwardsSearch];
            NSString *numStr = colon.location != NSNotFound ? [rest substringFromIndex:colon.location + 1] : rest;
            const char *s = [numStr stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet].UTF8String;
            if (!s || !*s) continue;
            char *end = NULL;
            long sig = strtol(s, &end, 10);
            if (end != s && sig > 0 && sig < 64) {
                if (outCode) *outCode = 128 + (int)sig;
                return YES;
            }
        }
    }
    if (foundAny && outCode) *outCode = best;
    return foundAny;
}
static NSString *summarizeLaunchctlPrint(NSString *label, int rc, NSString *output) {
    NSMutableString *buf = [NSMutableString stringWithFormat:@"[%@] rc=%d\n", label, rc];
    if (!output.length) return buf;
    static NSArray<NSString *> *prefixes;
    if (!prefixes) {
        prefixes = @[@"state =", @"runs =", @"pid =", @"forks =", @"execs =",
                     @"initialized =", @"immediate reason =", @"last exit code =",
                     @"last terminating signal =", @"last exit reason =", @"spawn"];
    }
    NSUInteger kept = 0;
    for (NSString *rawLine in [output componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        NSString *line = [rawLine stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if (!line.length) continue;
        for (NSString *p in prefixes) {
            if ([line hasPrefix:p]) {
                [buf appendFormat:@"  %@\n", line];
                ++kept;
                break;
            }
        }
        if (kept >= 16) break;
    }
    if (!kept) {
        NSString *first = [[output componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet].firstObject
                           stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        if (first.length) [buf appendFormat:@"  %@\n", first.length > 160 ? [first substringToIndex:160] : first];
    }
    return buf;
}
static int wallpaper(BOOL automatic, BOOL restore) {
    if (!pictureAllowed()) return Kept;
    NSArray<NSScreen *> *screens = NSScreen.screens;
    NSScreen *screen = screens.firstObject;
    NSURL *ours = imageURL();
    if (!screen || !ours) return Unavailable;
    NSWorkspace *workspace = NSWorkspace.sharedWorkspace;
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    NSURL *old = [workspace desktopImageURLForScreen:screen];
    NSString *oldPath = old.isFileURL ? old.URLByStandardizingPath.path : nil;
    BOOL matches = oldPath != nil && [oldPath isEqual:ours.URLByStandardizingPath.path];
    NSString *prior = [defaults stringForKey:Previous];
    NSURL *previous = prior.length ? [NSURL fileURLWithPath:prior] : nil;
    NSString *system = systemImage(old);
    BOOL legacyBoard = oldPath != nil && [oldPath isEqual:LegacySunrisePath];
    BOOL original = !old || system != nil || legacyBoard;
    FyBackdropAction action = fyde_backdrop(automatic, [defaults boolForKey:AlreadyTried], matches,
                                            original, restore, systemImage(previous) != nil);
    // A matching URL may still have a portrait login snapshot from a prior
    // boot. Ask WallpaperAgent once for the same system picture on the wide
    // panel. NSWorkspace cannot confirm what loginwindow will display.
    static NSString *const WidePicture = @"DefaultAerialFit2560x1600V1";
    BOOL wide = !restore && screens.count == 1 && [ours.path isEqual:SystemStaticWallpaper] &&
        NSWidth(screen.frame) * screen.backingScaleFactor == 2560 &&
        NSHeight(screen.frame) * screen.backingScaleFactor == 1600;
    BOOL refresh = wide && automatic && matches && [system isEqual:SystemStaticWallpaper] &&
        [defaults boolForKey:AlreadyTried] && ![defaults boolForKey:WidePicture];
    if (action == FyKeep && !refresh) {
        if (restore) return Unavailable;
        return matches ? Confirmed : original ? Kept : Personal;
    }
    // An unknown current picture may be personal. Keep automatic recovery
    // reversible without writing the desktop preference or a restore path.
    if (!pictureAllowed()) return Kept;
    if (automatic && !old) return LocalOnly;
    NSURL *target = action == FyRestore ? previous : ours;
    if (![target checkResourceIsReachableAndReturnError:nil]) return Unavailable;
    if (!pictureAllowed()) return Kept;
    if (refresh) {
        NSURL *latest = [workspace desktopImageURLForScreen:screen];
        if (![systemImage(latest) isEqual:SystemStaticWallpaper]) return Personal;
        if (!pictureAllowed()) return Kept;
    }
    NSDictionary *options = wide ? @{NSWorkspaceDesktopImageScalingKey:@(NSImageScaleProportionallyUpOrDown),
                                    NSWorkspaceDesktopImageAllowClippingKey:@NO} : @{};
    if (![workspace setDesktopImageURL:target forScreen:screen options:options error:nil])
        return refresh ? Kept : Unavailable;
    if (system.length && action == FyInstall) [defaults setObject:system forKey:Previous];
    NSURL *readback = [workspace desktopImageURLForScreen:screen];
    BOOL observed = readback.isFileURL &&
        [readback.URLByStandardizingPath.path isEqual:target.URLByStandardizingPath.path];
    if (wide && observed && [systemImage(readback) isEqual:SystemStaticWallpaper])
        [defaults setBool:YES forKey:WidePicture];
    else if (refresh) return Personal; // Don't obscure a competing change with our local layer.
    // An accepted but unobserved automatic change may be retried next boot.
    // Never undo the user's explicit restore on a later login.
    if (observed || restore) [defaults setBool:YES forKey:AlreadyTried];
    return observed ? Confirmed : SetOK;
}

static void after(NSTimeInterval delay, dispatch_block_t block) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(delay*NSEC_PER_SEC)),dispatch_get_main_queue(),block);
}
static void alert(NSString *title, NSString *details) {
    NSAlert *message = [NSAlert new];
    message.messageText = title;
    message.informativeText = details;
    [NSApp activateIgnoringOtherApps:YES];
    [message runModal];
}
static void saveMenuDiagFile(NSString *summary) {
    if (!summary.length) return;
    NSData *data = [summary dataUsingEncoding:NSUTF8StringEncoding];
    if (!data.length) return;
    dispatch_async(statusQueue(), ^{
        static const char path[] = "/tmp/fydetab-menu-diag.txt";
        int fd = open(path, O_WRONLY | O_CREAT | O_NOFOLLOW, 0644);
        if (fd < 0) return;
        struct stat st = {};
        if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_uid == getuid() && ftruncate(fd, 0) == 0) {
            const uint8_t *p = data.bytes;
            size_t rem = data.length > 8192 ? 8192 : data.length;
            while (rem > 0) {
                ssize_t n = write(fd, p, rem);
                if (n <= 0) {
                    if (n < 0 && errno == EINTR) continue;
                    break;
                }
                p += (size_t)n;
                rem -= (size_t)n;
            }
        }
        close(fd);
    });
}

// All launch paths and arguments are fixed by this program. Wait asynchronously
// for only our own helper, never signal the actual system agent.
static void runChild(NSString *path, NSArray<NSString *> *args, void (^done)(int)) {
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:path];
    task.arguments = args;
    if ([path isEqual:NSBundle.mainBundle.executablePath]) {
        NSProcessInfo *process = NSProcessInfo.processInfo;
        NSMutableDictionary *environment = [process.environment mutableCopy];
        environment[PictureDeadline] = @(process.systemUptime + ChildTimeout).stringValue;
        task.environment = environment;
    }
    task.standardInput = NSFileHandle.fileHandleWithNullDevice;
    task.standardOutput = NSFileHandle.fileHandleWithNullDevice;
    task.standardError = NSFileHandle.fileHandleWithNullDevice;
    __block BOOL delivered = NO;
    task.terminationHandler = ^(NSTask *finished) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (delivered) return;
            delivered = YES;
            done(finished.terminationReason == NSTaskTerminationReasonExit ? finished.terminationStatus : -1);
        });
    };
    if (![task launchAndReturnError:nil]) {
        delivered = YES;
        done(-1);
        return;
    }
    after(ChildTimeout, ^{
        if (delivered) return;
        delivered = YES;
        if (task.running) [task terminate];
        done(-1);
    });
}
static void runChildOutput(NSString *path, NSArray<NSString *> *args, void (^done)(int, NSString *)) {
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:path];
    task.arguments = args;
    NSPipe *pipe = [NSPipe pipe];
    task.standardInput = NSFileHandle.fileHandleWithNullDevice;
    task.standardOutput = pipe;
    task.standardError = pipe;
    __block BOOL delivered = NO, taskDone = NO, readDone = NO;
    __block int exitCode = -1;
    __block NSString *captured = @"";
    void (^maybeFinish)(void) = ^{
        if (delivered || !taskDone || !readDone) return;
        delivered = YES;
        done(exitCode, captured);
    };
    task.terminationHandler = ^(NSTask *finished) {
        int rc = finished.terminationReason == NSTaskTerminationReasonExit ? finished.terminationStatus : -1;
        dispatch_async(dispatch_get_main_queue(), ^{
            taskDone = YES;
            exitCode = rc;
            maybeFinish();
        });
    };
    if (![task launchAndReturnError:nil]) {
        delivered = YES;
        done(-1, @"");
        return;
    }
    NSFileHandle *reader = pipe.fileHandleForReading;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        // Bound allocation while reading, including output from the unified
        // log. A full buffer is a truncated result, never a partial success.
        NSMutableData *data = [NSMutableData data];
        while (data.length < 65536) {
            NSData *chunk = [reader readDataOfLength:MIN(8192u, 65536u - data.length)];
            if (!chunk.length) break;
            [data appendData:chunk];
        }
        [reader closeFile];
        NSString *text = @"";
        if (data.length) {
            text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding]
                   ?: [[NSString alloc] initWithData:data encoding:NSISOLatin1StringEncoding]
                   ?: @"";
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            readDone = YES;
            captured = text;
            maybeFinish();
        });
    });
    // Give the two fixed live widget samples ten seconds for the footer.
    BOOL stream = [path isEqual:@"/usr/bin/log"] && [args.firstObject isEqual:@"stream"];
    BOOL extended = stream && args.count > 2 && [args[1] isEqual:@"--timeout"] && [args[2] isEqual:@"65"];
    after(stream ? (extended ? 75 : 35) : ChildTimeout, ^{
        if (delivered) return;
        delivered = YES;
        if (task.running) [task terminate];
        // Preserve existing launchctl/pluginkit error semantics.
        done([path isEqual:@"/usr/bin/log"] ? -2 : -1, @"");
    });
}

@interface FydetabDesktop : NSObject <NSApplicationDelegate>
- (void)showTools:(id)sender;
- (void)power:(id)sender;
@end

#import "WidgetRegistration.h"

static OSStatus hotkey(EventHandlerCallRef handler, EventRef event, void *context) {
    (void)handler;
    EventHotKeyID key = {0};
    if (GetEventParameter(event,kEventParamDirectObject,typeEventHotKeyID,NULL,
                          sizeof key,NULL,&key) != noErr || key.signature != Signature)
        return eventNotHandledErr;
    FydetabDesktop *app = (__bridge FydetabDesktop *)context;
    if (key.id == 1) [app showTools:nil];
    else if (key.id == 2) [app power:nil];
    else return eventNotHandledErr;
    return noErr;
}

@implementation FydetabDesktop {
    NSPanel *_panel;
    NSMenu *_menu;
    NSObject *_boardControls;
    NSStatusItem *_status;
    NSWindow *_desktop;
    NSMenuItem *_menuInfo, *_imageInfo, *_calendarItem, *_weatherItem;
    EventHotKeyRef _keys[2];
    EventHandlerRef _handler;
    BOOL _repairing, _deferredMenu, _fallbackLoaded, _retryPending, _probingDiag, _nativeLoadTried;
    BOOL _painting, _requesting;
    BOOL _statusReady, _automaticLayer;
    BOOL _placed, _pictureStarted, _layerOverride, _refreshPending, _ending;
    NSTimeInterval _started;
    unsigned _attempts, _retryGen;
    BOOL _openingTerminal, _weatherRequested;
    BOOL _observedLogin, _observedWeather;
    NSRunningApplication *_weatherForActivation;
    uint32_t _lastAspect, _aspectReports;
    uint16_t _bits;
    uint64_t _menuDiag;
    uint32_t _userJob, _lastMenuDetail;
    BOOL _userJobChecked;
    NSTimeInterval _powerLast;
}

- (void)report {
    if (_ending) return;
    NSScreen *s = NSScreen.screens.firstObject;
    _bits = fyde_observe(_bits,agentPresent(),s && NSMaxY(s.frame)-NSMaxY(s.visibleFrame) >= 15.);
    _menuInfo.title = (_bits & FyMenuProcess) ? @"菜单栏进程已启动" : @"未检测到菜单栏进程";
    // Recheck after delayed LaunchServices completion and on later reports.
    // Leave the independent panel available whether or not this item appears.
    if (_statusReady && !_status && (_bits & FyMenuProcess) && (_bits & FyTopInset) && activeSession()) {
        _status = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
        _status.button.title = @"Fydetab";
        _status.menu = _menu;
    }
    enqueueStatus(_bits);
}

- (void)probeMenuDiag {
    if (_ending || _probingDiag || !activeSession() || agentPresent()) return;
    _probingDiag = YES;
    unsigned gen = _retryGen;
    NSString *domain = [NSString stringWithFormat:@"gui/%u", getuid()];
    NSString *sysLabel = [NSString stringWithFormat:@"%@/%@", domain, BoardMenuAgentID];
    NSString *fbLabel = [NSString stringWithFormat:@"%@/%@", domain, FallbackMenuAgentID];
    runChildOutput(@"/bin/launchctl", @[@"print", sysLabel], ^(int rc1, NSString *out1) {
        if (self->_ending || gen != self->_retryGen || !activeSession()) { self->_probingDiag = NO; return; }
        runChildOutput(@"/bin/launchctl", @[@"print", fbLabel], ^(int rc2, NSString *out2) {
            self->_probingDiag = NO;
            if (self->_ending || gen != self->_retryGen || !activeSession()) return;
            // print rc: system, fallback. Two 4-bit job observations follow,
            // then attempt, observed app, accepted fallback, native load tried.
            uint32_t trace = (uint32_t)clampCode(rc1) | ((uint32_t)clampCode(rc2) << 8) |
                ((rc1 ? 0u : menuJobFlags(out1)) << 16) | ((rc2 ? 0u : menuJobFlags(out2)) << 20) |
                ((self->_attempts & 15u) << 24) | (agentPresent() ? 1u<<28 : 0u) |
                (self->_fallbackLoaded ? 1u<<29 : 0u) | (self->_nativeLoadTried ? 1u<<30 : 0u);
            enqueueMenuTrace(trace);
            if (self->_fallbackLoaded || self->_userJobChecked) {
                uint32_t detail = 0x70000000u | (self->_userJobChecked ? self->_userJob : 255u) |
                                  (rc2 ? 0u : menuJobDetail(out2));
                if (detail != self->_lastMenuDetail) {
                    self->_lastMenuDetail = detail;
                    enqueueMenuTrace(detail);
                }
            }
            NSString *summary = [NSString stringWithFormat:@"%@%@",
                summarizeLaunchctlPrint(sysLabel, rc1, out1),
                summarizeLaunchctlPrint(fbLabel, rc2, out2)];
            saveMenuDiagFile(summary);
            int c1 = 0, c2 = 0, code = 0;
            BOOL h1 = parseMenuDiagExitCode(out1, &c1);
            BOOL h2 = parseMenuDiagExitCode(out2, &c2);
            BOOL hasCode = NO;
            if (h2 && c2 != 0) { hasCode = YES; code = c2; }
            else if (h1 && c1 != 0) { hasCode = YES; code = c1; }
            else if (h2) { hasCode = YES; code = c2; }
            else if (h1) { hasCode = YES; code = c1; }
            if (hasCode) {
                self->_menuDiag = packMenuDiagByte(self->_menuDiag, 48, code);
                enqueueMenuDiag(self->_menuDiag);
            }
        });
    });
}
- (void)afterRepairAttempt {
    if (_ending || agentPresent()) return;
    unsigned gen = ++_retryGen;
    after(1, ^{
        if (self->_ending || self->_retryGen != gen || self->_repairing || !activeSession()) return;
        [self report];
        if (!agentPresent()) [self probeMenuDiag];
    });
    if (_attempts >= FyMenuMaxAttempts) return;
    NSTimeInterval wait = _attempts == 1 ? 4.0 : 8.0;
    after(wait, ^{
        if (self->_ending || self->_retryGen != gen) return;
        if (agentPresent()) { [self report]; return; }
        if (!activeSession() || !NSScreen.screens.firstObject) {
            self->_retryPending = YES;
            return;
        }
        [self repair];
    });
}
// Recheck the active session before dispatching the next launchctl request.
- (BOOL)menuAttemptActive {
    if (_ending) return NO;
    if (activeSession() && NSScreen.screens.firstObject && !agentPresent()) return YES;
    _repairing = NO;
    _retryPending = !agentPresent();
    [self report];
    return NO;
}
- (void)completeMenuAttempt {
    _repairing = NO;
    enqueueMenuDiag(_menuDiag);
    [self afterRepairAttempt];
    [self report];
}
- (void)kickstartFallback:(NSString *)domain canRegister:(BOOL)canRegister {
    if (![self menuAttemptActive]) return;
    NSString *label = [NSString stringWithFormat:@"%@/%@", domain, FallbackMenuAgentID];
    runChild(@"/bin/launchctl", @[@"kickstart", label], ^(int rc) {
        if (self->_ending) return;
        self->_menuDiag = packMenuDiagByte(self->_menuDiag, 40, rc);
        if (rc == 113) {
            self->_fallbackLoaded = NO;
            if (canRegister) { [self registerFallback:domain]; return; }
        }
        if (!rc) self->_bits |= FyOpenMenu;
        [self completeMenuAttempt];
    });
}
- (void)registerFallback:(NSString *)domain {
    if (![self menuAttemptActive]) return;
    runChild(@"/bin/launchctl", @[@"bootstrap", domain, FallbackMenuPlist], ^(int rc) {
        if (self->_ending) return;
        self->_menuDiag = packMenuDiagByte(self->_menuDiag, 24, rc);
        if (rc == 0 || rc == 5) {
            self->_fallbackLoaded = YES;
            if (agentPresent()) { [self completeMenuAttempt]; return; }
            [self kickstartFallback:domain canRegister:NO];
        } else [self completeMenuAttempt];
    });
}
// 26C5035r: GUI and user domains have distinct jobs but share registered
// Mach names. Query the user domain only; never launch an App there.
- (void)checkNativeBeforeFallback:(NSString *)domain {
    if (![self menuAttemptActive]) return;
    NSString *label = [NSString stringWithFormat:@"%@/%@", domain, BoardMenuAgentID];
    runChildOutput(@"/bin/launchctl", @[@"print", label], ^(int rc, NSString *output) {
        if (![self menuAttemptActive]) return;
        // A job can own the endpoint while xpcproxy is starting. A read
        // failure also cannot establish absence. Require definitive 113s.
        (void)output;
        if (rc != 113) {
            [self completeMenuAttempt];
            return;
        }
        NSString *user = [NSString stringWithFormat:@"user/%u/%@", getuid(), BoardMenuAgentID];
        runChildOutput(@"/bin/launchctl", @[@"print", user], ^(int rc2, NSString *out2) {
            if (![self menuAttemptActive]) return;
            self->_userJobChecked = YES;
            self->_userJob = clampCode(rc2) | ((rc2 ? 0u : menuJobFlags(out2)) << 8);
            if (rc2 != 113) {
                [self completeMenuAttempt];
                return;
            }
            // Neither domain has the job. After three native 113s boot 70
            // waited on LaunchServices for the same missing label.
            if (self->_fallbackLoaded) [self kickstartFallback:domain canRegister:YES];
            else [self registerFallback:domain];
        });
    });
}
// A successful kickstart does not imply a usable app. During native startup
// the service may hold its Mach name before LaunchServices sees the app.
- (void)confirmNativeMenu:(NSString *)label {
    if (_ending) return;
    if (!activeSession() || !NSScreen.screens.firstObject || agentPresent()) {
        [self finishRepair];
        return;
    }
    runChildOutput(@"/bin/launchctl", @[@"print", label], ^(int rc, NSString *output) {
        if (self->_ending) return;
        if (!rc && (menuJobFlags(output) & 3u)) {
            self->_repairing = NO;
            [self afterRepairAttempt];
            [self report];
            return;
        }
        [self finishRepair];
    });
}
// The 26C5035r MenuBarAgent.app declares LSLaunchDLabel=com.apple.MenuBarAgent.
// On boot-68 its GUI job was still absent (113) after enable + bootstrap
// both returned zero. Ask Aqua to load Apple's own feature-conditional job
// once, without changing the persisted Disabled setting. The target launchctl(1)
// explicitly documents that load returns zero even when the load failed.
- (void)loadNativeMenu:(NSString *)label {
    if (_ending || !activeSession() || !NSScreen.screens.firstObject || agentPresent()) {
        _repairing = NO;
        _retryPending = !agentPresent();
        [self report];
        return;
    }
    _nativeLoadTried = YES;
    runChild(@"/bin/launchctl", @[@"load", @"-F", @"-S", @"Aqua", SystemMenuPlist], ^(int ignored) {
        (void)ignored;
        if (self->_ending) return;
        if (!activeSession() || !NSScreen.screens.firstObject || agentPresent()) {
            self->_repairing = NO;
            self->_retryPending = !agentPresent();
            [self report];
            return;
        }
        runChild(@"/bin/launchctl", @[@"kickstart", label], ^(int rc) {
            if (self->_ending) return;
            if (!rc) self->_bits |= FyKickOK;
            [self report];
            // Preserve k2 as the result of the original bootstrap. Never wait
            // for an absent service or replace an agent which is still starting.
            if (rc == 113)
                [self checkNativeBeforeFallback:[NSString stringWithFormat:@"gui/%u", getuid()]];
            else after(1, ^{ [self confirmNativeMenu:label]; });
        });
    });
}
- (void)repair {
    if (_ending) return;
    if (!fyde_repair_menu(activeSession(),agentPresent(),_repairing,_attempts)) {
        [self report];
        return;
    }
    _deferredMenu = NO;
    _retryPending = NO;
    ++_retryGen;
    ++_attempts;
    _repairing = YES;
    _menuDiag = MenuDiagEmpty;
    _bits |= FyKickStarted;
    NSString *domain = [NSString stringWithFormat:@"gui/%u", getuid()];
    if (_fallbackLoaded) {
        [self checkNativeBeforeFallback:domain];
        return;
    }
    NSString *label = [NSString stringWithFormat:@"%@/%@", domain, BoardMenuAgentID];
    runChild(@"/bin/launchctl",@[@"kickstart", label],^(int code) {
        if (self->_ending) return;
        self->_menuDiag = packMenuDiagByte(self->_menuDiag, 0, code);
        if (!code) {
            self->_bits |= FyKickOK;
            enqueueMenuDiag(self->_menuDiag);
            [self report];
            after(self->_nativeLoadTried ? 1 : 5, ^{ [self confirmNativeMenu:label]; });
            return;
        }
        if (![self menuAttemptActive]) return;
        // System service may be disabled or not bootstrapped into gui/<uid> on Aqua login.
        runChild(@"/bin/launchctl",@[@"enable", label],^(int enCode) {
            if (![self menuAttemptActive]) return;
            self->_menuDiag = packMenuDiagByte(self->_menuDiag, 8, enCode);
            runChild(@"/bin/launchctl",@[@"bootstrap", domain, SystemMenuPlist],^(int bsCode) {
                if (![self menuAttemptActive]) return;
                self->_menuDiag = packMenuDiagByte(self->_menuDiag, 16, bsCode);
                runChild(@"/bin/launchctl",@[@"kickstart", label],^(int k2Code) {
                    if (self->_ending) return;
                    self->_menuDiag = packMenuDiagByte(self->_menuDiag, 32, k2Code);
                    if (!k2Code) self->_bits |= FyKickOK;
                    enqueueMenuDiag(self->_menuDiag);
                    [self report];
                    if (code == 113 && !enCode && !bsCode && k2Code == 113) {
                        if (self->_nativeLoadTried) [self checkNativeBeforeFallback:domain];
                        else [self loadNativeMenu:label];
                    } else if (!k2Code || self->_nativeLoadTried)
                        after(self->_nativeLoadTried ? 1 : 5, ^{ [self confirmNativeMenu:label]; });
                    else after(5, ^{ [self finishRepair]; });
                });
            });
        });
    });
}
- (void)finishRepair {
    if (_ending) return;
    _deferredMenu = !activeSession() || !NSScreen.screens.firstObject;
    if (_deferredMenu || agentPresent()) {
        _repairing = NO;
        [self report];
        return;
    }
    _repairing = YES;
    // On a feature-gated system the job may not be registered in Aqua.
    // Let LaunchServices decide whether the installed Apple app can run; if
    // that fails too, bootstrap our Aqua fallback plist for Apple's signed binary.
    NSWorkspaceOpenConfiguration *cfg = [NSWorkspaceOpenConfiguration configuration];
    cfg.activates = NO;
    cfg.createsNewApplicationInstance = NO;
    cfg.promptsUserIfNeeded = NO;
    // Keep repair serialized until LaunchServices (and optional fallback bootstrap)
    // replies. A stale reply may refresh observations but must not unlock a newer try.
    __block BOOL finished = NO;
    [NSWorkspace.sharedWorkspace openApplicationAtURL:[NSURL fileURLWithPath:MenuApp] configuration:cfg
        completionHandler:^(NSRunningApplication *app, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                if (finished) {
                    [self report];
                    return;
                }
                if (app && !error) {
                    finished = YES;
                    self->_repairing = NO;
                    self->_bits |= FyOpenMenu;
                    [self report];
                    return;
                }
                if (self->_ending || !activeSession() || agentPresent()) {
                    finished = YES;
                    self->_repairing = NO;
                    [self report];
                    return;
                }
                finished = YES;
                [self checkNativeBeforeFallback:[NSString stringWithFormat:@"gui/%u", getuid()]];
            });
        }];
    after(12, ^{
        if (finished) return;
        finished = YES;
        self->_repairing = NO;
        [self afterRepairAttempt];
        [self report];
    });
}
- (void)repairAgain:(id)sender {
    (void)sender;
    if (_ending || _repairing || !activeSession()) return;
    if (agentPresent()) {
        [self report];
        alert(@"菜单栏进程已在运行", @"若顶部仍为空白，可以先使用 Fydetab 面板。此操作会保留正在运行的进程。");
        return;
    }
    _attempts = FyMenuMaxAttempts - 1;
    [self repair];
}
- (void)power:(id)sender {
    (void)sender;
    if (_ending || !NSScreen.screens.firstObject) return;
    if (_requesting || !activeSession()) return;
    NSTimeInterval t = NSProcessInfo.processInfo.systemUptime;
    if (t - _powerLast < 2.) return;
    _powerLast = t;
    _requesting = YES;
    _bits |= FyPowerRequested;
    [self report];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        NSAppleEventDescriptor *evt = shutdownDialog();
        OSStatus rc = evt && activeSession() ? AESendMessage(evt.aeDesc,NULL,kAENoReply|kAECanInteract,180) : paramErr;
        dispatch_async(dispatch_get_main_queue(), ^{
            self->_requesting = NO;
            if (self->_ending || !activeSession()) return;
            if (!rc) self->_bits |= FyPowerSent;
            else alert(@"无法打开系统关机对话框", [NSString stringWithFormat:@"系统返回错误 %d。请保存文稿，并尝试从登录界面关机。",(int)rc]);
            [self report];
        });
    });
}

- (void)toggleBackdrop:(id)sender {
    (void)sender;
    if (_ending || !activeSession()) return;
    _pictureStarted = YES;
    if (_painting) _layerOverride = YES;
    _automaticLayer = NO;
    if (_desktop) {
        [_desktop orderOut:nil];
        _desktop = nil;
        _bits &= ~FyWallpaperFallback;
    } else {
        NSScreen *s = NSScreen.screens.firstObject;
        NSImage *image = [[NSImage alloc] initWithContentsOfURL:imageURL()];
        if (!image || !s) return;
        _desktop = [[NSWindow alloc] initWithContentRect:s.frame styleMask:NSWindowStyleMaskBorderless
            backing:NSBackingStoreBuffered defer:YES];
        _desktop.level = CGWindowLevelForKey(kCGDesktopWindowLevelKey)+1;
        _desktop.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces |
            NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorIgnoresCycle;
        _desktop.ignoresMouseEvents = YES;
        _desktop.hasShadow = NO;
        _desktop.releasedWhenClosed = NO;
        _desktop.excludedFromWindowsMenu = YES;
        NSView *container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, NSWidth(s.frame), NSHeight(s.frame))];
        NSImageView *view = [NSImageView imageViewWithImage:image];
        view.imageScaling = NSImageScaleProportionallyUpOrDown;
        view.frame = container.bounds;
        NSSize imgSz = image.size;
        if (imgSz.width > 0 && imgSz.height > 0) {
            CGFloat scale = MAX(NSWidth(s.frame) / imgSz.width, NSHeight(s.frame) / imgSz.height);
            CGFloat w = imgSz.width * scale, h = imgSz.height * scale;
            view.frame = NSMakeRect((NSWidth(s.frame) - w) * 0.5, (NSHeight(s.frame) - h) * 0.5, w, h);
        }
        [container addSubview:view];
        _desktop.contentView = container;
        [_desktop orderFrontRegardless];
        _bits |= FyWallpaperFallback;
    }
    [self report];
}
- (void)showBackgroundLayer:(BOOL)automatic {
    if (!_desktop) {
        [self toggleBackdrop:nil];
        _automaticLayer = automatic && _desktop != nil;
    } else if (!automatic) {
        _automaticLayer = NO;
    }
}
- (void)paint:(NSString *)operation {
    if (_ending || _painting || !activeSession()) return;
    _pictureStarted = YES;
    _layerOverride = NO;
    _painting = YES;
    _imageInfo.title = @"正在设置背景…";
    runChild(NSBundle.mainBundle.executablePath,@[operation],^(int rc) {
        self->_painting = NO;
        if (self->_ending) return;
        BOOL restore = [operation isEqual:@"--restore"];
        BOOL automatic = [operation isEqual:@"--first-picture"];
        self->_bits &= ~(FyWallpaperSet|FyWallpaperMatch|FyWallpaperKept);
        // The console user can change while the child or workspace is busy.
        if (!activeSession()) {
            if (rc == Kept || rc == Personal) self->_bits |= FyWallpaperKept;
            self->_imageInfo.title = @"当前会话已切换，背景结果未确认";
            [self report];
            return;
        }
        // Preserve a layer toggled by the user while the helper was busy.
        if (self->_layerOverride) {
            self->_imageInfo.title = self->_desktop ? @"正在使用本地背景层" : @"本地背景层已关闭";
            [self report];
            return;
        }
        if (rc == Confirmed || rc == SetOK) {
            self->_bits |= FyWallpaperSet;
            if (rc == Confirmed) self->_bits |= FyWallpaperMatch;
            if (rc == Confirmed || (restore && rc == SetOK)) {
                if (self->_desktop) [self toggleBackdrop:nil];
                self->_imageInfo.title = restore ?
                    (rc == Confirmed ? @"已恢复原系统背景" : @"已请求恢复系统背景") : @"已设置静态背景";
            } else {
                // The extension accepted the request but still reports the old
                // image. Keep a reversible background below Finder's icons.
                [self showBackgroundLayer:automatic];
                self->_imageInfo.title = self->_desktop ? @"使用本地背景层，等待系统更新" : @"已请求静态背景";
            }
        } else if (rc == Kept || rc == Personal) {
            if (rc == Personal && self->_automaticLayer && self->_desktop) [self toggleBackdrop:nil];
            self->_bits |= FyWallpaperKept;
            self->_imageInfo.title = @"已保留现有背景";
        } else if (restore) {
            self->_imageInfo.title = @"没有可恢复的系统图片";
            alert(@"无法恢复原图", @"可以在“系统设置”中重新选择壁纸。");
        } else {
            // A timeout is not proof the desktop was empty. Leave a custom picture
            // alone. The local layer is reversible and lives below desktop icons.
            if (!automatic || rc == Unavailable || rc == LocalOnly) [self showBackgroundLayer:automatic];
            self->_imageInfo.title = self->_desktop ? @"正在使用本地背景层" : @"系统壁纸暂未响应";
        }
        [self report];
    });
}
- (void)picture:(id)sender { (void)sender; [self paint:@"--picture"]; }
- (void)restore:(id)sender { (void)sender; [self paint:@"--restore"]; }
- (void)wifi:(id)sender {
    (void)sender;
    if (!activeSession()) return;
    [NSApp activate]; FydetabShowWifi();
}
- (void)bluetooth:(id)sender {
    (void)sender;
    if (![NSFileManager.defaultManager fileExistsAtPath:@"/dev/cu.BLTH"]) {
        alert(@"蓝牙控制器尚未就绪", @"串口还没有收到完整的控制器应答。可以稍后再试。");
        return;
    }
    [NSWorkspace.sharedWorkspace openURL:[NSURL URLWithString:@"x-apple.systempreferences:com.apple.BluetoothSettings"]];
}
- (void)settings:(id)sender {
    (void)sender;
    [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:@"/System/Applications/System Settings.app"]];
}
- (void)finder:(id)sender {
    (void)sender;
    [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:NSHomeDirectory() isDirectory:YES]];
}
- (void)terminal:(id)sender {
    (void)sender;
    if (_ending || !activeSession() || !NSScreen.screens.firstObject) return;
    if (_openingTerminal) return;
    _openingTerminal = YES;
    _bits |= FyTerminalRequested;
    [self report];
    NSWorkspaceOpenConfiguration *cfg = [NSWorkspaceOpenConfiguration configuration];
    // Login can restore Terminal before this agent starts (#68). Only a new
    // process receives the arguments. Leave existing windows and jobs alone.
    cfg.createsNewApplicationInstance = !(_bits & FyTerminalOpened);
    // #75 received PTY data but never showed the expected blue surface.
    // Select a profile launch (not a saved window group). Grass is opaque,
    // uses Courier, and makes a successful profile selection visible.
    // Limit AppKit backing-store changes to this Terminal process.
    cfg.arguments = @[@"-ApplePersistenceIgnoreState", @"YES", @"-StartupAction", @"1",
                      @"-Startup Window Settings", @"Grass", @"-Default Window Settings", @"Grass",
                      @"-NSWindowAllowsDeepBackingStores", @"NO", @"-NSViewUseViewBackingStore", @"NO"];
    [NSWorkspace.sharedWorkspace openApplicationAtURL:[NSURL fileURLWithPath:TerminalApp] configuration:cfg
        completionHandler:^(NSRunningApplication *app, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                self->_openingTerminal = NO;
                if (self->_ending || !activeSession()) return;
                if (app && !error) self->_bits |= FyTerminalOpened;
                else alert(@"无法打开系统终端", @"可以从 Fydetab 菜单打开本地命令窗口。");
                [self report];
            });
        }];
}
// 26C5035r Weather asks WidgetCenter to reload its own timelines on
// willEnterForeground. Only the explicit menu action may bring it forward.
- (void)checkWeather:(id)sender {
    (void)sender;
    if (_ending || !activeSession() || !NSScreen.screens.firstObject) return;
    if (_weatherRequested) {
        // After a cold launch, one additional explicit click can ask the
        // same running app to enter foreground. Never relaunch, force focus
        // or activate it from a timer. WidgetCenter can only reload our own
        // extensions, so Weather itself must request its timeline refresh.
        NSRunningApplication *app = _weatherForActivation;
        if (!app || app.terminated || app.active || !app.finishedLaunching) return;
        _weatherForActivation = nil;
        [NSApplication.sharedApplication yieldActivationToApplication:app];
        [app activateWithOptions:0];
        return;
    }
    _weatherRequested = YES;
    NSWorkspaceOpenConfiguration *cfg = [NSWorkspaceOpenConfiguration configuration];
    cfg.createsNewApplicationInstance = NO;
    cfg.activates = YES;
    // Sample only the returned instance, never enumerate unrelated apps.
    // Sampling starts at the request so a lost callback cannot stall the probe.
    __block NSRunningApplication *instance = nil;
    __block BOOL complete = NO;
    __block uint32_t flags = 0;
    BOOL (^active)(void) = ^BOOL{
        return !self->_ending && activeSession() && NSScreen.screens.firstObject != nil;
    };
    void (^observe)(void) = ^{
        if (!instance) return;
        flags |= 1u | (instance.finishedLaunching ? 2u : 0u) | (instance.active ? 4u : 0u) |
            (instance.terminated ? 8u : 0u) | (instance.hidden ? 16u : 0u);
    };
    // Retrying a failed launch must not spawn another log stream.
    if (!_observedWeather) {
        _observedWeather = YES;
        fyde_widget_log(active, FyLogWeather);
    }
    [NSWorkspace.sharedWorkspace openApplicationAtURL:[NSURL fileURLWithPath:@"/System/Applications/Weather.app"]
        configuration:cfg completionHandler:^(NSRunningApplication *app, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                if (complete || !active()) return;
                if (!app || error) {
                    complete = YES;
                    self->_weatherRequested = NO;
                    alert(@"无法打开天气", @"稍后可从 Fydetab 菜单重试。");
                    return;
                }
                instance = app;
                observe();
            });
        }];
    after(5, ^{
        if (!complete && active()) observe();
    });
    after(20, ^{
        if (complete) return;
        complete = YES;
        if (!active()) return;
        observe();
        // Zero denotes an unsampled Photos registry. Keep the original
        // early snapshot and the 20s callback deadline for failed launches.
        fyde_widget_directories(active, 0, FyLogWeather);
        if (!instance || instance.terminated) {
            if (!instance) {
                flags |= 32u;
                self->_weatherRequested = NO;
            }
            enqueueDesktopNumber(CFSTR("FydetabWeatherState"), flags);
            return;
        }
        // On boot-82 Weather did not reach its render retries until +48s.
        // The kernel accepts one Weather state and four directory snapshots
        // per boot (login, Calendar and these two Weather observations).
        // An earlier foreground observation is not proof that the first
        // frames or data were available. Let a user return from the widget
        // gallery once while this probe is alive, even after an early focus.
        self->_weatherForActivation = instance;
        for (int delay = 5; delay < 45; delay += 5) {
            after(delay, ^{
                if (active()) observe();
            });
        }
        after(45, ^{
            self->_weatherForActivation = nil;
            if (!active()) return;
            observe();
            enqueueDesktopNumber(CFSTR("FydetabWeatherState"), flags);
            fyde_widget_directories(active, 0, FyLogWeather);
        });
    });
}
- (void)console:(id)sender {
    (void)sender;
    if (!activeSession()) return;
    [NSApp activate]; FydetabShowLocalConsole();
}
- (void)refreshCalendar:(NSMenuItem *)sender {
    if (_ending || !activeSession() || !NSScreen.screens.firstObject) return;
    fyde_refresh_calendar(^BOOL{
        return !self->_ending && activeSession() && NSScreen.screens.firstObject != nil;
    });
}
- (NSMenuItem *)item:(NSString *)name action:(SEL)action {
    NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:name action:action keyEquivalent:@""];
    if (action) item.target = self;
    item.enabled = action != NULL;
    [_menu addItem:item];
    return item;
}
- (void)showTools:(id)sender {
    (void)sender;
    if (_ending || !activeSession() || !NSScreen.screens.firstObject) return;
    [self report];
    if (!_panel.isVisible) [self placePanel];
    if (!_panel.isVisible) return;
    BOOL canActivate = _weatherForActivation && !_weatherForActivation.terminated &&
                       _weatherForActivation.finishedLaunching && !_weatherForActivation.active;
    _weatherItem.enabled = !_weatherRequested || canActivate;
    _weatherItem.title = _weatherItem.enabled ? @"打开天气并复查小组件" : @"本次登录已请求天气复查";
    _calendarItem.enabled = !FyWidgetBusy && !FyWidgetManualUsed;
    _calendarItem.title = FyWidgetBusy ? @"正在检查小组件注册…" :
        (FyWidgetManualUsed ? @"本次登录已检查日历" : @"检查并补齐日历注册");
    NSView *view = _panel.contentView;
    [_menu popUpMenuPositioningItem:nil atLocation:NSMakePoint(0,-2) inView:view];
}
- (void)hide:(id)sender { (void)sender; _placed = YES; [_panel orderOut:nil]; }
- (void)placePanel {
    if (_ending || !activeSession()) return;
    NSScreen *s = NSScreen.screens.firstObject;
    if (!s) return;
    NSRect bounds = s.visibleFrame;
    [_panel setFrameTopLeftPoint:NSMakePoint(NSMaxX(bounds)-NSWidth(_panel.frame)-12,NSMaxY(bounds)-8)];
    [_panel orderFrontRegardless];
    _placed = YES;
}
- (void)installKeys {
    EventTypeSpec spec = {kEventClassKeyboard,kEventHotKeyPressed};
    if (InstallApplicationEventHandler(hotkey,1,&spec,(__bridge void *)self,&_handler)) return;
    const UInt32 codes[2] = {kVK_ANSI_P,kVK_ANSI_S};
    for (unsigned i=0;i<2;++i) {
        EventHotKeyID key = {Signature,i+1};
        if (!RegisterEventHotKey(codes[i],controlKey|optionKey,key,GetApplicationEventTarget(),0,&_keys[i]))
            _bits |= i ? FyPowerKey : FyToolsKey;
    }
}
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    (void)note;
    _bits = FySession;
    [self installKeys];
    _menu = [[NSMenu alloc] initWithTitle:@"Fydetab"];
    _menu.autoenablesItems = NO;
    _menuInfo = [self item:@"正在检查菜单栏…" action:NULL];
    [self item:@"恢复系统菜单栏" action:@selector(repairAgain:)];
    _weatherItem = [self item:@"打开天气并复查小组件" action:@selector(checkWeather:)];
    _calendarItem = [self item:@"检查并补齐日历注册" action:@selector(refreshCalendar:)];
    [_menu addItem:NSMenuItem.separatorItem];
    [self item:@"打开访达" action:@selector(finder:)];
    [self item:@"系统设置…" action:@selector(settings:)];
    [self item:@"Wi-Fi 网络…" action:@selector(wifi:)];
    [self item:@"蓝牙…" action:@selector(bluetooth:)];
    __weak FydetabDesktop *weakDesktop = self;
    _boardControls = [[FydetabBoardControls alloc] initWithMenu:_menu active:^BOOL{
        FydetabDesktop *desktop = weakDesktop;
        return desktop && !desktop->_ending && activeSession() && NSScreen.screens.firstObject != nil;
    }];
    [_menu addItem:NSMenuItem.separatorItem];
    [self item:@"终端" action:@selector(terminal:)];
    [self item:@"本地命令窗口" action:@selector(console:)];
    [_menu addItem:NSMenuItem.separatorItem];
    _imageInfo = [self item:@"桌面背景" action:NULL];
    [self item:@"使用静态壁纸" action:@selector(picture:)];
    [self item:@"恢复原系统壁纸" action:@selector(restore:)];
    [self item:@"切换本地背景层" action:@selector(toggleBackdrop:)];
    [_menu addItem:NSMenuItem.separatorItem];
    if (_bits & FyToolsKey) [self item:@"收起浮动按钮     ⌃⌥P 展开" action:@selector(hide:)];
    [self item:(_bits & FyPowerKey) ? @"关机…                    ⌃⌥S" : @"关机…" action:@selector(power:)];
    _panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(0,0,110,36)
        styleMask:NSWindowStyleMaskBorderless|NSWindowStyleMaskNonactivatingPanel
        backing:NSBackingStoreBuffered defer:YES];
    _panel.hidesOnDeactivate = NO;
    _panel.releasedWhenClosed = NO;
    _panel.level = NSFloatingWindowLevel;
    _panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces |
        NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorIgnoresCycle;
    _panel.opaque = NO;
    _panel.backgroundColor = NSColor.clearColor;
    NSButton *button = [NSButton buttonWithTitle:@"Fydetab  ▾" target:self action:@selector(showTools:)];
    button.bezelStyle = NSBezelStyleRounded;
    button.controlSize = NSControlSizeLarge;
    button.toolTip = @"打开 Fydetab 控制菜单";
    button.frame = _panel.contentView.bounds;
    [_panel.contentView addSubview:button];
    [self schedule];
    // Keep registration work out of the initial menu and wallpaper repairs.
    after(35, ^{
        fyde_probe_widgets(^BOOL{
            return !self->_ending && activeSession() && NSScreen.screens.firstObject != nil;
        });
    });
}

// Checkpoints are earliest start times, not deadlines. A slow login or an
// initially headless session leaves work pending until the display is usable.
- (BOOL)resumeDesktop {
    if (_ending) return YES;
    if (!activeSession()) return NO;
    NSArray<NSScreen *> *screens = NSScreen.screens;
    if (!screens.count) return NO;
    // Only the logical desktop aspect leaves Aqua. A menu bar or Dock
    // changes visibleFrame without changing the display orientation.
    if (screens.count == 1 && _aspectReports < 8) {
        NSSize size = screens.firstObject.frame.size;
        if (isfinite(size.width) && isfinite(size.height) && size.width > 0 && size.height > 0 &&
            size.width != size.height) {
            uint32_t aspect = size.width < size.height ? 1u : 2u;
            if (aspect != _lastAspect) {
                _lastAspect = aspect;
                ++_aspectReports;
                enqueueDesktopNumber(CFSTR("FydetabScreenAspect"), aspect);
            }
        }
    }
    NSTimeInterval age = NSProcessInfo.processInfo.systemUptime - _started;
    if (!_placed) [self placePanel];
    if (age >= 18) _statusReady = YES;
    if (_deferredMenu) [self finishRepair];
    // The first eligible Aqua session can be tens of seconds after unlock.
    // Start immediately, and keep the timed checks for an initially absent user/display.
    else if ((!_attempts || _retryPending) && !agentPresent()) [self repair];
    if (age >= 8 && !_pictureStarted) [self paint:@"--first-picture"];
    [self report];
    if (!_observedLogin) {
        _observedLogin = YES;
        fyde_widget_log(^BOOL{
            return !self->_ending && activeSession() && NSScreen.screens.firstObject != nil;
        }, FyLogAuto);
    }
    return YES;
}
- (void)desktopChanged:(NSNotification *)note {
    (void)note;
    if (![NSThread isMainThread]) {
        dispatch_async(dispatch_get_main_queue(), ^{ [self desktopChanged:nil]; });
        return;
    }
    if (_ending || _refreshPending || !_panel) return;
    _refreshPending = YES;
    // Coalesce bursts. The notification can precede screen/UID publication.
    after(0.25, ^{
        if ([self resumeDesktop]) self->_refreshPending = NO;
        else after(2, ^{
            self->_refreshPending = NO;
            [self resumeDesktop];
        });
    });
}
- (void)applicationDidChangeScreenParameters:(NSNotification *)note {
    [self desktopChanged:note];
}
- (void)schedule {
    _started = NSProcessInfo.processInfo.systemUptime;
    NSNotificationCenter *events = NSWorkspace.sharedWorkspace.notificationCenter;
    [events addObserver:self selector:@selector(desktopChanged:) name:NSWorkspaceSessionDidBecomeActiveNotification object:nil];
    [events addObserver:self selector:@selector(desktopChanged:) name:NSWorkspaceScreensDidWakeNotification object:nil];
    [self resumeDesktop];
    after(2, ^{ [self resumeDesktop]; });
    after(6, ^{ [self resumeDesktop]; });
    after(8, ^{ [self resumeDesktop]; });
    after(14, ^{ [self resumeDesktop]; });
    after(18, ^{ [self resumeDesktop]; });
    after(35, ^{ [self resumeDesktop]; });
    after(75, ^{ if (!self->_placed || !self->_pictureStarted || !self->_status) [self resumeDesktop]; });
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    (void)sender;
    _ending = YES;
    FydetabCloseLocalConsole();
    return NSTerminateNow;
}
- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
    (void)sender; (void)visible;
    [self placePanel];
    return YES;
}
- (void)applicationWillTerminate:(NSNotification *)note {
    (void)note;
    _ending = YES;
    FydetabCloseLocalConsole();
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:self];
    for (unsigned i=0;i<2;++i) if (_keys[i]) UnregisterEventHotKey(_keys[i]);
    if (_handler) RemoveEventHandler(_handler);
    if (_status) [NSStatusBar.systemStatusBar removeStatusItem:_status];
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        char args[2048] = {};
        size_t n = sizeof args-1;
        const char *arg = argc == 2 ? argv[1] : NULL;
        BOOL imageRequest = arg && (!strcmp(arg,"--picture") || !strcmp(arg,"--first-picture") || !strcmp(arg,"--restore"));
        // A rejected Aqua launch exits quietly. Image helpers must distinguish
        // rejection from a successful set whose URL has not appeared yet.
        if (sysctlbyname("kern.bootargs",args,&n,NULL,0) || !fyde_session(args,getuid(),geteuid()))
            return imageRequest ? Kept : 0;
        if (argc == 2) {
            if (imageRequest) {
                [NSApplication sharedApplication];
                return wallpaper(!strcmp(arg,"--first-picture"), !strcmp(arg,"--restore"));
            }
            if (strcmp(arg,"--aqua") && strncmp(arg,"-psn_",5)) return 64;
        } else if (argc != 1) return 64;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        __attribute__((objc_precise_lifetime)) FydetabDesktop *app = [FydetabDesktop new];
        NSApp.delegate = app;
        [NSApp run];
        (void)app;
    }
    return 0;
}
