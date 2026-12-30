// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host unit tests for FydetabUsb MouseReport descriptor parsing, 1c4f:007c 24-bit Consumer Control
// bitmap decoding, and lock-free SPSC mouse event ring buffer edge preservation.
#include <cassert>
#include <cstdio>
#include <cstdint>

#include "../MouseReport.h"

using namespace fydetabusb;

int main() {
  // 1. Live 247-byte 1c4f:007c If1 HID report descriptor captured on Fydetab Duo FydeOS.
  static const uint8_t kIf1Desc[] = {
    0x06, 0x01, 0x00, 0x09, 0x80, 0xa1, 0x01, 0x85, 0x01, 0x25, 0x01, 0x15, 0x00, 0x75, 0x01, 0x0a,
    0x81, 0x00, 0x0a, 0x82, 0x00, 0x0a, 0x83, 0x00, 0x95, 0x03, 0x81, 0x06, 0x95, 0x05, 0x81, 0x01,
    0xc0, 0x06, 0x0c, 0x00, 0x09, 0x01, 0xa1, 0x01, 0x85, 0x02, 0x25, 0x01, 0x15, 0x00, 0x75, 0x01,
    0x0a, 0xb5, 0x00, 0x0a, 0xb6, 0x00, 0x0a, 0xb7, 0x00, 0x0a, 0xcd, 0x00, 0x0a, 0xe2, 0x00, 0x0a,
    0xa2, 0x00, 0x0a, 0xe9, 0x00, 0x0a, 0xea, 0x00, 0x95, 0x08, 0x81, 0x02, 0x0a, 0x83, 0x01, 0x0a,
    0x8e, 0x01, 0x0a, 0x30, 0x00, 0x0a, 0x40, 0x00, 0x0a, 0x32, 0x02, 0x0a, 0xa2, 0x02, 0x0a, 0x70,
    0x00, 0x0a, 0x6f, 0x00, 0x95, 0x08, 0x81, 0x02, 0x0a, 0x21, 0x02, 0x0a, 0x23, 0x02, 0x0a, 0x24,
    0x02, 0x0a, 0x25, 0x02, 0x0a, 0x26, 0x02, 0x0a, 0x27, 0x02, 0x0a, 0x2a, 0x02, 0x0a, 0x96, 0x01,
    0x95, 0x08, 0x81, 0x02, 0xc0, 0x05, 0x01, 0x09, 0x02, 0xa1, 0x01, 0x85, 0x03, 0x09, 0x01, 0xa1,
    0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x03, 0x15, 0x00, 0x25, 0x01, 0x95, 0x03, 0x75, 0x01, 0x81,
    0x02, 0x95, 0x01, 0x75, 0x05, 0x81, 0x03, 0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x09, 0x38, 0x15,
    0x81, 0x25, 0x7f, 0x75, 0x08, 0x95, 0x03, 0x81, 0x06, 0x05, 0x0c, 0x0a, 0x38, 0x02, 0x95, 0x01,
    0x81, 0x06, 0xc0, 0xc0, 0x06, 0x00, 0xff, 0x09, 0x01, 0xa1, 0x01, 0x85, 0x05, 0x15, 0x00, 0x25,
    0xff, 0x19, 0x01, 0x29, 0x05, 0x75, 0x08, 0x95, 0x05, 0xb1, 0x02, 0xc0, 0x06, 0x00, 0xff, 0x09,
    0x01, 0xa1, 0x01, 0x85, 0x06, 0x15, 0x00, 0x25, 0xff, 0x1a, 0x01, 0x00, 0x2a, 0x0f, 0x04, 0x75,
    0x08, 0x96, 0x0f, 0x04, 0xb1, 0x02, 0xc0,
  };
  static_assert(sizeof(kIf1Desc) == 247, "descriptor size");

  MouseLayout ml;
  assert(parseMouseLayout(kIf1Desc, sizeof(kIf1Desc), &ml));
  assert(ml.valid && ml.hasId && ml.reportId == 3 && ml.length == 6);
  assert(ml.buttons.bit == 0 && ml.buttons.size == 3);
  assert(ml.x.bit == 8 && ml.x.size == 8 && ml.x.sign);
  assert(ml.y.bit == 16 && ml.y.size == 8 && ml.y.sign);
  assert(ml.wheel.bit == 24 && ml.wheel.size == 8 && ml.wheel.sign);

  const uint8_t pktMouse[6] = {0x03, 0x01, 0xfb, 0x07, 0xff, 0x00};
  assert(fieldValue(pktMouse + 1, 5, ml.buttons) == 1);
  assert(fieldValue(pktMouse + 1, 5, ml.x) == -5);
  assert(fieldValue(pktMouse + 1, 5, ml.y) == 7);
  assert(fieldValue(pktMouse + 1, 5, ml.wheel) == -1);

  // 2. Verify 24-bit Consumer Control bitmap (rid=2) and System Control (rid=1).
  const uint8_t sysPwr[2] = {0x01, 0x01};
  const uint8_t sysSlp[2] = {0x01, 0x02};
  const uint8_t sysWake[2] = {0x01, 0x04};
  assert(decodeIf1Consumer(1, sysPwr, 2) == 0x02);
  assert(decodeIf1Consumer(1, sysSlp, 2) == 0x02);
  assert(decodeIf1Consumer(1, sysWake, 2) == 0x00);

  const uint8_t ccVolUp[4] = {0x02, 0x40, 0x00, 0x00};
  const uint8_t ccVolDn[4] = {0x02, 0x80, 0x00, 0x00};
  const uint8_t ccPower[4] = {0x02, 0x00, 0x04, 0x00};
  const uint8_t ccMenu[4]  = {0x02, 0x00, 0x08, 0x00};
  const uint8_t ccHome[4]  = {0x02, 0x00, 0x00, 0x02};
  const uint8_t ccRel[4]   = {0x02, 0x00, 0x00, 0x00};
  assert(decodeIf1Consumer(2, ccVolUp, 4) == 0x04);
  assert(decodeIf1Consumer(2, ccVolDn, 4) == 0x08);
  assert(decodeIf1Consumer(2, ccPower, 4) == 0x02);
  assert(decodeIf1Consumer(2, ccMenu, 4)  == 0x01);
  assert(decodeIf1Consumer(2, ccHome, 4)  == 0x01);
  assert(decodeIf1Consumer(2, ccRel, 4)   == 0x00);

  // 3. Verify SPSC ring buffer preserves rapid press/release edges and reserves headroom for edges.
  volatile uint32_t ring[kMouseRingCap] = {};
  volatile uint32_t head = 0, tail = 0;

  // Rapid 1ms tap: down -> move -> up inside a single 8ms window.
  assert(mouseRingPush(ring, &head, &tail, 1, 0, 0, 0, true));
  assert(mouseRingPush(ring, &head, &tail, 1, 3, -2, 0, false));
  assert(mouseRingPush(ring, &head, &tail, 0, 0, 0, 0, true));

  uint8_t b = 0;
  int8_t dx = 0, dy = 0, wh = 0;
  assert(mouseRingPop(ring, &head, &tail, &b, &dx, &dy, &wh) && b == 1 && dx == 0 && dy == 0);
  assert(mouseRingPop(ring, &head, &tail, &b, &dx, &dy, &wh) && b == 1 && dx == 3 && dy == -2);
  assert(mouseRingPop(ring, &head, &tail, &b, &dx, &dy, &wh) && b == 0 && dx == 0 && dy == 0);
  assert(!mouseRingPop(ring, &head, &tail, &b, &dx, &dy, &wh));

  // Saturation test: fill ring with pure motion; verify 2 slots remain reserved for button press + release edges!
  for (uint32_t i = 0; i < kMouseRingCap - 2; ++i) {
    assert(mouseRingPush(ring, &head, &tail, 0, 1, 0, 0, false));
  }
  assert(!mouseRingPush(ring, &head, &tail, 0, 1, 0, 0, false));  // pure motion rejected at cap-2
  assert(mouseRingPush(ring, &head, &tail, 1, 0, 0, 0, true));    // press edge accepted!
  assert(mouseRingPush(ring, &head, &tail, 0, 0, 0, 0, true));    // release edge accepted!

  uint32_t popped = 0;
  uint8_t lastTwo[2] = {0xff, 0xff};
  while (mouseRingPop(ring, &head, &tail, &b, &dx, &dy, &wh)) {
    if (popped >= kMouseRingCap - 2) lastTwo[popped - (kMouseRingCap - 2)] = b;
    ++popped;
  }
  assert(popped == kMouseRingCap);
  assert(lastTwo[0] == 1 && lastTwo[1] == 0);

  // 4. Verify touchpad rotation tables for both portrait (mouseRot=90, display-rotation=0)
  //    and landscape 90-deg CW (mouseRot=0, 2560x1600), aligned with VOP2 & Himax touch axes.
  //    Docked landscape physical axes:
  //      - Portrait display-rotation=0: +X_disp = Phys-UP, +Y_disp = Phys-RIGHT  => mouseRot=90
  //      - Landscape 90-deg CW (2560x1600): +X_land = Phys-RIGHT, +Y_land = Phys-DOWN => mouseRot=0
  struct RotCase {
    int rot;
    int8_t inDx, inDy;
    int8_t expDx, expDy;
  };
  const RotCase rotTable[] = {
    // mouseRot=90 (portrait 1600x2560, +X_disp=Phys-UP, +Y_disp=Phys-RIGHT)
    {90,  +10,    0,    0,  +10},  // Phys-RIGHT -> +Y_disp
    {90,  -10,    0,    0,  -10},  // Phys-LEFT  -> -Y_disp
    {90,    0,  +10,  -10,    0},  // Phys-DOWN  -> -X_disp
    {90,    0,  -10,  +10,    0},  // Phys-UP    -> +X_disp
    {90,   +6,   -4,   +4,   +6},  // Phys-UP-RIGHT diagonal
    {90,    0, -128, +127,    0},  // int8 -128 saturation -> +127 without overflow
    // mouseRot=0 (landscape 90-deg CW 2560x1600, +X_land=Phys-RIGHT, +Y_land=Phys-DOWN)
    { 0,  +10,    0,  +10,    0},  // Phys-RIGHT -> +X_land
    { 0,  -10,    0,  -10,    0},  // Phys-LEFT  -> -X_land
    { 0,    0,  +10,    0,  +10},  // Phys-DOWN  -> +Y_land
    { 0,    0,  -10,    0,  -10},  // Phys-UP    -> -Y_land
    { 0,   +5,   -7,   +5,   -7},  // Diagonal passthrough
    { 0, -128, -128, -128, -128},  // Unrotated identity preserves bounds
    // 180 & 270 modes + saturation
    {180,  +5,   -7,   -5,   +7},
    {180, -128, -128, +127, +127},
    {270, +10,   +3,   +3,  -10},
    {270, -128,   0,    0, +127},
  };
  for (const auto &tc : rotTable) {
    int8_t rx = 0, ry = 0;
    rotateMouseDelta(tc.rot, tc.inDx, tc.inDy, &rx, &ry);
    assert(rx == tc.expDx && ry == tc.expDy);
  }

  // 5. Verify 64-slot SPSC keyboard ring preserves every press & release (regression test for odd-seq parity drop).
  volatile uint8_t kbdRing[kKbdRingCap][8] = {};
  volatile uint32_t kHead = 0, kTail = 0;
  const uint8_t kUp[8] = {0, 0, 0, 0, 0, 0, 0, 0};
  for (uint8_t ch = 0; ch < 12; ++ch) {
    const uint8_t kDown[8] = {0, 0, static_cast<uint8_t>(0x1e + ch), 0, 0, 0, 0, 0};
    assert(kbdRingPush(kbdRing, &kHead, &kTail, kDown));
    assert(kbdRingPush(kbdRing, &kHead, &kTail, kUp));
  }
  uint8_t out[8] = {};
  for (uint8_t ch = 0; ch < 12; ++ch) {
    assert(kbdRingPop(kbdRing, &kHead, &kTail, out));
    assert(out[2] == static_cast<uint8_t>(0x1e + ch));
    assert(kbdRingPop(kbdRing, &kHead, &kTail, out));
    assert(isKbdAllReleased(out));
  }
  assert(!kbdRingPop(kbdRing, &kHead, &kTail, out));

  // Saturation test: reserve last 2 slots strictly for key-up releases so keys never stick down.
  const uint8_t kA[8] = {0, 0, 0x04, 0, 0, 0, 0, 0};
  for (uint32_t i = 0; i < kKbdRingCap - 2; ++i) {
    assert(kbdRingPush(kbdRing, &kHead, &kTail, kA));
  }
  assert(!kbdRingPush(kbdRing, &kHead, &kTail, kA));
  assert(kbdRingPush(kbdRing, &kHead, &kTail, kUp));
  assert(kbdRingPush(kbdRing, &kHead, &kTail, kUp));
  uint32_t kPopped = 0;
  while (kbdRingPop(kbdRing, &kHead, &kTail, out)) ++kPopped;
  assert(kPopped == kKbdRingCap && isKbdAllReleased(out));

  std::printf("PASS: test-usb-hid-host (247B descriptor, 24-bit Consumer, 90-deg touchpad, 64-slot mouse & kbd rings)\n");
  return 0;
}
