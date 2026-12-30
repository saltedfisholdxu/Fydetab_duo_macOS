// SPDX-License-Identifier: BSD-2-Clause-Patent
// Fydetab Duo AP6275P on RK3588S UART9 M2. One owner for the UART throughout.
#include "FydetabBcm4362.h"
#include "Uart9Probe.h"
#include "FydetabBluetoothTty.h"
// XNU's OSValueObject uses designated kalloc record initializers.
#pragma clang diagnostic push
#if __has_warning("-Wmissing-designated-field-initializers")
#pragma clang diagnostic ignored "-Wmissing-designated-field-initializers"
#endif
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOService.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include <vm/memory_types.h>
#pragma clang diagnostic pop

extern "C" vm_offset_t ml_io_map_unmappable(vm_offset_t, vm_size_t, uint32_t);
extern "C" void ml_io_unmap(vm_offset_t, vm_size_t);
extern "C" kern_return_t kernel_thread_start(thread_continue_t, void *, thread_t *);
extern "C" void thread_deallocate(thread_t);
extern "C" kern_return_t thread_terminate(thread_t);
extern "C" thread_t current_thread(void);

namespace {
using namespace fydetab_bt;
static_assert(sizeof(kBcm4362Hcd) == 80602);

struct BoardIo {
  static constexpr vm_size_t kWindow = 0x1000;
  vm_offset_t bases[BankCount];
  uint64_t mapUs = 0, ttyUs = 0, serviceUs = 0;
  bool stagesPrinted = false;

  // Sample immutable milestone times outside every HCI transaction. A zero
  // time means the stage was never reached. Registration is asynchronous,
  // so the bit is just an immediate observation, not a daemon handshake.
  static unsigned long long ms(uint64_t us) { return us / 1000; }
  void logStages(const Report &r, bool registered) {
    if (stagesPrinted) return;
    stagesPrinted = true;
    printf("fydetab-bt: stages map_ms=%llu rom_ms=%llu firmware_ms=%llu tty_ms=%llu service_ms=%llu registered=%u off_ms=%u\n",
           ms(mapUs), ms(r.romUs), ms(r.firmwareUs), ms(ttyUs), ms(serviceUs), registered ? 1u : 0u, r.offMs);
  }


  uint32_t read(Bank bank, unsigned offset) {
    return *reinterpret_cast<volatile uint32_t *>(bases[bank] + offset);
  }
  void write(Bank bank, unsigned offset, uint32_t value) {
    *reinterpret_cast<volatile uint32_t *>(bases[bank] + offset) = value;
    __asm__ volatile("dsb sy" ::: "memory");
  }
  uint64_t nowUs() {
    uint64_t ns;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000;
  }
  void sleepMs(unsigned ms) { IOSleep(ms); }
  void delayUs(unsigned us) { IODelay(us); }

  using Port = Uart9Probe<BoardIo>;
  static int tx(void *ctx, uint8_t value) { return static_cast<Port *>(ctx)->trySend(value); }
  static int rx(void *ctx, uint8_t *value) { return static_cast<Port *>(ctx)->tryReceive(*value); }

  const char *serve(Port &port) {
    const Report &r = port.report;
    // Stock macOS 27.3 (26C5035r) BlueTool (0x10000e1b4) and bluetoothd
    // (0x10058ed58, 0x1003e4a08) require transport-encoding == 3 for the
    // POSIX UART /dev/cu.BLTH path (1 returns BlueTool error 5). Advertise
    // the controller's own address in network order on both the radio node
    // and /chosen/mac-address-bluetooth0 (volatile IORegistry DT only).
    uint32_t encoding = 3, speed = 115200;
    uint8_t address[6];
    networkAddress(r.bdAddr, address);
    IOService *provider = IOService::getPlatform();
    if (!provider) return "no-platform";
    if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {
      if (!chosen->getProperty("mac-address-bluetooth0"))
        chosen->setProperty("mac-address-bluetooth0", address, sizeof(address));
      chosen->release();
    }
    IOService *radio = new IOService;
    if (!radio) return "radio-alloc";
    if (!radio->init() || !radio->setProperty("device_type", "bluetooth") ||
        !radio->setProperty("transport-encoding", &encoding, sizeof(encoding)) ||
        !radio->setProperty("transport-speed", &speed, sizeof(speed)) ||
        !radio->setProperty("local-mac-address", address, sizeof(address))) {
      radio->release();
      return "radio-init";
    }
    radio->setName("bluetooth");
    if (!radio->attach(provider)) {
      radio->release();
      return "radio-attach";
    }
    if (fyde_bt_tty_start()) {
      radio->detach(provider);
      radio->release();
      return "tty-start";
    }
    ttyUs = nowUs();
    radio->registerService(kIOServiceAsynchronous);
    serviceUs = nowUs();
    logStages(r, (radio->getState() & kIOServiceRegisteredState) != 0);
    printf("fydetab-bt: cu.BLTH ready H4 baud=115200 loop=%uus attempts=%u patched=%u late_ack=%u\n",
           r.loopUs, r.resetAttempts, r.patched, r.lateResetReply ? 1u : 0u);
    uint64_t blocked = 0;
    const char *failure = "tty-line";
    // Only the connected transport is resident. No busy wait for a client.
    // Each tick is limited to 64 bytes each way, with a stalled TX deadline.
    for (;;) {
      const int state = fyde_bt_tty_pump(&port, tx, rx);
      if (state < 0) break;
      if (state == 2) {
        if (!blocked) blocked = nowUs();
        if (nowUs() - blocked > 2000000) { failure = "tty-tx-stall"; break; }
      } else blocked = 0;
      sleepMs(state ? 1 : 100);
    }
    fyde_bt_tty_stop();
    radio->terminate();
    radio->release();
    return failure;
  }
};

void btTransportThread(void *, wait_result_t) {
  BoardIo io = {};
  // The platform is present at thread creation. DEVFS readiness and the
  // handoff of shared pads have not been timed on this board yet.
  constexpr unsigned settleMs = 5000;
  printf("fydetab-bt: worker start_ms=%llu wait_ms=%u\n", BoardIo::ms(io.nowUs()), settleMs);
  IOSleep(settleMs);
  Report r = {};
  const char *error = "map-failed";
  unsigned mapped = 0;
  for (; mapped < BankCount; ++mapped) {
    io.bases[mapped] = ml_io_map_unmappable(kBase[mapped], BoardIo::kWindow, VM_WIMG_IO);
    if (!io.bases[mapped]) break;
  }
  if (mapped == BankCount) {
    io.mapUs = io.nowUs();
    BoardIo::Port port{io, r, kBcm4362Hcd, sizeof(kBcm4362Hcd)};
    error = port.run();
  }
  io.logStages(r, false);
  printf("fydetab-bt: %s map=%u loop=%uus reset=%u op=%#x status=%#x tx=%u rx=%u lsr=%#x msr=%#x late_ack=%u\n",
         error ? error : "offline", mapped, r.loopUs, r.resetAttempts, r.opcode, r.status,
         r.tx, r.rx, r.lineStatus, r.modemStatus, r.lateResetReply ? 1u : 0u);
  printf("fydetab-bt: pads=%x/%x/%x pull=%#x cts=%u hostwake=%u patched=%u valid-address=%u\n",
         r.padsOff, r.padsOn, r.padsEnd, r.pull, r.cts, r.hostWake,
         r.patched, r.hasBdAddr ? 1u : 0u);
  while (mapped) ml_io_unmap(io.bases[--mapped], BoardIo::kWindow);
  thread_terminate(current_thread());
}
} // namespace

extern "C" void fydetab_bluetooth_start(void) {
  char option[8] = {};
  if (!PE_parse_boot_arg_str("fydetab-bt", option, sizeof(option)) ||
      option[0] != '1' || option[1] != 0) return;
  static unsigned started;
  if (__atomic_exchange_n(&started, 1u, __ATOMIC_RELAXED)) return;
  thread_t thread = nullptr;
  if (kernel_thread_start(btTransportThread, nullptr, &thread) == KERN_SUCCESS && thread)
    thread_deallocate(thread);
  else
    printf("fydetab-bt: worker-start-failed\n");
}
