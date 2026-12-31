# Fydetab Duo macOS 27.3 (UniXNU / RK3588S)

Standalone board package for running **macOS 27.3 (`26C5035r`, `Mac17,11`, `xnu-12377.121.6`, `arm64e`)** on the **Fyde Innovations Fydetab Duo** (Rockchip RK3588S, 4× Cortex-A76 + 4× Cortex-A55, ARMv8.2-A without hardware `FEAT_PAuth`, 8 GiB LPDDR4X, 12.35" 1600×2560 CSOT MIPI DSI0+DSC display).

> [!CAUTION]
> Keep the internal eMMC disabled. The removable SD card must report `SD` before the flasher opens it. The macOS data installer targets partition 5. Updating the shared ESP replaces partition 2. Preserve iPadOS data on partition 3 and the log ring on partition 4.

## Hardware status

[Boot 19.14](docs/boot19-14-desktop.md) passed host checks and initial hardware verification on `boot-86`.

- Power adapter plug-in switches the macOS Battery settings and menu bar indicator (`Charging: 61%`, `11191 -> 11668 mV`), hardware volume buttons drive live CoreAudio volume (`937 -> 0 -> 125/1000`), two-finger scrolling works in Finder (`boot-85` `gestures=0xf`), the unlocked landscape wallpaper fits properly, and Weather displays normally.
- Kernel `PWM14` brightness probe reads the UEFI initial level (`brightness=79%`), while manual 10%–100% control is exposed under the `Fydetab` menu bar submenu (`Battery & Brightness`); the native macOS System Settings display brightness slider remains disabled. Speaker audio playback was not audibly tested in the office session.
- Open items: Wi-Fi auto-reconnect across reboots (manual join still required after each boot), native display brightness integration, desktop widget content, lock-screen wallpaper stretch, and `sync` overhead (`~9.4 ms` median) in landscape CW90 scanout. Entry 3 retains portrait scanout.
- Ctrl+C interrupts jobs in both terminals. Boot 19.11 recorded Shift reaching HID. Actual uppercase and punctuation output remains unconfirmed.
- For a normal desktop test on an existing dual-boot installation, use **4 · Desktop Log**. Avoid **6 · Reset Data**. The boot numbers in the notes identify build iterations. Log sequence numbers are shared with iPadOS.

## Architecture Highlights

- **3-Tier Software PAC (`HAS_SW_PAC`) for ARMv8.2-A**:
  - **Tier 1 (Offline)**: `scripts/rewrite-arm64e-pac.py` rewrites `kernel.macho` (`MH_FILESET`) offline (`PAC*/AUT*/XPAC*`, `BLRAA/B`, `BRAA/B`, `RETAA/B`, `LDRAA/B`) and `scripts/seal-fileset-fips-hmacs.py` re-seals `com.apple.kec.corecrypto` `__fips_hmacs`.
  - **Tier 2 (Runtime Userspace Patcher)**: `package/SwPac/PipaSwPacPatcher.cpp` (`sw-pac=canonical sw-pac-rewrite=1 sw-pac-cs-relax=1 cs-lazy=1`) patches userspace PAC instructions in-place once in RAM via `AT S1E0R` + `pmap_valid_page` + `phystokv` + atomic CAS + PoU I-cache sync. Apple's `OS`, `SystemOS`, and `App` APFS images stay 100% unmodified and SHA-256 verified.
  - **Tier 3 (Synchronous Trap Emulator)**: `package/SwPac/PipaSwPac.cpp` emulates remaining ARMv8.3/v8.4+ traps (`LDRAA/B`, `FJCVTZS`, `FCMA`, `FlagM`, `SHA3/SHA512`, `DIT`/`SSBS`).
- **8 GiB Split-Bank RAM Adoption (~6.45 GiB Usable)**:
  - Adopts lower-bank RAM (`0x40000000..0xE6189000`) alongside the 4 GiB upper bank (`0x100000000..0x200000000`) via `owned_memory_outside_ranges = 64` while keeping `0x62000000..0x62200000` reserved for 32-bit OHCI and DW-MSHC IDMAC DMA pools.
- **RK3588S & Fydetab Duo Drivers**:
  - **Storage (`package/Rk3588Sdmmc`)**: 4-bit 50 MHz High-Speed DW-MSHC with 32-bit IDMAC DMA, dual hardware-enforced write windows (`macos_userdata` persistent Data store + `fydelog` `FYDELOG2` kernel ring log), 3-window `SHNGROOT` (`OS`, `SystemOS`, `App`), and `NativeRamBlock` 64 GiB persistent macOS Data volume.
  - **Display (`package/LegacyDisplayProbe.cpp`)**: `26C5035r` `IOMobileFramebufferLegacy` (483 vtable slots) + `NativeGOPPresenter` + QuartzCore 8-bit BGRX scanout fixup (`ca-fb-8bit=1`) at 1600×2560 60 Hz (244 PPI).
  - **Input (`package/FydetabUsb`, `package/FydetabPower`, `package/FydetabHid`)**: Magnetic folio keyboard + touchpad (OHCI `0xFC8C0000` → `GL852G` → `1c4f:007c`), Himax `HX83121A` I2C4 touchscreen (`1600×2560`), and SARADC ch1 hardware volume keys (`Vol+`/`Vol-`, pressing both triggers `Option+Cmd+F5` Accessibility Keyboard).
  - **System Services**: `SoftwareAES` (`26C5035r` 285-slot `IOAESAccelerator` unblocking `AppleImage4`), `AppleKeyStoreState` software keybag, `FydetabEthernet` (`en0` `IOBuiltin=true` unblocking `IOTimeSyncClockManager`/`WindowServer`), `HYM8563` RTC, `SBS` smart battery, `RK806` SPI2 `DEV_OFF` + 6s halt watchdog, `ES8323`/`I2S0` audio service, and `Rk3588Dvfs` CPU DVFS.

## Dual-Boot 256 GiB microSD Partition Map

Partition 5 occupies the free tail of the existing iPadOS card. Both systems use the ESP and log ring.

| Part | Name | LBA Range (512 B) | Size | Purpose |
|------|------|-------------------|------|---------|
| — | SPL | `64..2047` | 992 KiB | Rockchip `idblock.bin` |
| 1 | `uboot` | `2048..18431` | 8 MiB | `uefi-fydetabduo` FIT + NV store |
| 2 | `ESP` | `20480..544767` | 256 MiB | FAT32 DarwinBoot payloads (`Payloads/` + `Payloads-macos27/`) |
| 3 | `userdata` | `544768..134762495` | 64 GiB | Existing iPadOS 17.7.11 (**untouched**) |
| 4 | `fydelog` | `134762496..135811071` | 512 MiB | Shared `FYDELOG2` persistent kernel ring log |
| 5 | `macos_userdata` | `136314880..346030079` | 100 GiB | macOS 27.3 `SHNGROOT` (`OS`+`SystemOS`+`App`) + 64 GiB persistent `Data` |

## Build & Verification Workflow

### 1. Host Unit Tests & Guardrails

Use Python 3.11 or newer for `tomllib`. Keep all proprietary inputs in local storage outside Git. Set `IPADOS_REPO` to the iPadOS checkout as seen by each build host. The firmware directory defaults to `.cache/firmware` in that checkout. Use `FYDETAB_MALI_CSFFW` and `FYDETAB_FW_DIR` for separate firmware locations.

Prepare [the shared translator, Metal bridge and PanVK sources](docs/m2v-replay.md) before running the full suite. Rust tests require the bridge lockfile and a populated Cargo cache. Some tests use macOS IOSurface services.


```bash
bash scripts/run-host-tests.sh
```

### 2. Kernel Build (Ubuntu 24.04 with `/opt/unixnu-linux` toolchain)
```bash
bash scripts/build-fydetab-macos-kernel.sh
```
Produces prelinked `kernel.macho`, Tier-1 de-PAC'd `kernel.swpac.macho`, and re-sealed `corecrypto` FIPS HMACs.

### 3. Userdata, Data Seed, Bootshim & 4-Gate ESP
```bash
# 1. Build SHNGROOT userdata (OS + SystemOS + App) from UniversalMac_27.3_26C5035r_Restore.ipsw
"$UNIXNU/unixnu" build userdata -D "$PWD" --out "$OUT" --ipsw "$IPSW"

# 2. Build the 64 GiB Data seed. Supply a private local account at build time.
python3 scripts/make-macos-data-seed-linux.py \
  --gib 64 --volume-uuid F7DE2700-3588-4DAC-9A01-000026C5035F \
  --template-from "$OUT/fydetabduo/macos-27.3-26C5035r/fydetabduo_macos/userdata/userdata-root.img" \
  --user "${LOCAL_ADMIN:?Set LOCAL_ADMIN}:${LOCAL_PASSWORD:?Set LOCAL_PASSWORD}" --timezone Asia/Shanghai --keyboard-type 124-7247-0=40 \
  --apfsprogs-dir "$CACHE/apfsprogs" --unixnu-dir "$UNIXNU" --sparse-tmp-dir /tmp --overwrite \
  "$CACHE/macos-data-64g.dbr"

# 3. With the bridge and ICD built, assemble Metal, audio, desktop tools and bootshim
python3 scripts/build-macos-metal-and-addon.py --ipsw "$IPSW" --unixnu "$UNIXNU" --out-dir "$CACHE/bootshim"

# 4. Package 256 MiB standalone ESP + additive dual-boot bundle (4 hard verification gates)
bash scripts/pack-fydetab-macos-esp.sh --publish
```

> [!NOTE]
> The seed skips Setup Assistant, uses the Asia/Shanghai time zone and registers the folio as an ANSI keyboard. The supplied local account is an administrator (UID 501). Keep account details and the generated Data image private. The seed tool receives the account through a command-line argument, so run it on a trusted build host.

### 4. Update an existing dual-boot installation

The macOS packager publishes its payload directory and menu fragment. Run the iPadOS board's `pack-fydetabduo-esp.sh --publish` with the matching macOS directory to verify and merge both systems. Check the current dual-boot manifest and verify the complete download before using a trusted LAN server's `/esp` helper. This updates only the shared ESP. Initial macOS data installation is a separate operation. See the [partition map](#dual-boot-256-gib-microsd-partition-map) before provisioning a new card.

### Initial installation only

The separate macOS installer uses a trusted host serving the standalone artifacts on port 18766. Its `userdata` mode provisions partition 5 and its `dualboot` mode adds macOS to the ESP. Run these steps only when provisioning an appropriate card. Do not run `userdata` for routine updates.

```bash
host="${HOST_IP:?Set HOST_IP}:18766"
curl -fsSL "http://$host/fydeos-lan-flash-macos.sh" | sudo bash -s -- "http://$host" userdata
curl -fsSL "http://$host/fydeos-lan-flash-macos.sh" | sudo bash -s -- "http://$host" dualboot
```

## Device notes

- [Login and kernel stack recovery](docs/boot13-login-stack.md)
- [Desktop memory pressure](docs/boot15-desktop-memory.md)
- [Graphics stalls](docs/boot18-desktop-stall.md)
- [Wireless and desktop integration](docs/boot19-desktop-wireless.md)
- [Boot 19.8 test procedure and open issues](docs/boot19-8-desktop.md)
- [Boot 19.9 terminal and widget checks](docs/boot19-9-desktop.md)
- [Boot 19.10 Control delivery and Weather diagnostics](docs/boot19-10-desktop.md)
- [Boot 19.11 Shift, rotation, Weather and shutdown](docs/boot19-11-desktop.md)
- [Boot 19.12 Landscape scanout and widget follow-up](docs/boot19-12-desktop.md)
- [Boot 19.13 Landscape performance, gestures, login wallpaper and widgets](docs/boot19-13-desktop.md)
- [Boot 19.14 Battery status, panel brightness and stereo speaker test](docs/boot19-14-desktop.md)
