#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for the numeric-only session report. Optional real FYDELOG2 replay."""
from pathlib import Path
import json
import re
import runpy
import sys
import subprocess
import tempfile

SCRIPT = Path(__file__).resolve().parent
api = runpy.run_path(str(SCRIPT/"report-macos-session.py"))
summarize = api["summarize"]
darwin = "Darwin Kernel Version 25.5.0: test"


def heartbeat():
    """Run the production heartbeat and view getter with a simulated 3/5 s timer."""
    root = SCRIPT.parent/"package"
    driver=(root/"LegacyDisplayProbe.cpp").read_text()
    vop=(root/"FydetabVopDirect/FydetabVopDirect.cpp").read_text()
    a=driver.index("static void fydetabHeartbeatThread(")
    b=driver.index("\n}",a)+2
    c=vop.index('extern "C" bool fydetab_vop_console_requested(')
    d=vop.index("\n}",c)+2
    source = r"""
#include <cstdint>
#include <cassert>
#include <cstdio>
#include <cstring>
using wait_result_t = int;
static volatile uint32_t native_legacy_direct[14], evb10_vop_fence_stats[6];
static volatile uint32_t native_legacy_transfer_calls, fydetab_mali_bo_live;
static volatile uint32_t native_legacy_swap_accepted_count, native_legacy_swap_rejected_count;
static volatile uint32_t native_legacy_retirement_calls, native_legacy_panel_off;
static volatile uint32_t native_legacy_pm_ordinal, native_legacy_pm_callbacks;
static volatile uint32_t native_touch_hid_reports, native_usb_mouse_seq;
static volatile uint64_t fydetab_mali_submits, fydetab_mali_bo_bytes;
static volatile bool vopConsoleView, console_mirror = true;
static unsigned enabled, tick;
static bool stopped;
static void PE_parse_boot_argn(const char *key, unsigned *n, size_t len) {
    assert(!strcmp(key, "fydetab-vc-keep") && len==sizeof(*n)); *n=enabled;
}
static void IOSleep(unsigned ms) {
    assert(ms==(enabled?3000:5000));
    if (++tick>4) throw 1;
    native_legacy_direct[0]=native_legacy_retirement_calls=native_legacy_swap_accepted_count=20;
    vopConsoleView=tick==2;
    native_legacy_panel_off=tick==3;
    native_legacy_pm_ordinal=tick==3?0:1;
    native_legacy_pm_callbacks=tick;
    native_touch_hid_reports=tick*3;
    native_usb_mouse_seq=8+tick;
}
static uint64_t mach_absolute_time() {return uint64_t(tick)*3000000000ull;}
static void absolutetime_to_nanoseconds(uint64_t t,uint64_t *out) {*out=t;}
static uint64_t fydetab_klog_flushed_bytes() {return tick*40;}
static int current_thread() {return 2;}
static void thread_terminate(int n) {assert(n==2); stopped=true;}
""" + vop[c:d] + "\n" + driver[a:b] + r"""
int main() {
    fydetabHeartbeatThread(nullptr,0);
    assert(stopped && !console_mirror && tick==1);
    enabled=1; stopped=false; tick=0; console_mirror=true;
    try { fydetabHeartbeatThread(nullptr,0); } catch (int n) {assert(n==1);}
    assert(console_mirror && !stopped && tick==5);
}
"""
    with tempfile.TemporaryDirectory() as td:
        src=Path(td)/"sample.cpp"
        exe=src.with_suffix("")
        src.write_text(source)
        subprocess.run(["clang++","-std=c++17","-fsanitize=address,undefined","-fno-sanitize-recover=all",
                        "-Wall","-Wextra","-Werror","-Wno-pointer-bool-conversion",src,"-o",exe],check=True)
        lines=subprocess.check_output([exe],text=True).splitlines()
    assert len(lines)==8
    pre=[darwin,"fydetab: macOS b19.4 halt-policy=after-drain","ACMTRM: dummy UNLOCKED(0)"]
    s=summarize(pre+lines)
    assert s["kernel_release"]=="19.4" and s["last_view"]["seconds"]==12
    p=s["longest_unchanged_vop_after_unlock"]
    view=p["observed"]["view"]
    assert p["seconds"]==9 and view["samples"]==4 and view["blank_samples"]==view["console_samples"]==1
    assert view["touch_delta"]==9 and view["mouse_delta"]==view["pm_callbacks_delta"]==3
    # Counters can wrap or restart. Do not interpret that as a burst of input.
    partial=lines[:3]+[lines[3].replace("mouse=10","mouse=0"), lines[4], lines[1], lines[5], lines[5], lines[6]]
    s=summarize(pre+partial+[lines[7]+" SENSITIVE",lines[7].replace("touch=12","touch=4294967296")])
    view=s["longest_unchanged_vop_after_unlock"]["observed"]["view"]
    assert view["samples"]==3 and "mouse_delta" not in view and view["touch_delta"]==6
    assert s["counts"]["unmatched_view"]==3 and "SENSITIVE" not in json.dumps(s)
    old=summarize(pre+lines[::2])["longest_unchanged_vop_after_unlock"]
    assert old["observed"]=={}
    print("PASS actual heartbeat, clean mode termination, console, blanking, input and torn samples")


def fixtures():
    # Verify flags against the C declaration, including all combinations of
    # observed and latched flags. No hardware access or shell commands.
    policy = (SCRIPT.parent/"desktop/DesktopPolicy.h").read_text()
    bits = re.findall(r"Fy([A-Za-z]+)\s*=\s*1<<(\d+)",policy)
    assert len(bits)==16 and {int(b) for _,b in bits}==set(range(16))
    for n in range(65536):
        assert api["flags"](n)==[name for name,b in bits if n & (1 << int(b))]
    assert summarize([])=={"os":"unknown"}
    ipad = "Darwin Kernel Version 23.6.0: test"
    marker = "fydetab: macOS b19.4 halt-policy=after-drain"
    assert summarize(iter(["", ipad, marker])) == {"os":"iPadOS", "line":2}
    for first in (ipad, darwin):
        for second in (ipad, darwin):
            mixed = iter([first, marker, "fydetab: desktop state=0xffff", second])
            assert summarize(mixed) == {"os":"multiple-boots", "line":4}
    for release in ("19.1", "19.2", "19.3", "19.4", "19.6", "19.7", "19.8", "19.9", "19.10", "19.11", "19.12", "19.13", "19.14"):
        assert summarize([darwin, marker.replace("19.4",release)])["kernel_release"] == release
    for bad in ("19", "19.0", "19.40", "19.5", "19.100", "19.110", "19.120", "19.130", "19.140", "19.15", "19.10 SENSITIVE", "19.4 SENSITIVE"):
        assert "kernel_release" not in summarize([darwin, marker.replace("19.4",bad)])
    battery = "fydetab-power: battery 68% 11437 mV -769 mA sbs=0xc0 sc=0 ext=0 chrg=0"
    start = "fydetab: audio: request 0 (start out), want=0x1"
    mix = ("fydetab: audio: plug-in: 171 writes (512 frames/io, 87552 total); "
           "ahead 1410..1529 behind 0..0; mix peak 11943; in_miss 0; intv 168 0 0 0 0 2")
    light = "fydetab-power: brightness=79%"
    invalid = [x+" SENSITIVE" for x in (battery, start, mix, light)] + [
        battery.replace("68%","101%"), battery.replace("-769","-32769"), light.replace("79","101"),
        start.replace("0x1", "0"), mix.replace("11943","70000"),"fydetab: audio: request 1 (stop out), want=0"]
    stats = summarize([darwin, marker.replace("19.4","19.14"), battery, start, mix, light,
                       "fydetab: widget-log=0xa019", *invalid])
    assert stats["battery_latest"] == dict(percent=68, mv=11437, ma=-769, external=False, charging=False)
    assert stats["brightness_initial"] == 79
    assert stats["audio_last_mix"] == dict(writes=171, frames=87552, peak=11943)
    assert stats["counts"]["audio_output_requests"] == 1
    assert stats["widget_log"][0]["categories"] == ["app_reload_failed", "daemon_success", "desktop_loaded"]
    empty = summarize([darwin,*invalid])
    assert not (set(empty) & {"battery_latest", "brightness_initial", "audio_last_mix"})
    assert not empty["counts"].get("audio_output_requests")
    assert summarize([darwin,"boot-args = cpumask=31 cpumask=255"])["args"]["cpumask"]=="invalid"
    d = summarize([darwin, "boot-args = cpumask=255 fyde-ui=1 fydetab-bt=1 fydetab-wifi=5 misc=SENSITIVE",
        "owner Data: GPU addon 14 files, 6 written, 8 same, 0 failed (0)",
        "fydetab: session-exec MenuBarAgent[264]",
        "ACMTRM: dummy UNLOCKED(0)",
        "fydetab: session-exit MenuBarAgent[264] status=0xf reason=2:15",
        "fydetab: session-exec MenuBarAgent[900]",
        "fydetab: session-exec SENSITIVE[1024]",
        "fydetab: session-exec Fydetab[1000]",
        "fydetab: desktop state=0x10000", "fydetab: desktop state=0x1f",
        "fydetab: desktop state=0xc31f", "fydetab: desktop state=-1",
        "mali: user: metal: NativeMaliMetal base=0x777 pid=130 rcpc2=off build=b19",
        "mali: user: status: vkslabs reuse=601/129/0 free=3/8 tlsKiB=0 evict=2",
        "mali: user: status: vkactive state=88 p=1 ms=108934 vs=1203 fs=123 fn=SENSITIVE",
        "mali: user: status: vkactive count=1 dropped=0",
        'mali: user: [iconservicesagent] first problem: native-metal: render pipeline refused: SENSITIVE',
        'mali: user: [iconservicesagent] fe: native-metal: render pipeline refused: Linking',
        'fydetab-wifi: 01:02:03:04:05:06 2400 MHz -12 dBm "SENSITIVE"',
        'mali: user: [iconservicesagent] fe: symbol: Some("displacementMap_v1")',
        "fydetab-wifi: FW booted in 304 ms!", "fydetab-wifi: MsgBuf ready",
        "fydetab-wifi: boot scan ok in 3300 ms (58 records, 27 APs)",
        "fydetab-wifi: AP6275P station ready on existing Ethernet interface",
        "fydetab-wifi: join succeeded (result 0)", "FydetabEthernet: AP6275P carrier up enabled=1",
        "fydetab-wifi: alive: link=up flow=1 ioctl=60 ev=22 rx=2/3 tx=4/5/6",
        "fydetab-bt: cu.BLTH ready H4 baud=115200 loop=4us attempts=2 rom=0xf/0x1111 patched=1 rev=0x2",
        "fydetab-bt: cu.BLTH opened pid=104", "fydetab-bt: SENSITIVE",
        "fydetab: shutdown -> rk806 dev_off"])
    assert d["metal_build"]==19 and d["addon"]["files"]==14
    sample = summarize([darwin,
        "fydetab: menu-diag k1=113 en=0 bs=0 k2=113 fb=0 fbk=0 ex=255",
        "fydetab: menu-diag k1=0 en=0 bs=0 k2=0 fb=0 fbk=0 ex=256",
        "fydetab: menu-trace=0x225f0071",
        "fydetab: menu-trace=0xffffffff",
        "fydetab: console-stage=9",
        "fydetab: console-stage=15",
        "fydetab: pty-data Terminal[486]",
        "fydetab: pty-data SENSITIVE[123]",
        "fydetab: pty-data Fydetab[123] SENSITIVE",
    ])
    assert len(sample["menu_diag"]) == 1 and sample["menu_diag"][0]["ex"] is None
    assert sample["menu_diag"][0]["fbk"] == 0 and sample["menu_diag"][0]["k2"] == 113
    assert sample["menu_trace"] == [dict(line=4,system_rc=113, fallback_rc=0,
        system_flags=15, fallback_flags=5, attempt=2, present=False, loaded=True, system_path=False)]
    assert sample["console_stages"] == [dict(line=6,stage=9)]
    assert sample["pty_data"] == [dict(line=8,name="Terminal",pid=486)]
    assert "SENSITIVE" not in json.dumps(sample)
    widget = 6 | 16 | 64 | 512 | (7 << 12) | (2 << 15) | (1 << 18) | (1 << 21)
    changed = summarize([darwin, f"fydetab: widget-trace={widget:#x}",
        "fydetab: widget-trace=0x1000000", "fydetab: widget-trace=0x4 SENSITIVE",
        "fydetab: menu-trace=0x70f62371", "fydetab: menu-trace=0x70ffaf71",
        "fydetab: menu-trace=0x700000ff SENSITIVE"])
    assert changed["widget_trace"] == [dict(line=2, before_present=6, before_protected=2,
        attempted=1, register_ok=1, after_present=7, after_protected=2, query=1, recheck=1)]
    assert changed["menu_details"] == [dict(line=5, user_rc=113, user_flags=3,
        fallback_state=2, exit_kind=6, pending=True, suspended=True, proxy_suspended=True, crashes=True)]
    assert changed["menu_trace"] == [] and "SENSITIVE" not in json.dumps(changed)
    assert len(summarize([darwin] + ["fydetab: widget-trace=0x40007"]*8)["widget_trace"]) == 4
    state = 1 | (2 << 3) | (5 << 6) | (4 << 9) | (3 << 12) | (1 << 14)
    checked = summarize([darwin, f"fydetab: widget-state={state:#x}",
        "fydetab: widget-state=0x8000", "fydetab: widget-state=0x10000",
        "fydetab: widget-state=0x4400 SENSITIVE", "fydetab: widget-state=0x6",
        "fydetab: session-exec PhotosReliveWidget[101]",
        "fydetab: session-exec PhotosReliveWidgetSENSITIVE[102]"])
    assert checked["widget_state"] == [dict(line=2, calendar=1, photos=2, clock=5,
        weather=4, photos_registry=3, manual=True)]
    assert "PhotosReliveWidget" in json.dumps(checked) and "SENSITIVE" not in json.dumps(checked)
    assert len(summarize([darwin] + ["fydetab: widget-state=0"]*8)["widget_state"]) == 4
    observed = summarize([darwin, "fydetab: session-exec Weather[81]",
        "fydetab: session-exec WeatherWidget[82]", "fydetab: session-exec WeatherHelper[83]",
        "fydetab: weather-state=0x40", "fydetab: weather-state=0x7 SENSITIVE",
        "fydetab: weather-state=0xf", "fydetab: weather-state=0x3",
        "fydetab-usb: shift_usb=1 shift_chord=1 shift_hid=0 shift_array=1",
        "fydetab-usb: shift_usb=2 shift_chord=0 shift_hid=0 shift_array=0",
        "fydetab-usb: shift_usb=1 ctrl_chord=0 shift_hid=0 shift_array=0",
        "fydetab-usb: shift_usb=0 shift_chord=0 shift_hid=0 shift_array=0 SENSITIVE",
        "fydetab-usb: ctrl_usb=0 ctrl_chord=0 ctrl_hid=0 ctrl_array=0",
        "fydetab-usb: ctrl_usb=1 ctrl_chord=1 ctrl_hid=1 ctrl_array=0",
        "fydetab-usb: ctrl_usb=2 ctrl_chord=1 ctrl_hid=0 ctrl_array=1",
        "fydetab-usb: ctrl_usb=0 ctrl_chord=0 ctrl_hid=0 ctrl_array=0 SENSITIVE"])
    assert '"Weather"' in json.dumps(observed) and 'WeatherWidget' in json.dumps(observed)
    assert 'WeatherHelper' not in json.dumps(observed)
    assert observed['weather_state'] == dict(opened=True, launched=True, active=True, terminated=True,
        hidden=False, failed=False)
    assert observed['shift_path'] == dict(usb=True, chord=True, hid=False, array=True)
    assert observed['ctrl_path'] == dict(usb=True, chord=True, hid=True, array=False)
    retry = "mali: user: [Weather] fe: weather-fc: "
    orient = summarize([darwin, "boot-args = fy-cw=1",
                        "FydetabDisplay: display-scale=2 display-rotation=90",
                        "FydetabDisplay: display-scale=2 display-rotation=180 SENSITIVE",
                        "fydetab: screen-aspect=1", "fydetab: screen-aspect=2",
                        "fydetab: screen-aspect=1 SENSITIVE", "fydetab: screen-aspect=3",
                        retry+"retry accepted", retry+"retry refused", retry+"rebuild unavailable",
                        retry+"retry accepted SENSITIVE", retry.replace("Weather", "WeatherWidget")+"retry accepted"])
    assert orient["args"]["fy-cw"] == 1
    assert orient["panel_rotation_request"] == 90 and orient["desktop_aspect"] == "landscape"
    for name in ("retry_accepted", "retry_refused", "rebuild_unavailable"):
        assert orient["counts"]["weather_fc_"+name] == 1
    assert "desktop_aspect" not in summarize([darwin, "FydetabDisplay: display-scale=2 display-rotation=90"])
    version = "fydetab: macOS b19.12 halt-policy=after-drain"
    cw = summarize([darwin, version, "FydetabDisplay: cw90 logical=2560x1600 physical=1600x2560",
                    "FydetabDisplay: cw90 slot=2 copy_us=3670", "FydetabDisplay: cw90 slot=3 copy_us=999 SENSITIVE",
                    "FydetabDisplay: cw90 skip=2", "FydetabDisplay: cw90 skip=6",
                    "fydetab: widget-log=0xa019", "fydetab: screen-aspect=2"])
    assert cw["cw90"] == dict(configured=True, copy_us=[3670], skips=[2])
    assert cw["widget_log"][0]["categories"] == ["app_reload_failed", "daemon_success", "desktop_loaded"]
    old = summarize([darwin, version.replace("19.12","19.11"), "fydetab: widget-log=0xa019"])
    assert old["widget_log"][0]["categories"] == ["container", "descriptor", "discovery"]
    assert "cw90" not in old
    profile = "FydetabDisplay: cw90 slot=2 copy_us=2345 frame=512 map=20 sync=400 rotate=1100 unmap=25 clean=800 helped=23"
    current = summarize([darwin, version.replace("19.12","19.13"),
                         "FydetabDisplay: cw90 logical=2560x1600 physical=1600x2560",
                         profile, profile+" SENSITIVE", profile.replace("=23", "=58"),
                         profile.replace("800 helped", "799 helped"), profile.replace("helped=23","helped=41"),
                         "FydetabHid: gestures=0x1", "FydetabHid: gestures=0xf",
                         "FydetabHid: gestures=0x1f SENSITIVE", "FydetabHid: gestures=0x20",
                         "fydetab: widget-log=0xa019"])
    assert current["cw90"]["copy_us"] == [2345]
    assert current["cw90"]["phases"] == [dict(frame=512, map_us=20, sync_us=400, rotate_us=1100,
                                               unmap_us=25, clean_us=800, helper_bands=23)]
    assert current["gestures"] == dict(pair=True, vertical=True, horizontal=True, right_click=True, error=False)
    assert current["widget_log"][0]["categories"] == cw["widget_log"][0]["categories"]
    assert summarize([darwin, "FydetabHid: gestures=0x11"])["gestures"]["error"]
    samples = ["0x21c1", "0x9100", "0x8000", "0x10000", "0x2000 SENSITIVE",
               "0xa002", "0x1000", "0x4000"]
    logs = summarize([darwin] + ["fydetab: widget-log=" + s for s in samples])["widget_log"]
    assert logs == [dict(line=2, status=2, manual=False, categories=["container","weather_reload","timeline","archive"]),
                    dict(line=7, status=2, manual=True, categories=["protection"])]
    scopes = summarize([darwin, "fydetab: widget-log=0x1000", "fydetab: widget-log=0x1a040",
                         "fydetab: widget-log=0x12040", "fydetab: widget-log=0xa040",
                         "fydetab: widget-log=0x11000", "fydetab: widget-log=0x20001"])
    assert scopes["calendar_log"] == dict(line=4, status=2, categories=["calendar_reload"])
    assert len(scopes["widget_log"]) == 2 and scopes["widget_log"][-1]["categories"] == ["weather_reload"]
    for status in (1, 3, 4, 5, 6):
        assert summarize([darwin, f"fydetab: widget-log={status << 12:#x}"])["widget_log"] == [
            dict(line=2, status=status, manual=False, categories=[])]
    assert not summarize([darwin, "fydetab: widget-log=0x2000", "fydetab: widget-log=0x7000"])["widget_log"]
    print("PASS b19.9 bounded numeric Chrono error classes and query status")
    print("PASS b19.8 menu details, bounded widget masks, directory stages and photo events")
    counters = "mali: user: status: vktarget hit=70 miss=123 spareMiB=8 evict=4 oom=1"
    good = summarize([darwin, counters, counters+" SENSITIVE", counters.replace("70","-1"),
                      counters.replace("70",str(1<<64)), counters.replace("oom=1","oom=")])
    assert good["gpu"]["vktarget"] == dict(line=2, hit=70, miss=123, spare_MiB=8, evict=4, oom=1)
    metrics = summarize([darwin,
        "mali: user: status: L lin 1/2/3 sh 4 cp 5 bk 6 pass 7/8",
        "mali: user: status: N no-copy 1 dealloc 2/3 surface 4/5",
        "mali: user: status: N no-copy ranges checked 2 remapped 1",
        "mali: user: status: vktls req=17 peakKiB=40960 over=3 refs=4 budget=5 kept=2 purge=1",
        "mali: user: status: vktls req=99 peakKiB=40960 over=3 refs=4 budget=5 kept=2 purge=1 SENSITIVE",
        "mali: user: status: L lin 1/2/3 sh 4 cp 7 bk 6 pass 7/8 SENSITIVE",
        "fydetab: session-exit Fydetab[686] status=0xb00 reason=0:0"])
    assert metrics["gpu"]["linear_textures"]["copies_in"] == 5
    assert metrics["gpu"]["no_copy"]["surface_made"] == 5
    assert metrics["gpu"]["no_copy_ranges"]["remapped"] == 1
    assert metrics["gpu"]["vktls"] == dict(line=5,requests=17,peak_KiB=40960,oversize=3,shared=4,budget=5,kept=2,purged=1)
    assert metrics["session"][0]["status"] == 0xb00
    assert "SENSITIVE" not in json.dumps(metrics)
    assert len(d["session"])==4 and d["session"][1]["reason"]==[2,15]
    assert d["menu_exec_after_unlock_line"]==7 and len(d["desktop"])==2
    assert set(d["desktop"][-1]["flags"])==set(api["flags"](0xc31f))
    assert d["counts"]==dict(icon_displacement_refusals=1,icon_refusals=1)
    assert d["gpu"]["vkslabs"]["cs_reuse"]==601 and d["gpu"]["longest_active"]["age_ms"]==108934
    assert d["wifi"]["scan"]["aps"]==27 and d["wifi"]["ready_line"]==25
    assert d["wifi"]["carrier"]["up"] and d["wifi"]["sample"]["rx"]==[2,3]
    assert d["wifi"]["join"]["ok"] and d["bt"]["tty_open_line"]>d["bt"]["tty_ready_line"]
    assert d["bt"]["patched"]==1 and d["rk806_request_line"]
    assert "SENSITIVE" not in json.dumps(d) and "01:02:" not in json.dumps(d)
    assert "panic_line" not in d and "halt_watchdog_line" not in d
    negative=summarize([darwin,"fydetab-wifi: join failed (result -2)",
        "fydetab-bt: reset-no-rx map=4 loop=42us reset=3 op=0xc03 status=0 tx=4 rx=0 lsr=0x60 msr=0x10",
        "fydetab-bt: pads=80/10/00 pull=0xf00 cts=1 hostwake=0 rom=0/0 rev=0 patched=0 valid-address=0",
        "fydetab: halt watchdog fired (6s)", "fydetab: panic halted on screen (hold Power to reboot)"])
    assert negative["bt"]["op"]==0xc03 and negative["bt"]["rx"]==0 and negative["bt"]["cts"]==1
    assert "tty_ready_line" not in negative["bt"] and not negative["wifi"]["join"]["ok"]
    assert negative["bt"]["pads"]==[0x80,0x10,0]
    revised = summarize([darwin,"fydetab: macOS b19.1 halt-policy=after-drain",
        "fydetab-bt: cts-timeout map=4 loop=1320us reset=1 op=0xc03",
        "fydetab: halt requested, waiting for filesystem drain",
        "fydetab: halt watchdog armed after drain (6s)",
        "fydetab: shutdown calling host_reboot(0x8)"])
    assert summarize([darwin, "fydetab: macOS b19.2 halt-policy=after-drain"])["kernel_release"] == "19.2"
    assert revised["kernel_release"]=="19.1" and revised["bt"]["error"]=="cts-timeout"
    assert revised["halt_requested_line"] < revised["halt_drained_line"] < revised["host_reboot_line"]
    assert "halt_watchdog_line" not in revised
    radio = summarize([darwin,
        "FydetabEthernet: bridge rx=4 down=0 invalid=0 nobuf=0 tx=0 refused=0",
        "FydetabEthernet: bridge rx=7 down=2 invalid=3 nobuf=4 tx=5 refused=6",
        "FydetabEthernet: bridge rx=70 down=2 invalid=3 nobuf=4 tx=5 refused=6 SENSITIVE",
        "FydetabEthernet: BSD interface disabled",
        "fydetab-bt: worker start_ms=520 wait_ms=5000",
        "fydetab-bt: stages map_ms=5530 rom_ms=6710 firmware_ms=14530 tty_ms=14531 service_ms=14532 registered=1",
        "fydetab-bt: cu.BLTH ready H4 baud=115200 loop=1349us attempts=1 patched=1 late_ack=1",
        "fydetab-bt: cu.BLTH opened count=3"])
    assert radio["wifi"]["bridge_first"]["rx"] == 4
    assert radio["wifi"]["bridge"] == dict(line=3,rx=7,down=2,invalid=3,nobuf=4,tx=5,refused=6)
    assert radio["wifi"]["bsd_disabled_line"] == 5
    assert radio["bt"]["stages"]["firmware_ms"] == 14530 and radio["bt"]["worker"]["wait_ms"] == 5000
    assert radio["bt"]["open_count"] == 3 and radio["bt"]["loop_us"] == 1349
    assert radio["bt"]["late_ack"]==1
    assert "off_ms" not in radio["bt"]["stages"] and "clkout" not in radio["bt"]
    prefix = "fydetab-bt: HYM8563 CLKOUT "
    stages = ("fydetab-bt: stages map_ms=1 rom_ms=2 firmware_ms=3 tty_ms=4 "
              "service_ms=5 registered=0 off_ms=")
    for state in ("read-failed", "other-rate-preserved", "32768-inherited", "write-failed",
                  "readback-failed", "32768-enabled", "readback-mismatch"):
        for ms in (0, 50, 2000):
            bt = summarize([darwin, prefix+state, stages+str(ms)])["bt"]
            assert bt["clkout"] == dict(line=2, state=state)
            assert bt["stages"] == dict(line=3, map_ms=1, rom_ms=2, firmware_ms=3,
                                        tty_ms=4, service_ms=5, registered=0, off_ms=ms)
    for bad in ("", "SENSITIVE", "32768-enabled SENSITIVE", "32768-inherited loop=5us",
                "50 SENSITIVE", "50 off_ms=2000", "-1", "2001", "unknown"):
        assert summarize([darwin, prefix+bad, stages+bad])["bt"] == {}
    print("PASS 4 boot orders, releases 19.1-19.4 and 19.6-19.14, 21 clock/reset combinations and malformed samples")
    for name in ("hostwake-output","bdaddr-zero", "bdaddr-ff", "bdaddr-uniform", "bdaddr-group", "bdaddr-template"):
        d = summarize([darwin, "fydetab-bt: " + name + " map=7 loop=1400us reset=1 valid-address=0 SENSITIVE"])
        assert d["bt"]["error"] == name and "SENSITIVE" not in json.dumps(d)
    stalled = summarize([darwin,"fydetab-wifi: TX flowring 2 open",
        "fydetab-wifi: TX flowring 2 open","fydetab-wifi: TX flow offline state=6 status=65535, reboot required"])
    assert stalled["wifi"]["flow_open_count"] == 2
    assert stalled["wifi"]["flow_offline"] == dict(line=4,state=6,status=65535)
    assert negative["panic_line"]==6
    assert negative["halt_watchdog_line"]==5 and "rk806_request_line" not in negative
    print("PASS 65536 desktop masks, application/session boundaries, radio stages, privacy and failed startup")


def replay(directory):
    def report(i):
        with (directory/f"boot-{i}.log").open(encoding="utf8", errors="replace") as f:
            return summarize(f)
    assert report(45)["panic_line"]==2180
    assert report(62)["os"]=="iPadOS"
    a,b,c=(report(i) for i in (58,61,63))
    assert a["metal_build"]==17 and a["args"]["cpumask"]==31
    assert a["gpu"]["longest_pending_after_unlock"]["ms"]==107528
    assert a["longest_unchanged_vop_after_unlock"]["seconds"]==106
    pending=a["longest_unchanged_vop_after_unlock"]["observed"]
    assert pending["max_pending_ms"]==107528 and pending["commits"]["outstanding_samples"]==11
    quiet=c["longest_unchanged_vop_after_unlock"]["observed"]
    assert quiet["commits"]["samples"]==6 and quiet["commits"]["outstanding_samples"]==0
    assert quiet["commits"]["first"]["submitted"]==quiet["commits"]["last"]["completed"]==1368
    assert quiet["busy_percent"]["gpu"]==dict(samples=6, low=0,high=2)
    assert "view" not in quiet and "max_pending_ms" not in quiet
    assert b["metal_build"]==c["metal_build"]==18
    assert [i["args"]["cpumask"] for i in (b,c)]==[31,255]
    assert [i["gpu"]["commit"]["mean_us"] for i in (b,c)]==[23671,19612]
    assert c["last_display"]["vop"]==3169 and c["last_display"]["seconds"]==484
    assert c["gpu"]["calls"]["3"]["n"]==14222 and c["gpu"]["calls"]["8"]["n"]==283590
    assert c["counts"]["icon_displacement_refusals"]==41 and c["counts"]["aerial_cpu_warnings"]==1
    assert c["terminal"]["unchanged_tail_samples"]==35 and c["terminal"]["last_submits"]==41
    assert c["terminal"]["tail_start_mib"]==156 and c["terminal"]["tail_end_mib"]==487
    assert not c["desktop"] and "menu_exec_after_unlock_line" not in c
    print("PASS FYDELOG2 #45 panic, #58 stalls, #61 and #63 baseline, #62 iPadOS separation")


if __name__=="__main__":
    heartbeat()
    fixtures()
    if len(sys.argv)==2:
        replay(Path(sys.argv[1]))
