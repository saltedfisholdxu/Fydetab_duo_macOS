// SPDX-License-Identifier: BSD-2-Clause-Patent
// Derived from the Fydetab Duo H4 ROM reader. Only the pinned HCD uses vendor
// commands. No controller identifiers or received packets are logged.
#pragma once
#include <stdint.h>

namespace fydetab_bt {

struct Version {
  uint8_t hci;
  uint16_t revision;
  uint8_t lmp;
  uint16_t manufacturer;
  uint16_t subversion;
};

struct Report {
  Version rom, version;
  uint8_t bdAddr[6];  // HCI byte order
  bool hasBdAddr, lateResetReply;
  uint16_t opcode, patched;
  uint8_t status, lineStatus, modemStatus, resetAttempts;
  uint8_t padsOff, padsOn, padsEnd, hostWake, cts;
  uint32_t loopUs, tx, rx, initExt, pull, offMs;
  uint64_t romUs, firmwareUs;  // Absolute boot times, zero before the stage completes.
};

constexpr uint16_t kReset = 0x0c03, kReadVersion = 0x1001, kReadBdAddr = 0x1009;
constexpr uint16_t kMiniDriver = 0xfc2e, kWriteRam = 0xfc4c, kLaunch = 0xfc4e;
constexpr uint32_t kCommandTimeoutUs = 400000;
constexpr uint32_t kPatchTimeoutUs = 24000000;

inline uint16_t little16(const uint8_t *p) {
  return static_cast<uint16_t>(p[0] | (p[1] << 8));
}

// Require the complete pinned record layout before issuing even the minidriver
// command. The staging script additionally verifies the immutable file digest.
inline bool validPatch(const uint8_t *data, unsigned size) {
  if (!data || size != 80602) return false;
  unsigned pos = 0;
  for (unsigned i = 0; i < 508; ++i) {
    if (size - pos < 3) return false;
    const unsigned n = data[pos + 2];
    const uint16_t op = little16(data + pos);
    pos += 3;
    if (n > size - pos) return false;
    if (i == 507)
      return op == kLaunch && n == 4 && size - pos == 4 &&
             little16(data + pos) == 0xffff && little16(data + pos + 2) == 0xffff;
    if (op != kWriteRam || n <= 4) return false;
    pos += n;
  }
  return false;
}

// HCI transports BD_ADDR least significant octet first. The group bit
// belongs to the first octet in network order, not the first received one.
inline void networkAddress(const uint8_t *hci, uint8_t *network) {
  for (unsigned i = 0; i < 6; ++i) network[i] = hci[5 - i];
}

inline const char *addressError(const uint8_t *hci) {
  uint8_t mac[6];
  networkAddress(hci, mac);
  bool uniform = true;
  for (unsigned i = 1; i < 6; ++i) uniform &= mac[i] == mac[0];
  if (uniform) {
    if (mac[0] == 0) return "bdaddr-zero";
    if (mac[0] == 0xff) return "bdaddr-ff";
    return "bdaddr-uniform";
  }
  if (mac[0] & 1u) return "bdaddr-group";
  // AP6275P reference prefix and known unicast controller defaults.
  // Reject these instead of inventing or writing an identity.
  if (mac[0] == 0 && mac[1] == 0x90 && mac[2] == 0x4c) return "bdaddr-template";
  constexpr uint8_t placeholders[][6] = {
    {0x00, 0x20, 0x70, 0x02, 0xa0, 0},
    {0x20, 0x70, 0x02, 0xa0, 0, 0},
    {0x20, 0x76, 0xa0, 0, 0x56, 0x79},
  };
  for (const auto &value : placeholders) {
    bool same = true;
    for (unsigned i = 0; i < 6; ++i) same &= mac[i] == value[i];
    if (same) return "bdaddr-template";
  }
  return nullptr;
}

// Parse an answer without retransmitting. This also handles the first reset's
// reply if its first byte arrived after the ordinary transaction deadline.
template <class Port>
const char *commandReply(Port &port, uint16_t opcode, Report &r, uint64_t start) {
  // No false re-sync in an unrelated event. Both the time and event budget
  // include the whole transaction, even with a continuously readable UART.
  for (unsigned events = 0; events < 16; ++events) {
    uint8_t header[3], payload[12] = {};
    for (auto &byte : header)
      if (!port.receive(byte, start)) return "rx-failed";
    if (header[0] != 4) return "unexpected-h4-type";
    const unsigned length = header[2];
    for (unsigned i = 0; i < length; ++i) {
      uint8_t byte;
      if (!port.receive(byte, start)) return "rx-failed";
      if (i < sizeof(payload)) payload[i] = byte;
    }
    if (header[1] == 0x10) return "hardware-error";
    if (header[1] == 0x0f) {
      if (length != 4) return "bad-status-length";
      if (little16(payload + 2) == opcode && payload[0]) {
        r.status = payload[0];
        return "command-rejected";
      }
      continue;
    }
    if (header[1] != 0x0e) continue;
    if (length < 3) return "bad-complete-length";
    if (little16(payload + 1) != opcode) continue;
    if (length < 4) return "missing-status";
    r.status = payload[3];
    if (r.status) return "command-failed";
    if (!payload[0]) return "no-command-credit";
    if (opcode == kReadVersion) {
      if (length != sizeof(payload)) return "bad-version-length";
      r.version = {payload[4], little16(payload + 5), payload[7],
                   little16(payload + 8), little16(payload + 10)};
    } else if (opcode == kReadBdAddr) {
      if (length != 10) return "bad-bdaddr-length";
      if (const char *error = addressError(payload + 4)) return error;
      for (unsigned i = 0; i < 6; ++i) r.bdAddr[i] = payload[4 + i];
      r.hasBdAddr = true;
    } else if (length != 4) return "bad-ack-length";
    return nullptr;
  }
  return "event-limit";
}

template <class Port>
const char *command(Port &port, uint16_t opcode, Report &r, const uint8_t *data = nullptr,
                    uint8_t n = 0) {
  // Never retain an older identity across a failed or truncated re-read.
  if (opcode == kReadBdAddr) {
    r.hasBdAddr = false;
    for (auto &byte : r.bdAddr) byte = 0;
  }
  r.opcode = opcode;
  r.status = 0;
  const uint64_t start = port.nowUs();
  const uint8_t request[] = {1, static_cast<uint8_t>(opcode), static_cast<uint8_t>(opcode >> 8), n};
  for (uint8_t byte : request)
    if (!port.send(byte, start)) return "tx-timeout";
  for (unsigned i = 0; i < n; ++i)
    if (!port.send(data[i], start)) return "tx-timeout";
  return commandReply(port, opcode, r, start);
}

// Keep the physical link at 115200 throughout. Patch RAM is volatile and is
// discarded by powering down the BT side on any failed acknowledgement.
template <class Port>
const char *bootController(Port &port, Report &r, const uint8_t *hcd, unsigned size) {
  if (const char *err = command(port, kReadVersion, r)) return err;
  r.rom = r.version;
  r.romUs = port.nowUs();
  if (r.rom.manufacturer != 15 || r.rom.subversion != 0x1111) return "unknown-rom";
  if (!validPatch(hcd, size)) return "invalid-hcd";
  const uint64_t begin = port.nowUs();
  if (const char *err = command(port, kMiniDriver, r)) return err;
  port.io.sleepMs(200);
  for (unsigned pos = 0; pos < size; ++r.patched) {
    if (port.nowUs() - begin >= kPatchTimeoutUs) return "patch-timeout";
    const unsigned n = hcd[pos + 2];
    if (const char *err = command(port, little16(hcd + pos), r, hcd + pos + 3, n))
      return err;
    pos += 3 + n;
  }
  port.io.sleepMs(250);
  if (const char *err = command(port, kReset, r)) return err;
  if (const char *err = command(port, kReadVersion, r)) return err;
  if (r.version.manufacturer != 15 || !r.version.hci) return "post-version";
  r.firmwareUs = port.nowUs();
  return command(port, kReadBdAddr, r);
}
} // namespace fydetab_bt
