// SPDX-License-Identifier: BSD-2-Clause-Patent
// Exercise the same sleeping work queue as the display with host locks.
#include <atomic>
#include <cassert>
#include <condition_variable>
#include <cstdio>
#include <mutex>
#include <thread>
#include <vector>
#include <cstdint>

struct IOLock {
    std::mutex mutex;
    std::condition_variable_any wait;
    bool stop=false;
};
static IOLock storage;
static int limit;
static std::vector<std::thread> threads;
using thread_t = std::thread *;
using wait_result_t = int;
constexpr int KERN_SUCCESS=0, THREAD_UNINT=0;
struct Quit {};
static IOLock *IOLockAlloc() { return limit<0 ? nullptr : &storage; }
static void IOLockFree(IOLock *) { assert(false); }
static void IOLockLock(IOLock *l) { l->mutex.lock(); }
static void IOLockUnlock(IOLock *l) { l->mutex.unlock(); }
static void IOLockSleep(IOLock *l, void *, int) {
    if (!l->stop) l->wait.wait(l->mutex);
    if (l->stop) { l->mutex.unlock(); throw Quit{}; }
}
static void IOLockWakeup(IOLock *l, void *, bool) { l->wait.notify_all(); }
static int kernel_thread_start(void (*fn)(void *,int),void *arg,thread_t *t) {
    if (int(threads.size())>=limit) return -1;
    threads.emplace_back([=]{try { fn(arg,0); } catch(Quit &) {}});
    *t=&threads.back();
    return 0;
}
static void thread_deallocate(thread_t) {}
#define FYDETAB_FOLIO_THREADS 1
#include "FolioScanout.h"

static void frames(unsigned seed, unsigned count) {
    using namespace folio;
    constexpr uint32_t rect[]={0,0,panelH,panelW};
    const unsigned stride=panelH*4+12;
    std::vector<uint8_t> src(stride*panelW+1);
    std::vector<uint32_t> dst(panelH*panelW+2,0xBAD);
    for(unsigned f=0;f<count;++f) {
        for(size_t i=0;i<src.size();++i)src[i]=uint8_t(i*5+(i>>17)+f*7+seed);
        assert(rotateCW(dst.data()+1,bytes,src.data()+1,src.size()-1,stride,rect,rect,false,nullptr));
        // No worker may access either buffer after rotateCW returns.
        for(unsigned y=0;y<panelW;++y) for(unsigned x=0;x<panelH;++x) {
            uint32_t pixel;
            __builtin_memcpy(&pixel,src.data()+1+y*stride+x*4,4);
            assert(dst[1+x*panelW+panelW-1-y]==pixel);
        }
        assert(dst.front()==0xBAD && dst.back()==0xBAD);
    }
}
int main(int argc,char **argv) {
    assert(argc==2);
    limit=argv[1][0]=='-' ? -1 : argv[1][0]-'0';
    frames(7,2);
    assert(int(threads.size())==(limit<0?0:limit));
    std::thread other(frames,188,4);
    frames(19,4);
    other.join();
    {
        std::lock_guard<std::mutex> hold(storage.mutex);
        storage.stop=true;
        storage.wait.notify_all();
    }
    for(auto &t:threads)t.join();
    assert(!folio::pool.out && !folio::pool.in && !folio::pool.busy);
    std::printf("PASS CW90 queue workers=%d padded unaligned frames, concurrent displays, lifetime\n",limit);
}
