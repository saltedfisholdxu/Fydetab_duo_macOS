# AGENTS.md — Contributor & AI Agent Guardrails for Fydetab Duo macOS 27.3

## Hard Safety Rules (Non-Negotiable)

1. **Zero-Brick eMMC Redline**: NEVER touch `/dev/mmcblk0` (internal 256 GiB eMMC hosting FydeOS). Keep `&emmc { status = "disabled"; };` in `dts/fydetabduo.dts`. Every microSD flasher MUST verify `/sys/block/mmcblk1/device/type == "SD"` before opening `/dev/mmcblk1`.
2. **Preserve iPadOS Part 3 `userdata`**: macOS 27.3 lives exclusively in microSD **Part 5 (`macos_userdata`, LBA `136314880..346030079`)**. Never overwrite Part 3 (`userdata`, LBA `544768..134762495`).
3. **Never Commit Proprietary Binaries or Large Files**: Never track Apple IPSWs, kernelcaches, firmware blobs, `.img`, `.dbr`, `.macho`, `.addon`, `.bundle`, or upstream checkouts under `refs/` in git.
4. **Darwin Mach-O Inline Assembly Rule**: The kernel target uses the Darwin Mach-O assembler where `;` starts a comment. Always separate inline asm instructions with `\n\t`, never `;`. Verified by `scripts/run-host-tests.sh` and `scripts/build-fydetab-macos-kernel.sh`.
5. **ADT Interrupt Rule**: Never add `interrupts = <...>` properties to exported nodes in `dts/fydetabduo.dts`.
6. **1000-Byte Kernel Command Line Limit**: Keep `board.toml` default `kernel_args` strictly below 880 bytes so `data-reset=1` / safe-mode boot variants stay under DarwinBoot's 1000-byte limit.
7. **Always Package ESP via 4-Gate `scripts/pack-fydetab-macos-esp.sh`**: Never run bare `./unixnu build payload` directly; always pass the Tier-1 de-PAC'd + FIPS-sealed `kernel.swpac.macho`, `macos-owner-trust.bundle`, `macos-bootshim.addon`, and `macos-data-64g.dbr` through all 4 verification gates.
8. **External Volume Ejection Order**: Always detach `/Volumes/FydetabMacOSWork` (via `eject-macos-work.sh`) and any other sparsebundles BEFORE ejecting `/Volumes/XW-Data`.

## Key Engineering Facts

- **Target OS**: `macos-27.3-26C5035r` (`Mac17,11`, `xnu-12377.121.6`, `arm64e`, 4 KiB pages, `HAS_SW_PAC=1`).
- **SoC**: Rockchip RK3588S (4× Cortex-A76 + 4× Cortex-A55, ARMv8.2-A with native 24 MHz `CNTFRQ_EL0` and hardware `FEAT_LRCPC`, no hardware `FEAT_PAuth`).
- **32-Bit DMA Pools**: `0x62000000..0x62200000` is reserved via `owned_memory_outside_reserved = ["0x62000000:0x200000"]` (OHCI at `0x62000000`, DW-MSHC IDMAC at `0x62100000`).
- **Dual SDMMC Write Windows**: `SdmmcHost` enforces two independent write windows (`setWriteRange` for `macos_userdata` persistent Data store tail; `setAuxWriteRange` for Part 4 `fydelog`), preventing any accidental write to `SHNGROOT`, GPT, or iPadOS Part 3.
- **Data Volume UUID**: Fixed in `configs/fydetabduo_macos_defconfig` (`F7DE2700-3588-4DAC-9A01-000026C5035F`) and matched by `macos-data-64g.dbr` (`--volume-uuid`).

## Quick Test & Build Commands

```bash
# Host unit tests & static guardrails
bash scripts/run-host-tests.sh

# Full arm64e kernel + prelink + Tier-1 de-PAC + corecrypto FIPS HMAC seal (inside Ubuntu build VM)
bash scripts/build-fydetab-macos-kernel.sh

# Bootshim + owner TrustCache (macOS host)
python3 scripts/build-macos-bootshim-and-trust.py --ipsw "$IPSW" --unixnu "$UNIXNU" --out-dir "$CACHE/bootshim"

# 4-gate ESP + dual-boot bundle packaging (macOS host)
bash scripts/pack-fydetab-macos-esp.sh --publish
```
