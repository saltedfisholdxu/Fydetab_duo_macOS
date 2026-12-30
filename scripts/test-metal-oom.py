#!/usr/bin/env python3
"""Exercise the macOS frontend's actual NBLOG, console and problem hooks, without a GPU."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", "/Volumes/FydetabMacOSWork"))
SRC = Path(os.environ.get("MALIMETAL_ROOT", WORK / "refs/Ken-u-MaliMetal")) / "metal-plugin"
PATCH = HERE / "0004-macos-device-oom-log-rate.patch"
if not PATCH.is_file():
    PATCH = HERE.parent / "patches/malimetal" / PATCH.name

PREFIX = r'''
#import <Foundation/Foundation.h>
#include <atomic>
#include <cassert>
#include <cstring>
#include <mutex>
#include <thread>
#include <vector>
static std::atomic<uint64_t> gProblems{},systemLogs{},consoleLogs{},hooks{},summaries{};
#define NSLog(...) (++systemLogs)
'''
MAIN = r'''
static void setup() {
 native_bridge_metal_set_console([](const char *line) {
  ++consoleLogs;
  assert(strlen(line)<=160);
  if(strstr(line,"device-OOM total=")==line) {
   unsigned long long n=0;
   assert(sscanf(line,"device-OOM total=%llu",&n)==1 && (n==32 || (n>=256 && n%256==0)));
   assert(strstr(line,"OutOfMemory(Device)"));
   ++summaries;
  }
 });
 native_bridge_metal_problem_hook=[](const char *){++hooks;};
}
static void tests() {
 NSString *a=@"native-metal: texture (fmt 115 836x836, 1 levels) refused: texture: OutOfMemory(Device)";
 NSString *b=@"native-metal: texture (fmt 260 836x836, 1 levels) refused: texture: OutOfMemory(Device)";
 for(int i=0;i<6137;i++) { NBLOG(@"%@",a); NBLOG(@"%@",b); }
 assert(gProblems==12274 && systemLogs==6 && hooks==6);
 assert(summaries==2*(1+6137/256) && consoleLogs==6+summaries);
 assert(!strcmp(gFirstProblem,b.UTF8String) && !strcmp(gLastProblems[1],a.UTF8String));
 // Exactly matching repeated OOMs must never suppress a changed error.
 const auto before=systemLogs.load();
 NBLOG(@"native-metal: texture (fmt 115 837x836, 1 levels) refused: texture: OutOfMemory(Device)");
 assert(systemLogs==before+1 && hooks==7);
 NSString *large=[@"x" stringByPaddingToLength:160 withString:@"x" startingAtIndex:0];
 NSString *embedded=[NSString stringWithFormat:@"x%C: OutOfMemory(Device)",(unichar)0];
 for(int i=0;i<10;i++) {
  NBLOG(@"render: Compile(NeedsInput(LinkedFunction))");
  NBLOG(@"native-metal: heap refused: heap: OutOfMemory(Host)");
  NBLOG(@"texture: OutOfMemory(Device) detail");
  NBLOG(@"%@: OutOfMemory(Device)",large);
  NBLOG(@"%@",embedded);
 }
 assert(systemLogs==before+51);
 // Priming does not spend the application's allowance.
 native_bridge_metal_quiet_problems(true);
 for(int i=0;i<5;i++)NBLOG(@"%@",a);
 native_bridge_metal_quiet_problems(false);
 assert(systemLogs==before+54);
 const auto next=systemLogs.load();
 for(int i=0;i<32;i++)NBLOG(@"different-%d: OutOfMemory(Device)",i);
 NBLOG(@"%@",a);
 assert(systemLogs==next+33);
 const auto s=summaries.load(), p=gProblems.load(), c=consoleLogs.load(), l=systemLogs.load();
 std::vector<std::thread> threads;
 for(int i=0;i<8;i++)threads.emplace_back([]{
  @autoreleasepool { for(int j=0;j<512;j++)NBLOG(@"concurrent: OutOfMemory(Device)"); }
 });
 for(auto &t:threads)t.join();
 assert(gProblems==p+4096 && summaries==s+17 && consoleLogs==c+20 && systemLogs==l+3);
 puts("PASS: exact OOM keys, alternating formats, telemetry, long/NUL bypass, novel errors, eviction and 8 threads");
}
int main(int argc, char **) {
 @autoreleasepool {
  setup();
  if(argc==1)tests();
  else {
   char line[512];
   while(fgets(line,sizeof line,stdin)) {
    line[strcspn(line,"\r\n")]=0;
    NBLOG(@"%s",line);
   }
   printf("messages=%llu console=%llu hook=%llu system=%llu summaries=%llu\n",
          gProblems.load(),consoleLogs.load(),hooks.load(),systemLogs.load(),summaries.load());
  }
 }
}
'''


def main():
    with tempfile.TemporaryDirectory(prefix="macos-metal-oom-") as directory:
        d = Path(directory)
        name = Path("frontend/NativeBridgeMetalFrontend.mm")
        (d / "frontend").mkdir()
        shutil.copyfile(SRC / name, d / name)
        subprocess.run(["patch", "-p1", "-F", "0", "-f", "-i", PATCH], cwd=d, check=True)
        src = (d / name).read_text()
        host = src[src.index("static std::mutex gProblemLock;"):src.index("// The render server does not get past")]
        (d / "test.mm").write_text(PREFIX + host + MAIN)
        subprocess.run(["xcrun", "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fobjc-arc",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-framework", "Foundation",
                        "test.mm", "-o", "test"], cwd=d, check=True)
        subprocess.run([d / "test"], check=True)
        for filename in sys.argv[1:]:
            raw = Path(filename).read_bytes().splitlines()
            data = b"".join(line.partition(b"fe: ")[2] + b"\n" for line in raw
                            if b"[iconservicesagent] fe: " in line and line.endswith(b": OutOfMemory(Device)"))
            print(f"{Path(filename).name}, iconservicesagent complete device OOM records:", flush=True)
            subprocess.run([d / "test", "replay"], input=data, check=True)


if __name__ == "__main__":
    main()
