"""Run with python3 -B test-metal-commit.py [PATH_TO_PLUGIN_OUT]. No source edits."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

import fydetab_commit_probe as probe


HARNESS = r"""
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <mutex>
#include <string>
#include <thread>
static bool gCountsSurfaceUse = true;
struct CommitRecord {uint64_t committedUs; int64_t scheduledUs; uint32_t index;};
static CommitRecord gCommitRing[32]{};
static std::mutex gCommitLock;
""" + probe.PROBE + r"""
int main() {
 std::string output;
 auto row=[&](const char *fmt,auto...args){
  assert(output.empty());
  char buf[91]; int n=snprintf(buf,sizeof(buf),fmt,args...);
  assert(n>0 && size_t(n)<sizeof(buf)); output=buf;
 };
 auto probe=[&](uint64_t t){output.clear(); fydePending(row,t); return output;};
 auto start=[](uint32_t n,uint64_t t){
  std::lock_guard<std::mutex> lock(gCommitLock);
  gCommitRing[n%32]={t,-1,n}; fydePublish(n);
 };
 assert(probe(2000000).empty());
 start(5518,100);
 assert(probe(1).empty() && probe(1000099).empty());
 assert(probe(1000100)=="EP5518 pending_ms=1000 phase=00 scheduled_us=-1");
 fydeMark(5518,fydeSubmit); fydeMark(5518,fydeFlushed); fydeMark(5518,fydeRuntime);
 // The callback can race return from nmb_command_buffer_commit.
 std::thread callback([]{fydeMark(5518,fydeCallback);});
 fydeMark(5518,fydeAccepted); callback.join();
 gCommitRing[5518%32].scheduledUs=389;
 start(5519,200);
 assert(probe(3000100)=="EP5518 pending_ms=3000 phase=2f scheduled_us=389");
 fydeMark(5518,fydeFinish); fydeMark(5518,fydeDone);
 fydeMark(5519,fydeSubmit); fydeMark(5519,fydeRefused);
 assert(probe(3000200)=="EP5519 pending_ms=3000 phase=11 scheduled_us=-1");
 start(5551,300); fydeMark(5519,fydeDone);
 assert(probe(3000300)=="EP5551 pending_ms=3000 phase=00 scheduled_us=-1");
 gCountsSurfaceUse=false;
 assert(probe(5000300).empty());
 gCountsSurfaceUse=true;
 fydeMark(5551,fydeDone);
 assert(probe(5000300).empty());
 start(UINT32_MAX,1); gCommitRing[31].scheduledUs=INT64_MAX;
 assert(!probe(UINT64_MAX).empty());
}
"""


def main():
    here = Path(__file__).resolve().parent
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, TMPDIR=tmp)
        host = Path(tmp) / "probe"
        subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-x", "c++", "-", "-o", host],
                       input=HARNESS, text=True, env=env, check=True)
        subprocess.run([host], env=env, check=True)
        print("PASS ASan/UBSan timing, callback order, ring reuse, refusal, process gate, format")
        if src is None:
            return
        for name, patch in (("NativeMaliMetalPlugin", probe.patch_plugin),
                            ("NativeBridgeMetalFrontend", probe.patch_frontend)):
            body = (src / (name + ".macos27.mm")).read_text()
            # Accept a generated source after staging as well as uninstrumented input.
            patched = ("gFydePhase" if name.endswith("Frontend") else "at[1] == 'P'") in body
            result = body if patched else patch(body)
            for bad in ("", body+body, result):
                try:
                    patch(bad)
                except ValueError:
                    continue
                raise AssertionError("unexpected success with malformed input")
            if name.endswith("Frontend"):
                assert result.count("fydeMark(") == 9
                assert result.count("fydePublish(") == 2
                assert result.count("fydePending(") == 2
                assert body.count("nmb_command_buffer_commit(") == result.count("nmb_command_buffer_commit(")
            else:
                assert result.count("at[1] == 'P'") == 1
                assert result.count("if (server) fyde_vkactive_enable();") == 1
                assert result.count("uint64_t slabs[14]") == 1
                assert result.count('if (server && !bootArgHas("mali-stock-slabs=1")) fyde_target_enable();') == 1
                assert result.count("fyde_target_enable();") == 1
                assert result.count("status: vktarget hit=") == 1
                assert result.count("fyde_target_stat(") == 6
                assert result.count("status: vktls req=") == 1
                assert result.count("slabs[7], slabs[8], slabs[9], slabs[10], slabs[11], slabs[12], slabs[13]") == 1
                assert result.count("fyde_vkactive_snapshot(&snapshot, sizeof snapshot)") == 1
                sample = result.index("fyde_vkactive_snapshot(&snapshot, sizeof snapshot)")
                summary = result.index("status: vkactive count=")
                assert result.index("void *statusThread(") < sample < summary < result.index("printMessageKinds();")
                for prefix in ('strncmp(at, "L lin ", 6)', 'strncmp(at, "N no-copy ", 10)'):
                    assert result.count(prefix) == 1
                assert "vkactive unavailable=" in result[sample:summary]
                assert "vkactive state=" in result[sample:summary]
            print("PASS commit markers and rejection of invalid or repeated staging", name)


if __name__ == "__main__":
    main()
