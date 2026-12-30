// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

#include "H4Probe.h"

namespace fydetab_bt {

// RK3588S DW APB UART9. Only the GPIO0, IOC and UART9-specific CRU
// fields below are writable. GPIO3_D1 (PERST#) and GPIO0_C7 (WLAN_EN)
// share registers with BT pins, so never restore a whole register.
enum Bank { Cru, Pmu2Ioc, BusIoc, Gpio0, Gpio3, Uart9, Vccio35, BankCount };
constexpr uint32_t kBase[BankCount] = {
    0xfd7c0000, 0xfd5f4000, 0xfd5f8000, 0xfd8a0000, 0xfec40000, 0xfebc0000, 0xfd5fa000};

struct Field {
  Bank bank;
  uint16_t offset;
  uint16_t mask;
};

constexpr Field kBaudSource = {Cru, 0x3ec, 3};      // CLKSEL_CON59
constexpr Field kPclk = {Cru, 0x830, 1u << 10};    // CLKGATE_CON12
constexpr Field kSclk = {Cru, 0x838, 1u << 5};     // CLKGATE_CON14
constexpr Field kFlow = {BusIoc, 0x78, 0xff00};    // D2 RTSn, D3 CTSn
constexpr Field kData = {BusIoc, 0x7c, 0x00ff};    // D4 RX, D5 TX
// VCCIO3_5_IOC + 0x13c has its own 4 KiB mapping on macOS.
// rk3588-base-pinctrl.dtsi uart9m2: D2/D3 no pull, D4/D5 pull up (3).
constexpr Field kPull = {Vccio35, 0x13c, 0x0ff0};
constexpr uint32_t kWake = 1u << 6;                // GPIO0_C6 in DR_H
constexpr uint32_t kEnable = 1u << 12;             // GPIO0_D4 in DR_H
constexpr Field kOutputs = {Gpio0, 4, kEnable | kWake};
constexpr Field kDirections = {Gpio0, 12, kEnable | kWake};
constexpr Field kEnableOutput = {Gpio0, 4, kEnable};

enum : unsigned {
  kDataReg = 0x00, kIer = 0x04, kFcr = 0x08, kLcr = 0x0c,
  kMcr = 0x10, kLsr = 0x14, kMsr = 0x18, kUsr = 0x7c, kSrr = 0x88,
  kCpr = 0xf4, kCtr = 0xfc
};

template <class Io>
struct Uart9Probe {
  Io &io;
  Report &report;
  const uint8_t *hcd;
  unsigned size;
  uint8_t pads() { return static_cast<uint8_t>((io.read(Gpio3, 0x70) >> 26) & 15); }
  void sample(bool recordModem = true) {
    const auto msr = static_cast<uint8_t>(uart(kMsr));
    // Keep the final transmit observation even if CTS changes at timeout.
    if (recordModem) report.modemStatus = msr;
    report.cts |= (msr & 16) ? 2 : 1;
    report.hostWake |= (io.read(Gpio0, 0x70) & (1u << 21)) ? 2 : 1;
  }
  uint32_t pclk = 0, sclk = 0, source = 2, pulls = 0;
  uint32_t outputs = 0, directions = 0;
  bool uartOwned = false, pinsOwned = false, active = false;
  uint8_t resetTailBytes = 0;

  uint32_t uart(unsigned offset) { return io.read(Uart9, offset); }
  void put(unsigned offset, uint32_t value) { io.write(Uart9, offset, value); }
  uint32_t get(Field f) { return io.read(f.bank, f.offset) & f.mask; }
  bool set(Field f, uint32_t value) {
    io.write(f.bank, f.offset, (uint32_t(f.mask) << 16) | (f.mask & value));
    return get(f) == (f.mask & value);
  }
  uint64_t nowUs() { return io.nowUs(); }

  // The same worker owns open, H4 traffic and close.
  // 1: consumed a byte, 0: would block, -1: closed or a UART error.
  int trySend(uint8_t byte) {
    if (!active) return -1;
    report.modemStatus = static_cast<uint8_t>(uart(kMsr));
    if (!(report.modemStatus & 0x10) || !(uart(kUsr) & 2)) return 0;
    put(kDataReg, byte);
    ++report.tx;
    return 1;
  }

  int tryReceive(uint8_t &byte) {
    if (!active) return -1;
    report.lineStatus = static_cast<uint8_t>(uart(kLsr));
    if (report.lineStatus & 0x9e) return -1;  // FIFO/line errors
    if (!(report.lineStatus & 1)) return 0;
    byte = static_cast<uint8_t>(uart(kDataReg));
    ++report.rx;
    return 1;
  }

  bool send(uint8_t byte, uint64_t start) {
    for (unsigned i = 0; i <= 400 && nowUs() - start < kCommandTimeoutUs; ++i) {
      const int result = trySend(byte);
      if (result) return result > 0;
      io.sleepMs(1);
    }
    return false;
  }

  bool receive(uint8_t &byte, uint64_t start) {
    for (unsigned i = 0; i <= 400 && nowUs() - start < kCommandTimeoutUs; ++i) {
      const int result = tryReceive(byte);
      if (result) return result > 0;
      io.sleepMs(1);
    }
    // A seven-byte ROM Reset completion takes ~607 us at 115200 8N1.
    // Keep the parser and its validated prefix across the final 1 ms poll.
    // Consume only queued tail bytes, never sleep or restart the deadline.
    // Earlier events must not eat into this byte budget. The final poll
    // can straddle Command Status (7 bytes) and Command Complete (7 bytes).
    constexpr unsigned kResetTailBudget = 7 + 7;
    if (report.opcode == kReset && !report.romUs && report.rx && resetTailBytes < kResetTailBudget) {
      const int result = tryReceive(byte);
      if (result > 0) ++resetTailBytes;
      return result > 0;
    }
    return false;
  }

  // Only write DLL/DLH after verifying DLAB. A rejected LCR write would
  // otherwise inject the divisor as an H4 byte into the transmit FIFO.
  bool programDivisor(uint32_t divisor) {
    if (!(uart(kLcr) & 0x80)) return false;
    put(kDataReg, divisor);
    put(kIer, 0);
    const bool ok = uart(kDataReg) == divisor && !uart(kIer);
    put(kLcr, 3); // Clear DLAB, select 8N1.
    return uart(kLcr) == 3 && ok;
  }

  // Test the DW UART before routing pads. This exercises both shift registers
  // and the 24 MHz divisor without sending test traffic to the module.
  const char *loopback() {
    put(kMcr, 0x12);
    if (uart(kMcr) != 0x12) return "loop-mcr";
    put(kFcr, 7);
    const uint64_t start = nowUs();
    for (unsigned i = 0; i < 16; ++i) {
      if (!(uart(kUsr) & 2)) return "loop-tx";
      put(kDataReg, 0xa5 ^ i);
    }
    for (unsigned i = 0, polls = 0; i < 16; ++polls) {
      if (polls > 1000 || nowUs() - start >= 20000) return "loop-timeout";
      const unsigned lsr = uart(kLsr);
      if (lsr & 0x9e) return "loop-line";
      if (!(lsr & 1)) { io.delayUs(10); continue; }
      if ((uart(kDataReg) & 255) != (0xa5 ^ i)) return "loop-mismatch";
      ++i;
    }
    report.loopUs = static_cast<uint32_t>(nowUs() - start);
    // The last stop bit can still be shifting. Leave the port idle before
    // taking it out of loopback. 16 frames at 115385 baud take ~1387 us.
    io.sleepMs(1);
    put(kMcr, 0);
    put(kFcr, 7);
    if (uart(kMcr) || !(uart(kLsr) & 0x40)) return "loop-exit";
    return nullptr;
  }

  bool moduleEnabled() {
    return ((io.read(Gpio0, 0x70) >> 16) & kOutputs.mask) == kOutputs.mask;
  }

  const char *powerAndQuery() {
    // C5 HOST_WAKE is input-only. Express the Rockchip 100 ms RTSn pulse
    // through MCR, keeping all GPIO3 data / direction registers read-only.
    outputs = get(kOutputs);
    directions = get(kDirections);
    report.pull = pulls = get(kPull);
    if (!set(kOutputs, kWake) || !set(kDirections, kWake | kEnable)) {
      // We never finished claiming these pins. Restore direction first so
      // an inherited high input latch cannot power the controller.
      return set(kDirections, directions) && set(kOutputs, outputs)
                 ? "gpio-setup" : "gpio-restore";
    }
    pinsOwned = true;
    // Boots 59, 60 and 62 sampled BT_EN high while configured as input. Follow the
    // board's two-second power-off interval only for a powered-up module.
    report.offMs = (report.initExt & (kEnable << 16)) ? 2000 : 50;
    io.sleepMs(report.offMs);
    if (io.read(Gpio0, 0x70) & (kEnable << 16)) return "reset-low";
    if (!set(kPull, 0xf00)) return "uart-pull";
    if (!set(kFlow, 0xaa00) || !set(kData, 0xaa)) return "uart-mux";
    report.padsOff = pads();
    sample();
    if (!set(kOutputs, kWake | kEnable)) return "bt-enable";
    io.sleepMs(20);
    if (!moduleEnabled()) return "gpio-level";
    put(kMcr, 2);
    if (uart(kMcr) != 2) return "uart-rts";
    io.sleepMs(100);
    sample();
    put(kMcr, 0);
    if (uart(kMcr)) return "uart-rts";
    io.sleepMs(20);
    put(kMcr, 0x22);
    if (uart(kMcr) != 0x22) return "uart-flow";
    io.sleepMs(1000);
    report.padsOn = pads();
    sample();
    put(kFcr, 7);
    (void)uart(kLsr);
    active = true;
    for (unsigned attempt = 1; attempt <= 2; ++attempt) {
      // BT_EN or DEVICE_WAKE may have dropped during the settle interval.
      if (!moduleEnabled()) return "gpio-level";
      report.resetAttempts = static_cast<uint8_t>(attempt);
      const char *failure = command(*this, kReset, report);
      report.padsEnd = pads();
      sample(false);
      if (!failure) { report.lateResetReply = resetTailBytes != 0; break; }
      if (report.lineStatus & 0x9e) return "rx-line";
      if (report.rx) return failure;
      if (report.tx != 4 * attempt) return (report.modemStatus & 16) ? "tx-timeout" : "cts-timeout";
      if (!(report.lineStatus & 0x40)) return "tx-not-empty";
      if (attempt == 1) {
        // Preserve the existing manual RTS settle time. Never retransmit
        // over a partial reply, a line error or a queued response.
        put(kMcr, 2);
        if (uart(kMcr) != 2) return "uart-rts";
        io.sleepMs(600);
      }
      if (!moduleEnabled()) return "gpio-level";
      report.lineStatus = static_cast<uint8_t>(uart(kLsr));
      if (report.lineStatus & 0x9e) return "rx-line";
      if (report.lineStatus & 1) {
        // One bounded receive-only pass, including at the final deadline.
        // The same framing, status, opcode and credit checks apply.
        const char *tail = commandReply(*this, kReset, report, nowUs());
        if (report.lineStatus & 0x9e) return "rx-line";
        if (tail) return tail;
        report.lateResetReply = true;
        break;
      }
      if (attempt == 2) return "reset-no-rx";
    }
    put(kMcr, 0x22);
    if (uart(kMcr) != 0x22) return "uart-flow";
    if (const char *err = bootController(*this, report, hcd, size)) return err;
    return nullptr;
  }

  const char *configureAndQuery() {
    // Only a cold, unclaimed DW UART with hardware flow control and FIFO.
    const uint32_t capabilities = uart(kCpr);
    if (uart(kCtr) != 0x44570110 || !(capabilities & 0x10) ||
        !(capabilities & 0xff0000)) return "uart-id";
    if (uart(kLcr) || uart(kMcr) || uart(kIer) || (uart(kFcr) & 0xc0) ||
        (uart(kUsr) & 9)) return "uart-in-use";

    put(kLcr, 0x80); // DLAB only; DW may reject LCR writes while busy.
    if (uart(kLcr) != 0x80) {
      put(kLcr, 0);
      return "uart-dlab";
    }
    if (uart(kDataReg) || uart(kIer)) {
      put(kLcr, 0);
      return "uart-divisor-in-use";
    }
    // Preserve the inherited baud clock through every ownership check,
    // including both divisor latches. Leave DLAB set for programming.
    source = get(kBaudSource);
    if (source != 2) {
      if (!set(kBaudSource, 2)) {
        put(kLcr, 0);
        return "uart-clock";
      }
      io.sleepMs(1);
    }
    uartOwned = true;
    if (!programDivisor(13)) return "uart-setup";  // 24 MHz / 16 / 13
    put(kFcr, 7);
    if ((uart(kFcr) & 0xc0) != 0xc0) return "uart-setup";
    if (const char *error = loopback()) return error;
    return powerAndQuery();
  }

  // Also used during rollback after a partial open.
  const char *close() {
    active = false;
    const char *error = nullptr;
    if (pinsOwned) {
      // GPIO0_D4 can read high as an input. Keep it driven low while
      // releasing GPIO0_C6, then check its final level again.
      bool restored = set(kEnableOutput, 0);
      io.sleepMs(20);
      if (io.read(Gpio0, 0x70) & (kEnable << 16)) restored = false;
      restored &= set(kData, 0);
      restored &= set(kFlow, 0);
      restored &= set(kPull, pulls);
      if (set(kDirections, directions | kEnable))
        restored &= set(kOutputs, outputs & kWake);
      else
        restored = false;
      if (io.read(Gpio0, 0x70) & (kEnable << 16)) restored = false;
      if (!restored) error = "gpio-restore";
      pinsOwned = false;
    }
    if (uartOwned) {
      put(kSrr, 1); // Local DW reset only, back to the cold UART state.
      io.sleepMs(1);
      if (uart(kLcr) || uart(kMcr) || uart(kIer) || (uart(kFcr) & 0xc0))
        error = "uart-restore";
      uartOwned = false;
    }
    if (source != 2 && !set(kBaudSource, source)) error = "clock-restore";
    if (sclk && !set(kSclk, sclk)) error = "clock-restore";
    if (pclk && !set(kPclk, pclk)) error = "clock-restore";
    source = 2;
    sclk = pclk = 0;
    return error;
  }

  const char *open() {
    if (uartOwned) return "uart-in-use";
    report = {};
    resetTailBytes = 0;
    report.initExt = io.read(Gpio0, 0x70);
    // An input can be pulled high. A driven high pad is already owned.
    if (get(kOutputs) & get(kDirections)) return "bt-in-use";
    // GPIO0_C5 HOST_WAKE belongs to the controller. Never drive or
    // repurpose it if an earlier stage kept the direction as an output.
    if (io.read(Gpio0, kDirections.offset) & (1u << 5)) return "hostwake-output";
    if ((io.read(Pmu2Ioc, 0x08) & 0x0f00) || (io.read(Pmu2Ioc, 0x10) & 0x000f) ||
        get(kFlow) || get(kData)) return "mux-in-use";
    if ((io.read(Cru, 0x844) & 4) || (io.read(Cru, 0xa44) & 4))
      return "gpio3-unavailable";
    if (io.read(Gpio3, 0x0c) & 0x3c00) return "uart-pins-in-use";
    if ((io.read(Cru, 0xa30) & kPclk.mask) || (io.read(Cru, 0xa38) & kSclk.mask))
      return "uart-held-reset";

    pclk = get(kPclk);
    const char *error = "uart-clock";
    if (!pclk || set(kPclk, 0)) {
      sclk = get(kSclk);
      if (!sclk || set(kSclk, 0)) {
        io.sleepMs(1);
        error = configureAndQuery();
      }
    }
    if (!error) return nullptr;
    const char *cleanup = close();
    return cleanup ? cleanup : error;
  }

  const char *run() {
    if (const char *error = open()) return error;
    const char *failure = io.serve(*this);
    const char *cleanup = close();
    return cleanup ? cleanup : failure;
  }
};

}  // namespace fydetab_bt
