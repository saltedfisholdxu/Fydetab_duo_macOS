#!/usr/bin/env python3
"""Exercise the private PanVK staging and its actual reset/allocation code on mock BOs."""
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
STAGE = runpy.run_path(str(HERE / "stage-boot19-graphics.py"))
BASE = runpy.run_path(str(HERE / "test-icon-tls.py"))
SOURCE = BASE["MEM"]

# Match the fields and API the real Mesa code consumes. Keep atomics and
# intrusive lists real, but use tags rather than allocating any GPU memory.
HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "util/list.h"
#include "util/u_atomic.h"

#define VK_ERROR_OUT_OF_HOST_MEMORY -1
#define VK_ERROR_OUT_OF_DEVICE_MEMORY -2
#define VK_SYSTEM_ALLOCATION_SCOPE_DEVICE 1
#define PAN_KMOD_BO_FLAG_NO_MMAP 4u
#define ALIGN_POT(n, a) (((n)+(a)-1)&~((size_t)(a)-1))
#define MAX2(a, b) ((a)>(b)?(a):(b))
#define panvk_get_gpu_page_size(dev) 4096
#define pan_kmod_bo_size(size) (size)
#define simple_mtx_init(p,t) ((void)0)
#define pan_pool_init(p,s) ((p)->slab_size = (s))
#define getprogname() client
typedef int VkResult;
struct panvk_device { int n; };
struct panvk_priv_bo {
   struct list_head node;
   uint64_t refcnt;
   struct panvk_device *dev;
   size_t bo;
   unsigned flags;
   _Atomic int busy;
};
struct panvk_bo_pool { struct list_head free_bos; };
struct panvk_pool_properties {
   size_t slab_size;
   bool prealloc, owns_bos;
   unsigned create_flags;
   const char *label;
};
struct panvk_pool {
   struct panvk_device *dev;
   struct panvk_pool_properties base, props;
   struct panvk_bo_pool *bo_pool, *big_bo_pool;
   struct list_head bos, big_bos;
   struct panvk_priv_bo *transient_bo;
   unsigned transient_offset, bo_count;
};
static const char *client;
static _Atomic size_t created, freed, attempts;
static _Thread_local unsigned fail_next;
static _Thread_local unsigned locking;
static void enter(pthread_mutex_t *m) { assert(locking++ == 0); assert(pthread_mutex_lock(m)==0); }
static void leave(pthread_mutex_t *m) { assert(locking-- == 1); assert(pthread_mutex_unlock(m)==0); }
static int try_enter(pthread_mutex_t *m) {
   int rc=pthread_mutex_trylock(m);
   if(!rc) assert(locking++ == 0);
   return rc;
}
#define pthread_mutex_trylock(m) try_enter(m)
#define pthread_mutex_lock(m) enter(m)
#define pthread_mutex_unlock(m) leave(m)

static int panvk_priv_bo_create(struct panvk_device *d, size_t size, unsigned flags,
                                int scope, struct panvk_priv_bo **out) {
   assert(!locking && !*out && scope==VK_SYSTEM_ALLOCATION_SCOPE_DEVICE);
   attempts++;
   if (fail_next) {
      --fail_next;
      return VK_ERROR_OUT_OF_DEVICE_MEMORY;
   }
   *out = calloc(1,sizeof(**out));
   assert(*out);
   (*out)->bo = size;
   (*out)->dev = d;
   (*out)->flags = flags;
   (*out)->refcnt = 1;
   created++;
   return 0;
}
static void panvk_priv_bo_unref(struct panvk_priv_bo *bo) {
   assert(!locking && bo && bo->refcnt == 1 && !bo->busy);
   freed++;
   free(bo);
}
"""

CASES = r"""
static struct panvk_device devices[2];
enum { CS, DESC, TLS, OTHER, SLAB=65536, MAX_TLS=38*1024*1024 };
static const char *const names[]={"Command buffer CS pool","Command buffer descriptor pool",
                                  "TLS pool","Command buffer CS pool2"};
struct setup { struct panvk_pool p; struct panvk_bo_pool owner; };
static void setup(struct setup *s, int role, unsigned dev, unsigned flags) {
   struct panvk_pool_properties props = {.slab_size=SLAB,.owns_bos=true,
       .create_flags=flags,.label=names[role]};
   list_inithead(&s->owner.free_bos);
   panvk_pool_init(&s->p,&devices[dev],&s->owner,NULL,&props);
}
static struct panvk_priv_bo *allocate(struct setup *s, size_t n) {
   struct panvk_priv_bo *bo=panvk_pool_alloc_backing(&s->p,n);
   assert(bo && bo->dev==s->p.dev && bo->flags==s->p.props.create_flags &&
          bo->bo==n && bo->refcnt==1);
   return bo;
}
static void close_pool(struct setup *s) {
   panvk_pool_cleanup(&s->p);
   panvk_bo_pool_cleanup(&s->owner);
}
static void balanced(void) {
   assert(panvk_bo_pool_free_count==0 && !fyde_tls.bo && created==freed);
   for (unsigned i=0;i<3;i++) assert(fyde_bins[i].count==0);
}
static void replay(bool share) {
   struct setup slots[32]={0};
   for (unsigned i=0;i<32;i++) setup(&slots[i],CS,0,1);
   size_t start=created;
   for(unsigned i=0;i<160;i++) {
      struct setup *s=&slots[i%32];
      for(unsigned j=0;j<64;j++) allocate(s,SLAB);
      panvk_pool_reset(&s->p);
      assert(panvk_bo_pool_free_count<=1024);
   }
   size_t total=created-start;
   // Stock retains 16 idle pools of 64 BOs each. The remaining 16
   // reallocate on each turn. The shared reserve cycles one batch.
   assert(total==(share?64:6144));
   uint64_t stats[7]={0};
   assert(fyde_slab_stats(NULL,sizeof(stats))<0 && fyde_slab_stats(stats,32)<0);
   assert(fyde_slab_stats(stats,sizeof(stats))==(share?1:0));
   uint64_t extended[15]={0};
   extended[14]=0x1234;
   assert(fyde_slab_stats(extended,13*sizeof(*extended))==-1);
   assert(fyde_slab_stats(extended,sizeof(extended))==-1);
   assert(fyde_slab_stats(extended,14*sizeof(*extended))==(share?1:0));
   assert(!memcmp(stats,extended,sizeof(stats)) && extended[14]==0x1234);
   if(share) {
      assert(stats[0]==159*64 && !stats[1] && !stats[2] && stats[3]==64);
      pthread_mutex_lock(&fyde_lock);
      assert(fyde_slab_stats(stats, sizeof(stats))==-1);
      assert(fyde_slab_stats(extended,14*sizeof(*extended))==-1);
      pthread_mutex_unlock(&fyde_lock);
   }
   printf("PASS %s share=%d 160 resets x 64 slabs, %zu mock creates\n",client,share,total);
   for(unsigned i=0;i<32;i++) close_pool(&slots[i]);
   balanced();
}
static void isolation(void) {
   struct setup a,b,c,d,e,f;
   setup(&a,CS,0,1); setup(&b,CS,0,1); setup(&c,DESC,0,1);
   setup(&d,CS,1,1); setup(&e,CS,0,2); setup(&f,OTHER,0,1);
   struct panvk_priv_bo *bo=allocate(&a,SLAB);
   assert(allocate(&b,SLAB)!=bo);  // can't steal a live recording
   panvk_pool_reset(&a.p);
   assert(allocate(&c,SLAB)!=bo && allocate(&d,SLAB)!=bo &&
          allocate(&e,SLAB)!=bo && allocate(&f,SLAB)!=bo);
   assert(allocate(&b,SLAB)==bo);
   close_pool(&a);             // donor destroyed while borrower is active
   assert(bo->refcnt==1);
   panvk_pool_reset(&b.p);
   assert(allocate(&b,SLAB)==bo);
   bo->refcnt=2;
   panvk_pool_reset(&b.p);
   assert(!list_is_empty(&b.owner.free_bos)); // multi-ref BO stays private
   bo->refcnt=1;
   close_pool(&b); close_pool(&c); close_pool(&d); close_pool(&e); close_pool(&f);
   balanced();
}
static void tls_stats(void) {
   struct setup work,budget,other;
   setup(&work,TLS,0,4); setup(&budget,CS,0,1); setup(&other,TLS,0,0);
   allocate(&other,MAX_TLS+SLAB);   // not GPU-only
   allocate(&budget,MAX_TLS+SLAB);  // not the TLS pool
   close_pool(&other);
   close_pool(&budget);
   setup(&budget,CS,0,1);
   allocate(&work,SLAB);            // not a large slab
   allocate(&work,MAX_TLS+4096);
   panvk_pool_reset(&work.p);
   struct panvk_priv_bo *shared=allocate(&work,2*SLAB);
   shared->refcnt=2;
   fyde_recycle(&work.p,&work.p.big_bos);
   assert(!fyde_tls.bo && shared->refcnt==2);
   shared->refcnt=1;
   panvk_pool_reset(&work.p);
   assert(fyde_tls.bo==shared);
   for(unsigned i=0;i<512;i++) allocate(&budget,SLAB);
   panvk_pool_reset(&budget.p);
   allocate(&work,MAX_TLS);
   panvk_pool_reset(&work.p);       // not enough credits
   assert(fyde_tls.bo==shared);
   close_pool(&budget);
   allocate(&work,MAX_TLS);
   panvk_pool_reset(&work.p);       // replacement, not purge
   allocate(&work,MAX_TLS);        // exact hit also counts as a request
   panvk_pool_reset(&work.p);
   close_pool(&work);               // owner purge
   uint64_t out[14]={0}, legacy[7]={0};
   assert(fyde_slab_stats(out,sizeof(out))==1);
   assert(fyde_slab_stats(legacy,sizeof(legacy))==1 && !memcmp(out,legacy,sizeof(legacy)));
   const uint64_t expect[]={5,(MAX_TLS+4096)/1024,1,1,1,3,1};
   assert(!memcmp(out+7,expect,sizeof(expect)) && !out[6]);
   balanced();
   puts("PASS 7/14-word ABI, TLS requests, peak, oversize, refcount, budget, stores and owner purge");
}
static void tls(void) {
   struct setup a,b,c,d;
   setup(&a,TLS,0,4); setup(&b,TLS,0,4); setup(&c,TLS,1,4); setup(&d,CS,0,0);
   struct panvk_priv_bo *held=allocate(&a,MAX_TLS);
   panvk_pool_reset(&a.p);
   assert(fyde_tls.bo==held && panvk_bo_pool_free_count==608);
   assert(allocate(&b,MAX_TLS/2)!=held && allocate(&b,MAX_TLS+4096)!=held);
   assert(allocate(&c,MAX_TLS)!=held);
   panvk_pool_reset(&b.p);panvk_pool_reset(&c.p);
   assert(fyde_tls.bo==held && panvk_bo_pool_free_count==608);
   uint64_t stats[7]={0};
   assert(fyde_slab_stats(stats,sizeof(stats))==1 && stats[5]==38*1024);
   const uint64_t initial_hits=stats[2];
   for(unsigned i=0;i<800;i++) allocate(&d,SLAB);
   panvk_pool_reset(&d.p);
   assert(panvk_bo_pool_free_count==1024 && created-freed==417);
   assert(allocate(&b,MAX_TLS)==held);
   close_pool(&a);
   panvk_pool_reset(&b.p);
   assert(fyde_tls.bo==held);
   fail_next=1;
   assert(!panvk_pool_alloc_backing(&c.p,MAX_TLS) && fyde_tls.bo==held);
   // One retry after eviction. Never evict another device's cache.
   size_t n=attempts;
   fail_next=1;
   allocate(&b,MAX_TLS/2);
   assert(!fyde_tls.bo && attempts==n+2);
   panvk_pool_reset(&b.p);
   fail_next=2;
   assert(!panvk_pool_alloc_backing(&b.p,MAX_TLS) && !fyde_tls.bo && !fail_next);
   assert(fyde_slab_stats(stats,sizeof(stats))==1 && stats[2]==initial_hits+1 && !stats[5] && stats[6]==2);
   close_pool(&b); close_pool(&c); close_pool(&d);
   balanced();
}
static void tls_upgrade(void) {
   struct setup small,work,other,incompatible,budget;
   setup(&small,TLS,0,4); setup(&work,TLS,0,4); setup(&other,TLS,1,4);
   setup(&incompatible,TLS,0,5); setup(&budget,CS,0,0);
   // #68 held a 1216 KiB spare for most of the desktop session. Model
   // later demand with exact-size mock allocations, not a device trace.
   struct panvk_priv_bo *first=allocate(&small,1216*1024);
   panvk_pool_reset(&small.p);
   assert(fyde_tls.bo==first && panvk_bo_pool_free_count==19);
   allocate(&other,MAX_TLS);
   allocate(&incompatible,MAX_TLS);
   panvk_pool_reset(&other.p);
   panvk_pool_reset(&incompatible.p);
   assert(fyde_tls.bo==first);
   for(unsigned i=0;i<1005;i++) allocate(&budget,SLAB);
   panvk_pool_reset(&budget.p);
   allocate(&work,MAX_TLS);
   panvk_pool_reset(&work.p);
   assert(fyde_tls.bo==first && panvk_bo_pool_free_count==1024);
   // 152 credits in total fit 9.5 MiB including the old 19 credits.
   for(unsigned i=0;i<133;i++) allocate(&budget,SLAB);
   allocate(&work,MAX_TLS);
   allocate(&work,2*SLAB);
   struct panvk_priv_bo *middle=allocate(&work,152*SLAB);
   panvk_pool_reset(&work.p);
   assert(fyde_tls.bo==middle && panvk_bo_pool_free_count==1024);
   close_pool(&small);
   assert(fyde_tls.bo==middle);
   close_pool(&budget);
   assert(panvk_bo_pool_free_count==152);
   size_t n=created;
   for(unsigned i=0;i<32;i++) {
      allocate(&work,MAX_TLS);
      panvk_pool_reset(&work.p);
      assert(fyde_tls.bo && fyde_tls.bo->bo==MAX_TLS && panvk_bo_pool_free_count==608);
   }
   assert(created-n==1);
   printf("PASS TLS 1216 KiB -> largest affordable exact-size slab, %zu mock creates for 32 resets\n",created-n);
   close_pool(&work); close_pool(&other); close_pool(&incompatible);
   balanced();
}
static void *worker(void *arg) {
   uintptr_t id=(uintptr_t)arg;
   for(unsigned i=0;i<250;i++) {
      struct setup s;
      int role=(i+id)%3;
      setup(&s,role,id%2,role==TLS?4:1);
      struct panvk_priv_bo *batch[12];
      for(unsigned k=0;k<12;k++) {
         batch[k]=allocate(&s,role==TLS ? 2*SLAB : SLAB);
         assert(!atomic_exchange(&batch[k]->busy,1));
      }
      for(unsigned k=0;k<12;k++) assert(atomic_exchange(&batch[k]->busy,0)==1);
      close_pool(&s);
   }
   return NULL;
}
int main(int argc,char **argv) {
   assert(argc==3);
   client=argv[1];
   bool share=atoi(argv[2]);
   replay(share);
   if(!share) {
      struct setup disabled;
      setup(&disabled,TLS,0,4);
      allocate(&disabled,MAX_TLS); allocate(&disabled,MAX_TLS+4096);
      close_pool(&disabled);
      uint64_t out[14]={1};
      assert(fyde_slab_stats(out,sizeof(out))==0 && out[0]==1);
      assert(!fyde_tls_requests && !fyde_tls_peak_kib && !fyde_tls_stores && !fyde_tls_oversize);
      balanced();
      return 0;
   }
   isolation();
   tls_stats();
   tls();
   tls_upgrade();
   uint64_t before[14],after[14];
   assert(fyde_slab_stats(before,sizeof(before))==1);
   pthread_t threads[8];
   for (uintptr_t i=0;i<8;i++) assert(!pthread_create(&threads[i],NULL,worker,(void *)i));
   for (unsigned i=0;i<8;i++) assert(!pthread_join(threads[i],NULL));
   assert(fyde_slab_stats(after,sizeof(after))==1);
   unsigned batches=0;
   for(unsigned i=0;i<250;++i)
      for(unsigned j=0;j<8;++j) batches+=(i+j)%3==TLS;
   assert(after[7]-before[7]==12*batches && after[8]==before[8]);
   balanced();
   puts("PASS device/role/flags/refcount/lifetime, bounded TLS, OOM retry and 8 concurrent owners");
}
"""


class Slabs(unittest.TestCase):
    def test_policy(self):
        mem = STAGE["stage"](SOURCE)
        code = HARNESS + mem[mem.index("#define PANVK_BO_POOL_MAX_FREE"):mem.index("struct panvk_priv_mem\npanvk_pool_alloc_mem")]
        code += mem[mem.index("void\npanvk_pool_init("):mem.index("void\npanvk_pool_get_bo_handles")]
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "slabs"
            env = dict(os.environ, TMPDIR=d)
            subprocess.run(["clang", "-x", "c", "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-pthread",
                            "-I", str(BASE["MESA"] / "include"), "-I", str(BASE["INCLUDE"]), "-o", exe, "-"],
                           env=env, input=code + CASES, text=True, check=True)
            for proc, stock, active in [("WindowServer", "", 1), ("WindowServer", "1", 0),
                                        ("WindowServerHelper", "", 0), ("Finder", "", 0)]:
                subprocess.run([exe, proc, str(active)], check=True,
                               env=dict(env, FYDETAB_STOCK_SLABS=stock))

    def test_private_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            src = (BASE["VK"] / "panvk_mempool.c").resolve(strict=True)
            rel = Path(os.path.relpath(src, base))
            target = "src/panfrost/vulkan/libvulkan_panfrost.dylib.p/panvk_mempool.c.o"
            edge = f"build {target}: c_COMPILER {rel} || gen.h\n DEPFILE = x.d\n ARGS = -O2\n"
            for bad in ("", edge + edge, edge.replace("ARGS", "FLAGS")):
                with self.assertRaises(ValueError):
                    STAGE["overlay"](bad, base, src)
            for bad in (SOURCE * 2, STAGE["stage"](SOURCE), SOURCE.replace("MAX_FREE 1024", "MAX_FREE 1735")):
                with self.assertRaises(ValueError):
                    STAGE["stage"](bad)
            ninja = base / "fydetab.ninja"
            ninja.write_text(edge)
            out = base / "fydetab-csf/panvk_mempool.c"
            out.parent.mkdir()
            out.symlink_to(src)
            with self.assertRaises(ValueError):
                STAGE["install"](base, src)
            out.unlink()
            STAGE["install"](base, src)
            self.assertEqual(out.read_text(), STAGE["stage"](SOURCE))
            self.assertIn(f" ARGS = -iquote{rel.parent} -O2", ninja.read_text())
            self.assertEqual(src.read_text(), SOURCE)


if __name__ == "__main__":
    unittest.main()
