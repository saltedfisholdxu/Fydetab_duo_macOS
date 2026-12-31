#!/usr/bin/env python3
"""Host only. Never enters NSApplication, sends events, changes settings or opens a PTY."""
from pathlib import Path
import plistlib
import runpy
import sys
import subprocess
import tempfile

from fydetab_desktop import (AGENT, APP, BOOTFIX_DAEMON, BT_SKIP_AUTO, BT_SKIP_BOOT, FRAMEWORKS,
                              IMAGE, INFO, MAC, MENUBAR_FALLBACK, MENUBAR_FF, MODES, RES, WIFI,
                              build, frameworks, validate)

ROOT = Path(__file__).resolve().parents[1]
TEST = r'''
#include <assert.h>
#define main boardAppMain
#import "Fydetab.m"
#undef main
int main(void) {
 @autoreleasepool {
    assert(!fyde_session(NULL,501,501));
    const char *good = "fydetab-usb=5 fyde-ui=1";
    assert(fyde_session(good,501,501));
    assert(fyde_session(" kernel=1\tfyde-ui=1 \tfydetab-usb=5    ",501,501));
    assert(!fyde_session(good,0,0));
    assert(!fyde_session(good,501,0));
    assert(!fyde_session(good,501,502));
    const char *bad[] = {"", " ", "fyde-ui=1", "fyde-ui=1 not-fydetab-usb=5", "fydetab-usb=5",
      "fydetab-usb=5 fyde-ui=01", "fydetab-usb=5 fyde-ui=10", "fydetab-usb=5 fyde-ui",
      "fydetab-usb=5 fyde-ui=1 fyde-ui=1", "fyde-ui=0 fydetab-usb=5 fyde-ui=1",
      "fydetab-usb=5 fyde-ui=1 fydetab-usb=50", "fydetab-usb=5 xfyde-ui=1",
      "fydetab-usb=5 fyde-ui=1=0", "fydetab-usb=5 fyde-ui=1\n", "fydetab-usb=5 fyde-ui=1 fyde-ui"};
    for (unsigned i=0;i<sizeof bad/sizeof *bad;i++) assert(!fyde_session(bad[i],501,501));
    for (unsigned state=0; state<65536; ++state) for (unsigned flags=0; flags<4; ++flags) {
      uint16_t changed=fyde_observe(state,flags&1,flags&2);
      assert((changed & 24u)==flags*8u);
      assert(((state ^ changed)&~24u)==0);
    }
    for (int i=0;i<16;i++)
      assert(fyde_repair_menu(i&1,i&2,i&4,i&8)==(i==1));
    for (unsigned a=0;a<6;++a)
      assert(fyde_repair_menu(true,false,false,a)==(a<FyMenuMaxAttempts));
    for (int i=0;i<64;i++) {
      bool autoRun=i&1, done=i&2, same=i&4, original=i&8, restore=i&16, canRestore=i&32;
      FyBackdropAction a=fyde_backdrop(autoRun,done,same,original,restore,canRestore);
      if (restore) assert(a==(!autoRun && canRestore ? FyRestore : FyKeep));
      else if (same || (autoRun && (!original || done))) assert(a==FyKeep);
      else assert(a==FyInstall);
    }
    assert(!systemImage(nil));
    assert(!systemImage([NSURL fileURLWithPath:@"/Users/me/Pictures/test.jpg"]));
    assert(!systemImage([NSURL fileURLWithPath:@"/System/Library/Desktop Pictures2/fake.jpg"]));
    assert(!systemImage([NSURL fileURLWithPath:@"/System/Library/Desktop Pictures/../../../Users/me/test.jpg"]));
    assert(!systemImage([NSURL URLWithString:@"https://example.invalid/test.jpg"]));
    assert(systemImage([NSURL fileURLWithPath:@"/System/Library/Desktop Pictures/test.heic"]));
    assert(systemImage([NSURL fileURLWithPath:@"/System/Library/CoreServices/DefaultDesktop.heic"]));
    for (NSString *leaf in @[@"DefaultAerial.heic",@"DefaultAerial.jpg",@"Golden Gate.mov"]) {
        NSString *path = [@"/System/Library/Wallpapers/.default/" stringByAppendingString:leaf];
        assert([systemImage([NSURL fileURLWithPath:path]) isEqual:path]);
    }
    for (NSString *path in @[@"/System/Library/CoreServices/DefaultDesktop.heic2",
                             @"/System/Library/Wallpapers/.default-backup/mine.jpg",
                             @"/System/Library/Wallpapers/.default/../other.jpg",
                             @"/Users/me/Wallpapers/.default/photo.jpg",
                             @"/System/Library/Wallpapers/other.jpg"])
        assert(!systemImage([NSURL fileURLWithPath:path]));
    assert(!systemImage([NSURL URLWithString:@"file://example.invalid/System/Library/CoreServices/DefaultDesktop.heic"]));
    NSAppleEventDescriptor *request = shutdownDialog();
    assert(request && request.eventClass==kCoreEventClass && request.eventID==kAEShowShutdownDialog);
    NSAppleEventDescriptor *recipient = [request attributeDescriptorForKeyword:keyAddressAttr];
    assert(recipient.descriptorType==typeProcessSerialNumber);
    ProcessSerialNumber expected = {0,kSystemProcess};
    assert(recipient.data.length==sizeof expected && !memcmp(recipient.data.bytes,&expected,sizeof expected));
    puts("PASS desktop session, menu and wallpaper policy, 262144 observation combinations and native shutdown dialog descriptor (not sent)");
 }
 return 0;
}
'''


def reject(files, path, mode=None, blob=None):
    changed = dict(files)
    old = files[path]
    if mode is None and blob is None:
        del changed[path]
    else:
        changed[path] = (old[0] if mode is None else mode, old[1] if blob is None else blob)
    try:
        validate(changed)
    except (ValueError, plistlib.InvalidFileException):
        return
    raise AssertionError(f"accepted malformed desktop payload {path}")


# Compile the actual status queue against in-process replacements only. The
# bounded log must keep later power activity even after repeated menu opens.
def check_status(program, wd):
    assert program.count("enqueueStatus(_bits);") == 1
    begin = program.index("static void sendStatus(")
    end = program.index("// NSWorkspace can wait", begin)
    source = wd / "status.m"
    binary = wd / "status"
    source.write_text(r'''
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <assert.h>
static unsigned matched, released, sent, logged, diagSent, traces, stages, widgets, widgetStates, widgetLogs;
static uint16_t records[16];
static uint64_t diagRecords[4];
static io_service_t mockService(mach_port_t where, const char *name) {
    assert(where==kIOMainPortDefault && !strcmp(name,"FydetabEthernetController"));
    return ++matched == 1 ? IO_OBJECT_NULL : 71;
}
static kern_return_t mockRelease(io_service_t port) {
    assert(port == 71);
    released++;
    return kIOReturnSuccess;
}
static kern_return_t mockSet(io_service_t port, CFStringRef key, CFTypeRef n) {
    assert(port == 71 && CFGetTypeID(n) == CFNumberGetTypeID());
    if (CFEqual(key, CFSTR("FydetabConsoleStage"))) {
        int32_t stage = -1;
        assert(CFNumberGetValue(n, kCFNumberSInt32Type, &stage) && stage == 9);
        ++stages;
        return kIOReturnSuccess;
    }
    if (CFEqual(key, CFSTR("FydetabWidgetLog"))) {
        int32_t word;
        assert(CFNumberGetValue(n, kCFNumberSInt32Type, &word) && word == 0xa020);
        ++widgetLogs;
        return kIOReturnSuccess;
    }
    if (CFEqual(key, CFSTR("FydetabWidgetState"))) {
        int32_t state = -1;
        assert(CFNumberGetValue(n, kCFNumberSInt32Type, &state) && state == 0x7b6d);
        ++widgetStates;
        return kIOReturnSuccess;
    }
    if (CFEqual(key, CFSTR("FydetabWidgetTrace"))) {
        int32_t trace = -1;
        assert(CFNumberGetValue(n, kCFNumberSInt32Type, &trace) && trace == 0x40007);
        ++widgets;
        return kIOReturnSuccess;
    }
    if (CFEqual(key, CFSTR("FydetabMenuTrace"))) {
        int32_t trace = -1;
        assert(CFNumberGetValue(n, kCFNumberSInt32Type, &trace) && trace == 0x61a00071);
        ++traces;
        return kIOReturnSuccess;
    }
    if (CFEqual(key, CFSTR("FydetabMenuDiag"))) {
        int64_t val = -1;
        assert(CFNumberGetValue(n, kCFNumberSInt64Type, &val));
        assert(val >= 0 && val <= 0x00ffffffffffffffLL);
        if (diagSent < 4) diagRecords[diagSent++] = (uint64_t)val;
        return kIOReturnSuccess;
    }
    assert(CFEqual(key,CFSTR("FydetabDesktopStatus")));
    int32_t word = -1;
    assert(CFNumberGetValue(n,kCFNumberSInt32Type,&word));
    assert(word>=0 && word<=65535);
    if (++sent == 1) return kIOReturnNotReady;
    if (logged < 16) records[logged++]=word;
    return kIOReturnSuccess;
}
#define IOServiceMatching(x) (x)
#define IOServiceGetMatchingService(a,b) mockService((a),(b))
#define IOObjectRelease(x) mockRelease(x)
#define IORegistryEntrySetCFProperty(a,b,c) mockSet((a),(b),(c))
''' + program[begin:end] + r'''
int main(void) {
    @autoreleasepool {
        const uint16_t boot = 7;
        for(unsigned i=0;i<64;++i) enqueueStatus(boot);
        for(unsigned i=0;i<64;++i) enqueueStatus(boot | 24);
        enqueueStatus(boot);
        enqueueStatus(boot | (1<<14));
        enqueueStatus(boot | (1<<14) | (1<<15));
        enqueueStatus(UINT16_MAX);
        enqueueMenuDiag(0x004e0000ff000371ULL);
        enqueueMenuDiag(0x004e0000ff000371ULL);
        enqueueMenuDiag(0x0000000000000371ULL);
        enqueueMenuTrace(0x61a00071);
        enqueueDesktopNumber(CFSTR("FydetabWidgetTrace"), 0x40007);
        // Manual probe, Photos registered, all four fixed paths reached stage 5.
        enqueueDesktopNumber(CFSTR("FydetabWidgetState"), 0x7b6d);
        enqueueDesktopNumber(CFSTR("FydetabWidgetLog"), 0xa020);
        FydetabConsoleNote(9);
        FydetabConsoleNote(15);
        dispatch_sync(statusQueue(), ^{});
        printf("status matches=%u release=%u sent=%u logged=%u diag=%u last=%u\n",
                matched,released,sent,logged,diagSent,records[logged-1]);
        const uint16_t expected[]={7,31,7,16391,49159,65535};
        if (logged!=6 || diagSent!=2 || diagRecords[0]!=0x004e0000ff000371ULL || diagRecords[1]!=0x0000000000000371ULL ||
            matched!=15 || released!=14 || widgetLogs!=1 || widgets!=1 || widgetStates!=1 || stages!=1 || traces!=1 || sent!=7 || memcmp(records,expected,sizeof expected)) return 1;
        puts("PASS serial desktop state + 56-bit menu-diag, retry on lookup and delivery failure, preserve changes after 128 reports");
    }
    return 0;
}
''')
    subprocess.run(["clang", "-Wall", "-Wextra", "-Werror", "-fobjc-arc", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", source, "-framework", "Foundation", "-framework", "CoreFoundation",
                    "-framework", "IOKit", "-o", binary], check=True)
    imports = subprocess.check_output(["nm", "-u", binary], text=True)
    assert not any(prefix in imports for prefix in ("_IOService","_IORegistry","_IOObject","_AESend"))
    subprocess.run([binary], check=True)


def main():
    program = (ROOT / "desktop/Fydetab.m").read_text()
    for forbidden in ("kAEShutDown", "kAERestart", "kAEReallyLogOut", "/sbin/shutdown",
                      "/sbin/reboot", "kickstart -k", "CGEventTapCreate", "setPersistentDomain"):
        assert forbidden not in program, forbidden
    assert program.count("AESendMessage(") == 1
    for f in ("FydetabShowWifi", "FydetabShowLocalConsole"):
        assert "[NSApp activate]; " + f + "();" in program
    assert "if (observed || restore)" in program
    assert "rc == Confirmed || (restore && rc == SetOK)" in program
    assert "if (_requesting || !activeSession()) return;" in program
    assert "kAEShowShutdownDialog" in program and "kEventHotKeyPressed" in program
    assert 'kVK_ANSI_P,kVK_ANSI_S' in program and 'controlKey|optionKey' in program
    assert "kCGDesktopWindowLevelKey" in program and ".ignoresMouseEvents = YES;" in program
    assert "applicationShouldTerminate:" in program and "return NSTerminateNow;" in program
    assert "FydetabCloseLocalConsole();" in program
    assert "org.fydetabduo.menubar-fallback" in program and "/tmp/fydetab-menu-diag.txt" in program
    assert "fyde_session(args,getuid(),geteuid())" in program[program.index("int main("):]
    tools = runpy.run_path(str(ROOT / "scripts/build-macos-metal-and-addon.py"))
    wifi = ROOT / "package/FydetabWifi/tools"
    with tempfile.TemporaryDirectory(prefix="fydetab-desktop-") as tmp:
        wd = Path(tmp)
        check_status(program, wd)
        subprocess.run([sys.executable, "-B", ROOT / "tests/desktop/test-aqua.py"], check=True)
        src = wd / "test.m"
        src.write_text(TEST)
        subprocess.run(["clang","-Wall","-Wextra","-Werror","-Wno-deprecated-declarations",
                        "-O1","-fobjc-arc","-fsanitize=address,undefined","-fno-sanitize-recover=all",
                        "-I",ROOT/"desktop","-I",wifi,src,ROOT/"desktop/LocalConsole.m",
                        ROOT/"desktop/BoardControls.m",wifi/"WifiPanel.m",
                        "-lutil",*frameworks([*FRAMEWORKS,"AppKit","CoreGraphics","Carbon","QuartzCore",
                                               "CoreAudio","AudioToolbox"]),
                        "-o",wd/"test"],check=True)
        subprocess.run([wd/"test"],check=True)
        sdk = subprocess.check_output(["xcrun","--show-sdk-path"],text=True).strip()
        entries, hashes = build(ROOT,wd,sdk,tools["codesign_4k"])
        assert len(hashes)==len(set(hashes.values()))==2
        files = {p:(mode,data) for p,mode,data in entries}
        assert len(files)==len(entries)==11 and set(files)==MODES.keys()
        validate(files)
        fallback = plistlib.loads(files[MENUBAR_FALLBACK][1])
        assert fallback.get("ProgramArguments") == ["/System/Library/CoreServices/MenuBarAgent.app/Contents/MacOS/MenuBarAgent"]
        assert fallback.get("ProcessType") == "Interactive" and "POSIXSpawnType" not in fallback
        assert fallback["LimitLoadToSessionType"] == "Aqua"
        assert fallback["MachServices"] == {"com.apple.MenuBarAgent.systemservices": True}
        assert not fallback.get("KeepAlive") and not fallback.get("RunAtLoad")
        # Simulate the actual XNU addon parent walk on a fresh Data template.
        # Its first delimiter search starts at byte 17, even for firmlinked paths.
        def fresh_install(name):
            path = ("/" + name).encode("ascii")
            known = {b"/Library", b"/Applications", b"/private/etc", b"/Library/Preferences", b"/Library/LaunchDaemons"}
            for i in range(len(b"/private/var/ngpu"),len(path)):
                if path[i] == 47:
                    parent = path[:i]
                    if parent.rsplit(b"/",1)[0] not in known:
                        return False
                    known.add(parent)
            return path.rsplit(b"/",1)[0] in known
        assert not fresh_install("Library/Fydetab/fydetab-wifi")
        for name in files:
            assert fresh_install(name), name
        for p in (AGENT,MAC,INFO,IMAGE,RES,WIFI,MENUBAR_FALLBACK,MENUBAR_FF,BOOTFIX_DAEMON,BT_SKIP_AUTO,BT_SKIP_BOOT):
            reject(files,p)
            reject(files,p,mode=0o777)
        for p,k,v in ((AGENT,"KeepAlive",True), (AGENT,"LimitLoadToSessionType","LoginWindow"),
                      (AGENT,"ProgramArguments",["/usr/bin/false"]), (AGENT,"UserName","root"),
                      (INFO,"LSUIElement",False),
                      (MENUBAR_FF,"MenuBarQFA",{"Enabled":False}),
                      (MENUBAR_FALLBACK,"Label","com.apple.MenuBarAgent"),
                      (BOOTFIX_DAEMON,"KeepAlive",True)):
            reject(files,p,blob=plistlib.dumps({**plistlib.loads(files[p][1]),k:v}))
        reject(files,BT_SKIP_AUTO,blob=b"wrong")
        reject(files,BT_SKIP_BOOT,blob=b"wrong")
        reject(files,IMAGE,blob=b"\xff\xd8junk\xff\xd9")
        for marker in (b"FydetabWidgetState", b"FydetabWidgetTrace", b"FydetabWidgetLog", b"FydetabWeatherState", b"timelines",
                       b"-NSWindowAllowsDeepBackingStores", b"-NSViewUseViewBackingStore", b"-StartupAction", b"Grass"):
            reject(files,MAC,blob=files[MAC][1].replace(marker,b"X" * len(marker)))
        reject(files,MAC,blob=files[WIFI][1])
        reject(files,WIFI,blob=files[MAC][1])
        for k in (APP, WIFI):
            subprocess.run(["codesign","--verify","--strict",wd/"desktop"/k],check=True)
        dims=subprocess.check_output(["sips","-g","pixelWidth","-g","pixelHeight",wd/"desktop"/IMAGE],text=True)
        assert "pixelHeight: 2560" in dims and "pixelWidth: 1600" in dims
        print("PASS two 4K-signed board programs, JPEG 1600x2560, Aqua-only launch policy, 44 malformed payloads rejected")


if __name__ == "__main__":
    main()
