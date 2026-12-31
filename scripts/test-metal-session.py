#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Probe the real bridge's Core Image lookup and QuartzCore option selection."""
import argparse
import os
import subprocess
import tempfile
from pathlib import Path
from stage_macos_metal import stage

DEVICE = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("FYDETAB_MACOS_WORK", DEVICE.parent))
PLUGIN = Path(os.environ.get("MALIMETAL_ROOT", WORK / "refs/Ken-u-MaliMetal")) / "metal-plugin"


def section(src, start, end):
    a = src.index(start)
    return src[a:src.index(end, a)]


HEAD = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurfaceRef.h>
#import <objc/message.h>
#include <atomic>
#include <string>
#include <vector>
#include <cassert>
#include <cstring>
#include <dlfcn.h>
static bool mask=false;
static const char *genericValue,*termValue;
static bool nativeCA, missingReader, missingOption, rejectDisable, rejectForce;
static bool options[8];
static const char *loginValue,*iconValue,*grantValue;
static const char *proc;
static const char *processName(){return proc;}
static std::vector<std::string> ncLogs;
static void forwardConsole(const char *line){ncLogs.emplace_back(line);}
static uint64_t packedSwizzle(MTLTextureSwizzleChannels s) {
 return (1ull<<32)|(uint64_t)s.red|((uint64_t)s.green<<8)|((uint64_t)s.blue<<16)|((uint64_t)s.alpha<<24);
}
static bool bootArgHas(const char *){return false;}
static bool bootArgValue(const char *name,char *v,size_t n){
 const char *value=!strcmp(name,"mali-login-metal")?loginValue:
  !strcmp(name,"mali-icon-metal")?iconValue:!strcmp(name,"mali-plugin-grant")?grantValue:
  !strcmp(name,"mali-term-metal")?termValue:
  !strcmp(name,"ca-generic")?genericValue:
  !strcmp(name,"ca-mask-safe") && mask?"1":nullptr;
 if(!value)return false;
 strlcpy(v,value,n);return true;
}
static void mlog(const char *,...){}
static unsigned seen;
static const char *option(unsigned i){
 const char *list[]={"CA_DISABLE_RENDER","CA_DISABLE_BACKDROP_COMPUTE","CA_DISABLE_INLINE_SDFS",
  "CA_FORCE_TRIPLE_BUFFERED_LATENCY","CA_DISABLE_SDF_BLEND_OPTIMIZATIONS","CA_DISABLE_INLINE_SDFS2",
  "CA_FORCE_GENERIC_SHADERS", "CA_DISABLE_GENERIC_SHADERS", nullptr};
 if(missingOption && i==7)return "CA_DISABLE_GENERIC_SHADERS_EXTRA";
 return list[i];
}
static bool current(unsigned i){assert(i<8);return options[i];}
static void enable(unsigned i,bool on){
 assert((i && i<5 && on) || i==6 || i==7);
 seen|=1u<<i;
 if((i==7 && on && rejectDisable) || (i==6 && !on && rejectForce))return;
 options[i]=on;
}
static void *lookup(void *, const char *name) {
 if(nativeCA)return dlsym(RTLD_DEFAULT,name);
 if(!strcmp(name,"CAGetDebugOption"))return missingReader?nullptr:(void *)current;
 if(!strcmp(name,"CASetDebugOption"))return (void *)enable;
 if(!strcmp(name,"CAGetDebugOptionEnvVariableName"))return (void *)option;
 return nullptr;
}
"""
MAIN = r"""
int main(int argc,char **) {@autoreleasepool{
 // Evaluate the actual allowlist and opt-outs, including the broad diagnostic grants.
 for(auto grant: {"","*","ALL","SecurityAgent,iconservicesagent"}) {
  grantValue=grant;
  for(auto login: {"","0","1","10","bad"})for(auto icon: {"","0","1","00","bad"}) {
   loginValue=*login?login:nullptr;iconValue=*icon?icon:nullptr;
   proc="Terminal";
   for(auto term: {"", "0", "1", "10", "01", "bad"}) {
    termValue=*term?term:nullptr;
    assert(clientProcess()==!strcmp(term,"1"));
    assert(!skipClientMetal("TerminalHelper"));
   }
   termValue=nullptr;
   proc="SecurityAgent";assert(clientProcess()==!strcmp(login,"1"));
   proc="iconservicesagent";assert(clientProcess()==(strcmp(icon,"0")!=0));
   for(auto regular: {"Weather","loginwindow","Finder","Dock","WallpaperAgent","NotificationCenter"}) {
    proc=regular;assert(clientProcess());
   }
   if(!*grant) {
    for(auto dropped: {"WeatherHelper","WeatherWidget","Fydetab","TextInputSwitcher","Bluetooth","Wi-Fi",
                       "SecurityPrivacyExtension","Wallpaper","WidgetRenderer_Default",
                       "WidgetRenderer_Activities","ScreenTimeWidgetExtension"}) {
     proc=dropped;assert(!clientProcess());
    }
   }
   assert(!skipClientMetal("WindowServer") && !skipClientMetal("iconservicesagent2"));
   proc=nullptr;assert(!clientProcess());proc="";assert(!clientProcess());
  }
 }
 loginValue=iconValue=grantValue=termValue=nullptr;
 puts("PASS: 100 Metal policy + 600 Terminal opt-in combinations, allowlist cleanup and grants");
 struct CaCase { const char *name; const char *term; const char *login; bool allowed; bool isServer; };
 const CaCase caCases[]={
  {"WindowServer", nullptr, nullptr, true, true},
  {"NotificationCenter", nullptr, nullptr, true, false},
  {"loginwindow", nullptr, nullptr, true, false},
  {"Finder", nullptr, nullptr, true, false},
  {"Weather", nullptr, nullptr, true, false},
  {"WeatherWidget", nullptr, nullptr, false, false},
  {"Terminal", "1", nullptr, true, false},
  {"Terminal", nullptr, nullptr, false, false},
  {"Terminal", "0", nullptr, false, false},
  {"SecurityAgent", nullptr, "1", true, false},
  {"SecurityAgent", nullptr, nullptr, false, false},
  {"Fydetab", nullptr, nullptr, false, false},
  {"Bluetooth", nullptr, nullptr, false, false},
  {"WidgetRenderer_Default", nullptr, nullptr, false, false},
  {"WindowServer2", nullptr, nullptr, false, false},
 };
 for(const auto &c: caCases) {
  proc=c.name;termValue=c.term;loginValue=c.login;
  for(bool active: {false,true})for(auto arg: {"","0","1","10"})for(int mode=0;mode<5;++mode) {
   mask=active;seen=0;genericValue=*arg?arg:nullptr;
   missingReader=mode==1;missingOption=mode==2;rejectDisable=mode==3;rejectForce=mode==4;
   memset(options,0,sizeof options);options[6]=true;
   fydetabCAOptions();
   const bool tried=c.allowed && strcmp(arg,"1") && !missingReader && !missingOption;
   const bool selected=tried && !rejectDisable && !rejectForce;
   assert(seen==((c.isServer?(mask?30u:8u):0u) | (tried?192u:0u)));
   if(!c.isServer)assert((seen & 30u)==0u);
   assert(options[7]==selected && options[6]==!selected);
  }
 }
 termValue=loginValue=genericValue=nullptr;
 puts("PASS: 600 CA combinations (WindowServer + Metal clients specialized-only + skipped untouched + rollback)");
 // Verify bounded NotificationCenter texture/IOSurface telemetry (<=8 tex/heap + <=8 iosurf = 16 max).
 {
  MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:340 height:340 mipmapped:NO];
  td.usage=MTLTextureUsageRenderTarget|MTLTextureUsageShaderRead;
  NSDictionary *props=@{(id)kIOSurfaceWidth:@340,(id)kIOSurfaceHeight:@340,(id)kIOSurfaceBytesPerElement:@4,(id)kIOSurfacePixelFormat:@((uint32_t)'BGRA')};
  IOSurfaceRef surf=IOSurfaceCreate((__bridge CFDictionaryRef)props);
  assert(surf!=nullptr);
  ncLogs.clear();
  for(auto other: {"WindowServer","Finder","Terminal","Dock"}) {
   proc=other;
   fydeLogNcTexture("tex",td,nullptr,0,true);
   fydeLogNcTexture("iosurf",td,surf,0,true);
  }
  assert(ncLogs.empty());
  proc="NotificationCenter";
  for(int i=0;i<20;i++)fydeLogNcTexture(i%2?"heap":"tex",td,nullptr,0,i!=7);
  assert(ncLogs.size()==8);
  for(int i=0;i<20;i++)fydeLogNcTexture("iosurf",td,surf,0,i!=0);
  assert(ncLogs.size()==16);
  for(size_t i=0;i<8;i++) {
   assert(ncLogs[i].find("nc-tex#")==0 && ncLogs[i].find("340x340 fmt=80 use=0x5")!=std::string::npos);
  }
  for(size_t i=8;i<16;i++) {
   assert(ncLogs[i].find("nc-tex#")==0 && ncLogs[i].find("iosurf 340x340 fmt=80")!=std::string::npos && ncLogs[i].find("sf=42475241")!=std::string::npos);
  }
  CFRelease(surf);
  puts("PASS: NotificationCenter bounded texture/IOSurface telemetry (8 tex + 8 iosurf, 0 for other procs)");
 }
 if(argc>1) {
  nativeCA=true;proc="WindowServer";genericValue=nullptr;mask=true;
  auto name=(const char *(*)(unsigned))lookup(RTLD_DEFAULT,"CAGetDebugOptionEnvVariableName");
  auto read=(bool(*)(unsigned))lookup(RTLD_DEFAULT,"CAGetDebugOption");
  auto write=(void(*)(unsigned,bool))lookup(RTLD_DEFAULT,"CASetDebugOption");
  assert(name && read && write);
  const char *wanted[]={"CA_DISABLE_GENERIC_SHADERS","CA_FORCE_GENERIC_SHADERS","CA_FORCE_TRIPLE_BUFFERED_LATENCY",
   "CA_DISABLE_INLINE_SDFS","CA_DISABLE_SDF_BLEND_OPTIMIZATIONS","CA_DISABLE_BACKDROP_COMPUTE"};
  unsigned indices[6]={},found=0;
  bool saved[6]={};
  for(unsigned i=0;i<1024 && name(i);i++)for(unsigned j=0;j<6;j++)if(!strcmp(name(i),wanted[j])) {
   indices[j]=i;saved[j]=read(i);found|=1u<<j;
  }
  assert(found==63);
  write(indices[0],false);write(indices[1],true);
  fydetabCAOptions();
  for(unsigned j=0;j<6;j++)assert(read(indices[j])==(j!=1));
  for(unsigned j=0;j<6;j++){write(indices[j],saved[j]);assert(read(indices[j])==saved[j]);}
  puts("PASS: native QuartzCore 6 named options applied, read back and restored in test process");
 }
 id<MTLDevice> dev=argc>1?MTLCreateSystemDefaultDevice():nil;
 if(argc>1 && !dev)return 2;
 for(NSString *name in @[@"ci_filters",@"ci_stdlib",@"ci_filters_stitchable",@"ci_stdlib_stitchable"]) {
  NSURL *url=[NSURL fileURLWithPath:[NSString stringWithFormat:@"/System/Library/Frameworks/CoreImage.framework/Resources/%@.metallib",name]];
  NSData *data=[NSData dataWithContentsOfURL:url];
  const uint8_t *p=(const uint8_t *)data.bytes;size_t n=data.length;
  assert(metalAirSlice(p,n));
  NSArray *names=externalNames(p,n);
  if([name containsString:@"stitchable"])assert(names && names.count==0);
  else assert(names.count>0);
  if([name isEqualToString:@"ci_filters"])assert([names containsObject:@"_lanczosDownH"] && [names containsObject:@"_lanczosDownV"]);
  if(dev) {
   NSError *error=nil;
   id lib=[dev newLibraryWithURL:url error:&error];
   SEL sel=NSSelectorFromString(@"externFunctionNames");
   assert(lib && [lib respondsToSelector:sel]);
   NSArray *ref=((id(*)(id,SEL))objc_msgSend)(lib,sel);
   // Metal and the file enumerate in different orders. Compare multiplicities too.
   assert(ref && ref.count==names.count);
   assert([[ref sortedArrayUsingSelector:@selector(compare:)] isEqualToArray:
           [names sortedArrayUsingSelector:@selector(compare:)]]);
  }
  printf("PASS: %s %lu external symbols%s\n",name.UTF8String,(unsigned long)names.count,dev?" match Apple Metal":"");
  std::vector<uint8_t> fat(n+28);
  auto store=[&](size_t at,uint32_t x){x=__builtin_bswap32(x);memcpy(fat.data()+at,&x,4);};
  store(0,0xcafebabe);store(4,1);store(8,0x01000017);store(16,28);store(20,n);
  memcpy(fat.data()+28,p,n);
  const uint8_t *slice=fat.data();size_t len=fat.size();
  assert(metalAirSlice(slice,len) && len==n && [externalNames(slice,len) isEqualToArray:names]);
  for(size_t size=0;size<128;size++) {
   const uint8_t *b=fat.data();size_t l=size;assert(!metalAirSlice(b,l));
   assert(externalNames(p,size).count==0);
  }
  store(16,0xffffffff);slice=fat.data();len=fat.size();assert(!metalAirSlice(slice,len));
  // Corrupt the first entry size and then the name tag length.
  store(16,28);uint64_t table;memcpy(&table,p+24,8);assert(table<n-16);
  memset(fat.data()+28+table+4,255,4);assert(externalNames(fat.data()+28,n).count==0);
  memcpy(fat.data()+28,p,n);memset(fat.data()+28+table+12,255,2);assert(externalNames(fat.data()+28,n).count==0);
 }
 puts("PASS: AIR64 slicing and malformed library bounds");
} return 0;}
"""
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--native", action="store_true", help="also compare all exported names to a local Metal device")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="test-metal-session-") as directory:
        out = Path(directory)
        stage(PLUGIN, out)
        src = (out / "frontend/NativeBridgeMetalFrontend.mm").read_text()
        builder = (DEVICE / "scripts/build-macos-metal-and-addon.py").read_text()
        ca = section(builder, "static bool fydetabOptionOn", "static std::atomic<uint64_t> gFydetabUpdateBegan")
        ca = ca.replace("__attribute__((constructor)) ", "").replace("dlsym(", "lookup(").replace("getprogname()", "processName()")
        nc = section(builder, "static void fydeLogNcTexture(", "@implementation NBHeap").replace("getprogname()", "processName()")
        policy = section(builder, "static bool skipClientMetal(", "__attribute__((constructor)) void bundleLoaded()")
        client = section(builder.split("new_client = ",1)[1], "bool clientProcess()", "\n}" ) + "\n}\n"
        assert "if (skipClientMetal(prog))" in section(builder, "const char *prog = getprogname();", "const bool login =")
        code = (HEAD + policy + client.replace("getprogname()", "processName()") + nc +
                section(src, "static bool metalAirSlice", "static void setLibraryBytes") +
                section(src, "static NSArray<NSString *> *externalNames", "@implementation NBLibrary") + ca + MAIN)
        (out / "probe.mm").write_text(code)
        subprocess.run(["clang++", "-std=c++17", "-fobjc-arc", "-O1", "-Werror", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", "probe.mm", "-framework", "Metal", "-framework", "IOSurface",
                        "-framework", "Foundation", "-framework", "QuartzCore",
                        "-o", "probe"], cwd=out, check=True)
        subprocess.run([out / "probe"] + (["native"] if args.native else []), cwd=out, check=True)
