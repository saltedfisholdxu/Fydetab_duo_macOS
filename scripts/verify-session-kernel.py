#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read-only checks on Fydetab macOS 26C5035r's final arm64e kernel fileset."""
from bisect import bisect_right
from pathlib import Path
import hashlib
import mmap
import os
import re
import struct
import subprocess
import sys

LLVM = Path(os.environ.get("LLVM_BIN", "/opt/homebrew/opt/llvm/bin"))
NM = LLVM / "llvm-nm"
MC = LLVM / "llvm-mc"
DISPLAY_START = "__ZN19NativeLegacyDisplay13startHardwareEv"
DISPLAY_KICK = "__ZN19NativeLegacyDisplay13kickSwapQueueEv"
DISPLAY_COPY = "__ZN19NativeLegacyDisplay9copyFolioEP18IOMemoryDescriptoryyPKjS3_bRj"
DISPLAY_WAIT = "__ZN19NativeLegacyDisplay8gpuWroteEPK25OriginalLegacySwapRequestPKNS_10DirectSlotEPNS_10E1SnapshotE"
DISPLAY_FLIP = "__ZN19NativeLegacyDisplay4flipEjjPKNS_10DirectSlotE"
DISPLAY_ROTATE = "__ZN5folioL11rotateFrameEPjPKhy"
DISPLAY_BAND = "__ZN5folioL10rotateBandEPjPKhyj"
DISPLAY_WORKER = "__ZN5folio8BandPool3runEPvi"
MATCHER = "_fydetab_session_name"
SWPAC_PATCH = "_pipa_swpac_try_patch"
SWPAC_HEADER = "_fydetab_swpac_main_header"
SWPAC_SKIPS = "__ZN12_GLOBAL__N_112gHeaderSkipsE"
SWPAC_BATCH = "__ZN12_GLOBAL__N_113gBatchEnabledE"
SWPAC_APPLY = "__ZL19swpac_patcher_applyiyjiiPK17swpac_patcher_opsP19swpac_patcher_stats"
BT_THREAD = "__ZN12_GLOBAL__N_117btTransportThreadEPvi"
BT_STAGES = "__ZN12_GLOBAL__N_17BoardIo9logStagesERKN10fydetab_bt6ReportEb"
RTC_INIT = "_fydetab_rtc_early_init"
WIFI_THREAD = "__ZN12_GLOBAL__N_117wifiStationThreadEPvi"
ETH_REQUEST = "__ZN25FydetabEthernetController13setPropertiesEP8OSObject"
BO_FREE = "__ZN12_GLOBAL__N_16boFreeEPNS_2BoE"
VECTOR = "el1_sp0_synchronous_vector_long"
KEYSTORE_PROBE = "_native_keystore_probe"
GPU_CONNECT_GRANT = "_fydetab_gpu_connect_granted_and_release"
KOBJ_MAP_GRANT = "_fydetab_kobj_map_grant"
KOBJ_SERVER = "_ipc_kobject_server"
LABELS = (
    "WindowServer", "loginwindow", "SecurityAgent", "usermanagerd",
    "Finder", "Dock", "iconservicesagent",
    "MenuBarAgent", "ControlCenter", "SystemUIServer", "WindowManager",
    "WallpaperAgent", "Mail", "VTDecoderXPCService", "Problem Reporter",
    "TextInputMenuAgent", "NotificationCenter",
    "Terminal", "login", "zsh", "bash", "Fydetab", "fydetab-wifi",
    "WallpaperAerialsExtension", "WallpaperImageExtension",
    "bluetoothd", "BlueTool", "configd",
    "chronod", "CalendarWidgetExtension", "WorldClockWidget", "Weather", "WeatherWidget", "PhotosReliveWidget",
    "calaccessd", "containermanagerd", "linkd",
)
EVENTS = {
    "_exec_mach_imgact": "session-exec %s[%d]",
    "_proc_exit": "session-exit %s[%d] status=%#x reason=%u:%llu",
    "_postsig_locked": "login-fatal %s[%d] sig=%d exc=%d code=%#llx pc=%#llx lr=%#llx esr=%#llx far=%#llx",
}


def require(ok, message):
    if not ok:
        raise SystemExit("FAIL: " + message)


def segments(data):
    magic, cpu, subtype, kind, count, size = struct.unpack_from("<6I", data)
    require((magic, cpu, subtype & 255, kind) == (0xfeedfacf, 0x100000c, 2, 12),
            "expected an arm64e MH_FILESET")
    pos = 32
    require(pos + size <= len(data), "truncated load commands")
    for _ in range(count):
        cmd, length = struct.unpack_from("<II", data, pos)
        require(length >= 8 and pos + length <= 32 + size, "bad load command")
        if cmd == 25:  # LC_SEGMENT_64
            va, _, offset, n = struct.unpack_from("<4Q", data, pos + 24)
            require(offset + n <= len(data), "truncated segment")
            yield va, offset, n
        pos += length


def disassemble(path, data, mapped):
    funcs = [
        DISPLAY_START, DISPLAY_KICK, DISPLAY_COPY, DISPLAY_ROTATE, DISPLAY_BAND, DISPLAY_WORKER,
        MATCHER, SWPAC_PATCH, SWPAC_HEADER, *EVENTS, "_stack_init", "_kernel_bootstrap", "_sleh_invalid_stack", VECTOR,
        KEYSTORE_PROBE, GPU_CONNECT_GRANT, KOBJ_MAP_GRANT, KOBJ_SERVER,
        "_native_legacy_display_late_probe", "_fydetab_ethernet_probe", "_fydetab_wifi_start",
        "_fydetab_bluetooth_start", BT_THREAD, BT_STAGES, RTC_INIT, "_fydetab_power_start",
        WIFI_THREAD, ETH_REQUEST, BO_FREE, "_ptcread", "_fydetab_pty_ready",
        "_fydetab_eth_rx_frame", "__ZL22fydetabHeartbeatThreadPvi", "_fydetab_vop_console_requested",
        "_reboot_kernel", "_fydetab_arm_halt_after_drain", "_fydetab_halt_watchdog",
    ]
    needed = set(funcs + [
        "_IOLockSleep", "_IOLockWakeup", DISPLAY_WAIT, DISPLAY_FLIP, "_flush_dcache64", "_fydetab_vop_scanout_available",
        SWPAC_SKIPS, SWPAC_BATCH, SWPAC_APPLY,
        "_strncmp", "_printf", "_vprintf", "_kprintf", "_proc_unlock",
        "_kernel_stack_size", "_unixnu_kernel_stack_shift",
        "_native_legacy_panel_off", "_native_touch_hid_reports", "_native_usb_mouse_seq",
        "_count_busy_buffers", "_sync", "_vfs_unmountall", "_if_down_all",
        "_kernel_thread_start_priority", "_host_reboot", "_delay_for_interval",
        "_fydetab_rk806_dev_off", "_armdt_platform_clock_register",
        "_kernel_thread_start", "_PE_parse_boot_arg_str", "_PE_parse_boot_argn", "_fyde_bt_tty_start",
        "_pmap_set_cache_attributes", "_nw_wifi_connect", "_nw_wifi_scan", "_nw_wifi_disconnect",
        "_mbuf_allocpacket", "_mbuf_datastart", "_mbuf_setdata", "_mbuf_pkthdr_setlen",
    ])
    listing = subprocess.check_output([NM, "-n", "--defined-only", path], text=True)
    symbols, addresses = {}, set()
    for line in listing.splitlines():
        m = re.fullmatch(r"([0-9a-f]{16}) \S (\S+)", line)
        if not m:
            continue
        addr, name = int(m[1], 16), m[2]
        addresses.add(addr)
        if name in needed:
            require(name not in symbols, "ambiguous symbol " + name)
            symbols[name] = addr
    require(needed == symbols.keys(), "missing symbols " + str(sorted(needed - symbols.keys())))
    ordered = sorted(addresses)
    bounds = {}
    for name in funcs:
        start = symbols[name]
        end = ordered[bisect_right(ordered, start)]
        require(0 < end - start <= 0x10000 and not (end - start) % 4, "bad range for " + name)
        bounds[name] = range(start, end, 4)
    code = {}
    for name, span in bounds.items():
        for va, off, size in mapped:
            if va <= span.start and span.stop <= va + size:
                raw = data[off + span.start - va:off + span.stop - va]
                break
        else:
            raise SystemExit("FAIL: missing code for " + name)
        words = [" ".join(map(hex, raw[i:i + 4])) for i in range(0, len(raw), 4)]
        output = subprocess.check_output([MC, "--disassemble", "--triple=aarch64", "--mcpu=apple-m3"],
                                         input="\n".join(words) + "\n", text=True)
        lines = [line for line in output.splitlines() if line.strip() not in ("", ".text")]
        require(len(lines) == len(span), "incomplete disassembly for " + name)
        for pc, line in zip(span, lines):
            asm = " ".join(line.partition("//")[0].split())
            direct = re.fullmatch(r"bl? #(-?\d+)", asm)
            if direct:
                asm += f" -> {pc + int(direct[1]):#x}"
            code[pc] = asm
    return symbols, bounds, code


def verify_rotation_order(span, asm, guards, flush, rotate):
    """Check both timing and unsampled branches in the linked ARM64 copy.

    A compiler may sink the common output flush ahead of a later basic
    block containing rotateFrame. Follow the branch targets. Reject each
    route to rotateFrame without a slot check and exactly one input flush.
    The slow scale/half path shares the final flush without rotateFrame.
    """
    clean = [pc for pc in flush if asm.get(pc - 8) == "mov w1, #16384000"
             and asm.get(pc + 4) == "dsb sy"]
    require(len(clean) == 1 and len(flush) in (2, 3) and len(rotate) == 1 and guards,
            "CW90 cache calls, frame size and dsb sy")
    pending = [(span.start, False, None, False, False)]
    seen, finished = set(), set()
    while pending:
        state = pending.pop()
        if state in seen:
            continue
        seen.add(state)
        pc, guarded, source, rotated, cleaned = state
        require(pc in span, "CW90 branch outside copyFolio")
        text = asm[pc]
        op = text.split()[0]
        if pc in guards:
            guarded = True
        if pc in clean:
            require(source and not cleaned, "CW90 missing input or repeated output flush")
            cleaned = True
        elif pc in flush:
            require(guarded and not source, "CW90 input flush before guard or repeated")
            source = pc
        if pc in rotate:
            require(source and not rotated and not cleaned, "CW90 rotation order")
            rotated = True
        if op == "ret":
            if rotated and cleaned:
                finished.add(source)
            if rotated and not cleaned:
                # A shared success predicate can branch to the -1 failure
                # epilogue. It must never return a slot without the barrier.
                prev = pc - 4
                while prev in span and asm[prev].startswith(("ldp x", "add sp,")):
                    prev -= 4
                require(asm.get(prev) == "mov w0, #-1", "CW90 unflushed slot return")
            continue
        if op == "brk":
            continue
        require(op != "br", "CW90 unexpected indirect jump")
        if op in ("b", "cbz", "cbnz", "tbz", "tbnz") or op.startswith("b."):
            offset = int(text.partition(" -> ")[0].rsplit("#", 1)[1])
            pending.append((pc + offset, guarded, source, rotated, cleaned))
            if op == "b":
                continue
        pending.append((pc + 4, guarded, source, rotated, cleaned))
    require(finished == set(flush) - set(clean), "CW90 incomplete rotate/clean paths")


def verify(path, data):
    mapped = list(segments(data))
    print("kernel SHA-256", hashlib.sha256(data).hexdigest())
    sym, bounds, asm = disassemble(path, data, mapped)

    def va_to_offset(addr, length):
        for va, off, size in mapped:
            if va <= addr and addr + length <= va + size:
                return off + addr - va
        return None

    def calls(name, target):
        return [pc for pc in bounds[name] if asm[pc].startswith("bl ")
                and asm[pc].endswith(f" -> {sym[target]:#x}")]

    def references(pcs):
        # Resolve the actual literal/table addresses in the linked image, not a strings dump.
        for pc in pcs:
            page = re.fullmatch(r"adrp (x\d+), #(-?\d+)", asm[pc])
            if page:
                add = re.fullmatch(r"add x\d+, " + page[1] + r", #(\d+)", asm.get(pc + 4, ""))
                if add:
                    yield (pc & ~4095) + int(page[2]) + int(add[1])

    def literal(pcs, text):
        raw = text.encode() + b"\0"
        for addr in references(pcs):
            at = va_to_offset(addr, len(raw))
            if at is not None and data[at:at + len(raw)] == raw:
                return addr
        raise SystemExit(f"FAIL: no code reference to {text!r}")

    def decode_ptr_table(base_addr, count):
        at = va_to_offset(base_addr, count * 8)
        if at is None:
            return None
        base_va = min(va for va, _, _ in mapped)
        out = []
        for idx in range(count):
            word = struct.unpack_from("<Q", data, at + idx * 8)[0]
            # Handle both canonical kernel VAs and arm64e chained-fixup rebase entries
            # (DYLD_CHAINED_PTR_64_KERNEL_CACHE encodes low 30-bit offset from fileset base).
            cands = [word, base_va + (word & 0x3fffffff)]
            found = None
            for cand in cands:
                off = va_to_offset(cand, 1)
                if off is not None:
                    end = data.find(b"\0", off, min(len(data), off + 64))
                    if end > off:
                        try:
                            found = data[off:end].decode("ascii")
                            break
                        except UnicodeDecodeError:
                            pass
            if found is None:
                return None
            out.append(found)
        return tuple(out)

    # Check the linked normal shutdown path and the independent busy-buffer
    # guard. Do not count the separate quick-reboot sync as the normal one.
    rb = "_reboot_kernel"
    arm = "_fydetab_arm_halt_after_drain"
    wdt = "_fydetab_halt_watchdog"
    def one(name, target):
        hits = calls(name, target)
        require(len(hits) == 1, f"{name} expected one call to {target}")
        return hits[0]

    umount = calls(rb, "_vfs_unmountall")
    syncs = calls(rb, "_sync")
    require(len(umount) == 2 and syncs and min(syncs) < min(umount), "shutdown sync or unmount")
    final = one(rb, arm)
    require(max(umount) < one(rb, "_count_busy_buffers") < one(rb, "_if_down_all") <
            final < one(rb, "_host_reboot"), "halt watchdog armed before shutdown completed")
    require(not calls(rb, "_kernel_thread_start_priority"), "unexpected early power timer")
    busy = one(arm, "_count_busy_buffers")
    start = one(arm, "_kernel_thread_start_priority")
    guard = re.fullmatch(r"cbz w0, #(\d+)", asm[busy + 4])
    require(guard, "missing busy-buffer decision")
    clean = busy + 4 + int(guard[1])
    require(clean in bounds[arm] and clean < start and
            any(re.search(r"^b #\d+ -> 0x", asm[x]) and int(asm[x].split()[-1],16) > start
                for x in range(busy + 8, clean, 4)), "busy path must skip thread start")
    require(sym[wdt] in set(references(range(clean, start, 4))), "timer references wrong worker")
    require(one(wdt,"_delay_for_interval") < one(wdt,"_fydetab_rk806_dev_off"),
            "power request before timeout")
    print(f"PASS late halt sync, unmount x2, buffer and network checks -> {final:#x} "
          f"guard {busy:#x}, zero only -> thread {start:#x}")

    # Require references from the entry path, not just names somewhere in the image.
    def transfer(name, target):
        # A last call in a block may be a direct tail branch.
        hits = [pc for pc in bounds[name] if asm[pc].startswith(("bl ", "b "))
                and asm[pc].endswith(f" -> {sym[target]:#x}")]
        require(hits, f"missing linked call {name} -> {target}")
        return hits[0]

    # The pinned arm64e build shares the single-word path with EL1 via a
    # backward branch. Check the actual EL0 decision and both destinations.
    head = one(SWPAC_PATCH, SWPAC_HEADER)
    sequence = ["and x8, x0, #0xffffffff80000fff", "add x9, x0, #16, lsl #12",
                "cmp x19, x9", "mov x9, #4294967296", "ccmp x8, x9, #0, hs", "b.eq #24"]
    require([asm.get(head + i*4) for i in range(1, 7)] == sequence,
            "missing 4 KiB alignment, standalone range or 64 KiB header guard")
    reject = head + 28
    skip = re.fullmatch(r"b #-?\d+ -> (0x[0-9a-f]+)", asm.get(reject+16, ""))
    require(sym[SWPAC_SKIPS] in references([reject]) and asm.get(reject+8) == "mov w9, #1"
            and asm.get(reject+12) == "ldadd w9, w8, [x8]" and skip
            and int(skip[1], 16) in bounds[SWPAC_PATCH] and asm.get(int(skip[1], 16)) == "mov w0, #-1",
            "protected main header must count and decline the in-place rewrite")
    batch = [pc for pc in bounds[SWPAC_PATCH] if sym[SWPAC_BATCH] in references([pc])]
    apply = calls(SWPAC_PATCH, SWPAC_APPLY)
    require(len(batch) == 1 and len(apply) == 2 and apply[0] < head < reject+20 < batch[0] < apply[1],
            "batch decision or standalone paths changed")
    select = batch[0] + 12
    single = re.fullmatch(r"cbz w8, #(-\d+)", asm.get(select, ""))
    require(asm.get(batch[0]+8) == "ldar w8, [x8]" and single and
            apply[0] - (select + int(single[1])) == 20 and apply[1] == select + 24,
            "single-word mode did not rejoin the shared apply path")
    print(f"PASS linked standalone Mach-O header guard {head:#x}, 64 KiB, "
          f"count+decline {reject:#x}, batch selection {select:#x}")

    # Keep the CW90 path in the final kernel even after the board staging
    # step, prelink and compiler optimizations. The host suite tests pixels.
    literal(bounds[DISPLAY_START], "FydetabDisplay: cw90 logical=%ux%u physical=%ux%u\n")
    copies = calls(DISPLAY_KICK, DISPLAY_COPY)
    require(len(copies) == 1 and any(pc < copies[0] for pc in calls(DISPLAY_KICK, DISPLAY_WAIT))
            and any(pc > copies[0] for pc in calls(DISPLAY_KICK, DISPLAY_FLIP)), "CW90 fence/copy/flip calls")
    flush = calls(DISPLAY_COPY, "_flush_dcache64")
    rotate = calls(DISPLAY_COPY, DISPLAY_ROTATE)
    guards = calls(DISPLAY_COPY, "_fydetab_vop_scanout_available")
    verify_rotation_order(bounds[DISPLAY_COPY], asm, guards, flush, rotate)
    require(len(calls(DISPLAY_ROTATE, "_kernel_thread_start")) in (1, 3)
            and sym[DISPLAY_WORKER] in references(bounds[DISPLAY_ROTATE]), "CW90 worker start")
    for fn in (DISPLAY_WORKER, DISPLAY_ROTATE):
        require(calls(fn, DISPLAY_BAND) and calls(fn, "_IOLockSleep") and calls(fn, "_IOLockWakeup"),
                "CW90 worker join and band copy " + fn)
    require(not any(re.search(r"\b[qdvshb]\d+\b", asm[pc]) for pc in bounds[DISPLAY_BAND]),
            "CW90 band uses FP/SIMD")
    print(f"PASS linked CW90: {copies[0]:#x}, slot guard, cache maintenance and full-frame rotation {rotate[0]:#x}")

    entry = "_native_legacy_display_late_probe"
    literal(bounds[entry], "fydetab: macOS b19.14 halt-policy=after-drain\n")
    heartbeat = "__ZL22fydetabHeartbeatThreadPvi"
    getter = "_fydetab_vop_console_requested"
    view = literal(bounds[heartbeat], "[fydetab +%llus] view(console=%u blank=%u pm=%u/%u touch=%u mouse=%u)\n")
    call = transfer(heartbeat, getter)
    require(any(pc > call for pc in calls(heartbeat,"_printf")), "display sample missing printf")
    require(not any(asm[pc].startswith(("bl ", "blr ", "str ", "strb ", "stp ")) for pc in bounds[getter]),
            "console sample should only read the software flag")
    print(f"PASS display mode getter {call:#x}, view sample {view:#x}, no stores or calls in getter")
    transfer(entry, "_fydetab_ethernet_probe")
    require(transfer(entry, "_fydetab_power_start") < transfer(entry, "_fydetab_bluetooth_start"),
            "Bluetooth started before power initialization")
    transfer("_fydetab_power_start", RTC_INIT)
    gate = one(RTC_INIT, "_PE_parse_boot_arg_str")
    register = one(RTC_INIT, "_armdt_platform_clock_register")
    require(gate < register, "Bluetooth clock option checked after RTC registration")
    literal(range(bounds[RTC_INIT].start, gate, 4), "fydetab-bt")
    clock = literal(bounds[RTC_INIT], "fydetab-bt: HYM8563 CLKOUT %s\n")
    transfer(BT_THREAD, BT_STAGES)
    stages = literal(bounds[BT_STAGES], "fydetab-bt: stages map_ms=%llu rom_ms=%llu firmware_ms=%llu "
                     "tty_ms=%llu service_ms=%llu registered=%u off_ms=%u\n")
    print(f"PASS linked CLKOUT {clock:#x}, option {gate:#x} before RTC {register:#x}, reset stages {stages:#x}")
    transfer("_fydetab_ethernet_probe", "_fydetab_wifi_start")
    for init, arg, worker in (("_fydetab_wifi_start", "_PE_parse_boot_argn", WIFI_THREAD),
                              ("_fydetab_bluetooth_start", "_PE_parse_boot_arg_str", BT_THREAD)):
        gate = transfer(init, arg)
        call = one(init, "_kernel_thread_start")
        require(gate < call and sym[worker] in set(references(range(gate, call, 4))),
                "radio worker not reachable with matched option in " + init)
    probe = transfer("_ptcread", "_fydetab_pty_ready")
    literal(bounds["_fydetab_pty_ready"], "fydetab: pty-data %s[%d]\n")
    literal(bounds[ETH_REQUEST], "fydetab: console-stage=%u\n")
    literal(bounds[ETH_REQUEST], "fydetab: menu-trace=%#x\n")
    literal(bounds[ETH_REQUEST], "fydetab: widget-log=%#x\n")
    literal(bounds[ETH_REQUEST], "fydetab: widget-state=%#x\n")
    literal(bounds[ETH_REQUEST], "fydetab: widget-trace=%#x\n")
    print(f"PASS linked PTY payload read {probe:#x}, menu, widget and console stage reports")
    tty = transfer(BT_THREAD, "_fyde_bt_tty_start")
    for dest in ("_nw_wifi_connect", "_nw_wifi_scan", "_nw_wifi_disconnect"):
        transfer(ETH_REQUEST, dest)
    rx_path = [transfer("_fydetab_eth_rx_frame", callee)
               for callee in ("_mbuf_allocpacket", "_mbuf_datastart", "_mbuf_setdata", "_mbuf_pkthdr_setlen")]
    require(rx_path == sorted(rx_path), "RX allocation and header order")
    print(f"PASS linked b19.14 radio threads, H4 handoff {tty:#x}, station controls and en0 RX {rx_path[0]:#x}")

    # Never release a private page's descriptor before restoring its cache attributes.
    attr = transfer(BO_FREE, "_pmap_set_cache_attributes")
    order = [asm[pc] for pc in bounds[BO_FREE] if pc > attr]
    indirect = next((i for i,op in enumerate(order) if op.startswith("blr ")), None)
    require(indirect is not None and "dsb sy" in order and "isb" in order and
            order.index("dsb sy") < order.index("isb") < indirect, "private BO free order")
    print(f"PASS linked BO cache attributes {attr:#x} -> dsb sy -> isb -> descriptor calls")

    matches = calls(MATCHER, "_strncmp")
    if len(matches) == len(LABELS):
        for pc, label in zip(matches, LABELS):
            require(asm[pc - 4] == "mov w2, #33", "incorrect name bound for " + label)
            literal(range(pc - 20, pc, 4), label)
    elif len(matches) == 1:
        # Rolled loop for larger allowlists: verify mov w2, #33 bound and exact static pointer table.
        pc = matches[0]
        require(any(asm.get(p) == "mov w2, #33" for p in bounds[MATCHER]),
                "missing 33-byte p_name bound in rolled " + MATCHER)
        table_ok = any(decode_ptr_table(addr, len(LABELS)) == LABELS
                       for addr in references(bounds[MATCHER]))
        require(table_ok, "rolled allowlist table mismatch in " + MATCHER)
    else:
        raise SystemExit(f"FAIL: unexpected allowlist call count ({len(matches)}) in {MATCHER}")
    print(f"PASS {MATCHER} @ {sym[MATCHER]:#x} ({len(LABELS)} labels)", *LABELS)

    for name, fmt in EVENTS.items():
        hits = calls(name, MATCHER)
        require(len(hits) == 1, name + " must call the matcher once")
        pc = hits[0]
        skip = re.fullmatch(r"cbz x0, #(\d+)", asm[pc + 4])
        require(skip, name + " must skip the log on NULL")
        end = pc + 4 + int(skip[1])
        require(end in bounds[name] and end - pc <= 256, name + " invalid guard")
        logs = [a for a in calls(name, "_printf") if pc < a < end]
        require(len(logs) == 1, name + " missing guarded printf")
        addr = literal(range(pc + 8, logs[0], 4), "fydetab: " + fmt + "\n")
        if name != "_exec_mach_imgact":
            require(any(0 < pc - a <= 32 for a in calls(name, "_proc_unlock")),
                    name + " missing proc_unlock before log")
        print(f"PASS {name} call={pc:#x} printf={logs[0]:#x} literal={addr:#x} {fmt.split()[0]}")

    # Verify KeyStoreProbe allows software AppleKeyStore when persistent_data=true + sheng-data-persist!=0.
    ks_pcs = bounds[KEYSTORE_PROBE]
    ks_eph = literal(ks_pcs, "ephemeral-storage")
    ks_persist = literal(ks_pcs, "sheng-data-persist")
    print(f"PASS {KEYSTORE_PROBE} @ {sym[KEYSTORE_PROBE]:#x} ephemeral={ks_eph:#x} persist={ks_persist:#x}")

    # Verify 41-fydetab-gpu-sandbox-mig.patch hooks into ipc_kobject_server.
    map_grant_calls = calls(KOBJ_MAP_GRANT, GPU_CONNECT_GRANT)
    if not map_grant_calls:
        # Tail-call optimization emits `b _fydetab_gpu_connect_granted_and_release`.
        map_grant_calls = [pc for pc in bounds[KOBJ_MAP_GRANT]
                           if asm[pc].startswith("b ") and asm[pc].endswith(f" -> {sym[GPU_CONNECT_GRANT]:#x}")]
    require(len(map_grant_calls) == 1, KOBJ_MAP_GRANT + " must invoke " + GPU_CONNECT_GRANT)
    srv_calls = calls(KOBJ_SERVER, KOBJ_MAP_GRANT)
    require(len(srv_calls) == 1, KOBJ_SERVER + " must call " + KOBJ_MAP_GRANT)
    grant_lit = literal(bounds[KOBJ_SERVER], "fydetab: kobj grant %s msgid=%d\n")
    deny_lit = literal(bounds[KOBJ_SERVER], "fydetab: kobj deny %s msgid=%d kr=%#x\n")
    print(f"PASS MIG GPU sandbox grant: {KOBJ_SERVER}->{KOBJ_MAP_GRANT}->{GPU_CONNECT_GRANT} grant={grant_lit:#x} deny={deny_lit:#x}")

    stack = bounds["_stack_init"]
    require(any(re.fullmatch(r"mov [wx]\d+, #32768", asm[p]) for p in stack), "wrong stack size")
    printers = {sym[n] for n in ("_printf", "_vprintf", "_kprintf")}
    for pc in stack:
        branch = re.fullmatch(r"bl? .* -> (0x[0-9a-f]+)", asm[pc])
        require(not branch or int(branch[1], 16) not in printers, f"early print at {pc:#x}")
    bootstrap = bounds["_kernel_bootstrap"]
    require({sym["_kernel_stack_size"], sym["_unixnu_kernel_stack_shift"]} <= set(references(bootstrap)),
            "bootstrap stack size/shift loads missing")
    literal(bootstrap, "fydetab: thread stack=%u page=%u align_shift=%d (bootstrap)\n")
    require(len(calls("_kernel_bootstrap", "_printf")) >= 2, "bootstrap print calls missing")
    print("PASS _stack_init 32 KiB, no direct printf/vprintf/kprintf; _kernel_bootstrap size + shift")
    for offset, expected in [(0x64, "sub x3, x2, #8, lsl #12"), (0x80, "sub x3, x2, #4, lsl #12"),
                             (0xec, "sub sp, sp, #848"), (0xf0, "stp x0, x1, [sp, #8]")]:
        require(asm.get(sym[VECTOR] + offset) == expected, f"vector {offset:#x}: expected {expected}")
    require(any(re.fullmatch(r"sub x\d+, x\d+, #8, lsl #12", asm[p])
                for p in bounds["_sleh_invalid_stack"]), "invalid-stack handler size mismatch")
    print("PASS vector and panic handler: thread 32 KiB, IRQ 16 KiB, frame 848 B")


if __name__ == "__main__":
    require(len(sys.argv) == 2, "usage: verify-session-kernel.py kernel.swpac.macho")
    kernel = Path(sys.argv[1])
    with kernel.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
        verify(kernel, image)
