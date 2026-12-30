// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../Uart9Probe.h"
#include "../../FydetabPower/Hym8563Clkout.h"
#include <array>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>

using namespace fydetab_bt;
using Bytes = std::vector<uint8_t>;

static const Bytes resetOk = {4, 14, 4, 1, 3, 12, 0};
static const Bytes versionOk = {4, 14, 12, 1, 1, 16, 0, 11, 0x34, 0x12, 10, 0x0f, 0x00, 0x11, 0x11};
static const Bytes bdAddrOk = {4, 14, 10, 1, 9, 16, 0, 0x67, 0x55, 0x44, 0x33, 0x22, 0x12};
#ifndef FYDETAB_TEST_HCD
// 507 synthetic RAM records and a terminal launch, same exact bounds as
// the pinned HCD. No vendor firmware is distributed with the tests.
static Bytes fixture() {
  Bytes data;
  for (unsigned i = 0; i < 507; ++i) {
    const uint8_t n = i < 489 ? 156 : 155;
    data.insert(data.end(), {0x4c, 0xfc, n});
    data.resize(data.size() + n, 0);
  }
  data.insert(data.end(), {0x4e, 0xfc, 4, 255, 255, 255, 255});
  assert(data.size() == 80602);
  return data;
}
#endif
#ifdef FYDETAB_TEST_HCD
#include "FydetabBcm4362.h"
static const Bytes hcd(kBcm4362Hcd, kBcm4362Hcd + sizeof kBcm4362Hcd);
#else
static const Bytes hcd = fixture();
#endif

struct FakeRtc {
  uint8_t value = 0;
  unsigned reads = 0, writes = 0, failRead = 0;
  bool failWrite = false, ignore = false;
  int readReg(uint8_t address, uint8_t reg, uint8_t *out, unsigned len) {
    assert(address == 0x51 && reg == 0x0d && len == 1);
    if (++reads == failRead) return -1;
    *out = value;
    return 0;
  }
  int writeReg(uint8_t address, const uint8_t *bytes, unsigned len) {
    assert(address == 0x51 && len == 2 && bytes[0] == 0x0d);
    assert(!(value & 0x80) && (bytes[1] & 0x83) == 0x80);
    assert((bytes[1] & 0x7c) == (value & 0x7c));
    ++writes;
    if (failWrite) return -1;
    if (!ignore) value = bytes[1];
    return 0;
  }
};

static void testClock() {
  using fydetab_power::prepareBtClkout;
  FakeRtc rtc;
  const char *disabled[] = {nullptr, "", "0", "01", "02", "1x", "2x", "2", "3"};
  for (const char *mode : disabled) assert(!prepareBtClkout(mode, rtc, 0x51));
  assert(!rtc.reads && !rtc.writes);
  for (unsigned n = 0; n <= 255; ++n) {
    FakeRtc bus{static_cast<uint8_t>(n)};
    const char *status = prepareBtClkout("1", bus, 0x51);
    assert(status);
    if (n & 0x80) {
      assert(!std::strcmp(status, n & 3 ? "other-rate-preserved" : "32768-inherited"));
      assert(bus.value == n && bus.reads == 1 && !bus.writes);
    } else {
      assert(!std::strcmp(status, "32768-enabled"));
      assert(bus.value == ((n & 0x7c) | 0x80) && bus.reads == 2 && bus.writes == 1);
    }
  }
  rtc.failRead = 1;
  assert(!std::strcmp(prepareBtClkout("1", rtc, 0x51), "read-failed") && !rtc.writes);
  rtc.failWrite = true;
  assert(!std::strcmp(prepareBtClkout("1", rtc, 0x51), "write-failed") && !rtc.value);
  rtc.failWrite = false;
  rtc.ignore = true;
  assert(!std::strcmp(prepareBtClkout("1", rtc, 0x51), "readback-mismatch"));
  rtc.failRead = rtc.reads + 2;
  assert(!std::strcmp(prepareBtClkout("1", rtc, 0x51), "readback-failed"));
  std::puts("PASS: HYM8563 CLKOUT 256 states, inactive modes, I2C errors and readback");
}

struct FakeIo {
  uint32_t regs[BankCount][0x1000 / 4] = {};
  uint64_t us = 0, claimUs = 0, powerUs = 0;
  bool finalEnableHigh = false;
  Bytes first = resetOk, second = versionOk, third = bdAddrOk, tx, rx;
  size_t cursor = 0, frame = 0;
  unsigned resetCount = 0, written = 0;
  bool loopError = false, loopLost = false, served = false, rejectPatch = false, slowPatch = false;
  bool delayReset = false, txBusy = false;
  uint32_t lostPin = 0;
  bool dropOnRetry = false, lateLine = false;
  Bytes queuedReply, beforeReply;
  unsigned splitAfter = 0, deferredPrefix = 0;
  uint64_t splitDue = 0;
  uint8_t phase = 0;
  void delayUs(unsigned delay) { us += delay; }
  template <class Port> const char *serve(Port &port) {
    assert(port.active && port.report.hasBdAddr && port.report.patched == 508);
    assert(written == 507 && resetCount >= 2 && frame == tx.size());
    if (serveProbe) {
      // Exercise non-blocking UART9 trySend/tryReceive with post-HCD 0xfc79 and 0x0c24 traffic
      // and verify residual 7-byte 0x0c24 replies drain cleanly from the UART9 RX FIFO.
      const Bytes fc79Req = {1, 0x79, 0xfc, 0};
      for (uint8_t b : fc79Req) assert(port.trySend(b) == 1);
      Bytes got;
      uint8_t byte = 0;
      while (port.tryReceive(byte) == 1) got.push_back(byte);
      const Bytes expectFc79 = {4, 0x0e, 0x0a, 1, 0x79, 0xfc, 0, 0xce, 0x01, 0x23, 0x45, 0x67, 0x89};
      assert(got == expectFc79);
      const Bytes codReq = {1, 0x24, 0x0c, 3, 0x04, 0x01, 0x38};
      for (uint8_t b : codReq) assert(port.trySend(b) == 1);
      // Simulate daemon closing before reading 0x0c24's 7-byte reply, then TTY draining HW FIFO.
      unsigned drained = 0;
      while (port.tryReceive(byte) == 1) ++drained;
      assert(drained == 7 && port.tryReceive(byte) == 0);
    }
    served = true;
    return nullptr;
  }
  bool serveProbe = false;
  bool cts = true, noisy = false, lineError = false, inputPullUp = false;
  unsigned writes = 0, powerUps = 0, sourceWrites = 0;
  Field ignoreOnce = {};
  uint32_t ignoredValue = 0;
  uint32_t divisor = 0;

  FakeIo() {
    reg(Cru, 0x3ec) = 0xbee1;
    reg(Cru, 0x830) = 0xabcd | 0x400;
    reg(Cru, 0x838) = 0x5678;
    reg(Vccio35, 0x13c) = 0xba89;
    reg(BusIoc, 0x78) = 0x15;
    reg(BusIoc, 0x7c) = 0xe000;
    reg(Gpio0, 4) = 0x1080; // WLAN on, saved BT latch high but configured input
    reg(Gpio0, 12) = 0x80;
    reg(Gpio3, 12) = 0x200; // PERST# is an output
    reg(Uart9, kCtr) = 0x44570110;
    reg(Uart9, kCpr) = 0x43ff2;
    reg(Uart9, kUsr) = 6;
  }
  uint64_t nowUs() { return us += 5; }
  void sleepMs(unsigned ms) {
    us += ms * 1000;
    if (ms == 600 && resetCount == 1) {
      rx.insert(rx.end(), queuedReply.begin(), queuedReply.end());
      if (lateLine) lineError = true;
    }
  }
  uint32_t &reg(Bank bank, unsigned off) {
    assert(off % 4 == 0 && off < 4096);
    return regs[bank][off / 4];
  }
  uint32_t read(Bank bank, unsigned off) {
    if (bank == Gpio0 && off == 0x70) {
      uint32_t driven = (reg(Gpio0, 4) & reg(Gpio0, 12)) << 16;
      if (inputPullUp && !(reg(Gpio0, 12) & kEnable))
        driven |= (kEnable << 16);
      if (finalEnableHigh && powerUps && !(reg(Gpio0, 12) & kWake))
        driven |= (kEnable << 16);
      if (powerUps && phase == 3 && (!dropOnRetry || resetCount)) driven &= ~(lostPin << 16);
      return driven;
    }
    if (bank != Uart9)
      return reg(bank, off);
    assert(!(reg(Cru, 0x830) & 0x400) && !(reg(Cru, 0x838) & 0x20));
    if (off == kMsr)
      return cts ? 0x10 : 0;
    if (off == kLsr && splitDue && us >= splitDue) {
      splitDue = 0;
      rx.insert(rx.end(), beforeReply.end() - deferredPrefix, beforeReply.end());
      rx.insert(rx.end(), first.begin() + splitAfter, first.end());
    }
    if (off == kLsr)
      return ((cursor < rx.size() || (noisy && powerUps)) ? 1 : 0) | (lineError && powerUps ? 8 : 0) |
             (txBusy && powerUps ? 0 : 0x60);
    if (off == kDataReg) {
      if (reg(Uart9, kLcr) & 0x80)
        return divisor;
      if (noisy && powerUps) {
        const uint8_t vendor[] = {4, 0xff, 0};
        return vendor[(cursor++ - 16) % 3];
      }
      assert(cursor < rx.size());
      return rx[cursor++];
    }
    return reg(bank, off);
  }
  void write(Bank bank, unsigned off, uint32_t value) {
    ++writes;
    if (bank != Uart9) {
      if (bank == Cru && off == 0x3ec)
        ++sourceWrites;
      // Check the write mask itself. A final comparison alone would miss
      // temporary toggles of PCIe, WLAN power, Hall or shared clock fields.
      unsigned mask = value >> 16;
      assert((value & 0xffff & ~mask) == 0);
      assert((bank == Cru && ((off == 0x3ec && mask == 3) || (off == 0x830 && mask == 0x400) ||
                              (off == 0x838 && mask == 0x20))) ||
             (bank == BusIoc && ((off == 0x78 && mask == 0xff00) || (off == 0x7c && mask == 0xff))) ||
             (bank == Vccio35 && off == 0x13c && mask == 0xff0) ||
             (bank == Gpio0 && (off == 4 || off == 12) && mask == 0x1040) ||
             (bank == Gpio0 && off == 4 && mask == kEnable && !(value & kEnable)));
      if (bank == ignoreOnce.bank && off == ignoreOnce.offset && mask == ignoreOnce.mask &&
          (value & mask) == ignoredValue) {
        ignoreOnce = {};
        return;
      }
      const bool powered = (reg(Gpio0, 4) & reg(Gpio0, 12) & kEnable) != 0;
      reg(bank, off) = (reg(bank, off) & ~mask) | (value & mask);
      if (bank == Gpio0 && off == 12 && (value & mask) == (kEnable | kWake) && !claimUs)
        claimUs = us;
      if (claimUs) assert(reg(Gpio0, 12) & kEnable);
      if (!powered && ((reg(Gpio0, 4) & reg(Gpio0, 12) & kEnable) != 0)) {
        assert(claimUs && us - claimUs >= 50000 && (read(Gpio0, 0x70) & (1u << 22)));
        powerUs = us;
        assert((reg(BusIoc, 0x78) & 0xff00) == 0xaa00);
        assert((reg(BusIoc, 0x7c) & 0xff) == 0xaa);
        ++powerUps;
      }
      return;
    }
    if (off == kDataReg && (reg(Uart9, kLcr) & 0x80))
      divisor = value;
    else if (off == kDataReg) {
      assert(divisor == 13 && reg(Uart9, kLcr) == 3);
      if (reg(Uart9, kMcr) == 0x12) {
        assert(!powerUps && !(reg(BusIoc, 0x7c) & 0xff));
        if (!loopLost)
          rx.push_back(static_cast<uint8_t>(value ^ (loopError ? 1 : 0)));
        return;
      }
      assert(phase == 3 && (reg(Uart9, kMcr) == 0x22 || reg(Uart9, kMcr) == 2));
      assert((reg(Vccio35, 0x13c) & 0xff0) == 0xf00);
      assert((reg(Cru, 0x3ec) & 3) == 2 && powerUps == 1 && us >= 1150000);
      tx.push_back(static_cast<uint8_t>(value));
      if (tx.size() - frame >= 4 && tx.size() - frame == unsigned(4 + tx[frame + 3])) {
        assert(tx[frame] == 1);
        auto op = little16(tx.data() + frame + 1);
        Bytes reply = {4, 14, 4, 1, tx[frame + 1], tx[frame + 2], 0};
        switch (op) {
        case kReset:
          ++resetCount;
          reply = delayReset && resetCount == 1 ? Bytes{} : first;
          if (resetCount == 1 && (splitAfter || !beforeReply.empty())) {
            reply.assign(beforeReply.begin(), beforeReply.end() - deferredPrefix);
            reply.insert(reply.end(), first.begin(), first.begin() + splitAfter);
            splitDue = us + kCommandTimeoutUs;
          }
          break;
        case kReadVersion:
          reply = second;
          break;
        case kReadBdAddr:
          reply = third;
          break;
        case kMiniDriver:
          assert(!written);
          break;
        case kWriteRam:
          assert(tx[frame + 3] >= 5);
          ++written;
          if (rejectPatch && written == 4)
            reply.back() = 7;
          if (slowPatch)
            us += 100000;
          break;
        case kLaunch:
          assert(written == 507);
          break;
        case 0xfc79:
          assert(serveProbe);
          reply = {4, 0x0e, 0x0a, 1, 0x79, 0xfc, 0, 0xce, 0x01, 0x23, 0x45, 0x67, 0x89};
          break;
        case 0x0c24:
          assert(serveProbe);
          break;
        default:
          assert(false);
        }
        frame = tx.size();
        rx.insert(rx.end(), reply.begin(), reply.end());
      }
    } else if (off == kMcr && powerUps) {
      if (phase == 0 && value == 2)
        phase = 1;
      if (phase == 1 && value == 0)
        phase = 2;
      if (phase == 2 && value == 0x22)
        phase = 3;
      reg(bank, off) = value;
    } else if (off == kSrr) {
      assert(value == 1);
      divisor = reg(Uart9, kFcr) = reg(Uart9, kLcr) = reg(Uart9, kMcr) = 0;
    } else if (off == kFcr)
      reg(bank, off) = (value & 1) ? 0xc0 : 0;
    else
      reg(bank, off) = value;
  }

  Report check(const char *expected) {
    Report report{};
    auto saved = *this;
    Uart9Probe<FakeIo> probe{*this, report, hcd.data(), static_cast<unsigned>(hcd.size())};
    const char *result = probe.run();
    if (expected && (!result || std::strcmp(result, expected)))
      std::fprintf(stderr, "wanted %s got %s\n", expected, result ? result : "success");
    assert(expected ? result && !std::strcmp(result, expected) : !result);
    assert(report.offMs == (claimUs ? ((report.initExt & (kEnable << 16)) ? 2000u : 50u) : 0u));
    if (claimUs) {
      saved.reg(Gpio0, 4) &= ~kEnable;
      saved.reg(Gpio0, 12) |= kEnable;
      assert(!(read(Gpio0, 0x70) & (kEnable << 16)));
      if (powerUps) {
        const uint64_t expectedUs = (report.initExt & (kEnable << 16)) ? 2000000 : 50000;
        assert(powerUs - claimUs == expectedUs);
      }
    }
    assert(!std::memcmp(saved.regs, regs, sizeof(regs)));
    assert(divisor == saved.divisor && powerUps <= 1 && us < 27000000);
    if (!expected)
      assert(served && powerUps == 1);
    else
      assert(!served);
    return report;
  }
};

// Exercise the complete H4 parser with an already populated report. A failed
// re-read must invalidate it. The only allowed command is Read_BD_ADDR.
struct AddressPort {
  Bytes rx = bdAddrOk;
  unsigned read = 0, sent = 0;
  uint64_t nowUs() const { return 0; }
  bool send(uint8_t byte, uint64_t) {
    constexpr uint8_t request[] = {1, 9, 16, 0};
    assert(sent < sizeof(request) && byte == request[sent]);
    ++sent;
    return true;
  }
  bool receive(uint8_t &byte, uint64_t) {
    if (read == rx.size()) return false;
    byte = rx[read++];
    return true;
  }
  Report run(const char *expected) {
    Report r{};
    r.hasBdAddr = true;
    for (auto &b : r.bdAddr) b = 0x7c;
    const char *err = command(*this, kReadBdAddr, r);
    assert(sent == 4 && read == rx.size());
    assert(expected ? err && !std::strcmp(err, expected) : !err);
    assert(r.hasBdAddr == !expected);
    if (expected) for (auto b : r.bdAddr) assert(!b);
    return r;
  }
};

using Address = std::array<uint8_t, 6>;
static void checkAddress(const Address &network, const char *error) {
  AddressPort port;
  for (unsigned i = 0; i < 6; ++i) port.rx[7 + i] = network[5 - i];
  const auto r = port.run(error);
  if (!error) {
    Address result{};
    networkAddress(r.bdAddr, result.data());
    assert(result == network);
  }
}

static void testAddresses() {
  // Original "success" fixture was a group address in network order.
  checkAddress({0x11, 0x22, 0x33, 0x44, 0x55, 0x66}, "bdaddr-group");
  for (unsigned i = 0; i < 256; ++i) {
    const auto byte = static_cast<uint8_t>(i);
    checkAddress({byte, 1, 2, 3, 4, 0x67}, i & 1 ? "bdaddr-group" : nullptr);
    checkAddress({0x10, 1, 2, 3, 4, byte}, nullptr);
    checkAddress({byte, byte, byte, byte, byte, byte},
                 !i ? "bdaddr-zero" : i == 255 ? "bdaddr-ff" : "bdaddr-uniform");
  }
  checkAddress({0x00, 0x90, 0x4c, 1, 2, 3}, "bdaddr-template");
  checkAddress({0x00, 0x90, 0x4d, 1, 2, 3}, nullptr);
  const Address placeholders[] = {
    {0, 0x20, 0x70, 2, 0xa0, 0},
    {0x20, 0x70, 2, 0xa0, 0, 0},
    {0x20, 0x76, 0xa0, 0, 0x56, 0x79},
  };
  for (auto candidate : placeholders) {
    checkAddress(candidate, "bdaddr-template");
    candidate[5] ^= 1;
    checkAddress(candidate, nullptr);
  }
  for (unsigned size = 0; size < bdAddrOk.size(); ++size) {
    AddressPort port;
    port.rx.resize(size);
    port.run("rx-failed");
  }
  AddressPort shortReply;
  shortReply.rx[2] = 9;
  shortReply.rx.pop_back();
  shortReply.run("bad-bdaddr-length");
  AddressPort rejected;
  rejected.rx[6] = 1;
  rejected.run("command-failed");
  std::puts("PASS: 792 address vectors, HCI order, unicast, templates, stale report, read-only");
}

static void testEnable() {
  for (bool latch : {false, true}) {
    for (bool high : {false, true}) {
      // Boots 59, 60 and 62 had DR_H=DDR_H=0x180 with D4 externally high.
      // Inject silence, then check the final level with the pull-up active.
      FakeIo io;
      io.reg(Gpio0, 4) = 0x180 | (latch ? kEnable : 0);
      io.reg(Gpio0, 12) = 0x180;
      io.inputPullUp = high;
      io.first.clear();
      const auto r = io.check("reset-no-rx");
      assert(r.resetAttempts == 2 && bool(r.initExt & (kEnable << 16)) == high);
      assert(io.powerUs - io.claimUs == (high ? 2000000 : 50000));
    }
  }
  for (Field failed : {kOutputs, kDirections}) {
    // A failed takeover must restore the original direction and latch.
    FakeIo io;
    io.inputPullUp = true;
    io.ignoreOnce = failed;
    io.ignoredValue = failed.offset == kOutputs.offset ? kWake : kEnable | kWake;
    io.check("gpio-setup");
    assert(!io.claimUs && !io.powerUps && (io.read(Gpio0, 0x70) & (kEnable << 16)));
  }
  for (unsigned wake : {0u, 1u, 2u}) {
    FakeIo io;
    io.inputPullUp = true;
    if (wake == 1) io.reg(Gpio0, 4) |= kWake;
    if (wake == 2) io.reg(Gpio0, 12) |= kWake;
    io.check(nullptr);
  }
  for (Field failed : {kDirections, kEnableOutput}) {
    FakeIo io;
    io.inputPullUp = true;
    io.ignoreOnce = failed;
    io.ignoredValue = failed.offset == kDirections.offset ? kEnable : 0;
    Report report{};
    Uart9Probe<FakeIo> probe{io, report, hcd.data(), static_cast<unsigned>(hcd.size())};
    const char *error = probe.run();
    assert(error && !std::strcmp(error, "gpio-restore"));
    assert(io.powerUps == 1 && !(io.read(Gpio0, 0x70) & (kEnable << 16)));
  }
  {
    FakeIo io;
    io.finalEnableHigh = true;
    Report report{};
    Uart9Probe<FakeIo> probe{io, report, hcd.data(), static_cast<unsigned>(hcd.size())};
    const char *error = probe.run();
    assert(error && !std::strcmp(error, "gpio-restore"));
    assert((io.reg(Gpio0, 12) & kEnable) && !(io.reg(Gpio0, 4) & kEnable));
  }
  std::puts("PASS: D4 powered/low starts, standby, GPIO takeover, rollback and final readback");
}

int main() {
  testEnable();
  testClock();
  testAddresses();
  {
    FakeIo io;
    const auto r = io.check(nullptr);
    const auto v = r.version;
    assert(r.romUs && r.firmwareUs >= r.romUs + 450000);
    assert(v.hci == 11 && v.revision == 0x1234 && v.lmp == 10);
    assert(v.manufacturer == 15 && v.subversion == 0x1111);
    assert(r.hasBdAddr && r.bdAddr[5] == 0x12 && r.bdAddr[0] == 0x67);
  }
  {
    // Cold input GPIO0_D4 pulled high externally/internally (boot-57 hardware state)
    // must NOT false-trigger bt-in-use or gpio-restore.
    FakeIo io;
    io.inputPullUp = true;
    const auto r = io.check(nullptr);
    assert(r.version.subversion == 0x1111 && r.hasBdAddr && (r.initExt & (kEnable << 16)));
  }
  {
    FakeIo io;
    io.first = {4, 0xff, 255};
    io.first.insert(io.first.end(), resetOk.begin(), resetOk.end());
    io.first.resize(258, 0);
    io.first.insert(io.first.end(), versionOk.begin(), versionOk.end());
    io.first.insert(io.first.end(), resetOk.begin(), resetOk.end());
    io.check(nullptr);
  }
  for (unsigned i = 0; i < versionOk.size(); ++i) {
    FakeIo io;
    io.second.resize(i);
    io.check("rx-failed");
    assert(io.us >= kCommandTimeoutUs);
  }
  {
    FakeIo io;
    io.second = {4, 14, 4, 1, 1, 16, 0};
    io.check("bad-version-length");
  }
  {
    FakeIo io;
    io.second = {4, 14, 4, 1, 1, 16, 1};
    assert(io.check("command-failed").status == 1);
  }
  {
    FakeIo io;
    io.first = {4, 15, 4, 12, 1, 3, 12};
    assert(io.check("command-rejected").status == 12 && io.tx.size() == 4);
  }
  {
    FakeIo io;
    io.first[3] = 0;
    io.check("no-command-credit");
  }
  {
    FakeIo io;
    io.first[0] = 2;
    io.check("unexpected-h4-type");
  }
  {
    FakeIo io;
    io.first = {4, 16, 1, 1};
    io.check("hardware-error");
  }
  {
    FakeIo io;
    io.noisy = true;
    io.check("event-limit");
    assert(io.us >= kCommandTimeoutUs);
  }
  {
    FakeIo io;
    io.cts = false;
    io.check("cts-timeout");
    assert(io.tx.empty());
  }
  {
    FakeIo io;
    io.lineError = true;
    assert(io.check("rx-line").lineStatus & 8);
  }
  {
    FakeIo io;
    io.reg(Gpio0, 12) |= 0x1000;
    io.check("bt-in-use");
    assert(!io.writes);
  }
  {
    FakeIo io;
    io.reg(BusIoc, 0x78) |= 0xa000;
    io.check("mux-in-use");
    assert(!io.writes);
  }
  {
    FakeIo io;
    io.reg(Gpio3, 12) |= 0x400;
    io.check("uart-pins-in-use");
    assert(!io.writes);
  }
  {
    FakeIo io;
    io.reg(Cru, 0xa38) = 0x20;
    io.check("uart-held-reset");
    assert(!io.writes);
  }
  {
    FakeIo io;
    io.reg(Uart9, kCtr) = 0;
    io.check("uart-id");
    assert(!io.powerUps && !io.sourceWrites);
  }
  {
    FakeIo io;
    io.reg(Uart9, kUsr) |= 1;
    io.check("uart-in-use");
    assert(!io.powerUps && !io.sourceWrites);
  }
  {
    FakeIo io;
    io.reg(Uart9, kIer) = 1;
    io.reg(Cru, 0x830) &= ~0x400u;
    io.reg(Cru, 0x838) &= ~0x20u;
    io.check("uart-in-use");
    assert(!io.writes);
  }
  {
    FakeIo io;
    io.divisor = 5;
    io.check("uart-divisor-in-use");
    assert(!io.powerUps && !io.sourceWrites);
  }
  {
    FakeIo io;
    io.ignoreOnce = kPclk;
    io.check("uart-clock");
    assert(!io.powerUps && !io.sourceWrites);
  }
  {
    FakeIo io;
    io.ignoreOnce = kBaudSource;
    io.ignoredValue = 2;
    io.check("uart-clock");
    assert(!io.powerUps && io.sourceWrites == 2);
  }
  {
    FakeIo io;
    io.reg(Cru, 0x3ec) = 0xbee2;
    io.check(nullptr);
    assert(!io.sourceWrites);
  }
  {
    FakeIo io;
    io.ignoreOnce = kData;
    io.ignoredValue = 0xaa;
    io.check("uart-mux");
    assert(!io.powerUps);
  }
  {
    FakeIo io;
    io.reg(Gpio0, 12) |= 1u << 5;
    io.check("hostwake-output");
    assert(io.writes == 0);
  }
  for (const auto pin : {kWake, kEnable}) {
    for (bool retry : {false,true}) {
      FakeIo io;
      io.dropOnRetry = retry;
      io.lostPin = pin;
      io.first.clear();
      auto r = io.check("gpio-level");
      assert(r.resetAttempts == unsigned(retry) && io.tx.size()==(retry ? 4 : 0));
    }
  }
  {
    FakeIo io;
    io.first.clear();
    io.lateLine = true;
    auto r = io.check("rx-line");
    assert(r.tx == 4 && !r.rx && !r.lateResetReply && (r.lineStatus & 8));
  }
  {
    FakeIo io;
    io.delayReset = true;
    io.queuedReply = resetOk;
    auto r = io.check(nullptr);
    // There is a separate post-HCD reset, but no duplicate ROM reset.
    assert(r.lateResetReply && r.resetAttempts == 1 && io.resetCount == 2);
  }
  for (size_t length = 1; length < resetOk.size(); ++length) {
    FakeIo io;
    io.delayReset = true;
    io.queuedReply.assign(resetOk.begin(), resetOk.begin() + length);
    auto r = io.check("rx-failed");
    assert(r.tx == 4 && r.rx == length && !r.lateResetReply);
  }
  for (unsigned bad : {0u,3u,4u,6u}) {
    FakeIo io;
    io.delayReset = true;
    io.queuedReply = resetOk;
    io.queuedReply[bad] ^= 1;
    auto r = io.check(bad == 0 ? "unexpected-h4-type" : bad == 3 ? "no-command-credit" :
                      bad == 4 ? "rx-failed" : "command-failed");
    assert(r.tx == 4 && r.rx && !r.lateResetReply);
  }
  // A leading vendor or Command Status event is independent of the
  // seven-byte completion. Exercise every split across the final 1 ms poll.
  for (const auto &prefix : {Bytes{}, Bytes{4,0xff,0}, Bytes{4,0x0f,4,0,1,3,12}}) {
    for (unsigned split = prefix.empty() ? 1u : 0u; split < resetOk.size(); ++split) {
      FakeIo io;
      io.beforeReply = prefix;
      io.splitAfter = split;
      auto r = io.check(nullptr);
      assert(r.lateResetReply && r.resetAttempts == 1 && io.resetCount == 2 && !io.splitDue);
    }
  }
  for (unsigned remaining = 1; remaining < 7; ++remaining) {
    FakeIo io;
    io.beforeReply = {4,0x0f,4,0,1,3,12};
    io.deferredPrefix = remaining;
    auto r = io.check(nullptr);
    assert(r.lateResetReply && r.resetAttempts == 1 && io.resetCount == 2 && !io.splitDue);
  }
  {
    FakeIo io;
    io.beforeReply = {4,0xff,6,0,0,0,0,0,0};
    io.deferredPrefix = 8;
    auto r = io.check("rx-failed");
    assert(!r.lateResetReply && r.rx == 1 + 14 && io.resetCount == 1);
  }
  puts("PASS 44 cold reset cases: ownership, power recheck, delayed, split, invalid and line-error responses");
  {
    FakeIo io;
    io.first.clear();
    auto r = io.check("reset-no-rx");
    assert(r.resetAttempts == 2 && r.tx == 8 && !r.rx);
  }
  {
    FakeIo io;
    io.first.clear();
    io.txBusy = true;
    io.check("tx-not-empty");
    assert(io.resetCount == 1);
  }
  {
    FakeIo io;
    io.delayReset = true;
    assert(io.check(nullptr).resetAttempts == 2 && io.resetCount == 3);
  }
  {
    FakeIo io;
    io.first.resize(2);
    io.check("rx-failed");
    assert(io.resetCount == 1);
  }
  {
    FakeIo io;
    io.loopLost = true;
    io.check("loop-timeout");
    assert(!io.powerUps);
  }
  {
    FakeIo io;
    io.loopError = true;
    const auto r = io.check("loop-mismatch");
    assert(!r.romUs && !r.firmwareUs);
    assert(!io.powerUps);
  }
  {
    FakeIo io;
    io.ignoreOnce = kPull;
    io.ignoredValue = 0xf00;
    io.check("uart-pull");
    assert(!io.powerUps);
  }
  {
    FakeIo io;
    io.second[13] = 0;
    const auto r = io.check("unknown-rom");
    assert(r.romUs && !r.firmwareUs);
    assert(!io.written);
  }
  {
    FakeIo io;
    io.second[11] = 0;
    const auto r = io.check("unknown-rom");
    assert(r.romUs && !r.firmwareUs);
    assert(!io.written);
  }
  {
    FakeIo io;
    io.rejectPatch = true;
    assert(io.check("command-failed").patched == 3 && io.written == 4);
  }
  {
    FakeIo io;
    io.slowPatch = true;
    const auto r = io.check("patch-timeout");
    assert(r.romUs && !r.firmwareUs);
    assert(io.written < 507);
  }
  for (auto val : {0, 255}) {
    FakeIo io;
    for (unsigned i = 7; i < 13; ++i)
      io.third[i] = val;
    const auto r = io.check(val ? "bdaddr-ff" : "bdaddr-zero");
    assert(r.romUs && r.firmwareUs && !r.hasBdAddr);
  }
  {
    FakeIo io;
    io.third[12] = 0x11;
    const auto r = io.check("bdaddr-group");
    assert(r.romUs && r.firmwareUs && !r.hasBdAddr && !io.served);
  }
  assert(validPatch(hcd.data(), hcd.size()));
  assert(!validPatch(nullptr, hcd.size()));
  for (unsigned i = 0; i < hcd.size(); ++i)
    assert(!validPatch(hcd.data(), i));
  for (auto i : {size_t(0), size_t(2), hcd.size() - 1, hcd.size() - 7, hcd.size() - 5}) {
    auto bad = hcd;
    bad[i] ^= 1;
    assert(!validPatch(bad.data(), bad.size()));
  }
  {
    FakeIo io;
    io.serveProbe = true;
    const auto r = io.check(nullptr);
    assert(r.hasBdAddr && r.patched == 508);
  }
  std::puts(
      "PASS: Bluetooth UART9 loopback, reset, H4 framing, 508 HCD ACKs, rollback and ownership masks");
}
