#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build macOS 27.3 (26C5035r) Display, AES, HID, KeyStore & Ethernet archive for Fydetab Duo (RK3588S).

Statically extracts and verifies the exact 26C5035r arm64e kernelcache ABIs & PAC diversities for:
  1. IOMobileGraphicsFamily::IOMobileFramebufferLegacy (483 vtable slots, 9 pure slots) -> NativeLegacyDisplay + NativeGOPPresenter
  2. IOCryptoAcceleratorFamily::IOAESAccelerator (285 vtable slots, PAC diversities verified) -> SoftwareAES + SoftwareAesProbe
  3. IOHIDFamily::IOHIDDevice (334 vtable slots, sizeof == 0xd0, PAC diversities verified) -> FydetabMacHidInput + HidInputProbe
  4. IONetworkingFamily::IOEthernetController (400 slots) & IOEthernetInterface (346 slots, PAC diversities verified) -> FydetabEthernet (en0)
  5. AppleKeyStoreState (NativeKeyStoreEvents + KeyStoreProbe)

Outputs build/native-legacy-display/libNativeLegacyDisplay.late.a.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from xnu_obj_config import xnu_recipe_path

ROOT = Path.cwd().resolve() if (Path.cwd() / "build/xnu").is_dir() else Path(__file__).resolve().parents[1]
DEVICE = Path(os.environ.get("UNIXNU_DEVICE", Path(__file__).resolve().parents[1])).expanduser().resolve()
OUT = ROOT / "build/native-legacy-display"
OUT.mkdir(parents=True, exist_ok=True)
FP = OUT / "macos27"
FP.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(ROOT / "kits/XnuPrelink"))
from native_prelink import macho


def run(cmd, **kw):
    return subprocess.check_output([str(x) for x in cmd], timeout=120, **kw)


def require(cond, why):
    if not cond:
        raise SystemExit(f"build-fydetab-display: {why}")


def macho_any(data: bytes):
    if len(data) >= 12 and struct.unpack_from("<I", data, 8)[0] & 0xFF == 2:
        data = data[:8] + bytes(4) + data[12:]
    return macho(data)


def text_bytes(path: Path) -> bytes:
    d = path.read_bytes()
    info = macho_any(d)
    sec = next(s for g in info["segments"] for s in g["sections"] if s["name"] == "__text")
    return d[sec["fileoff"] : sec["fileoff"] + sec["size"]]


def find_tool(name: str, env_var: str | None = None) -> Path:
    if env_var and os.environ.get(env_var):
        return Path(os.environ[env_var])
    for cand in (f"{name}-20", f"{name}-19", name):
        found = shutil.which(cand)
        if found:
            return Path(found)
    for base in (os.environ.get("UNIXNU_TOOLCHAIN"), "/opt/unixnu-linux/llvm", "/opt/unixnu-linux"):
        if base and (Path(base) / "bin" / name).is_file():
            return Path(base) / "bin" / name
    raise SystemExit(f"build-fydetab-display: missing tool {name}")


objcopy = find_tool("llvm-objcopy", "UNIXNU_LLVM_OBJCOPY")
ar_bin = find_tool("llvm-ar")

rec = json.loads(xnu_recipe_path(ROOT, "iokit", "IOPlatformExpert.cpo.json").read_text().strip().rstrip(","))
clang_bin = rec["arguments"][0]
target_flag = next((a for a in rec["arguments"] if a.startswith("--target=")), "--target=arm64e-apple-ios27.0")

base_cmd: list[str] = []
args = rec["arguments"]
i = 0
PH_SRC = "__FYDETAB_SRC__"
PH_OBJ = "__FYDETAB_OBJ__"
while i < len(args):
    val = args[i]
    if val == rec["file"]:
        base_cmd.append(PH_SRC)
    elif val in ("-o", "-MF", "-MT", "-MJ"):
        if val == "-o":
            base_cmd.extend(["-o", PH_OBJ])
        i += 1
    elif val == "-Xclang" and i + 1 < len(args) and args[i + 1].startswith("-W"):
        i += 1
    elif not val.startswith("-W") and val not in ("-MD", "-MP"):
        base_cmd.append(val)
    i += 1

base_cmd.extend([
    "-Wall", "-Wextra", "-Werror",
    "-Wno-unused-parameter",
    "-Wno-unnecessary-virtual-specifier",
    "-Wno-c99-designator",
    "-Wno-reorder-init-list",
    "-Wno-deprecated-enum-enum-conversion",
    "-Wno-deprecated-anon-enum-enum-conversion",
    "-Wno-deprecated-volatile",
    "-Wno-unknown-warning-option",
    "-Wno-missing-designated-field-initializers",
    "-Wno-unused-but-set-global",
    "-mgeneral-regs-only",
    "-I", str(ROOT / ".cache/xnu-work/osfmk"),
    "-I", str(DEVICE / "package"),
])


def cxx(src: Path, dst: Path, extra=()):
    cmd = [str(src) if x == PH_SRC else str(dst) if x == PH_OBJ else x for x in base_cmd] + list(extra)
    res = subprocess.run(cmd, cwd=rec["directory"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (FP / f"{dst.stem}.log").write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f"{src}:\n" + res.stdout[-4000:])


def stage_late(obj: Path, src_name: str) -> Path:
    lo = obj.with_suffix(".late.o")
    run([
        objcopy,
        "--remove-section=__DATA,__mod_init_func",
        f"--globalize-symbol=__GLOBAL__sub_I_{src_name}",
        obj, lo,
    ])
    require(text_bytes(obj) == text_bytes(lo), f"{src_name}: __text changed during late init staging")
    return lo


# Locate 26C5035r decompressed kernelcache
kc_candidates = []
if os.environ.get("FYDETAB_MACOS_KERNELCACHE"):
    kc_candidates.append(Path(os.environ["FYDETAB_MACOS_KERNELCACHE"]))
for p in (
    ROOT.parent / "cache/kernelcache.26C5035r.decompressed",
    DEVICE.parent / "cache/kernelcache.26C5035r.decompressed",
    ROOT.parent / "out/ipsw/26C5035r/kernelcache.decompressed",
    DEVICE.parent / "out/ipsw/26C5035r/kernelcache.decompressed",
):
    kc_candidates.append(p)
kc_path = next((p for p in kc_candidates if p.is_file()), None)
require(kc_path is not None, f"26C5035r decompressed kernelcache not found (checked {[str(p) for p in kc_candidates]})")
print(f"FydetabDisplay: using 26C5035r kernelcache {kc_path}")

kc_data = kc_path.read_bytes()


def fileset_entries(blob: bytes) -> dict[str, tuple[int, int]]:
    nc = struct.unpack_from("<I", blob, 16)[0]
    at = 32
    ents = {}
    for _ in range(nc):
        c, sz = struct.unpack_from("<II", blob, at)
        if c == 0x80000035:
            vm, fo, so = struct.unpack_from("<QQI", blob, at + 8)
            eid = blob[at + so : blob.index(b"\0", at + so)].decode()
            ents[eid] = (vm, fo)
        at += sz
    return ents


def segs(blob: bytes):
    nc = struct.unpack_from("<I", blob, 16)[0]
    at = 32
    out = []
    for _ in range(nc):
        c, sz = struct.unpack_from("<II", blob, at)
        if c == 0x19:
            out.append(struct.unpack_from("<QQQQ", blob, at + 24))
        at += sz
    return out


kc_segs = segs(kc_data)
kc_ents = fileset_entries(kc_data)
kc_kbase = min(vm for vm, vs, fo, fs in kc_segs if vm >= 0xFFFFFE0000000000 and fs > 0)
# 26C5035r collection slide: 0xfffffe0007004000 -> 0xfffffff007004000
slide = 0x000001F000000000


def kc_read(va: int, n: int) -> bytes:
    for vm, vs, fo, fs in kc_segs:
        if vm <= va and va + n <= vm + min(vs, fs):
            return kc_data[fo + va - vm : fo + va - vm + n]
    raise SystemExit(f"26C5035r kernelcache: {va:#x} not file-backed")


def entry_syms(eid: str) -> dict[str, int]:
    _, foff = kc_ents[eid]
    nc = struct.unpack_from("<I", kc_data, foff + 16)[0]
    p = foff + 32
    out = {}
    for _ in range(nc):
        c, sz = struct.unpack_from("<II", kc_data, p)
        if c == 0x2:
            sy, cnt, sto, _ = struct.unpack_from("<4I", kc_data, p + 8)
            for idx in range(cnt):
                ix, _, _, _, va = struct.unpack_from("<IBBHQ", kc_data, sy + idx * 16)
                if va:
                    nm = kc_data[sto + ix : kc_data.index(b"\0", sto + ix)].decode("ascii", "ignore")
                    out[nm] = va
        p += sz
    return out


def parse_obj_syms_and_vtable(obj_path: Path, vtable_sym: str, nslots: int):
    raw = obj_path.read_bytes()
    img = macho_any(raw)
    st = next(p for c, p, _ in img["commands"] if c == 2)
    sy, scnt, strs, _ = struct.unpack_from("<4I", raw, st + 8)
    syms = []
    for idx in range(scnt):
        ix, kind, _, _, va = struct.unpack_from("<IBBHQ", raw, sy + idx * 16)
        syms.append((raw[strs + ix : raw.index(b"\0", strs + ix)].decode(), va, kind))
    vt = next(va for nm, va, _ in syms if nm == vtable_sym)
    relocs = {}
    vsec = None
    for seg in img["segments"]:
        for sec in seg["sections"]:
            if sec["va"] <= vt < sec["va"] + sec["size"]:
                vsec = sec
                ro, rc = struct.unpack_from("<2I", raw, sec["command_offset"] + 56)
                for idx in range(rc):
                    off, bits = struct.unpack_from("<2I", raw, ro + idx * 8)
                    if (bits >> 27) & 1 and (bits >> 28) in (0, 11) and ((bits >> 25) & 3) == 3:
                        relocs[sec["va"] + off] = syms[bits & 0xFFFFFF][0]
    names = [relocs.get(vt + 16 + s * 8) for s in range(nslots)]
    require(all(names) and (vt + 16 + nslots * 8) not in relocs,
            f"{vtable_sym}: expected {nslots} slots (missing={[s for s, x in enumerate(names) if not x][:8]})")
    return raw, syms, vt, vsec, names


def emit_bindings(prefix: str, bind_map: dict[str, int], data_syms: set[str], extra_asm: str = "") -> list[Path]:
    txt = ".text\n.p2align 2\n" + extra_asm
    addr = ""
    for nm, va in sorted(bind_map.items()):
        if nm in data_syms:
            addr += f".globl {nm}\n.set {nm}, {va + slide:#x}\n"
        else:
            addr += f".globl {nm}.original\n.set {nm}.original, {va + slide:#x}\n"
            txt += f".globl {nm}\n{nm}:\n bti c\n b {nm}.original\n"
    bs = FP / f"{prefix}-bindings.S"
    as_ = FP / f"{prefix}-addresses.S"
    bs.write_text(txt)
    as_.write_text(addr)
    res = []
    for s_in, o_out in ((bs, FP / f"{prefix}-bindings.o"), (as_, FP / f"{prefix}-addresses.o")):
        run([clang_bin, target_flag, "-c", s_in, "-o", o_out])
        res.append(o_out)
    return res


objs: list[Path] = []

# ==============================================================================
# 1. IOMobileFramebufferLegacy (483 slots) + NativeLegacyDisplay + NativeGOPPresenter
# ==============================================================================
gop_dir = ROOT / "drivers/GopFramebuffer"
require((gop_dir / "NativeLegacyDisplay.cpp").is_file(), f"missing {gop_dir}/NativeLegacyDisplay.cpp")
mfg_syms = entry_syms("com.apple.iokit.IOMobileGraphicsFamily")
ioav_syms = entry_syms("com.apple.iokit.IOAVFamily")
surf_syms = entry_syms("com.apple.iokit.IOSurface")
ztv_va = mfg_syms["__ZTV25IOMobileFramebufferLegacy"]

slot_vas, slot_divs = [], []
for si in range(484):
    rw = struct.unpack("<Q", kc_read(ztv_va + 16 + si * 8, 8))[0]
    if si == 483:
        require(rw == 0, "IOMobileFramebufferLegacy vtable must end at slot 483")
        break
    slot_divs.append((rw >> 32) & 0xFFFF)
    if rw == 0:
        slot_vas.append(0)
    elif (rw >> 63) & 1:
        slot_vas.append(kc_kbase + (rw & 0xFFFFFFFF))
    else:
        slot_vas.append(rw | 0xFFFFFE0000000000 if rw < 0xFFFF000000000000 else rw)
pure_26 = [318, 320, 361, 362, 428, 429, 462, 463, 470]
require([i for i, v in enumerate(slot_vas) if v == slot_vas[318]] == pure_26, "IOMobileFramebufferLegacy pure virtual mismatch")

macos_abi = """// SPDX-License-Identifier: BSD-2-Clause-Patent
// Generated statically from macOS 27.3 (26C5035r) IOMobileGraphicsFamily.
#pragma once
#include <IOKit/IOService.h>
#include <libkern/libkern.h>
#define NATIVE_LEGACY_DEFAULT_SURFACE 1
#define NATIVE_LEGACY_CLEAR_SWAP_QUEUE 1
#define NATIVE_LEGACY_LEAVES(LEAF)
extern "C" OSObject *native_legacy_default_surface_create(OSObject *,uint32_t,uint32_t);
static constexpr unsigned kLegacyCurrentSwap=8192,kLegacyVsyncClients=8312,
    kLegacyDefaultSurface=8472,kLegacySwapInfoTime=264,kLegacySwapInfoHeld=9114;
static constexpr unsigned kRequestRect0=17,kRequestRect1=81,kRequestSwapInfoA=1072,
    kRequestSwapInfoB=1136,kRequestMasks=1144,kRequestOptions=1156,kRequestDropReasons=1164,
    kRequestDims=1168,kRequestSurfaces=3336,kRequestNext=4040;
static constexpr unsigned kNotifyAsyncReference=24,kNotifyMask=120,kNotifyLastTime=128;
struct OriginalLegacySwapRequest;
struct OriginalLegacyStateRequest { uint32_t skipRequested,requested,skipPowered,powered; uint8_t changed; uint8_t pad[11]; };
class IOMobileFramebufferLegacy : public IOService {
 OSDeclareAbstractStructors(IOMobileFramebufferLegacy)
 unsigned char originalPrivate[0x23a0-sizeof(IOService)];
public:
 bool installDefaultSurface(uint32_t width,uint32_t height) {
  auto self=reinterpret_cast<unsigned char *>(this);
  OSObject *root=nullptr,*surface=nullptr;
  memcpy(&surface,self+kLegacyDefaultSurface,sizeof(surface));
  if(surface)return true;
  memcpy(&root,self+8448,sizeof(root));
  if(!root)return false;
  surface=native_legacy_default_surface_create(root,width,height);
  if(!surface)return false;
  memcpy(self+kLegacyDefaultSurface,&surface,sizeof(surface));
  return true;
 }
 void installBootDimensions(uint32_t width,uint32_t height) {
  *reinterpret_cast<uint32_t *>(reinterpret_cast<unsigned char *>(this)+8624)=width;
  *reinterpret_cast<uint32_t *>(reinterpret_cast<unsigned char *>(this)+8628)=height;
 }
 const OriginalLegacySwapRequest *pendingSwapRequest() const {
  const OriginalLegacySwapRequest *request=nullptr;
  memcpy(&request,reinterpret_cast<const unsigned char *>(this)+8200,sizeof(request));return request;
 }
 static const OriginalLegacySwapRequest *queuedAfter(const OriginalLegacySwapRequest *request) {
  if(!request)return nullptr;
  const OriginalLegacySwapRequest *next=nullptr;
  memcpy(&next,reinterpret_cast<const unsigned char *>(request)+4040,sizeof(next));return next;
 }
 bool activateOnlyPendingSwap(const OriginalLegacySwapRequest *request) {
  auto self=reinterpret_cast<unsigned char *>(this);
  auto bytes=reinterpret_cast<const unsigned char *>(request);
  const void *current=nullptr,*head=nullptr,*tail=nullptr,*next=nullptr,*previous=nullptr;
  memcpy(&current,self+8192,8);memcpy(&head,self+8200,8);memcpy(&tail,self+8208,8);
  if(!request || current || head!=request)return false;
  memcpy(&next,bytes+4040,8);memcpy(&previous,bytes+4048,8);
  if(previous!=self+8200)return false;
  if(next) {
   const void *link=self+8200;
   memcpy(const_cast<unsigned char *>(reinterpret_cast<const unsigned char *>(next))+4048,&link,8);
  } else if(tail!=bytes+4040)return false;
  memcpy(self+8192,&request,8);
  if(next) {memcpy(self+8200,&next,8);}
  else {const void *empty=nullptr,*emptyTail=self+8200;memcpy(self+8200,&empty,8);memcpy(self+8208,&emptyTail,8);}
  return true;
 }
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 void systemWillShutdown(IOOptionBits) override;
 IOService *probe(IOService *,SInt32 *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn newUserClient(task_t,void *,UInt32,IOUserClient **) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
"""
named_slots = {
    289: " virtual IOReturn setDisplayDevice(uint32_t);\n",
    290: " virtual bool isMainDisplay();\n",
    291: " virtual IOReturn setDigitalOutMode(uint32_t,uint32_t);\n",
    294: " virtual IOReturn getDotPitch(uint32_t *);\n",
    307: " virtual IOReturn setGammaTable(void *);\n",
    312: " virtual IOReturn setColorRemapMode(uint32_t);\n",
    313: " virtual IOReturn getColorRemapMode(uint32_t *);\n",
    318: " virtual IOReturn setNotifyTagMaskGated(uint32_t,void *,uint32_t)=0;\n",
    320: " virtual IOReturn supportedFrameInfo(uint32_t,uint32_t *,char *,uint32_t *)=0;\n",
    343: " virtual IOReturn swapSetColorMatrix(void *,uint32_t,uint32_t);\n",
    361: " virtual IOReturn factoryPortal(void *,task_t)=0;\n",
    362: " virtual IOReturn executeFactoryConfigurations()=0;\n",
    365: " virtual void getDisplayDimensions(uint32_t *,uint32_t *);\n",
    409: " virtual bool startHardware();\n",
    411: " virtual void kickSwapQueue();\n",
    416: " virtual void completeCurrentSwap();\n",
    417: " virtual bool validateSwap(const OriginalLegacySwapRequest *);\n",
    420: " virtual void create_default_fb_surface();\n",
    423: " virtual bool getRefreshAttributes(uint64_t *,bool);\n",
    428: " virtual IOReturn setFrameInfoNotificationState(void *,bool)=0;\n",
    429: " virtual IOReturn doSwapInfoNotify(void *,const void *)=0;\n",
    461: " virtual bool finfoSupportIOSharedQueue();\n",
    462: " virtual IOReturn collectCompletionReports(uint32_t,void *,uint32_t *,uint32_t)=0;\n",
    463: " virtual IOReturn notifyCrcReady(uint32_t)=0;\n",
    470: " virtual bool are_timings_enabled() const=0;\n",
    471: " virtual void clear_up_swap_queue_gated();\n",
    479: " virtual int applyStateRequest(OriginalLegacyStateRequest *,bool);\n",
}
for si in range(272, 483):
    macos_abi += named_slots.get(si, f' virtual __attribute__((deprecated("Unclassified ABI"))) void opaque{si}();\n')
macos_abi += '};\nstatic_assert(sizeof(IOMobileFramebufferLegacy)==0x23a0,"Actual 26C5035r instance extent");\n'
(OUT / "OriginalLegacyFramebufferABI.h").write_text(macos_abi)

# Stage a board-adapted copy of NativeLegacyDisplay.cpp (leaving upstream refs/UniXNU untouched):
#  1. Use registered NativeDpuBackendOps (FydetabVopDirect RK3588 VOP2) without ever mapping Qualcomm MDP 0xae01000.
#  2. Map bootMapping with kIOMapWriteCombineCache instead of kIOMapInhibitCache (5-10x faster fallback & console scroll).
#  3. Default legacy-relbuf-info to 0 so 26C5035r IOMFB stops logging "dropped release buffer info" on every frame.
nld_stage_dir = FP / "nld-src"
nld_stage_dir.mkdir(parents=True, exist_ok=True)
nld_src_staged = nld_stage_dir / "NativeLegacyDisplay.cpp"
nld_src_text = (gop_dir / "NativeLegacyDisplay.cpp").read_text(encoding="utf-8")

nld_patches = [
    (
        "skip Qualcomm 0xae01000 MDP MMIO in startDirect()",
        '''        IODeviceMemory *memory=IODeviceMemory::withRange(0xae01000,0x8f000);
        mdpMap=memory?memory->map(kIOMapAnywhere|kIOMapInhibitCache):nullptr;
        if(memory)memory->release();
        IOWorkLoop *loop=getWorkLoop();
        latchTimer=loop?IOTimerEventSource::timerEventSource(this,&NativeLegacyDisplay::latchFired):nullptr;
        fenceTimer=loop?IOTimerEventSource::timerEventSource(this,&NativeLegacyDisplay::fenceFired):nullptr;
        const bool addedFence=fenceTimer && loop && loop->addEventSource(fenceTimer)==kIOReturnSuccess;
        const bool addedLatch=addedFence && latchTimer && loop->addEventSource(latchTimer)==kIOReturnSuccess;
        if(!mdpMap || !addedLatch) {
            if(addedLatch)loop->removeEventSource(latchTimer);
            if(addedFence)loop->removeEventSource(fenceTimer);
            OSSafeReleaseNULL(mdpMap);OSSafeReleaseNULL(latchTimer);OSSafeReleaseNULL(fenceTimer);
            publishOneLayer();removeProperty("IOMFBDisableFlip");return;
        }
        mdp=reinterpret_cast<volatile uint32_t *>(mdpMap->getVirtualAddress());
        const NativeDpuBackendOps *ops=__atomic_load_n(&gDpuBackendOps,__ATOMIC_ACQUIRE);
        if(ops) {
            uint32_t w=0,h=0;getDisplayDimensions(&w,&h);
            if(ops->start && ops->start(ops->context,w,h,vsyncHz?vsyncHz:native_legacy_refresh_hz())) {
                backendActive=true;
            }
        }''',
        '''        const NativeDpuBackendOps *ops=__atomic_load_n(&gDpuBackendOps,__ATOMIC_ACQUIRE);
        IOWorkLoop *loop=getWorkLoop();
        latchTimer=loop?IOTimerEventSource::timerEventSource(this,&NativeLegacyDisplay::latchFired):nullptr;
        fenceTimer=loop?IOTimerEventSource::timerEventSource(this,&NativeLegacyDisplay::fenceFired):nullptr;
        const bool addedFence=fenceTimer && loop && loop->addEventSource(fenceTimer)==kIOReturnSuccess;
        const bool addedLatch=addedFence && latchTimer && loop->addEventSource(latchTimer)==kIOReturnSuccess;
        if(!ops || !ops->start || !addedLatch) {
            if(addedLatch)loop->removeEventSource(latchTimer);
            if(addedFence)loop->removeEventSource(fenceTimer);
            OSSafeReleaseNULL(latchTimer);OSSafeReleaseNULL(fenceTimer);
            publishOneLayer();removeProperty("IOMFBDisableFlip");return;
        }
        mdp=nullptr;
        {
            uint32_t w=0,h=0;getDisplayDimensions(&w,&h);
            if(ops->start(ops->context,w,h,vsyncHz?vsyncHz:native_legacy_refresh_hz())) {
                backendActive=true;
            } else {
                loop->removeEventSource(latchTimer);
                loop->removeEventSource(fenceTimer);
                OSSafeReleaseNULL(latchTimer);OSSafeReleaseNULL(fenceTimer);
                publishOneLayer();removeProperty("IOMFBDisableFlip");return;
            }
        }''',
    ),
    (
        "guard null mdp in flip()",
        '''        for(uint32_t vig:kVig){mdp[(vig+0x14)/4]=iova;mdp[(vig+0x24)/4]=effStride&0xffff;}
        __asm__ volatile("dsb sy" ::: "memory");
        mdp[kCtlFlush/4]=0x3;
        __asm__ volatile("dsb sy" ::: "memory");''',
        '''        if(mdp) {
            for(uint32_t vig:kVig){mdp[(vig+0x14)/4]=iova;mdp[(vig+0x24)/4]=effStride&0xffff;}
            __asm__ volatile("dsb sy" ::: "memory");
            mdp[kCtlFlush/4]=0x3;
            __asm__ volatile("dsb sy" ::: "memory");
        }''',
    ),
    (
        "guard null mdp in latchTick()",
        '''        const uint32_t flush=mdp[kCtlFlush/4];
        bool pending=(flush&0x3)!=0;''',
        '''        const uint32_t flush=mdp?mdp[kCtlFlush/4]:0u;
        bool pending=(flush&0x3)!=0;''',
    ),
    (
        "default legacy-relbuf-info=0 to stop per-frame IOMFB drop spam",
        '''            static const char kArg[] __attribute__((section("__DATA_CONST,__const")))="legacy-relbuf-info";
            unsigned v=1;PE_parse_boot_argn(kArg,&v,sizeof v);
            cached=(v!=0)?1:0;''',
        '''            static const char kArg[] __attribute__((section("__DATA_CONST,__const")))="legacy-relbuf-info";
            unsigned v=0;PE_parse_boot_argn(kArg,&v,sizeof v);
            cached=(v!=0)?1:0;''',
    ),
    (
        "map GOP bootMapping as Write-Combine",
        '''        IOMemoryMap *mapping=provider->mapDeviceMemoryWithIndex(0,kIOMapInhibitCache);''',
        '''        IOMemoryMap *mapping=provider->mapDeviceMemoryWithIndex(0,kIOMapWriteCombineCache);''',
    ),
    (
        "declare fydetab_vop_bind_request for per-request Mali fence tracking",
        '''extern "C" IOReturn native_legacy_relbufinfo_notify_dispatch(void *display,uint32_t swapID,uint64_t time1,uint64_t time2);''',
        '''extern "C" IOReturn native_legacy_relbufinfo_notify_dispatch(void *display,uint32_t swapID,uint64_t time1,uint64_t time2);
extern "C" void fydetab_vop_bind_request(const void *request);''',
    ),
    (
        "bind request pointer and allow backend fence on scaled frames in gpuWrote()",
        '''        const bool useBackendFence=dpuOps && dpuOps->querySurfaceFences && (slot!=nullptr);''',
        '''        const bool useBackendFence=dpuOps && dpuOps->querySurfaceFences;''',
    ),
    (
        "pass active swap request to FydetabVopDirect before querySurfaceFences()",
        '''        if(useBackendFence) {
            native_dpu::SurfaceKey key={slot->physical,slot->midPhysical,slot->lastPhysical,slot->iova,
                slot->memory?uint32_t((slot->memory->getLength()+4095)/4096):0u,slot->used};
            uint32_t bStatus=0;
            known=dpuOps->querySurfaceFences(dpuOps->context,&key,1u,&submitted,&retired,&bStatus);''',
        '''        if(useBackendFence) {
            fydetab_vop_bind_request(request);
            native_dpu::SurfaceKey key={};
            if(slot) {
                key={slot->physical,slot->midPhysical,slot->lastPhysical,slot->iova,
                    slot->memory?uint32_t((slot->memory->getLength()+4095)/4096):0u,slot->used,slot->anchorPhysical};
            }
            uint32_t bStatus=0;
            known=dpuOps->querySurfaceFences(dpuOps->context,slot?&key:nullptr,slot?1u:0u,&submitted,&retired,&bStatus);''',
    ),
]
for label, old, new in nld_patches:
    require(nld_src_text.count(old) == 1, f"NativeLegacyDisplay board patch failed ({label}): count={nld_src_text.count(old)}")
    nld_src_text = nld_src_text.replace(old, new, 1)
require("withRange(0xae01000" not in nld_src_text, "NativeLegacyDisplay staged source still maps Qualcomm 0xae01000")
nld_src_staged.write_text(nld_src_text, encoding="utf-8")
# The macOS presenter uses the board-adjusted single-layer backend above.
# Never patch the shared GopFramebuffer checkout in place.
subprocess.run(["patch", "--batch", "--forward", "-F", "0", "-p1", "-i",
                str(DEVICE / "patches/unixnu/folio-cw90.patch")], cwd=nld_stage_dir, check=True)

nld_o = FP / "NativeLegacyDisplay.o"
cxx(nld_src_staged, nld_o, extra=("-DNATIVE_LEGACY_MACOS=1", "-I", str(OUT), "-I", str(gop_dir),
                               "-I", str(DEVICE / "package/FydetabVopDirect")))
objs.append(stage_late(nld_o, "NativeLegacyDisplay.cpp"))

nld_raw, nld_syms, nld_vt, nld_vsec, compiled_483 = parse_obj_syms_and_vtable(nld_o, "__ZTV19NativeLegacyDisplay", 483)
for si in (470, 471):
    w_val = struct.unpack_from("<Q", nld_raw, nld_vsec["fileoff"] + (nld_vt + 16 + si * 8 - nld_vsec["va"]))[0]
    require(((w_val >> 32) & 0xFFFF) == slot_divs[si],
            f"NativeLegacyDisplay slot {si} PAC diversity mismatch: {((w_val >> 32) & 0xFFFF):#x} != {slot_divs[si]:#x}")
b26 = {
    "__ZN25IOMobileFramebufferLegacyC2EPK11OSMetaClass": mfg_syms["__ZN25IOMobileFramebufferLegacyC2EPK11OSMetaClass"],
    "__ZN25IOMobileFramebufferLegacyD2Ev": mfg_syms["__ZN25IOMobileFramebufferLegacyD2Ev"],
    "__ZN25IOMobileFramebufferLegacy10gMetaClassE": mfg_syms["__ZN25IOMobileFramebufferLegacy10gMetaClassE"],
    "__ZTV25IOMobileFramebufferLegacy": ztv_va,
    "__ZN25IOMobileFramebufferLegacy25clear_up_swap_queue_gatedEv": mfg_syms["__ZN25IOMobileFramebufferLegacy25clear_up_swap_queue_gatedEv"],
    "_native_legacy_swap_info_dispatch": mfg_syms["__ZN25IOMobileFramebufferLegacy31swap_info_notify_dispatch_gatedEPNS_12SwapInfoBlobE"],
    "_native_legacy_relbufinfo_notify_dispatch": mfg_syms["__ZN25IOMobileFramebufferLegacy26relbufinfo_notify_dispatchEjyy"],
    "_native_legacy_hotplug_notify": mfg_syms["__ZN25IOMobileFramebufferLegacy14hotPlug_notifyEy"],
    "_native_legacy_vsync_notify": mfg_syms["__ZN25IOMobileFramebufferLegacy26swap_notify_dispatch_gatedEyyy"],
    "_native_legacy_set_refresh_properties": mfg_syms["__ZN25IOMobileFramebufferLegacy27setDisplayRefreshPropertiesEv"],
    "_native_legacy_ioav_timing": ioav_syms["__ZN22IOAVVideoTimingElement8withDataEPK19IOAVVideoTimingData16IOAVStandardType23IOAVVideoTimingStandard"],
    "_native_legacy_ioav_timing_colors": ioav_syms["__ZN22IOAVVideoTimingElement16setColorElementsEP7OSArray"],
    "_native_legacy_ioav_color": ioav_syms["__ZN21IOAVVideoColorElement16withCapabilitiesE16IOAVStandardTypej22IOAVVideoPixelEncoding26IOAVVideoColorDynamicRange18IOAVVideoColorEOTF20IOAVVideoColorimetrybPK12OSDictionaryS7_S7_PK5OSSet"],
    "_native_legacy_surface_create": surf_syms["__ZN13IOSurfaceRoot13createSurfaceEP4taskP12OSDictionary"],
    "_native_legacy_surface_allocate": surf_syms["__ZN9IOSurface8allocateEv"],
    "_native_legacy_surface_descriptor": surf_syms["__ZNK9IOSurface19getMemoryDescriptorEv"],
    "_native_legacy_surface_width": surf_syms["__ZNK9IOSurface8getWidthEv"],
    "_native_legacy_surface_height": surf_syms["__ZNK9IOSurface9getHeightEv"],
    "_native_legacy_surface_stride": surf_syms["__ZNK9IOSurface14getBytesPerRowEv"],
    "_native_legacy_surface_allocation": surf_syms["__ZNK9IOSurface12getAllocSizeEv"],
    "_native_legacy_surface_format": surf_syms["__ZNK9IOSurface14getPixelFormatEv"],
    "_native_legacy_surface_planes": surf_syms["__ZNK9IOSurface13getPlaneCountEv"],
    "_native_legacy_surface_plane_offset": surf_syms["__ZNK9IOSurface14getPlaneOffsetEj"],
    "_native_legacy_surface_plane_stride": surf_syms["__ZNK9IOSurface19getPlaneBytesPerRowEj"],
    "_native_legacy_surface_plane_width": surf_syms["__ZNK9IOSurface13getPlaneWidthEj"],
    "_native_legacy_surface_plane_height": surf_syms["__ZNK9IOSurface14getPlaneHeightEj"],
    "_native_legacy_surface_plane_element": surf_syms["__ZNK9IOSurface23getPlaneBytesPerElementEj"],
    "_native_legacy_surface_plane_size": surf_syms["__ZNK9IOSurface12getPlaneSizeEj"],
    "_native_legacy_surface_copy_value": surf_syms["__ZNK9IOSurface9copyValueEPKcPj"],
}
for si, nm in enumerate(compiled_483):
    if "25IOMobileFramebufferLegacy" in nm:
        require(si not in pure_26, f"pure virtual slot {si} unbound: {nm}")
        b26[nm] = slot_vas[si]
undef_legacy = {nm for nm, _, k in nld_syms if k == 1 and "25IOMobileFramebufferLegacy" in nm}
require(not (undef_legacy - set(b26)), f"unbound IOMobileFramebufferLegacy symbols: {sorted(undef_legacy - set(b26))}")
objs.extend(emit_bindings("legacy", b26, {"__ZN25IOMobileFramebufferLegacy10gMetaClassE", "__ZTV25IOMobileFramebufferLegacy"}))

gop_o = FP / "NativeGOPPresenter.o"
cxx(gop_dir / "NativeGOPPresenter.cpp", gop_o, extra=("-I", str(gop_dir)))
objs.append(stage_late(gop_o, "NativeGOPPresenter.cpp"))

probe_o = FP / "LegacyDisplayProbe.o"
cxx(DEVICE / "package/LegacyDisplayProbe.cpp", probe_o, extra=("-DNATIVE_LEGACY_MACOS=1",))
objs.append(probe_o)

defsurf_src = FP / "LegacyDefaultSurface27.cpp"
defsurf_src.write_text(r'''// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
extern "C" IOMemoryDescriptor *native_legacy_surface_descriptor(OSObject *);
extern "C" OSObject *native_legacy_surface_create(OSObject *,void *,OSDictionary *);
extern "C" IOReturn native_legacy_surface_allocate(OSObject *);
extern "C" uint64_t native_legacy_surface_width(OSObject *),native_legacy_surface_height(OSObject *);
extern "C" uint64_t native_legacy_surface_stride(OSObject *);
extern "C" uint32_t native_legacy_surface_format(OSObject *),native_legacy_surface_planes(OSObject *);
extern "C" OSObject *native_legacy_default_surface_create(OSObject *root,uint32_t width,uint32_t height) {
    if(!root || !width || !height || width>16384 || height>16384)return nullptr;
    const uint64_t stride=(uint64_t(width)*4+127)&~uint64_t(127);
    const uint64_t bytes=(stride*height+4095)&~uint64_t(4095);
    OSDictionary *properties=OSDictionary::withCapacity(6);
    if(!properties)return nullptr;
    const char *keys[]={"IOSurfaceWidth","IOSurfaceHeight","IOSurfaceBytesPerRow",
                        "IOSurfaceBytesPerElement","IOSurfacePixelFormat","IOSurfaceAllocSize"};
    const uint64_t values[]={width,height,stride,4,0x42475241,bytes};
    bool valid=true;
    for(unsigned i=0;i<6 && valid;++i) {
        OSNumber *number=OSNumber::withNumber(values[i],64);
        valid=number && properties->setObject(keys[i],number);
        if(number)number->release();
    }
    OSObject *surface=valid?native_legacy_surface_create(root,nullptr,properties):nullptr;
    properties->release();
    if(!surface)return nullptr;
    IOReturn status=native_legacy_surface_allocate(surface);
    IOMemoryDescriptor *memory=native_legacy_surface_descriptor(surface);
    valid=status==kIOReturnSuccess && memory && memory->getLength()>=bytes &&
          native_legacy_surface_width(surface)==width && native_legacy_surface_height(surface)==height &&
          native_legacy_surface_stride(surface)==stride && native_legacy_surface_format(surface)==0x42475241 &&
          native_legacy_surface_planes(surface)==0;
    if(!valid){surface->release();return nullptr;}
    return surface;
}
''')
defsurf_o = FP / "LegacyDefaultSurface27.o"
cxx(defsurf_src, defsurf_o)
objs.append(defsurf_o)
print("PASS: 26C5035r NativeLegacyDisplay (483 slots) + NativeGOPPresenter staged")

# ==============================================================================
# 2. SoftwareAES (IOCryptoAcceleratorFamily::IOAESAccelerator, 285 slots)
# ==============================================================================
aes_dir = ROOT / "drivers/SoftwareAES"
require((aes_dir / "NativeAES.cpp").is_file(), f"missing {aes_dir}/NativeAES.cpp")
aes_syms = entry_syms("com.apple.iokit.IOCryptoAcceleratorFamily")
aztv_va = aes_syms["__ZTV16IOAESAccelerator"]
aslot_vas, aslot_divs = [], []
for si in range(286):
    rw = struct.unpack_from("<Q", kc_read(aztv_va + 16 + si * 8, 8), 0)[0]
    if si == 285:
        require(rw == 0, "IOAESAccelerator vtable must end at slot 285")
        break
    aslot_divs.append((rw >> 32) & 0xFFFF)
    aslot_vas.append(0 if rw == 0 else (kc_kbase + (rw & 0x3FFFFFFF) if (rw >> 63) & 1 else (rw | 0xFFFFFE0000000000 if rw < 0xFFFF000000000000 else rw)))

aes_o = FP / "NativeAES.o"
cxx(aes_dir / "NativeAES.cpp", aes_o, extra=("-DNATIVE_AES_DARWIN26=1", "-I", str(aes_dir)))
objs.append(stage_late(aes_o, "NativeAES.cpp"))
araw, asyms, avt, avsec, acomp = parse_obj_syms_and_vtable(aes_o, "__ZTV9NativeAES", 285)
for si in range(285):
    w_val = struct.unpack_from("<Q", araw, avsec["fileoff"] + (avt + 16 + si * 8 - avsec["va"]))[0]
    require(((w_val >> 32) & 0xFFFF) == aslot_divs[si], f"NativeAES slot {si} PAC diversity mismatch")
abind = {
    "__ZN16IOAESAcceleratorC2EPK11OSMetaClass": aes_syms["__ZN16IOAESAcceleratorC2EPK11OSMetaClass"],
    "__ZN16IOAESAcceleratorD2Ev": aes_syms["__ZN16IOAESAcceleratorD2Ev"],
    "__ZN16IOAESAccelerator10gMetaClassE": aes_syms["__ZN16IOAESAccelerator10gMetaClassE"],
    "__ZTV16IOAESAccelerator": aztv_va,
}
for si, nm in enumerate(acomp):
    if "16IOAESAccelerator" in nm or "19IOCryptoAccelerator" in nm:
        abind[nm] = aslot_vas[si]
aundef = {nm for nm, _, k in asyms if k == 1 and ("16IOAESAccelerator" in nm or "19IOCryptoAccelerator" in nm)}
for nm in list(aundef):
    if nm not in abind and nm in aes_syms:
        abind[nm] = aes_syms[nm]
require(not (aundef - set(abind)), f"unbound IOAESAccelerator symbols: {sorted(aundef - set(abind))}")
objs.extend(emit_bindings("aes", {k: v for k, v in abind.items() if k in aundef},
                          {"__ZN16IOAESAccelerator10gMetaClassE", "__ZTV16IOAESAccelerator"}))

aes_probe_o = FP / "SoftwareAesProbe.o"
cxx(DEVICE / "package/SoftwareAesProbe.cpp", aes_probe_o)
objs.append(aes_probe_o)
print("PASS: 26C5035r SoftwareAES (285 slots, PAC diversities verified) staged")

# ==============================================================================
# 3. IOHIDFamily::IOHIDDevice (334 slots, sizeof == 0xd0) -> FydetabMacHidInput
# ==============================================================================
hid_syms = entry_syms("com.apple.iokit.IOHIDFamily")
hztv_va = hid_syms["__ZTV11IOHIDDevice"]
hslot_vas, hslot_divs = [], []
for si in range(335):
    rw = struct.unpack_from("<Q", kc_read(hztv_va + 16 + si * 8, 8), 0)[0]
    if si == 334:
        require(rw == 0, "IOHIDDevice vtable must end at slot 334")
        break
    hslot_divs.append((rw >> 32) & 0xFFFF)
    hslot_vas.append(0 if rw == 0 else (kc_kbase + (rw & 0x3FFFFFFF) if (rw >> 63) & 1 else (rw | 0xFFFFFE0000000000 if rw < 0xFFFF000000000000 else rw)))

hid_abi = """// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <IOKit/IOService.h>
#include <IOKit/IOMemoryDescriptor.h>
enum IOHIDReportType { kIOHIDReportTypeInput = 0, kIOHIDReportTypeOutput = 1, kIOHIDReportTypeFeature = 2 };
class IOHIDDevice : public IOService {
    OSDeclareAbstractStructors(IOHIDDevice)
    unsigned char originalHidPrivate[0xd0 - sizeof(IOService)];
public:
    using IOService::setProperty;
    using IOService::matchPropertyTable;
    using IOService::newUserClient;
    kern_return_t Dispatch(const IORPC rpc) override;
    void free() override;
    bool init(OSDictionary *properties = nullptr) override;
    bool setProperty(const OSSymbol *aKey, OSObject *anObject) override;
    bool willTerminate(IOService *provider, IOOptionBits options) override;
    bool didTerminate(IOService *provider, IOOptionBits options, bool *defer) override;
    IOReturn configureReport(IOReportChannelList *channels, IOReportConfigureAction action, void *result, void *destination) override;
    IOReturn updateReport(IOReportChannelList *channels, IOReportUpdateAction action, void *result, void *destination) override;
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    bool handleOpen(IOService *forClient, IOOptionBits options, void *arg) override;
    void handleClose(IOService *forClient, IOOptionBits options) override;
    bool handleIsOpen(const IOService *forClient) const override;
    bool matchPropertyTable(OSDictionary *table, SInt32 *score) override;
    IOReturn message(UInt32 type, IOService *provider, void *argument = nullptr) override;
    IOReturn newUserClient(task_t owningTask, void *securityID, UInt32 type, OSDictionary *properties, IOUserClient **handler) override;
"""
hid_named = {
    275: "    virtual OSString *newTransportString() const;\n",
    276: "    virtual OSString *newManufacturerString() const;\n",
    277: "    virtual OSString *newProductString() const;\n",
    278: "    virtual OSNumber *newVendorIDNumber() const;\n",
    279: "    virtual OSNumber *newProductIDNumber() const;\n",
    284: "    virtual IOReturn newReportDescriptor(IOMemoryDescriptor **descriptor) const = 0;\n",
    285: "    virtual IOReturn handleReport(IOMemoryDescriptor *report, IOHIDReportType reportType = kIOHIDReportTypeInput, IOOptionBits options = 0);\n",
    287: "    virtual IOReturn setReport(IOMemoryDescriptor *report, IOHIDReportType reportType, IOOptionBits options = 0);\n",
}
for si in range(272, 334):
    hid_abi += hid_named.get(si, f"    virtual void opaqueHid{si}();\n")
hid_abi += '};\nstatic_assert(sizeof(IOHIDDevice) == 0xd0, "26C5035r IOHIDDevice size");\n'
(FP / "OriginalHidDeviceMacABI.h").write_text(hid_abi)

hid_src = DEVICE / "package/FydetabHid/FydetabMacHidInput.cpp"
hid_o = FP / "FydetabMacHidInput.o"
cxx(hid_src, hid_o, extra=("-I", str(FP), "-I", str(DEVICE / "package/FydetabUsb"), "-Wno-overloaded-virtual"))
objs.append(stage_late(hid_o, "FydetabMacHidInput.cpp"))
hraw, hsyms, hvt, hvsec, hcomp = parse_obj_syms_and_vtable(hid_o, "__ZTV18FydetabMacHidInput", 334)
for si in (12, 22, 77, 79, 132, 133, 137, 138, 190, 191, 195, 196, 197, 205, 236, 244, 275, 277, 278, 279, 284, 285):
    w_val = struct.unpack_from("<Q", hraw, hvsec["fileoff"] + (hvt + 16 + si * 8 - hvsec["va"]))[0]
    require(((w_val >> 32) & 0xFFFF) == hslot_divs[si], f"FydetabMacHidInput slot {si} PAC diversity mismatch")
hbind = {
    "__ZN11IOHIDDeviceC2EPK11OSMetaClass": hid_syms["__ZN11IOHIDDeviceC2EPK11OSMetaClass"],
    "__ZN11IOHIDDeviceD2Ev": hid_syms["__ZN11IOHIDDeviceD2Ev"],
    "__ZN11IOHIDDevice10gMetaClassE": hid_syms["__ZN11IOHIDDevice10gMetaClassE"],
    "__ZTV11IOHIDDevice": hztv_va,
    "__ZN11IOHIDDevice5startEP9IOService": hid_syms["__ZN11IOHIDDevice5startEP9IOService"],
    "__ZN11IOHIDDevice4stopEP9IOService": hid_syms["__ZN11IOHIDDevice4stopEP9IOService"],
    "__ZN11IOHIDDevice4freeEv": hid_syms["__ZN11IOHIDDevice4freeEv"],
}
for si, nm in enumerate(hcomp):
    if "11IOHIDDevice" in nm:
        require(si != 284, f"pure virtual slot 284 unbound: {nm}")
        hbind[nm] = hslot_vas[si]
hundef = {nm for nm, _, k in hsyms if k == 1 and "11IOHIDDevice" in nm}
require(not (hundef - set(hbind)), f"unbound IOHIDDevice symbols: {sorted(hundef - set(hbind))}")
objs.extend(emit_bindings(
    "hid",
    {k: v for k, v in hbind.items() if k in hundef},
    {"__ZN11IOHIDDevice10gMetaClassE", "__ZTV11IOHIDDevice"},
    extra_asm=".globl __GLOBAL__sub_I_NativeHidInput.cpp\n__GLOBAL__sub_I_NativeHidInput.cpp:\n b __GLOBAL__sub_I_FydetabMacHidInput.cpp\n",
))

hid_probe_o = FP / "HidInputProbe.o"
cxx(DEVICE / "package/FydetabHid/HidInputProbe.cpp", hid_probe_o)
objs.append(hid_probe_o)
print("PASS: 26C5035r FydetabMacHidInput (334 slots, PAC diversities verified) staged")

# ==============================================================================
# 4. IONetworkingFamily::IOEthernetController (en0 TimeSync)
# ==============================================================================
net_syms = entry_syms("com.apple.iokit.IONetworkingFamily")
ionet = Path(os.environ.get("FYDETAB_IONETWORKING_FAMILY") or DEVICE.parent / "cache/IONetworkingFamily-188")
require((ionet / "IONetworkController.h").is_file(), f"missing IONetworkingFamily-188 at {ionet}")
sdk_kern_hdrs = Path(os.environ.get("FYDETAB_MACOS_SDK_KERNEL_HEADERS") or DEVICE.parent / "cache/macos-sdk-kernel-headers")
require((sdk_kern_hdrs / "net/kpi_interface.h").is_file(), f"missing staged macOS SDK Kernel headers at {sdk_kern_hdrs}")

ionet_inc = FP / "ionet-include/IOKit"
ionet_inc.mkdir(parents=True, exist_ok=True)
net_link = ionet_inc / "network"
if net_link.is_symlink() or net_link.exists():
    net_link.unlink()
net_link.symlink_to(ionet.resolve())


def family_slots(cls: str, count: int):
    base = net_syms[f"__ZTV{len(cls)}{cls}"]
    out = []
    for si in range(count + 1):
        rw = struct.unpack("<Q", kc_read(base + 16 + si * 8, 8))[0]
        if si == count:
            require(rw == 0, f"{cls} vtable must end at slot {count}")
            break
        require((rw >> 63) and ((rw >> 48) & 1) and not ((rw >> 49) & 3), f"{cls} slot {si} not signed ptrauth")
        out.append((kc_kbase + (rw & 0x3FFFFFFF), (rw >> 32) & 0xFFFF))
    return out


eslots = family_slots("IOEthernetController", 400)
islots = family_slots("IOEthernetInterface", 346)
epure = eslots[362][0]

eth_src = DEVICE / "package/FydetabEthernet/FydetabEthernet.cpp"
eth_o = FP / "FydetabEthernet.o"
cxx(eth_src, eth_o, extra=(
    "-I", str(FP / "ionet-include"),
    "-idirafter", str(sdk_kern_hdrs),
    "-Wno-overloaded-virtual", "-Wno-inconsistent-missing-override", "-Wno-error=deprecated-declarations",
    "-DFYDETAB_ETHERNET_CONTROLLER_SIZE=0x118",
    "-DFYDETAB_ETHERNET_INTERFACE_SIZE=0x148",
))
objs.append(stage_late(eth_o, "FydetabEthernet.cpp"))

# The radio uses the existing en0 controller and never registers a second interface.
subprocess.run([sys.executable, str(DEVICE / "scripts/build-macos-wifi.py"),
                "--out", str(FP / "wifi_fw.inc")], check=True)
wifi_o = FP / "FydetabWifi.o"
cxx(DEVICE / "package/FydetabWifi/FydetabWifi.cpp", wifi_o,
    extra=("-I", str(FP), "-idirafter", str(sdk_kern_hdrs), "-Wno-error=deprecated-declarations"))
objs.append(wifi_o)

efamily = tuple(f"{len(c)}{c}" for c in ("IONetworkController", "IOEthernetController", "IONetworkMedium", "IONetworkInterface", "IOEthernetInterface"))
is_family = lambda nm: any(c in nm for c in efamily)
ebind = {nm: va for nm, va in net_syms.items() if is_family(nm)}

eraw, esyms, _, _, _ = parse_obj_syms_and_vtable(eth_o, "__ZTV25FydetabEthernetController", 400)
eundef = {nm for nm, _, k in esyms if k == 1 and is_family(nm)}


def check_net_vtable(cls: str, base: str, slots):
    raw, syms, vt, vsec, names = parse_obj_syms_and_vtable(eth_o, f"__ZTV{len(cls)}{cls}", len(slots))
    own = (f"__ZN{len(cls)}{cls}", f"__ZNK{len(cls)}{cls}")
    mine = {}
    for si, nm in enumerate(names):
        w = struct.unpack_from("<Q", raw, vsec["fileoff"] + (vt + 16 + si * 8 - vsec["va"]))[0]
        require((w >> 63) and ((w >> 32) & 0xFFFF) == slots[si][1], f"{cls} slot {si} ({nm}) PAC diversity mismatch")
        if nm.startswith(own):
            mine[nm[len(own[0] if nm.startswith(own[0]) else own[1]) :]] = si
        elif is_family(nm):
            require(slots[si][0] != epure, f"{cls} slot {si} ({nm}) is pure")
            require(ebind.setdefault(nm, slots[si][0]) == slots[si][0], f"{cls} slot {si} mismatch")
        else:
            require(si < 272, f"{cls} slot {si} ({nm}) outside IOService")
    for nm in sorted(eundef - set(ebind)):
        tail = next((nm[len(q) :] for q in (f"__ZN{len(base)}{base}", f"__ZNK{len(base)}{base}") if nm.startswith(q)), None)
        if tail in mine:
            ebind[nm] = slots[mine[tail]][0]


check_net_vtable("FydetabEthernetController", "IOEthernetController", eslots)
check_net_vtable("FydetabWifiInterface", "IOEthernetInterface", islots)
eundef = {nm for nm in eundef if not (nm.endswith(".ptrauth") and nm[: -len(".ptrauth")] in ebind)}
require(not (eundef - set(ebind)), f"unbound IONetworkingFamily symbols: {sorted(eundef - set(ebind))}")
objs.extend(emit_bindings(
    "eth",
    {nm: ebind[nm] for nm in eundef},
    {nm for nm in eundef if nm.endswith("10gMetaClassE") or nm.startswith("__ZTV")},
))
print(f"PASS: 26C5035r FydetabEthernet (400/346 slots, {len(eundef)} family bindings, PAC diversities verified) staged")

# ==============================================================================
# 5. AppleKeyStoreState (NativeKeyStoreEvents + KeyStoreProbe)
# ==============================================================================
aks_dir = ROOT / "drivers/AppleKeyStoreState"
require((aks_dir / "NativeKeyStoreEvents.cpp").is_file(), f"missing {aks_dir}/NativeKeyStoreEvents.cpp")
ks_o = FP / "KeyStoreProbe.o"
cxx(DEVICE / "package/KeyStoreProbe.cpp", ks_o, extra=("-I", str(aks_dir)))
objs.append(ks_o)
ke_o = FP / "NativeKeyStoreEvents.o"
cxx(aks_dir / "NativeKeyStoreEvents.cpp", ke_o, extra=("-I", str(aks_dir), "-Wno-overloaded-virtual"))
objs.append(stage_late(ke_o, "NativeKeyStoreEvents.cpp"))
print("PASS: 26C5035r AppleKeyStoreState staged")

# ==============================================================================
# 6. IOGraphicsFamily::IOAccelerator -> AGXAccelerator (for Mali-G610 Metal)
# ==============================================================================
accel_plan_p = next((p for p in (
    ROOT / "scripts/data/ioaccelerator-base-abi-26C5035r.json",
    DEVICE / "../refs/UniXNU/scripts/data/ioaccelerator-base-abi-26C5035r.json",
) if p.is_file()), None)
require(accel_plan_p is not None, "missing scripts/data/ioaccelerator-base-abi-26C5035r.json")
aplan = json.loads(accel_plan_p.read_text())
require(
    aplan.get("base_class") == "IOAccelerator"
    and aplan.get("instance_bytes") == 136
    and aplan.get("virtual_entries") == 272
    and not aplan.get("operational_overrides"),
    f"unexpected 26C5035r IOAccelerator ABI plan: {accel_plan_p}",
)
(FP / "OriginalAcceleratorABI.h").write_text(
    "// SPDX-License-Identifier: BSD-2-Clause-Patent\n"
    "#pragma once\n"
    "#include <IOKit/IOService.h>\n"
    "class IOAccelerator : public IOService {\n"
    "    OSDeclareAbstractStructors(IOAccelerator)\n"
    "};\n"
    "static_assert(sizeof(IOService) == 136 && sizeof(IOAccelerator) == 136, \"26C5035r IOAccelerator size\");\n"
)
accel_cpp = FP / "NativeMaliAccelerator.cpp"
accel_cpp.write_text(
    "// SPDX-License-Identifier: BSD-2-Clause-Patent\n"
    "#include \"OriginalAcceleratorABI.h\"\n"
    "class AGXAccelerator : public IOAccelerator {\n"
    "    OSDeclareDefaultStructors(AGXAccelerator)\n"
    "};\n"
    "OSDefineMetaClassAndStructors(AGXAccelerator, IOAccelerator)\n"
    "extern \"C\" IOService *native_mali_accelerator_allocate(void) { return new AGXAccelerator; }\n"
    "extern \"C\" unsigned native_mali_accelerator_instance_size(void) { return sizeof(AGXAccelerator); }\n"
)
accel_o = FP / "NativeMaliAccelerator.o"
cxx(accel_cpp, accel_o, extra=("-I", str(FP), "-Wno-overloaded-virtual"))
objs.append(stage_late(accel_o, "NativeMaliAccelerator.cpp"))
_, asyms_acc, _, _, _ = parse_obj_syms_and_vtable(accel_o, "__ZTV14AGXAccelerator", 272)
acc_bind = {
    "__ZN13IOAcceleratorC2EPK11OSMetaClass": int(aplan["protected_compatible_constructor_aliases"][0], 16),
    "__ZN13IOAcceleratorD2Ev": int(aplan["nondeleting_destructor"], 16),
    "__ZN13IOAccelerator10gMetaClassE": int(aplan["metaclass"], 16),
}
acc_undef = {nm for nm, _, k in asyms_acc if k == 1 and "13IOAccelerator" in nm}
require(acc_undef and not (acc_undef - set(acc_bind)), f"unbound IOAccelerator symbols: {sorted(acc_undef - set(acc_bind))}")
objs.extend(emit_bindings(
    "accel",
    {nm: acc_bind[nm] for nm in acc_undef},
    {"__ZN13IOAccelerator10gMetaClassE"},
))
print("PASS: 26C5035r AGXAccelerator (IOGraphicsFamily::IOAccelerator, size 136, 272 slots) staged")

# Archive everything into build/native-legacy-display/libNativeLegacyDisplay.late.a
archive = OUT / "libNativeLegacyDisplay.late.a"
archive.unlink(missing_ok=True)
run([ar_bin, "rcs", archive, *objs])
import hashlib
(OUT / "build-report.json").write_text(json.dumps({
    "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    "source_sha256": {},
}, indent=2) + "\n")
print(f"FydetabDisplay: archived {len(objs)} objects -> {archive}")
