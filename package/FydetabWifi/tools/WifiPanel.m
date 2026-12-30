// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <AppKit/AppKit.h>
#import "WifiPanel.h"
#import "FydetabWifiUser.h"

static BOOL CopyInput(NSString *value, uint8_t *bytes, size_t capacity, uint8_t *length) {
    NSUInteger used = 0;
    NSRange rest = NSMakeRange(0, value.length);
    if (![value getBytes:bytes maxLength:capacity usedLength:&used encoding:NSUTF8StringEncoding
                 options:0 range:rest remainingRange:&rest] || rest.length || !used) return NO;
    *length = (uint8_t)used;
    return YES;
}

@interface FydetabWifiPanel : NSWindowController <NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate>
@end

@implementation FydetabWifiPanel {
    NSTextField *_ssid, *_status, *_accessPoints, *_feedback;
    NSSecureTextField *_password;
    NSButton *_open, *_join, *_leave, *_scan, *_renew;
    NSTableView *_table;
    FydetabWifiApInfo _aps[FY_WIFI_MAX_APS];
    size_t _apCount;
    BOOL _refreshing, _renewing, _submitting, _updatingSelection;
    NSTimer *_timer;
}

static NSString *FormatSsid(const FydetabWifiApInfo *ap) {
    NSString *s = [[NSString alloc] initWithBytes:ap->ssid length:ap->ssidLength encoding:NSUTF8StringEncoding];
    if (!s) s = [[NSString alloc] initWithBytes:ap->ssid length:ap->ssidLength encoding:NSISOLatin1StringEncoding];
    return s ?: @"";
}

static NSString *FormatBand(uint8_t band) {
    if (band == 5) return @"5 GHz";
    if (band == 6) return @"6 GHz";
    if (band == 2) return @"2.4 GHz";
    return @"--";
}

- (instancetype)init {
    NSWindow *win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 500, 490)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable backing:NSBackingStoreBuffered defer:NO];
    if (!(self = [super initWithWindow:win])) return nil;
    win.title = @"Fydetab 无线网络";
    win.delegate = self;
    win.releasedWhenClosed = NO;
    [win center];
    NSView *content = win.contentView;
    _status = [NSTextField labelWithString:@""];
    _status.frame = NSMakeRect(22, 448, 456, 22);
    _status.font = [NSFont boldSystemFontOfSize:13];
    _status.lineBreakMode = NSLineBreakByTruncatingTail;
    _accessPoints = [NSTextField labelWithString:@""];
    _accessPoints.frame = NSMakeRect(22, 424, 456, 20);

    NSScrollView *scroll = [[NSScrollView alloc] initWithFrame:NSMakeRect(22, 232, 456, 184)];
    scroll.hasVerticalScroller = YES;
    scroll.borderType = NSBezelBorder;
    _table = [[NSTableView alloc] initWithFrame:scroll.bounds];
    _table.dataSource = self;
    _table.delegate = self;
    _table.allowsMultipleSelection = NO;
    _table.allowsEmptySelection = YES;
    _table.usesAlternatingRowBackgroundColors = YES;
    _table.rowHeight = 22;
    struct { NSString *ident; NSString *title; CGFloat width; } cols[] = {
        {@"ssid", @"网络名称", 224},
        {@"band", @"频段", 64},
        {@"rssi", @"信号", 74},
        {@"sec", @"安全", 74},
    };
    for (size_t i = 0; i < sizeof(cols) / sizeof(cols[0]); ++i) {
        NSTableColumn *c = [[NSTableColumn alloc] initWithIdentifier:cols[i].ident];
        c.title = cols[i].title;
        c.width = cols[i].width;
        c.editable = NO;
        [_table addTableColumn:c];
    }
    scroll.documentView = _table;

    _ssid = [NSTextField textFieldWithString:@""];
    _ssid.placeholderString = @"点击上方列表选择，或手动输入网络名称";
    _ssid.frame = NSMakeRect(22, 192, 456, 28);
    _password = [[NSSecureTextField alloc] initWithFrame:NSMakeRect(22, 152, 456, 28)];
    _password.placeholderString = @"WPA2 个人网络密码";
    _open = [NSButton checkboxWithTitle:@"连接到无密码的开放网络" target:self action:@selector(modeChanged:)];
    _open.frame = NSMakeRect(22, 120, 456, 24);
    _feedback = [NSTextField wrappingLabelWithString:
        @"AP6275P 通过 en0 运行，请在此面板连接无线网络（系统设置 Wi-Fi 开关不适用）。凭据仅用于本次连接。"];
    _feedback.frame = NSMakeRect(22, 66, 456, 46);
    _scan = [NSButton buttonWithTitle:@"重新扫描" target:self action:@selector(submit:)];
    _leave = [NSButton buttonWithTitle:@"断开" target:self action:@selector(submit:)];
    _join = [NSButton buttonWithTitle:@"连接" target:self action:@selector(submit:)];
    _renew = [NSButton buttonWithTitle:@"刷新 DHCP" target:self action:@selector(renew:)];
    _scan.frame = NSMakeRect(20, 20, 108, 34);
    _renew.frame = NSMakeRect(136, 20, 112, 34);
    _leave.frame = NSMakeRect(256, 20, 108, 34);
    _join.frame = NSMakeRect(372, 20, 108, 34);
    for (NSView *view in @[_status, _accessPoints, scroll, _ssid, _password, _open, _feedback, _scan, _renew, _leave, _join])
        [content addSubview:view];
    _renew.enabled = _scan.enabled = _leave.enabled = _join.enabled = NO;
    win.initialFirstResponder = _ssid;
    return self;
}

- (NSInteger)numberOfRowsInTableView:(NSTableView *)tableView {
    (void)tableView;
    return (NSInteger)_apCount;
}

- (NSView *)tableView:(NSTableView *)tableView viewForTableColumn:(NSTableColumn *)col row:(NSInteger)row {
    if (row < 0 || (size_t)row >= _apCount) return nil;
    const FydetabWifiApInfo *ap = &_aps[row];
    NSString *ident = col.identifier;
    NSTextField *cell = [tableView makeViewWithIdentifier:ident owner:self];
    if (!cell) {
        cell = [NSTextField labelWithString:@""];
        cell.identifier = ident;
        cell.lineBreakMode = NSLineBreakByTruncatingTail;
    }
    if ([ident isEqualToString:@"ssid"]) cell.stringValue = FormatSsid(ap);
    else if ([ident isEqualToString:@"band"]) cell.stringValue = FormatBand(ap->channelBand);
    else if ([ident isEqualToString:@"rssi"]) cell.stringValue = [NSString stringWithFormat:@"%d dBm", (int)ap->rssi];
    else cell.stringValue = [NSString stringWithUTF8String:FydetabWifiSecurityLabel(ap->flags)];
    return cell;
}

- (void)tableViewSelectionDidChange:(NSNotification *)note {
    (void)note;
    if (_updatingSelection) return;
    NSInteger row = _table.selectedRow;
    if (row < 0 || (size_t)row >= _apCount) return;
    const FydetabWifiApInfo *ap = &_aps[row];
    _ssid.stringValue = FormatSsid(ap);
    const BOOL isOpen = (ap->flags & (FY_WIFI_AP_PRIVACY | FY_WIFI_AP_RSN | FY_WIFI_AP_WPA)) == 0;
    _open.state = isOpen ? NSControlStateValueOn : NSControlStateValueOff;
    _password.stringValue = @"";
    _password.enabled = !isOpen;
    if (!isOpen) [self.window makeFirstResponder:_password];
}

- (void)modeChanged:(id)sender {
    (void)sender;
    _password.stringValue = @"";
    _password.enabled = _open.state != NSControlStateValueOn;
}

- (void)renew:(id)sender {
    (void)sender;
    if (_renewing) return;
    _renewing = YES;
    _renew.enabled = NO;
    _feedback.stringValue = @"正在请求系统刷新 DHCP…";
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        io_service_t service = FydetabWifiService();
        int result = FydetabWifiRenew(service);
        if (service) IOObjectRelease(service);
        dispatch_async(dispatch_get_main_queue(), ^{
            self->_renewing = NO;
            self->_feedback.stringValue = [NSString stringWithUTF8String:FydetabWifiRenewDescription(result)];
            [self refresh];
        });
    });
}

- (void)startPolling {
    if (_timer || !self.window.isVisible || self.window.isMiniaturized) return;
    __weak FydetabWifiPanel *weakSelf = self;
    _timer = [NSTimer scheduledTimerWithTimeInterval:2.0 repeats:YES block:^(NSTimer *timer) {
        (void)timer;
        [weakSelf refresh];
    }];
}

- (void)stopPolling {
    [_timer invalidate];
    _timer = nil;
}

- (void)refresh {
    if (_refreshing) return;
    _refreshing = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        io_service_t service = FydetabWifiService();
        FydetabWifiStatus st = FydetabWifiRead(service);
        FydetabWifiApInfo list[FY_WIFI_MAX_APS];
        size_t count = FydetabWifiReadAps(service, list, FY_WIFI_MAX_APS);
        if (service) IOObjectRelease(service);
        NSData *apBlob = [NSData dataWithBytes:list length:count * sizeof(list[0])];
        char desc[192];
        FydetabWifiFormatDescription(st, desc, sizeof(desc));
        NSString *statusText = [NSString stringWithUTF8String:desc] ?: @"";
        dispatch_async(dispatch_get_main_queue(), ^{
            self->_refreshing = NO;
            if (![self->_status.stringValue isEqualToString:statusText])
                self->_status.stringValue = statusText;
            size_t nextCount = apBlob.length / sizeof(self->_aps[0]);
            if (nextCount > FY_WIFI_MAX_APS) nextCount = FY_WIFI_MAX_APS;
            const BOOL apsChanged = nextCount != self->_apCount ||
                (nextCount && memcmp(self->_aps, apBlob.bytes, nextCount * sizeof(self->_aps[0])) != 0);
            NSString *apSummary = nextCount
                ? [NSString stringWithFormat:@"附近可见 %zu 个网络（共 %d 条扫描记录），点击行自动填入名称。", nextCount, st.aps]
                : [NSString stringWithFormat:@"扫描记录 %d 个接入点，可点“重新扫描”或手动输入网络名称。", st.aps];
            if (![self->_accessPoints.stringValue isEqualToString:apSummary])
                self->_accessPoints.stringValue = apSummary;
            if (apsChanged) {
                NSString *selectedSsid = nil;
                NSInteger prevRow = self->_table.selectedRow;
                if (prevRow >= 0 && (size_t)prevRow < self->_apCount)
                    selectedSsid = FormatSsid(&self->_aps[prevRow]);
                self->_apCount = nextCount;
                if (self->_apCount) memcpy(self->_aps, apBlob.bytes, self->_apCount * sizeof(self->_aps[0]));
                self->_updatingSelection = YES;
                [self->_table reloadData];
                if (selectedSsid.length) {
                    for (size_t i = 0; i < self->_apCount; ++i) {
                        if ([FormatSsid(&self->_aps[i]) isEqualToString:selectedSsid]) {
                            [self->_table selectRowIndexes:[NSIndexSet indexSetWithIndex:i] byExtendingSelection:NO];
                            break;
                        }
                    }
                }
                self->_updatingSelection = NO;
            }
            self->_join.enabled = self->_scan.enabled = !self->_submitting && st.state == NW_STA_IDLE;
            self->_leave.enabled = !self->_submitting && st.state >= NW_STA_AUTH && st.state <= NW_STA_UP;
            self->_renew.enabled = !self->_submitting && st.state == NW_STA_UP && !self->_renewing;
        });
    });
}

- (void)submit:(NSButton *)sender {
    if (_submitting) return;
    FydetabWifiRequest *req = calloc(1, sizeof(*req));
    if (!req) {
        _feedback.stringValue = [NSString stringWithUTF8String:FydetabWifiError(kIOReturnNoMemory)];
        return;
    }
    req->version = FY_WIFI_V1;
    if (sender == _scan) req->op = FY_WIFI_SCAN;
    else if (sender == _leave) req->op = FY_WIFI_DISCONNECT;
    else {
        req->op = _open.state == NSControlStateValueOn ? FY_WIFI_OPEN : FY_WIFI_WPA2;
        CopyInput(_ssid.stringValue, req->ssid, sizeof(req->ssid), &req->ssidLength);
        if (req->op == FY_WIFI_WPA2)
            CopyInput(_password.stringValue, req->pass, sizeof(req->pass), &req->passLength);
    }
    [self.window makeFirstResponder:nil];
    _password.stringValue = @"";
    if (!FydetabWifiValid(req)) {
        FydetabWifiWipe(req, sizeof(*req));
        free(req);
        _feedback.stringValue = [NSString stringWithUTF8String:FydetabWifiError(kIOReturnBadArgument)];
        return;
    }
    _submitting = YES;
    _join.enabled = _scan.enabled = _leave.enabled = _renew.enabled = NO;
    _feedback.stringValue = @"正在提交无线请求…";
    const uint8_t op = req->op;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        io_service_t service = FydetabWifiService();
        IOReturn rc = FydetabWifiSubmit(service, req);
        free(req);
        if (service) IOObjectRelease(service);
        dispatch_async(dispatch_get_main_queue(), ^{
            self->_submitting = NO;
            self->_feedback.stringValue = rc ? [NSString stringWithUTF8String:FydetabWifiError(rc)]
                                             : @"请求已提交。上方会显示关联和地址分配状态。";
            if (!rc && op != FY_WIFI_SCAN) self->_ssid.stringValue = @"";
            [self refresh];
        });
    });
}

- (void)showWindow:(id)sender {
    [super showWindow:sender];
    [self.window makeKeyAndOrderFront:nil];
    [self refresh];
    [self startPolling];
}

- (void)windowDidMiniaturize:(NSNotification *)note {
    (void)note;
    [self stopPolling];
}

- (void)windowDidDeminiaturize:(NSNotification *)note {
    (void)note;
    [self refresh];
    [self startPolling];
}

- (void)windowDidChangeOcclusionState:(NSNotification *)note {
    (void)note;
    if ((self.window.occlusionState & NSWindowOcclusionStateVisible) != 0) {
        [self refresh];
        [self startPolling];
    } else {
        [self stopPolling];
    }
}

- (void)windowWillClose:(NSNotification *)note {
    (void)note;
    [self stopPolling];
    [self.window makeFirstResponder:nil];
    _password.stringValue = _ssid.stringValue = @"";
    _open.state = NSControlStateValueOff;
    _password.enabled = YES;
    _feedback.stringValue = @"AP6275P 通过 en0 运行，请在此面板连接无线网络（系统设置 Wi-Fi 开关不适用）。凭据仅用于本次连接。";
}
@end

void FydetabShowWifi(void) {
    static FydetabWifiPanel *panel;
    if (!panel) panel = [FydetabWifiPanel new];
    [panel showWindow:nil];
}
