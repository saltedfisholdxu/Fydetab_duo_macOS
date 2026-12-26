#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build RK3588S ArmCpu for Fydetab Duo on macOS 27.3 (arm64e-apple-ios27.0).

Combines:
  - Fydetab Duo / RK3588S SMP patches (non-slot-0 A55 boot core, cpu_ttep/sysreg_restore
    PoC clean before PSCI CPU_ON, optional MMIO SGI fallback, rk3588_smp_trace extern)
  - Dynamic GICD_TYPER SPI-IPI base calculation (safe for any GICv3 distributor INTID count)
Outputs build/armcpu/libArmCpu.a audited with kernel_target.check_object().
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd().resolve() if (Path.cwd() / 'build/xnu').is_dir() else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from kernel_target import TRIPLE, check_object

src_orig = ROOT / 'drivers/ArmCpu/ArmCpu.cpp'
if not src_orig.is_file():
    sys.exit(f'build-fydetab-armcpu: missing {src_orig}')

out = ROOT / 'build/armcpu'
out.mkdir(parents=True, exist_ok=True)
text = src_orig.read_text()


def patch_once(old: str, new: str, label: str) -> None:
    global text
    if new in text:
        return
    count = text.count(old)
    if count != 1:
        sys.exit(f'build-fydetab-armcpu: anchor "{label}" matched {count} times (expected 1)')
    text = text.replace(old, new, 1)


# 1. Boot core need not be logical slot 0 (big Cortex-A76 cores listed before boot A55 in rk3588.dtsi).
patch_once(
    '  for (unsigned id = 1; id < ARMCPU_SMP_SLOTS; id++) {',
    '  // RK3588S: slot 0 can be a secondary when A76 cores are listed before the A55 boot core.\n'
    '  for (unsigned id = 0; id < ARMCPU_SMP_SLOTS; id++) {',
    'boot-cpu-slot',
)

# 2. Declare cpu_ttep, sysreg_restore, and rk3588_smp_trace for RK3588S secondary bring-up.
patch_once(
    'extern "C" kern_return_t thread_terminate (thread_t);',
    'extern "C" kern_return_t thread_terminate (thread_t);\n'
    'extern "C" uint64_t cpu_ttep;\n'
    'extern "C" volatile uint64_t rk3588_smp_trace[];',
    'rk3588-externs',
)

# 3. Dynamic GICD_TYPER SPI-IPI base + MMIO SGI fallback.
patch_once(
    'volatile uint64_t armcpu_ipi_sent = 0;       // SGIs the kernel asked ArmCpu::signalCPU to send\n'
    'volatile uint64_t armcpu_ipi_selftest_sent = 0;',
    'volatile uint64_t armcpu_ipi_sent = 0;       // SGIs the kernel asked ArmCpu::signalCPU to send\n'
    'volatile uint32_t armcpu_spi_ipi_base = 0;   // Top 16 SPIs of GICD\n'
    'volatile uint64_t armcpu_ipi_selftest_sent = 0;',
    'spi-ipi-base-var',
)

patch_once(
    "static const uint32_t kIpiSpiBase = 1004;   // INTIDs 1004..1019 stand for 'IPI to logical core 0..15'\n"
    "static_assert (kIpiSpiBase + ARMCPU_SMP_SLOTS <= 1020 && (kIpiSpiBase / 32) == ((kIpiSpiBase + ARMCPU_SMP_SLOTS - 1) / 32),\n"
    '               "SPI IPI range must stay within one GICD word and below special INTID 1020");',
    '// Software-pended SPIs [armcpu_spi_ipi_base .. +ARMCPU_SMP_SLOTS-1].',
    'spi-ipi-base-assert',
)

patch_once(
    'static void spiIpiConfigure (uintptr_t dist, uint32_t core, uint64_t aff)\n'
    '{\n'
    '  const uint32_t id = kIpiSpiBase + core;',
    'static void spiIpiConfigure (uintptr_t dist, uint32_t core, uint64_t aff)\n'
    '{\n'
    '  const uint32_t base = armcpu_spi_ipi_base;\n'
    '  if (base == 0) { return; }\n'
    '  const uint32_t id = base + core;',
    'spi-ipi-configure',
)

patch_once(
    'static void configureBootSpiIpis (uintptr_t dist)\n'
    '{\n'
    '  const ml_topology_info_t *topology = ml_get_topology_info ();\n'
    '  uint32_t mask = 0;\n'
    '  for (unsigned i = 0; i < topology->num_cpus; ++i) {\n'
    '    const int core = ml_get_cpu_number (topology->cpus[i].phys_id);\n'
    '    if (core >= 0 && core < ARMCPU_SMP_SLOTS) { mask |= 1U << ((kIpiSpiBase + static_cast<unsigned> (core)) % 32); }\n'
    '  }\n'
    '  const unsigned word = (kIpiSpiBase / 32) * 4;',
    'static void configureBootSpiIpis (uintptr_t dist)\n'
    '{\n'
    '  const uint32_t base = armcpu_spi_ipi_base;\n'
    '  if (base == 0) { return; }\n'
    '  const ml_topology_info_t *topology = ml_get_topology_info ();\n'
    '  uint32_t mask = 0;\n'
    '  for (unsigned i = 0; i < topology->num_cpus; ++i) {\n'
    '    const int core = ml_get_cpu_number (topology->cpus[i].phys_id);\n'
    '    if (core >= 0 && core < ARMCPU_SMP_SLOTS) { mask |= 1U << ((base + static_cast<unsigned> (core)) % 32); }\n'
    '  }\n'
    '  const unsigned word = (base / 32) * 4;',
    'spi-ipi-boot-cfg',
)

patch_once(
    'static void spiIpiSend (uintptr_t dist, uint32_t core)\n'
    '{\n'
    '  const uint32_t id = kIpiSpiBase + core;',
    'static void spiIpiSend (uintptr_t dist, uint32_t core)\n'
    '{\n'
    '  const uint32_t base = armcpu_spi_ipi_base;\n'
    '  if (base == 0) { return; }\n'
    '  const uint32_t id = base + core;',
    'spi-ipi-send',
)

patch_once(
    '  unsigned interrupts = ((read32 (dist, 4) & 31) + 1) * 32;\n'
    '  for (unsigned id = 32; id < interrupts && id < 1020; id += 32) {',
    '  unsigned interrupts = ((read32 (dist, 4) & 31) + 1) * 32;\n'
    '  unsigned capped = interrupts > 1020 ? 1020 : interrupts;\n'
    '  armcpu_spi_ipi_base = capped >= 1020 ? 1004U : (capped >= 48 ? capped - 16U : 0U);\n'
    '  for (unsigned id = 32; id < interrupts && id < 1020; id += 32) {',
    'spi-ipi-typer',
)

patch_once(
    '    } else if (gSpiIpi && (id & 0xffffff) >= kIpiSpiBase && (id & 0xffffff) < kIpiSpiBase + ARMCPU_SMP_SLOTS) {',
    '    } else if (gSpiIpi && armcpu_spi_ipi_base != 0 && (id & 0xffffff) >= armcpu_spi_ipi_base && (id & 0xffffff) < armcpu_spi_ipi_base + ARMCPU_SMP_SLOTS) {',
    'spi-ipi-irq-match',
)

patch_once(
    'static bool gSelfIpi = false;               // boot-arg armcpu-self-ipi=1: every core sends itself SGI 0 from initCPU',
    'static bool gSelfIpi = false;               // boot-arg armcpu-self-ipi=1: every core sends itself SGI 0 from initCPU\n'
    'static bool gMmioSgi = false;\n'
    'volatile uint32_t armcpu_core_sgi_sent[ARMCPU_SMP_SLOTS];',
    'mmio-sgi-vars',
)

patch_once(
    '  gSpiIpi = spiIpi == 1;',
    '  gSpiIpi = spiIpi == 1;\n'
    '  unsigned mmioSgi = 0;\n'
    '  PE_parse_boot_argn ("armcpu-mmio-sgi", &mmioSgi, sizeof (mmioSgi));\n'
    '  gMmioSgi = mmioSgi == 1;',
    'mmio-sgi-bootarg',
)

patch_once(
    '  if (gSpiIpi) {\n'
    '    spiIpiSend (gDist, peer->logicalId & ARMCPU_SMP_SLOT_MASK);\n'
    '  } else {',
    '  __atomic_fetch_add (&armcpu_core_sgi_sent[peer->logicalId & ARMCPU_SMP_SLOT_MASK], 1U, __ATOMIC_RELAXED);\n'
    '  if (gMmioSgi && peer->redist != 0) {\n'
    '    __asm__ volatile ("dsb ishst" ::: "memory");\n'
    '    write32 (peer->redist + 0x10000, 0x200, 1U);\n'
    '    __asm__ volatile ("dsb sy" ::: "memory");\n'
    '  } else if (gSpiIpi) {\n'
    '    spiIpiSend (gDist, peer->logicalId & ARMCPU_SMP_SLOT_MASK);\n'
    '  } else {',
    'mmio-sgi-send',
)

# 4. Clean cpu_ttep and sysreg_restore to PoC before PSCI CPU_ON (secondary starts with MMU/caches off).
patch_once(
    '  cleanToMemory (const_boot_args, 0x1000);\n'
    '  armcpu_smp_step[logicalId] = 4;',
    '  cleanToMemory (const_boot_args, 0x1000);\n'
    '  unsigned cleanData = 1;\n'
    '  PE_parse_boot_argn ("armcpu-clean-reset-data", &cleanData, sizeof (cleanData));\n'
    '  if (cleanData) {\n'
    '    cleanToMemory (&cpu_ttep, sizeof (cpu_ttep));\n'
    '  }\n'
    '  armcpu_smp_step[logicalId] = 4;',
    'startcpu-clean-reset-data',
)

# 5. Set CPU number & initial state BEFORE ml_processor_register() (which on xnu-12377 immediately
#    boots the secondary core via processor_boot() -> initCPU(true)), avoiding post-boot state clobber.
patch_once(
    '  perfmon_interrupt_handler_func pmi = nullptr;\n'
    '  kern_return_t status = ml_processor_register (&info, &machProcessor, &ipi_handler, &pmi);\n'
    '  if (status != KERN_SUCCESS) { armcpu_smp_fail[logicalId] = 4; return false; }\n'
    '  setCPUNumber (info.log_id);\n'
    '  armcpu_smp_step[logicalId] = 2;\n'
    '  setCPUState (kIOCPUStateUninitalized);',
    '  setCPUNumber (info.log_id);\n'
    '  armcpu_smp_step[logicalId] = 2;\n'
    '  setCPUState (kIOCPUStateUninitalized);\n'
    '  perfmon_interrupt_handler_func pmi = nullptr;\n'
    '  kern_return_t status = ml_processor_register (&info, &machProcessor, &ipi_handler, &pmi);\n'
    '  if (status != KERN_SUCCESS) { armcpu_smp_fail[logicalId] = 4; return false; }',
    'finish-secondary-order',
)

staged = out / 'ArmCpu.cpp'
staged.write_text(text)

recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
record = json.loads(recipe.read_text().strip().rstrip(','))
destination = out / 'ArmCpu.o'
arguments = record['arguments']
command = []
index = 0
while index < len(arguments):
    value = arguments[index]
    if value == record['file']:
        command.append(str(staged))
    elif value in ('-o', '-MF', '-MT', '-MJ'):
        if value == '-o':
            command.extend(['-o', str(destination)])
        index += 1
    elif value == '-Xclang' and index + 1 < len(arguments) and arguments[index + 1].startswith('-W'):
        index += 1
    elif not value.startswith('-W') and value not in ('-MD', '-MP'):
        command.append(value)
    index += 1

command.extend([
    '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
    '-Wno-c99-designator', '-Wno-reorder-init-list',
    '-Wno-deprecated-enum-enum-conversion', '-Wno-unnecessary-virtual-specifier',
    '-Wno-error=unknown-warning-option',
    '-I', str(src_orig.parent),
    '-I', str(ROOT / '.cache/xnu-work/osfmk'),
])
(out / 'compile-command.json').write_text(json.dumps(command, indent=2) + '\n')
result = subprocess.run(command, cwd=record['directory'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
(out / 'compile.log').write_text(result.stdout)
if result.returncode:
    raise SystemExit(result.stdout[-4000:])
check_object(destination.read_bytes(), 'ArmCpu')

ar = shutil.which('llvm-ar') or '/opt/unixnu-linux/llvm/bin/llvm-ar'
archive = out / 'libArmCpu.a'
archive.unlink(missing_ok=True)
subprocess.run([ar, 'rcs', str(archive), str(destination)], check=True)
print(f'ArmCpu (Fydetab Duo RK3588S): -Werror build and {TRIPLE} audit passed -> {archive}')
