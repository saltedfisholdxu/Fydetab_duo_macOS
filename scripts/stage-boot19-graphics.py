"""Stage the WindowServer command-slab reuse policy in a private macOS PanVK build."""
from pathlib import Path
import re
import sys


SLABS = r"""
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

/* The Metal backend has separate VkCommandPools.  A pool-local free list can
 * consume the process-wide budget while a busy pool repeatedly allocates and
 * frees identical slabs.  Transfer only exact-size slabs at the SAME reset
 * point where Mesa would recycle them locally.  The allocation is device
 * scoped, never tied to a command-pool allocator.  No active BO is indexed. */
struct fyde_slab {
   struct panvk_priv_bo *bo;
   struct panvk_bo_pool *owner;
   unsigned flags;
};

struct fyde_bin {
   unsigned count, capacity;
   struct fyde_slab *slots;
};

/* Two ordinary lists and ONE exact-size GPU-only TLS slot across all
 * command pools. Limit TLS by bytes, never keep a per-command large cache. */
static struct fyde_slab fyde_cs[PANVK_BO_POOL_MAX_FREE];
static struct fyde_slab fyde_desc[PANVK_BO_POOL_MAX_FREE];
static struct fyde_slab fyde_tls;
static struct fyde_bin fyde_bins[] = {
   {0, PANVK_BO_POOL_MAX_FREE, fyde_cs},
   {0, PANVK_BO_POOL_MAX_FREE, fyde_desc},
   {0, 1, &fyde_tls},
};
static pthread_mutex_t fyde_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t fyde_once = PTHREAD_ONCE_INIT;
static bool fyde_enabled;
static uint64_t fyde_hits[3], fyde_evictions;
/* Request volume includes exact hits and allocations too large to cache.
 * Use relaxed atomics so oversized requests need no trip through fyde_lock.
 * The remaining counters are updated under the existing recycle/purge lock. */
static uint64_t fyde_tls_requests, fyde_tls_peak_kib;
static uint64_t fyde_tls_oversize, fyde_tls_shared, fyde_tls_budget;
static uint64_t fyde_tls_stores, fyde_tls_purges;

static void
fyde_configure(void)
{
   const char *prog = getprogname();
   const char *stock = getenv("FYDETAB_STOCK_SLABS");
   fyde_enabled = prog && !strcmp(prog, "WindowServer") &&
                  (!stock || strcmp(stock, "1"));
}

/* Read from the plugin's existing status timer. Do not block the worker,
 * expose memory addresses, or write to an undersized ABI buffer. */
__attribute__((visibility("default"))) int fyde_slab_stats(uint64_t *out, size_t bytes);
int
fyde_slab_stats(uint64_t *out, size_t bytes)
{
   if (!out || (bytes != 7 * sizeof(*out) && bytes != 14 * sizeof(*out)))
      return -1;
   pthread_once(&fyde_once, fyde_configure);
   if (!fyde_enabled)
      return 0;
   if (pthread_mutex_trylock(&fyde_lock) != 0)
      return -1;
   memcpy(out, fyde_hits, sizeof(fyde_hits));
   out[3] = fyde_bins[0].count;
   out[4] = fyde_bins[1].count;
   out[5] = fyde_tls.bo ? pan_kmod_bo_size(fyde_tls.bo->bo) >> 10 : 0;
   out[6] = fyde_evictions;
   if (bytes == 14 * sizeof(*out)) {
      out[7] = __atomic_load_n(&fyde_tls_requests, __ATOMIC_RELAXED);
      out[8] = __atomic_load_n(&fyde_tls_peak_kib, __ATOMIC_RELAXED);
      out[9] = fyde_tls_oversize;
      out[10] = fyde_tls_shared;
      out[11] = fyde_tls_budget;
      out[12] = fyde_tls_stores;
      out[13] = fyde_tls_purges;
   }
   pthread_mutex_unlock(&fyde_lock);
   return 1;
}

static struct fyde_bin *
fyde_bin_for(const struct panvk_pool *pool, bool large)
{
   if (pool->base.slab_size != 65536 ||
       !pool->props.owns_bos || !pool->bo_pool || pool->big_bo_pool ||
       !pool->props.label)
      return NULL;
   pthread_once(&fyde_once, fyde_configure);
   if (!fyde_enabled)
      return NULL;
   if (large &&
       (pool->props.create_flags & PAN_KMOD_BO_FLAG_NO_MMAP) &&
       !strcmp(pool->props.label, "TLS pool"))
      return &fyde_bins[2];
   if (large)
      return NULL;
   if (!strcmp(pool->props.label, "Command buffer CS pool"))
      return &fyde_bins[0];
   if (!strcmp(pool->props.label, "Command buffer descriptor pool"))
      return &fyde_bins[1];
   return NULL;
}

/* Charge a TLS allocation in whole 64 KiB credits. Local lists still
 * consume their old one-credit-per-BO allowance. */
static int32_t
fyde_cost(const struct panvk_priv_bo *bo)
{
   return (int32_t)((pan_kmod_bo_size(bo->bo) + 65535) >> 16);
}

static bool
fyde_reserve(int32_t units)
{
   int32_t n = p_atomic_read(&panvk_bo_pool_free_count);
   while (n <= PANVK_BO_POOL_MAX_FREE - units) {
      int32_t seen = p_atomic_cmpxchg(&panvk_bo_pool_free_count, n, n + units);
      if (seen == n)
         return true;
      n = seen;
   }
   return false;
}

/* All bin operations transfer exactly one existing owning reference.  The
 * owner tag is compared only under the mutex, never dereferenced. */
static struct panvk_priv_bo *
fyde_pop(struct fyde_bin *bin, unsigned index)
{
   struct panvk_priv_bo *bo = bin->slots[index].bo;
   bin->slots[index] = bin->slots[--bin->count];
   bin->slots[bin->count] = (struct fyde_slab){0};
   p_atomic_add(&panvk_bo_pool_free_count, -fyde_cost(bo));
   return bo;
}

static struct panvk_priv_bo *
fyde_acquire(struct panvk_pool *pool, size_t size)
{
   if (size < 65536)
      return NULL;
   struct fyde_bin *bin = fyde_bin_for(pool, size > 65536);
   if (!bin)
      return NULL;
   if (bin == &fyde_bins[2]) {
      const uint64_t kib = size >> 10;
      __atomic_fetch_add(&fyde_tls_requests, 1, __ATOMIC_RELAXED);
      uint64_t peak = __atomic_load_n(&fyde_tls_peak_kib, __ATOMIC_RELAXED);
      while (peak < kib &&
             !__atomic_compare_exchange_n(&fyde_tls_peak_kib, &peak, kib, false,
                                          __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {}
   }
   if (size > 38u * 1024 * 1024)
      return NULL;
   struct panvk_priv_bo *bo = NULL;
   pthread_mutex_lock(&fyde_lock);
   for (unsigned i = bin->count; i > 0; i--) {
      const struct fyde_slab *slot = &bin->slots[i - 1];
      if (slot->bo->dev == pool->dev && slot->flags == pool->props.create_flags &&
          pan_kmod_bo_size(slot->bo->bo) == size) {
         bo = fyde_pop(bin, i - 1);
         fyde_hits[bin - fyde_bins]++;
         break;
      }
   }
   pthread_mutex_unlock(&fyde_lock);
   return bo;
}

/* A small first TLS allocation used to occupy the only slot indefinitely.
 * Pick the largest eligible reset BO that fits the existing byte budget.
 * All access to the slot stays under fyde_lock. Only the displaced owning
 * reference leaves the lock, and acquisition still requires an exact fit. */
static void
fyde_recycle_tls(struct panvk_pool *pool, struct list_head *list)
{
   const unsigned flags = pool->props.create_flags;
   struct panvk_priv_bo *release = NULL;
   pthread_mutex_lock(&fyde_lock);
   struct panvk_priv_bo *old = fyde_tls.bo;
   if (old && (old->dev != pool->dev || fyde_tls.flags != flags)) {
      pthread_mutex_unlock(&fyde_lock);
      return;
   }
   const int32_t paid = old ? fyde_cost(old) : 0;
   const int32_t available = PANVK_BO_POOL_MAX_FREE -
                             p_atomic_read(&panvk_bo_pool_free_count) + paid;
   size_t best = old ? pan_kmod_bo_size(old->bo) : 65536;
   struct panvk_priv_bo *pick = NULL;
   list_for_each_entry(struct panvk_priv_bo, bo, list, node) {
      const size_t size = pan_kmod_bo_size(bo->bo);
      if (size <= best)
         continue;
      if (size > 38u * 1024 * 1024) {
         fyde_tls_oversize++;
         continue;
      }
      if (bo->dev != pool->dev)
         continue;
      if (p_atomic_read(&bo->refcnt) != 1) {
         fyde_tls_shared++;
         continue;
      }
      if (fyde_cost(bo) > available) {
         fyde_tls_budget++;
         continue;
      }
      pick = bo;
      best = size;
   }
   /* Other Mesa caches can consume credits concurrently. On a failed
    * reservation leave both the old slot and the reset list untouched. */
   if (pick && fyde_reserve(fyde_cost(pick) - paid)) {
      list_del(&pick->node);
      fyde_tls = (struct fyde_slab){pick, pool->bo_pool, flags};
      fyde_bins[2].count = 1;
      fyde_tls_stores++;
      release = old;
   } else if (pick) {
      fyde_tls_budget++;
   }
   pthread_mutex_unlock(&fyde_lock);
   if (release)
      panvk_priv_bo_unref(release);
}

static void
fyde_recycle(struct panvk_pool *pool, struct list_head *list)
{
   if (list_is_empty(list))
      return;
   const bool large = list == &pool->big_bos;
   struct fyde_bin *bin = fyde_bin_for(pool, large);
   if (!bin)
      return;
   if (large) {
      fyde_recycle_tls(pool, list);
      return;
   }
   pthread_mutex_lock(&fyde_lock);
   list_for_each_entry_safe(struct panvk_priv_bo, bo, list, node) {
      if (bo->dev != pool->dev || pan_kmod_bo_size(bo->bo) != 65536 ||
          p_atomic_read(&bo->refcnt) != 1)
         continue;
      if (bin->count == bin->capacity || !fyde_reserve(fyde_cost(bo)))
         break;
      list_del(&bo->node);
      bin->slots[bin->count++] =
         (struct fyde_slab){bo, pool->bo_pool, pool->props.create_flags};
   }
   pthread_mutex_unlock(&fyde_lock);
   /* Mesa handles any remaining local or over-budget BOs normally. */
}

/* An allocation may need pages retained by our spare TLS slab. Relinquish
 * that single slot on the requesting device and allow at most one retry. */
static bool
fyde_evict_tls(struct panvk_device *dev)
{
   struct panvk_priv_bo *bo = NULL;
   pthread_mutex_lock(&fyde_lock);
   if (fyde_tls.bo && fyde_tls.bo->dev == dev) {
      bo = fyde_pop(&fyde_bins[2], 0);
      fyde_evictions++;
   }
   pthread_mutex_unlock(&fyde_lock);
   if (!bo)
      return false;
   panvk_priv_bo_unref(bo);
   return true;
}

static void
fyde_purge(struct panvk_bo_pool *owner)
{
   pthread_once(&fyde_once, fyde_configure);
   if (!fyde_enabled)
      return;
   struct list_head release;
   list_inithead(&release);
   pthread_mutex_lock(&fyde_lock);
   for (unsigned k = 0; k < sizeof(fyde_bins) / sizeof(fyde_bins[0]); k++) {
      struct fyde_bin *bin = &fyde_bins[k];
      for (unsigned i = bin->count; i > 0; i--) {
         if (bin->slots[i - 1].owner == owner) {
            if (bin == &fyde_bins[2])
               fyde_tls_purges++;
            struct panvk_priv_bo *bo = fyde_pop(bin, i - 1);
            list_addtail(&bo->node, &release);
         }
      }
   }
   pthread_mutex_unlock(&fyde_lock);
   /* Driver frees and unmaps may block. Never hold fyde_lock across them. */
   list_for_each_entry_safe(struct panvk_priv_bo, bo, &release, node) {
      list_del(&bo->node);
      panvk_priv_bo_unref(bo);
   }
}
"""


def stage(src: str) -> str:
    def edit(before, after):
        nonlocal src
        if src.count(before) != 1:
            raise ValueError(f"unexpected PanVK source at {before!r}")
        src = src.replace(before, after)

    anchor = "#define PANVK_BO_POOL_MAX_FREE 1024\nstatic int32_t panvk_bo_pool_free_count;\n"
    if "fyde_bins" in src:
        raise ValueError("slab policy already installed")
    edit(anchor, anchor + SLABS)
    cleanup = "panvk_bo_pool_cleanup(struct panvk_bo_pool *bo_pool)\n{"
    edit(cleanup, cleanup + "\n   fyde_purge(bo_pool);")
    edit("if (p_atomic_read(&panvk_bo_pool_free_count) >= PANVK_BO_POOL_MAX_FREE) {",
         "if (!fyde_reserve(1)) {")
    edit("         p_atomic_inc(&panvk_bo_pool_free_count);\n", "")
    edit("   struct panvk_priv_bo *bo = NULL;\n\n   /* If there's a free BO",
         "   struct panvk_priv_bo *bo = fyde_acquire(pool, bo_sz);\n\n   /* If there's a free BO")
    edit("if (pool->bo_pool && bo_sz == pool->base.slab_size &&",
         "if (!bo && pool->bo_pool && bo_sz == pool->base.slab_size &&")
    edit("   } else {\n      if (pool->big_bo_pool) {",
         "   } else if (!bo) {\n      if (pool->big_bo_pool) {")
    create = """panvk_priv_bo_create(pool->dev, bo_sz, pool->props.create_flags,
                                 VK_SYSTEM_ALLOCATION_SCOPE_DEVICE, &bo);"""
    edit(create, create + """
         if (!bo && (result == VK_ERROR_OUT_OF_DEVICE_MEMORY ||
                     result == VK_ERROR_OUT_OF_HOST_MEMORY) && fyde_evict_tls(pool->dev)) {
            result = panvk_priv_bo_create(pool->dev, bo_sz, pool->props.create_flags,
                                          VK_SYSTEM_ALLOCATION_SCOPE_DEVICE, &bo);
         }""")
    reset = "      panvk_bo_pool_return(pool->bo_pool, &pool->bos);"
    edit(reset, "      fyde_recycle(pool, &pool->bos);\n" + reset)
    big = "   if (pool->big_bo_pool) {\n      panvk_bo_pool_return(pool->big_bo_pool, &pool->big_bos);"
    edit(big, "   fyde_recycle(pool, &pool->big_bos);\n" + big)
    return src


def overlay(text: str, base: Path, source: Path) -> str:
    edge = (r"^(build src/panfrost/vulkan/libvulkan_panfrost\.dylib\.p/panvk_mempool\.c\.o: c_COMPILER )"
            r"([^ \n]+/panvk_mempool\.c)( [^\n]*\n(?: DEPFILE[^\n]*\n)* ARGS = )")
    match = re.search(edge, text, re.MULTILINE)
    if not match or text.count("panvk_mempool.c.o: c_COMPILER ") != 1:
        raise ValueError("expected one PanVK mempool edge")
    relative = Path(match[2])
    if (base / relative).resolve(strict=True) != source:
        raise ValueError("unexpected PanVK mempool source")
    return (text[:match.start()] + match[1] + "fydetab-csf/panvk_mempool.c"
            + match[3] + f"-iquote{relative.parent} " + text[match.end():])


def install(base: Path, src: Path) -> None:
    base, src = base.resolve(strict=True), src.resolve(strict=True)
    manifest = base / "fydetab.ninja"
    target = base / "fydetab-csf/panvk_mempool.c"
    if (src.name != "panvk_mempool.c" or base.is_relative_to(src.parents[3])
            or not target.parent.is_dir() or target.parent.is_symlink()
            or any(p.is_symlink() or (p.exists() and p.stat().st_nlink != 1)
                   for p in (target, manifest))):
        raise ValueError("expected private macOS PanVK build")
    code = stage(src.read_text())
    ninja = overlay(manifest.read_text(), base, src)
    if not target.exists() or target.read_text() != code:
        target.write_text(code)
    manifest.write_text(ninja)
    print("Private macOS PanVK command slabs and one bounded TLS slot for WindowServer")


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]))
