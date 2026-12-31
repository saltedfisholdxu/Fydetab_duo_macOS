#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run SpeakerTest.h with real PCM and GCD, virtual HAL and AudioQueue. No audio I/O."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
code = r'''
#import <Foundation/Foundation.h>
#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/CoreAudio.h>
#include <assert.h>

enum Scenario {
    OK, DefaultFailed, Missing, UnknownBoard, External, RouteChanged,
    CreateFailed, BindFailed, AllocateFailed, EnqueueFailed, StartFailed,
    StopFailed, NoBufferCallback, RunningFailed, Hung, DisposeFailed, End
};
static enum Scenario mode;
static unsigned defaults, stops, starts, disposals, polls, enqueues, callbacks;
static int16_t samples[2*48000*2];
static AudioQueueBuffer buffer = {.mAudioDataBytesCapacity=sizeof(samples), .mAudioData=samples};
static AudioQueueRef queue=(AudioQueueRef)&buffer;
static AudioQueueOutputCallbackBlock consumed;
static const OSStatus fail=-12345;

static OSStatus getDevice(AudioObjectID device, const AudioObjectPropertyAddress *key,
                          UInt32 len, const void *value, UInt32 *size, void *data) {
    assert(!NSThread.isMainThread && device==kAudioObjectSystemObject);
    assert(key->mScope==kAudioObjectPropertyScopeGlobal && *size==sizeof(AudioDeviceID));
    if (key->mSelector==kAudioHardwarePropertyDefaultOutputDevice) {
        assert(!value && !len);
        ++defaults;
        if (mode==DefaultFailed) return fail;
        *(AudioDeviceID *)data=mode==Missing ? 0 : mode==External || (mode==RouteChanged && defaults>1) ? 92 : 45;
    } else {
        assert(key->mSelector==kAudioHardwarePropertyTranslateUIDToDevice && len==sizeof(CFStringRef));
        assert(CFEqual(*(CFStringRef const *)value,CFSTR("Evb10AudioDevice")));
        *(AudioDeviceID *)data=mode==UnknownBoard ? 0 : 45;
    }
    return 0;
}
static OSStatus createQueue(AudioQueueRef *q, const AudioStreamBasicDescription *fmt, UInt32 flags,
                            dispatch_queue_t workers, AudioQueueOutputCallbackBlock cb) {
    assert(!NSThread.isMainThread && !flags && workers!=dispatch_get_main_queue());
    assert(fmt->mSampleRate==48000 && fmt->mChannelsPerFrame==2 && fmt->mBitsPerChannel==16);
    assert(fmt->mFormatID==kAudioFormatLinearPCM && fmt->mBytesPerFrame==4);
    assert(fmt->mFormatFlags==(kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked));
    if (mode==CreateFailed) return fail;
    *q=queue; consumed=cb;
    return 0;
}
static OSStatus bindQueue(AudioQueueRef q, AudioQueuePropertyID key, const void *value, UInt32 len) {
    assert(q==queue && key==kAudioQueueProperty_CurrentDevice && len==sizeof(CFStringRef));
    assert(CFEqual(*(CFStringRef const *)value,CFSTR("Evb10AudioDevice")));
    return mode==BindFailed ? fail : 0;
}
static OSStatus allocate(AudioQueueRef q, UInt32 bytes, AudioQueueBufferRef *b) {
    assert(q==queue && bytes<=sizeof(samples));
    if (mode==AllocateFailed) return fail;
    memset(samples,0x7f,sizeof(samples));
    *b=&buffer;
    return 0;
}
static OSStatus enqueue(AudioQueueRef q, AudioQueueBufferRef b, UInt32 n, const void *p) {
    assert(q==queue && b==&buffer && !n && !p && !enqueues++);
    unsigned frames=b->mAudioDataByteSize/4;
    assert(frames<=2*48000 && frames>=48000);
    for (unsigned i=0;i<frames;i++) {
        int left=abs(samples[i*2]),right=abs(samples[i*2+1]);
        assert(!(left && right) && left<=2048 && right<=2048);
        if (i<4800 || i+4800>=frames || abs((int)i-(int)frames/2)<4800) assert(!left && !right);
        assert(i<frames/2 ? !right : !left);
        if(i) for (int j=0;j<2;++j) assert(abs(samples[i*2+j]-samples[i*2+j-2])<210);
    }
    for (unsigned j=0;j<2;j++) {
        unsigned nonzero=0;
        for(unsigned i=j;i<frames*2;i+=2) nonzero+=abs(samples[i])>800;
        assert(nonzero>7000);
    }
    return mode==EnqueueFailed ? fail : 0;
}
static OSStatus start(AudioQueueRef q,const AudioTimeStamp *stamp) {
    assert(q==queue && !stamp && enqueues==1 && defaults>=2 && !starts++);
    return mode==StartFailed ? fail : 0;
}
static OSStatus stop(AudioQueueRef q,Boolean immediate) {
    assert(q==queue && !immediate && starts==1 && !stops++);
    if (mode==StopFailed) return fail;
    if (mode!=NoBufferCallback) consumed(q,&buffer);
    return 0;
}
static OSStatus mockRunning(AudioQueueRef q,AudioQueuePropertyID prop,void *data,UInt32 *size) {
    assert(q==queue && prop==kAudioQueueProperty_IsRunning && *size==sizeof(UInt32) && stops==1);
    *(UInt32 *)data=(!polls++ || mode==Hung);
    return mode==RunningFailed ? fail : 0;
}
static OSStatus dispose(AudioQueueRef q,Boolean now) {
    assert(q==queue && now && !disposals++ && !NSThread.isMainThread);
    consumed=nil;
    return mode==DisposeFailed ? fail : 0;
}
#define AudioObjectGetPropertyData getDevice
#define AudioQueueNewOutputWithDispatchQueue createQueue
#define AudioQueueSetProperty bindQueue
#define AudioQueueAllocateBuffer allocate
#define AudioQueueEnqueueBuffer enqueue
#define AudioQueueStart start
#define AudioQueueStop stop
#define AudioQueueGetProperty mockRunning
#define AudioQueueDispose dispose
#include "SpeakerTest.h"

int main(void) { @autoreleasepool {
    for (mode=OK;mode<End;mode++) {
        defaults=stops=starts=disposals=polls=enqueues=callbacks=0;
        void (^done)(BOOL,NSString *)=^(BOOL ok,NSString *message) {
            assert(NSThread.isMainThread && !callbacks++ && message.length && ok==(mode==OK));
            assert(![message containsString:@"Evb10AudioDevice"]);
        };
        assert(fyde_test_speakers(done));
        assert(!fyde_test_speakers(done) && !callbacks);
        NSDate *limit=[NSDate dateWithTimeIntervalSinceNow:8];
        while(!callbacks && limit.timeIntervalSinceNow>0)
            [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        assert(callbacks==1 && !consumed);
        assert(disposals==(mode==OK || mode==RouteChanged || mode>=BindFailed));
        assert(starts==(mode==OK || mode>=StartFailed));
        if (mode==OK) assert(stops==1 && polls==2);
    }
    puts("PASS ASan/UBSan speaker test: stereo PCM, route, busy, errors, timeouts, disposal and main-thread replies");
}}
'''
with tempfile.TemporaryDirectory(prefix="fydetab-speaker-") as folder:
    exe = Path(folder) / "probe"
    subprocess.run(["clang", "-std=c11", "-fobjc-arc", "-fblocks", "-fno-modules", "-O1",
                    "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", "-I", root/"desktop", "-x", "objective-c",
                    "-", "-framework", "Foundation", "-framework", "CoreFoundation", "-o", exe],
                   check=True, input=code, text=True)
    imports = subprocess.check_output(["nm", "-u", exe], text=True)
    assert "_AudioQueue" not in imports and "_AudioObject" not in imports
    subprocess.run([exe], check=True, timeout=20)
