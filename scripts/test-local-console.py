#!/usr/bin/env python3
"""Offline local console checks. No GUI, login executable or interactive shell is launched."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FLAGS = ["-target", "arm64-apple-macos15.0", "-fobjc-arc", "-Wall", "-Wextra", "-Werror"]
LINK = ["-framework", "AppKit", "-framework", "CoreGraphics", "-framework", "QuartzCore", "-lutil"]

FAKE = r"""
#include <assert.h>
#include <signal.h>
#include <sys/wait.h>
#include <stdio.h>
#include <stdlib.h>
#include <termios.h>
#include <unistd.h>
#include <string.h>
static void interrupted(int signal) {
    (void)signal;
    (void)write(1, "INT\n", 4);
}
int main(int argc, char **argv) {
    assert(argc == 1 && !strcmp(argv[0], "fixture"));
    assert(!getenv("HISTFILE") && !getenv("SSH_AUTH_SOCK") && !getenv("ZDOTDIR"));
    assert(isatty(0) && isatty(1) && isatty(2) && tcgetpgrp(0) == getpgrp() && getsid(0) == getpid());
    struct termios attrs;
    assert(tcgetattr(0, &attrs) == 0);
    // Check the PTY allocation defaults before our fixture changes echo.
    assert((attrs.c_lflag & ISIG) && attrs.c_cc[VINTR] == 3);
    attrs.c_lflag |= ICANON | ISIG;
    attrs.c_lflag &= ~(ECHO | ECHONL);
    assert(tcsetattr(0, TCSANOW, &attrs) == 0);
    signal(SIGHUP, SIG_IGN);
    signal(SIGINT, interrupted);
    (void)write(1, "READY\n", 6);
    char line[32];
    ssize_t count = read(0, line, sizeof line);
    if (count == 2 && line[0] == 'Q') {
        char bulk[4096];
        memset(bulk, 'f', sizeof bulk);
        for (int i=0; i<64; ++i) {
            size_t sent = 0;
            while (sent < sizeof bulk) {
                ssize_t n = write(1, bulk + sent, sizeof bulk - sent);
                if (n <= 0) return 2;
                sent += (size_t)n;
            }
        }
        const char tail[] = "\nDONE-末行\n";
        assert(write(1, tail, sizeof tail-1) == sizeof tail-1);
        return 0;
    }
    if (count == 2 && line[0] == 'J') {
        // Give a long-running job its own foreground process group. This
        // fixture acts like an interactive shell, waiting in the background.
        signal(SIGTTOU, SIG_IGN);
        pid_t job = fork();
        assert(job >= 0);
        if (!job) {
            alarm(8);
            signal(SIGINT, SIG_DFL);
            assert(setpgid(0, 0) == 0);
            assert(tcsetpgrp(0, getpgrp()) == 0 && tcgetpgrp(0) == getpid());
            assert(write(1, "RUNNING\n", 8) == 8);
            while (1) pause();
        }
        int status;
        assert(waitpid(job, &status, 0) == job);
        assert(WIFSIGNALED(status) && WTERMSIG(status) == SIGINT);
        assert(tcsetpgrp(0, getpgrp()) == 0 && tcgetpgrp(0) == getpid());
        assert(write(1, "RESUME\n", 7) == 7);
        assert(read(0, line, sizeof line) == 3 && !memcmp(line, "Cc\n", 3));
        assert(write(1, "NEXT\n", 5) == 5);
        return 0;
    }
    assert(count == 4 && !memcmp(line, "xyz\n", 4));
    (void)write(1, "ACK\n", 4);
    while (1) pause();
}
"""

HARNESS = r"""
#define FYDETAB_CONSOLE_OFFLINE 1
#import "LocalConsole.m"
#include <assert.h>
#import <Carbon/Carbon.h>
#import <IOKit/hidsystem/IOLLEvent.h>
// Run the real key handlers on an offline responder without a WindowServer.
@interface OfflineView : NSObject
@property (nonatomic, weak) id firstResponder;
@property (nonatomic, strong) NSMenu *testMenu;
@property (nonatomic, getter=isKeyWindow) BOOL keyWindow;
- (OfflineView *)window;
@end
@implementation OfflineView
- (OfflineView *)window { return self; }
- (void)flagsChanged:(NSEvent *)event { (void)event; }
- (BOOL)resignFirstResponder { self.firstResponder = nil; return YES; }
- (BOOL)makeFirstResponder:(id)view { self.firstResponder = view; return YES; }
- (NSMenu *)menuForEvent:(NSEvent *)event { (void)event; return self.testMenu; }
- (BOOL)performKeyEquivalent:(NSEvent *)event { (void)event; return NO; }
@end
/* TEXT_RESPONDER */
static NSEvent *key(NSEventModifierFlags flags, unsigned short code, NSString *text, NSString *plain) {
    return [NSEvent keyEventWithType:NSEventTypeKeyDown location:NSZeroPoint
        modifierFlags:flags timestamp:1 windowNumber:0 context:nil characters:text
        charactersIgnoringModifiers:plain isARepeat:NO keyCode:code];
}

static NSEvent *flagsChanged(NSEventModifierFlags flags, unsigned short code) {
    return [NSEvent keyEventWithType:NSEventTypeFlagsChanged location:NSZeroPoint
        modifierFlags:flags timestamp:1 windowNumber:0 context:nil characters:@""
        charactersIgnoringModifiers:@"" isARepeat:NO keyCode:code];
}

static void checkModifierEdges(void) {
    FydetabConsoleText *view = [FydetabConsoleText new];
    view.firstResponder = view;
    view.keyWindow = YES;
    NSMutableData *sent = [NSMutableData data];
    view.writeBytes = ^(const void *bytes, size_t length) { [sent appendBytes:bytes length:length]; };
    NSEvent *letter = key(0, kVK_ANSI_C, @"c", @"c");
    NSEvent *down = flagsChanged(NX_DEVICELCTLKEYMASK, kVK_Control);
    NSEvent *up = flagsChanged(0, kVK_Control);
    [view flagsChanged:down];
    [view keyDown:letter];
    assert(sent.length == 1 && *(const uint8_t *)sent.bytes == 3);
    [view flagsChanged:up];
    [view keyDown:letter];
    [view flagsChanged:flagsChanged(NX_DEVICERCTLKEYMASK, kVK_RightControl)];
    assert([view performKeyEquivalent:letter]);
    [view flagsChanged:flagsChanged(0, kVK_RightControl)];
    [view flagsChanged:down];
    [view flagsChanged:up];
    [view keyDown:letter];
    [view flagsChanged:down];
    assert([view resignFirstResponder]);
    view.firstResponder = view;
    [view keyDown:letter];
    [view flagsChanged:down];
    view.keyWindow = NO;
    [view keyDown:letter];
    [view flagsChanged:down];
    view.keyWindow = YES;
    [view keyDown:letter];
    [view flagsChanged:down];
    [view keyDown:key(0, kVK_ANSI_D, @"d", @"d")];
    [view keyDown:letter];
    // A translated layout is authoritative even if the physical switch is C.
    [view flagsChanged:down];
    [view keyDown:key(0, kVK_ANSI_C, @"j", @"j")];
    [view flagsChanged:up];
    for (NSNumber *mask in @[@(NX_DEVICELCMDKEYMASK), @(NX_DEVICERCMDKEYMASK),
                             @(NSEventModifierFlagCommand), @(NSEventModifierFlagCommand|NSEventModifierFlagControl)]) {
        [view flagsChanged:down];
        NSEvent *copy = key(mask.unsignedIntegerValue, kVK_ANSI_C, @"c", @"c");
        assert(![view performKeyEquivalent:copy]);
        [view keyDown:copy];
        [view flagsChanged:up];
    }
    const char expected[] = "\003c\003ccccdcj";
    assert(sent.length == sizeof expected-1 && !memcmp(sent.bytes, expected, sent.length));
    puts("PASS focused Ctrl edges, missing key flags, release, responder/window changes, layout, plain C and both Command keys");
}

static void checkLocalMenu(void) {
    FydetabConsoleText *view = [FydetabConsoleText new];
    view.firstResponder = view;
    view.keyWindow = YES;
    NSMutableData *sent = [NSMutableData data];
    view.writeBytes = ^(const void *bytes, size_t length) { [sent appendBytes:bytes length:length]; };
    NSEvent *letter = key(0, kVK_ANSI_C, @"c", @"c");
    NSEvent *down = flagsChanged(NSEventModifierFlagControl, kVK_Control);
    // Both normal and missing flags must result in exactly one ETX.
    [view flagsChanged:down];
    assert([view performKeyEquivalent:key(NX_DEVICELCTLKEYMASK, kVK_ANSI_C, @"\003", @"c")]);
    [view keyDown:letter];
    [view flagsChanged:down];
    [view keyDown:letter];
    [view keyDown:letter];
    [view flagsChanged:down];
    [view clearControl]; // windowDidResignKey, even if the text view stays first responder
    [view keyDown:letter];
    view.firstResponder = nil;
    [view flagsChanged:down];
    view.firstResponder = view;
    [view keyDown:letter];
    [view flagsChanged:down];
    [view keyDown:key(NSEventModifierFlagOption, kVK_ANSI_C, @"ç", @"c")];
    const char expected[] = "\003c\003cccç";
    assert(sent.length == sizeof expected-1 && !memcmp(sent.bytes, expected, sent.length));
    [sent setLength:0];
    NSMenu *empty = [view menuForEvent:letter];
    assert(empty.numberOfItems == 1);
    view.testMenu = [[NSMenu alloc] initWithTitle:@""];
    [view.testMenu addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    for (int i=0; i<3; ++i) {
        NSMenu *combined = [view menuForEvent:letter];
        assert(combined != view.testMenu && combined.numberOfItems == 3 && view.testMenu.numberOfItems == 1);
        NSMenuItem *item = [combined itemAtIndex:0];
        assert([item.title isEqualToString:@"中断当前命令"] && item.target == view);
        assert(item.action == @selector(interrupt:) && !item.keyEquivalent.length);
        assert([combined itemAtIndex:1].isSeparatorItem && [combined itemAtIndex:2].action == @selector(copy:));
        assert([[combined itemAtIndex:2].keyEquivalent isEqualToString:@"c"]);
    }
    [view flagsChanged:down];
    view.firstResponder = nil;
    [view interrupt:nil];
    assert(view.firstResponder == view);
    [view keyDown:letter];
    assert(sent.length == 2 && !memcmp(sent.bytes, "\003c", 2));
    assert(!NSApp);
    puts("PASS no sticky Control, Option+C, preserved Copy menu, local button focus and exactly one interrupt");
}

static void checkKeys(void) {
    FydetabConsoleText *view = [FydetabConsoleText new];
    NSMutableData *sent = [NSMutableData data];
    view.writeBytes = ^(const void *bytes, size_t length) { [sent appendBytes:bytes length:length]; };
    NSEvent *control = key(NSEventModifierFlagControl, kVK_ANSI_C, @"C", @"");
    [view keyDown:control];
    assert(sent.length == 1 && *(const uint8_t *)sent.bytes == 3);
    [sent setLength:0];
    assert(![view performKeyEquivalent:control]); // not focused
    view.firstResponder = view;
    assert([view performKeyEquivalent:control]);
    [view keyDown:key(NX_DEVICELCTLKEYMASK, kVK_ANSI_C, @"C", @"C")];
    [view keyDown:key(NX_DEVICERCTLKEYMASK, kVK_ANSI_C, @"", @"")];
    [view keyDown:key(NSEventModifierFlagControl, kVK_ANSI_C, @"\003", @"c")];
    [view keyDown:key(NSEventModifierFlagControl, kVK_ANSI_C, @"中", @"中")];
    [view keyDown:key(NSEventModifierFlagControl, kVK_ANSI_D, @"d", @"d")];
    NSEvent *copy = key(NSEventModifierFlagCommand, kVK_ANSI_C, @"c", @"c");
    assert(![view performKeyEquivalent:copy]);
    [view keyDown:copy];
    [view keyDown:key(NSEventModifierFlagCommand|NSEventModifierFlagControl, kVK_ANSI_C, @"c", @"c")];
    [view keyDown:key(NSEventModifierFlagShift, kVK_ANSI_C, @"C", @"C")];
    [view keyDown:key(0, kVK_ANSI_C, @"c", @"c")];
    [view keyDown:key(0, kVK_RightArrow, @"\uf703", @"\uf703")];
    const char expected[] = "\003\003\003\003\003\004Cc\033[C";
    assert(sent.length == sizeof expected-1 && !memcmp(sent.bytes, expected, sent.length));
    [sent setLength:0];
    view.keyWindow = YES;
    NSEvent *stop = key(NSEventModifierFlagCommand, kVK_ANSI_Period, @".", @".");
    assert([view performKeyEquivalent:stop]);
    [view keyDown:key(NX_DEVICELCMDKEYMASK, kVK_ANSI_Period, @".", @".")];
    [view keyDown:key(0, kVK_ANSI_Period, @".", @".")];
    for (NSNumber *extra in @[@(NSEventModifierFlagOption), @(NSEventModifierFlagShift),
                              @(NSEventModifierFlagControl), @(NX_DEVICERCTLKEYMASK)]) {
        NSEvent *other = key(NSEventModifierFlagCommand|extra.unsignedIntegerValue, kVK_ANSI_Period, @".", @".");
        assert(![view performKeyEquivalent:other]);
        [view keyDown:other];
    }
    assert(![view performKeyEquivalent:key(NSEventModifierFlagCommand, kVK_ANSI_Period, @"v", @"v")]);
    view.keyWindow = NO;
    assert(![view performKeyEquivalent:stop]);
    view.keyWindow = YES;
    view.firstResponder = nil;
    assert(![view performKeyEquivalent:stop]);
    assert(sent.length == 3 && !memcmp(sent.bytes, "\003\003.", 3));
    puts("PASS focused Ctrl+C shortcut, empty/translated input, left/right Ctrl, Cmd+C passthrough, plain C/c and arrow");
}
static unsigned seen;
void FydetabConsoleNote(unsigned stage) {
    assert(stage < 15 && !(seen & (1u << stage)));
    seen |= 1u << stage;
}
static void feed(ConsoleBuffer *b, const char *text) {
    for (size_t i = 0; text[i]; ++i) ConsoleByte(b, (uint8_t)text[i]);
}
static void expect(LocalPTY *pty, ConsoleBuffer *b, NSString *marker) {
    for (int i = 0; i < 400; ++i) {
        @autoreleasepool {
            (void)ConsoleRead(pty, b);
            if ([ConsoleString(b) containsString:marker]) return;
        }
        usleep(10000);
    }
    assert(!"fixture did not send expected marker");
}
int main(int argc, char **argv) {
    assert(argc == 3);
    @autoreleasepool {
        checkKeys();
        checkModifierEdges();
        checkLocalMenu();
        // CoreGraphics may decline to supply a bitmap. Don't claim an 8-bit
        // result just because the backing layer asked for one.
        assert(ConsoleDepthStage(0) == FyConsoleDepthUnknown);
        assert(ConsoleDepthStage(8) == FyConsoleDepth8);
        assert(ConsoleDepthStage(16) == FyConsoleDepthWide);
        assert(ConsoleDepthStage(32) == FyConsoleDepthWide);
        NSMutableAttributedString *storage = [[NSMutableAttributedString alloc] initWithString:@""];
        NSDictionary *attrs = @{@"fixture": @17};
        assert(!ConsoleSetText(storage, @"", attrs));
        assert(ConsoleSetText(storage, @"中😀", attrs));
        [storage addAttribute:@"keep" value:@1 range:NSMakeRange(0, 1)];
        assert(ConsoleSetText(storage, @"中😀 more", attrs));
        assert([storage attribute:@"keep" atIndex:0 effectiveRange:NULL]);
        assert([[storage attribute:@"fixture" atIndex:3 effectiveRange:NULL] isEqual:@17]);
        assert(!ConsoleSetText(storage, @"中😀 more", attrs));
        assert(ConsoleSetText(storage, @"中😁", attrs));
        assert([storage.string isEqualToString:@"中😁"]);
        assert(ConsoleSetText(storage, @"e\u0301", attrs));
        assert(ConsoleSetText(storage, @"\u00e9x", attrs));
        assert([storage.string isEqualToString:@"\u00e9x"] && storage.length == 2);
        assert(ConsoleSetText(storage, @"", attrs) && storage.length == 0);
        puts("PASS console attributed append, UTF-16 rewrite, clear, dedup and depth classification");
        CFDictionaryRef s = (__bridge CFDictionaryRef)@{(__bridge NSString *)kCGSessionUserIDKey: @501,
            (__bridge NSString *)kCGSessionOnConsoleKey: @YES, (__bridge NSString *)kCGSessionLoginDoneKey: @YES};
        assert(ConsoleAllowed(501, 501, 20, 20, s));
        assert(!ConsoleAllowed(0, 0, 20, 20, s));
        assert(!ConsoleAllowed(501, 0, 20, 20, s));
        assert(!ConsoleAllowed(501, 501, 20, 0, s));
        assert(!ConsoleAllowed(502, 502, 20, 20, s));
        assert(!ConsoleAllowed(501, 501, 20, 20, NULL));
        assert(!ConsoleAllowed(501, 501, 20, 20, (__bridge CFDictionaryRef)@{}));
        ConsoleBuffer *b = calloc(1, sizeof(*b));
        assert(b);
        feed(b, "a\033[31m中😀\033[0m\033]52;c;hidden\007\033Pignored\033\\");
        assert([ConsoleString(b) isEqualToString:@"a中😀"]);
        feed(b, "\rZ\033[K\nA\bB");
        assert([ConsoleString(b) isEqualToString:@"Z\nB"]);
        feed(b, "\033[2J\xe4\xb8");
        assert(!b->end && b->more == 1);
        feed(b, "\xad\xe0\x80\x80\xed\xa0\x80\xf4\x90\x80\x80\xe4!");
        assert([ConsoleString(b) isEqualToString:@"中����!"]);
        feed(b, "\033[2J");
        for (unsigned i = 0; i < ConsoleCapacity * 6; ++i) ConsoleByte(b, 'x');
        assert(b->end <= ConsoleCapacity && b->end == b->cursor);
        for (unsigned i = 0; i < ConsoleCapacity; ++i) feed(b, "a\n");
        assert(b->end <= ConsoleCapacity && b->line == b->end);
        uint32_t random = 19;
        for (unsigned i = 0; i < 700000; ++i) {
            random = random * 1664525u + 1013904223u;
            ConsoleByte(b, (uint8_t)(random >> 24));
            assert(b->line <= b->cursor && b->cursor <= b->end && b->end <= ConsoleCapacity);
        }
        puts("PASS account policy, split Unicode / ANSI, invalid scalars, bounded scrollback and byte streams");
        // A duplicated writer can keep producing bytes after the direct
        // child has exited. Keep a small bounded drain window, then stop.
        int fd[2];
        assert(!pipe(fd) && fcntl(fd[0], F_SETFL, O_NONBLOCK)==0);
        pid_t owned = fork();
        assert(owned >= 0);
        if (!owned) _exit(0);
        assert(waitpid(owned, NULL, 0)==owned);
        LocalPTY late={fd[0],owned};
        ConsolePollState finishing={};
        bool present=false;
        assert(write(fd[1],"tail",4)==4);
        memset(b,0,sizeof *b);
        assert(ConsolePoll(&late,b,&finishing,&present));
        assert(present && late.child == -1 && !ConsoleWrite(&late,"x",1));
        assert([ConsoleString(b) isEqualToString:@"tail"]);
        ConsoleStop(&late);
        close(fd[1]);
        for (int round = 0; round < 6; ++round) {
            memset(b, 0, sizeof(*b));
            LocalPTY pty = {-1, -1};
            assert(ConsoleStart(&pty, argv[2], "fixture", argv[1]));
            assert(!ConsoleStart(&pty, argv[2], "fixture", argv[1]));
            pid_t own = pty.child;
            expect(&pty, b, @"READY");
            assert(!ConsoleWrite(&pty, "x", 65));
            if (!round) {
                assert(ConsoleWrite(&pty, "xyz\n", 4));
                expect(&pty, b, @"ACK");
                assert(![ConsoleString(b) containsString:@"xyz"]);
                assert(ConsoleWrite(&pty, "\003", 1));
                expect(&pty, b, @"INT");
            } else if (round >= 2) {
                assert(ConsoleWrite(&pty, "J\n", 2));
                expect(&pty, b, @"RUNNING");
                FydetabConsoleText *view = [FydetabConsoleText new];
                view.firstResponder = view;
                view.writeBytes = ^(const void *bytes, size_t length) {
                    assert(ConsoleWrite(&pty, bytes, length));
                };
                view.keyWindow = YES;
                if (round == 2) {
                    assert([view performKeyEquivalent:key(NSEventModifierFlagControl, kVK_ANSI_C, @"C", @"")]);
                } else if (round == 3) {
                    [view flagsChanged:flagsChanged(NX_DEVICERCTLKEYMASK, kVK_RightControl)];
                    [view keyDown:key(0, kVK_ANSI_C, @"c", @"c")];
                    [view flagsChanged:flagsChanged(0, kVK_RightControl)];
                } else if (round == 5) {
                    assert([view performKeyEquivalent:key(NSEventModifierFlagCommand,kVK_ANSI_Period,@".",@".")]);
                } else {
                    NSMenuItem *item = [[view menuForEvent:key(0,kVK_ANSI_C,@"c",@"c")] itemAtIndex:0];
                    assert(item.action == @selector(interrupt:) && item.target == view);
                    [view interrupt:item];
                }
                expect(&pty, b, @"RESUME");
                assert(![ConsoleString(b) containsString:@"INT"]);
                [view keyDown:key(NSEventModifierFlagShift, kVK_ANSI_C, @"C", @"C")];
                [view keyDown:key(0, kVK_ANSI_C, @"c", @"c")];
                [view keyDown:key(0, kVK_Return, @"\r", @"\r")];
                expect(&pty, b, @"NEXT");
                printf("PASS real PTY %s terminates foreground job with SIGINT, shell survives and receives next line\n",
                       round == 2 ? "Ctrl+C" : round == 3 ? "split Control edge" : round == 5 ? "Command-period" : "menu/button action");
            } else {
                assert(ConsoleWrite(&pty, "Q\n", 2));
                ConsolePollState poll = {};
                bool finished=false, displayed=false;
                for (int i=0;i<2000 && !finished;++i) {
                    bool changed=false;
                    finished = ConsolePoll(&pty,b,&poll,&changed);
                    if (changed) displayed = [ConsoleString(b) containsString:@"DONE-末行"];
                    if (!finished) usleep(1000);
                }
                assert(finished && displayed && b->end<=ConsoleCapacity);
                puts("PASS PTY burst 256 KiB including final UTF-8 line and post-exit writer");
            }
            ConsoleStop(&pty);
            ConsoleStop(&pty);
            assert(!ConsoleWrite(&pty, "x", 1));
            assert(waitpid(own, NULL, WNOHANG) == -1 && errno == ECHILD);
        }
        assert(seen == (1u << FyConsoleReceived));
        free(b);
        puts("PASS fake PTY foreground group, echo off, Ctrl+C, forced cleanup and normal exit");
    }
}
"""


# Compile the real XNU helper against just current_proc/proc_getpid/printf.
# Race four callers for every slot, then try more eligible processes.
PTY_PROBE = r"""
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/types.h>

typedef struct mock_proc { char p_name[65]; pid_t pid; } *proc_t;
static _Thread_local proc_t caller;
static proc_t current_proc(void) { return caller; }
static pid_t proc_getpid(proc_t p) { return p->pid; }
enum { BASE = 700, SLOTS = 8, THREADS = 32 };
static atomic_uint arrived, emitted[SLOTS];
static void report(const char *fmt, const char *name, int pid) {
    assert(!strcmp(fmt, "fydetab: pty-data %s[%d]\n"));
    assert(pid == caller->pid && pid >= BASE && pid < BASE + SLOTS);
    assert(!strcmp(name, caller->p_name));
    assert(atomic_fetch_add(&emitted[pid - BASE], 1) == 0);
}
#define printf report
/* XNU_HELPER */
#undef printf

static void *hammer(void *arg) {
    caller = arg;
    atomic_fetch_add(&arrived, 1);
    while (atomic_load(&arrived) < THREADS) sched_yield();
    for (int i = 0; i < 1024; ++i) fydetab_pty_ready();
    return NULL;
}

int main(void) {
    struct mock_proc p = {"", 999};
    caller = &p;
    const char *denied[] = {"", "Termina", "TerminalX", "terminal", "FydetabHelper", "login", "zsh"};
    for (unsigned i = 0; i < sizeof denied / sizeof *denied; ++i) {
        strcpy(p.p_name, denied[i]);
        fydetab_pty_ready();
    }
    memset(p.p_name, 'x', sizeof p.p_name);
    memcpy(p.p_name, "Terminal", 8);  // not NUL-terminated
    fydetab_pty_ready();
    strcpy(p.p_name, "Fydetab");
    for (p.pid = -1; p.pid <= 0; ++p.pid) fydetab_pty_ready();

    struct mock_proc tasks[SLOTS];
    pthread_t threads[THREADS];
    for (int i = 0; i < SLOTS; ++i) {
        tasks[i].pid = BASE + i;
        strcpy(tasks[i].p_name, i % 2 ? "Fydetab" : "Terminal");
    }
    for (int i = 0; i < THREADS; ++i)
        assert(!pthread_create(&threads[i], NULL, hammer, &tasks[i % SLOTS]));
    for (int i = 0; i < THREADS; ++i) assert(!pthread_join(threads[i], NULL));
    for (int i = 0; i < SLOTS; ++i) assert(atomic_load(&emitted[i]) == 1);
    for (p.pid = BASE + SLOTS; p.pid < BASE + 128; ++p.pid) fydetab_pty_ready();
    for (p.pid = BASE; p.pid < BASE + SLOTS; ++p.pid) fydetab_pty_ready();
    return 0;
}
"""


def check_pty_probe(d):
    patches = ROOT / "patches/xnu-12377"
    name = "44-fydetab-pty-ready.patch"
    assert name in (patches / "series").read_text().splitlines()
    patch = (patches / name).read_text()
    assert patch.count("+++ ") == 1 and "+++ b/bsd/kern/tty_dev.c" in patch
    # Reconstruct only new-side hunk lines, with the original context.
    source = "\n".join(line[1:] for line in patch.splitlines()
                       if line.startswith((" ", "+")) and not line.startswith("+++ "))
    pre, read = source.split("ptcread(dev_t dev, struct uio *uio, int flag)")
    helper = pre[pre.index("static __attribute__((noinline)) void"):pre.index("__private_extern__ int")]
    assert helper.count("fydetab_pty_ready(void)") == 1
    # The original ptcread loop breaks for cc <= 0. No control/EOF
    # path can set the flag or log from inside the tty lock.
    read = " ".join(read.split())
    assert "int error = 0, cc; bool fyde_payload = false;" in read
    assert read.count("fyde_payload") == 3 and read.count("fydetab_pty_ready") == 1
    assert read.endswith("break; } error = uiomove(buf, cc, uio); fyde_payload = (error == 0); } "
                         "(*linesw[tp->t_line].l_start)(tp); out: tty_unlock(tp); "
                         "if (fyde_payload && !error) { fydetab_pty_ready(); } return error; }")
    (d / "probe.c").write_text(PTY_PROBE.replace("/* XNU_HELPER */", helper))
    subprocess.run(["clang", "-std=c11", "-O1", "-pthread", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    d / "probe.c", "-o", d / "probe"], check=True)
    subprocess.run([d / "probe"], check=True, timeout=15)
    print("PASS XNU PTY payload after unlock, PID/name filter, 32 concurrent readers and 8 slots", flush=True)


def main():
    src = ROOT / "desktop/LocalConsole.m"
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        check_pty_probe(d)
        # Production build is linked but never run. The test executable has
        # only the fixture branch, with the UI entry point compiled out.
        (d / "note.c").write_text("void FydetabConsoleNote(unsigned stage) { (void)stage; }\n")
        subprocess.run(["clang", *FLAGS, "-bundle", src, d / "note.c", *LINK, "-o", d / "console.bundle"], check=True)
        (d / "fake.c").write_text(FAKE)
        source = src.read_text()
        assert 'target:_view action:@selector(interrupt:)' in source
        for selector in ("windowDidResignKey:", "teardown {"):
            assert "[_view clearControl]" in source.split("- (void)" + selector)[1].split("}")[0]
        for forbidden in ("addGlobalMonitorForEvents", "addLocalMonitorForEvents", "CGEventTapCreate"):
            assert forbidden not in source
        responder = source[source.index("@interface FydetabConsoleText"):source.index("- (void)drawRect:")]
        responder += source[source.index("- (BOOL)acceptsFirstResponder"):source.index("@interface FydetabConsoleController")]
        assert responder.count(" : NSTextView") == 1
        (d / "harness.m").write_text(HARNESS.replace("/* TEXT_RESPONDER */",
            responder.replace(" : NSTextView", " : OfflineView")))
        subprocess.run(["clang", "-Wall", "-Wextra", "-Werror", d / "fake.c", "-o", d / "fixture"], check=True)
        subprocess.run(["clang", *FLAGS, "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I", src.parent, d / "harness.m", *LINK, "-o", d / "harness"], check=True)
        assert b"/bin/zsh" not in (d / "harness").read_bytes()
        subprocess.run([d / "harness", d / "fixture", d], check=True, timeout=20)


if __name__ == "__main__":
    main()
