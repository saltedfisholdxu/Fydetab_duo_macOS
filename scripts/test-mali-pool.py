"""Host fault injection for the real Mali BO and tiler-heap allocation paths."""
from pathlib import Path
import os
import re
import subprocess
import tempfile


MOCK = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <mutex>

constexpr unsigned kIOReturnSuccess=0, kIODirectionInOut=1, kIOMemoryMapperNone=2,
                   kIOMemoryPhysicallyContiguous=4, kIOMapInhibitCache=8, kernel_task=0;
using IOOptionBits=unsigned;
using IOByteCount=size_t;
using mach_vm_address_t=uintptr_t;
struct IOAddressRange { mach_vm_address_t address; size_t length; };
void PE_parse_boot_argn(const char *arg, unsigned *value, size_t) {
    if (!strcmp(arg,"mali-pool")) *value=2; // one granule
}

using IOLock=std::mutex;
bool failLock=false;
unsigned locks=0, held=0;
IOLock *IOLockAlloc() { if (failLock) return nullptr; ++locks; return new IOLock; }
void IOLockFree(IOLock *p) { assert(locks && !held); --locks; delete p; }
void IOLockLock(IOLock *p) { assert(p && !held); p->lock(); ++held; }
void IOLockUnlock(IOLock *p) { assert(p && held); --held; p->unlock(); }

int failAlloc=0;
std::map<void*,size_t> arrays;
template<class T> T *alloc(size_t n) {
    if (failAlloc && !--failAlloc) return nullptr;
    auto p=new T[n]();
    arrays[p]=n;
    return p;
}
template<class T> void drop(T *p,size_t n) {
    assert(p && arrays.at(p)==n);
    arrays.erase(p);
    delete[] p;
}
#define IONewZero(T,n) alloc<T>(n)
#define IONewZeroData IONewZero
#define IONewData IONewZero
#define IODelete(p,T,n) drop<T>(p,n)
#define IODeleteData IODelete

constexpr uint64_t poolPA=0x200000, privatePA=0x400000;
unsigned descriptors=0, privatePages=0, restores=0, poolPages=0;
bool failRanges=false, failBacking=false, partial=false, noKva=false;
bool granuleInUse();
struct IOMemoryDescriptor {
    bool ranges, prepared=false;
    size_t size;
    uint64_t pa;
    uint8_t *data;
    IOMemoryDescriptor(bool r,size_t n,uint64_t a)
        : ranges(r),size(n),pa(a),data(n ? new uint8_t[n] : nullptr) { ++descriptors; }
    static IOMemoryDescriptor *inTaskWithPhysicalMask(unsigned,unsigned,size_t n,uint64_t mask) {
        if (failBacking) return nullptr;
        return new IOMemoryDescriptor(false,n,mask==0x000000ffffe00000ULL ? poolPA : privatePA);
    }
    static IOMemoryDescriptor *withAddressRanges(IOAddressRange *,unsigned,unsigned,unsigned) {
        assert(granuleInUse() && !held);
        return new IOMemoryDescriptor(true,0,0);
    }
    unsigned prepare() { if (ranges && failRanges) return 1; prepared=true; return 0; }
    void complete() {
        assert(prepared);
        if (pa==privatePA) assert(!privatePages); // restore before unpin
        prepared=false;
    }
    void release() {
        assert(!prepared);
        if (ranges) assert(granuleInUse()); // range must be gone before reuse
        --descriptors;
        delete[] data;
        delete this;
    }
    uint64_t getPhysicalSegment(size_t off,IOByteCount *length,unsigned) {
        *length=partial ? 4096 : size;
        return partial && off ? 0 : pa+off;
    }
    void *getBytesNoCopy() { return noKva ? nullptr : data; }
};
using IOBufferMemoryDescriptor=IOMemoryDescriptor;
void pmap_set_cache_attributes(unsigned page,unsigned attr) {
    if (page < (privatePA >> 12)) {
        assert(page==(poolPA >> 12)+poolPages && attr==6);
        ++poolPages;
    } else if (attr==6) {
        assert(page==(privatePA >> 12)+privatePages);
        ++privatePages;
    } else {
        assert(attr==2 && privatePages);
        --privatePages;
        ++restores;
    }
}
"""

CTX = r"""
bool granuleInUse() { return gBoPool.g && gBoPool.g[0].used && gBoPool.inUse==1; }
constexpr unsigned kMaxHeapsPerCtx=2, kHeapCtxStride=64, kLeafCached=1;
struct Ctx { Bo *heapPool; uint64_t heapPoolVa; unsigned pt,as; };
uint64_t ctxKernelVaAligned(Ctx &,size_t,uint64_t) { return 0x1000000; }
bool ctxMapKernelBo(Ctx &,Bo *,uint64_t,uint64_t) { return true; }
int unmapped=0;
void vmUnmap(unsigned,uint64_t,size_t) { ++unmapped; }
"""

CHECKS = r"""
int main() {
    int client;
    failLock=true;
    boPoolInit();
    unsigned slot;
    assert(!gBoPool.g && !gPoolLock && !boPoolTake(1,&slot));
    failLock=false;
    failAlloc=1;
    boPoolInit();
    assert(!gBoPool.g && !locks);
    failBacking=true;
    boPoolInit();
    assert(!gBoPool.g && !locks && arrays.empty());
    failBacking=false;
    boPoolInit();
    assert(gPoolLock && locks==1 && poolPages==512 && gBoPool.granules==1);
    Bo *pooled=boCreate(kGranule,&client);
    assert(pooled && pooled->pooled && granuleInUse() && !boPoolTake(1,&slot));
    boRelease(pooled);
    assert(!granuleInUse() && !restores && !held && !gBoLive);

    // The range descriptor fails after the pool addresses have been collected.
    // No further backing, partial segments and absent KVA must all leave
    // the pool's cache attributes untouched, including on the fallback path.
    failRanges=true;
    failBacking=true;
    assert(!boCreate(kGranule,&client));
    failBacking=false;
    partial=true;
    assert(!boCreate(kGranule,&client));
    partial=false;
    noKva=true;
    assert(!boCreate(kGranule,&client));
    noKva=false;
    assert(!restores && !granuleInUse() && !gBoLive);
    Bo *fallback=boCreate(kGranule,&client);
    assert(fallback && !fallback->pooled && !granuleInUse() && privatePages==512);
    boRelease(fallback);
    assert(restores==512 && !privatePages && !gBoLive && descriptors==1);
    failRanges=false;

    // A context with its own existing heap metadata, so allocations 1/2
    // are the arrays. Allocation 7 is the second chunk's Bo after one map.
    uint8_t meta[2*kHeapCtxStride]={};
    Bo pool{};
    pool.kva=meta;
    Ctx ctx{&pool,0x2000,1,1};
    uint64_t base,head;
    for (int nth : {1,2,7}) {
        failAlloc=nth;
        assert(heapCreate(ctx,2,kGranule,2,&client,&base,&head)==-1);
        assert(!failAlloc && !gHeap[0].used && !gBoLive && !granuleInUse());
        assert(arrays.size()==1 && descriptors==1 && !held);
    }
    assert(unmapped==1);
    assert(heapCreate(ctx,1,kGranule,1,&client,&base,&head)==0);
    assert(granuleInUse() && base==ctx.heapPoolVa && head==0x1000000);
    heapFree(gHeap[0]);
    assert(unmapped==2 && !gBoLive && !granuleInUse());
    gBoPool.g[0].md->complete();
    gBoPool.g[0].md->release();
    IODeleteData(gBoPool.g,PoolGranule,1);
    IOLockFree(gPoolLock);
    assert(!locks && !held && arrays.empty() && !descriptors && restores==512);
    puts("PASS Mali BO pool failures, private page lifetime, heap rollback and reuse (ASan+UBSan)");
}
"""


def main():
    src = (Path(__file__).resolve().parents[1] / "package/Mali/Mali.cpp").read_text()

    def section(start, end):
        begin = src.index(start)
        return src[begin:src.index(end, begin)]

    code = (MOCK + section("struct Bo {", "// A buffer object over pages of a user task")
            + CTX + section("struct Heap {", "uint64_t ctxKernelVaAligned(")
            + section("void heapFree(Heap &h)", "// What a group keeps") + CHECKS)
    # Host tests model ownership and cache calls, not the AArch64 barriers.
    code = re.sub(r'__asm__ volatile\("dsb sy(?:\\n\\tisb)?" ::: "memory"\);', "(void)0;", code)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "pool"
        subprocess.run([os.environ.get("CXX", "clang++"), "-std=c++17", "-Wall", "-Wextra",
                        "-Werror", "-DFYDETAB_MACOS27", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", "-x", "c++", "-", "-o", exe],
                       input=code, text=True, check=True)
        subprocess.run([exe], check=True)


if __name__ == "__main__":
    main()
