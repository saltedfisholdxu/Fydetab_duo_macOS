#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Execute the actual macOS render retry with mock functions and a mock pipeline compiler."""
from pathlib import Path
import os, subprocess, tempfile
from stage_macos_metal import stage

root = Path(__file__).resolve().parents[1]
work = Path(os.environ.get("FYDETAB_MACOS_WORK", root.parent))
plugin = Path(os.environ.get("MALIMETAL_ROOT", work / "refs/Ken-u-MaliMetal")) / "metal-plugin"
head = r'''
#import <Foundation/Foundation.h>
#include <cassert>
#include <atomic>
#include <cstring>
static const char *proc;
static int createCount, rebuilt, current, refuse, live, messages;
static NSString *why;
static NSString *lastError(){ return why; }
static const char *testName(){return proc;}
#define getprogname testName
static void forwardConsole(const char *){messages++;}
struct NmbRenderPipeline {};
struct NBRenderDescriptor { int *vertex,*fragment,*links; };
struct NmbPipelineOptions { int mask; };
@interface NBFunction : NSObject
@property(nonatomic,strong) id library;
@property(nonatomic,strong) NSString *name;
@property(nonatomic,strong) id constantValues;
@property(nonatomic) int *handle;
@end
@interface NBLibrary : NSObject
-(NBFunction *)nb_newFunctionWithName:(NSString *)name constantValues:(id)values zeroRest:(BOOL)zero error:(NSError **)error;
@end
@implementation NBFunction
-(void)dealloc { if (_handle){ --live; delete _handle; } }
@end
@implementation NBLibrary
-(NBFunction *)nb_newFunctionWithName:(NSString *)name constantValues:(id)values zeroRest:(BOOL)zero error:(NSError **)error {
 ++rebuilt;
 assert(zero && !error && ([name isEqual:@"v"] ? [values intValue] == 19 : [name isEqual:@"f"] && !values));
 why=@"other bridge operation";
 if (refuse == rebuilt) return nil;
 NBFunction *f=[NBFunction new]; f.handle=new int([name isEqual:@"v"]?31:41);++live;return f;
}
@end
struct Descriptor { NBFunction *vertexFunction,*fragmentFunction; };
static int gDevice=7, links=13;
static NmbRenderPipeline ok;
static NmbRenderPipeline *nmb_render_pipeline_new_with_options(int device, NBRenderDescriptor *p, const NmbPipelineOptions *o){
 ++createCount;
 assert(device==7 && o->mask==99 && p->links==&links);
 if(createCount==1){ assert(*p->vertex==3); return current==1 ? &ok:nullptr; }
 assert(createCount==2 && *p->vertex==31);
 if(p->fragment)assert(*p->fragment==41);
 why=@"retry failed";
 return current==2 ? &ok:nullptr;
}
static void probe(const char *program,NSString *cause,int mode,int fail,int count,int makes,bool fragment=true) {
 @autoreleasepool {
  proc=program;why=cause;current=mode;refuse=fail;createCount=rebuilt=0;
  int v=3,f=4;
  NBFunction *vf=[NBFunction new]; vf.library=[NBLibrary new];vf.name=@"v";vf.constantValues=@19;
  NBFunction *ff=[NBFunction new]; ff.library=vf.library;ff.name=@"f";
  Descriptor d={vf,fragment?ff:nil};
  NBRenderDescriptor desc={&v,fragment?&f:nullptr,&links};auto *p=&desc;
  const NmbPipelineOptions creation={99};
'''
tail = r'''
  assert(createCount==count && rebuilt==makes);
  assert(!!handle == (mode==1 || (mode==2 && count==2)));
  if(count==2){assert(*p->vertex==31 && (fragment ? *p->fragment==41 : !p->fragment));}
  else {assert(p->vertex==&v && p->fragment==(fragment?&f:nullptr));}
  assert(d.vertexFunction==vf && d.fragmentFunction==(fragment?ff:nil));
  if(!handle)assert([failure isEqual:count==2?@"retry failed":cause]);
 }
 assert(live==0);
}
int main(){ @autoreleasepool {
 NSString *reason=@"render pipeline: Compile(NeedsInput(FunctionConstant { index: 451 }))";
 probe("Weather",reason,1,0,1,0);
 probe("WeatherWidget",reason,0,0,1,0);
 probe("WindowServer",reason,0,0,1,0);
 probe("Weather",@"InvalidDescriptor(DuplicateFunctionConstant)",0,0,1,0);
 probe("Weather",@"device OOM",0,0,1,0);
 probe("Weather",reason,0,1,1,1);
 probe("Weather",reason,0,2,1,2);
 probe("Weather",reason,0,0,2,2);
 probe("Weather",reason,2,0,2,1,false);
 for(NSNumber *idx in @[@451,@20000,@20102,@20300,@20301,@20401]) {
  NSString *err=[NSString stringWithFormat:@"render pipeline: Compile(NeedsInput(FunctionConstant { index: %@ }))",idx];
  for(int i=0;i<8;i++)probe("Weather",err,2,0,2,2);
 }
 assert(messages==24);
 puts("PASS ASan/UBSan Weather render retry: 6 indices, stage lifetimes, vertex only, failures, scope and cap");
}}
'''
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder)
    stage(plugin, path)
    fe = (path / 'frontend/NativeBridgeMetalFrontend.mm').read_text()
    start = fe.index(' NmbRenderPipeline *handle=nmb_render_pipeline_new_with_options(gDevice,p,&creation);')
    end = fe.index('gTimePipeline.add(pipelineBegan);', start)
    assert 'NSString *failure' in fe[start:end]
    body = head + fe[start:end] + tail
    (path/'test.mm').write_text(body)
    subprocess.run(['clang++','-std=c++17','-Wall','-Werror','-fobjc-arc','-O2','-fsanitize=address,undefined',
                    '-framework','Foundation','test.mm','-o','test'], cwd=path, check=True)
    subprocess.run([path/'test'], cwd=path, check=True)
