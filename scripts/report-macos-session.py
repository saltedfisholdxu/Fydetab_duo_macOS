#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read Fydetab macOS logs locally. Output only documented counters and fixed names.

One JSON object per file. Every line number is relative to that log. The last
observation of each counter is kept. Missing observations mean unknown, never
zero. A process starting is not proof that its window was usable.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

# Do not copy arguments, source text, identifiers of networks, or personal paths.
REQUESTS = ("cpumask", "fydetab-vc-keep", "fy-cw", "fyde-ui", "fydetab-wifi", "fydetab-bt",
            "mali-stock-slabs", "mali-term-metal", "mali-icon-metal", "data-reset")
CLIENTS = frozenset("""
WindowServer loginwindow SecurityAgent usermanagerd Finder Dock iconservicesagent
MenuBarAgent ControlCenter SystemUIServer WindowManager WallpaperAgent Mail
VTDecoderXPCService TextInputMenuAgent NotificationCenter Terminal login zsh bash
Fydetab fydetab-wifi WallpaperAerialsExtension WallpaperImageExtension bluetoothd
BlueTool configd chronod CalendarWidgetExtension WorldClockWidget Weather WeatherWidget PhotosReliveWidget
calaccessd containermanagerd linkd""".split()) | {"Problem Reporter"}
# Ordered to match desktop/DesktopPolicy.h. Most flags are latched by the app.
FLAGS = ("Session", "ToolsKey", "PowerKey", "MenuProcess", "TopInset",
         "KickStarted", "KickOK", "OpenMenu", "WallpaperSet", "WallpaperMatch",
         "WallpaperFallback", "WallpaperKept", "TerminalRequested", "TerminalOpened",
         "PowerRequested", "PowerSent")
BT_ERRORS = frozenset("""
map-failed worker-start-failed offline clock-restore cts-timeout gpio-restore uart-restore
bad-ack-length bad-bdaddr-length bad-complete-length
bdaddr-zero bdaddr-ff bdaddr-uniform bdaddr-group bdaddr-template
bad-status-length bad-version-length bt-enable bt-in-use command-failed command-rejected
event-limit gpio-level gpio-setup gpio3-unavailable hostwake-output hardware-error invalid-hcd late-reset-data
loop-exit loop-line loop-mcr loop-mismatch loop-timeout loop-tx missing-bdaddr missing-status
mux-in-use no-command-credit no-platform patch-timeout post-version radio-alloc radio-attach
radio-init reset-low reset-no-rx rx-failed rx-line tty-line tty-start tty-tx-stall tx-not-empty
tx-timeout uart-clock uart-divisor-in-use uart-dlab uart-flow uart-held-reset uart-id uart-in-use
uart-mux uart-pins-in-use uart-pull uart-rts uart-setup unexpected-h4-type unknown-rom""".split())
CLKOUT_STATES = frozenset(("read-failed", "other-rate-preserved", "32768-inherited", "write-failed",
                           "readback-failed", "32768-enabled", "readback-mismatch"))
DISP = re.compile(
    r"\[fydetab \+(\d+)s\] disp\(val=(\d+)/(\d+) xfer=\d+ ret=(\d+) vop=(\d+)/\d+ "
    r"fb=(\d+) late=(\d+) fw=(\d+)/\d+us to=(\d+)\) mali\(sub=(\d+) bo=(\d+)/(\d+)M\)")
VIEW = re.compile(
    r"\[fydetab \+(\d+)s\] view\(console=([01]) blank=([01]) pm=(\d+)/(\d+) touch=(\d+) mouse=(\d+)\)")
BUSY = re.compile(r"rk3588-dvfs: gov (cpul|cpub01|cpub23|gpu): \d+ changes, mean \d+ MHz, busy (\d{1,3})%,")
SESSION = re.compile(r"fydetab: session-(exec|exit) ([A-Za-z0-9 -]{1,40})\[(\d+)\]")
CALLS = re.compile(r"(?:^| )(3|4|8|map|unmap):(\d+)x (\d+)/(\d+)ms")
METRICS = {
    "linear_textures": (r"L lin (\d+)/(\d+)/(\d+) sh (\d+) cp (\d+) bk (\d+) pass (\d+)/(\d+)$",
                        "made refused refused_again shadows copies_in texels_back in_place through_copy"),
    "no_copy": (r"N no-copy (\d+) dealloc (\d+)/(\d+) surface (\d+)/(\d+)$",
                "buffers released made surface_released surface_made"),
    "no_copy_ranges": (r"N no-copy ranges checked (\d+) remapped (\d+)$", "checked remapped"),
    "commit": (r"G commit-to-complete n=(\d+) total=(\d+)ms max=(\d+)ms mean=(\d+)us",
               "n total_ms max_ms mean_us"),
    "vkpipe": (r"vkpipe n=(\d+) failed=(\d+) total=(\d+)ms max=(\d+)ms", "n failed total_ms max_ms"),
    "vktranslate": (r"vktranslate hit=(\d+) miss=(\d+) writes=(\d+) rejected=(\d+)", "hit miss writes rejected"),
    "vkcache": (r"vkcache load=(\d+) hit=(\d+) miss=(\d+) save=(\d+) trunc=(\d+) mismatch=(\d+) "
                r"same=(\d+) readErr=(\d+) writeErr=(\d+) evict=(\d+)",
                "load hit miss save trunc mismatch same read_err write_err evict"),
    "vktarget": (r"vktarget hit=([0-9]{1,20}) miss=([0-9]{1,20}) spareMiB=([0-9]{1,20}) "
                 r"evict=([0-9]{1,20}) oom=([0-9]{1,20})$", "hit miss spare_MiB evict oom"),
    "vktls": (r"vktls req=(\d+) peakKiB=(\d+) over=(\d+) refs=(\d+) budget=(\d+) kept=(\d+) purge=(\d+)$",
              "requests peak_KiB oversize shared budget kept purged"),
    "vkslabs": (r"vkslabs reuse=(\d+)/(\d+)/(\d+) free=(\d+)/(\d+) tlsKiB=(\d+) evict=(\d+)",
                "cs_reuse desc_reuse tls_reuse cs_free desc_free tls_KiB evictions"),
    "vkslabs_unavailable": (r"vkslabs available=(-?\d+)", "status"),
    "vkactive_unavailable": (r"vkactive unavailable=(-?\d+)", "status"),
    "vkactive": (r"vkactive count=(\d+) dropped=(\d+)", "count dropped"),
}


def numbers(row, names, match):
    return {"line": row, **dict(zip(names.split(), map(int,match.groups()), strict=True))}


def flags(word):
    return [name for i,name in enumerate(FLAGS) if word & (1 << i)]


def radio(row, line, wifi, bt):
    if line.startswith("FydetabEthernet:"):
        if m := re.search(r"AP6275P carrier (up|down) enabled=([01])", line):
            wifi["carrier"] = dict(line=row, up=m[1]=="up", enabled=m[2]=="1")
        if "BSD interface enabled" in line:
            wifi["bsd_enabled_line"] = row
        if "BSD interface disabled" in line:
            wifi["bsd_disabled_line"] = row
        if m := re.fullmatch(r"FydetabEthernet: bridge rx=(\d+) down=(\d+) invalid=(\d+) nobuf=(\d+) "
                             r"tx=(\d+) refused=(\d+)", line):
            counters = numbers(row, "rx down invalid nobuf tx refused", m)
            wifi.setdefault("bridge_first", counters)
            wifi["bridge"] = counters
        return
    if line.startswith("fydetab-wifi:"):
        for text, label in (("FW booted in ", "fw_boot"), ("MsgBuf ready", "msgbuf"),
                            ("AP6275P station ready on existing", "ready"), ("link lost", "lost"),
                            ("en0 MAC sync failed", "mac_sync_failed"), ("FW HALT", "halt"),
                            ("FW boot failed", "boot_failed"), ("disabled or unsupported", "disabled"),
                            ("flowring create timed out", "ring_timeout"), ("join setup failed", "setup_failed"),
                            ("scan request failed", "scan_failed"), ("unexpected PCI id", "pci_failed")):
            if line.startswith("fydetab-wifi: " + text):
                wifi[label+"_line"] = row
        if m := re.fullmatch(r"fydetab-wifi: TX flow offline state=([0-8]) status=(\d{1,5}), reboot required",line):
            wifi["flow_offline"] = numbers(row, "state status", m)
        if line == "fydetab-wifi: TX flowring 2 open":
            wifi["flow_open_line"] = row
            wifi["flow_open_count"] = wifi.get("flow_open_count",0) + 1
        if m := re.match(r"fydetab-wifi: boot scan (?:ok|empty) in (\d+) ms \((\d+) records, (\d+) APs\)", line):
            wifi["scan"] = numbers(row,"ms records aps",m)
        if m := re.match(r"fydetab-wifi: join (succeeded|failed) \(result (-?\d+)\)", line):
            wifi["join"] = dict(line=row, ok=m[1]=="succeeded", result=int(m[2]))
        if m := re.match(r"fydetab-wifi: alive: link=(up|down) flow=\d+ ioctl=\d+ ev=\d+ "
                         r"rx=(\d+)/(\d+) tx=(\d+)/(\d+)/(\d+)",line):
            wifi["sample"] = dict(line=row, up=m[1]=="up", rx=list(map(int,m.groups()[1:3])),
                                  tx=list(map(int,m.groups()[3:])))
    if line.startswith("fydetab-bt:"):
        if line.startswith("fydetab-bt: HYM8563 CLKOUT "):
            state = line.removeprefix("fydetab-bt: HYM8563 CLKOUT ")
            if state in CLKOUT_STATES:
                bt["clkout"] = dict(line=row, state=state)
            return
        if m := re.fullmatch(r"fydetab-bt: worker start_ms=(\d+) wait_ms=(\d+)",line):
            bt["worker"] = numbers(row, "start_ms wait_ms", m)
            return
        if line.startswith("fydetab-bt: stages "):
            # off_ms is the requested reset interval. Older kernels omit it.
            core, sep, off = line.partition(" off_ms=")
            if sep and off not in ("0", "50", "2000"):
                return
            if m := re.fullmatch(r"fydetab-bt: stages map_ms=(\d+) rom_ms=(\d+) firmware_ms=(\d+) "
                                 r"tty_ms=(\d+) service_ms=(\d+) registered=([01])",core):
                bt["stages"] = numbers(row, "map_ms rom_ms firmware_ms tty_ms service_ms registered", m)
                if sep:
                    bt["stages"]["off_ms"] = int(off)
            return
        if m := re.fullmatch(r"fydetab-bt: cu\.BLTH opened count=(\d+)",line):
            bt["open_count"] = int(m[1])
        if m := re.search(r"\bloop=(\d+)us\b", line):
            bt["loop_us"] = int(m[1])
        label = line[11:].strip().split(" ",1)[0]
        if line.startswith("fydetab-bt: cu.BLTH ready"):
            bt["tty_ready_line"] = row
        elif line.startswith("fydetab-bt: cu.BLTH opened"):
            bt["tty_open_line"] = row
        elif label in BT_ERRORS:
            bt.update(error=label, error_line=row)
        elif not label.startswith("pads="):
            return
        for k,v in re.findall(r"\b(op|opcode|status|tx|rx|lsr|msr|reset|attempts|patched|late_ack|valid-address|cts|hostwake)="
                              r"(0x[0-9a-f]+|[0-9]+)\b",line):
            bt[k] = int(v,16 if v.startswith("0x") else 10)
        if m := re.match(r"fydetab-bt: pads=([0-9a-f]+)/([0-9a-f]+)/([0-9a-f]+) ",line):
            bt["pads"] = [int(x,16) for x in m.groups()]


def describe_unchanged(span, observations):
    """Correlate only observed intervals. A counter reset is not an input burst.
    Neither a software blank flag nor an unchanged VOP count proves physical sleep.
    """
    samples = {}
    for row, name, value in observations:
        if span["start_line"] <= row <= span["end_line"]:
            samples.setdefault(name, []).append(value)
    details = {}
    if ws := samples.get("ws"):
        details["commits"] = dict(samples=len(ws), first=ws[0], last=ws[-1],
                                  outstanding_samples=sum(c["submitted"]!=c["completed"] for c in ws))
    if pending := samples.get("ep"):
        details["max_pending_ms"] = max(pending)
    for name in ("cpul", "cpub01", "cpub23", "gpu"):
        if values := samples.get(name):
            details.setdefault("busy_percent",{})[name] = dict(samples=len(values), low=min(values), high=max(values))
    if views := samples.get("view"):
        v = dict(samples=len(views), first=views[0], last=views[-1],
                 blank_samples=sum(t["blank"] for t in views),
                 console_samples=sum(t["console"] for t in views))
        if len(views)>1:
            for k in ("mouse","touch","pm_callbacks"):
                if all(a[k]<=b[k] for a,b in zip(views,views[1:])):
                    v[k+"_delta"] = views[-1][k]-views[0][k]
        details["view"] = v
    return details


def summarize(lines):
    result = {}
    session, events = [], []
    menu_diag, menu_trace, console_stages, pty_data = [], [], [], []
    menu_details, widget_trace, widget_state, widget_log = [], [], [], []
    wifi, bt, gpu, terminal = {},{},{},{}
    args = {}
    counts = Counter()
    unlock = first_menu = last_disp = plateau = longest = None
    observations = []
    paired_view_line = None
    def observe(row, name, value):
        if unlock:
            if len(observations) < 65536:
                observations.append((row,name,value))
            else:
                counts["observation_overflow"] += 1
    kernels = 0
    ipad_line = None
    refused_at = args_at = -50
    terminal_mib = None
    # Expected kernel log lines are short. Ignore corruption instead of copying it to output.
    for row, raw in enumerate(lines,1):
        if len(raw)>4096:
            continue
        line = raw.strip()
        if m := re.match(r"Darwin Kernel Version (\d+)\.",line):
            kernels += 1
            if kernels>1:
                return {"os":"multiple-boots", "line":row}
            if m[1]=="23":
                ipad_line = row
            if m[1]=="25":
                result["os"]="macOS"
        # Each FYDELOG2 slot is one boot. Keep checking for a second banner
        # in either order without treating iPadOS events as macOS samples.
        if ipad_line is not None:
            continue
        # A console writer may split launchd's line between unrelated messages.
        # Take continuation options only inside a short board-specific fragment.
        if "boot-args = " in line:
            args_at = row
        if row==args_at or (row-args_at<=3 and "fydetab-usb=5" in line and "mali-metal=1" in line):
            tokens = line.split("boot-args = ",1)[-1].split()
            for key in REQUESTS:
                vs = [v.partition("=")[2] for v in tokens if v.partition("=")[0]==key]
                if vs:
                    args[key] = (int(vs[0]) if key not in args and len(vs)==1 and
                                 re.fullmatch("[0-9]{1,6}",vs[0]) else "invalid")
        if "panic(cpu " in line or "Debugger message: panic" in line or "fydetab: panic halted on screen" in line:
            result.setdefault("panic_line",row)
        if m := re.search(r"owner Data: GPU addon (\d+) files, (\d+) written, (\d+) same, (\d+) failed", line):
            result["addon"]=numbers(row,"files written same failed",m)
        if "UNLOCKED(0)" in line and "ACMTRM:" in line and not unlock:
            result["unlock_line"]=unlock=row
        if m := SESSION.search(line):
            op, name, pid = m.groups()
            if name in CLIENTS:
                if name=="MenuBarAgent" and op=="exec" and unlock and not first_menu:
                    result["menu_exec_after_unlock_line"]=first_menu=row
                event=dict(line=row, op=op,name=name,pid=int(pid))
                if op=="exit" and (status := re.match(r" status=(0x[0-9a-f]{1,8}|0) ", line[m.end():])):
                    event["status"] = int(status[1], 0)
                if op=="exit" and (reason := re.search(r"reason=(\d+):(\d+)",line)):
                    event["reason"]=list(map(int,reason.groups()))
                if len(session)<512:
                    session.append(event)
                else:
                    counts["session_overflow"]+=1
        if m := re.fullmatch(r"fydetab: desktop state=(0x[0-9a-f]{1,4}|0)",line):
            if len(events)<16:
                events.append(dict(line=row, flags=flags(int(m[1],0))))
        if m := re.fullmatch(r"fydetab: menu-diag k1=(\d{1,3}) en=(\d{1,3}) bs=(\d{1,3}) "
                             r"(?:k2=(\d{1,3}) )?fb=(\d{1,3})(?: fbk=(\d{1,3}) ex=(\d{1,3}))?", line):
            values = [int(v) if v is not None else 255 for v in m.groups()]
            if len(menu_diag) < 16 and max(values) <= 255:
                # 255 is the initial 'not observed' sentinel. A zero kick RC
                # alone says nothing about the subsequent process lifetime.
                fields = dict(zip(("k1","en","bs","k2","fb","fbk","ex"),
                                  (v if v != 255 else None for v in values)))
                menu_diag.append(dict(line=row, **fields))
        if m := re.fullmatch(r"fydetab: menu-trace=(0x[0-9a-f]{1,8}|0)", line):
            v = int(m[1], 0)
            # Tagged records use the reserved zero attempt in 0x70xxxxxx.
            if v >> 24 == 0x70:
                state, kind = (v >> 12) & 15, (v >> 16) & 15
                if len(menu_details) < 16 and state <= 8 and kind <= 6:
                    rc = v & 255
                    menu_details.append(dict(line=row, user_rc=None if rc == 255 else rc,
                        user_flags=(v >> 8) & 15, fallback_state=state, exit_kind=kind,
                        pending=bool(v & (1<<20)), suspended=bool(v & (1<<21)),
                        proxy_suspended=bool(v & (1<<22)), crashes=bool(v & (1<<23))))
            elif len(menu_trace) < 16 and v < 2**31:
                menu_trace.append(dict(line=row, system_rc=v&255, fallback_rc=(v>>8)&255,
                    system_flags=(v>>16)&15, fallback_flags=(v>>20)&15, attempt=(v>>24)&15,
                    present=bool(v & (1<<28)), loaded=bool(v & (1<<29)), system_path=bool(v & (1<<30))))
        if m := re.fullmatch(r"fydetab-usb: (ctrl|shift)_usb=([01]) \1_chord=([01]) \1_hid=([01]) \1_array=([01])", line):
            result[m[1] + "_path"] = dict(zip(("usb", "chord", "hid", "array"), (x == "1" for x in m.groups()[1:])))
        if m := re.fullmatch(r"FydetabDisplay: display-scale=[0123] display-rotation=(0|90|180|270)", line):
            result["panel_rotation_request"] = int(m[1])
        if m := re.fullmatch(r"fydetab-power: brightness=([0-9]{1,3})%", line):
            if int(m[1]) <= 100:
                result["brightness_initial"] = int(m[1]) or None
        if m := re.fullmatch(r"fydetab-power: battery ([0-9]{1,3})% ([0-9]{1,5}) mV (-?[0-9]{1,5}) mA "
                             r"sbs=(?:0|0x[0-9a-f]{1,4}) sc=(?:0|0x[0-9a-f]{1,4}) ext=([01]) chrg=([01])", line):
            pct, mv, ma, ext, charging = map(int, m.groups())
            if pct <= 100 and 0 < mv <= 65535 and -32768 <= ma <= 32767:
                result["battery_latest"] = dict(percent=pct, mv=mv, ma=ma, external=bool(ext), charging=bool(charging))
        if re.fullmatch(r"fydetab: audio: request 0 \(start out\), want=0x[13]", line):
            counts["audio_output_requests"] += 1
        if m := re.fullmatch(r"fydetab: audio: plug-in: ([0-9]{1,10}) writes \([0-9]{1,10} frames/io, "
                             r"([0-9]{1,10}) total\); ahead -?[0-9]{1,10}\.\.-?[0-9]{1,10} "
                             r"behind -?[0-9]{1,10}\.\.-?[0-9]{1,10}; mix peak ([0-9]{1,5}); "
                             r"in_miss [0-9]{1,10}; intv(?: [0-9]{1,10}){6}", line):
            writes, frames, peak = map(int, m.groups())
            if max(writes, frames) < 2**32 and peak <= 32768:
                result["audio_last_mix"] = dict(writes=writes, frames=frames, peak=peak)
        if m := re.fullmatch(r"FydetabHid: gestures=0x([0-9a-f]{1,2})", line):
            gesture_bits = int(m[1], 16)
            if 0 < gesture_bits < 32:
                keys = ("pair", "vertical", "horizontal", "right_click", "error")
                result["gestures"] = {key: bool(gesture_bits & (1 << i)) for i, key in enumerate(keys)}
        if line == "FydetabDisplay: cw90 logical=2560x1600 physical=1600x2560":
            result["cw90"] = dict(configured=True, copy_us=[], skips=[])
        if "cw90" in result:
            cw = result["cw90"]
            if m := re.fullmatch(r"FydetabDisplay: cw90 slot=[0-3] copy_us=(\d{1,9})", line):
                if len(cw["copy_us"]) < 4:
                    cw["copy_us"].append(int(m[1]))
            if m := re.fullmatch(
                    r"FydetabDisplay: cw90 slot=[0-3] copy_us=(\d{1,9}) frame=(\d{1,4}) map=(\d{1,9}) "
                    r"sync=(\d{1,9}) rotate=(\d{1,9}) unmap=(\d{1,9}) clean=(\d{1,9}) helped=(\d{1,2})", line):
                total, frame, *times, helped = map(int, m.groups())
                if (1 <= frame <= 8192 and total == sum(times) and helped <= 40
                        and len(cw["copy_us"]) < 23):
                    cw["copy_us"].append(total)
                    fields = ("map_us", "sync_us", "rotate_us", "unmap_us", "clean_us")
                    cw.setdefault("phases", []).append(dict(zip(fields, times), frame=frame, helper_bands=helped))
            if m := re.fullmatch(r"FydetabDisplay: cw90 skip=([1-5])", line):
                if len(cw["skips"]) < 4:
                    cw["skips"].append(int(m[1]))
            if m := re.fullmatch(r"FydetabDisplay: cw90 rejected=([1-5]) dims=(\d{1,5})x(\d{1,5})", line):
                if len(cw.setdefault("rejected", [])) < 4:
                    cw["rejected"].append(numbers(row, "reason width height", m))
        if m := re.fullmatch(r"fydetab: screen-aspect=([12])", line):
            result["desktop_aspect"] = "landscape" if m[1] == "2" else "portrait"
        if m := re.fullmatch(r"mali: user: \[Weather\] fe: weather-fc: (retry accepted|retry refused|rebuild unavailable)", line):
            counts["weather_fc_" + m[1].replace(" ", "_")] += 1
        if m := re.fullmatch(r"fydetab: weather-state=(0x[0-9a-f]{1,2}|0)", line):
            v = int(m[1], 16)
            if v < 64 and "weather_state" not in result:
                names = ("opened", "launched", "active", "terminated", "hidden", "failed")
                result["weather_state"] = {name: bool(v & (1 << i)) for i, name in enumerate(names)}
        if m := re.fullmatch(r"fydetab: widget-log=(0x[0-9a-f]{1,5})", line):
            v = int(m[1], 16)
            status, manual = (v >> 12) & 7, bool(v & 0x8000)
            classes = ("container", "protection", "database", "descriptor", "discovery", "reload_request",
                       "weather_reload", "timeline", "archive", "before_unlock", "restricted", "store_blocked")
            if v >> 15 == 1 and result.get("kernel_release") in ("19.12", "19.13", "19.14"):
                classes = ("app_reload_failed", "extension_request", "daemon_no_keys", "daemon_success",
                           "desktop_loaded", "reload_request", "weather_reload", "timeline_failed",
                           "archive_failed", "desktop_failed", "restricted", "store_blocked")
            valid = 1 <= status <= 6 and (status == 2) == bool(v & 4095)
            if v >> 15 == 2 and valid and "calendar_log" not in result:
                names = (*classes[:6], "calendar_reload", *classes[7:])
                result["calendar_log"] = dict(line=row, status=status,
                    categories=[name for i, name in enumerate(names) if v & (1 << i)])
            if (v <= 0xffff and valid
                    and not any(item["manual"] == manual for item in widget_log)):
                widget_log.append(dict(line=row, status=status, manual=manual,
                                       categories=[name for i, name in enumerate(classes) if v & (1 << i)]))
        if m := re.fullmatch(r"fydetab: widget-state=(0x[0-7]?[0-9a-f]{1,3}|0)", line):
            v = int(m[1], 0)
            stages = {name: (v >> (3*i)) & 7
                      for i, name in enumerate(("calendar", "photos", "clock", "weather"))}
            if len(widget_state) < 4 and max(stages.values()) <= 5:
                widget_state.append(dict(line=row, **stages, photos_registry=(v >> 12) & 3,
                                         manual=bool(v & (1 << 14))))
        if m := re.fullmatch(r"fydetab: widget-trace=(0x[0-9a-f]{1,6}|0)", line):
            v = int(m[1], 0)
            if len(widget_trace) < 4 and 1 <= ((v >> 18) & 7) <= 6 and (v >> 21) <= 6:
                fields = ("before_present", "before_protected", "attempted", "register_ok",
                          "after_present", "after_protected", "query", "recheck")
                widget_trace.append(dict(line=row, **{k: (v >> (3*i)) & 7 for i,k in enumerate(fields)}))
        if m := re.fullmatch(r"fydetab: console-stage=([0-9]|1[0-4])", line):
            if len(console_stages) < 15:
                console_stages.append(dict(line=row,stage=int(m[1])))
        if m := re.fullmatch(r"fydetab: pty-data (Terminal|Fydetab)\[([1-9]\d{0,8})\]", line):
            if len(pty_data) < 8:
                pty_data.append(dict(line=row,name=m[1],pid=int(m[2])))
        if m := DISP.search(line):
            d=numbers(row,"seconds val rejected ret vop fb late waits timeouts submissions bo mib",m)
            if not last_disp or last_disp["vop"]!=d["vop"] or d["seconds"]<last_disp["seconds"]:
                plateau=d
            last_disp=d
            paired_view_line=None
            if unlock:
                start = result.setdefault("first_post_unlock",d)
                ref = max(plateau["seconds"], start["seconds"])
                gap=d["seconds"]-ref
                if gap>0 and (not longest or gap>longest["seconds"]):
                    longest=dict(seconds=gap,from_s=ref,to_s=d["seconds"],vop=d["vop"],
                                 start_line=max(start["line"],plateau["line"]),end_line=row)
        if m := VIEW.fullmatch(line):
            v=numbers(row,"seconds console blank pm_ordinal pm_callbacks touch mouse",m)
            if (last_disp and last_disp["seconds"]==v["seconds"] and not paired_view_line and
                    row-last_disp["line"]<=8 and max(v[k] for k in ("touch","mouse","pm_ordinal","pm_callbacks"))<=0xffffffff):
                paired_view_line=row
                result["last_view"]=v
                # Anchor both records at the same heartbeat, not the later printf.
                observe(last_disp["line"],"view",v)
            else:
                counts["unmatched_view"]+=1
        if (m := BUSY.match(line)) and int(m[2])<=100:
            observe(row,m[1],int(m[2]))
        if line.startswith(("fydetab-wifi:", "fydetab-bt:", "FydetabEthernet:")):
            radio(row,line,wifi,bt)
        if m := re.fullmatch(r"fydetab: macOS b(19\.(?:[12346789]|10|11|12|13|14)) halt-policy=after-drain",line):
            result["kernel_release"]=m[1]
        for message,field in (("halt requested, waiting for filesystem drain", "halt_requested_line"),
                              ("halt watchdog armed after drain (6s)", "halt_drained_line"),
                              ("halt watchdog skipped busy=", "halt_busy_line"),
                              ("halt watchdog unavailable after drain", "halt_timer_failed_line"),
                              ("shutdown calling host_reboot(", "host_reboot_line")):
            if line.startswith("fydetab: "+message):
                result[field]=row
        if line.startswith("fydetab: shutdown -> rk806 dev_off"):
            result["rk806_request_line"]=row
        if line.startswith("fydetab: halt watchdog fired"):
            result["halt_watchdog_line"]=row
        if line.startswith("process WallpaperAerials[") and "caught burning CPU!" in line:
            counts["aerial_cpu_warnings"]+=1
        if m := re.match(r"(login|zsh|bash|path_helper)\[\d+\] triggered unnest",line):
            terminal.setdefault("dyld_observation",{})[m[1]]=row
        if "mali: user:" not in line:
            continue
        if m := re.search(r"mali: user: metal: NativeMaliMetal .*build=b(\d+)\b",line):
            result["metal_build"]=int(m[1])
        if m := re.search(r"specialized=([01])/([01])",line):
            gpu["specialized"]=numbers(row,"selected requested",m)
        if "[Terminal]" in line:
            if "device ready, handing" in line:
                terminal["metal_ready_line"]=row
            if m := re.search(r"mem t: footprint (\d+) MB",line):
                terminal_mib=int(m[1])
                terminal["sample_max_mib"]=max(int(m[1]),terminal.get("sample_max_mib",0))
                terminal.setdefault("sample_first_mib",int(m[1]))
            if "calls:" in line and (m:=re.search(r" 8:(\d+)x ",line)):
                terminal["submit_samples"]=terminal.get("submit_samples",0)+1
                terminal.setdefault("first_submits",int(m[1]))
                if int(m[1])!=terminal.get("last_submits"):
                    terminal["unchanged_tail_samples"]=0
                    terminal["tail_start_mib"]=terminal_mib
                terminal["unchanged_tail_samples"]+=1
                terminal["tail_end_mib"]=terminal_mib
                terminal["last_submits"]=int(m[1])
        if "[iconservicesagent] fe:" in line:
            if "render pipeline refused:" in line:
                refused_at=row
                counts["icon_refusals"]+=1
            if 'symbol: Some("displacementMap_v1")' in line and row-refused_at<=12:
                counts["icon_displacement_refusals"]+=1
                refused_at=-10
        if "device-OOM total=" in line and (m:= re.search(r"device-OOM total=(\d+)",line)):
            gpu["device_oom_max"]=max(gpu.get("device_oom_max",0),int(m[1]))
        if "mali: user: status: " not in line:
            continue
        status=line.partition("mali: user: status: ")[2]
        if m:=re.match(r"c(\d+)/(\d+) d(\d+)\b",status):
            sample=numbers(row,"submitted failed completed",m)
            gpu["last_commands"]=sample
            observe(row,"ws",sample)
        if m:=re.match(r"EP(\d+) pending_ms=(\d+) phase=([a-f0-9]{2}) scheduled_us=(-?\d+)",status):
            last_ep=dict(line=row,index=int(m[1]),ms=int(m[2]),phase=int(m[3],16),scheduled_us=int(m[4]))
            observe(row,"ep",last_ep["ms"])
            if unlock and last_ep["ms"]>gpu.get("longest_pending_after_unlock",{}).get("ms",-1):
                gpu["longest_pending_after_unlock"]=last_ep
            if last_ep["ms"]>gpu.get("longest_pending",{}).get("ms",-1):
                gpu["longest_pending"]=last_ep
        if m:=re.match(r"vkactive state=(\d+) p=(\d+) ms=(\d+) vs=(\d+) fs=(\d+)",status):
            if int(m[3])>gpu.get("longest_active",{}).get("age_ms",-1):
                gpu["longest_active"]=numbers(row,"state pipeline age_ms vs_words fs_words",m)
        if status.startswith("C calls:"):
            gpu["calls"]={k:dict(n=int(n),total_ms=int(total),max_ms=int(peak))
                          for k,n,total,peak in CALLS.findall(status)}
        for key,(pat,names) in METRICS.items():
            if m:=re.match(pat,status):
                if key == "vktarget" and any(int(x) >= 1 << 64 for x in m.groups()):
                    break
                gpu[key]=numbers(row,names,m)
                break
    if ipad_line is not None:
        return {"os":"iPadOS","line":ipad_line}
    if result.get("os")!="macOS":
        return {"os":"unknown"}
    if longest:
        longest["observed"]=describe_unchanged(longest,observations)
    result.update(menu_details=menu_details, widget_trace=widget_trace, widget_state=widget_state, widget_log=widget_log)
    result.update(menu_diag=menu_diag,menu_trace=menu_trace,console_stages=console_stages,pty_data=pty_data)
    result.update(args=args,session=session,desktop=events,counts=counts,wifi=wifi,bt=bt,
                  gpu=gpu,terminal=terminal,last_display=last_disp,
                  longest_unchanged_vop_after_unlock=longest)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--pretty",action="store_true")
    args = parser.parse_args()
    for idx,p in enumerate(args.logs,1):
        with p.open(encoding="utf8",errors="replace") as f:
            result = summarize(f)
        print(json.dumps({"input":idx, **result}, indent=2 if args.pretty else None))


if __name__=="__main__":
    main()
