// SPDX-License-Identifier: BSD-2-Clause-Patent
// Manual output probe only. No recording, global route change, volume change or replay.
#pragma once
#import <Foundation/Foundation.h>
#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/CoreAudio.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

static NSString *fyde_audio_error(NSString *step, OSStatus rc) {
    return [NSString stringWithFormat:@"%@失败（%d）。", step, (int)rc];
}

// Read only IDs, never device names. The HAL advertises this fixed UID for the
// shared ES8323 speaker / headphones path. The plug decides which amp is live.
static NSString *fyde_audio_route(CFStringRef uid) {
    AudioObjectPropertyAddress key = {kAudioHardwarePropertyDefaultOutputDevice,
                                      kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    AudioDeviceID current = kAudioObjectUnknown, board = kAudioObjectUnknown;
    UInt32 size = sizeof(current);
    OSStatus rc = AudioObjectGetPropertyData(kAudioObjectSystemObject, &key, 0, NULL, &size, &current);
    if (rc) return fyde_audio_error(@"读取默认输出", rc);
    if (size != sizeof(current) || !current) return @"没有可用的默认音频输出。";
    key.mSelector = kAudioHardwarePropertyTranslateUIDToDevice;
    size = sizeof(board);
    rc = AudioObjectGetPropertyData(kAudioObjectSystemObject, &key, sizeof(uid), &uid, &size, &board);
    if (rc) return fyde_audio_error(@"查询板载音频", rc);
    if (size != sizeof(board) || !board) return @"系统尚未识别板载音频设备。";
    if (board != current) return @"默认输出不是板载音频。请先在系统设置的“声音”中选择 Speaker。";
    return nil;
}

enum { FySpeakerRate = 48000, FySpeakerLead = 7200, FySpeakerPulse = 16800,
       FySpeakerGap = 14400, FySpeakerFade = 1200,
       FySpeakerFrames = 2 * (FySpeakerLead + FySpeakerPulse) + FySpeakerGap,
       FySpeakerBytes = FySpeakerFrames * 2 * sizeof(int16_t) };

// Identical 640 Hz test pulses, 25 ms ramps, peak below -24 dBFS. Explicit
// silence between channels and at both ends, including time for amp startup.
static void fyde_speaker_pcm(int16_t *pcm) {
    memset(pcm, 0, FySpeakerBytes);
    for (int i = 0; i < FySpeakerPulse; ++i) {
        const int edge = MIN(i, FySpeakerPulse - 1 - i);
        const double fade = edge < FySpeakerFade ? (double)edge / FySpeakerFade : 1.0;
        const int16_t sample = (int16_t)(1900 * fade * sin(6.283185307179586 * 640 * i / FySpeakerRate));
        pcm[2 * (FySpeakerLead + i)] = sample;
        pcm[2 * (FySpeakerLead + FySpeakerPulse + FySpeakerGap + i) + 1] = sample;
    }
}

static NSString *fyde_speaker_submit(AudioQueueRef queue, CFStringRef uid, dispatch_semaphore_t consumed) {
    // Pin this queue only. A default route change must not redirect the test.
    OSStatus rc = AudioQueueSetProperty(queue, kAudioQueueProperty_CurrentDevice, &uid, sizeof(uid));
    if (rc) return fyde_audio_error(@"连接板载输出", rc);
    AudioQueueBufferRef buffer = NULL;
    rc = AudioQueueAllocateBuffer(queue, FySpeakerBytes, &buffer);
    if (rc) return fyde_audio_error(@"分配音频缓冲区", rc);
    if (!buffer || !buffer->mAudioData || buffer->mAudioDataBytesCapacity < FySpeakerBytes)
        return @"音频缓冲区不可用。";
    fyde_speaker_pcm(buffer->mAudioData);
    buffer->mAudioDataByteSize = FySpeakerBytes;
    rc = AudioQueueEnqueueBuffer(queue, buffer, 0, NULL);
    if (rc) return fyde_audio_error(@"提交测试音", rc);
    NSString *problem = fyde_audio_route(uid);
    if (problem) return problem;
    rc = AudioQueueStart(queue, NULL);
    if (rc) return fyde_audio_error(@"启动播放", rc);
    rc = AudioQueueStop(queue, false); // Asynchronous stop drains queued data.
    if (rc) return fyde_audio_error(@"结束播放", rc);

    // Buffer consumption alone does not imply the hardware has drained.
    if (dispatch_semaphore_wait(consumed, dispatch_time(DISPATCH_TIME_NOW, 4 * NSEC_PER_SEC)))
        return @"等待音频队列接收测试音超时。";
    for (unsigned i = 0; i < 100; ++i) {
        UInt32 running = 0, size = sizeof(running);
        rc = AudioQueueGetProperty(queue, kAudioQueueProperty_IsRunning, &running, &size);
        if (rc) return fyde_audio_error(@"读取播放状态", rc);
        if (size != sizeof(running)) return @"音频队列返回的播放状态无效。";
        if (!running) return nil;
        [NSThread sleepForTimeInterval:0.01];
    }
    return @"等待音频队列停止超时。";
}

static NSString *fyde_speaker_run(void) {
    CFStringRef uid = CFSTR("Evb10AudioDevice");
    NSString *problem = fyde_audio_route(uid);
    if (problem) return problem;
    const AudioStreamBasicDescription format = {
        .mSampleRate = FySpeakerRate, .mFormatID = kAudioFormatLinearPCM,
        .mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
        .mBytesPerPacket = 4, .mFramesPerPacket = 1, .mBytesPerFrame = 4,
        .mChannelsPerFrame = 2, .mBitsPerChannel = 16,
    };
    dispatch_semaphore_t consumed = dispatch_semaphore_create(0);
    AudioQueueRef queue = NULL;
    OSStatus rc = AudioQueueNewOutputWithDispatchQueue(&queue, &format, 0,
        dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(AudioQueueRef q, AudioQueueBufferRef b) {
            (void)q; (void)b;
            dispatch_semaphore_signal(consumed);
        });
    if (rc) return fyde_audio_error(@"创建输出队列", rc);
    if (!queue) return @"音频输出队列不可用。";
    problem = fyde_speaker_submit(queue, uid, consumed);
    rc = AudioQueueDispose(queue, true); // Synchronous on this worker; frees the buffer too.
    return problem ?: (rc ? fyde_audio_error(@"释放音频队列", rc) : nil);
}

// Main-thread entry and completion. YES means one request accepted. Success
// means that the queue consumed the signal and stopped, not that it was audible.
static BOOL fyde_test_speakers(void (^completion)(BOOL submitted, NSString *message)) {
    static BOOL busy;
    if (!NSThread.isMainThread || !completion || busy) return NO;
    busy = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        @autoreleasepool {
            NSString *problem = fyde_speaker_run();
            dispatch_async(dispatch_get_main_queue(), ^{
                busy = NO;
                completion(!problem, problem ?: @"板载输出队列已处理测试音。请确认是否先听到左声道，再听到右声道。若没有声音，请检查耳机插孔和系统音量。");
            });
        }
    });
    return YES;
}
