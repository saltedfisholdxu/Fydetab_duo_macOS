#!/usr/bin/env python3
"""Offline icon translation + frontend specialized-name/EntryNotFound tests on macOS host."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

from stage_macos_metal import stage

SCRIPTS = Path(__file__).resolve().parent
DEVICE = SCRIPTS.parent
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", SCRIPTS.parents[1]))
SRC = Path(os.environ.get("M2V", "/Volumes/UnixnuWork/malimetal/m2v"))
PLUGIN = Path(os.environ.get("MALIMETAL_ROOT", WORK / "refs/Ken-u-MaliMetal")) / "metal-plugin"


def append(path, text):
    with path.open("a") as f:
        f.write("\n" + text + "\n")


def run_rust_alias_probe(root):
    # A disposable translator can include a probe next to its private compiler
    # functions without widening the API or changing the shared checkout.
    shutil.copytree(SRC / "crates", root / "crates", ignore=shutil.ignore_patterns("target"))
    manifest = (SRC / "Cargo.toml").read_text()
    for name in ("runtime", "validation"):
        manifest = manifest.replace(f'    "crates/metal2vulkan-{name}",\n', "")
    (root / "Cargo.toml").write_text(manifest)
    shutil.copyfile(WORK / "cache/malimetal/bridge-out/Cargo.lock", root / "Cargo.lock")
    patch = DEVICE / "patches/malimetal/0006-macos-private-alias.patch"
    subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", patch], cwd=root, check=True)
    patch = DEVICE / "patches/malimetal/0009-macos-linked-displacement.patch"
    subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", patch], cwd=root, check=True)
    translator = root / "crates/metal2vulkan"
    src = translator / "src"
    append(translator / "Cargo.toml", '[[bin]]\nname = "alias_probe"\npath = "src/alias_probe.rs"')
    append(src / "lib.rs", "pub use pipeline::compile::boot_alias_probe;")
    append(src / "pipeline/compile.rs", 'include!("boot_alias_probe.rs");')
    shutil.copyfile(SCRIPTS / "test-metal-alias.rs", src / "pipeline/boot_alias_probe.rs")
    (src / "alias_probe.rs").write_text("""fn main() {
    std::thread::Builder::new().stack_size(16 * 1024 * 1024)
        .spawn(metal2vulkan::boot_alias_probe).unwrap().join().unwrap();
}
""")
    env = dict(os.environ, CARGO_TARGET_DIR=str(root / "target"),
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_INCREMENTAL="0", FYDE_SPIRV="1")
    subprocess.run(["cargo", "+1.98.0", "run", "--offline", "--quiet",
                    "--config", 'source.crates-io.replace-with="rsproxy-sparse"',
                    "--config", 'source.rsproxy-sparse.registry="sparse+https://rsproxy.cn/index/"',
                    "-p", "metal2vulkan", "--bin", "alias_probe"], cwd=root, env=env, check=True)


def run_frontend_0005_probe(root):
    """Compile the actual staged 0005 frontend methods with a mock bridge under ASan+UBSan."""
    staged = root / "metal-src"
    stage(PLUGIN, staged)
    fe = (staged / "frontend/NativeBridgeMetalFrontend.mm").read_text(encoding="utf-8")

    # Extract the real patched nb_newFunctionWithName: + newFunctionWithDescriptor: implementation
    impl_at = fe.index("@implementation NBLibrary")
    start = fe.index("- (id<MTLFunction>)nb_newFunctionWithName:(NSString *)name", impl_at)
    end = fe.index("- (NSArray<NSString *> *)functionNames {", start)
    methods = fe[start:end]

    harness = r'''
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

struct NmbLibrary { int id; };
struct NmbFunction {
    std::string name;
    uint64_t type;
    std::string alias;
};
struct NmbConstant {
    uint64_t type;
    uint64_t index;
    const char *name;
    const void *bytes;
    uint64_t length;
};

static std::string gLastErr;
static int gProblems = 0;
static std::string gFirstProblem;
static std::vector<std::string> gConsoleLines;
static bool gFailAlias = false;
static uint64_t gNextFuncType = MTLFunctionTypeVisible;
static const char *gProgName = "Finder";

static const char *mock_progname() { return gProgName; }
#define getprogname mock_progname

static NSString *lastError() { return [NSString stringWithUTF8String:gLastErr.c_str()]; }
static NSError *nbError(NSString *msg) {
    return [NSError errorWithDomain:@"NBTest" code:1 userInfo:@{NSLocalizedDescriptionKey: msg ?: @"?"}];
}
static void forwardConsole(const char *line) {
    if (line) gConsoleLines.emplace_back(line);
}
static void noteProblem(NSString *what) {
    gProblems++;
    if (gFirstProblem.empty() && what) gFirstProblem = what.UTF8String;
}
static uint64_t nowUs() { return 1000; }
struct Timer { void add(uint64_t) {} } gTimeFunction;
static std::string gJournalPath;
static uint64_t gJournalBegan = 0;
static void journal(const std::string &) {}
static std::string quartzCoreCallers() { return ""; }

static bool methodABI(id obj, SEL sel, const char *) {
    return [obj respondsToSelector:sel];
}
static uint64_t constantBytes(MTLDataType) { return 4; }
@protocol NBOriginalConstantValue
- (MTLDataType)dataType;
- (const void *)data;
- (NSUInteger)index;
- (NSString *)name;
@end
@interface MTLFunctionConstantValues (NBTestPrivate)
- (NSArray *)newIndexedConstantArray;
- (NSArray *)newNamedConstantArray;
@end

static NmbFunction *nmb_function_new_specialized(NmbLibrary *lib, const char *name, const NmbConstant *, uint32_t) {
    if (lib->id == 232 && (!strcmp(name, "_conv3x3sym") || !strcmp(name, "_outerGorS"))) {
        gLastErr = std::string("specialized function: Compile(InvalidDescriptor(EntryNotFound { requested: \"") +
                   name + "\", available: 232 }))";
        return nullptr;
    }
    if (!strcmp(name, "bad_compile")) {
        gLastErr = "specialized function: Compile(NeedsInput(FunctionConstant))";
        return nullptr;
    }
    return new NmbFunction{name, gNextFuncType, ""};
}
static NmbFunction *nmb_function_new_specialized_zero_rest(NmbLibrary *l, const char *n, const NmbConstant *c, uint32_t k) {
    return nmb_function_new_specialized(l, n, c, k);
}
static uint64_t nmb_function_type(NmbFunction *f) { return f ? f->type : 0; }
static int nmb_function_set_link_alias(NmbFunction *f, const char *alias) {
    if (gFailAlias) { gLastErr = "mock alias fail"; return 0; }
    f->alias = alias ? alias : "";
    return 1;
}

@interface NBLibrary : NSObject
@property(nonatomic) NmbLibrary *handle;
- (id<MTLFunction>)newFunctionWithName:(NSString *)name;
- (id<MTLFunction>)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)values error:(NSError **)error;
- (id<MTLFunction>)nb_newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)values zeroRest:(BOOL)zeroRest error:(NSError **)error;
- (id<MTLFunction>)newFunctionWithDescriptor:(MTLFunctionDescriptor *)d error:(NSError **)error;
@end

@interface NBFunction : NSObject
@property(nonatomic) NmbFunction *handle;
@property(nonatomic, copy) NSString *name;
@property(nonatomic) MTLFunctionType functionType;
@property(nonatomic) std::string constantsText;
@property(nonatomic, strong) NBLibrary *library;
@property(nonatomic, strong) MTLFunctionConstantValues *constantValues;
@end
@implementation NBFunction
- (void)dealloc { delete _handle; }
@end
static NBFunction *ciKernelFunction(NBLibrary *, NSString *) { return nil; }

@implementation NBLibrary
- (id<MTLFunction>)newFunctionWithName:(NSString *)name {
    return [self nb_newFunctionWithName:name constantValues:[MTLFunctionConstantValues new] zeroRest:NO error:NULL];
}
- (id<MTLFunction>)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)values error:(NSError **)error {
    return [self nb_newFunctionWithName:name constantValues:values zeroRest:NO error:error];
}
''' + methods + r'''
@end

int main(void) { @autoreleasepool {
    NmbLibrary lib232{232}, lib566{566};
    NBLibrary *ciStdlib = [NBLibrary new]; ciStdlib.handle = &lib232;
    NBLibrary *ciFilters = [NBLibrary new]; ciFilters.handle = &lib566;

    // 1. CoreImage probing ci_stdlib_stitchable(232) with error:NULL must NOT call noteProblem!
    for (NSString *sym in @[@"_conv3x3sym", @"_outerGorS"]) {
        id f0 = [ciStdlib newFunctionWithName:sym constantValues:[MTLFunctionConstantValues new] error:NULL];
        assert(f0 == nil);
        assert(gProblems == 0 && gFirstProblem.empty());
        // Next library in CoreImage search array (566) succeeds!
        id f1 = [ciFilters newFunctionWithName:sym constantValues:[MTLFunctionConstantValues new] error:NULL];
        assert(f1 != nil);
    }

    // 2. Non-NULL error EntryNotFound MUST still report via noteProblem and populate *error.
    NSError *err = nil;
    id fMiss = [ciStdlib newFunctionWithName:@"_conv3x3sym" constantValues:[MTLFunctionConstantValues new] error:&err];
    assert(fMiss == nil && err != nil && gProblems == 1);

    // 3. error:NULL with a non-EntryNotFound compile error MUST still report via noteProblem.
    id fBad = [ciStdlib newFunctionWithName:@"bad_compile" constantValues:[MTLFunctionConstantValues new] error:NULL];
    assert(fBad == nil && gProblems == 2);

    // 4. Generalized specializedName alias works across ALL processes (Finder, NotificationCenter,
    //    iconservicesagent) and ALL symbols (custom_fn, custom_blend), and does NOT pollute noteProblem!
    gProblems = 0; gFirstProblem.clear(); gConsoleLines.clear();
    for (const char *proc : {"Finder", "NotificationCenter", "Dock", "iconservicesagent"}) {
        gProgName = proc;
        for (NSString *spec in @[@"custom_fn", @"custom_blend"]) {
            gNextFuncType = MTLFunctionTypeVisible;
            MTLFunctionDescriptor *d = [MTLFunctionDescriptor functionDescriptor];
            d.name = @"clampToEdges_v1";
            d.specializedName = spec;
            NSError *e = nil;
            NBFunction *fn = (NBFunction *)[ciFilters newFunctionWithDescriptor:d error:&e];
            assert(fn != nil && e == nil);
            assert(fn.handle->alias == spec.UTF8String);
        }
    }
    assert(gProblems == 0 && gFirstProblem.empty());
    assert(gConsoleLines.size() == 8);
    assert(gConsoleLines[0].find("b17 private alias") != std::string::npos);

    // 5. Non-visible functions (Vertex/Fragment) with specializedName (RenderBox v.../f...)
    //    must NOT receive a link_alias.
    for (uint64_t ty : {(uint64_t)MTLFunctionTypeVertex, (uint64_t)MTLFunctionTypeFragment}) {
        gNextFuncType = ty;
        MTLFunctionDescriptor *d = [MTLFunctionDescriptor functionDescriptor];
        d.name = @"primitive_custom_fragment_depth";
        d.specializedName = @"f_012345";
        NSError *e = nil;
        NBFunction *fn = (NBFunction *)[ciFilters newFunctionWithDescriptor:d error:&e];
        assert(fn != nil && e == nil);
        assert(fn.handle->alias.empty());
    }

    // 6. Same specializedName == name does not set link_alias.
    gNextFuncType = MTLFunctionTypeVisible;
    MTLFunctionDescriptor *same = [MTLFunctionDescriptor functionDescriptor];
    same.name = @"glassHighlight_v1";
    same.specializedName = @"glassHighlight_v1";
    NBFunction *fnSame = (NBFunction *)[ciFilters newFunctionWithDescriptor:same error:NULL];
    assert(fnSame != nil && fnSame.handle->alias.empty());

    puts("PASS: 0005 frontend EntryNotFound silent probe + generalized visible specializedName (ASan+UBSan)");
} return 0; }
'''
    probe_mm = root / "probe_0005.mm"
    probe_mm.write_text(harness, encoding="utf-8")
    exe = root / "probe_0005"
    subprocess.run(
        ["clang++", "-std=c++17", "-fobjc-arc", "-O1", "-Wall", "-Wextra", "-Werror",
         "-Wno-unused-function", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
         str(probe_mm), "-framework", "Foundation", "-framework", "Metal", "-o", str(exe)],
        check=True,
    )
    subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="metal-icon-link-") as directory:
        root = Path(directory)
        run_frontend_0005_probe(root)
        run_rust_alias_probe(root)
