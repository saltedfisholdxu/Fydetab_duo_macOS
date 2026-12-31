// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <AppKit/AppKit.h>
#import <IOKit/IOKitLib.h>
#include <assert.h>

static NSDictionary *battery;
static id light;
static int writes, readbacks, probeCount, outstanding, dialogs;
static BOOL offline, denyWrite, mismatch, session, confirm, busy;
static NSString *lastMessage;
static void (^audioDone)(BOOL, NSString *);
static BOOL fyde_test_speakers(void (^callback)(BOOL, NSString *)) {
    if (busy) return NO;
    assert(session && confirm && !audioDone);
    ++probeCount; audioDone = callback; return YES;
}
static io_service_t getService(const char *name) {
    if (offline) return 0;
    ++outstanding;
    if (!strcmp(name,"FydetabBattery")) return 1;
    assert(!strcmp(name,"FydetabEthernetController")); return 2;
}
static void releaseService(io_service_t s) {
    assert((s==1 || s==2) && outstanding); --outstanding;
}
static kern_return_t mockProperties(io_service_t s, CFMutableDictionaryRef *props, CFAllocatorRef a, IOOptionBits b) {
    assert(s==1 && !a && !b);
    if (!battery) return kIOReturnError;
    *props=(__bridge_retained CFMutableDictionaryRef)[battery mutableCopy]; return kIOReturnSuccess;
}
static CFTypeRef getProperty(io_service_t s, CFStringRef name, CFAllocatorRef a, IOOptionBits b) {
    assert(s==2 && CFEqual(name,CFSTR("FydetabBrightness")) && !a && !b);
    ++readbacks;
    return light ? CFBridgingRetain(light) : NULL;
}
static kern_return_t setProperty(io_service_t s, CFStringRef name, CFTypeRef value) {
    assert(s==2 && session && CFEqual(name,CFSTR("FydetabBrightness")));
    assert(CFGetTypeID(value)==CFNumberGetTypeID());
    int v=[(__bridge NSNumber *)value intValue];
    assert(v>=10 && v<=100 && v%10==0);
    ++writes;
    if (denyWrite) return kIOReturnNotPermitted;
    if (!mismatch) light=@(v);
    return kIOReturnSuccess;
}
@interface TestMenuItem : NSObject
@property(copy) NSString *title;
@property BOOL enabled;
@property NSInteger state,tag;
@property(weak) id target;
@property(strong) id submenu;
@property SEL action;
@end
@implementation TestMenuItem
+ (instancetype)separatorItem {return [self new];}
- (instancetype)initWithTitle:(NSString *)title action:(SEL)action keyEquivalent:(NSString *)key {
    self=[super init]; assert(!key.length); self.title=title; self.action=action; self.enabled=YES; return self;
}
@end
@protocol TestMenuDelegate @end
@interface TestMenu : NSObject
@property BOOL autoenablesItems;
@property(weak) id delegate;
@property(strong) NSMutableArray<TestMenuItem *> *itemArray;
@end
@implementation TestMenu
- (instancetype)initWithTitle:(NSString *)title {
    self=[super init]; assert(title.length); _itemArray=[NSMutableArray array]; return self;
}
- (void)addItem:(TestMenuItem *)item {[_itemArray addObject:item];}
- (TestMenuItem *)addItemWithTitle:(NSString *)title action:(SEL)sel keyEquivalent:(NSString *)key {
    TestMenuItem *item=[[TestMenuItem alloc] initWithTitle:title action:sel keyEquivalent:key];
    [self addItem:item]; return item;
}
@end
@interface TestAlert : NSObject
@property(copy) NSString *messageText,*informativeText;
@end
@implementation TestAlert
- (void)addButtonWithTitle:(NSString *)title {assert(title.length);}
- (NSInteger)runModal {dialogs++;lastMessage=self.messageText;return confirm?NSAlertFirstButtonReturn:NSAlertSecondButtonReturn;}
@end
#define NSApp ((NSApplication *)nil)
#define NSAlert TestAlert
#define NSMenu TestMenu
#define NSMenuDelegate TestMenuDelegate
#define NSMenuItem TestMenuItem
#define IOServiceMatching(s) (s)
#define IOServiceGetMatchingService(port, match) getService(match)
#define IOObjectRelease releaseService
#define IORegistryEntryCreateCFProperties mockProperties
#define IORegistryEntryCreateCFProperty getProperty
#define IORegistryEntrySetCFProperty setProperty
// IMPLEMENTATION
int main(void) {
 @autoreleasepool {
    TestMenu *menu=[[TestMenu alloc] initWithTitle:@"Fydetab"];
    FydetabBoardControls *c=[[FydetabBoardControls alloc] initWithMenu:menu active:^BOOL{return session;}];
    assert(menu.itemArray.count==2 && !writes && !probeCount && !readbacks);
    TestMenu *sub=menu.itemArray.firstObject.submenu;
    TestMenuItem *audio=menu.itemArray.lastObject;
    assert(sub.delegate==c && !sub.autoenablesItems);
    TestMenuItem *status=sub.itemArray[0], *detail=sub.itemArray[1], *label=sub.itemArray[3], *choice=sub.itemArray[4];
    assert(choice.tag==10 && choice.target==c && choice.action==@selector(setLevel:));
    assert(audio.action==@selector(testSpeakers:) && audio.target==c);
    [c menuNeedsUpdate:sub]; [c setLevel:choice]; [c testSpeakers:audio];
    assert(!readbacks && !writes && !dialogs && !choice.enabled);
    session=YES;offline=YES;
    [c menuNeedsUpdate:sub];
    assert(!choice.enabled && !status.enabled && [status.title containsString:@"不可用"]);
    offline=NO;
    for (id invalid in @[@YES, @0, @9, @101, @(-1), @100.5, @"60", NSNull.null]) {
        light=invalid; battery=@{@"BatteryInstalled":@YES,@"CurrentCapacity":invalid,@"MaxCapacity":@100};
        [c menuNeedsUpdate:sub];assert(!choice.enabled);
    }
    light=@79;
    NSMutableDictionary *bat=[@{@"BatteryInstalled":@YES,@"CurrentCapacity":@68,@"MaxCapacity":@100,
                                @"IsCharging":@NO,@"ExternalConnected":@NO,@"FullyCharged":@NO,
                                @"InstantAmperage":@4294966527,@"Voltage":@11437} mutableCopy];
    battery=bat;
    [c menuNeedsUpdate:sub];
    assert([status.title containsString:@"68%"] && [status.title containsString:@"电池供电"]);
    assert([detail.title containsString:@"11.44 V"] && [detail.title containsString:@"769 mA"]);
    assert([label.title containsString:@"79%"] && choice.enabled && !writes);
    for (int i=0;i<10;i++) {
        TestMenuItem *item=sub.itemArray[4+i]; int v=(i+1)*10;
        assert(item.tag==v && item.enabled && item.state==NSControlStateValueOff);
        int before=readbacks;
        [c setLevel:item];assert(writes==i+1 && [light intValue]==v && readbacks>before);
        [c menuNeedsUpdate:sub];assert(item.state==NSControlStateValueOn);
        [c setLevel:item];assert(writes==i+1);
    }
    assert(!dialogs);
    choice.tag=1;[c setLevel:choice];choice.tag=101;[c setLevel:choice];choice.tag=10;
    assert(writes==10);
    denyWrite=YES;[c setLevel:choice];assert(dialogs==1 && [light intValue]==100);
    denyWrite=NO;mismatch=YES;[c setLevel:choice];assert(dialogs==2 && [light intValue]==100);
    offline=YES;[c setLevel:choice];assert(dialogs==3 && !outstanding);offline=NO;
    bat[@"InstantAmperage"]=@(-769);bat[@"ExternalConnected"]=@YES;bat[@"IsCharging"]=@YES;
    [c menuNeedsUpdate:sub];assert([status.title containsString:@"外接电源"] && ![status.title containsString:@"正在充电"]);
    bat[@"InstantAmperage"]=@642;
    [c menuNeedsUpdate:sub];assert([status.title containsString:@"正在充电"]);
    bat[@"FullyCharged"]=@YES;
    [c menuNeedsUpdate:sub];assert([status.title containsString:@"已充满"]);
    bat[@"CurrentCapacity"]=@101;
    [c menuNeedsUpdate:sub];assert([status.title containsString:@"不可用"]);
    battery=nil;light=nil;[c menuNeedsUpdate:sub];
    assert(!choice.enabled && [status.title containsString:@"不可用"] && !outstanding);
    [c testSpeakers:audio];assert(!probeCount);
    confirm=YES;[c testSpeakers:audio];assert(probeCount==1 && !audio.enabled);
    [c testSpeakers:audio];assert(probeCount==1);
    audioDone(YES,@"done");audioDone=nil;assert(audio.enabled);
    busy=YES;[c testSpeakers:audio];assert(audio.enabled && probeCount==1);
    busy=NO;[c testSpeakers:audio];int before=dialogs;
    session=NO;audioDone(NO,@"err");audioDone=nil;
    assert(dialogs==before && !outstanding);
    puts("PASS ASan/UBSan board menu: battery sign, levels, readback, failures, sessions, audio consent");
 }
}
