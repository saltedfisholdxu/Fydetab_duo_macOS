"""Exercise the generated policy with actual Mesa pool code and mock GPU allocation."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
STAGER = HERE / "stage-icon-tls.py"
STAGE = runpy.run_path(str(STAGER))
MESA = Path(os.environ.get("MESA_SRC", "/Volumes/UnixnuWork/malimetal/src/mesa"))
C = MESA / "src/panfrost/vulkan/csf/panvk_vX_cmd_buffer.c"
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1].endswith(".c"):
    C = Path(sys.argv.pop(1))
C = C.resolve(strict=True)
VK = C.parents[1]
SOURCE = C.read_text()
MEM = (VK / "panvk_mempool.c").read_text()
INCLUDE = VK.parents[1]

# Real Mesa list implementation, slab allocation, pool init, reset and cleanup.
# Back BO descriptors by a tiny C stub. Never allocate device memory.
STUB = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "util/list.h"

struct panvk_device { int dummy; };
struct panvk_priv_bo { struct list_head node; size_t bo; };
struct panvk_bo_pool { struct list_head free_bos; };
struct panvk_pool_properties {
   size_t slab_size;
   bool prealloc, owns_bos;
   int create_flags;
};
struct panvk_pool {
   struct panvk_device *dev;
   struct panvk_pool_properties base, props;
   struct panvk_bo_pool *bo_pool, *big_bo_pool;
   struct list_head bos, big_bos;
   struct panvk_priv_bo *transient_bo;
   unsigned transient_offset, bo_count;
};
struct cmd_pool { struct panvk_bo_pool tls_bo_pool, tls_big_bo_pool; };
enum { VK_COMMAND_BUFFER_LEVEL_PRIMARY, VK_COMMAND_BUFFER_LEVEL_SECONDARY };
struct cmd_buffer {
   struct panvk_pool tls_pool;
   struct { unsigned level; } vk;
   struct { struct {
      struct { struct { unsigned size; uint64_t ptr; } tls, wls; } info;
      struct { void *cpu; uint64_t gpu; } desc;
   } tls; } state;
};
typedef int VkResult;
#define VK_ERROR_OUT_OF_HOST_MEMORY -1
#define VK_SYSTEM_ALLOCATION_SCOPE_DEVICE 1
#define p_atomic_dec(p) (--*(p))
#define p_atomic_inc(p) (++*(p))
#define p_atomic_read(p) (*(p))
#define ALIGN_POT(n, a) (((n)+(a)-1)&~((size_t)(a)-1))
#define MAX2(a, b) ((a)>(b)?(a):(b))
#define panvk_get_gpu_page_size(dev) 4096
#define pan_kmod_bo_size(size) (size)
#define simple_mtx_init(p,t) ((void)0)
#define pan_pool_init(p,s) ((p)->slab_size = (s))
#include <errno.h>
static size_t live;
static int panvk_priv_bo_create(struct panvk_device *d, size_t size, int flags,
                                int scope, struct panvk_priv_bo **out) {
   (void)d; (void)flags; (void)scope;
   *out = calloc(1,sizeof(**out));
   assert(*out);
   (*out)->bo = size;
   live += size;
   return 0;
}
static void panvk_priv_bo_unref(struct panvk_priv_bo *bo) {
   assert(bo && live >= bo->bo);
   live -= bo->bo;
   free(bo);
}
'''
CHECK = r'''
static void run(const char *client, const char *keep_env, bool drop) {
   struct cmd_pool obj = {0}, *pool = &obj;
   struct cmd_buffer cmd = {0}, *cmdbuf = &cmd;
   struct panvk_device *device = NULL;
   struct panvk_pool_properties tls_pool_props = {.slab_size=65536, .owns_bos=true};
   list_inithead(&pool->tls_bo_pool.free_bos);
   list_inithead(&pool->tls_big_bo_pool.free_bos);
   if (keep_env)
      assert(setenv("FYDETAB_TLS_KEEP_BIG", keep_env, 1) == 0);
   else
      assert(unsetenv("FYDETAB_TLS_KEEP_BIG") == 0);
   (void)client;
   POLICY
   struct panvk_pool *tls = &cmd.tls_pool;
   assert(tls->bo_pool == &pool->tls_bo_pool);
   assert(tls->big_bo_pool == (drop ? NULL : &pool->tls_big_bo_pool));
   // Execute the generated emit_tls allocation and descriptor write for
   // both levels, including one-sided descriptor failures and zero size.
   for (unsigned i = 0; i < 16; ++i) {
      unsigned writes = 0, allocations = 0;
      unsigned core_id_range = 19;
      cmd.vk.level = i & 1;
      cmd.state.tls.desc.cpu = (i & 2) ? &writes : NULL;
      cmd.state.tls.desc.gpu = (i & 4) ? 1 : 0;
      cmd.state.tls.info.tls.size = (i & 8) ? 1024 : 0;
      cmd.state.tls.info.tls.ptr = 0;
#define pan_query_thread_tls_alloc(props) 2048u
#define pan_get_total_stack_size(s, t, n) ((s)*(t)*(n))
#define panvk_cmd_alloc_dev_mem(c, p, s, a) \
      (assert((s) == (38u<<20) && (a) == 4096), ++allocations, ((struct { uint64_t gpu; }){42}))
#define GENX(name) name
#define pan_emit_tls(info, cpu) (++writes)
      EMIT_BODY
#undef pan_query_thread_tls_alloc
#undef pan_get_total_stack_size
#undef panvk_cmd_alloc_dev_mem
#undef GENX
#undef pan_emit_tls
      const bool need = (i & 8) && (!drop || (i & 7));
      assert(allocations == need && writes == !!(i & 2));
      assert(cmd.state.tls.info.tls.ptr == (need ? 42u : 0u));
   }
   for (int i=0;i<40;i++) {
      assert(panvk_pool_alloc_backing(tls, 65536));
      assert(panvk_pool_alloc_backing(tls, 38u<<20));
      assert(panvk_pool_alloc_backing(tls, 38u<<20));
      assert(live == 65536 + (76u<<20));
      assert(tls->bo_count == 3 && list_length(&tls->big_bos) == 2);
      if (i==39) panvk_pool_cleanup(tls);
      else panvk_pool_reset(tls);
      assert(tls->bo_count == 0 && !tls->transient_bo && list_is_empty(&tls->big_bos));
      assert(list_length(&pool->tls_bo_pool.free_bos) == 1);
      assert(list_length(&pool->tls_big_bo_pool.free_bos) == (drop ? 0u : 2u));
      assert(live == 65536 + (drop ? 0u : (76u<<20)));
      assert(panvk_bo_pool_free_count == (drop ? 1 : 3));
   }
   panvk_pool_cleanup(tls);
   panvk_bo_pool_cleanup(&pool->tls_bo_pool);
   panvk_bo_pool_cleanup(&pool->tls_big_bo_pool);
   assert(!live && !panvk_bo_pool_free_count);
}
int main(void) {
   run("iconservicesagent", NULL, true);
   run("WindowServer", NULL, true);
   run("Finder", NULL, true);
   run("NotificationCenter", NULL, true);
   run("Dock", NULL, true);
   run("MenuBarAgent", NULL, true);
   run("SecurityAgent", NULL, true);
   run(NULL, NULL, true);
   run("", NULL, true);
   run("Finder", "0", true);
   run("Finder", "2", true);
   run("Finder", "1", false);
   run("WindowServer", "1", false);
   puts("208 TLS allocation checks and 520 reset/cleanup cycles OK");
   return 0;
}
'''


class TestTLS(unittest.TestCase):
    def test_scoped_patch(self):
        new = STAGE["stage"](SOURCE)
        self.assertEqual(new.replace(STAGE["PATCHED"], STAGE["ORIGINAL"])
                         .replace(STAGE["GUARDED"], STAGE["ALLOC"])
                         .replace(STAGE["HEADERS"], ""), SOURCE)
        for bad in (new, SOURCE + SOURCE, SOURCE.replace(STAGE["INHERIT"], ""),
                    SOURCE.replace(STAGE["ALLOC"], ""), SOURCE + "use(cmdbuf->state.tls.info.tls.ptr);",
                    SOURCE.replace(".owns_bos = true,", ".owns_bos = false,"),
                    SOURCE.replace("panvk_pool_reset(&cmdbuf->tls_pool);", "")):
            with self.assertRaises(ValueError):
                STAGE["stage"](bad)

    def test_private_ninja_overlay(self):
        overlay = runpy.run_path(str(HERE / "stage-panvk-ninja.py"))["overlay"]
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve(strict=True)
            csf = Path(os.path.relpath(C, build))
            target = "src/panfrost/vulkan/libpanvk_v10.a.p/csf_panvk_vX_cmd_buffer.c.o"
            edge = f"build {target}: c_COMPILER {csf} || generated.h\n DEPFILE = x.d\n ARGS = -O2\n"
            unrelated = "build another.o: c_COMPILER other.c\n ARGS = -O2\n"
            patched = overlay(edge + unrelated, build, C)
            self.assertTrue(patched.endswith(unrelated))
            self.assertIn("c_COMPILER fydetab-csf/panvk_vX_cmd_buffer.c", patched)
            self.assertIn(f" ARGS = -iquote{csf.parent} -O2", patched)
            for bad in (unrelated, edge + edge, edge.replace("v10", "v12"), edge.replace(" ARGS", " FLAGS")):
                with self.assertRaises(ValueError):
                    overlay(bad, build, C)

    def test_guard(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"src/panfrost/vulkan/csf/panvk_vX_cmd_buffer.c"
            path.parent.mkdir(parents=True)
            path.write_text(SOURCE)
            alias = Path(d)/"alias"
            alias.symlink_to(path)
            for dest in [path, path.parent/"new.c", alias]:
                got = subprocess.run([sys.executable, "-B", STAGER, path, dest], capture_output=True)
                self.assertIn(b"private copy", got.stderr)
                self.assertNotEqual(got.returncode, 0)
            self.assertEqual(path.read_text(), SOURCE)
            self.assertFalse((path.parent/"new.c").exists())

    def test_reset(self):
        new = STAGE["stage"](SOURCE)
        code = STUB + MEM[MEM.index("#define PANVK_BO_POOL_MAX_FREE"):MEM.index("struct panvk_priv_mem\npanvk_pool_alloc_mem")]
        code += MEM[MEM.index("void\npanvk_pool_init("):MEM.index("void\npanvk_pool_get_bo_handles")]
        emit = new[new.index(STAGE["GUARDED"]):new.index("\n}", new.index(STAGE["GUARDED"]))]
        code += CHECK.replace("EMIT_BODY", emit).replace("POLICY", new[new.index("   /* Oversized TLS"):new.index("&tls_pool_props);")+len("&tls_pool_props);")])
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/"pool-test"
            subprocess.run(["clang","-x","c","-std=c11","-Wall","-Wextra","-Werror",
                            "-fsanitize=address,undefined","-fno-sanitize-recover=all",
                            "-I",str(INCLUDE),"-o",exe,"-"], env={**os.environ,"TMPDIR":d},
                           input=code, text=True,check=True)
            subprocess.run([exe], check=True, env={**os.environ,"TMPDIR":d})


if __name__ == "__main__":
    unittest.main()
