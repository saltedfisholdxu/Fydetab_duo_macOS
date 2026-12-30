#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host regression for the macOS texture swizzle patch. No Metal device or pixel data."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

DEVICE = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", DEVICE.parent))
PLUGIN = Path(os.environ.get("MALIMETAL_ROOT", WORK / "refs/Ken-u-MaliMetal")) / "metal-plugin"
METAL = Path(os.environ.get("M2V", "/Volumes/UnixnuWork/malimetal/m2v")) / "crates/metal2vulkan/src/metal"
PATCH = DEVICE / "patches/malimetal/0001-macos-texture-swizzle.patch"
FRONT = "frontend/NativeBridgeMetalFrontend.mm"
BRIDGE = "bridge/NativeMetalObjects.rs"
HEADER = "frontend/bridge/NativeMetalObjects.h"


def section(src, start, end):
    at = src.index(start)
    return src[at:src.index(end, at)]


def frontend_test(src):
    helpers = section(src, "static_assert(sizeof(NmbTextureDescriptor)", "static bool textureDescriptor(")
    return r'''
#import <Metal/Metal.h>
#include "frontend/bridge/NativeMetalObjects.h"
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstring>
static const char *process;
#define getprogname() process
static int logs[2];
static void forwardConsole(const char *line) {
    int view = strstr(line, "texture-swizzle view ") != nullptr;
    assert(view || strstr(line, "texture-swizzle descriptor "));
    assert(strstr(line, "fmt=1 255x32 rgba=0,0,0,0"));
    ++logs[view];
}
''' + helpers + r'''
int main(int argc, char **argv) {
    assert(argc == 3);
    process = argv[1];
    const auto id = packedSwizzle(MTLTextureSwizzleChannelsDefault);
    assert(id == 0x105040302ull && packedSwizzle(unpackedSwizzle(0)) == id);
    for (unsigned r=0; r<6; ++r) for (unsigned g=0; g<6; ++g)
    for (unsigned b=0; b<6; ++b) for (unsigned a=0; a<6; ++a) {
        const auto s = MTLTextureSwizzleChannelsMake((MTLTextureSwizzle)r, (MTLTextureSwizzle)g,
                                                    (MTLTextureSwizzle)b, (MTLTextureSwizzle)a);
        const auto packed = packedSwizzle(s);
        assert(packed == ((1ull<<32) | r | (g<<8) | (b<<16) | (a<<24)));
        const auto answer = unpackedSwizzle(packed);
        assert(answer.red==r && answer.green==g && answer.blue==b && answer.alpha==a);
    }
    for (int i=0; i<2; ++i) {
        noteSwizzle(i,1,255,32,id);
        noteSwizzle(i,1,255,32,0);
        assert(logs[i] == 0);
        for (int j=0; j<40; ++j) noteSwizzle(i,1,255,32,1ull<<32);
        assert(logs[i] == atoi(argv[2]));
    }
}
'''


def bridge_test(src):
    # Run the bridge conversion and view dispatch with the local M2V enum.
    # Only the error sink and GPU texture are stand-ins.
    metal = (METAL / "mod.rs").read_text()
    enums = (METAL / "generated.rs").read_text()
    start = enums.rindex("metal_enum!", 0, enums.index('TextureSwizzle = "MTLTextureSwizzle"'))
    return "\n".join([
        "mod error { pub type Error = (); } mod metal { pub fn unknown(_: &str, _: u32) {} }",
        section(metal, "macro_rules! metal_enum", "/// Defines one Metal `NS_OPTIONS`"),
        section(enums[start:], "metal_enum!", "\nmetal_enum!"),
        "#[derive(Clone, Copy, Debug, PartialEq, Eq)]",
        section(metal, "pub struct TextureSwizzleChannels", "    /// Whether every channel") + "}",
        section(src, "fn raw<T:", "fn options("),
        section(src, "fn guard<T>", "fn get_mut<"),
        section(src, "#[repr(C)]\npub struct NmbTextureDescriptor", "fn texture_descriptor("),
        section(src, '#[unsafe(no_mangle)]\npub extern "C" fn nmb_texture_new_view(', '/// `setPurgeableState:`'),
        r'''
fn set_error(_: String) {}
type PixelFormat = u32;
type TextureType = u32;
type Range = std::ops::Range<u64>;
#[derive(Clone, Copy)]
struct Texture(TextureSwizzleChannels);
impl Texture {
    fn new_texture_view(&self, _: u32) -> Result<Self, ()> { Ok(*self) }
    fn new_texture_view_with_levels_slices(&self, _: u32, _: u32, l: Range, s: Range) -> Result<Self, ()> {
        assert_eq!((l,s), (2..5, 1..3));
        Ok(*self)
    }
    fn new_texture_view_with_swizzle(&self, _: u32, _: u32, l: Range, s: Range, c: TextureSwizzleChannels) -> Result<Self, ()> {
        assert_eq!((l,s), (2..5, 1..3));
        Ok(Texture(c))
    }
}
fn main() {
    let id = TextureSwizzleChannels::DEFAULT;
    assert_eq!(swizzle_packed(id), 0x105040302);
    assert_eq!(swizzle_of(0).unwrap(), None);
    let mut parent = NmbTexture(Texture(swizzle_of(1<<32).unwrap().unwrap()));
    let (l,s) = ([2,3],[1,2]);
    for whole in [true, false] {
        let result = nmb_texture_new_view(&mut parent, 1, 2, l.as_ptr(), s.as_ptr(), whole);
        assert!(!result.is_null());
        assert_eq!(unsafe { Box::from_raw(result) }.0.0, parent.0.0);
    }
    let mut view = |word, l: *const u64| nmb_texture_new_view_swizzle(&mut parent, 1, 2, l, s.as_ptr(), word);
    for r in 0..6u64 { for g in 0..6 { for b in 0..6 { for a in 0..6 {
        let word = (1<<32) | r | (g<<8) | (b<<16) | (a<<24);
        let result = view(word,l.as_ptr());
        assert!(!result.is_null());
        let c = unsafe { Box::from_raw(result) }.0.0;
        assert_eq!([c.red,c.green,c.blue,c.alpha].map(|v| v.as_raw() as u64), [r,g,b,a]);
        assert_eq!(swizzle_packed(c),word);
    }}}}
    for word in [1, 2<<32, (1<<32)|6, (1<<32)|(255<<24)] { assert!(view(word,l.as_ptr()).is_null()); }
    assert!(view(1<<32,std::ptr::null()).is_null());
    assert!(view(1<<32,[u64::MAX,1].as_ptr()).is_null());
}
'''])


def main():
    with tempfile.TemporaryDirectory(prefix="test-metal-swizzle-") as tmp:
        root = Path(tmp)
        for name in (FRONT, HEADER, BRIDGE):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PLUGIN / name, root / name)
        subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", PATCH], cwd=root, check=True)
        front, bridge = (root / FRONT).read_text(), (root / BRIDGE).read_text()
        for text, token in ((front, "packedSwizzle(d.swizzle)"), (front, "nmb_texture_new_view_swizzle(_handle,"),
                            (bridge, "out.swizzle = swizzle;"), (bridge, "swizzle: swizzle_packed(t.swizzle())")):
            if token not in text:
                raise RuntimeError(f"Missing swizzle wiring: {token}")
        (root / "host.mm").write_text(frontend_test(front))
        (root / "host.rs").write_text(bridge_test(bridge))
        subprocess.run(["xcrun", "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "host.mm",
                        "-framework", "Metal", "-framework", "Foundation", "-o", "frontend-test"], cwd=root, check=True)
        for process, cap in (("WindowServer", "6"), ("SecurityAgent", "6"), ("loginwindow", "0"), ("other", "0")):
            subprocess.run([root / "frontend-test", process, cap], check=True)
        subprocess.run(["rustc", "--edition=2024", "host.rs", "-o", "bridge-test"], cwd=root, check=True)
        subprocess.run([root / "bridge-test"], check=True)
    print("PASS: 1296 mappings in Metal SDK and Rust, omitted vs explicit zero, view dispatch, bounds, log limits")


if __name__ == "__main__":
    main()
