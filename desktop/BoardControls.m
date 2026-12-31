// SPDX-License-Identifier: BSD-2-Clause-Patent
#import "BoardControls.h"
#import "SpeakerTest.h"
#import <IOKit/IOKitLib.h>

static BOOL integerInRange(id value, int64_t min, int64_t max, int64_t *out) {
    if (![value isKindOfClass:NSNumber.class]) return NO;
    CFNumberRef n = (__bridge CFNumberRef)value;
    if (CFGetTypeID(n) != CFNumberGetTypeID() || CFNumberIsFloatType(n) ||
        !CFNumberGetValue(n, kCFNumberSInt64Type, out)) return NO;
    return *out >= min && *out <= max;
}

// Read one already-published IOPMPowerSource snapshot on menu open. No
// polling, direct bus access or storage of the full registry dictionary.
static NSDictionary *batterySnapshot(void) {
    io_service_t service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("FydetabBattery"));
    if (!service) return nil;
    CFMutableDictionaryRef properties = NULL;
    kern_return_t rc = IORegistryEntryCreateCFProperties(service, &properties, NULL, 0);
    IOObjectRelease(service);
    NSDictionary *snapshot = CFBridgingRelease(properties);
    return rc == kIOReturnSuccess ? snapshot : nil;
}

static BOOL flag(NSDictionary *snapshot, NSString *key) {
    return snapshot[key] == (__bridge id)kCFBooleanTrue;
}

static void showBattery(NSDictionary *snapshot, NSMenuItem *summary, NSMenuItem *detail) {
    int64_t percent, maximum, mv, raw;
    summary.title = @"电池状态不可用";
    detail.title = @"暂无电压和电流读数";
    if (!flag(snapshot, @"BatteryInstalled") ||
        !integerInRange(snapshot[@"MaxCapacity"], 100, 100, &maximum) ||
        !integerInRange(snapshot[@"CurrentCapacity"], 0, 100, &percent)) return;
    // The driver publishes signed SBS current as a 32-bit OSNumber.
    BOOL haveCurrent = integerInRange(snapshot[@"InstantAmperage"], INT32_MIN, UINT32_MAX, &raw);
    if (haveCurrent && raw > INT32_MAX) raw -= INT64_C(4294967296);
    haveCurrent = haveCurrent && raw >= INT16_MIN && raw <= INT16_MAX;
    NSString *state = @"供电状态未知";
    if (flag(snapshot, @"ExternalConnected")) {
        state = @"外接电源";
        if (flag(snapshot, @"FullyCharged")) state = @"已充满";
        else if (flag(snapshot, @"IsCharging") && haveCurrent && raw > 0) state = @"正在充电";
    } else if (snapshot[@"ExternalConnected"] == (__bridge id)kCFBooleanFalse) {
        state = @"电池供电";
    }
    summary.title = [NSString stringWithFormat:@"电量 %d%% · %@", (int)percent, state];
    if (haveCurrent && integerInRange(snapshot[@"Voltage"], 1, UINT16_MAX, &mv)) {
        detail.title = [NSString stringWithFormat:@"%.2f V · %+d mA", mv / 1000., (int)raw];
    }
}

static int levelOf(io_service_t service) {
    if (!service) return 0;
    id value = CFBridgingRelease(IORegistryEntryCreateCFProperty(service, CFSTR("FydetabBrightness"), NULL, 0));
    int64_t level;
    return integerInRange(value, 10, 100, &level) ? (int)level : 0;
}

static io_service_t controller(void) {
    return IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("FydetabEthernetController"));
}

static void inform(NSString *title, NSString *message) {
    NSAlert *alert = [NSAlert new];
    alert.messageText = title;
    alert.informativeText = message;
    [NSApp activateIgnoringOtherApps:YES];
    [alert runModal];
}

@implementation FydetabBoardControls {
    BOOL (^_active)(void);
    NSMenuItem *_summary, *_detail, *_level, *_audio;
    NSMenu *_sub;
}
- (instancetype)initWithMenu:(NSMenu *)menu active:(BOOL (^)(void))active {
    self = [super init];
    if (!self) return nil;
    _active = [active copy];
    NSString *title = @"电池与亮度";
    _sub = [[NSMenu alloc] initWithTitle:title];
    _sub.autoenablesItems = NO;
    _sub.delegate = self;
    NSMenuItem *entry = [menu addItemWithTitle:title action:NULL keyEquivalent:@""];
    entry.submenu = _sub;
    entry.enabled = YES;
    _summary = [_sub addItemWithTitle:@"电池状态不可用" action:NULL keyEquivalent:@""];
    _detail = [_sub addItemWithTitle:@"暂无电压和电流读数" action:NULL keyEquivalent:@""];
    [_sub addItem:NSMenuItem.separatorItem];
    _level = [_sub addItemWithTitle:@"屏幕亮度不可用" action:NULL keyEquivalent:@""];
    _summary.enabled = _detail.enabled = _level.enabled = NO;
    for (int i = 10; i <= 100; i += 10) {
        NSMenuItem *item = [_sub addItemWithTitle:[NSString stringWithFormat:@"%d%%", i]
                                          action:@selector(setLevel:) keyEquivalent:@""];
        item.tag = i;
        item.target = self;
        item.enabled = NO;
    }
    _audio = [menu addItemWithTitle:@"测试左右声道…" action:@selector(testSpeakers:) keyEquivalent:@""];
    _audio.target = self;
    return self;
}
- (void)showLevel:(int)level {
    _level.title = level ? [NSString stringWithFormat:@"屏幕亮度 %d%%", level] : @"屏幕亮度不可用";
    for (NSMenuItem *item in _sub.itemArray) {
        if (item.action != @selector(setLevel:)) continue;
        item.enabled = level != 0;
        item.state = item.tag == level ? NSControlStateValueOn : NSControlStateValueOff;
    }
}
- (void)menuNeedsUpdate:(NSMenu *)menu {
    if (menu != _sub) return;
    BOOL valid = _active();
    showBattery(valid ? batterySnapshot() : nil, _summary, _detail);
    io_service_t service = valid ? controller() : 0;
    [self showLevel:levelOf(service)];
    if (service) IOObjectRelease(service);
}
- (void)setLevel:(NSMenuItem *)item {
    NSInteger target = item.tag;
    if (!_active() || !item.enabled || target < 10 || target > 100 || target % 10) return;
    io_service_t service = controller();
    int actual = levelOf(service);
    BOOL success = actual == target;
    if (actual && !success) {
        int32_t raw = (int32_t)target;
        CFNumberRef value = CFNumberCreate(NULL, kCFNumberSInt32Type, &raw);
        if (value) {
            kern_return_t rc = IORegistryEntrySetCFProperty(service, CFSTR("FydetabBrightness"), value);
            CFRelease(value);
            actual = levelOf(service);
            success = rc == kIOReturnSuccess && actual == target;
        }
    }
    if (service) IOObjectRelease(service);
    [self showLevel:actual];
    if (!success && _active()) inform(@"无法确认亮度", @"请重新打开“电池与亮度”查看当前读数。");
}
- (void)testSpeakers:(NSMenuItem *)item {
    if (item != _audio || !item.enabled || !_active()) return;
    item.enabled = NO;
    NSAlert *dialog = [NSAlert new];
    dialog.messageText = @"测试左右声道";
    dialog.informativeText = @"请先拔下耳机并调低音量。测试音会先从左侧、再从右侧播放，共约 1.3 秒。";
    [dialog addButtonWithTitle:@"播放"];
    [dialog addButtonWithTitle:@"取消"];
    [NSApp activateIgnoringOtherApps:YES];
    if ([dialog runModal] != NSAlertFirstButtonReturn || !_active()) {
        item.enabled = YES;
        return;
    }
    if (!fyde_test_speakers(^(BOOL submitted, NSString *message) {
        self->_audio.enabled = YES;
        if (self->_active()) inform(submitted ? @"声道测试结束" : @"无法完成声道测试", message);
    })) item.enabled = YES;
}
@end
