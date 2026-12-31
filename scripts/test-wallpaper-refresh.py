#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the landscape wallpaper migration without opening an Aqua session."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
src = (root / "desktop/Fydetab.m").read_text()


def span(begin, end):
    start = src.index(begin)
    return src[start:src.index(end, start)]


# Reuse the Aqua harness's virtual screens, file URLs, clock and preferences.
code = r'''
#include "mocks.h"
static int helperMain(int argc, const char *argv[]) { abort(); }
static NSDictionary *options;
static BOOL changeDuringRead, changeAfterWrite;
@interface ProbeWorkspace : NSWorkspace
@end
@implementation ProbeWorkspace
- (MockURL *)desktopImageURLForScreen:(NSScreen *)screen {
    if (changeDuringRead && getImageCalls) current=[MockURL fileURLWithPath:customPath];
    return [super desktopImageURLForScreen:screen];
}
- (BOOL)setDesktopImageURL:(MockURL *)url forScreen:(NSScreen *)screen options:(NSDictionary *)opts error:(id)e {
    options=opts;
    BOOL ok=[super setDesktopImageURL:url forScreen:screen options:@{} error:e];
    if (changeAfterWrite) current=[MockURL fileURLWithPath:customPath];
    return ok;
}
@end
#define NSWorkspace ProbeWorkspace
'''
code += span("static NSString *const SystemStaticWallpaper", "static const OSType Signature")
code += span("static BOOL activeSession(", "static BOOL agentPresent(")
code += span("static NSString *systemImage(", "// Use the native dialog event")
code += span("enum { SetOK", "static const uint64_t MenuDiagEmpty")
code += span("static int wallpaper(", "static void after(")
code += r'''
static void reset(void) {
    owner=uidReal=501;
    imageCalls=getImageCalls=0; options=nil;
    secondScreen=systemStaticMissing=switchedOnRead=didFail=NO;
    changeAfterWrite=changeDuringRead=NO;
    current=[MockURL fileURLWithPath:boardPath];
    preferences=[@{Previous:originalPath, AlreadyTried:@YES} mutableCopy];
    screenScale=2; frameSize=NSMakeSize(1280,800);
}
static void fit(void) {
    assert(options.count==2);
    assert([options[NSWorkspaceDesktopImageScalingKey] isEqual:@(NSImageScaleProportionallyUpOrDown)]);
    assert([options[NSWorkspaceDesktopImageAllowClippingKey] isEqual:@NO]);
    assert([lastSet.path isEqual:boardPath] && [preferences[Previous] isEqual:originalPath]);
}
int main(void) { @autoreleasepool {
    for(int scale=1;scale<=2;scale++) {
        reset(); screenScale=scale; frameSize=NSMakeSize(2560/scale,1600/scale);
        assert(wallpaper(YES,NO)==Confirmed && imageCalls==1);
        fit();
        assert(wallpaper(YES,NO)==Confirmed && imageCalls==1);
        assert(wallpaper(NO,YES)==Confirmed && imageCalls==2 && !options.count);
        assert([current.path isEqual:originalPath]);
        assert(wallpaper(YES,NO)==Kept && imageCalls==2);
    }
    for (int mode=0;mode<9;mode++) {
        reset();
        switch (mode) {
            case 0: frameSize=NSMakeSize(800,1280); break;
            case 1: frameSize=NSMakeSize(1280,720); break;
            case 2: secondScreen=YES; break;
            case 3: current=[MockURL fileURLWithPath:customPath]; break;
            case 4: current.host=@"remote"; break;
            case 5: systemStaticMissing=YES; break;
            case 6: switchedOnRead=YES; break;
            case 7: changeDuringRead=YES; break;
            case 8: current=nil; break;
        }
        wallpaper(YES,NO);
        assert(!imageCalls && preferences.count==2);
    }
    reset(); didFail=YES;
    assert(wallpaper(YES,NO)==Kept && imageCalls==1 && preferences.count==2);
    didFail=NO;
    assert(wallpaper(YES,NO)==Confirmed && imageCalls==2);
    fit();
    reset(); changeAfterWrite=YES;
    assert(wallpaper(YES,NO)==Personal && imageCalls==1 && preferences.count==2);
    assert(wallpaper(YES,NO)==Personal && imageCalls==1);
    reset(); [preferences removeAllObjects]; current=[MockURL fileURLWithPath:originalPath];
    assert(wallpaper(YES,NO)==Confirmed && imageCalls==1);
    fit();
    assert(wallpaper(YES,NO)==Confirmed && imageCalls==1);
    puts("PASS ASan/UBSan landscape wallpaper: proportional fit, migration, restore, competing edits, retry");
}}
'''
with tempfile.TemporaryDirectory(prefix="fydetab-wallpaper-") as directory:
    exe = Path(directory) / "test"
    subprocess.run(["clang", "-fobjc-arc", "-fblocks", "-O1", "-Wall", "-Werror",
                    "-Wno-unused-function", "-Wno-unused-variable", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", "-I", root/"tests/desktop", "-I", root/"desktop",
                    "-x", "objective-c", "-", "-framework", "Foundation", "-o", exe],
                   input=code, text=True, check=True)
    subprocess.run([exe], cwd=directory, check=True)
