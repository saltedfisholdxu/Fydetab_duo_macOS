// SPDX-License-Identifier: BSD-2-Clause-Patent
// Small local PTY for the foreground Aqua account. No login program,
// saved transcript, shell command string, scripting delegate or IPC endpoint.
#import "LocalConsole.h"
#import <AppKit/AppKit.h>
#import <Carbon/Carbon.h>
#import <IOKit/hidsystem/IOLLEvent.h>
#import <CoreGraphics/CGSession.h>
#import <QuartzCore/CALayer.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>
#include <time.h>
#include <util.h>

// Emit only fixed, once-per-process milestones. Never forward terminal data,
// user actions, lengths or per-keystroke timing to the desktop status channel.
static void ConsoleOnce(unsigned stage) {
    static unsigned seen;
    if (stage >= 15 || (seen & (1u << stage))) return;
    seen |= 1u << stage;
    FydetabConsoleNote(stage);
}

static unsigned ConsoleDepthStage(size_t depth) {
    if (depth == 8) return FyConsoleDepth8;
    return depth > 8 ? FyConsoleDepthWide : FyConsoleDepthUnknown;
}

static bool ConsoleAllowed(uid_t uid, uid_t euid, gid_t gid, gid_t egid, CFDictionaryRef session) {
    if (!uid || uid != euid || gid != egid || !session) return false;
    CFNumberRef owner = CFDictionaryGetValue(session, kCGSessionUserIDKey);
    int64_t value = -1;
    return owner && CFGetTypeID(owner) == CFNumberGetTypeID() &&
           CFNumberGetValue(owner, kCFNumberSInt64Type, &value) && value == uid &&
           CFDictionaryGetValue(session, kCGSessionOnConsoleKey) == kCFBooleanTrue &&
           CFDictionaryGetValue(session, kCGSessionLoginDoneKey) == kCFBooleanTrue;
}

// A bounded scrollback in Unicode scalars. Only a single line is editable by
// the child. This is a plain text console, not a full-screen VT emulator.
enum { ConsoleCapacity = 32768 };
enum EscapeMode { Plain, Escape, Sequence, StringControl, StringEscape, Charset };
typedef struct {
    uint32_t cells[ConsoleCapacity];
    unsigned cursor, end, line;
    unsigned partial, minimum, more;
    enum EscapeMode escape;
    unsigned parameter;
    bool unsupported;
} ConsoleBuffer;

static void ConsolePut(ConsoleBuffer *b, uint32_t scalar) {
    if (b->cursor >= ConsoleCapacity) {
        unsigned cut = ConsoleCapacity / 8;
        while (cut < b->line && b->cells[cut - 1] != '\n') ++cut;
        memmove(b->cells, b->cells + cut, (b->end - cut) * sizeof *b->cells);
        b->cursor -= cut;
        b->end -= cut;
        b->line = b->line < cut ? 0 : b->line - cut;
    }
    b->cells[b->cursor++] = scalar;
    if (b->cursor > b->end) b->end = b->cursor;
}

static void ConsoleCSI(ConsoleBuffer *b, uint8_t final) {
    unsigned n = b->parameter ? b->parameter : 1;
    if (b->unsupported) return;
    switch (final) {
    case 'K':
        if (b->parameter == 2) b->end = b->cursor = b->line;
        else if (!b->parameter) b->end = b->cursor;
        break;
    case 'J':
        if (b->parameter == 2 || b->parameter == 3) b->end = b->cursor = b->line = 0;
        break;
    case 'C':
        b->cursor += MIN(n, b->end - b->cursor);
        break;
    case 'D':
        b->cursor -= MIN(n, b->cursor - b->line);
        break;
    case 'G':
        b->cursor = b->line + MIN(n - 1, b->end - b->line);
        break;
    default: break;
    }
}

static void ConsoleByte(ConsoleBuffer *b, uint8_t byte) {
    // OSC, DCS, SOS, PM and APC are never rendered or acted upon.
    if (b->escape == StringEscape || b->escape == StringControl) {
        if (byte == 7 || (b->escape == StringEscape && byte == '\\')) b->escape = Plain;
        else b->escape = byte == 27 ? StringEscape : StringControl;
        return;
    }
    if (b->more) {
        if ((byte & 0xc0) == 0x80) {
            b->partial = (b->partial << 6) | (byte & 0x3f);
            if (--b->more) return;
            uint32_t c = b->partial;
            if (c < b->minimum || c > 0x10ffff || (c >= 0xd800 && c <= 0xdfff)) c = 0xfffd;
            if (c >= 0xa0) ConsolePut(b, c);
            return;
        }
        b->more = 0;
        ConsolePut(b, 0xfffd);
    }
    if (byte == 27) { b->escape = Escape; return; }
    if (b->escape == Escape) {
        b->escape = Plain;
        if (byte == '[') {
            b->escape = Sequence;
            b->unsupported = false;
            b->parameter = 0;
        } else if (byte == ']' || byte == 'P' || byte == 'X' || byte == '^' || byte == '_') {
            b->escape = StringControl;
        } else if (byte >= 0x20 && byte <= 0x2f) b->escape = Charset;
        return;
    }
    if (b->escape == Charset) { b->escape = Plain; return; }
    if (b->escape == Sequence) {
        if (byte >= 0x40 && byte <= 0x7e) {
            ConsoleCSI(b, byte);
            b->escape = Plain;
        } else if (byte >= '0' && byte <= '9') {
            b->parameter = MIN(10000u, b->parameter * 10 + byte - '0');
        } else b->unsupported = true;
        return;
    }
    if (byte == '\n') {
        b->cursor = b->end;
        ConsolePut(b, '\n');
        b->line = b->cursor;
    } else if (byte == '\r') b->cursor = b->line;
    else if (byte == '\b') { if (b->cursor > b->line) --b->cursor; }
    else if (byte == '\t') {
        unsigned spaces = 8 - (b->cursor - b->line) % 8;
        while (spaces--) ConsolePut(b, ' ');
    } else if (byte >= 0x20 && byte < 0x7f) ConsolePut(b, byte);
    else if (byte >= 0xc2 && byte <= 0xf4) {
        b->more = byte < 0xe0 ? 1 : byte < 0xf0 ? 2 : 3;
        b->minimum = b->more == 1 ? 0x80 : b->more == 2 ? 0x800 : 0x10000;
        b->partial = byte & (0x7fu >> (b->more + 1));
    } else if (byte >= 0x80) ConsolePut(b, 0xfffd);
}

static NSString *ConsoleString(const ConsoleBuffer *b) {
    return [[NSString alloc] initWithBytes:b->cells length:b->end * sizeof *b->cells
                                encoding:NSUTF32LittleEndianStringEncoding] ?: @"";
}

// Replacing the whole string on every echo forces TextKit to lay out the
// full scrollback and can discard the selection. Append stable prefixes,
// but rebuild on a rewrite (CR, erase, or a scrollback trim). Compare UTF-16
// literally: canonically equivalent strings can have different lengths.
static bool ConsoleSetText(NSMutableAttributedString *storage, NSString *next, NSDictionary *attrs) {
    NSUInteger length = storage.length;
    BOOL append = next.length >= length &&
        [next compare:storage.string options:NSLiteralSearch range:NSMakeRange(0, length)] == NSOrderedSame;
    if (append && next.length == length) return false;
    NSRange range = append ? NSMakeRange(length, 0) : NSMakeRange(0, length);
    NSString *text = append ? [next substringFromIndex:length] : next;
    NSAttributedString *update = [[NSAttributedString alloc] initWithString:text attributes:attrs];
    [storage replaceCharactersInRange:range withAttributedString:update];
    return true;
}

typedef struct { int master; pid_t child; } LocalPTY;

static bool ConsoleReaped(pid_t child) {
    if (child <= 0) return true;
    int status;
    pid_t rc;
    do { rc = waitpid(child, &status, WNOHANG); } while (rc < 0 && errno == EINTR);
    return rc != 0;
}

// Called only for the specific, unreaped direct child we created. Closing the
// master first lets the kernel hang up its controlling terminal and foreground job.
static void ConsoleReap(pid_t child) {
    if (ConsoleReaped(child)) return;
    (void)kill(child, SIGHUP);
    for (int i = 0; i < 50; ++i) {
        if (ConsoleReaped(child)) return;
        usleep(10000);
    }
    if (!ConsoleReaped(child)) {
        (void)kill(child, SIGKILL);
        int status;
        while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    }
}

static void ConsoleStop(LocalPTY *pty) {
    int master = pty->master;
    pid_t child = pty->child;
    *pty = (LocalPTY){-1, -1};
    if (master >= 0) close(master);
    if (child <= 0) return;
#ifdef FYDETAB_CONSOLE_OFFLINE
    ConsoleReap(child);
#else
    (void)kill(child, SIGHUP);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ ConsoleReap(child); });
#endif
}

static bool ConsoleStart(LocalPTY *pty, const char *home, const char *user
#ifdef FYDETAB_CONSOLE_OFFLINE
                         , const char *fake
#endif
                         ) {
    if (pty->master >= 0 || pty->child > 0 || !home || *home != '/' || !user || !*user ||
        !getuid() || getuid() != geteuid() || getgid() != getegid()) return false;
    char dir[PATH_MAX + 8], login[512], name[512];
    if (snprintf(dir, sizeof dir, "HOME=%s", home) >= (int)sizeof dir ||
        snprintf(login, sizeof login, "LOGNAME=%s", user) >= (int)sizeof login ||
        snprintf(name, sizeof name, "USER=%s", user) >= (int)sizeof name) return false;
    char *env[] = {dir, login, name, "PATH=/usr/bin:/bin:/usr/sbin:/sbin",
                   "TERM=dumb", "LANG=en_US.UTF-8", "SAVEHIST=0", NULL};
#ifdef FYDETAB_CONSOLE_OFFLINE
    const char *path = fake;
    char *args[] = {"fixture", NULL};
#else
    const char *path = "/bin/zsh";
    char *args[] = {"zsh", "-f", "-i", NULL};
#endif
    struct winsize ws = {.ws_row = 28, .ws_col = 90};
    int master, slave;
    if (openpty(&master, &slave, NULL, NULL, &ws) < 0) return false;
    int mode = fcntl(master, F_GETFL);
    if (mode < 0 || fcntl(master, F_SETFD, FD_CLOEXEC) < 0 ||
        fcntl(master, F_SETFL, mode | O_NONBLOCK) < 0 ||
        fcntl(slave, F_SETFD, FD_CLOEXEC) < 0) {
        close(slave); close(master);
        return false;
    }
    int limit = getdtablesize();
    sigset_t mask;
    sigemptyset(&mask);
    struct sigaction action = {.sa_handler = SIG_DFL};
    sigemptyset(&action.sa_mask);
    // Only C system calls after fork. No Objective-C, dispatch, logging or
    // environment lookups before exec. No user keystrokes are ever in argv.
    pid_t child = fork();
    if (child == 0) {
        close(master);
        if (setsid() < 0 || ioctl(slave, TIOCSCTTY, 0) < 0 || chdir(home) < 0) _exit(126);
        for (int fd = 0; fd < 3; ++fd) {
            if (dup2(slave, fd) < 0 || fcntl(fd, F_SETFD, 0) < 0) _exit(126);
        }
        for (int fd = 3; fd < limit; ++fd) close(fd);
        for (int sig = 1; sig < NSIG; ++sig)
            if (sig != SIGKILL && sig != SIGSTOP) (void)sigaction(sig, &action, NULL);
        (void)sigprocmask(SIG_SETMASK, &mask, NULL);
        execve(path, args, env);
        _exit(127);
    }
    close(slave);
    if (child < 0) { close(master); return false; }
    *pty = (LocalPTY){master, child};
    return true;
}

static bool ConsoleWrite(const LocalPTY *pty, const void *data, size_t length) {
    if (pty->master < 0 || pty->child <= 0 || !data || !length || length > 64) return false;
    ssize_t n;
    do { n = write(pty->master, data, length); } while (n < 0 && errno == EINTR);
    return n == (ssize_t)length;
}

static ssize_t ConsoleRead(const LocalPTY *pty, ConsoleBuffer *b) {
    if (pty->master < 0) return -1;
    uint8_t bytes[8192];
    ssize_t n = read(pty->master, bytes, sizeof bytes);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return 0;
    if (n <= 0) {
        if (b->more) { b->more = 0; ConsolePut(b, 0xfffd); }
        return -1;
    }
    ConsoleOnce(FyConsoleReceived);
    for (ssize_t i = 0; i < n; ++i) ConsoleByte(b, bytes[i]);
    return n;
}

typedef struct {
    unsigned drainTicks;
    bool dirty;
    uint64_t nextDisplay;
} ConsolePollState;

// Reap the direct child even under sustained output. Check *before* the
// nonblocking read: an exit after EAGAIN might have queued a final line.
// Keep the descriptor briefly after exit to drain buffered output, without
// letting an inherited writer keep the terminal alive indefinitely.
static bool ConsolePoll(LocalPTY *pty, ConsoleBuffer *b, ConsolePollState *state, bool *present) {
    if (pty->child > 0 && ConsoleReaped(pty->child)) {
        pty->child = -1;
        state->drainTicks = 4;
    }
    const uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    ssize_t n = 0;
    unsigned received = 0;
    for (unsigned i = 0; i < 8; ++i) {
        n = ConsoleRead(pty, b);
        if (n != 0) state->dirty = true;
        if (n > 0) received += (unsigned)n;
        if (n <= 0 || clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start >= 1500000) break;
    }
    // A transient EINTR does not prove that the last output has drained.
    const bool empty = n == 0 && errno == EAGAIN;
    const bool done = n < 0 || (pty->child <= 0 &&
        (empty || !state->drainTicks || --state->drainTicks == 0));
    if (done && b->more) { b->more = 0; ConsolePut(b, 0xfffd); state->dirty = true; }
    // Display short interactive replies immediately. Coalesce only a
    // continuously busy stream, and always present its final update.
    *present = state->dirty && (done || received < 256 || start >= state->nextDisplay);
    if (*present) {
        state->dirty = false;
        state->nextDisplay = start + 100000000;
    }
    return done;
}

#ifndef FYDETAB_CONSOLE_OFFLINE
static bool LocalAquaAccount(void) {
    CFDictionaryRef session = CGSessionCopyCurrentDictionary();
    bool ok = ConsoleAllowed(getuid(), geteuid(), getgid(), getegid(), session);
    if (session) CFRelease(session);
    return ok;
}

@interface FydetabConsoleText : NSTextView {
    BOOL _pendingControl;
}
- (void)clearControl;
- (void)interrupt:(id)sender;
@property (nonatomic, copy) void (^writeBytes)(const void *, size_t);
@end

static const NSEventModifierFlags ConsoleControl =
    NSEventModifierFlagControl | NX_DEVICELCTLKEYMASK | NX_DEVICERCTLKEYMASK;
static const NSEventModifierFlags ConsoleCommand =
    NSEventModifierFlagCommand | NX_DEVICELCMDKEYMASK | NX_DEVICERCMDKEYMASK;
static const NSEventModifierFlags ConsoleOption =
    NSEventModifierFlagOption | NX_DEVICELALTKEYMASK | NX_DEVICERALTKEYMASK;

@implementation FydetabConsoleText
- (void)drawRect:(NSRect)dirty {
    // The layer's contentsFormat is a request. Sample the first actual
    // on-screen text context separately, without reading any pixels.
    static BOOL measured;
    NSGraphicsContext *ctx = NSGraphicsContext.currentContext;
    BOOL sample = !measured && ctx.isDrawingToScreen && self.textStorage.length;
    if (sample) {
        measured = YES;
        ConsoleOnce(FyConsoleDrawBegin);
        ConsoleOnce(ConsoleDepthStage(CGBitmapContextGetBitsPerComponent(ctx.CGContext)));
    }
    [super drawRect:dirty];
    if (sample) ConsoleOnce(FyConsoleDrawEnd);
}

- (BOOL)acceptsFirstResponder { return YES; }
// Keep only a local, one-key hint. A flagsChanged event can carry Control
// even when the following printable key event has lost the modifier.
// Never synthesize a chord from a bare letter or monitor other windows.
- (void)flagsChanged:(NSEvent *)event {
    NSEventModifierFlags flags = event.modifierFlags;
    _pendingControl = self.window.isKeyWindow && self.window.firstResponder == self &&
        (event.keyCode == kVK_Control || event.keyCode == kVK_RightControl) &&
        (flags & ConsoleControl) && !(flags & (ConsoleCommand | ConsoleOption));
    [super flagsChanged:event];
}

- (void)clearControl { _pendingControl = NO; }

- (BOOL)resignFirstResponder {
    [self clearControl];
    return [super resignFirstResponder];
}

- (void)interrupt:(id)sender {
    (void)sender;
    [self clearControl];
    const uint8_t etx = 3;
    if (self.writeBytes) self.writeBytes(&etx, 1);
    [self.window makeFirstResponder:self];
}

- (NSMenu *)menuForEvent:(NSEvent *)event {
    // NSTextView may share a default menu between views. Leave it intact.
    NSMenu *menu = [[super menuForEvent:event] copy] ?: [[NSMenu alloc] initWithTitle:@""];
    if (menu.numberOfItems) [menu insertItem:NSMenuItem.separatorItem atIndex:0];
    NSMenuItem *item = [menu insertItemWithTitle:@"中断当前命令" action:@selector(interrupt:)
                                  keyEquivalent:@"" atIndex:0];
    item.target = self;
    return menu;
}

// Some input sources return an empty or translated string for a chord.
// Resolve Control before filtering printable text. Keep an explicit layout
// mapping (e.g. Dvorak) ahead of the physical C fallback.
- (BOOL)sendControlKey:(NSEvent *)event interruptOnly:(BOOL)interruptOnly {
    NSEventModifierFlags flags = event.modifierFlags;
    if (!self.writeBytes || event.type != NSEventTypeKeyDown) return NO;
    BOOL hint = _pendingControl && self.window.isKeyWindow && self.window.firstResponder == self;
    [self clearControl];
    NSString *plain = event.charactersIgnoringModifiers;
    // Match Terminal's Command-period break only in the focused PTY.
    // Leave Copy, other layouts and chords with extra modifiers to AppKit.
    if (flags & ConsoleCommand) {
        NSEventModifierFlags extra = ConsoleControl | ConsoleOption | NSEventModifierFlagShift |
            NX_DEVICELSHIFTKEYMASK | NX_DEVICERSHIFTKEYMASK | NSEventModifierFlagFunction;
        if ((flags & extra) || !self.window.isKeyWindow || self.window.firstResponder != self ||
            ![plain isEqualToString:@"."]) return NO;
        const uint8_t etx = 3;
        self.writeBytes(&etx, 1);
        return YES;
    }
    if (!(flags & ConsoleControl) && !hint) return NO;
    unichar c = plain.length == 1 ? [plain characterAtIndex:0] : 0;
    if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    if (c < 'a' || c > 'z') {
        if (event.keyCode != kVK_ANSI_C) return NO;
        c = 'c';
    }
    // Never turn ordinary text into Ctrl+D etc. on the strength of a hint.
    if ((interruptOnly || !(flags & ConsoleControl)) && (c != 'c' || (flags & ConsoleOption))) return NO;
    // Write ETX once. The PTY owns VINTR, raw mode and foreground delivery.
    uint8_t control = (uint8_t)(c & 31);
    self.writeBytes(&control, 1);
    return YES;
}

- (BOOL)performKeyEquivalent:(NSEvent *)event {
    if (self.window.firstResponder == self && [self sendControlKey:event interruptOnly:YES]) return YES;
    return [super performKeyEquivalent:event];
}

- (void)keyDown:(NSEvent *)event {
    // The PTY (or the foreground program) is the only echo source. Never
    // insert typed text in the text view, even when terminal echo is disabled.
    if ([self sendControlKey:event interruptOnly:NO]) return;
    if (!self.writeBytes || (event.modifierFlags & ConsoleCommand)) return;
    NSString *text = event.characters;
    if (!text.length) return;
    unichar first = [text characterAtIndex:0];
    switch (first) {
    case NSUpArrowFunctionKey: text = @"\033[A"; break;
    case NSDownArrowFunctionKey: text = @"\033[B"; break;
    case NSRightArrowFunctionKey: text = @"\033[C"; break;
    case NSLeftArrowFunctionKey: text = @"\033[D"; break;
    case NSDeleteFunctionKey: text = @"\033[3~"; break;
    default:
        if (first >= 0xf700 && first <= 0xf8ff) return;
        break;
    }
    const char *data = text.UTF8String;
    if (data) self.writeBytes(data, [text lengthOfBytesUsingEncoding:NSUTF8StringEncoding]);
}
@end

@interface FydetabConsoleController : NSWindowController <NSWindowDelegate>
@end

@implementation FydetabConsoleController {
    LocalPTY _pty;
    ConsoleBuffer *_buffer;
    NSScrollView *_scroll;
    FydetabConsoleText *_view;
    NSDictionary *_attributes;
    NSTextField *_status;
    NSTimer *_timer;
    NSUInteger _ticks;
    ConsolePollState _poll;
}

- (instancetype)init {
    NSWindow *win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 800, 542)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable |
                  NSWindowStyleMaskMiniaturizable backing:NSBackingStoreBuffered defer:NO];
    if (!(self = [super initWithWindow:win])) return nil;
    _pty = (LocalPTY){-1, -1};
    win.title = @"本机命令窗口";
    win.releasedWhenClosed = NO;
    win.restorable = NO;
    win.opaque = YES;
    win.colorSpace = NSColorSpace.sRGBColorSpace;
    win.depthLimit = NSWindowDepthTwentyfourBitRGB;
    win.minSize = NSMakeSize(480, 260);
    win.delegate = self;
    [win center];
    NSView *content = win.contentView;
    _scroll = [[NSScrollView alloc] initWithFrame:NSMakeRect(0, 42, 800, 500)];
    _scroll.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    _scroll.hasVerticalScroller = YES;
    // updateTerminalSize uses NSLayoutManager. Choose TextKit 1 up front
    // instead of switching engines on the first resize after opening a PTY.
    _view = [[FydetabConsoleText alloc] initUsingTextLayoutManager:NO];
    _view.frame = (NSRect){NSZeroPoint, _scroll.contentSize};
    _view.wantsLayer = YES;
    _view.drawsBackground = YES;
    _view.font = [NSFont monospacedSystemFontOfSize:14 weight:NSFontWeightRegular];
    _view.backgroundColor = [NSColor colorWithSRGBRed:0.09 green:0.09 blue:0.09 alpha:1];
    _view.textColor = [NSColor colorWithSRGBRed:0.93 green:0.93 blue:0.93 alpha:1];
    _attributes = @{NSFontAttributeName: _view.font, NSForegroundColorAttributeName: _view.textColor};
    _scroll.drawsBackground = YES;
    _scroll.backgroundColor = _view.backgroundColor;
    _view.textContainerInset = NSMakeSize(10, 8);
    _view.autoresizingMask = NSViewWidthSizable;
    _view.verticallyResizable = YES;
    _view.horizontallyResizable = NO;
    _view.maxSize = NSMakeSize(CGFLOAT_MAX, CGFLOAT_MAX);
    _view.textContainer.containerSize = NSMakeSize(_scroll.contentSize.width, CGFLOAT_MAX);
    _view.textContainer.widthTracksTextView = YES;
    _view.editable = NO;
    _view.selectable = YES;
    _view.richText = NO;
    _view.allowsUndo = NO;
    _view.automaticDataDetectionEnabled = NO;
    _view.continuousSpellCheckingEnabled = NO;
    __weak FydetabConsoleController *weakSelf = self;
    _view.writeBytes = ^(const void *bytes, size_t count) {
        FydetabConsoleController *owner = weakSelf;
        if (owner && !ConsoleWrite(&owner->_pty, bytes, count)) NSBeep();
    };
    _scroll.documentView = _view;
    [content addSubview:_scroll];
    // The console has no wide-gamut content. Request an opaque 8-bit
    // backing for the document and its clip view, not a 16-bit surface.
    for (NSView *part in @[_scroll.contentView, _view]) {
        part.wantsLayer = YES;
        part.layer.contentsFormat = kCAContentsFormatRGBA8Uint;
    }
    _view.layer.opaque = YES;
    _status = [NSTextField labelWithString:@""];
    _status.frame = NSMakeRect(14, 11, 616, 20);
    _status.autoresizingMask = NSViewWidthSizable;
    [content addSubview:_status];
    NSButton *interrupt = [NSButton buttonWithTitle:@"中断  Ctrl+C" target:_view action:@selector(interrupt:)];
    interrupt.frame = NSMakeRect(637, 4, 154, 32);
    interrupt.autoresizingMask = NSViewMinXMargin;
    [content addSubview:interrupt];
    win.initialFirstResponder = _view;
    [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(shut:)
        name:NSApplicationWillTerminateNotification object:NSApp];
    [NSWorkspace.sharedWorkspace.notificationCenter addObserver:self selector:@selector(shut:)
        name:NSWorkspaceSessionDidResignActiveNotification object:nil];
    return self;
}

- (void)windowDidResignKey:(NSNotification *)notification {
    (void)notification;
    [_view clearControl];
}

- (void)windowDidResize:(NSNotification *)notification {
    (void)notification;
    [self updateTerminalSize];
}

- (void)updateTerminalSize {
    if (_pty.master < 0) return;
    NSSize size = _scroll.contentSize;
    CGFloat cw = [@"M" sizeWithAttributes:@{NSFontAttributeName: _view.font}].width;
    CGFloat ch = [_view.layoutManager defaultLineHeightForFont:_view.font];
    struct winsize ws = {
        .ws_row = (unsigned short)MAX(4, MIN(500, (size.height - 16) / MAX(1, ch))),
        .ws_col = (unsigned short)MAX(20, MIN(500, (size.width - 30) / MAX(1, cw))),
    };
    (void)ioctl(_pty.master, TIOCSWINSZ, &ws);
}

- (void)tick {
    if (_pty.master < 0) return;
    ConsoleOnce(FyConsoleTick);
    if (++_ticks % 60 == 0 && !LocalAquaAccount()) { [self close]; return; }
    bool present;
    bool done = ConsolePoll(&_pty, _buffer, &_poll, &present);
    if (present) {
        const BOOL pin = NSMaxY(_scroll.documentVisibleRect) >= NSHeight(_view.bounds) - 8;
        NSString *text = ConsoleString(_buffer);
        if (text.length) ConsoleOnce(FyConsoleTextBegin);
        if (ConsoleSetText(_view.textStorage, text, _attributes)) {
            if (pin) [_view scrollRangeToVisible:NSMakeRange(text.length, 0)];
            [_view setNeedsDisplayInRect:_view.visibleRect];
            if (text.length) ConsoleOnce(FyConsoleTextEnd);
        }
    }
    if (done) {
        ConsoleOnce(FyConsoleEOF);
        ConsoleStop(&_pty);
        [_timer invalidate];
        _timer = nil;
        _status.stringValue = @"命令进程已结束。关闭并重新打开窗口即可重试。";
    }
}

- (void)showWindow:(id)sender {
    if (!_buffer) {
        _ticks = 0;
        _poll = (ConsolePollState){0};
        _buffer = calloc(1, sizeof *_buffer);
        if (_buffer && LocalAquaAccount() &&
            ConsoleStart(&_pty, NSHomeDirectory().fileSystemRepresentation, NSUserName().UTF8String)) {
            ConsoleOnce(FyConsoleStarted);
            _status.stringValue = @"本机 zsh　关闭窗口会结束本次会话。";
            [self updateTerminalSize];
            __weak FydetabConsoleController *weakSelf = self;
            _timer = [NSTimer scheduledTimerWithTimeInterval:1.0 / 30 repeats:YES block:^(NSTimer *timer) {
                (void)timer;
                [weakSelf tick];
            }];
        } else {
            ConsoleOnce(FyConsoleFailed);
            _status.stringValue = @"无法启动本机命令进程。";
        }
    }
    [super showWindow:sender];
    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:_view];
    ConsoleOnce(FyConsoleOrdered);
}

- (void)teardown {
    [_view clearControl];
    [_timer invalidate];
    _timer = nil;
    ConsoleStop(&_pty);
    _view.string = @"";
    if (_buffer) {
        memset_s(_buffer, sizeof *_buffer, 0, sizeof *_buffer);
        free(_buffer);
        _buffer = NULL;
    }
}

- (void)shut:(NSNotification *)note { (void)note; [self close]; [self teardown]; }

- (void)windowWillClose:(NSNotification *)note {
    (void)note;
    [self teardown];
}
@end

static FydetabConsoleController *gLocalConsole;

void FydetabShowLocalConsole(void) {
    if (![NSThread isMainThread] || !LocalAquaAccount()) return;
    ConsoleOnce(FyConsoleRequest);
    if (!gLocalConsole) gLocalConsole = [FydetabConsoleController new];
    if (!gLocalConsole) { ConsoleOnce(FyConsoleFailed); return; }
    ConsoleOnce(FyConsoleConstructed);
    [gLocalConsole showWindow:nil];
}

void FydetabCloseLocalConsole(void) {
    if (![NSThread isMainThread] || !gLocalConsole) return;
    [gLocalConsole close];
    [gLocalConsole teardown];
}
#endif
