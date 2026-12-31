#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build Fydetab Duo macOS 27.3 (26C5035r) arm64e userland bundles, NGPUADD2 addon, and Owner TrustCache:

  1. NativeMaliMetal.bundle (arm64e-apple-macos27.0):
       - Patched NativeMaliMetalPlugin.mm (IOGPUMetalDevice subclass, IOGPUMetalDeviceShim.h,
         WindowServer render server, CI_ENABLE_MPS=0, CA mask compatibility and opt-in free-wakeup,
         /private/var/tmp/NativeMaliMetal.cache, no iPadOS 17 QC address pokes)
       - Patched NativeBridgeMetalFrontend.mm (0001 read-only IOSurface D-cache flush,
         WindowServer, macOS MTLFeatureSet, fillBaseLimits for IconRendering)
       - RustPacBoundary.c + 7 PAC callback renames in libnative_metal_bridge.a + rust-pac-rewrite.py
       - Tier-1 ARMv8.2-A de-PAC (rewrite-arm64e-pac.py --verify --stats) + 8-byte LINKEDIT audit
       - Embeds arm64e de-PAC'd libvulkan_panfrost.dylib, 4 KiB ad-hoc signed with Apple codesign
  2. Evb10Audio.driver (arm64e-apple-macos27.0):
       - hal/Evb10AudioPlugIn.c + macOS Info.plist (AudioServerPlugIn_SandboxSafe=true)
       - Tier-1 de-PAC + 8-byte LINKEDIT audit + 4 KiB ad-hoc signed
  3. bootshim/apfs_boot_util (arm64, 4 KiB ad-hoc signed)
  4. Packs NGPUADD2 -> <out-dir>/macos-bootshim.addon
     Packs v2 Owner TrustCache (4 sorted CDHashes + 3 IPSW modules) -> <out-dir>/macos-owner-trust.bundle
"""
import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path

from metal_isa import check_metal_isa
from stage_macos_metal import stage as stage_metal
from fydetab_commit_probe import patch_frontend, patch_plugin

DEVICE = Path(__file__).resolve().parents[1]
WORK_ROOT = Path(os.environ.get("FYDETAB_MACOS_WORK", DEVICE.parent)).resolve()
REWRITER = DEVICE / "scripts/rewrite-arm64e-pac.py"

PAC_RENAMES = {
    "_pthread_create": "_nmb_pac_pthread_create",
    "__tlv_atexit": "_nmb_pac_tlv_atexit",
    "_atexit": "_nmb_pac_atexit",
    "___cxa_atexit": "_nmb_pac_cxa_atexit",
    "__dyld_register_func_for_add_image": "_nmb_pac_dyld_register_func_for_add_image",
    "__Unwind_Backtrace": "_nmb_pac_Unwind_Backtrace",
    "_dlsym": "_nmb_pac_dlsym",
}


def pad8(data: bytes) -> bytes:
    return data + bytes(-len(data) % 8)


def run(cmd, **kw):
    return subprocess.run([str(x) for x in cmd], check=True, **kw)


def check_arm64e_macho_and_linkedit(path: Path) -> None:
    data = path.read_bytes()
    magic, cputype, subtype, _, ncmds = struct.unpack_from("<IIIII", data, 0)
    if (magic, cputype, subtype & 0xFFFFFF) != (0xFEEDFACF, 0x0100000C, 2):
        raise SystemExit(f"FATAL: {path} is not arm64e Mach-O ({magic:#x}, {cputype:#x}, {subtype:#x})")
    at = 32
    symoff = stroff = None
    has_fixups = False
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from("<II", data, at)
        if cmd == 0x2:  # LC_SYMTAB
            symoff, _, stroff, _ = struct.unpack_from("<4I", data, at + 8)
        elif cmd == 0x80000034:  # LC_DYLD_CHAINED_FIXUPS
            has_fixups = True
        at += sz
    if not has_fixups:
        raise SystemExit(f"FATAL: {path} missing LC_DYLD_CHAINED_FIXUPS (-Wl,-fixup_chains)")
    if symoff is None or symoff % 8 != 0 or stroff % 8 != 0:
        raise SystemExit(f"FATAL: {path} misaligned LINKEDIT (symoff={symoff}, stroff={stroff})")


def codesign_4k(target: Path, identifier: str, pagesize: int = 4096) -> str:
    run([
        "codesign", "--force", "--sign", "-",
        "--pagesize", str(pagesize),
        "--identifier", identifier,
        str(target),
    ])
    run(["codesign", "--verify", "--strict", str(target)])
    detail = subprocess.run(
        ["codesign", "--display", "--verbose=4", str(target)],
        check=True, capture_output=True, text=True,
    ).stderr
    m_cd = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
    m_pg = re.search(rf"^Page size={pagesize}$", detail, re.M)
    if not m_cd or not m_pg:
        raise SystemExit(f"FATAL: codesign failed to produce {pagesize}B CDHash for {target}:\n{detail}")
    return m_cd.group(1)


def der_read(data: bytes, at: int):
    tag = data[at]
    size = data[at + 1]
    at += 2
    if size & 0x80:
        n = size & 0x7F
        size = int.from_bytes(data[at : at + n], "big")
        at += n
    if at + size > len(data):
        raise SystemExit("DER exceeds input")
    return tag, data[at : at + size], at + size


def unwrap_im4p_v2_trust(raw: bytes, label: str) -> tuple[bytes, int]:
    data = raw
    if data[:1] == b"\x30":
        _, seq, _ = der_read(data, 0)
        fields = []
        at = 0
        while at < len(seq):
            kind, value, at = der_read(seq, at)
            fields.append((kind, value))
        if len(fields) < 4 or fields[0][1] != b"IM4P" or fields[3][0] != 4:
            raise SystemExit(f"{label}: invalid IM4P trustcache")
        data = fields[3][1]
    version, = struct.unpack_from("<I", data, 0)
    count, = struct.unpack_from("<I", data, 20)
    if version != 2 or len(data) != 24 + count * 24:
        raise SystemExit(f"{label}: not a v2 trustcache module (version={version}, len={len(data)}, count={count})")
    return data, count


def valid_darwinboot_trust_bundle(data: bytes) -> bool:
    if len(data) < 8:
        return False
    count, = struct.unpack_from("<I", data, 0)
    if not 0 < count <= 128:
        return False
    for index in range(count):
        start, = struct.unpack_from("<I", data, 4 + 4 * index)
        end = struct.unpack_from("<I", data, 8 + 4 * index)[0] if index + 1 < count else len(data)
        if start < 4 + 4 * count or (start & 3) or end > len(data) or end - start < 24:
            return False
        if struct.unpack_from("<I", data, start)[0] != 2:
            return False
        entries, = struct.unpack_from("<I", data, start + 20)
        if end - start != 24 + entries * 24:
            return False
        for entry in range(entries):
            at = start + 24 + entry * 24
            if not 1 <= data[at + 20] <= 4:
                return False
            if entry and data[at - 24 : at - 4] >= data[at : at + 20]:
                return False
    return True


def find_ipsw_trustcaches(ipsw_path: Path, device_class: str = "k114cap") -> list[tuple[str, str, bytes]]:
    with zipfile.ZipFile(ipsw_path) as zf:
        bm = plistlib.loads(zf.read("BuildManifest.plist"))
        ident = next((bi for bi in bm.get("BuildIdentities", []) if bi.get("Info", {}).get("DeviceClass") == device_class), None)
        if ident is None:
            raise SystemExit(f"DeviceClass {device_class!r} not found in {ipsw_path}")
        manifest = ident["Manifest"]
        out = []
        for comp in ("StaticTrustCache", "Cryptex1,SystemTrustCache", "Cryptex1,AppTrustCache"):
            entry = manifest.get(comp)
            if not entry:
                raise SystemExit(f"Manifest component {comp!r} missing for {device_class}")
            rel = entry["Info"]["Path"]
            out.append((comp, rel, zf.read(rel)))
        return out


def stage_frontend_macos27(src_frontend: Path, patch_0001: Path, dst_frontend: Path) -> None:
    dst_frontend.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_frontend, dst_frontend)
    # Apply Fydetab Duo patch 0001 (read-only IOSurface DC CVAC + wrapped no-copy buffer flush)
    if not patch_0001.is_file():
        raise SystemExit(f"Missing required IOSurface coherency patch: {patch_0001}")
    res = subprocess.run(
        ["patch", "-p3", str(dst_frontend)],
        input=patch_0001.read_bytes(),
        capture_output=True,
    )
    if res.returncode != 0:
        raise SystemExit(f"patch 0001 failed on frontend:\n{res.stdout.decode()}\n{res.stderr.decode()}")

    src = dst_frontend.read_text(encoding="utf-8")

    # 0. macOS 27.2 SDK already declares MTLBindingAccess and MTLLanguageVersion3_1 in Metal headers
    old_lv = 'typedef MTLArgumentAccess MTLBindingAccess;\nstatic const MTLLanguageVersion MTLLanguageVersion3_1 = (MTLLanguageVersion)((3 << 16) | 1);'
    assert old_lv in src, "iPhoneOS 16.5 shim lines missing in frontend"
    src = src.replace(old_lv, '#if !TARGET_OS_OSX\n' + old_lv + '\n#endif', 1)

    # 1. Replace backboardd -> WindowServer
    for old, new in (
        ('"/private/var/mobile/Library/Caches/com.apple.backboardd/m2v/frames.trace"', '"/private/var/tmp/NativeMaliMetal.cache/frames.trace"'),
        ('"/private/var/root/Library/Caches/com.apple.backboardd/m2v/frames.trace"', '"/tmp/m2v-frames.trace"'),
        ('"/private/var/mobile/Library/Caches/com.apple.backboardd/m2v/cpu.profile"', '"/private/var/tmp/NativeMaliMetal.cache/cpu.profile"'),
        ('"/private/var/root/Library/Caches/com.apple.backboardd/m2v/cpu.profile"', '"/tmp/m2v-cpu.profile"'),
        ('static bool isRenderServer() {static const bool renderServer=!strcmp(getprogname(),"backboardd");return renderServer;}',
         'static bool isRenderServer() {static const bool renderServer=!strcmp(getprogname(),"WindowServer");return renderServer;}'),
        ('static const bool gCountsSurfaceUse=!strcmp(getprogname(),"backboardd");',
         'static const bool gCountsSurfaceUse=!strcmp(getprogname(),"WindowServer");'),
        ('gNarrowXR=strcmp(getprogname(),"backboardd")!=0;',
         'gNarrowXR=strcmp(getprogname(),"WindowServer")!=0;'),
    ):
        assert old in src, f"frontend anchor missing: {old}"
        src = src.replace(old, new, 1)

    # 2. Support macOS legacy MTLFeatureSet (10000..10005 -> MTLGPUFamilyMac1/Mac2)
    old_fs = '''- (BOOL)supportsFeatureSet:(MTLFeatureSet)set {
 static const uint8_t families[]={1,2,1,2,3,1,2,3,1,2,3,4,1,2,3,4,5};   // MTLFeatureSet_iOS_GPUFamily1_v1 (0) to iOS_GPUFamily5_v1 (16)
 if((NSUInteger)set>=sizeof families)return NO;
 return [(id<MTLDevice>)self supportsFamily:(MTLGPUFamily)(MTLGPUFamilyApple1+families[set]-1)];
}'''
    new_fs = '''- (BOOL)supportsFeatureSet:(MTLFeatureSet)set {
 static const uint8_t families[]={1,2,1,2,3,1,2,3,1,2,3,4,1,2,3,4,5};   // MTLFeatureSet_iOS_GPUFamily1_v1 (0) to iOS_GPUFamily5_v1 (16)
 const NSUInteger raw=(NSUInteger)set;
 if(raw<sizeof families)return [(id<MTLDevice>)self supportsFamily:(MTLGPUFamily)(MTLGPUFamilyApple1+families[raw]-1)];
#if TARGET_OS_OSX
 if(raw>=10000 && raw<=10004)return [(id<MTLDevice>)self supportsFamily:(MTLGPUFamily)2001];
 if(raw==10005)return [(id<MTLDevice>)self supportsFamily:(MTLGPUFamily)2002];
#endif
 return NO;
}'''
    assert old_fs in src, "supportsFeatureSet anchor missing in frontend"
    src = src.replace(old_fs, new_fs, 1)

    # 3. Port fillBaseLimits(device) so macOS IconRendering reads real max2D texture limits (prevents iconservicesagent OOM loop)
    old_install = 'static void installAnswers(Class cls) {'
    fill_limits_code = '''static void fillBaseLimits(id device) {
 Class base=objc_getClass("_MTLDevice");
 SEL limitsSel=sel_registerName("limits");
 if(!base || !device || ![device isKindOfClass:base] || !class_getInstanceMethod(base,limitsSel))return;
 uint8_t *limits=((uint8_t *(*)(id,SEL))objc_msgSend)(device,limitsSel);
 const ptrdiff_t at=limits-(uint8_t *)(__bridge void *)device;
 const ptrdiff_t instance=(ptrdiff_t)class_getInstanceSize(base);
 if(!limits || at<=0 || at>=instance)return;
 ptrdiff_t end=instance;bool found=false;
 unsigned count=0;Ivar *ivars=class_copyIvarList(base,&count);
 for(unsigned i=0;i<count;i++) {
  const ptrdiff_t offset=ivar_getOffset(ivars[i]);
  if(offset==at)found=true;
  else if(offset>at && offset<end)end=offset;
 }
 free(ivars);
 if(!found || end-at<8)return;
 const size_t size=(size_t)(end-at);
 for(const auto &answer:gAnswers) {
  const char *name=sel_getName(answer.first);
  if(strncmp(name,"max",3) && strncmp(name,"min",3))continue;
  Method own=class_getInstanceMethod(object_getClass(device),answer.first),original=class_getInstanceMethod(base,answer.first);
  if(!own || !original || method_getTypeEncoding(own)[0]!='Q' || method_getNumberOfArguments(original)!=2)continue;
  NSUInteger (*getter)(id,SEL)=(NSUInteger (*)(id,SEL))method_getImplementation(original);
  for(size_t offset=0;offset+4<=size;offset+=4) {
   uint32_t saved;memcpy(&saved,limits+offset,4);
   const uint32_t marker=0x5a17c000u|(uint32_t)(offset&0xfff);
   memcpy(limits+offset,&marker,4);
   const NSUInteger seen=getter(device,answer.first);
   memcpy(limits+offset,&saved,4);
   if((uint32_t)seen!=marker || (seen>>32)!=0)continue;
   bool wide=false;
   if(offset+8<=size) {
    uint32_t next,one=1;memcpy(&next,limits+offset+4,4);
    memcpy(limits+offset,&marker,4);memcpy(limits+offset+4,&one,4);
    wide=(getter(device,answer.first)>>32)==1;
    memcpy(limits+offset,&saved,4);memcpy(limits+offset+4,&next,4);
   }
   const uint64_t value=answer.second;
   if(wide)memcpy(limits+offset,&value,8);
   else {const uint32_t narrow=value>UINT32_MAX?UINT32_MAX:(uint32_t)value;memcpy(limits+offset,&narrow,4);}
   break;
  }
 }
}
static void installAnswers(Class cls) {'''
    assert old_install in src, "installAnswers anchor missing in frontend"
    src = src.replace(old_install, fill_limits_code, 1)

    old_new_dev = ' gDeviceObject=[cls new];'
    new_new_dev = ' gDeviceObject=[cls new];\n fillBaseLimits(gDeviceObject);'
    assert old_new_dev in src, "gDeviceObject=[cls new] anchor missing in frontend"
    src = src.replace(old_new_dev, new_new_dev, 1)

    # 4. Minimal bounded texture/IOSurface telemetry for NotificationCenter (at most 8 tex/heap + 8 iosurf = 16 lines)
    old_nb_heap_impl = '@implementation NBHeap'
    nc_tex_helper = '''// Minimal bounded texture/IOSurface telemetry for NotificationCenter (widget host):
// at most 8 regular/heap textures and 8 IOSurface imports (16 lines total), zero noise for other processes.
static void fydeLogNcTexture(const char *kind, MTLTextureDescriptor *d, IOSurfaceRef surface, NSUInteger plane, bool ok) {
 const char *prog = getprogname();
 if (!prog || strcmp(prog, "NotificationCenter") != 0 || !d) return;
 static std::atomic<uint32_t> counts[2]{};
 auto &slot = counts[surface ? 1 : 0];
 if (slot.load(std::memory_order_relaxed) >= 8) return;
 const uint32_t n = slot.fetch_add(1, std::memory_order_relaxed);
 if (n >= 8) return;
 char line[160];
 if (surface) {
  snprintf(line, sizeof line, "nc-tex#%u %s %lux%lu fmt=%lu use=%#lx swz=%llx sf=%08x pl=%lu/%zu ok=%d",
           n + 1, kind, (unsigned long)d.width, (unsigned long)d.height, (unsigned long)d.pixelFormat,
           (unsigned long)d.usage, (unsigned long long)packedSwizzle(d.swizzle),
           (unsigned)IOSurfaceGetPixelFormat(surface), (unsigned long)plane,
           IOSurfaceGetPlaneCount(surface), ok ? 1 : 0);
 } else {
  snprintf(line, sizeof line, "nc-tex#%u %s %lux%lu fmt=%lu use=%#lx swz=%llx sm=%lu ok=%d",
           n + 1, kind, (unsigned long)d.width, (unsigned long)d.height, (unsigned long)d.pixelFormat,
           (unsigned long)d.usage, (unsigned long long)packedSwizzle(d.swizzle),
           (unsigned long)d.storageMode, ok ? 1 : 0);
 }
 forwardConsole(line);
}
@implementation NBHeap'''
    assert old_nb_heap_impl in src, "@implementation NBHeap anchor missing in frontend"
    src = src.replace(old_nb_heap_impl, nc_tex_helper, 1)

    old_heap_tex = ''' NBTexture *texture=[NBTexture new];texture.handle=handle;nmb_texture_describe(handle,&descriptor);texture.descriptor=descriptor;
 if(isPvrtc(d.pixelFormat))texture.pvrtc=(uint32_t)d.pixelFormat;
 texture.parentHeap=(id<MTLHeap>)self;'''
    new_heap_tex = ''' fydeLogNcTexture("heap",d,nullptr,0,true);
 ''' + old_heap_tex
    assert old_heap_tex in src, "NBHeap texture anchor missing in frontend"
    src = src.replace(old_heap_tex, new_heap_tex, 1)

    old_new_tex = ' NmbTexture *handle=nmb_texture_new(gDevice,&descriptor);noteFormat((uint32_t)descriptor.format,handle!=nullptr);'
    new_new_tex = old_new_tex + '\n fydeLogNcTexture("tex",d,nullptr,0,handle!=nullptr);'
    assert old_new_tex in src, "newTextureWithDescriptor anchor missing in frontend"
    src = src.replace(old_new_tex, new_new_tex, 1)

    old_iosurf_fail = ' if(!texture){refuseSurface(5,surface,d,plane,start-(uintptr_t)base,row);return nil;}'
    new_iosurf_fail = ' if(!texture){fydeLogNcTexture("iosurf",d,surface,plane,false);refuseSurface(5,surface,d,plane,start-(uintptr_t)base,row);return nil;}'
    assert old_iosurf_fail in src, "iosurface fail anchor missing in frontend"
    src = src.replace(old_iosurf_fail, new_iosurf_fail, 1)

    old_iosurf_ok = ' if(gLogTextures)logTexture("iosurface",d,surface,plane,base,start-(uintptr_t)base,row,texture!=nil);'
    new_iosurf_ok = old_iosurf_ok + '\n fydeLogNcTexture("iosurf",d,surface,plane,true);'
    assert old_iosurf_ok in src, "iosurface ok anchor missing in frontend"
    src = src.replace(old_iosurf_ok, new_iosurf_ok, 1)

    dst_frontend.write_text(patch_frontend(src), encoding="utf-8")


def stage_plugin_macos27(src_plugin: Path, dst_plugin: Path) -> None:
    src = src_plugin.read_text(encoding="utf-8")

    # 1. Include IOGPUMetalDeviceShim.h and subclass IOGPUMetalDevice on macOS
    old_iface = '''#include "mali_uapi.h"

@interface _MTLDevice : NSObject
@end
@interface NativeMaliMetalDevice : _MTLDevice
- (id)initWithAcceleratorPort:(unsigned)port;
@end'''
    new_iface = '''#include "mali_uapi.h"
#include <os/log.h>
#include <mach/mach_time.h>
#include <atomic>
#if TARGET_OS_OSX
#include "IOGPUMetalDeviceShim.h"
@interface IOGPUMetalDevice : NSObject
@end
@interface NativeMaliMetalDevice : IOGPUMetalDevice
#else
@interface _MTLDevice : NSObject
@end
@interface NativeMaliMetalDevice : _MTLDevice
#endif
- (id)initWithAcceleratorPort:(unsigned)port;
@end'''
    assert old_iface in src, "interface anchor missing in NativeMaliMetalPlugin.mm"
    src = src.replace(old_iface, new_iface, 1)

    # 2. Replace all "backboardd" runtime checks with "WindowServer"
    src = src.replace('strcmp(getprogname(), "backboardd")', 'strcmp(getprogname(), "WindowServer")')

    # 2b. arm64e macOS SDK uses arm_thread_state64_get_{pc,fp,lr}() instead of raw __pc/__fp/__lr
    for old_ts, new_ts in (
        ('const uint64_t pc = uc->uc_mcontext->__ss.__pc & mask, lr = uc->uc_mcontext->__ss.__lr & mask;\n    uint64_t fp = uc->uc_mcontext->__ss.__fp & mask;',
         'const uint64_t pc = (uint64_t)arm_thread_state64_get_pc(uc->uc_mcontext->__ss) & mask, lr = (uint64_t)arm_thread_state64_get_lr(uc->uc_mcontext->__ss) & mask;\n    uint64_t fp = (uint64_t)arm_thread_state64_get_fp(uc->uc_mcontext->__ss) & mask;'),
        ('pc = (uintptr_t)(state.__pc & 0x7fffffffffull);\n                    fp = (uintptr_t)(state.__fp & 0x7fffffffffull);\n                    lr = (uintptr_t)(state.__lr & 0x7fffffffffull);',
         'pc = (uintptr_t)arm_thread_state64_get_pc(state) & 0x7fffffffffull;\n                    fp = (uintptr_t)arm_thread_state64_get_fp(state) & 0x7fffffffffull;\n                    lr = (uintptr_t)arm_thread_state64_get_lr(state) & 0x7fffffffffull;'),
        ('uintptr_t fp = (uintptr_t)(state.__fp & 0x7fffffffffull);\n            r.chain[r.length++] = (uintptr_t)(state.__pc & 0x7fffffffffull);\n            r.chain[r.length++] = (uintptr_t)(state.__lr & 0x7fffffffffull);',
         'uintptr_t fp = (uintptr_t)arm_thread_state64_get_fp(state) & 0x7fffffffffull;\n            r.chain[r.length++] = (uintptr_t)arm_thread_state64_get_pc(state) & 0x7fffffffffull;\n            r.chain[r.length++] = (uintptr_t)arm_thread_state64_get_lr(state) & 0x7fffffffffull;'),
    ):
        assert old_ts in src, f"arm64e thread_state anchor missing: {old_ts}"
        src = src.replace(old_ts, new_ts, 1)

    # 3. Disable iPadOS 17.7.11 QuartzCore hardcoded-address pokes on macOS 27.3
    old_log_fb = 'void logFramebufferChoice(const char *when) {\n    void *start = dlsym(RTLD_DEFAULT, "CARenderServerStart");'
    new_log_fb = 'void logFramebufferChoice(const char *when) {\n#if TARGET_OS_OSX\n    (void)when;\n    return;\n#endif\n    void *start = dlsym(RTLD_DEFAULT, "CARenderServerStart");'
    assert old_log_fb in src, "logFramebufferChoice anchor missing"
    src = src.replace(old_log_fb, new_log_fb, 1)

    old_clear_fb = 'void clearDeepFramebuffer() {\n    void *start = dlsym(RTLD_DEFAULT, "CARenderServerStart");'
    new_clear_fb = 'void clearDeepFramebuffer() {\n#if TARGET_OS_OSX\n    return;\n#endif\n    void *start = dlsym(RTLD_DEFAULT, "CARenderServerStart");'
    assert old_clear_fb in src, "clearDeepFramebuffer anchor missing"
    src = src.replace(old_clear_fb, new_clear_fb, 1)

    # Use the tested non-Metal login view in all normal profiles. The icon
    # service is a separate experiment. The render server keeps its device.
    # Log the image base in Live Log so a fatal PC can be symbolicated without
    # installing a register-dumping signal handler in the login processes.
    constructor = '__attribute__((constructor)) void bundleLoaded() {'
    login_policy = '''bool bootArgValue(const char *, char *, size_t);
bool clientProcess();

static bool skipClientMetal(const char *prog) {
    if (!prog || !*prog)
        return true;
    char value[16] = {};
    // Terminal defaults to software rendering to avoid Metal shader/pool overhead;
    // mali-term-metal=1 keeps an explicit opt-in path for testing.
    if (!strcmp(prog, "Terminal"))
        return !bootArgValue("mali-term-metal", value, sizeof value) || strcmp(value, "1") != 0;
    if (!strcmp(prog, "SecurityAgent"))
        return !bootArgValue("mali-login-metal", value, sizeof value) || strcmp(value, "1") != 0;
    if (!strcmp(prog, "iconservicesagent"))
        return bootArgValue("mali-icon-metal", value, sizeof value) && !strcmp(value, "0");
    return false;
}

__attribute__((constructor)) void bundleLoaded() {
    const char *prog = getprogname();
    if (skipClientMetal(prog)) {
        if (prog && *prog)
            mlog("metal: b19 %s opted out of NativeMaliMetal", prog);
        return;
    }
    if (!prog || (strcmp(prog, "WindowServer") != 0 && !clientProcess())) {
        // mlog opens the Mali user client itself. An ineligible process
        // must not open that connection merely to announce that it skipped it.
        return;
    }
    if (!strcmp(prog, "iconservicesagent") || !strcmp(prog, "WindowServer"))
        mlog("metal: b19 %s Metal, drop oversized TLS on reset", prog);
    const bool login = !strcmp(getprogname(), "SecurityAgent") || !strcmp(getprogname(), "loginwindow");
    char live[16] = {};
    if ((login || !strcmp(getprogname(), "WindowServer")) &&
        bootArgValue("fydetab-vc-keep", live, sizeof live) && !strcmp(live, "1")) {
        Dl_info image = {};
        if (dladdr(reinterpret_cast<const void *>(&bundleDirectory), &image))
            mlog("metal: NativeMaliMetal base=%p pid=%d rcpc2=off build=b19", image.dli_fbase, getpid());
    }'''
    if src.count(constructor) != 1 or src.count('    installFaultHandler();') != 1:
        raise SystemExit("NativeMaliMetal constructor changed")
    src = src.replace(constructor, login_policy, 1)
    # Avoid the plugin's generic stack sampler and exception-reason logger here too.
    src = src.replace('    installFaultHandler();', '    if (login) return;\n    installFaultHandler();', 1)

    # 4. Update clientProcess() allowlist for macOS 27.3 + mali-plugin-grant override
    old_client = '''bool clientProcess() {
    // Which of the posters is the one on the lock screen depends on the Data volume (a fresh one picks the collections / photos posters, an older
    // one the Aegir and Kaleidoscope ones), so every poster extension of the system gets a device; the idle ones never ask for it.
    static const char *const names[] = {
        "SpringBoard", "PosterBoard", "WidgetRenderer_D", "AegirPoster", "KaleidoscopePoster", "CollectionsPoster", "PhotosPosterProvider", "MercuryPosterExtension",
        "GradientPosterExtension", "EmojiPosterExtension", "ExtragalacticPoster", "HelloPosterExtension",
        "PridePosterExtension", "UnityPosterExtension", "iconservicesagent", "Preferences"};
    for (const char *name : names)
        if (strcmp(getprogname(), name) == 0)
            return true;
    return false;
}'''
    new_client = '''bool clientProcess() {
    const char *prog = getprogname();
    if (skipClientMetal(prog))
        return false;
    char grant[512] = {};
    if (bootArgValue("mali-plugin-grant", grant, sizeof grant) && grant[0]) {
        const size_t progLen = strlen(prog);
        const char *p = grant;
        while (*p) {
            while (*p == ',' || *p == ' ')
                ++p;
            if (!*p)
                break;
            const char *end = p;
            while (*end && *end != ',' && *end != ' ')
                ++end;
            const size_t len = static_cast<size_t>(end - p);
            if ((len == 1 && p[0] == '*') || (len == 3 && memcmp(p, "ALL", 3) == 0))
                return true;
            if (len == progLen && memcmp(p, prog, len) == 0)
                return true;
            if (len == 16 && progLen > 16 && memcmp(p, prog, 16) == 0)
                return true;
            p = end;
        }
    }
    static const char *const names[] = {
        "loginwindow", "Dock", "Finder", "ControlCenter", "NotificationCenter",
        "Setup Assistant", "SystemUIServer", "SystemSettings", "System Settings",
        "WallpaperAgent", "Spotlight", "Terminal", "Safari", "TextEdit",
        "SecurityAgent", "iconservicesagent", "corebrightnessd",
        "MenuBarAgent", "Installer Progress", "TextInputMenuAgent",
        "CursorUIViewService", "com.apple.dock.extra", "Mail",
        "VTDecoderXPCService", "Siri AI", "avconferenced",
        "MTLCompilerService", "com.apple.WebKit.GPU", "com.apple.WebKit.WebContent",
        "WindowManager", "WallpaperImageExtension", "WallpaperVideoExtension",
        "WallpaperAerialsExtension", "Preview", "QuickLookUIService",
        "Activity Monitor", "replayd", "Notes", "Calendar", "Weather", "Maps", "Photos", "Music"
    };
    for (const char *name : names)
        if (strcmp(prog, name) == 0)
            return true;
    return false;
}'''
    assert old_client in src, "clientProcess anchor missing"
    src = src.replace(old_client, new_client, 1)

    # 4b. Report slow non-WindowServer VkPipeline makings (> 5000 ms) so clients are never blind spots
    old_mem_loop = '''        if (timing && timing(text, sizeof text))
            mlog("calls:%s", text);
        sleep(1);
    }
    return nullptr;
}'''
    new_mem_loop = '''        if (timing && timing(text, sizeof text))
            mlog("calls:%s", text);
        if (i == 9 || i == 19 || i == 29 || i == 39) {
            FydeVkSnapshot active{};
            const int32_t count = fyde_vkactive_snapshot(&active, sizeof active);
            for (int32_t k = 0; k < count && k < 4; ++k) {
                const auto &r = active.rows[k];
                if (r.age_ms > 5000)
                    mlog("slow vkpipe active ms=%llu st=%llu p=%llu vs=%u fs=%u fn=%.27s,%.27s",
                         (unsigned long long)r.age_ms, (unsigned long long)r.state,
                         (unsigned long long)r.pipeline, (unsigned)r.vertex_words,
                         (unsigned)r.fragment_words, r.first, r.last);
            }
        }
        sleep(1);
    }
    return nullptr;
}'''
    assert old_mem_loop in src, "memoryThread loop anchor missing"
    src = src.replace(old_mem_loop, new_mem_loop, 1)

    old_open_dev = 'id openDevice(unsigned port) {'
    new_open_dev = '''extern "C" void fyde_vkslow_set_sink(void (*)(const FydeVkActiveRow *, uint64_t, uint64_t, uint32_t));
static void fydetabClientSlowVkPipe(const FydeVkActiveRow *row, uint64_t elapsedMs, uint64_t waitedMs, uint32_t ok) {
    if (!row)
        return;
    mlog("slow vkpipe ms=%llu wall=%llu wait=%llu ok=%u st=%llu p=%llu vs=%u fs=%u fn=%.27s,%.27s",
         (unsigned long long)elapsedMs, (unsigned long long)row->age_ms,
         (unsigned long long)waitedMs, (unsigned)ok,
         (unsigned long long)row->state, (unsigned long long)row->pipeline,
         (unsigned)row->vertex_words, (unsigned)row->fragment_words,
         row->first, row->last);
}

id openDevice(unsigned port) {'''
    assert old_open_dev in src, "openDevice anchor missing"
    src = src.replace(old_open_dev, new_open_dev, 1)

    old_iosurf_comp = '        CFPreferencesSetAppValue(CFSTR("CAEnableIOSurfaceCompression"), kCFBooleanFalse, kCFPreferencesCurrentApplication);'
    new_iosurf_comp = old_iosurf_comp + '\n        if (!server)\n            fyde_vkslow_set_sink(&fydetabClientSlowVkPipe);'
    assert old_iosurf_comp in src, "CAEnableIOSurfaceCompression anchor missing"
    src = src.replace(old_iosurf_comp, new_iosurf_comp, 1)

    # 5. macOS 27.3 env defaults (CI_ENABLE_MPS=0, NATIVE_METAL_SCHED_WAIT, M2V_YCBCR_FILTER=device)
    #    and macOS shader cache path (/private/var/tmp/NativeMaliMetal.cache for WindowServer,
    #    com.apple.metal/m2v for sandboxed clients)
    old_cache_block = '''        char candidates[5][512] = {};
        if (!confstr(_CS_DARWIN_USER_CACHE_DIR, candidates[0], sizeof candidates[0] - 16))
            candidates[0][0] = 0;
        if (!confstr(_CS_DARWIN_USER_TEMP_DIR, candidates[1], sizeof candidates[1] - 16))
            candidates[1][0] = 0;
        strlcpy(candidates[2], "/tmp/", sizeof candidates[2]);
        strlcpy(candidates[3], "/private/var/tmp/", sizeof candidates[3]);
        // The mobile user's temp directory (/var/mobile/tmp) is emptied by launchd's boot task dirs_cleaner at every boot, so the pipelines the
        // runtime compiled were compiled again each boot (the "cache hit 0 miss N" of every boot) although Data persists. The user's
        // Library/Caches is not emptied: tried first (upstream's finding, AdrenoMetal NativeAdrenoMetalPlugin.mm).
        if (const passwd *user = getpwuid(getuid()); user && user->pw_dir && user->pw_dir[0]) {
            snprintf(candidates[4], sizeof candidates[4] - 16, "%s/Library/Caches/com.apple.%s", user->pw_dir, getprogname());
            mkdir(candidates[4], 0700);
            strlcat(candidates[4], "/", sizeof candidates[4]);
        }'''
    new_cache_block = '''        if (server && bootArgHas("mali-stock-slabs=1"))
            setenv("FYDETAB_STOCK_SLABS", "1", 1);
        if (!bootArgHas("ci-mps=1"))
            setenv("CI_ENABLE_MPS", "0", 0);
        char candidates[6][512] = {};
        if (!confstr(_CS_DARWIN_USER_CACHE_DIR, candidates[0], sizeof candidates[0] - 32))
            candidates[0][0] = 0;
        else {
            strlcat(candidates[0], "com.apple.metal", sizeof candidates[0]);
            mkdir(candidates[0], 0700);
            strlcat(candidates[0], "/", sizeof candidates[0]);
        }
        if (!confstr(_CS_DARWIN_USER_TEMP_DIR, candidates[1], sizeof candidates[1] - 16))
            candidates[1][0] = 0;
        strlcpy(candidates[2], "/tmp/", sizeof candidates[2]);
        strlcpy(candidates[3], "/private/var/tmp/", sizeof candidates[3]);
        if (const passwd *user = getpwuid(getuid()); user && user->pw_dir && user->pw_dir[0]) {
            const char *prog = getprogname();
            const char *prefix = (prog && strncmp(prog, "com.apple.", 10) == 0) ? "" : "com.apple.";
            snprintf(candidates[4], sizeof candidates[4] - 16, "%s/Library/Caches/%s%s", user->pw_dir, prefix, prog ? prog : "unknown");
            mkdir(candidates[4], 0700);
            strlcat(candidates[4], "/", sizeof candidates[4]);
        }
        if (server)
            strlcpy(candidates[5], "/private/var/tmp/NativeMaliMetal.cache/", sizeof candidates[5]);'''
    assert old_cache_block in src, "cache candidates anchor missing"
    src = src.replace(old_cache_block, new_cache_block, 1)

    old_sched = '''            char wait[8];
            if (bootArgValue("mali-sched-wait", wait, sizeof wait) && (!server || wait[0] == '2'))
                setenv("NATIVE_METAL_SCHED_WAIT", wait, 1);
        }
        {
            // mali-ycbcr-filter=device: a linear sample of a converted two-plane YCbCr texture (the wallpaper) is the device's own filter of the
            // converted image's texels, as every other texture's is, and not Metal's filter emulated exactly in the fragment function (about 570
            // instructions a sample: on the board at 750 MHz the wallpaper's full-screen pass took 22.5 ms with the emulation, 7.9 ms without).
            // Unset (or =exact): the emulation (m2v-patches/0101, bind/plan/slots.rs).
            char filter[16];
            if (bootArgValue("mali-ycbcr-filter", filter, sizeof filter))
                setenv("M2V_YCBCR_FILTER", filter, 0);'''
    new_sched = '''            char wait[8];
            if (bootArgValue("mali-sched-wait", wait, sizeof wait)) {
                if (wait[0] != '0' && (!server || wait[0] == '2'))
                    setenv("NATIVE_METAL_SCHED_WAIT", wait, 1);
            } else {
                // Default ON for macOS 27.3 CPU-present scanout: guarantee Mali finishes rendering
                // each IOSurface before WindowServer/clients hand it off.
                setenv("NATIVE_METAL_SCHED_WAIT", server ? "2" : "1", 1);
            }
        }
        {
            char filter[16];
            if (bootArgValue("mali-ycbcr-filter", filter, sizeof filter))
                setenv("M2V_YCBCR_FILTER", filter, 0);
            else
                setenv("M2V_YCBCR_FILTER", "device", 0);'''
    assert old_sched in src, "sched-wait anchor missing"
    src = src.replace(old_sched, new_sched, 1)

    old_order = '''        static const unsigned order[] = {4, 0, 1, 2, 3};
        for (unsigned i : order) {'''
    new_order = '''        static const unsigned order[] = {5, 0, 4, 1, 2, 3};
        for (unsigned i : order) {'''
    assert old_order in src, "cache order anchor missing"
    src = src.replace(old_order, new_order, 1)

    old_fallback = 'const char *fallback = candidates[4][0] ? candidates[4] : candidates[0][0] ? candidates[0] : candidates[1][0] ? candidates[1] : "/var/mobile/tmp/m2v";'
    new_fallback = 'const char *fallback = candidates[5][0] ? candidates[5] : candidates[0][0] ? candidates[0] : candidates[4][0] ? candidates[4] : candidates[1][0] ? candidates[1] : "/private/var/tmp/m2v";'
    assert old_fallback in src, "cache fallback anchor missing"
    src = src.replace(old_fallback, new_fallback, 1)

    # 6. Install IOGPU shim on every opened device & gate presenterThread behind mali-gop-present=1
    old_present = '''        if (device && server) {
            pthread_t thread;
            if (pthread_create(&thread, nullptr, presenterThread, (void *)CFBridgingRetain(device)) == 0)
                pthread_detach(thread);
        }
        return device;'''
    new_present = '''#if TARGET_OS_OSX
        if (device)
            iogpu::install(device, port);
        if (device && server && bootArgHas("mali-gop-present=1")) {
            pthread_t thread;
            if (pthread_create(&thread, nullptr, presenterThread, (void *)CFBridgingRetain(device)) == 0)
                pthread_detach(thread);
        }
#else
        if (device && server) {
            pthread_t thread;
            if (pthread_create(&thread, nullptr, presenterThread, (void *)CFBridgingRetain(device)) == 0)
                pthread_detach(thread);
        }
#endif
        return device;'''
    assert old_present in src, "presenterThread/return device anchor missing"
    src = src.replace(old_present, new_present, 1)

    # 7. Fix -[NativeMaliMetalDevice initWithAcceleratorPort:] for IOGPUMetalDevice subclass
    #    and append WindowServer triple-buffer & free-wakeup constructors
    old_impl = '''@implementation NativeMaliMetalDevice
- (id)initWithAcceleratorPort:(unsigned)port {
    self = [super init];
    if (!self || !port)
        return nil;
    if (strcmp(getprogname(), "WindowServer") != 0 && !clientProcess())
        return nil;
    return openDevice(port);
}
@end'''
    new_impl = '''#if TARGET_OS_OSX
extern "C" void *fydetab_object_dispose(void *obj) __asm__("_object_dispose");
static void fydetabShellDealloc(__unsafe_unretained id self, SEL _cmd) {
    (void)_cmd;
    // Uninitialized IOGPUMetalDevice shell (init never called): calling
    // -[IOGPUMetalDevice dealloc] SIGSEGVs on zeroed ivars. Dispose directly
    // so neither allowed nor denied callers leak a kept-array entry.
    fydetab_object_dispose((__bridge void *)self);
}
#endif

@implementation NativeMaliMetalDevice
#if TARGET_OS_OSX
+ (void)initialize {
    if (self == [NativeMaliMetalDevice class])
        class_addMethod(self, sel_registerName("dealloc"), (IMP)fydetabShellDealloc, "v16@0:8");
}
+ (instancetype)allocWithZone:(struct _NSZone *)zone {
    if (strcmp(getprogname(), "WindowServer") != 0 && !clientProcess())
        return nil;
    return [super allocWithZone:zone];
}
#endif
- (id)initWithAcceleratorPort:(unsigned)port {
#if TARGET_OS_OSX
    if (strcmp(getprogname(), "WindowServer") != 0 && !clientProcess())
        return nil;
    if (!port)
        return nil;
    return openDevice(port);
#else
    self = [super init];
    if (!self || !port)
        return nil;
    if (strcmp(getprogname(), "WindowServer") != 0 && !clientProcess())
        return nil;
    return openDevice(port);
#endif
}
@end

#if TARGET_OS_OSX
// Resolve options on the running QuartzCore, never by version-specific address or index.
// ca-generic=1 leaves its original shader selection untouched for comparison.
static bool fydetabOptionOn(const char *key) {
    char value[16] = {};
    return bootArgValue(key, value, sizeof value) && !strcmp(value, "1");
}
__attribute__((constructor)) static void fydetabCAOptions() {
    const char *prog = getprogname();
    if (!prog || !*prog) return;
    const bool server = !strcmp(prog, "WindowServer");
    if (skipClientMetal(prog) || (!server && !clientProcess())) return;
    const bool masks = server && fydetabOptionOn("ca-mask-safe");
    const bool triple = server && !bootArgHas("ca-triple-buffer=0");
    const bool specialized = !fydetabOptionOn("ca-generic");
    auto setOption = reinterpret_cast<void (*)(unsigned, bool)>(dlsym(RTLD_DEFAULT, "CASetDebugOption"));
    auto getOption = reinterpret_cast<bool (*)(unsigned)>(dlsym(RTLD_DEFAULT, "CAGetDebugOption"));
    auto optionName = reinterpret_cast<const char *(*)(unsigned)>(dlsym(RTLD_DEFAULT, "CAGetDebugOptionEnvVariableName"));
    unsigned applied = 0;
    const char *names[] = {"CA_FORCE_TRIPLE_BUFFERED_LATENCY", "CA_DISABLE_INLINE_SDFS",
                           "CA_DISABLE_SDF_BLEND_OPTIMIZATIONS", "CA_DISABLE_BACKDROP_COMPUTE"};
    int disable = -1, force = -1;
    for (unsigned i = 0; optionName && setOption && i < 1024; ++i) {
        const char *name = optionName(i);
        if (!name) break;
        if (!strcmp(name, "CA_DISABLE_GENERIC_SHADERS")) disable = int(i);
        if (!strcmp(name, "CA_FORCE_GENERIC_SHADERS")) force = int(i);
        for (unsigned j = 0; j < sizeof(names) / sizeof(names[0]); ++j) {
            if ((j == 0 ? triple : masks) && !strcmp(name, names[j])) {
                setOption(i, true);
                if (getOption && getOption(i)) applied |= 1u << j;
            }
        }
    }
    // The first draw can block on a 343,915-word generic pipeline for >4 min.
    // Apply to all Metal-allowed processes so non-WindowServer clients also get
    // specialized shaders while keeping triple-buffer and ca-mask-safe WindowServer-only.
    // Leave the pair untouched on an unknown ABI, and undo a partial change.
    bool selected = false;
    if (specialized && setOption && getOption && disable >= 0 && force >= 0) {
        const bool oldDisable = getOption(disable), oldForce = getOption(force);
        setOption(force, false);
        setOption(disable, true);
        selected = getOption(disable) && !getOption(force);
        if (!selected) {
            setOption(disable, oldDisable);
            setOption(force, oldForce);
        }
    }
    mlog("metal: b19 ca-mask-safe=%d options-requested=%#x options-set=%#x specialized=%d/%d",
         masks, (triple ? 1u : 0u) | (masks ? 14u : 0u), applied, selected, specialized);
}

static std::atomic<uint64_t> gFydetabUpdateBegan{0}, gFydetabLastAsk{0};
static double fydetabHostSeconds(uint64_t t) {
    static mach_timebase_info_data_t base;
    if (!base.denom) mach_timebase_info(&base);
    return (double)t * base.numer / base.denom / 1e9;
}
static uint64_t fydetabHostTicks(double seconds) {
    static mach_timebase_info_data_t base;
    if (!base.denom) mach_timebase_info(&base);
    return (uint64_t)(seconds * 1e9 * base.denom / base.numer);
}
__attribute__((constructor)) static void fydetabFreeWakeup() {
    if (strcmp(getprogname(), "WindowServer") || !fydetabOptionOn("ca-free-wakeup"))
        return;
    unsigned hz = 60;
    char val[16] = {};
    if (bootArgValue("vsync", val, sizeof val)) {
        const int v = atoi(val);
        if (v >= 30 && v <= 240) hz = (unsigned)v;
    }
    const double refresh = 1.0 / hz;
    Class display = objc_getClass("CAWindowServerDisplay");
    static SEL wakeSel = sel_registerName("nextWakeupTime");
    static SEL beginSel = sel_registerName("beginExternalUpdate:usingSoftwareRenderer:");
    Method wake = display ? class_getInstanceMethod(display, wakeSel) : nullptr;
    Method begin = display ? class_getInstanceMethod(display, beginSel) : nullptr;
    // A different runtime ABI must use QuartzCore's original scheduling.
    if (!wake || !begin || strcmp(method_getTypeEncoding(wake), "d16@0:8") ||
        strcmp(method_getTypeEncoding(begin), "v28@0:8^v16B24"))
        return;
    static auto wakeGrid = reinterpret_cast<double (*)(id, SEL)>(method_getImplementation(wake));
    static auto beginOriginal = reinterpret_cast<void (*)(id, SEL, void *, bool)>(method_getImplementation(begin));
    method_setImplementation(begin, imp_implementationWithBlock(^void(id self, void *update, bool software) {
        const uint64_t now = mach_absolute_time(), asked = gFydetabLastAsk.load(std::memory_order_relaxed);
        gFydetabUpdateBegan.store(asked && now - asked < fydetabHostTicks(0.003) ? asked : now, std::memory_order_relaxed);
        beginOriginal(self, beginSel, update, software);
    }));
    method_setImplementation(wake, imp_implementationWithBlock(^double(id self) {
        const double grid = wakeGrid(self, wakeSel);
        gFydetabLastAsk.store(mach_absolute_time(), std::memory_order_relaxed);
        const uint64_t began = gFydetabUpdateBegan.load(std::memory_order_relaxed);
        if (grid <= 0 || !began) return grid;
        const double now = fydetabHostSeconds(mach_absolute_time()), start = fydetabHostSeconds(began);
        if (now < start || now - start > 1.0) return grid;
        const double due = start + refresh - 0.0005, ahead = start + 1.25 * refresh + 0.001;
        if (now < due) return due < grid ? due : grid;
        return now >= ahead ? grid : ahead;
    }));
}
#endif'''
    assert old_impl in src, "@implementation NativeMaliMetalDevice anchor missing"
    src = src.replace(old_impl, new_impl, 1)

    dst_plugin.write_text(patch_plugin(src), encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ipsw", type=Path, default=Path("/Volumes/XW-Data/fydetab-macos/ipsw/UniversalMac_27.3_26C5035r_Restore.ipsw"))
    p.add_argument("--unixnu", type=Path, default=WORK_ROOT / "refs/UniXNU")
    p.add_argument("--malimetal", type=Path, default=WORK_ROOT / "refs/Ken-u-MaliMetal")
    p.add_argument("--bridge", type=Path, default=WORK_ROOT / "cache/malimetal/bridge-out/target/arm64e-apple-darwin/release/libnative_metal_bridge.a")
    p.add_argument("--icd", type=Path, default=WORK_ROOT / "cache/malimetal/libvulkan_panfrost.macos27.dylib")
    p.add_argument("--mesa-include", type=Path, default=Path("/Volumes/UnixnuWork/malimetal/src/mesa/include"))
    p.add_argument("--patch-0001", type=Path, default=Path(os.environ.get("IPADOS_REPO", Path.home() / "work/project/fydetab_duo_macOS")) / "UniXNU-fydetabduo/patches/malimetal/0001-flush-readonly-iosurface-and-nocopy-buffers.patch")
    p.add_argument("--work-dir", type=Path, default=WORK_ROOT / "cache/malimetal/plugin-out")
    p.add_argument("--out-dir", type=Path, default=WORK_ROOT / "cache/bootshim")
    p.add_argument("--pagesize", type=int, default=4096)
    args = p.parse_args()

    for req in (args.ipsw, args.unixnu, args.malimetal, args.bridge, args.icd, args.mesa_include):
        if not req.exists():
            raise SystemExit(f"FATAL: missing required input: {req}")

    sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    objcopy = next((p for p in ("/opt/homebrew/opt/llvm/bin/llvm-objcopy", shutil.which("llvm-objcopy") or "") if p and Path(p).is_file()), None)
    if not objcopy:
        raise SystemExit("FATAL: llvm-objcopy not found")

    if args.work_dir.exists():
        shutil.rmtree(args.work_dir)
    args.work_dir.mkdir(parents=True)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    # =========================================================================
    # 1. Build NativeMaliMetal.bundle (arm64e-apple-macos27.0)
    # =========================================================================
    print("== [1/4] Building NativeMaliMetal.bundle (arm64e-apple-macos27.0) ==")
    patched_plugin = args.work_dir / "NativeMaliMetalPlugin.macos27.mm"
    patched_frontend = args.work_dir / "NativeBridgeMetalFrontend.macos27.mm"
    stage_plugin_macos27(args.malimetal / "metal-plugin/NativeMaliMetalPlugin.mm", patched_plugin)
    sources = args.work_dir / "macos-src"
    stage_metal(args.malimetal / "metal-plugin", sources)
    stage_frontend_macos27(sources / "frontend/NativeBridgeMetalFrontend.mm", args.patch_0001, patched_frontend)

    # Rename the 7 PAC callback imports in libnative_metal_bridge.a -> libnative_metal_bridge_pac.a
    pac_bridge = args.work_dir / "libnative_metal_bridge_pac.a"
    run([objcopy, *[f"--redefine-sym={a}={b}" for a, b in PAC_RENAMES.items()], args.bridge, pac_bridge])
    run(["xcrun", "ranlib", pac_bridge])

    boundary_o = args.work_dir / "RustPacBoundary.o"
    run([
        "xcrun", "clang", "-target", "arm64e-apple-macos27.0", "-isysroot", sdk,
        "-O2", "-g", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fstack-protector-strong",
        "-I", args.mesa_include,
        "-c", args.unixnu / "drivers/AdrenoMetal/bridge/RustPacBoundary.c",
        "-o", boundary_o,
    ])

    metal_bundle = args.work_dir / "NativeMaliMetal.bundle"
    metal_contents = metal_bundle / "Contents"
    metal_macos = metal_contents / "MacOS"
    metal_macos.mkdir(parents=True)
    metal_exe = metal_macos / "NativeMaliMetal"
    link_map = args.work_dir / "NativeMaliMetal.map"

    run([
        "xcrun", "clang++", "-target", "arm64e-apple-macos27.0", "-isysroot", sdk,
        "-O2", "-g", "-std=c++17", "-fobjc-arc", "-fstack-protector-strong",
        "-Wall", "-Wextra", "-Wno-deprecated-declarations", "-Wno-unused-parameter",
        "-Wno-unused-function", "-Wno-missing-field-initializers",
        "-bundle", "-Wl,-fixup_chains", "-Wl,-dead_strip", f"-Wl,-map,{link_map}",
        "-I", sources / "frontend",
        "-I", sources / "frontend/bridge",
        "-I", args.unixnu / "drivers/AdrenoMetal",
        "-I", DEVICE / "package/Mali",
        "-x", "objective-c++", patched_plugin, patched_frontend,
        "-x", "none", boundary_o, pac_bridge,
        "-framework", "Foundation", "-framework", "Metal", "-framework", "IOSurface",
        "-framework", "IOKit", "-framework", "CoreFoundation", "-framework", "CoreGraphics",
        "-framework", "ImageIO",
        "-F", f"{sdk}/System/Library/PrivateFrameworks", "-framework", "IOGPU",
        "-o", metal_exe,
    ])

    # Route Rust indirect branches through PAC-stripping trampolines, THEN Tier-1 de-PAC for RK3588S!
    run([sys.executable, DEVICE / "scripts/rust-pac-rewrite.py", metal_exe, link_map, "libnative_metal_bridge_pac.a"])
    run([sys.executable, REWRITER, metal_exe, "--in-place", "--verify", "--stats"])
    # Strip debug stabs only if safe? NEVER run llvm-strip -x; check 8B LINKEDIT alignment directly!
    check_arm64e_macho_and_linkedit(metal_exe)
    check_metal_isa(metal_exe.read_bytes())
    shutil.rmtree(metal_macos / "NativeMaliMetal.dSYM", ignore_errors=True)

    # Copy de-PAC'd libvulkan_panfrost.dylib beside NativeMaliMetal and 4 KiB sign it FIRST
    panvk_dst = metal_macos / "libvulkan_panfrost.dylib"
    shutil.copyfile(args.icd, panvk_dst)
    check_arm64e_macho_and_linkedit(panvk_dst)
    panvk_cdhash = codesign_4k(panvk_dst, "org.fydetabduo.panvk", args.pagesize)

    # Info.plist + 4 KiB sign NativeMaliMetal.bundle (seals nested libvulkan_panfrost.dylib)
    (metal_contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleDevelopmentRegion": "en",
        "CFBundleIdentifier": "org.fydetabduo.NativeMaliMetal",
        "CFBundleName": "NativeMaliMetal",
        "CFBundleExecutable": "NativeMaliMetal",
        "CFBundlePackageType": "BNDL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleVersion": "1",
        "CFBundleShortVersionString": "1.0",
        "CFBundleSupportedPlatforms": ["MacOSX"],
        "LSMinimumSystemVersion": "27.0",
        "NSPrincipalClass": "NativeMaliMetalDevice",
    }, fmt=plistlib.FMT_XML))
    metal_cdhash = codesign_4k(metal_bundle, "org.fydetabduo.NativeMaliMetal", args.pagesize)
    print(f"  PASS: NativeMaliMetal.bundle ({metal_exe.stat().st_size} B, CDHash={metal_cdhash}), PanVK ({panvk_dst.stat().st_size} B, CDHash={panvk_cdhash})")

    # =========================================================================
    # 2. Build Evb10Audio.driver (arm64e-apple-macos27.0)
    # =========================================================================
    print("== [2/4] Building Evb10Audio.driver (arm64e-apple-macos27.0) ==")
    audio_bundle = args.work_dir / "Evb10Audio.driver"
    audio_contents = audio_bundle / "Contents"
    audio_macos = audio_contents / "MacOS"
    audio_macos.mkdir(parents=True)
    audio_exe = audio_macos / "Evb10Audio"

    run([
        "xcrun", "clang", "-target", "arm64e-apple-macos27.0", "-isysroot", sdk,
        "-O2", "-Wall", "-Wextra", "-Werror", "-bundle", "-fvisibility=hidden", "-Wl,-fixup_chains",
        "-I", DEVICE / "package/FydetabAudio", "-I", DEVICE / "hal",
        "-framework", "CoreFoundation", "-framework", "IOKit",
        DEVICE / "hal/Evb10AudioPlugIn.c", "-o", audio_exe,
    ])
    run([sys.executable, REWRITER, audio_exe, "--in-place", "--verify", "--stats"])
    check_arm64e_macho_and_linkedit(audio_exe)

    audio_info = plistlib.loads((DEVICE / "hal/Info.plist").read_bytes())
    audio_info["CFBundleSupportedPlatforms"] = ["MacOSX"]
    audio_info["AudioServerPlugIn_SandboxSafe"] = True
    audio_info.pop("MinimumOSVersion", None)
    audio_info["LSMinimumSystemVersion"] = "27.0"
    (audio_contents / "Info.plist").write_bytes(plistlib.dumps(audio_info, fmt=plistlib.FMT_XML))
    audio_cdhash = codesign_4k(audio_bundle, "org.unixnu.evb10.audio", args.pagesize)
    print(f"  PASS: Evb10Audio.driver ({audio_exe.stat().st_size} B, CDHash={audio_cdhash})")

    # =========================================================================
    # 3. Build bootshim/apfs_boot_util (arm64, 4 KiB signed)
    # =========================================================================
    print("== [3/4] Building bootshim/apfs_boot_util ==")
    shim_src = args.unixnu / "scripts/macos-boot-shims/apfs_boot_util.c"
    shim_exe = args.work_dir / "apfs_boot_util"
    run([
        "xcrun", "--sdk", "macosx", "clang",
        "-target", "arm64-apple-macos15.0", "-isysroot", sdk,
        "-O2", "-Wall", "-Wextra", "-Werror",
        shim_src, "-o", shim_exe,
    ])
    shim_cdhash = codesign_4k(shim_exe, "org.unixnu.apfs_boot_util", args.pagesize)
    print(f"  PASS: apfs_boot_util ({shim_exe.stat().st_size} B, CDHash={shim_cdhash})")

    # =========================================================================
    # 4. Pack NGPUADD2 & v2 Owner TrustCache bundle
    # =========================================================================
    from fydetab_desktop import build as build_desktop
    desktop_files, desktop_hashes = build_desktop(DEVICE, args.work_dir, sdk, codesign_4k, args.pagesize)
    print(f"  PASS: board controls ({len(desktop_files)} files, {len(desktop_hashes)} signatures)")
    print("== [4/4] Packing NGPUADD2 addon & Owner TrustCache bundle ==")
    entries: list[tuple[str, int, bytes]] = [
        ("bootshim/apfs_boot_util", 0o755, shim_exe.read_bytes()),
    ]
    for path in sorted(p for p in metal_bundle.rglob("*") if p.is_file()):
        mode = 0o755 if path.name in ("NativeMaliMetal", "libvulkan_panfrost.dylib") else 0o644
        rel = "GPUBundles/NativeMaliMetal.bundle/" + path.relative_to(metal_bundle).as_posix()
        entries.append((rel, mode, path.read_bytes()))
    for path in sorted(p for p in audio_bundle.rglob("*") if p.is_file()):
        mode = 0o755 if path.name == "Evb10Audio" else 0o644
        rel = "Library/Audio/Plug-Ins/HAL/Evb10Audio.driver/" + path.relative_to(audio_bundle).as_posix()
        entries.append((rel, mode, path.read_bytes()))

    entries.extend(desktop_files)
    body = bytearray()
    for name, mode, data in entries:
        encoded = name.encode("utf-8") + b"\x00"
        if len(encoded) > 160 or ".." in name.split("/") or name.startswith("/"):
            raise SystemExit(f"FATAL: invalid NGPUADD2 path {name!r}")
        packed = zlib.compress(data, 9)
        body += struct.pack("<IIQQ", len(encoded), mode, len(data), len(packed)) + pad8(encoded) + pad8(packed)
    addon_blob = b"NGPUADD2" + struct.pack("<IIQ", len(entries), 0, 24 + len(body)) + bytes(body)
    addon_path = args.out_dir / "macos-bootshim.addon"
    addon_path.write_bytes(addon_blob)

    own_hashes = sorted({bytes.fromhex(h) for h in (shim_cdhash, metal_cdhash, panvk_cdhash, audio_cdhash, *desktop_hashes.values())})
    if len(own_hashes) != 6:
        raise SystemExit("FATAL: expected six unique signed programs")
    own_uuid = uuid.uuid5(uuid.NAMESPACE_URL, "org.fydetabduo.macos27.owner:" + "".join(h.hex() for h in own_hashes))
    own_mod = struct.pack("<I16sI", 2, own_uuid.bytes, len(own_hashes)) + b"".join(h + bytes([2, 0, 0, 0]) for h in own_hashes)

    ipsw_mods, meta_mods = [], []
    for comp, rel, raw in find_ipsw_trustcaches(args.ipsw):
        mod_bytes, cnt = unwrap_im4p_v2_trust(raw, f"{comp} ({rel})")
        ipsw_mods.append(mod_bytes)
        meta_mods.append({"component": comp, "path": rel, "entries": cnt, "sha256": hashlib.sha256(mod_bytes).hexdigest()})

    modules = [own_mod, *ipsw_mods]
    cursor = 4 + 4 * len(modules)
    starts = []
    for mod in modules:
        starts.append(cursor)
        cursor += len(mod)
    bundle = struct.pack(f"<{1 + len(modules)}I", len(modules), *starts) + b"".join(modules)
    if not valid_darwinboot_trust_bundle(bundle):
        raise SystemExit("FATAL: generated TrustCache bundle failed DarwinBoot ValidTrustCaches check!")

    trust_path = args.out_dir / "macos-owner-trust.bundle"
    trust_path.write_bytes(bundle)

    manifest = {
        "addon_path": str(addon_path),
        "addon_sha256": hashlib.sha256(addon_blob).hexdigest(),
        "addon_bytes": len(addon_blob),
        "addon_entries": [name for name, _, _ in entries],
        "cdhashes": {
            "apfs_boot_util": shim_cdhash,
            "NativeMaliMetal": metal_cdhash,
            "libvulkan_panfrost.dylib": panvk_cdhash,
            "Evb10Audio": audio_cdhash,
            **desktop_hashes,
        },
        "pagesize": args.pagesize,
        "trust_bundle_path": str(trust_path),
        "trust_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "trust_bundle_bytes": len(bundle),
        "trust_modules": [
            {"component": "OwnerMaliMetalAudioBootShim", "entries": len(own_hashes), "cdhashes": [h.hex() for h in own_hashes]},
            *meta_mods,
        ],
    }
    (args.out_dir / "macos-bootshim.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"PASS: {addon_path} ({len(addon_blob)/1048576:.2f} MiB, {len(entries)} entries)")
    print(f"PASS: {trust_path} ({len(bundle)} B, {len(modules)} v2 modules, {len(own_hashes)} owner CDHashes, ValidTrustCaches OK)")


if __name__ == "__main__":
    main()
