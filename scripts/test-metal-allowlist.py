#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Verify kernel/plugin Metal allowlist parity, constructor/alloc safety, and 0006–0010 m2v runtime tests."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
DEVICE = SCRIPTS.parent
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", DEVICE.parent))
MALIMETAL = Path(os.environ.get("MALIMETAL_ROOT", WORK / "refs/Ken-u-MaliMetal")) / "metal-plugin"
M2V = Path(os.environ.get("M2V", "/Volumes/UnixnuWork/malimetal/m2v"))

REQUIRED_ADDED = {
    "NotificationCenter",
    "MenuBarAgent",
    "Installer Progress",
    "TextInputMenuAgent",
    "CursorUIViewService",
    "com.apple.dock.extra",
    "Mail",
    "Weather",
    "VTDecoderXPCService",
    "Siri AI",
    "avconferenced",
}
FORBIDDEN = {
    "WeatherWidget",
    "WeatherHelper",
    "talagent",
    "talagentd",
    "WidgetRenderer_Default",
    "WidgetRenderer_Activities",
    "ScreenTimeWidgetExtension",
    "Fydetab",
    "TextInputSwitcher",
    "Wallpaper",
    "SecurityPrivacyExtension",
    "Wi-Fi",
    "Bluetooth",
}


def parse_mali_grant(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"kMacOsDefaultGrant\[\]\s*=\s*((?:\s*\"[^\"]*\"\s*)+);", text, re.S)
    assert m, f"kMacOsDefaultGrant not found in {path}"
    joined = "".join(re.findall(r'"([^"]*)"', m.group(1)))
    return [item for item in joined.split(",") if item]


def parse_plugin_client_names(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"new_client\s*=\s*'''(.*?)'''", text, re.S)
    assert m, f"new_client block not found in {path}"
    m2 = re.search(r"static const char \*const names\[\]\s*=\s*\{(.*?)\};", m.group(1), re.S)
    assert m2, f"names[] not found in clientProcess() of {path}"
    return re.findall(r'"([^"]+)"', m2.group(1))


def test_allowlist_parity() -> None:
    mali_list = parse_mali_grant(DEVICE / "package/Mali/Mali.cpp")
    plugin_list = parse_plugin_client_names(DEVICE / "scripts/build-macos-metal-and-addon.py")

    assert len(mali_list) == len(set(mali_list)), f"duplicate entries in Mali.cpp: {mali_list}"
    assert len(plugin_list) == len(set(plugin_list)), f"duplicate entries in plugin names[]: {plugin_list}"

    mali_set = set(mali_list)
    plugin_set = set(plugin_list)
    assert "WindowServer" in mali_set, "WindowServer must be in Mali.cpp kMacOsDefaultGrant"
    assert "WindowServer" not in plugin_set, "WindowServer is handled outside clientProcess()"

    expected_mali = {"WindowServer"} | plugin_set
    only_mali = sorted(mali_set - expected_mali)
    only_plugin = sorted(expected_mali - mali_set)
    assert mali_set == expected_mali, (
        f"allowlist drift between Mali.cpp and build-macos-metal-and-addon.py: "
        f"only_mali={only_mali}, only_plugin={only_plugin}"
    )
    assert REQUIRED_ADDED.issubset(plugin_set), f"missing required clients: {REQUIRED_ADDED - plugin_set}"
    assert not (FORBIDDEN & mali_set), f"forbidden entry in Mali.cpp: {FORBIDDEN & mali_set}"
    assert not (FORBIDDEN & plugin_set), f"forbidden entry in plugin: {FORBIDDEN & plugin_set}"
    print(f"PASS: Mali.cpp ({len(mali_list)}) and plugin clientProcess() ({len(plugin_list)}) 100% aligned")


def test_constructor_and_alloc_safety() -> None:
    """Compile the actual staged bundleLoaded + clientProcess + NativeMaliMetalDevice against real IOGPU."""
    sys.path.insert(0, str(SCRIPTS))
    import importlib.util
    spec = importlib.util.spec_from_file_location("bma", SCRIPTS / "build-macos-metal-and-addon.py")
    bma = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bma)

    sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    with tempfile.TemporaryDirectory(prefix="metal-allowlist-") as td:
        tmp = Path(td)
        staged_plugin = tmp / "NativeMaliMetalPlugin.macos27.mm"
        bma.stage_plugin_macos27(MALIMETAL / "NativeMaliMetalPlugin.mm", staged_plugin)
        src = staged_plugin.read_text(encoding="utf-8")

        def slice_between(a: str, b: str) -> str:
            i = src.index(a)
            return src[i : src.index(b, i)]

        policy_and_ctor = slice_between("static bool skipClientMetal(", "// What the runtime told through")
        # Remove constructor attribute so we invoke bundleLoaded() explicitly per simulated process.
        policy_and_ctor = policy_and_ctor.replace("__attribute__((constructor)) ", "")
        client_fn = slice_between("bool clientProcess() {", "// ---- The display's GPU hand-off.")
        device_impl = slice_between("#if TARGET_OS_OSX\nextern \"C\" void *fydetab_object_dispose", "#if TARGET_OS_OSX\n// Resolve options")

        harness = r'''
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>
#include <string>
#include <vector>

static const char *gProg = "WindowServer";
static const char *mock_progname() { return gProg; }
#define getprogname mock_progname

static int gNarrowCalls = 0;
static int gFaultCalls = 0;
static int gUncaughtSetCalls = 0;
static int gOpenDeviceCalls = 0;
static const char *gTermMetal = nullptr;
static std::vector<std::string> gLogs;

static bool bootArgValue(const char *name, char *out, size_t size) {
    if (gTermMetal && !strcmp(name, "mali-term-metal")) {
        strlcpy(out, gTermMetal, size);
        return true;
    }
    return false;
}
static bool bundleDirectory(char *, size_t) { return false; }
static bool stacksWanted() { return false; }
static void *stackThread(void *) { return nullptr; }
static void narrowMetalLayerFormats() { gNarrowCalls++; }
static void installFaultHandler() { gFaultCalls++; }
static NSUncaughtExceptionHandler *gPreviousHandler = nullptr;
static void uncaughtException(NSException *) {}
static NSUncaughtExceptionHandler *mock_get_uncaught() { return nullptr; }
static void mock_set_uncaught(NSUncaughtExceptionHandler *) { gUncaughtSetCalls++; }
#define NSGetUncaughtExceptionHandler mock_get_uncaught
#define NSSetUncaughtExceptionHandler mock_set_uncaught

static void mlog(const char *fmt, ...) {
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    gLogs.emplace_back(buf);
}

static id openDevice(unsigned port) {
    gOpenDeviceCalls++;
    assert(port != 0);
    return [NSObject new];
}

@interface IOGPUMetalDevice : NSObject
@end
@interface NativeMaliMetalDevice : IOGPUMetalDevice
- (id)initWithAcceleratorPort:(unsigned)port;
@end

bool clientProcess();
''' + policy_and_ctor + client_fn + device_impl + r'''

static void resetCounts() {
    gNarrowCalls = 0;
    gFaultCalls = 0;
    gUncaughtSetCalls = 0;
    gOpenDeviceCalls = 0;
    gLogs.clear();
}

int main(void) { @autoreleasepool {
    // 1. Denied processes (including the 9 Boot #19.4 idle/broken clients removed in #19.5):
    //    bundleLoaded skips ALL side effects including mlog; allocWithZone returns nil.
    for (const char *denied : {"WeatherHelper", "WeatherWidget", "DockHelper", "talagentd", "Problem Reporter", "UnknownHelper",
                               "WidgetRenderer_Default", "WidgetRenderer_Activities",
                               "ScreenTimeWidgetExtension", "Fydetab", "TextInputSwitcher",
                               "Wallpaper", "SecurityPrivacyExtension", "Wi-Fi", "Bluetooth"}) {
        resetCounts();
        gProg = denied;
        bundleLoaded();
        assert(gNarrowCalls == 0 && gFaultCalls == 0 && gUncaughtSetCalls == 0);
        assert(gLogs.empty());  // Even mlog() opens an accelerator connection.

        id d = [[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x1234];
        assert(d == nil && gOpenDeviceCalls == 0);

        // Even bypassing allocWithZone via class_createInstance must dispose cleanly without SIGSEGV!
        id raw = class_createInstance([NativeMaliMetalDevice class], 0);
        assert(raw != nil);
        id d2 = [raw initWithAcceleratorPort:0x1234];
        assert(d2 == nil && gOpenDeviceCalls == 0);
    }

    // 2. Opted-out SecurityAgent and Terminal (default boot-args unset): no side effects.
    for (const char *optedOut : {"SecurityAgent", "Terminal"}) {
        resetCounts();
        gProg = optedOut;
        bundleLoaded();
        assert(gNarrowCalls == 0 && gFaultCalls == 0 && gUncaughtSetCalls == 0);
        assert(gLogs.size() == 1 && gLogs[0].find("opted out of NativeMaliMetal") != std::string::npos);
        assert([[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x1234] == nil);
    }

    // 2b. Terminal opted in with mali-term-metal=1: full init + opens cleanly.
    gTermMetal = "1";
    resetCounts();
    gProg = "Terminal";
    bundleLoaded();
    assert(gNarrowCalls == 1 && gFaultCalls == 1 && gUncaughtSetCalls == 1);
    assert([[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x7777] != nil && gOpenDeviceCalls == 1);
    gTermMetal = nullptr;

    // 3. Allowed loginwindow: narrows formats, skips fault/uncaught handlers, opens device cleanly.
    resetCounts();
    gProg = "loginwindow";
    bundleLoaded();
    assert(gNarrowCalls == 1 && gFaultCalls == 0 && gUncaughtSetCalls == 0);
    id lw = [[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x5555];
    assert(lw != nil && gOpenDeviceCalls == 1);

    // 4. Allowed core clients (including NotificationCenter, MenuBarAgent, Mail, Finder):
    //    full init + zero crash on port==0 or valid port + shell cleanly disposed (no kept array).
    for (const char *ok : {"Weather", "NotificationCenter", "MenuBarAgent", "Installer Progress", "Mail",
                           "VTDecoderXPCService", "TextInputMenuAgent", "CursorUIViewService",
                           "com.apple.dock.extra", "Siri AI", "avconferenced", "Finder"}) {
        resetCounts();
        gProg = ok;
        bundleLoaded();
        assert(gNarrowCalls == 1 && gFaultCalls == 1 && gUncaughtSetCalls == 1);
        assert([[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0] == nil && gOpenDeviceCalls == 0);
        id dev = [[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x7777];
        assert(dev != nil && gOpenDeviceCalls == 1);
    }

    // 5. WindowServer allowed.
    resetCounts();
    gProg = "WindowServer";
    bundleLoaded();
    assert(gNarrowCalls == 1 && gFaultCalls == 1 && gUncaughtSetCalls == 1);
    assert([[NativeMaliMetalDevice alloc] initWithAcceleratorPort:0x9999] != nil && gOpenDeviceCalls == 1);

    puts("PASS: bundleLoaded side-effect guard + allocWithZone/fydetabShellDealloc IOGPU safety (ASan+UBSan)");
} return 0; }
'''
        probe = tmp / "probe_allowlist.mm"
        probe.write_text(harness, encoding="utf-8")
        exe = tmp / "probe_allowlist"
        subprocess.run(
            ["xcrun", "clang++", "-isysroot", sdk, "-std=c++17", "-fobjc-arc", "-O1",
             "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
             "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             str(probe), "-framework", "Foundation", "-framework", "Metal",
             "-F", f"{sdk}/System/Library/PrivateFrameworks", "-framework", "IOGPU",
             "-o", str(exe)],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def test_m2v_0006_to_0010_and_hard_safety_rule_7() -> None:
    """Verify Hard Safety Rule #7 and run m2v-runtime unit tests for 0006–0010 on a temp copy."""
    bridge_sh = (DEVICE / "scripts/build-macos-bridge.sh").read_text(encoding="utf-8")
    for req in ('lto = "fat"', "codegen-units = 1", "tile_reach_capture_enabled",
                "DEFAULT_RUNTIME_STACK_BYTES", "has_compile_stack",
                "0006-macos-private-alias.patch",
                "0007-macos-rk3588-compiler-throttle-and-gpl-feedback.patch",
                "0008-macos-pipeline-progress.patch",
                "0009-macos-linked-displacement.patch",
                "0010-macos-private-targets.patch"):
        assert req in bridge_sh, f"build-macos-bridge.sh missing required guardrail/patch: {req}"

    with tempfile.TemporaryDirectory(prefix="m2v-0007-test-") as td:
        root = Path(td)
        shutil.copytree(M2V / "crates", root / "crates", ignore=shutil.ignore_patterns("target"))
        manifest = (M2V / "Cargo.toml").read_text(encoding="utf-8")
        manifest = manifest.replace('    "crates/metal2vulkan-validation",\n', "")
        (root / "Cargo.toml").write_text(manifest, encoding="utf-8")
        shutil.copyfile(WORK / "cache/malimetal/bridge-out/Cargo.lock", root / "Cargo.lock")

        for pname in ("0006-macos-private-alias.patch",
                      "0007-macos-rk3588-compiler-throttle-and-gpl-feedback.patch",
                      "0008-macos-pipeline-progress.patch",
                      "0009-macos-linked-displacement.patch",
                      "0010-macos-private-targets.patch"):
            subprocess.run(
                ["patch", "-p1", "-F", "0", "-f", "-i", str(DEVICE / "patches/malimetal" / pname)],
                cwd=root, check=True,
            )

        src = root / "crates/metal2vulkan-runtime/src"
        targets = (src / "memory/targets.rs").read_text()
        assert targets.count("#[test]") >= 4, "missing private render target tests"
        texture = (src / "texture.rs").read_text()
        assert texture.count("Start::ZeroTarget") == 2
        assert "shareable: false, purgeable" in texture
        assert "PurgeableState::NonVolatile" in texture
        assert texture.index("release::object(shared.vk(), raw);", texture.index("impl Drop for Image {")) < texture.index("free_target(shared.vk()")
        assert "Start::ZeroTarget" not in (src / "texture/shared.rs").read_text()
        env = dict(
            os.environ,
            CARGO_TARGET_DIR=str(root / "target"),
            CARGO_PROFILE_DEV_DEBUG="0",
            CARGO_INCREMENTAL="0",
        )
        for filt in ("memory::targets::tests",
                     "tests::memory::",
                     "pipeline::creation_log::tests",
                     "exit_guard::fydetab_qos_tests",
                     "pipeline::budget::tests",
                     "pipeline::pool::tests",
                     "device::compiles::tests",
                     "pipeline::predicted::tests",
                     "pipeline::graphics::tests"):
            subprocess.run(
                ["cargo", "+1.98.0", "test", "--offline", "--quiet",
                 "--config", 'source.crates-io.replace-with="rsproxy-sparse"',
                 "--config", 'source.rsproxy-sparse.registry="sparse+https://rsproxy.cn/index/"',
                 "-p", "metal2vulkan-runtime", "--lib", filt],
                cwd=root, env=env, check=True,
            )
        print("PASS: 0006–0010 clean -F 0 apply + metal2vulkan-runtime targets/memory/budget/pool/compiles/predicted/graphics tests")


if __name__ == "__main__":
    test_allowlist_parity()
    test_constructor_and_alloc_safety()
    test_m2v_0006_to_0010_and_hard_safety_rule_7()
