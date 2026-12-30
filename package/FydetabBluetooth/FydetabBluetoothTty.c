/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Copyright (c) 2026, UniXNU contributors. All rights reserved.
 * Adapted from QcaBluetooth a47409377c4f via PipaBluetoothTty.c. See LICENSE.
 * Expose the BSD H4 interface only after hardware and firmware validation.
 * Normalizes unrecognized Broadcom 0xfc79 chipset IDs to 0x7e (BCM_20703A2)
 * for stock macOS bluetoothd without patching Apple binaries or logging BD_ADDR.
 */
#include "FydetabBluetoothTty.h"
#include <kern/locks.h>
#include <kern/thread.h>
#include <miscfs/devfs/devfs.h>
#include <sys/conf.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/param.h>
#include <sys/proc.h>
#include <sys/select.h>
#include <sys/sysctl.h>
#include <sys/systm.h>
#include <sys/uio.h>
#include <sys/vnode.h>
#define BT_TTY_FIFO 16384u
#define BT_TTY_HW_RX_FIFO_MAX 64u
#define BT_TTY_H4_LOG_LIMIT 16u
#define BT_TTY_BCM_FALLBACK_CHIP_ID 0x7eu /* BCM_20703A2 (g_macOSChipsetID = 8) */
#define BT_TTY_NAME "cu.BLTH"
/* The ioctls of a 64-bit client (sys/ttycom.h, sys/filio.h, IOKit/serial/ioss.h). */
#define BT_TIOCGETA 0x40487413u
#define BT_TIOCSETA 0x80487414u
#define BT_TIOCSETAW 0x80487415u
#define BT_TIOCSETAF 0x80487416u
#define BT_TIOCEXCL 0x2000740du
#define BT_TIOCNXCL 0x2000740eu
#define BT_TIOCFLUSH 0x80047410u
#define BT_TIOCDRAIN 0x2000745eu
#define BT_TIOCOUTQ 0x40047473u
#define BT_TIOCMGET 0x4004746au
#define BT_TIOCMSET 0x8004746du
#define BT_TIOCMBIS 0x8004746cu
#define BT_TIOCMBIC 0x8004746bu
#define BT_TIOCSDTR 0x20007479u
#define BT_TIOCCDTR 0x20007478u
#define BT_FIONREAD 0x4004667fu
#define BT_FIONBIO 0x8004667eu
#define BT_FIOASYNC 0x8004667du
#define BT_IOSSIOSPEED 0x80085402u
struct bt_termios64 {
  uint64_t iflag, oflag, cflag, lflag;
  uint8_t cc[20];
  uint32_t pad;
  uint64_t ispeed, ospeed;
};
enum bt_h4_state {
  BT_H4_IND = 0,
  BT_H4_HDR = 1,
  BT_H4_SKIP = 2,
  BT_H4_EV_CODE = 3,
  BT_H4_EV_LEN = 4,
  BT_H4_EV_PAY = 5,
};
struct bt_h4_rx {
  uint8_t state, type, ev, plen, pos, need;
  uint8_t hdr[4];
  uint8_t cc[4];
  uint32_t rem;
};
struct bt_h4_log {
  unsigned seq;
  uint16_t op;
  uint8_t ev, len, st;
  bool has_cc;
};
static LCK_GRP_DECLARE(bt_tty_grp, "fydetab.bt.tty");
static LCK_MTX_DECLARE(bt_tty_lock, &bt_tty_grp);
static struct {
  int major;
  void *node;
  bool open;
  bool flush_hw_rx;
  bool rsel_used, wsel_used;
  struct selinfo rsel, wsel;
  struct bt_termios64 termios;
  uint32_t speed;
  uint32_t rx_head, rx_len, tx_head, tx_len;
  uint8_t rx[BT_TTY_FIFO], tx[BT_TTY_FIFO];
  uint64_t tx_total, rx_total;
  unsigned generation, rx_gen, opens, tx_logged, rx_logged, traffic_stage;
  struct bt_h4_rx h4;
  bool online;
} bt_tty = {.major = -1, .speed = 115200};

static void bt_tty_h4_reset(void) {
  memset(&bt_tty.h4, 0, sizeof(bt_tty.h4));
}

/* Broadcom chip_id values recognized by stock macOS 27.3 bluetoothd
 * initVSCmdReadVerboseConfigVersionInfoCB (0xfc79 Byte 7). Any other ID
 * leaves g_macOSChipsetID at sentinel 1, which LEHardwareModel::setChipset
 * rejects and immediately turns Bluetooth back off. */
static bool bt_h4_known_apple_chip(uint8_t chip_id) {
  switch (chip_id) {
  case 0x3f: /* BCM_20702A3 */
  case 0x49: /* BCM_20702B0 */
  case 0x50: /* BCM_4350A0 */
  case 0x5c: /* BCM_4350 */
  case 0x66: /* BCM_20703A1 */
  case 0x7b: /* BCM_4364B0 */
  case 0x7e: /* BCM_20703A2 */
  case 0x85: /* BCM_4355 */
  case 0x92: /* BCM_4377 */
  case 0x96: /* BCM_4364B3 */
  case 0x98: /* BCM_4378 */
  case 0xa7: /* BCM_4387 */
  case 0xa9: /* BCM_4378B3 */
  case 0xab: /* BCM_4388 */
  case 0xaf: /* BCM_4388 */
  case 0xb8: /* BCM_4388C2 */
    return true;
  default:
    return false;
  }
}

static void bt_h4_record_event(struct bt_h4_log *logs, unsigned *log_n, uint8_t ev, uint8_t len,
                               bool has_cc, uint16_t op, uint8_t st) {
  if (bt_tty.rx_logged >= BT_TTY_H4_LOG_LIMIT || *log_n >= BT_TTY_H4_LOG_LIMIT)
    return;
  struct bt_h4_log *entry = &logs[(*log_n)++];
  entry->seq = ++bt_tty.rx_logged;
  entry->ev = ev;
  entry->len = len;
  entry->has_cc = has_cc;
  entry->op = op;
  entry->st = st;
}

/* Stateful zero-delay H4 RX byte walker (called under bt_tty_lock).
 * Tracks HCI Event (0x04), ACL (0x02), SCO (0x03) and ISO (0x05) packet
 * boundaries so payloads of ACL/SCO/ISO or unrelated events are never
 * touched, while fragmented 0xfc79 Command Complete packets normalize
 * unrecognized Byte 7 chip_id in-place to 0x7e. Never logs payload bytes
 * beyond Command Complete status (0x1009 BD_ADDR is never printed). */
static uint8_t bt_h4_rx_byte(uint8_t byte, struct bt_h4_log *logs, unsigned *log_n,
                             bool *chip_mapped, uint8_t *chip_orig) {
  struct bt_h4_rx *h4 = &bt_tty.h4;
  switch (h4->state) {
  case BT_H4_IND:
    if (byte == 0x04) {
      h4->state = BT_H4_EV_CODE;
      h4->type = byte;
      h4->ev = 0;
      h4->plen = 0;
      h4->pos = 0;
    } else if (byte == 0x02 || byte == 0x03 || byte == 0x05) {
      h4->state = BT_H4_HDR;
      h4->type = byte;
      h4->pos = 0;
      h4->need = (byte == 0x03) ? 3 : 4;
    }
    break;
  case BT_H4_HDR:
    h4->hdr[h4->pos++] = byte;
    if (h4->pos >= h4->need) {
      if (h4->type == 0x02)
        h4->rem = (uint32_t)h4->hdr[2] | ((uint32_t)h4->hdr[3] << 8);
      else if (h4->type == 0x03)
        h4->rem = h4->hdr[2];
      else
        h4->rem = (uint32_t)h4->hdr[2] | (((uint32_t)h4->hdr[3] & 0x3fu) << 8);
      h4->state = h4->rem ? BT_H4_SKIP : BT_H4_IND;
    }
    break;
  case BT_H4_SKIP:
    if (--h4->rem == 0)
      h4->state = BT_H4_IND;
    break;
  case BT_H4_EV_CODE:
    h4->ev = byte;
    h4->state = BT_H4_EV_LEN;
    break;
  case BT_H4_EV_LEN:
    h4->plen = byte;
    h4->rem = byte;
    h4->pos = 0;
    if (h4->ev != 0x0e || h4->plen < 4)
      bt_h4_record_event(logs, log_n, h4->ev, h4->plen, false, 0, 0);
    h4->state = h4->rem ? BT_H4_EV_PAY : BT_H4_IND;
    break;
  case BT_H4_EV_PAY:
    if (h4->pos < 4)
      h4->cc[h4->pos] = byte;
    if (h4->ev == 0x0e && h4->pos == 3) {
      const uint16_t op = (uint16_t)h4->cc[1] | ((uint16_t)h4->cc[2] << 8);
      bt_h4_record_event(logs, log_n, 0x0e, h4->plen, true, op, h4->cc[3]);
    } else if (h4->ev == 0x0e && h4->plen == 0x0a && h4->pos == 4 && h4->cc[0] != 0 &&
               h4->cc[1] == 0x79 && h4->cc[2] == 0xfc && h4->cc[3] == 0x00 &&
               !bt_h4_known_apple_chip(byte)) {
      *chip_mapped = true;
      *chip_orig = byte;
      byte = BT_TTY_BCM_FALLBACK_CHIP_ID;
    }
    ++h4->pos;
    if (--h4->rem == 0)
      h4->state = BT_H4_IND;
    break;
  default:
    bt_tty_h4_reset();
    break;
  }
  return byte;
}

static void bt_tty_termios_default(void) {
  memset(&bt_tty.termios, 0, sizeof(bt_tty.termios));
  /* The hardware line: 8N1, CREAD, RTS/CTS. */
  bt_tty.termios.cflag = 0x300 | 0x800 | 0x8000 | 0x10000 | 0x20000;
  bt_tty.termios.ispeed = bt_tty.termios.ospeed = bt_tty.speed;
}
static void bt_tty_fifo_put(uint8_t *fifo, uint32_t head, uint32_t *len, const uint8_t *data,
                            uint32_t n) {
  uint32_t at = (head + *len) % BT_TTY_FIFO, first = MIN(n, BT_TTY_FIFO - at);
  memcpy(fifo + at, data, first);
  memcpy(fifo, data + first, n - first);
  *len += n;
}
static void bt_tty_fifo_get(const uint8_t *fifo, uint32_t *head, uint32_t *len, uint8_t *data,
                            uint32_t n) {
  uint32_t first = MIN(n, BT_TTY_FIFO - *head);
  memcpy(data, fifo + *head, first);
  memcpy(data + first, fifo, n - first);
  *head = (*head + n) % BT_TTY_FIFO;
  *len -= n;
}
/* Called with the lock held: readers, then select and kqueue. */
static void bt_tty_wake_readers(void) {
  wakeup(&bt_tty.rx_len);
  if (bt_tty.rsel_used) {
    bt_tty.rsel_used = false;
    selwakeup(&bt_tty.rsel);
  }
}
static void bt_tty_wake_writers(void) {
  wakeup(&bt_tty.tx_len);
  if (bt_tty.wsel_used) {
    bt_tty.wsel_used = false;
    selwakeup(&bt_tty.wsel);
  }
}

// A bounded batch with one lock acquisition. Pop a TX byte only after
// the UART accepts it. Leave incoming data in the hardware FIFO when
// userspace falls behind so the controller sees RTS backpressure.
// While closed (or after close/TIOCFLUSH), drain stale UART9 HW RX bytes
// and reset the H4 walker so in-flight replies cannot bleed across opens.
int fyde_bt_tty_pump(void *port, int (*send)(void *, uint8_t), int (*receive)(void *, uint8_t *)) {
  struct bt_h4_log rx_logs[BT_TTY_H4_LOG_LIMIT];
  unsigned rx_log_n = 0;
  bool chip_mapped = false;
  uint8_t chip_orig = 0;

  lck_mtx_lock(&bt_tty_lock);
  if (!bt_tty.online) {
    lck_mtx_unlock(&bt_tty_lock);
    return 0;
  }
  if (!bt_tty.open) {
    int rc = 0;
    for (uint32_t drained = 0; drained < BT_TTY_HW_RX_FIFO_MAX; ++drained) {
      uint8_t discard = 0;
      rc = receive(port, &discard);
      if (rc <= 0)
        break;
    }
    if (rc == 0)
      bt_tty.flush_hw_rx = false;
    bt_tty_h4_reset();
    lck_mtx_unlock(&bt_tty_lock);
    return rc < 0 ? -1 : 0;
  }
  if (bt_tty.rx_gen != bt_tty.generation || bt_tty.flush_hw_rx) {
    bt_tty_h4_reset();
    bt_tty.rx_gen = bt_tty.generation;
    if (bt_tty.flush_hw_rx) {
      int rc = 0;
      for (uint32_t drained = 0; drained < BT_TTY_HW_RX_FIFO_MAX; ++drained) {
        uint8_t discard = 0;
        rc = receive(port, &discard);
        if (rc <= 0)
          break;
      }
      bt_tty.flush_hw_rx = false;
      if (rc < 0) {
        lck_mtx_unlock(&bt_tty_lock);
        return -1;
      }
    }
  }
  uint32_t rx = 0, tx = 0;
  int result = 1;
  while (rx < 64 && bt_tty.rx_len < BT_TTY_FIFO) {
    uint8_t byte = 0;
    int rc = receive(port, &byte);
    if (rc <= 0) {
      if (rc < 0)
        result = -1;
      break;
    }
    byte = bt_h4_rx_byte(byte, rx_logs, &rx_log_n, &chip_mapped, &chip_orig);
    bt_tty_fifo_put(bt_tty.rx, bt_tty.rx_head, &bt_tty.rx_len, &byte, 1);
    ++rx;
  }
  while (result > 0 && tx < 64 && bt_tty.tx_len) {
    int rc = send(port, bt_tty.tx[bt_tty.tx_head]);
    if (rc <= 0) {
      if (rc < 0)
        result = -1;
      break;
    }
    bt_tty.tx_head = (bt_tty.tx_head + 1) % BT_TTY_FIFO;
    --bt_tty.tx_len;
    ++tx;
  }
  if (rx) {
    bt_tty.rx_total += rx;
    bt_tty_wake_readers();
  }
  if (tx) {
    bt_tty.tx_total += tx;
    bt_tty_wake_writers();
  }
  if (result > 0 && bt_tty.tx_len && !tx)
    result = 2;
  lck_mtx_unlock(&bt_tty_lock);

  for (unsigned i = 0; i < rx_log_n; ++i) {
    if (rx_logs[i].has_cc) {
      printf("fydetab-bt: h4 rx#%u ev=0x0e len=%u op=0x%04x st=0x%02x\n",
             rx_logs[i].seq, (unsigned)rx_logs[i].len, (unsigned)rx_logs[i].op,
             (unsigned)rx_logs[i].st);
    } else {
      printf("fydetab-bt: h4 rx#%u ev=0x%02x len=%u\n",
             rx_logs[i].seq, (unsigned)rx_logs[i].ev, (unsigned)rx_logs[i].len);
    }
  }
  if (chip_mapped)
    printf("fydetab-bt: h4 0xfc79 chip_id 0x%02x -> 0x7e\n", (unsigned)chip_orig);

  return result;
}

static int bt_tty_open(dev_t dev __unused, int flags __unused, int devtype __unused, struct proc *p __unused) {
  unsigned count = 0;
  lck_mtx_lock(&bt_tty_lock);
  int error = !bt_tty.online ? ENXIO : bt_tty.open ? EBUSY : 0;
  if (!error) {
    bt_tty.open = true;
    count = ++bt_tty.opens;
    ++bt_tty.generation;
    bt_tty_termios_default();
  }
  lck_mtx_unlock(&bt_tty_lock);
  if (!error)
    printf("fydetab-bt: cu.BLTH opened count=%u\n", count);
  return error;
}
static int bt_tty_close(dev_t dev __unused, int flags __unused, int devtype __unused,
                        struct proc *p __unused) {
  unsigned opens = 0;
  uint64_t tx_total = 0, rx_total = 0;
  lck_mtx_lock(&bt_tty_lock);
  bt_tty.open = false;
  bt_tty.flush_hw_rx = true;
  ++bt_tty.generation;
  opens = bt_tty.opens;
  tx_total = bt_tty.tx_total;
  rx_total = bt_tty.rx_total;
  bt_tty.rx_head = bt_tty.rx_len = bt_tty.tx_head = bt_tty.tx_len = 0;
  bt_tty_h4_reset();
  bt_tty_wake_readers();
  bt_tty_wake_writers();
  lck_mtx_unlock(&bt_tty_lock);
  printf("fydetab-bt: cu.BLTH closed opens=%u tx=%llu rx=%llu\n",
         opens, (unsigned long long)tx_total, (unsigned long long)rx_total);
  return 0;
}
static int bt_tty_io_status(void) { return bt_tty.online && bt_tty.open ? 0 : ENXIO; }
static int bt_tty_wait(uint32_t *event, const char *tag) {
  struct timespec timeout = {1, 0};
  return msleep(event, &bt_tty_lock, PZERO | PCATCH, tag, &timeout);
}
static int bt_tty_read(dev_t dev __unused, struct uio *uio, int ioflag) {
  uint8_t chunk[1024];
  int error = 0;
  lck_mtx_lock(&bt_tty_lock);
  const unsigned generation = bt_tty.generation;
  while (!bt_tty.rx_len && uio_resid(uio) > 0) {
    error = bt_tty_io_status();
    if (!error && generation != bt_tty.generation)
      error = ENXIO;
    if (error)
      break;
    if (ioflag & IO_NDELAY) {
      error = EAGAIN;
      break;
    }
    /* Blocking reads must not time out with EAGAIN while the controller is idle;
     * bt_tty_close() and fyde_bt_tty_stop() wake this channel immediately. */
    error = msleep(&bt_tty.rx_len, &bt_tty_lock, PZERO | PCATCH, "btread", NULL);
    if (error)
      break;
  }
  if (!error && generation != bt_tty.generation)
    error = ENXIO;
  if (!error)
    error = bt_tty_io_status();
  if (error) {
    lck_mtx_unlock(&bt_tty_lock);
    return error;
  }

  while (generation == bt_tty.generation && !bt_tty_io_status() && bt_tty.rx_len && uio_resid(uio) > 0) {
    uint32_t n = (uint32_t)MIN((user_ssize_t)MIN(bt_tty.rx_len, sizeof(chunk)), uio_resid(uio));
    bt_tty_fifo_get(bt_tty.rx, &bt_tty.rx_head, &bt_tty.rx_len, chunk, n);
    uint64_t snap_tx = 0, snap_rx = 0;
    bool log_milestone = false;
    if ((bt_tty.traffic_stage == 0 && bt_tty.rx_total >= 256) ||
        (bt_tty.traffic_stage == 1 && bt_tty.rx_total >= 4096)) {
      ++bt_tty.traffic_stage;
      snap_tx = bt_tty.tx_total;
      snap_rx = bt_tty.rx_total;
      log_milestone = true;
    }

    lck_mtx_unlock(&bt_tty_lock);
    if (log_milestone) {
      printf("fydetab-bt: h4 traffic tx=%llu rx=%llu\n",
             (unsigned long long)snap_tx, (unsigned long long)snap_rx);
    }
    error = uiomove((const char *)chunk, (int)n, uio);
    lck_mtx_lock(&bt_tty_lock);
    if (error)
      break;
  }
  lck_mtx_unlock(&bt_tty_lock);

  return error;
}
static int bt_tty_write(dev_t dev __unused, struct uio *uio, int ioflag) {
  uint8_t chunk[1024];
  int error = 0;
  while (uio_resid(uio) > 0 && !error) {
    uint32_t n = (uint32_t)MIN((user_ssize_t)sizeof(chunk), uio_resid(uio));
    lck_mtx_lock(&bt_tty_lock);
    const unsigned generation = bt_tty.generation;
    unsigned tries = 0;
    /* Whole chunks only, so a failed wait leaves the client's data untouched. */
    while (!(error = bt_tty_io_status()) && n > BT_TTY_FIFO - bt_tty.tx_len) {
      if ((ioflag & IO_NDELAY) || ++tries > 2) {
        error = EAGAIN;
        break;
      }
      error = bt_tty_wait(&bt_tty.tx_len, "btwrite");
      if (generation != bt_tty.generation)
        error = ENXIO;
      if (error)
        break;
    }
    lck_mtx_unlock(&bt_tty_lock);
    if (error)
      break;
    error = uiomove((char *)chunk, (int)n, uio);
    if (error)
      break;
    lck_mtx_lock(&bt_tty_lock);
    error = bt_tty_io_status();
    if (generation != bt_tty.generation)
      error = ENXIO;
    /* This device has one writer (the daemon's HCI thread); another writer that took the room is
     * reported, not interleaved. */
    if (!error && n > BT_TTY_FIFO - bt_tty.tx_len)
      error = EIO;
    unsigned tx_tag = 0;
    if (!error) {
      bt_tty_fifo_put(bt_tty.tx, bt_tty.tx_head, &bt_tty.tx_len, chunk, n);
      if (bt_tty.tx_logged < BT_TTY_H4_LOG_LIMIT && n >= 4 && chunk[0] == 0x01)
        tx_tag = ++bt_tty.tx_logged;
    }
    lck_mtx_unlock(&bt_tty_lock);
    if (tx_tag) {
      const unsigned op = (unsigned)chunk[1] | ((unsigned)chunk[2] << 8);
      printf("fydetab-bt: h4 tx#%u op=%#04x len=%u\n", tx_tag, op, (unsigned)chunk[3]);
    }
  }
  return error;
}
static int bt_tty_select(dev_t dev __unused, int which, void *wql, struct proc *p) {
  int ready = 0;
  lck_mtx_lock(&bt_tty_lock);
  int status = bt_tty_io_status();
  if (which == FREAD) {
    if (bt_tty.rx_len || (status && status != EAGAIN))
      ready = 1;
    else {
      bt_tty.rsel_used = true;
      selrecord(p, &bt_tty.rsel, wql);
    }
  } else if (which == FWRITE) {
    if (bt_tty.tx_len < BT_TTY_FIFO || (status && status != EAGAIN))
      ready = 1;
    else {
      bt_tty.wsel_used = true;
      selrecord(p, &bt_tty.wsel, wql);
    }
  }
  lck_mtx_unlock(&bt_tty_lock);
  return ready;
}
static int bt_tty_ioctl(dev_t dev __unused, u_long cmd, caddr_t data, int fflag __unused,
                        struct proc *p __unused) {
  int error = 0;

  lck_mtx_lock(&bt_tty_lock);
  if (bt_tty_io_status()) {
    lck_mtx_unlock(&bt_tty_lock);
    return ENXIO;
  }
  switch ((uint32_t)cmd) {
  case BT_TIOCGETA:
    memcpy(data, &bt_tty.termios, sizeof(bt_tty.termios));
    break;
  case BT_TIOCSETA:
  case BT_TIOCSETAW:
  case BT_TIOCSETAF:
    /* Recorded for the next TIOCGETA. The line is fixed at 8N1 with RTS/CTS at the speed of the
     * bring-up. */
    memcpy(&bt_tty.termios, data, sizeof(bt_tty.termios));
    break;
  case BT_IOSSIOSPEED: {
    uint64_t speed;
    memcpy(&speed, data, sizeof(speed));
    bt_tty.termios.ispeed = bt_tty.termios.ospeed = speed;

    break;
  }
  case BT_TIOCFLUSH: {
    int what;
    memcpy(&what, data, sizeof(what));
    if (!what || (what & FREAD)) {
      bt_tty.rx_head = bt_tty.rx_len = 0;
      bt_tty_h4_reset();
      bt_tty.flush_hw_rx = true;
      bt_tty_wake_readers();
    }
    if (!what || (what & FWRITE)) {
      bt_tty.tx_head = bt_tty.tx_len = 0;
      bt_tty_wake_writers();
    }
    break;
  }
  case BT_TIOCOUTQ: {
    int n = (int)bt_tty.tx_len;
    memcpy(data, &n, sizeof(n));
    break;
  }
  case BT_FIONREAD: {
    int n = (int)bt_tty.rx_len;
    memcpy(data, &n, sizeof(n));
    break;
  }
  case BT_TIOCMGET: {
    int lines = 0x002 | 0x004 | 0x020 | 0x040 | 0x100;
    memcpy(data, &lines, sizeof(lines));
    break;
  } /* DTR RTS CTS CAR DSR */
  case BT_TIOCDRAIN: {
    unsigned waits = 0;
    while (bt_tty.tx_len && !error && !bt_tty_io_status() && waits++ < 64)
      error = bt_tty_wait(&bt_tty.tx_len, "btdrain");
    if (!error && bt_tty.tx_len)
      error = EAGAIN;
    break;
  }
  case BT_TIOCEXCL:
  case BT_TIOCNXCL:
  case BT_TIOCMSET:
  case BT_TIOCMBIS:
  case BT_TIOCMBIC:
  case BT_TIOCSDTR:
  case BT_TIOCCDTR:
  case BT_FIONBIO:
  case BT_FIOASYNC:
    break;
  default:
    error = ENOTTY;
  }
  lck_mtx_unlock(&bt_tty_lock);

  return error;
}
static const struct cdevsw bt_tty_cdevsw = {
    .d_open = bt_tty_open,
    .d_close = bt_tty_close,
    .d_read = bt_tty_read,
    .d_write = bt_tty_write,
    .d_ioctl = bt_tty_ioctl,
    .d_stop = eno_stop,
    .d_reset = eno_reset,
    .d_ttys = NULL,
    .d_select = bt_tty_select,
    .d_mmap = eno_mmap,
    .d_strategy = eno_strat,
    .d_reserved_1 = eno_getc,
    .d_reserved_2 = eno_putc,
    .d_type = 0,
};

int fyde_bt_tty_start(void) {
  int major = cdevsw_add(-1, &bt_tty_cdevsw);
  if (major < 0)
    return ENXIO;
  (void)cdevsw_setkqueueok(major, &bt_tty_cdevsw, 0);
  bt_tty.major = major;
  lck_mtx_lock(&bt_tty_lock);
  bt_tty.online = true;
  lck_mtx_unlock(&bt_tty_lock);
  bt_tty.node = devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT, GID_WHEEL, 0600, BT_TTY_NAME);
  if (bt_tty.node)
    return 0;
  bt_tty.online = false;
  (void)cdevsw_remove(major, &bt_tty_cdevsw);
  return ENXIO;
}

void fyde_bt_tty_stop(void) {
  lck_mtx_lock(&bt_tty_lock);
  bt_tty.online = false;
  ++bt_tty.generation;
  bt_tty_wake_readers();
  bt_tty_wake_writers();
  lck_mtx_unlock(&bt_tty_lock);
  if (bt_tty.node)
    devfs_remove(bt_tty.node);
  // The one-shot driver remains resident. Keep its major allocated in case
  // a previously opened descriptor still refers to the disabled callbacks.
}
