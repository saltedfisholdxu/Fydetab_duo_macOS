#import <Foundation/Foundation.h>
#import "DesktopPolicy.h"
#include <assert.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

static NSString *const originalPath=@"/System/Library/Wallpapers/.default/DefaultAerial.heic";
static NSString *const customPath=@"/mock/custom.jpg";
static NSString *const boardPath=@"/System/Library/Wallpapers/.default/DefaultAerial.jpg";
static NSString *const fallbackBoardPath=@"/mock/board.jpg";
static NSString *const binaryPath=@"/mock/desktop";
static const char *validOptions="fyde-ui=1 fydetab-usb=5";
static const char *fakeOptions;
static uid_t owner,uidReal,uidEffective;
static BOOL readFailure, unavailableUser, noScreen, noImage, unreachable, noFrame, systemStaticMissing;
static BOOL agentLive, deadAgent, failLaunch, openError, kickSignal, hang, consumeTermination;
static BOOL activateOnKick, activateOnFallback, activateOnFallbackKick, noChange, didFail, switchedOnRead, switchAfterWrite, missingURL, delayOpen;
static int kickRC, kick2RC, enableRC, bootSysRC, fallbackRC, fallbackKickRC, fallbackKick2RC, activateOnFallbackKickAt;
static int launches, launchMenu, enableCalls, bootSysCalls, fallbackCalls, fallbackKickCalls, printSysCalls, printFbCalls, printSysRC, printFbRC, consoleCloses;
static int taskStops, opens, imageCalls, getImageCalls, shown, hidden, alerts;
static int paintsAfterLogout, sends, diagSends, requestsAfterLogout, appLoads;
static uint16_t lastStatus;
static uint64_t lastMenuDiag;
static uint32_t lastMenuTrace, lastMenuDetail;
static int printUserCalls, printUserRC, detailSends;
static NSString *printUserOut;
static int nativeLoads, nativeKickRC, traceSends;
static BOOL activateOnNativeKick;
static void __attribute__((unused)) enqueueMenuTrace(uint32_t packed) {
    if ((packed >> 24) == 0x70) { ++detailSends; lastMenuDetail=packed; }
    else { ++traceSends; lastMenuTrace=packed; }
}
static NSString *printSysOut, *printFbOut, *lastMenuDiagFile;
static double tick, childDelay, resourceTime;
static NSDictionary *helperContext;
#define NSProcessInfo MockProcessInfo
@interface MockProcessInfo : NSObject
+ (instancetype)processInfo;
@property(readonly) NSDictionary *environment;
@property(readonly) NSTimeInterval systemUptime;
@end
@implementation MockProcessInfo
+ (instancetype)processInfo { return [self new]; }
- (NSDictionary *)environment { return helperContext ?: @{@"PARENT_SAMPLE":@"unchanged"}; }
- (NSTimeInterval)systemUptime { return tick + (resourceTime > 0 ? resourceTime : 0); }
@end
static int launchFlags, statusItems, toolMenus, powerRequests, terminals, weatherOpens, weatherProbes;
static BOOL weatherFail, weatherHang, weatherCold;
static unsigned weatherActivations, weatherYields;
static unsigned weatherState, weatherSamples, aspectReports;
static uint32_t aspectValue;
static BOOL secondScreen;
static NSSize frameSize;
static void __attribute__((unused)) enqueueDesktopNumber(CFStringRef key, uint32_t state) {
    if (CFEqual(key, CFSTR("FydetabScreenAspect"))) {
        assert((state == 1 || state == 2) && state != aspectValue);
        ++aspectReports;
        aspectValue = state;
        return;
    }
    assert(CFEqual(key, CFSTR("FydetabWeatherState")) && state < 64);
    ++weatherSamples;
    weatherState = state;
}
enum FyWidgetLogSource { FyLogAuto = 0, FyLogWeather = 1, FyLogCalendar = 2 };
static unsigned autoStreams, weatherStreams;
static void fyde_widget_log(BOOL (^active)(void), enum FyWidgetLogSource source) {
    assert(active());
    if (source == FyLogWeather) {
        assert(!weatherOpens);
        ++weatherStreams;
    } else {
        assert(source == FyLogAuto);
        ++autoStreams;
    }
}
static void fyde_widget_directories(BOOL (^active)(void), unsigned photos, enum FyWidgetLogSource source) {
    assert(active() && !photos && source == FyLogWeather);
    ++weatherProbes;
}
static BOOL noQuartz, loggedOut, offConsole, incompleteQuartz;
static NSNotificationCenter *workspaceEvents;
#define NSWorkspaceSessionDidBecomeActiveNotification @"mock-active"
#define NSWorkspaceScreensDidWakeNotification @"mock-wake"
#define kCGSessionOnConsoleKey CFSTR("console")
#define kCGSessionLoginDoneKey CFSTR("logged-in")
#define CGSessionCopyCurrentDictionary() mockSession()
static CFDictionaryRef mockSession(void) {
    if (noQuartz) return NULL;
    static NSDictionary *fixture;
    fixture = incompleteQuartz ? @{} : @{@"console":(offConsole ? @NO : @YES), @"logged-in":(loggedOut ? @NO : @YES)};
    return (__bridge CFDictionaryRef)fixture;
}
static BOOL neverOpen, switchAtResource, statusUnavailable, failWithUID;
static double lateSeconds;
static NSMutableDictionary *preferences;

// A deterministic virtual main queue. No real events, wakeups, threads or tasks.
@interface Step : NSObject
@property double at;
@property(copy) void (^job)(void);
@end
@implementation Step @end
static NSMutableArray<Step *> *queue;
static void after(NSTimeInterval seconds, dispatch_block_t block) {
    Step *event=[Step new]; event.at=tick+seconds; event.job=block;
    [queue addObject:event];
}
static void advance(double until) {
    assert(until>=tick);
    int steps=0;
    while (1) {
        Step *picked=nil;
        for (Step *e in queue) if (e.at<=until && (!picked || e.at<picked.at)) picked=e;
        if (!picked) break;
        assert(++steps<1000);
        tick=picked.at; [queue removeObjectIdenticalTo:picked]; picked.job();
    }
    tick=until;
}
#define dispatch_async(q, ...) after(0, (__VA_ARGS__))
#define getuid() (uidReal)
#define geteuid() (uidEffective)
#define CFRelease(value) ((void)(value))
#define SCDynamicStoreCopyConsoleUser(store,ptr,grp) currentOwner(ptr)
static CFStringRef currentOwner(uid_t *out) {
    if (unavailableUser) return NULL;
    *out=owner;
    if (failWithUID) return NULL;
    return CFSTR("test");
}
#define sysctlbyname(key,args,size,value,length) bootOptions(args,size)
static int bootOptions(char *out,size_t *n) {
    if(readFailure) return -1;
    size_t want=strlen(fakeOptions)+1;
    if(want>*n) return -1;
    memcpy(out,fakeOptions,want); *n=want; return 0;
}
static void alert(NSString *title,NSString *text){++alerts;}
static void enqueueStatus(uint16_t bits){++sends;lastStatus=bits;}
static void enqueueMenuDiag(uint64_t packed){++diagSends;lastMenuDiag=packed;}
static void saveMenuDiagFile(NSString *summary){lastMenuDiagFile=[summary copy];}
typedef NSUInteger NSApplicationTerminateReply;
enum { NSTerminateCancel = 0, NSTerminateNow = 1 };
static void FydetabCloseLocalConsole(void){++consoleCloses;}
// No Apple Event descriptors are created or sent by this harness.
#define NSAppleEventDescriptor MockDialog
@interface MockDialog : NSObject
@property void *aeDesc;
@end
@implementation MockDialog @end
static MockDialog *shutdownDialog(void) {return [MockDialog new];}
#define kAENoReply 1
#define kAECanInteract 2
static int mockRequest(void *event, void *reply, unsigned mode, long timeout) {
    assert(!reply && mode==3 && timeout==180);
    ++powerRequests;
    return 0;
}
@interface MockApp : NSObject
+ (instancetype)sharedApplication;
- (void)yieldActivationToApplication:(id)app;
@end
@implementation MockApp
+ (instancetype)sharedApplication {++appLoads;return [MockApp new];}
- (void)yieldActivationToApplication:(id)app {assert(app); ++weatherYields;}
@end
#define NSApplication MockApp

// This lexical path model never consults files or symlinks.
#define NSURL MockURL
@interface MockURL:NSObject
@property(copy) NSString *path,*host;
@property BOOL isFileURL;
+ (instancetype)fileURLWithPath:(NSString *)path;
- (instancetype)URLByStandardizingPath;
- (BOOL)checkResourceIsReachableAndReturnError:(id)error;
@end
@implementation MockURL
+ (instancetype)fileURLWithPath:(NSString *)path {
    assert(path);
    MockURL *u=[MockURL new]; u.path=path;u.isFileURL=YES; return u;
}
- (instancetype)URLByStandardizingPath {
    NSMutableArray *path=[NSMutableArray array];
    for(NSString *part in [self.path componentsSeparatedByString:@"/"]) {
        if(!part.length || [part isEqual:@"."]) continue;
        if([part isEqual:@".."]) { if(path.count) [path removeLastObject]; }
        else [path addObject:part];
    }
    return [MockURL fileURLWithPath:[@"/" stringByAppendingString:[path componentsJoinedByString:@"/"]]];
}
- (BOOL)checkResourceIsReachableAndReturnError:(id)error {
    if ([self.path isEqual:boardPath] && (noImage || systemStaticMissing)) return NO;
    if(switchAtResource) owner=0;
    if (resourceTime < 0) resourceTime = -resourceTime;
    return !unreachable;
}
@end
static MockURL *current, *lastSet;
#define NSBundle MockBundle
@interface MockBundle:NSObject
+ (instancetype)mainBundle;
- (NSString *)executablePath;
- (MockURL *)URLForResource:(NSString *)name withExtension:(NSString *)ext;
@end
@implementation MockBundle
+ (instancetype)mainBundle{return [self new];}
- (NSString *)executablePath{return binaryPath;}
- (MockURL *)URLForResource:(NSString *)name withExtension:(NSString *)ext {
    assert([name isEqual:@"Sunrise"] && [ext isEqual:@"jpg"]);
    return noImage?nil:[MockURL fileURLWithPath:fallbackBoardPath];
}
@end
#define NSUserDefaults MockDefaults
@interface MockDefaults:NSObject
+ (instancetype)standardUserDefaults;
- (NSString *)stringForKey:(NSString *)key;
- (BOOL)boolForKey:(NSString *)key;
- (void)setObject:(id)obj forKey:(NSString *)key;
- (void)setBool:(BOOL)value forKey:(NSString *)key;
@end
@implementation MockDefaults
+ (instancetype)standardUserDefaults{return [self new];}
- (NSString *)stringForKey:(NSString *)key{return preferences[key];}
- (BOOL)boolForKey:(NSString *)key{return [preferences[key] boolValue];}
- (void)setObject:(id)obj forKey:(NSString *)key{preferences[key]=obj;}
- (void)setBool:(BOOL)value forKey:(NSString *)key{preferences[key]=@(value);}
@end
static NSString *const NSWorkspaceDesktopImageScalingKey = @"scale";
static NSString *const NSWorkspaceDesktopImageAllowClippingKey = @"clip";
static CGFloat screenScale = 1;
@interface NSScreen:NSObject
@property(readonly) CGFloat backingScaleFactor;
@property NSRect frame,visibleFrame;
+ (NSArray<NSScreen *> *)screens;
@end
@implementation NSScreen
- (CGFloat)backingScaleFactor { return screenScale; }
+ (NSArray<NSScreen *> *)screens {
    if(noScreen) return @[];
    NSScreen *screen=[NSScreen new];
    screen.frame=NSMakeRect(0,0,frameSize.width,frameSize.height);
    screen.visibleFrame=NSMakeRect(0,0,100,noFrame?100:80);
    return secondScreen ? @[screen, [NSScreen new]] : @[screen];
}
@end
@interface NSRunningApplication:NSObject
@property BOOL terminated, finishedLaunching, active, hidden;
- (BOOL)activateWithOptions:(NSUInteger)options;
+ (NSArray<NSRunningApplication *> *)runningApplicationsWithBundleIdentifier:(NSString *)bundle;
@end
static NSRunningApplication *weatherInstance;
@implementation NSRunningApplication
- (BOOL)activateWithOptions:(NSUInteger)options {
    assert(!options && !self.terminated && self.finishedLaunching && !self.active);
    assert(self == weatherInstance);
    ++weatherActivations;
    self.active=YES;
    return YES;
}
+ (NSArray<NSRunningApplication *> *)runningApplicationsWithBundleIdentifier:(NSString *)bundle {
    assert([bundle isEqual:@"com.apple.MenuBarAgent"]);
    NSMutableArray *ret=[NSMutableArray array];
    if (deadAgent) { NSRunningApplication *p=[NSRunningApplication new];p.terminated=YES;[ret addObject:p]; }
    if(agentLive) [ret addObject:[NSRunningApplication new]];
    return ret;
}
@end
@interface NSWorkspaceOpenConfiguration:NSObject
@property BOOL activates,createsNewApplicationInstance,promptsUserIfNeeded;
@property(copy) NSArray *arguments;
+ (instancetype)configuration;
@end
@implementation NSWorkspaceOpenConfiguration
+ (instancetype)configuration {
    NSWorkspaceOpenConfiguration *cfg=[self new];
    cfg.activates=cfg.createsNewApplicationInstance=cfg.promptsUserIfNeeded=YES;
    return cfg;
}
@end
@interface NSWorkspace:NSObject
+ (instancetype)sharedWorkspace;
- (NSNotificationCenter *)notificationCenter;
- (MockURL *)desktopImageURLForScreen:(NSScreen *)s;
- (BOOL)setDesktopImageURL:(MockURL *)target forScreen:(NSScreen *)s options:(NSDictionary *)opts error:(id)e;
- (void)openApplicationAtURL:(MockURL *)url configuration:(NSWorkspaceOpenConfiguration *)cfg
           completionHandler:(void (^)(NSRunningApplication *,NSError *))done;
@end
@implementation NSWorkspace
+ (instancetype)sharedWorkspace{return [self new];}
- (NSNotificationCenter *)notificationCenter{return workspaceEvents;}
- (MockURL *)desktopImageURLForScreen:(NSScreen *)s {
    assert(s); ++getImageCalls;
    if(switchedOnRead) owner=0;
    return missingURL?nil:current;
}
- (BOOL)setDesktopImageURL:(MockURL *)target forScreen:(NSScreen *)s options:(NSDictionary *)opts error:(id)e {
    assert(s && opts && !opts.count);
    ++imageCalls;
    if(owner!=uidReal) ++requestsAfterLogout;
    lastSet=target;
    if(didFail) return NO;
    if(!noChange) current=target;
    if(switchAfterWrite) owner=0;
    return YES;
}
- (void)openApplicationAtURL:(MockURL *)url configuration:(NSWorkspaceOpenConfiguration *)cfg
           completionHandler:(void (^)(NSRunningApplication *,NSError *))done {
    if([url.path isEqual:@"/System/Applications/Weather.app"]) {
        assert(!cfg.createsNewApplicationInstance && cfg.activates && !cfg.arguments.count);
        ++weatherOpens;
        if (weatherHang) return;
        NSRunningApplication *app = [NSRunningApplication new];
        weatherInstance = app;
        app.finishedLaunching = YES;
        app.active = !weatherCold;
        done(weatherFail ? nil : app, nil);
        if (!weatherCold) after(8, ^{ app.active = NO; app.terminated = YES; });
        return;
    }
    if([url.path isEqual:@"/System/Applications/Utilities/Terminal.app"]) {
        assert(([cfg.arguments isEqual:@[@"-ApplePersistenceIgnoreState",@"YES",
                 @"-StartupAction",@"1",@"-Startup Window Settings",@"Grass",@"-Default Window Settings",@"Grass",
                 @"-NSWindowAllowsDeepBackingStores",@"NO",@"-NSViewUseViewBackingStore",@"NO"]]));
        assert(cfg.createsNewApplicationInstance == (terminals == 0));
        ++terminals; done([NSRunningApplication new],nil); return;
    }
    ++opens;
    assert([url.path isEqual:@"/System/Library/CoreServices/MenuBarAgent.app"]);
    if(owner!=uidReal) ++requestsAfterLogout;
    launchFlags=cfg.activates|cfg.createsNewApplicationInstance<<1|cfg.promptsUserIfNeeded<<2;
    if(neverOpen) return;
    after(delayOpen?10:lateSeconds, ^{
        if(openError) done(nil,[NSError errorWithDomain:@"mock" code:-1 userInfo:nil]);
        else {agentLive=YES;done([NSRunningApplication new],nil);}
    });
}
@end
@interface NSImage:NSObject
@property NSSize size;
- (instancetype)initWithContentsOfURL:(MockURL *)url;
@end
@implementation NSImage
- (instancetype)initWithContentsOfURL:(MockURL *)url {return url?[super init]:nil;}
@end
@interface NSView:NSObject
@property NSRect frame, bounds;
@property(strong) NSMutableArray *subviews;
- (instancetype)initWithFrame:(NSRect)r;
- (void)addSubview:(id)v;
@end
@implementation NSView
- (instancetype)initWithFrame:(NSRect)r {
    if ((self = [super init])) { _frame = r; _bounds = NSMakeRect(0, 0, r.size.width, r.size.height); _subviews = [NSMutableArray array]; }
    return self;
}
- (void)addSubview:(id)v { assert(v); [_subviews addObject:v]; }
@end
@interface NSImageView:NSView
@property int imageScaling;
+ (instancetype)imageViewWithImage:(NSImage *)image;
@end
@implementation NSImageView
+ (instancetype)imageViewWithImage:(NSImage *)image{assert(image);return [self new];}
@end
enum {NSWindowStyleMaskBorderless=0, NSBackingStoreBuffered=1, kCGDesktopWindowLevelKey=2,
      NSWindowCollectionBehaviorCanJoinAllSpaces=1,NSWindowCollectionBehaviorStationary=2,
      NSWindowCollectionBehaviorIgnoresCycle=4,NSImageScaleProportionallyUpOrDown=0,
      NSImageScaleAxesIndependently=7,NSVariableStatusItemLength=-1};
static int CGWindowLevelForKey(int key){assert(key==kCGDesktopWindowLevelKey);return 42;}
@interface NSWindow:NSObject
@property int level,collectionBehavior;
@property BOOL ignoresMouseEvents,hasShadow,releasedWhenClosed,excludedFromWindowsMenu;
@property(strong) NSView *contentView;
- (instancetype)initWithContentRect:(NSRect)r styleMask:(int)m backing:(int)b defer:(BOOL)d;
- (void)orderFrontRegardless;
- (void)orderOut:(id)sender;
@end
@implementation NSWindow
- (instancetype)initWithContentRect:(NSRect)r styleMask:(int)m backing:(int)b defer:(BOOL)d {
    assert(r.size.width>0 && r.size.height>0 && !m && b==1 && d);
    return [super init];
}
- (void)orderFrontRegardless {
    assert(self.level==43 && self.collectionBehavior==7 && self.ignoresMouseEvents && !self.hasShadow);
    assert(self.contentView.subviews.count==1);
    NSImageView *iv = self.contentView.subviews.firstObject;
    assert(iv.imageScaling==NSImageScaleProportionallyUpOrDown && !self.releasedWhenClosed && self.excludedFromWindowsMenu);
    ++shown;
    if (owner!=uidReal) ++paintsAfterLogout;
}
- (void)orderOut:(id)sender {++hidden;}
@end
static BOOL FyWidgetBusy, FyWidgetManualUsed;
@interface NSMenuItem:NSObject
@property BOOL enabled;
@property(copy) NSString *title;
@end
@implementation NSMenuItem @end
@class NSView;
@interface NSMenu : NSObject
- (void)popUpMenuPositioningItem:(id)item atLocation:(NSPoint)point inView:(NSView *)view;
@end
@implementation NSMenu
- (void)popUpMenuPositioningItem:(id)item atLocation:(NSPoint)point inView:(NSView *)view { ++toolMenus; }
@end
static int panelShows;
@interface NSPanel : NSObject
@property BOOL isVisible;
@property(strong) NSView *contentView;
@property NSRect frame;
- (void)setFrameTopLeftPoint:(NSPoint)where;
- (void)orderFrontRegardless;
- (void)orderOut:(id)sender;
@end
@implementation NSPanel
- (void)setFrameTopLeftPoint:(NSPoint)where {}
- (void)orderFrontRegardless { ++panelShows; self.isVisible=YES; }
- (void)orderOut:(id)sender { self.isVisible=NO; }
@end
typedef void *EventHotKeyRef, *EventHandlerRef, *EventHandlerCallRef;
typedef struct { uint32_t signature, id; } EventHotKeyID;
typedef const EventHotKeyID *EventRef;
#define GetEventParameter(ev,name,type,out,size,got,key) (*(key)=*(ev),0)
#define eventNotHandledErr (-1)
@interface NSStatusItem:NSObject
@property(strong) NSMenuItem *button;
@property(strong) NSMenu *menu;
@end
@implementation NSStatusItem @end
@interface NSStatusBar:NSObject
+ (instancetype)systemStatusBar;
- (NSStatusItem *)statusItemWithLength:(int)len;
@end
@implementation NSStatusBar
+ (instancetype)systemStatusBar{return [self new];}
- (NSStatusItem *)statusItemWithLength:(int)len {
    if(statusUnavailable)return nil;
    ++statusItems;
    NSStatusItem *item=[NSStatusItem new];
    item.button=[NSMenuItem new];return item;
}
@end

// The helper is another memory-only invocation of the selected main() branch.
// No real NSTask, file handles, built-in utilities, launch service or signals.
#define NSFileHandle MockFileHandle
@interface MockFileHandle:NSObject
@property(strong) NSData *mockData;
+ (id)fileHandleWithNullDevice;
- (NSData *)readDataOfLength:(NSUInteger)count;
- (void)closeFile;
@end
@implementation MockFileHandle
+ (id)fileHandleWithNullDevice{return [self new];}
- (NSData *)readDataOfLength:(NSUInteger)count {
    assert(count && count <= 8192);
    NSUInteger n = MIN(self.mockData.length, MIN(17u, count));
    if (!n) return [NSData data];
    NSData *chunk = [self.mockData subdataWithRange:NSMakeRange(0,n)];
    self.mockData = [self.mockData subdataWithRange:NSMakeRange(n,self.mockData.length-n)];
    return chunk;
}
- (void)closeFile{}
@end
#define NSPipe MockPipe
@interface MockPipe:NSObject
@property(strong) MockFileHandle *fileHandleForReading;
+ (instancetype)pipe;
@end
@implementation MockPipe
+ (instancetype)pipe {
    MockPipe *p=[self new];
    p.fileHandleForReading=[MockFileHandle new];
    return p;
}
@end
static int helperMain(int argc,const char *argv[]);
#define NSTask MockTask
@interface MockTask:NSObject
@property(strong) MockURL *executableURL;
@property(copy) NSArray<NSString *> *arguments;
@property(copy) NSDictionary *environment;
@property(strong) id standardInput,standardOutput,standardError;
@property(copy) void (^terminationHandler)(MockTask *);
@property BOOL running;
@property int terminationStatus;
@property NSTaskTerminationReason terminationReason;
- (BOOL)launchAndReturnError:(id)e;
- (void)terminate;
@end
@implementation MockTask
- (BOOL)launchAndReturnError:(id)e {
    ++launches;
    assert(self.standardInput && self.standardOutput && self.standardError);
    BOOL isLaunchctl=[self.executableURL.path isEqual:@"/bin/launchctl"];
    NSString *cmd = isLaunchctl && self.arguments.count ? self.arguments[0] : nil;
    NSString *dom = [NSString stringWithFormat:@"gui/%u", uidReal];
    NSString *lbl = [NSString stringWithFormat:@"%@/com.apple.MenuBarAgent", dom];
    NSString *fbLbl = [NSString stringWithFormat:@"%@/org.fydetabduo.menubar-fallback", dom];
    NSString *userLabel = [NSString stringWithFormat:@"user/%u/com.apple.MenuBarAgent",uidReal];
    BOOL isFbKick = NO, isPrintSys = NO, isPrintFb = NO, isPrintUser = NO;
    int sysKickOrdinal = 0, fbKickOrdinal = 0;
    if(isLaunchctl) {
        assert(!self.environment);
        if([cmd isEqual:@"kickstart"]) {
            assert(self.arguments.count==2);
            if([self.arguments[1] isEqual:lbl]) {
                sysKickOrdinal = ++launchMenu;
            } else if([self.arguments[1] isEqual:fbLbl]) {
                isFbKick = YES;
                fbKickOrdinal = ++fallbackKickCalls;
            } else assert(0);
        } else if([cmd isEqual:@"load"]) {
            assert(([self.arguments isEqual:@[@"load",@"-F",@"-S",@"Aqua",@"/System/Library/LaunchAgents/com.apple.MenuBarAgent.plist"]]));
            ++nativeLoads;
        } else if([cmd isEqual:@"enable"]) {
            assert(self.arguments.count==2 && [self.arguments[1] isEqual:lbl]);
            ++enableCalls;
        } else if([cmd isEqual:@"bootstrap"]) {
            assert(self.arguments.count==3 && [self.arguments[1] isEqual:dom]);
            if([self.arguments[2] isEqual:@"/System/Library/LaunchAgents/com.apple.MenuBarAgent.plist"])
                ++bootSysCalls;
            else if([self.arguments[2] isEqual:@"/Library/FydetabDuo/org.fydetabduo.menubar-fallback.plist"])
                ++fallbackCalls;
            else assert(0);
        } else if([cmd isEqual:@"print"]) {
            assert(self.arguments.count==2);
            if([self.arguments[1] isEqual:lbl]) {
                isPrintSys = YES;
                ++printSysCalls;
                if([self.standardOutput isKindOfClass:MockPipe.class] && printSysOut)
                    ((MockPipe *)self.standardOutput).fileHandleForReading.mockData = [printSysOut dataUsingEncoding:NSUTF8StringEncoding];
            } else if([self.arguments[1] isEqual:fbLbl]) {
                isPrintFb = YES;
                ++printFbCalls;
                if([self.standardOutput isKindOfClass:MockPipe.class] && printFbOut)
                    ((MockPipe *)self.standardOutput).fileHandleForReading.mockData = [printFbOut dataUsingEncoding:NSUTF8StringEncoding];
            } else if ([self.arguments[1] isEqual:userLabel]) {
                isPrintUser=YES;
                ++printUserCalls;
                if ([self.standardOutput isKindOfClass:MockPipe.class] && printUserOut)
                    ((MockPipe *)self.standardOutput).fileHandleForReading.mockData = [printUserOut dataUsingEncoding:NSUTF8StringEncoding];
            } else assert(0);
        } else assert(0);
    } else {
        assert([self.executableURL.path isEqual:binaryPath] && self.arguments.count==1);
        assert([self.environment[@"PARENT_SAMPLE"] isEqual:@"unchanged"]);
        assert(self.environment[@"FYDETAB_PICTURE_DEADLINE"]);
        assert([(@[@"--picture",@"--restore",@"--first-picture"]) containsObject:self.arguments[0]]);
    }
    if (failLaunch) return NO;
    if (owner!=uidReal) ++requestsAfterLogout;
    self.running=YES;
    if(!hang) after(childDelay,^{
        if(!self.running) return;
        self.terminationReason=kickSignal?NSTaskTerminationReasonUncaughtSignal:NSTaskTerminationReasonExit;
        if(isLaunchctl) {
            if([cmd isEqual:@"kickstart"] && !isFbKick) {
                int rc = (sysKickOrdinal >= 2 && kick2RC != -999) ? kick2RC : kickRC;
                if(nativeLoads) rc=nativeKickRC;
                self.terminationStatus=rc;
                if(!rc && (activateOnKick || (nativeLoads && activateOnNativeKick))) agentLive=YES;
            } else if([cmd isEqual:@"kickstart"] && isFbKick) {
                int rc = (fbKickOrdinal >= 2 && fallbackKick2RC != -999) ? fallbackKick2RC : fallbackKickRC;
                self.terminationStatus=rc;
                if(!rc && (activateOnFallbackKick || (activateOnFallbackKickAt > 0 && fbKickOrdinal == activateOnFallbackKickAt)))
                    agentLive=YES;
            } else if([cmd isEqual:@"load"]) {
                self.terminationStatus=0; // load(1) reports success even for a missing service
            } else if([cmd isEqual:@"enable"]) {
                self.terminationStatus=enableRC;
            } else if([cmd isEqual:@"print"]) {
                self.terminationStatus=isPrintSys ? printSysRC : (isPrintFb ? printFbRC : (isPrintUser ? printUserRC : 0));
            } else if([self.arguments[2] isEqual:@"/System/Library/LaunchAgents/com.apple.MenuBarAgent.plist"]) {
                self.terminationStatus=bootSysRC;
            } else {
                self.terminationStatus=fallbackRC;
                if(!fallbackRC && activateOnFallback) agentLive=YES;
            }
        } else {
            const char *argv[]={"mock",self.arguments[0].UTF8String,NULL};
            helperContext=self.environment;
            self.terminationStatus=helperMain(2,argv);
            helperContext=nil;
        }
        self.running=NO;
        self.terminationHandler(self);
    });
    return YES;
}
- (void)terminate{
    ++taskStops;
    if (consumeTermination) return;
    self.running=NO;
    self.terminationReason=NSTaskTerminationReasonUncaughtSignal;
    after(0,^{self.terminationHandler(self);});
}
@end
