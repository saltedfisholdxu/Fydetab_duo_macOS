"""Insert a bounded WindowServer commit probe into the staged macOS sources."""


def _replace(src: str, old: str, new: str) -> str:
    if src.count(old) != 1:
        raise ValueError(f"commit probe anchor missing or ambiguous: {old[:70]!r}")
    return src.replace(old, new, 1)


# Only numeric progress and timing, never resource identifiers or user content.
# Low bits accumulate because a callback can precede return from the submit call.
PROBE = r"""
enum FydePhase : uint32_t {
 fydeSubmit=1, fydeFlushed=2, fydeRuntime=4, fydeAccepted=8,
 fydeRefused=16, fydeCallback=32, fydeFinish=64, fydeDone=128
};
static constexpr unsigned fydeSlots=sizeof(gCommitRing)/sizeof(gCommitRing[0]);
static std::atomic<uint64_t> gFydePhase[fydeSlots]{};
static_assert(std::atomic<uint64_t>::is_always_lock_free);
static inline void fydePublish(uint32_t i) {
 if(gCountsSurfaceUse)gFydePhase[i%fydeSlots].store(uint64_t(i)<<32,std::memory_order_relaxed);
}
static inline void fydeMark(uint32_t i,FydePhase flag) {
 if(!gCountsSurfaceUse)return;
 auto &slot=gFydePhase[i%fydeSlots];
 uint64_t seen=slot.load(std::memory_order_relaxed);
 // A delayed callback must not overwrite an unrelated newer commit.
 while((seen>>32)==i && !slot.compare_exchange_weak(seen,seen|flag,std::memory_order_relaxed)){}
}
// Called by the existing status reader. Copy only the oldest outstanding
// record in the existing ring and do no formatting while holding its lock.
template<class Row> static void fydePending(Row &row,uint64_t now) {
 if(!gCountsSurfaceUse)return;
 uint32_t index=0,phase=0;
 uint64_t age=0;
 int64_t scheduled=-1;
 {
  std::lock_guard<std::mutex> lock(gCommitLock);
  for(const CommitRecord &r:gCommitRing) {
   if(!r.index || now<r.committedUs)continue;
   const uint64_t elapsed=now-r.committedUs;
   if(elapsed<1000000 || elapsed<=age)continue;
   const uint64_t v=gFydePhase[r.index%fydeSlots].load(std::memory_order_relaxed);
   if((v>>32)!=r.index || (v&fydeDone))continue;
   index=r.index;phase=uint32_t(v);age=elapsed;scheduled=r.scheduledUs;
  }
 }
 if(index)row("EP%u pending_ms=%llu phase=%02x scheduled_us=%lld",index,
              (unsigned long long)(age/1000),phase,(long long)scheduled);
}
"""


def patch_frontend(src: str) -> str:
    if "gFydePhase" in src:
        raise ValueError("commit probe already present")
    anchor = 'static const bool gCountsSurfaceUse=!strcmp(getprogname(),"WindowServer");'
    src = _replace(src, anchor, anchor + PROBE)
    for old, addition in (
        ("r.ageUs=self.committedUs-createdUs;r.work=encodedWork;", "fydePublish(index);"),
        ("submitBeginUs=nowUs();submitCpuBegin=cpuNumberNow();", "fydeMark(_commitIndex,fydeSubmit);"),
        ("}else flushSurfaces(_surfaces);", "fydeMark(_commitIndex,fydeFlushed);"),
        ("   self.submitted=YES;", "fydeMark(_commitIndex,fydeAccepted);"),
        ("self.failedLocally=YES;gCommitFailures++;", "fydeMark(_commitIndex,fydeRefused);"),
        ("NBCommandBuffer *commandBuffer=(__bridge_transfer NBCommandBuffer *)context;",
         "fydeMark(commandBuffer.commitIndex,fydeCallback);"),
        ("- (void)finish {\n flushSurfaces(_surfaces,\"done\");", "fydeMark(_commitIndex,fydeFinish);"),
        ("dispatch_group_leave(self->_handlers);", "fydeMark(self->_commitIndex,fydeDone);"),
    ):
        src = _replace(src, old, old + addition)
    old = "nmb_command_buffer_commit(_handle)"
    src = _replace(src, old, "(fydeMark(_commitIndex,fydeRuntime)," + old + ")")
    # Keep the original E rows for external telemetry readers. Put EP at the
    # front so even a full telemetry table has space for this single record.
    old = "auto ms=[](uint64_t us){return (unsigned long long)(us/1000);};"
    return _replace(src, old, "fydePending(row,nowUs());\n " + old)


# Matches the fixed C ABI in the private macOS creation_log.rs patch. Only
# WindowServer opts in. No device or pipeline callbacks on the sampling path.
VKACTIVE_ABI = r"""
struct FydeVkActiveRow {
    uint64_t state, pipeline, age_ms;
    uint32_t vertex_words, fragment_words;
    char first[28], last[28];
};
struct FydeVkSnapshot {
    uint64_t dropped;
    FydeVkActiveRow rows[4];
};
static_assert(sizeof(FydeVkActiveRow) == 88 && sizeof(FydeVkSnapshot) == 360);
extern "C" void fyde_vkactive_enable(void);
extern "C" void fyde_target_enable(void);
extern "C" uint64_t fyde_target_stat(uint32_t);
extern "C" int32_t fyde_vkactive_snapshot(FydeVkSnapshot *, size_t);
"""

VKACTIVE_SAMPLE = r"""
        // First on this tick, even before the telemetry and message locks.
        // Wall time within make(), including waits. No command buffer ID is implied.
        FydeVkSnapshot snapshot{};
        const int32_t active = fyde_vkactive_snapshot(&snapshot, sizeof snapshot);
        if (active < 0 || active > 4) {
            mlog("status: vkactive unavailable=%d", (int)active);
        } else {
            for (int32_t i = 0; i < active; ++i) {
                const auto &r = snapshot.rows[i];
                mlog("status: vkactive state=%llu p=%llu ms=%llu vs=%u fs=%u fn=%.27s,%.27s",
                     (unsigned long long)r.state, (unsigned long long)r.pipeline,
                     (unsigned long long)r.age_ms, (unsigned)r.vertex_words,
                     (unsigned)r.fragment_words, r.first, r.last);
            }
            // An explicit zero distinguishes an empty sample from a missing tick.
            mlog("status: vkactive count=%d dropped=%llu", (int)active,
                 (unsigned long long)snapshot.dropped);
        }
"""


def patch_plugin(src: str) -> str:
    if "at[1] == 'P'" in src:
        raise ValueError("EP filter already present")
    src = _replace(src, '#include "bridge/NativeMetalBridge.h"',
                   '#include "bridge/NativeMetalBridge.h"\n#include "bridge/NativeMetalObjects.h"')
    src = _replace(src, '#include "bridge/NativeMetalObjects.h"',
                   '#include "bridge/NativeMetalObjects.h"\n' + VKACTIVE_ABI)
    anchor = '        setenv("METAL2VULKAN_LOG_PIPELINES", "1", 0);'
    src = _replace(src, anchor, anchor + '\n        if (server) fyde_vkactive_enable();\n        if (server && !bootArgHas("mali-stock-slabs=1")) fyde_target_enable();')
    anchor = "        printMessageKinds();"
    src = _replace(src, anchor, VKACTIVE_SAMPLE + anchor)
    # The existing vkpipe counts are shader-translation hits, not driver hits.
    # Only report changes on the render server's existing 10-second timer.
    anchor = "        uint64_t work[10] = {};"
    src = _replace(src, anchor, r"""
        // Never wait on a pool lock for statistics. Resolve after the ICD is loaded.
        using SlabStats = int (*)(uint64_t *, size_t);
        static SlabStats sampleSlabs = nullptr;
        if (!sampleSlabs && gIcdHandle)
            sampleSlabs = reinterpret_cast<SlabStats>(dlsym(gIcdHandle, "fyde_slab_stats"));
        uint64_t slabs[14] = {};
        int sample = sampleSlabs ? sampleSlabs(slabs, sizeof slabs) : -2;
        if (sample == 1) {
            mlog("status: vkslabs reuse=%llu/%llu/%llu free=%llu/%llu tlsKiB=%llu evict=%llu",
                 slabs[0], slabs[1], slabs[2], slabs[3], slabs[4], slabs[5], slabs[6]);
            mlog("status: vktls req=%llu peakKiB=%llu over=%llu refs=%llu budget=%llu kept=%llu purge=%llu",
                 slabs[7], slabs[8], slabs[9], slabs[10], slabs[11], slabs[12], slabs[13]);
        } else
            mlog("status: vkslabs available=%d", sample);
        mlog("status: vktarget hit=%llu miss=%llu spareMiB=%llu evict=%llu oom=%llu",
             fyde_target_stat(0), fyde_target_stat(1), fyde_target_stat(2),
             fyde_target_stat(3), fyde_target_stat(4));
        static NmbShaderCacheStats previous{};
        NmbShaderCacheStats stats{};
        if (native_bridge_metal_shader_cache_stats(&stats) && memcmp(&previous, &stats, sizeof stats)) {
            mlog("status: vkcache load=%llu hit=%llu miss=%llu save=%llu trunc=%llu mismatch=%llu same=%llu readErr=%llu writeErr=%llu evict=%llu",
                 stats.driver_loads, stats.driver_hits, stats.driver_misses, stats.driver_saves,
                 stats.driver_truncated, stats.driver_mismatched, stats.driver_unchanged,
                 stats.read_failures, stats.write_failures, stats.evictions);
            mlog("status: vktranslate hit=%llu miss=%llu writes=%llu rejected=%llu",
                 stats.hits, stats.misses, stats.writes, stats.rejected);
            previous = stats;
        }
""" + anchor)
    old = "if (*at == 'G' || *at == 'J' || (*at == 'K' && commits++ < 10))"
    # Only the numeric telemetry rows. Do not enable dumps or capture surfaces.
    return _replace(src, old, old[:-1] + " || (*at == 'E' && at[1] == 'P')"
                    ' || !strncmp(at, "L lin ", 6) || !strncmp(at, "N no-copy ", 10))')
