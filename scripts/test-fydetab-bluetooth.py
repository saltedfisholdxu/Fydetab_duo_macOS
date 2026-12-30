#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host validation of AP6275P H4 parser, pinned HCD and BSD serial queues."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

FLAGS = ["-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]

# Exercise the actual ring, H4 filter, open/close/read/ioctl and pump code.
# XNU wait queues and uio are replaced with single-threaded assertions, with no
# device or privileged helper involved.
PREFIX = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define MIN(a,b) ((a)<(b)?(a):(b))
#ifndef __unused
#define __unused __attribute__((unused))
#endif
#define LCK_GRP_DECLARE(group,name) int group
#define LCK_MTX_DECLARE(lock,grp) int lock
#define PZERO 22
#define PCATCH 0x100
#define IO_NDELAY 0x04
#define FREAD 0x01
#define FWRITE 0x02
typedef int dev_t;
typedef int64_t user_ssize_t;
typedef char *caddr_t;
typedef unsigned long u_long;
struct proc { int dummy; };
struct timespec { long tv_sec, tv_nsec; };
struct selinfo { int notified; };
struct uio { uint8_t *buf; size_t len, pos; bool is_write; };
static user_ssize_t uio_resid(struct uio *u) { return (user_ssize_t)(u->len - u->pos); }
static int uiomove(const char *cp, int n, struct uio *u) {
    assert(n >= 0 && u->pos + (size_t)n <= u->len);
    if (u->is_write)
        memcpy((char *)cp, u->buf + u->pos, (size_t)n);
    else
        memcpy(u->buf + u->pos, cp, (size_t)n);
    u->pos += (size_t)n;
    return 0;
}
static unsigned wakes;
static void wakeup(uint32_t *p) { assert(p); ++wakes; }
static void selwakeup(struct selinfo *p) { ++p->notified; }
static void selrecord(struct proc *p, struct selinfo *si, void *wql) { (void)p; (void)si; (void)wql; }
static void lck_mtx_lock(int *p) { assert(!*p); *p=1; }
static void lck_mtx_unlock(int *p) { assert(*p); *p=0; }

/* Programmable single-threaded msleep mock to verify blocking read semantics. */
static int (*msleep_hook)(void *chan, int *mtx, int pri, const char *wmesg, struct timespec *ts);
static int msleep(void *chan, int *mtx, int pri, const char *wmesg, struct timespec *ts) {
    assert(mtx && *mtx == 1);
    assert(msleep_hook != NULL);
    return msleep_hook(chan, mtx, pri, wmesg, ts);
}
"""

CASES = r"""
struct line { int tx_mode, rx_mode; unsigned written, read; };
static int send_byte(void *ptr,uint8_t byte) {
    struct line *line=ptr;
    assert(bt_tty_lock);
    if(line->tx_mode>0) assert(byte==(uint8_t)(line->written++));
    return line->tx_mode;
}
static int recv_byte(void *ptr,uint8_t *byte) {
    struct line *line=ptr;
    assert(bt_tty_lock);
    if(line->rx_mode>0) *byte=(uint8_t)(line->read++);
    return line->rx_mode;
}
static int pump(struct line *line) {
    int result=fyde_bt_tty_pump(line,send_byte,recv_byte);
    assert(!bt_tty_lock);
    return result;
}

struct vec_line {
    const uint8_t *rx_data;
    size_t rx_len, rx_pos;
    size_t rx_budget; /* 0 = unlimited */
    uint8_t tx_out[256];
    size_t tx_len;
};
static int vec_send(void *ptr, uint8_t byte) {
    struct vec_line *v = ptr;
    assert(bt_tty_lock);
    if (v->tx_len < sizeof(v->tx_out)) v->tx_out[v->tx_len++] = byte;
    return 1;
}
static int vec_recv(void *ptr, uint8_t *byte) {
    struct vec_line *v = ptr;
    assert(bt_tty_lock);
    if (v->rx_pos >= v->rx_len) return 0;
    if (v->rx_budget) {
        if (v->rx_budget == 1) return 0;
        --v->rx_budget;
    }
    *byte = v->rx_data[v->rx_pos++];
    return 1;
}
static void reset_tty(void) {
    memset(&bt_tty, 0, sizeof(bt_tty));
    bt_tty.major = -1;
    bt_tty.speed = 115200;
    bt_tty.online = true;
    wakes = 0;
    msleep_hook = NULL;
}
static void feed_and_read(const uint8_t *in, size_t n, size_t chunk, uint8_t *out) {
    struct vec_line v = { .rx_data = in, .rx_len = n, .rx_pos = 0, .rx_budget = 0, .tx_len = 0 };
    size_t got = 0;
    while (v.rx_pos < n) {
        v.rx_budget = chunk ? (chunk + 1) : 0;
        assert(fyde_bt_tty_pump(&v, vec_send, vec_recv) == 1);
        assert(!bt_tty_lock);
        if (bt_tty.rx_len) {
            struct uio u = { .buf = out + got, .len = n - got, .pos = 0 };
            assert(bt_tty_read(0, &u, IO_NDELAY) == 0);
            got += u.pos;
        }
    }
    while (bt_tty.rx_len) {
        struct uio u = { .buf = out + got, .len = n - got, .pos = 0 };
        assert(bt_tty_read(0, &u, IO_NDELAY) == 0);
        got += u.pos;
    }
    assert(got == n);
}

static void test_ring_wrap(void) {
    reset_tty();
    bt_tty.online = false;
    assert(sizeof(struct bt_termios64)==72);
    bt_tty_termios_default();
    assert(bt_tty.termios.ispeed==115200 && bt_tty.termios.ospeed==115200);
    assert(bt_tty_grp==0);
    struct line line={1,1,0,0};
    assert(pump(&line)==0 && line.read==0);
    bt_tty.online=true;
    /* Closed pump drains up to 64 stale HW FIFO bytes and returns 0. */
    assert(pump(&line)==0 && line.read==64);
    line.read=0;
    bt_tty.open=true;
    bt_tty.rx_gen=bt_tty.generation;
    bt_tty.rsel_used=bt_tty.wsel_used=true;
    bt_tty.rx_head=BT_TTY_FIFO-21;
    bt_tty.tx_head=BT_TTY_FIFO-13;
    uint8_t buffer[BT_TTY_FIFO];
    for(unsigned i=0;i<sizeof(buffer);++i) buffer[i]=(uint8_t)i;
    bt_tty_fifo_put(bt_tty.tx,bt_tty.tx_head,&bt_tty.tx_len,buffer,sizeof(buffer));
    line.tx_mode=0;
    assert(pump(&line)==2 && bt_tty.tx_len==BT_TTY_FIFO && bt_tty.rx_len==64);
    assert(line.written==0 && bt_tty.rsel.notified==1 && !bt_tty.wsel.notified);
    line.tx_mode=-1;
    assert(pump(&line)==-1 && bt_tty.tx_len==BT_TTY_FIFO && bt_tty.rx_len==128);
    line.tx_mode=1;
    line.rx_mode=-1;
    assert(pump(&line)==-1 && !line.written);
    line.rx_mode=1;
    for(unsigned i=0;i<BT_TTY_FIFO/64;++i) assert(pump(&line)==1);
    assert(line.read==BT_TTY_FIFO && line.written==BT_TTY_FIFO && !bt_tty.tx_len);
    assert(bt_tty.rx_len==BT_TTY_FIFO && bt_tty.wsel.notified==1);
    assert(bt_tty.tx_total==BT_TTY_FIFO && bt_tty.rx_total==BT_TTY_FIFO);
    assert(pump(&line)==1 && line.read==BT_TTY_FIFO);
    assert(wakes==BT_TTY_FIFO/32);
    memset(buffer,0,sizeof(buffer));
    bt_tty_fifo_get(bt_tty.rx,&bt_tty.rx_head,&bt_tty.rx_len,buffer,sizeof(buffer));
    for(unsigned i=0;i<sizeof(buffer);++i) assert(buffer[i]==(uint8_t)i);
    assert(!bt_tty.rx_len && bt_tty.rx_head==BT_TTY_FIFO-21);
    bt_tty.online=false;
    assert(pump(&line)==0 && line.read==BT_TTY_FIFO);
    puts("PASS: cu.BLTH 16 KiB ring wrap, full backpressure, 64-byte budget, error and offline paths");
}

static void test_fc79_rewrite_and_passthrough(void) {
    /* 1. Unknown chip_id (e.g. 0xce) rewritten to 0x7e in full frame AND 1-byte chunks. */
    const uint8_t reset_cc[] = {0x04, 0x0e, 0x04, 0x01, 0x03, 0x0c, 0x00};
    const uint8_t fc79_unk[] = {0x04, 0x0e, 0x0a, 0x01, 0x79, 0xfc, 0x00, 0xce, 0x01, 0x23, 0x45, 0x67, 0x89};
    const uint8_t bdaddr_cc[] = {0x04, 0x0e, 0x0a, 0x01, 0x09, 0x10, 0x00, 0xde, 0xad, 0xbe, 0xef, 0xca, 0xfe};
    uint8_t stream[sizeof(reset_cc) + sizeof(fc79_unk) + sizeof(bdaddr_cc)];
    memcpy(stream, reset_cc, sizeof(reset_cc));
    memcpy(stream + sizeof(reset_cc), fc79_unk, sizeof(fc79_unk));
    memcpy(stream + sizeof(reset_cc) + sizeof(fc79_unk), bdaddr_cc, sizeof(bdaddr_cc));

    for (size_t chunk = 0; chunk <= 5; ++chunk) {
        reset_tty();
        assert(bt_tty_open(0, 0, 0, NULL) == 0);
        uint8_t out[sizeof(stream)] = {0};
        feed_and_read(stream, sizeof(stream), chunk, out);
        uint8_t expected[sizeof(stream)];
        memcpy(expected, stream, sizeof(stream));
        expected[sizeof(reset_cc) + 7] = 0x7e; /* ONLY Byte 7 of 0xfc79 changed */
        assert(memcmp(out, expected, sizeof(stream)) == 0);
        assert(bt_tty_close(0, 0, 0, NULL) == 0);
    }

    /* 2. All 16 Apple-whitelisted Broadcom chip_ids pass through untouched. */
    const uint8_t known[] = {
        0x3f, 0x49, 0x50, 0x5c, 0x66, 0x7b, 0x7e, 0x85,
        0x92, 0x96, 0x98, 0xa7, 0xa9, 0xab, 0xaf, 0xb8
    };
    for (size_t i = 0; i < sizeof(known); ++i) {
        reset_tty();
        assert(bt_tty_open(0, 0, 0, NULL) == 0);
        uint8_t pkt[sizeof(fc79_unk)];
        memcpy(pkt, fc79_unk, sizeof(pkt));
        pkt[7] = known[i];
        uint8_t out[sizeof(pkt)] = {0};
        feed_and_read(pkt, sizeof(pkt), 1, out);
        assert(memcmp(out, pkt, sizeof(pkt)) == 0);
        assert(bt_tty_close(0, 0, 0, NULL) == 0);
    }

    /* 3. status != 0, wrong plen, zero credit, and ACL/SCO/ISO payloads containing
     *    an embedded 0xfc79 byte sequence MUST pass through 100% untouched. */
    const uint8_t fc79_err[] = {0x04, 0x0e, 0x0a, 0x01, 0x79, 0xfc, 0x01, 0xce, 0x01, 0x23, 0x45, 0x67, 0x89};
    const uint8_t fc79_short[] = {0x04, 0x0e, 0x09, 0x01, 0x79, 0xfc, 0x00, 0xce, 0x01, 0x23, 0x45, 0x67};
    const uint8_t fc79_nocred[] = {0x04, 0x0e, 0x0a, 0x00, 0x79, 0xfc, 0x00, 0xce, 0x01, 0x23, 0x45, 0x67, 0x89};
    uint8_t acl_pkt[5 + sizeof(fc79_unk)] = {0x02, 0x0b, 0x20, (uint8_t)sizeof(fc79_unk), 0x00};
    memcpy(acl_pkt + 5, fc79_unk, sizeof(fc79_unk));
    uint8_t sco_pkt[4 + sizeof(fc79_unk)] = {0x03, 0x01, 0x00, (uint8_t)sizeof(fc79_unk)};
    memcpy(sco_pkt + 4, fc79_unk, sizeof(fc79_unk));
    uint8_t iso_pkt[5 + sizeof(fc79_unk)] = {0x05, 0x02, 0x00, (uint8_t)sizeof(fc79_unk), 0x00};
    memcpy(iso_pkt + 5, fc79_unk, sizeof(fc79_unk));

    const struct { const uint8_t *p; size_t n; } untouched[] = {
        {fc79_err, sizeof(fc79_err)},
        {fc79_short, sizeof(fc79_short)},
        {fc79_nocred, sizeof(fc79_nocred)},
        {acl_pkt, sizeof(acl_pkt)},
        {sco_pkt, sizeof(sco_pkt)},
        {iso_pkt, sizeof(iso_pkt)},
    };
    for (size_t i = 0; i < sizeof(untouched) / sizeof(untouched[0]); ++i) {
        reset_tty();
        assert(bt_tty_open(0, 0, 0, NULL) == 0);
        uint8_t out[64] = {0};
        feed_and_read(untouched[i].p, untouched[i].n, 1, out);
        assert(memcmp(out, untouched[i].p, untouched[i].n) == 0);
        /* Verify H4 state machine resynced cleanly to BT_H4_IND by following with a real 0xfc79. */
        uint8_t after[sizeof(fc79_unk)] = {0};
        feed_and_read(fc79_unk, sizeof(fc79_unk), 1, after);
        assert(after[7] == 0x7e);
        assert(bt_tty_close(0, 0, 0, NULL) == 0);
    }
    puts("PASS: 0xfc79 Byte-7 rewrite (full + 1-byte split), 16 Apple IDs, status!=0, ACL/SCO/ISO passthrough");
}

static void test_close_and_reopen_hw_fifo_drain(void) {
    const uint8_t stale_0c24[] = {0x04, 0x0e, 0x04, 0x01, 0x24, 0x0c, 0x00};
    const uint8_t fresh_0c03[] = {0x04, 0x0e, 0x04, 0x01, 0x03, 0x0c, 0x00};

    /* Case A: closed pump tick drains stranded 7-byte 0x0c24 reply before Open #2. */
    reset_tty();
    assert(bt_tty_open(0, 0, 0, NULL) == 0);
    assert(bt_tty_close(0, 0, 0, NULL) == 0);
    struct vec_line stale = { .rx_data = stale_0c24, .rx_len = sizeof(stale_0c24) };
    assert(fyde_bt_tty_pump(&stale, vec_send, vec_recv) == 0);
    assert(stale.rx_pos == sizeof(stale_0c24) && bt_tty.rx_len == 0);
    assert(bt_tty_open(0, 0, 0, NULL) == 0);
    uint8_t out[sizeof(fresh_0c03)] = {0};
    feed_and_read(fresh_0c03, sizeof(fresh_0c03), 0, out);
    assert(memcmp(out, fresh_0c03, sizeof(fresh_0c03)) == 0);
    assert(bt_tty_close(0, 0, 0, NULL) == 0);

    /* Case B: 0 ms fast close->reopen (NO closed pump tick in between!) MUST STILL
     * drain stranded 7-byte 0x0c24 reply on Open #2's first pump via flush_hw_rx. */
    reset_tty();
    assert(bt_tty_open(0, 0, 0, NULL) == 0);
    assert(bt_tty_close(0, 0, 0, NULL) == 0);
    assert(bt_tty_open(0, 0, 0, NULL) == 0);
    struct vec_line fast_stale = { .rx_data = stale_0c24, .rx_len = sizeof(stale_0c24) };
    assert(fyde_bt_tty_pump(&fast_stale, vec_send, vec_recv) == 1);
    assert(fast_stale.rx_pos == sizeof(stale_0c24) && bt_tty.rx_len == 0);
    memset(out, 0, sizeof(out));
    feed_and_read(fresh_0c03, sizeof(fresh_0c03), 0, out);
    assert(memcmp(out, fresh_0c03, sizeof(fresh_0c03)) == 0);

    /* Case C: BT_TIOCFLUSH (FREAD) resets H4 parser mid-frame and flushes HW FIFO. */
    const uint8_t half_event[] = {0x04, 0x0e, 0x0a, 0x01};
    struct vec_line partial = { .rx_data = half_event, .rx_len = sizeof(half_event) };
    assert(fyde_bt_tty_pump(&partial, vec_send, vec_recv) == 1);
    assert(bt_tty.h4.state == BT_H4_EV_PAY);
    int what = FREAD;
    assert(bt_tty_ioctl(0, BT_TIOCFLUSH, (caddr_t)&what, 0, NULL) == 0);
    assert(bt_tty.rx_len == 0 && bt_tty.h4.state == BT_H4_IND && bt_tty.flush_hw_rx);
    struct vec_line leftover = { .rx_data = stale_0c24, .rx_len = sizeof(stale_0c24) };
    assert(fyde_bt_tty_pump(&leftover, vec_send, vec_recv) == 1);
    assert(leftover.rx_pos == sizeof(stale_0c24) && bt_tty.rx_len == 0);
    assert(bt_tty_close(0, 0, 0, NULL) == 0);
    puts("PASS: UART9 HW RX FIFO drain on closed tick, 0ms fast reopen, and TIOCFLUSH");
}

static int sleep_scenario;
static int sleep_calls;
static int mock_msleep_read(void *chan, int *mtx, int pri, const char *wmesg, struct timespec *ts) {
    assert(chan == &bt_tty.rx_len && mtx == &bt_tty_lock);
    assert(pri == (PZERO | PCATCH) && strcmp(wmesg, "btread") == 0);
    /* Blocking read MUST pass NULL timeout (never 1s EAGAIN timeout). */
    assert(ts == NULL);
    ++sleep_calls;
    if (sleep_scenario == 1) {
        /* First wakeup is spurious (rx_len still 0); second wakeup delivers 4 bytes. */
        if (sleep_calls == 1) return 0;
        const uint8_t data[4] = {0x04, 0x0e, 0x01, 0x00};
        bt_tty_fifo_put(bt_tty.rx, bt_tty.rx_head, &bt_tty.rx_len, data, sizeof(data));
        return 0;
    }
    if (sleep_scenario == 2) {
        /* Close wakes sleeping reader immediately -> ENXIO. */
        bt_tty.open = false;
        ++bt_tty.generation;
        return 0;
    }
    if (sleep_scenario == 3) {
        /* Signal interrupts blocking read -> EINTR. */
        return EINTR;
    }
    assert(0);
    return EIO;
}

static void test_read_blocking_semantics(void) {
    reset_tty();
    assert(bt_tty_open(0, 0, 0, NULL) == 0);

    /* 1. Non-blocking read on empty FIFO returns EAGAIN immediately without sleeping. */
    uint8_t buf[16] = {0};
    struct uio u = { .buf = buf, .len = sizeof(buf), .pos = 0 };
    assert(bt_tty_read(0, &u, IO_NDELAY) == EAGAIN && u.pos == 0);

    /* 2. Blocking read passes NULL timeout, ignores spurious wakeup (no EAGAIN!),
     *    and returns data once pumped. */
    msleep_hook = mock_msleep_read;
    sleep_scenario = 1;
    sleep_calls = 0;
    u = (struct uio){ .buf = buf, .len = sizeof(buf), .pos = 0 };
    assert(bt_tty_read(0, &u, 0) == 0 && sleep_calls == 2 && u.pos == 4);
    assert(buf[0] == 0x04 && buf[1] == 0x0e && buf[2] == 0x01 && buf[3] == 0x00);

    /* 3. Blocking read wakes immediately with ENXIO on close. */
    sleep_scenario = 2;
    sleep_calls = 0;
    u = (struct uio){ .buf = buf, .len = sizeof(buf), .pos = 0 };
    assert(bt_tty_read(0, &u, 0) == ENXIO && sleep_calls == 1 && u.pos == 0);

    /* 4. Blocking read returns EINTR on signal. */
    assert(bt_tty_open(0, 0, 0, NULL) == 0);
    sleep_scenario = 3;
    sleep_calls = 0;
    u = (struct uio){ .buf = buf, .len = sizeof(buf), .pos = 0 };
    assert(bt_tty_read(0, &u, 0) == EINTR && sleep_calls == 1 && u.pos == 0);

    /* 5. Exercise bt_tty_write() + bt_tty_select(FREAD/FWRITE) end-to-end. */
    uint8_t cmd[4] = {0x01, 0x03, 0x0c, 0x00};
    struct uio wu = { .buf = cmd, .len = sizeof(cmd), .pos = 0, .is_write = true };
    assert(bt_tty_select(0, FREAD, NULL, NULL) == 0 && bt_tty.rsel_used);
    assert(bt_tty_select(0, FWRITE, NULL, NULL) == 1);
    assert(bt_tty_write(0, &wu, 0) == 0 && wu.pos == sizeof(cmd) && bt_tty.tx_len == sizeof(cmd));
    struct vec_line v = {0};
    assert(fyde_bt_tty_pump(&v, vec_send, vec_recv) == 1);
    assert(v.tx_len == sizeof(cmd) && memcmp(v.tx_out, cmd, sizeof(cmd)) == 0);
    assert(bt_tty_close(0, 0, 0, NULL) == 0);
    puts("PASS: non-blocking EAGAIN, blocking NULL-timeout idle survival, close->ENXIO, signal->EINTR, write/select");
}

int main(void) {
    test_ring_wrap();
    test_fc79_rewrite_and_passthrough();
    test_close_and_reopen_hw_fifo_drain();
    test_read_blocking_semantics();
    return 0;
}
"""


def check_clock(source: Path) -> None:
    # The C++ tests drive the register protocol. Also guard the connection
    # to the actual early RTC owner, before the SC8886 shares I2C6.
    power = (source.parent / "FydetabPower/FydetabPower.cpp").read_text()
    init = power[power.index("void fydetab_rtc_early_init(void) {"):power.index("void fydetab_power_start(void) {")]
    order = ["if (!enabled) return;", "initHardwareClocksAndMux(false, false, true);",
             'PE_parse_boot_arg_str("fydetab-bt", btMode, sizeof(btMode))',
             "fydetab_power::prepareBtClkout(btMode, gI2c6, kAddrRtc)",
             "fydetab-bt: HYM8563 CLKOUT %s", "armdt_platform_clock_register(hym8563Read, hym8563Write)"]
    locations = [init.index(token) for token in order]
    assert locations == sorted(locations) and power.count("prepareBtClkout(") == 1
    assert "hym8563Write(" not in init and "writeReg(" not in init
    bt_cpp = (source / "FydetabBluetooth.cpp").read_text()
    assert "uint32_t encoding = 3, speed = 115200;" in bt_cpp, "stock 26C5035r BlueTool/bluetoothd requires transport-encoding == 3"
    assert '"mac-address-bluetooth0"' in bt_cpp, "must advertise /chosen/mac-address-bluetooth0"
    print("PASS: shared I2C6 CLKOUT preparation gated by power and Bluetooth before RTC registration; encoding=3 + /chosen/mac-address-bluetooth0 verified")


def check_tty(source: Path, work: Path) -> None:
    text = (source / "FydetabBluetoothTty.c").read_text()
    body = text[text.index("#define BT_TTY_FIFO"):text.index("static const struct cdevsw bt_tty_cdevsw")]
    test = work / "tty.c"
    test.write_text(PREFIX + body + CASES)
    out = work / "tty"
    subprocess.run([os.getenv("CC", "clang"), "-std=c11", *FLAGS, test, "-o", out], check=True)
    res = subprocess.run([out], check=True, capture_output=True, text=True)
    print(res.stdout, end="")
    assert "fydetab-bt: h4 0xfc79 chip_id 0xce -> 0x7e" in res.stdout, "missing 0xfc79 rewrite log"
    assert "ev=0x0e len=10 op=0x1009 st=0x00" in res.stdout, "missing frame-level 0x1009 RX log"
    # Privacy guardrail: BD_ADDR payload bytes (deadbeefcafe) must NEVER appear in logs.
    lower = res.stdout.lower()
    for secret in ("dead", "beef", "cafe", "de:ad", "fe:ca"):
        assert secret not in lower, f"privacy violation: BD_ADDR byte token {secret!r} leaked in TTY logs"
    print("PASS: TTY frame-level logs and zero BD_ADDR privacy guardrail verified")


def check_hcd(source: Path, script: Path, hcd: Path, work: Path) -> None:
    tools = runpy.run_path(str(script))
    data = hcd.read_bytes()
    tools["stage"](hcd, work / "FydetabBcm4362.h")
    for i in (0, 1, 2, 8, 999, 55000, len(data) - 7, len(data) - 3, len(data) - 1):
        modified = bytearray(data)
        modified[i] ^= 1
        for bad in (modified, modified[:i]):
            try:
                tools["validate"](bad)
            except ValueError:
                continue
            raise AssertionError(f"accepted corrupt or truncated HCD at {i}")
    print("PASS: rejected all 18 modified and truncated HCD vectors")
    out = work / "rom"
    subprocess.run([os.getenv("CXX", "clang++"), "-std=c++17", *FLAGS, "-DFYDETAB_TEST_HCD",
                    "-I", work, source / "tests/test-bluetooth-host.cpp", "-o", out], check=True)
    subprocess.run([out], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hcd", type=Path, help="also validate a local BCM4362A2.hcd")
    args = parser.parse_args()
    scripts = Path(__file__).resolve().parent
    source = scripts.parent / "package/FydetabBluetooth"
    with tempfile.TemporaryDirectory(prefix="fydetab-bluetooth-") as tmp:
        check_clock(source)
        check_tty(source, Path(tmp))
        if args.hcd:
            check_hcd(source, scripts / "stage-fydetab-bluetooth.py", args.hcd, Path(tmp))
