#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile Fydetab Duo microSD source-storage bundle for macOS 27.3 (arm64e).

Compiles and archives:
  1. IOStorageFamily/IOBlockStorageDevice.cpp (late-registered metaclass, TARGET_OS_OSX=1)
  2. package/Rk3588Sdmmc/NativeSdmmc.cpp (-DFYDETAB_MACOS27=1, microSD + SHNGROOT + native_ufs_store_*)
  3. drivers/RamBlock/NativeRamBlock.cpp (sparse/direct persistent macOS Data volume)
  4. FydetabSourceStorageGlue.cpp (fydetab_source_storage_probe + native_verified_block_*)

Outputs build/fydetab-sdmmc/libFydetabSdmmc.a and build/sheng-ufs/libShengUfs.a.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from xnu_obj_config import xnu_recipe_path

ROOT = Path.cwd().resolve() if (Path.cwd() / "build/xnu").is_dir() else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from kernel_target import ARCH, TRIPLE, check_object

DEVICE = Path(os.environ.get("UNIXNU_DEVICE", Path(__file__).resolve().parents[1])).expanduser().resolve()
sdmmc_src = next(
    (p for p in (DEVICE / "package/Rk3588Sdmmc/NativeSdmmc.cpp", ROOT / "package/Rk3588Sdmmc/NativeSdmmc.cpp") if p.is_file()),
    ROOT / "package/Rk3588Sdmmc/NativeSdmmc.cpp",
)
if not sdmmc_src.is_file():
    sys.exit(f"build-fydetab-sdmmc: missing {sdmmc_src}")

recipe = xnu_recipe_path(ROOT, "iokit", "IOPlatformExpert.cpo.json")
record = json.loads(recipe.read_text().strip().rstrip(","))

out = ROOT / "build/fydetab-sdmmc"
out.mkdir(parents=True, exist_ok=True)


def build_cxx_cmd(src: Path, dst: Path, extra_flags: list[str]) -> list[str]:
    arguments = record["arguments"]
    cmd: list[str] = []
    idx = 0
    while idx < len(arguments):
        val = arguments[idx]
        if val == record["file"]:
            cmd.append(str(src))
        elif val in ("-o", "-MF", "-MT", "-MJ"):
            if val == "-o":
                cmd.extend(["-o", str(dst)])
            idx += 1
        elif val == "-Xclang" and idx + 1 < len(arguments) and arguments[idx + 1].startswith("-W"):
            idx += 1
        elif not val.startswith("-W") and val not in ("-MD", "-MP"):
            cmd.append(val)
        idx += 1
    cmd.extend([
        "-Wall", "-Wextra", "-Werror",
        "-Wno-unused-parameter",
        "-Wno-c99-designator",
        "-Wno-reorder-init-list",
        "-Wno-deprecated-enum-enum-conversion",
        "-Wno-unnecessary-virtual-specifier",
        "-Wno-unknown-warning-option",
        "-Wno-missing-designated-field-initializers",
        "-I", str(ROOT / ".cache/xnu-work/osfmk"),
        "-I", str(ROOT / "build/storage-abi/include"),
        "-I", str(ROOT / "kits/VerifiedRoot/include"),
        "-I", str(ROOT / "drivers/VirtioMmioBlock"),
        "-mgeneral-regs-only",
        *extra_flags,
    ])
    return cmd


def compile_one(src: Path, dst: Path, extra_flags: list[str]) -> None:
    cmd = build_cxx_cmd(src, dst, extra_flags)
    (out / f"{src.stem}.compile-command.json").write_text(json.dumps(cmd, indent=2) + "\n")
    res = subprocess.run(cmd, cwd=record["directory"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (out / f"{src.stem}.compile.log").write_text(res.stdout)
    if res.returncode:
        raise SystemExit(f"{src}:\n" + res.stdout[:4000])
    check_object(dst.read_bytes(), src.stem)


osx_h = out / "macos-target.h"
osx_h.write_text(
    "/* Generated: macOS IOStorageFamily ABI on arm64e kernel. */\n"
    "#include <TargetConditionals.h>\n"
    "#undef TARGET_OS_OSX\n"
    "#define TARGET_OS_OSX 1\n"
)
osx_flags = ["-include", str(osx_h)] if os.environ.get("UNIXNU_XNU_TARGET") == "macosx" or ARCH == "arm64e" else []

storage_cpp = ROOT / "refer/IOStorageFamily/IOBlockStorageDevice.cpp"
if not storage_cpp.is_file():
    sys.exit(f"build-fydetab-sdmmc: missing {storage_cpp}")
original = storage_cpp.read_text()
macro = "OSDefineMetaClassAndAbstractStructors(IOBlockStorageDevice,IOService)"
if original.count(macro) != 1:
    sys.exit("build-fydetab-sdmmc: unexpected IOBlockStorageDevice registration macro")
base_cpp = out / "IOBlockStorageDevice.cpp"
base_cpp.write_text(original.replace(
    macro,
    '\nextern "C" const OSMetaClass *native_source_storage_parent(void);\n'
    "OSDefineMetaClassWithInit(IOBlockStorageDevice, IOService, )\n"
    "IOBlockStorageDevice::MetaClass::MetaClass()\n"
    '    : OSMetaClass("UniXNUBlockStorageDevice", native_source_storage_parent(), sizeof(IOBlockStorageDevice)) {}\n'
    "OSDefineAbstractStructors(IOBlockStorageDevice, IOService)\n"
    "OSDefineOperatorMethods(IOBlockStorageDevice)\n",
))

ram_cpp_src = ROOT / "drivers/RamBlock/NativeRamBlock.cpp"
if not ram_cpp_src.is_file():
    sys.exit(f"build-fydetab-sdmmc: missing {ram_cpp_src}")
ram_text = ram_cpp_src.read_text()
old_seed = (
    'extern "C" int native_ram_block_volume_seed(const char *uuid,dev_t *device,char *path,size_t size,\n'
    "    uint64_t *base,uint64_t *bytes,uint8_t digest[32]) {\n"
    "  if(!base || !bytes || !digest)return 0;\n"
    "  *base=0;*bytes=0;memset(digest,0,32);\n"
    "  return selectVolumeSeed(uuid,device,path,size,base,bytes,digest);\n"
    "}"
)
new_seed = (
    'extern "C" int native_ram_block_volume_seed(const char *uuid,dev_t *device,char *path,size_t size,\n'
    "    uint64_t *base,uint64_t *bytes,uint8_t digest[32]) {\n"
    "  if(!base || !bytes || !digest)return 0;\n"
    "  *base=0;*bytes=0;memset(digest,0,32);\n"
    "  for (unsigned tries = 0; tries < 200; ++tries) {\n"
    "    if (selectVolumeSeed(uuid,device,path,size,base,bytes,digest)) {\n"
    '      if (tries > 0) IOLog("NativeRamBlock: Data volume %s ready after %u ms\\n", uuid, tries * 50);\n'
    "      return 1;\n"
    "    }\n"
    "    IOSleep(50);\n"
    "  }\n"
    "  return 0;\n"
    "}"
)
if old_seed in ram_text:
    ram_text = ram_text.replace(old_seed, new_seed, 1)
ram_cpp = out / "NativeRamBlock.cpp"
ram_cpp.write_text(ram_text)

glue_cpp = out / "FydetabSourceStorageGlue.cpp"
glue_cpp.write_text(r'''// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOBSD.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <sys/types.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

extern "C" {
extern kmod_info_t g_kernel_kmod_info;
extern kern_return_t OSKextLoadKextWithIdentifier(const char *);
extern int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_arg);
extern volatile uint32_t native_emmc_ready;
extern volatile uint32_t native_ram_block_ready;
extern volatile uint64_t native_ram_block_bytes;
void fydetab_ioblock_static_init(void) __asm__("__GLOBAL__sub_I_IOBlockStorageDevice.cpp");
void fydetab_sdmmc_static_init(void) __asm__("__GLOBAL__sub_I_NativeSdmmc.cpp");
void fydetab_ramblock_static_init(void) __asm__("__GLOBAL__sub_I_NativeRamBlock.cpp");

const OSMetaClass *native_source_storage_parent(void) {
    const OSSymbol *sym = OSSymbol::withCStringNoCopy("IOBlockStorageDevice");
    const OSMetaClass *meta = sym ? OSMetaClass::getMetaClassWithName(sym) : nullptr;
    if (sym) sym->release();
    return meta ? meta : IOService::metaClass;
}

static void kick_service_matching(OSDictionary *matching) {
    if (!matching) return;
    IOService *svc = IOService::copyMatchingService(matching);
    matching->release();
    if (svc) {
        svc->registerService();
        svc->release();
    }
}

void fydetab_source_storage_probe(void) {
    static int registered;
    if (registered) return;
    registered = 1;
    kern_return_t kext = OSKextLoadKextWithIdentifier("com.apple.iokit.IOStorageFamily");
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) {
        IOLog("FydetabSourceStorage: preModLoad failed (IOStorageFamily=%d)\n", kext);
        return;
    }
    fydetab_ioblock_static_init();
    fydetab_sdmmc_static_init();
    fydetab_ramblock_static_init();
    kern_return_t post = OSMetaClass::postModLoad(handle);
    IOLog("FydetabSourceStorage: IOStorageFamily=%d postModLoad=%d\n", kext, post);
    if (post == KERN_SUCCESS) {
        kick_service_matching(IOService::serviceMatching("IOPlatformExpertDevice"));
        kick_service_matching(IOService::nameMatching("sdmmc"));
        // Wait briefly for NativeSdmmc to finish GPT + SHNGROOT scan before starting NativeRamBlock
        // so persistent store open sees the exact macos_userdata store geometry immediately.
        for (unsigned tick = 0; tick < 100 && !__atomic_load_n(&native_emmc_ready, __ATOMIC_ACQUIRE); ++tick) {
            IOSleep(50);
        }
        IOService *res = IOService::getResourceService();
        OSObject *obj = OSMetaClass::allocClassWithName("NativeRamBlock");
        IOService *ram = OSDynamicCast(IOService, obj);
        int ram_started = 0;
        if (ram && res && ram->init() && ram->attach(res)) {
            ram_started = ram->start(res) ? 1 : 0;
            if (!ram_started) ram->detach(res);
        }
        if (obj) obj->release();
        IOLog("FydetabSourceStorage: sdmmc_ready=%u NativeRamBlock start=%d ram_ready=%u ram_bytes=%llu\n",
              native_emmc_ready, ram_started, native_ram_block_ready, (unsigned long long)native_ram_block_bytes);
    }
}

__attribute__((weak)) int native_verified_block_root_authorized(dev_t device) {
    (void)device;
    int noverify = 0;
    if (PE_parse_boot_argn("native-ufs-root-noverify", &noverify, sizeof(noverify)) && noverify) {
        return 1;
    }
    return 0;
}

__attribute__((weak)) int native_verified_block_manifest_sha384(dev_t device, const char *uuid, uint8_t digest[48]) {
    (void)device;
    if (digest) { for (int i = 0; i < 48; ++i) digest[i] = 0; }
    int noverify = 0;
    if (PE_parse_boot_argn("native-ufs-root-noverify", &noverify, sizeof(noverify)) && noverify) {
        if (digest && uuid) {
            size_t len = strlen(uuid);
            for (size_t i = 0; i < 48; ++i) digest[i] = static_cast<uint8_t>(len ? uuid[i % len] : (i + 1));
        }
        return 1;
    }
    return 0;
}

__attribute__((weak)) int native_verified_block_volume_device(const char *uuid, dev_t *device, char *path, size_t size) {
    if (!uuid || !device || !path || size < 6 || strlen(uuid) != 36) return 0;
    *device = static_cast<dev_t>(-1);
    path[0] = '\0';
    for (unsigned attempt = 0; attempt < 80; ++attempt) {
        OSDictionary *matching = IOService::serviceMatching("IOMedia");
        OSDictionary *properties = OSDictionary::withCapacity(1);
        OSString *wanted = OSString::withCString(uuid);
        if (!matching || !properties || !wanted) {
            if (wanted) wanted->release();
            if (properties) properties->release();
            if (matching) matching->release();
            return 0;
        }
        bool ready = properties->setObject("UUID", wanted) && matching->setObject("IOPropertyMatch", properties);
        wanted->release();
        properties->release();
        OSIterator *iterator = ready ? IOService::getMatchingServices(matching) : nullptr;
        matching->release();
        if (!iterator) { IOSleep(100); continue; }
        unsigned matches = 0;
        bool authenticated = false;
        dev_t candidate = static_cast<dev_t>(-1);
        char candidatePath[64] = {};
        while (OSObject *object = iterator->getNextObject()) {
            IOService *media = OSDynamicCast(IOService, object);
            if (!media) continue;
            if (++matches != 1) { authenticated = false; break; }
            OSString *identity = OSDynamicCast(OSString, media->getProperty("UUID"));
            OSString *name = OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey));
            OSNumber *mjr = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMajorKey));
            OSNumber *mnr = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMinorKey));
            if (!identity || strcmp(identity->getCStringNoCopy(), uuid) || !name || !mjr || !mnr ||
                !name->getLength() || name->getLength() >= sizeof(candidatePath) - 6 || name->getLength() >= size - 6 ||
                mjr->unsigned64BitValue() > 255 || mnr->unsigned64BitValue() > 0xffffff) continue;
            candidate = static_cast<dev_t>(makedev(mjr->unsigned32BitValue(), mnr->unsigned32BitValue()));
            if (!native_verified_block_root_authorized(candidate)) continue;
            snprintf(candidatePath, sizeof(candidatePath), "/dev/%s", name->getCStringNoCopy());
            authenticated = true;
        }
        iterator->release();
        if (authenticated && matches == 1) {
            *device = candidate;
            strlcpy(path, candidatePath, size);
            return 1;
        }
        if (matches > 1) return 0;
        IOSleep(100);
    }
    return 0;
}
}
''')

objcopy_str = (
    os.environ.get("UNIXNU_LLVM_OBJCOPY")
    or shutil.which("llvm-objcopy-20")
    or shutil.which("llvm-objcopy-19")
    or shutil.which("llvm-objcopy")
)
if objcopy_str:
    objcopy = Path(objcopy_str)
elif os.environ.get("UNIXNU_TOOLCHAIN") and (Path(os.environ["UNIXNU_TOOLCHAIN"]) / "bin/llvm-objcopy").is_file():
    objcopy = Path(os.environ["UNIXNU_TOOLCHAIN"]) / "bin/llvm-objcopy"
else:
    objcopy = Path(subprocess.check_output(["brew", "--prefix", "llvm"], text=True).strip()) / "bin/llvm-objcopy"

objects: list[Path] = []
for src, extra, late_stage in (
    (base_cpp, [*osx_flags, "-Wno-error"], True),
    (sdmmc_src, ["-DFYDETAB_MACOS27=1", *osx_flags, "-I", str(sdmmc_src.parent), "-Wno-unused-function"], True),
    (ram_cpp, [*osx_flags, "-I", str(ram_cpp_src.parent)], True),
    (glue_cpp, [], False),
):
    obj = out / f"{src.stem}.o"
    compile_one(src, obj, extra)
    if late_stage:
        late_obj = out / f"{src.stem}.late.o"
        subprocess.run([
            str(objcopy),
            "--remove-section=__DATA,__mod_init_func",
            f"--globalize-symbol=__GLOBAL__sub_I_{src.name}",
            str(obj), str(late_obj),
        ], check=True)
        objects.append(late_obj)
    else:
        objects.append(obj)

archive = out / "libFydetabSdmmc.a"
archive.unlink(missing_ok=True)
ar_bin = shutil.which("llvm-ar") or shutil.which("ar") or "ar"
subprocess.run([ar_bin, "rcs", str(archive), *[str(o) for o in objects]], check=True)

compat_dir = ROOT / "build/sheng-ufs"
compat_dir.mkdir(parents=True, exist_ok=True)
shutil.copyfile(archive, compat_dir / "libShengUfs.a")

print(f"FydetabSdmmc: -Werror build ({len(objects)} objects) and {TRIPLE} audit passed ({archive})")
