# Rebuilding the macOS Metal sources

The bridge consumes a **prepared** metal2vulkan (m2v) checkout shared with
iPadOS. The macOS patches in `patches/malimetal/` have two separate targets.
Applying them all to upstream m2v would miss the shared changes and put the
frontend patches in the wrong repository.

## Source revisions used for the replay

| Input | Revision | Purpose |
| --- | --- | --- |
| `steelbrain/metal2vulkan` | `720ef1ce9ae2a2068999a8675717418b9416283e` | Rust workspace |
| `UniXNU/AdrenoMetal` | `d6ca6557039cf9e0c3a1d1a58c560f2e55e8e9bb` | Historical m2v patch set |
| `Ken-u/MaliMetal` | `ed4d549635fe993e3a24c85a63727399521c3ef6` | Pool sizing, YCbCr, frontend and Mesa patches |
| `saltedfisholdxu/Fydetab_duo_iPadOS` | `cbb558ae463e9585f3dc739474566ea6f004d57ade8fe5f9f002df764a5f177b` | Board patches under `UniXNU-fydetabduo/patches/malimetal/` |
| `UniXNU/UniXNU` | `ccd2dc1b4e25d518e007812f39ce375164c8cebe` | macOS checkout with `drivers/AdrenoMetal` at `a28c12ee2abee7ad6297c43f54a2629a6c3c33d1` |

Keep the macOS AdrenoMetal submodule at its pinned revision. Read the 37
historical patches from the **d6ca655** Git object. A shallow checkout may
lack that object. The iPadOS board revision uses a 64-digit Git object ID.

## Prepare the shared translator

1. Use an isolated, disposable m2v checkout at the revision above. Keep its
   Git metadata so the bridge can read `HEAD`. The reference build used
   non-cone sparse checkout with these patterns.

   ```text
   /Cargo.toml
   /Cargo.lock
   /crates/metal2vulkan/
   /crates/metal2vulkan-runtime/
   /crates/metal2vulkan-air/
   /crates/metal2vulkan-ir/
   /crates/metal2vulkan-spirv/
   /crates/metal2vulkan-wgsl/
   /crates/metal2vulkan-*/Cargo.toml
   /crates/metal2vulkan-*/src/
   /crates/metal2vulkan-validation/fixtures/public/examples/runtime_examples.ll
   /crates/metal2vulkan-validation/fixtures/public/kernel_function_constant_gate_fold.ll
   ```

2. Follow `Ken-u/MaliMetal/metal-plugin/m2v-patches/apply.sh` on the disposable
   checkout only. **The script restores tracked files and deletes untracked
   files before applying patches.** Its `UP` must resolve to the AdrenoMetal
   repository and `REV` to the historical revision. In order, it applies
   AdrenoMetal `bridge/patches/0001…0037` in filename order, reduces the
   runtime's pooled block limit from 64 to 8 MiB, then applies MaliMetal
   `metal-plugin/m2v-patches/0100` and `0101` for YCbCr.
3. Apply the following **iPadOS board** patches to m2v in order using
   `git apply`. This is the board stage of
   `UniXNU-fydetabduo/scripts/malimetal/build-bridge.sh`.

   - `0003-disable-tile-reach-capture-on-panvk.patch`
   - `0004-apple-8mb-compiler-thread-stack.patch`
   - `0008-tile-rotated-bgra-copies.patch`
   - `0009-coalesce-packed-staging-writeback.patch`
   - `0010-document-mipmap-precision-fallback.patch` only when
     `docs/API.md` exists in a full checkout.

4. Set `M2V` to this prepared checkout. Preserve the two new Rust files
   under `crates/metal2vulkan-runtime/src/`. AdrenoMetal 0013 creates
   `tests/refuse_rebinds.rs` and MaliMetal 0100 creates `ycbcr_memo.rs`.
   A plain `git diff` omits both. The sparse replay started with 2,300
   files and produced 73 modified files plus these two additions. All
   2,302 files matched the shared checkout by SHA-256 and file mode.

## Stage the macOS bridge and plugin

- Set `FYDETAB_MACOS_WORK` to the work root, `MALIMETAL_ROOT` to the
  pinned MaliMetal checkout and `LLVM_AS` to the LLVM assembler. Use an
  Apple Silicon macOS host with the macOS SDK, Rust 1.98.0 and `rust-src`.
  The scripts expect an external `refs/` and a writable `cache/` under the
  work root.
- `scripts/build-macos-bridge.sh` calls `scripts/stage_macos_metal.py`.
  The staging helper copies six files from MaliMetal's `metal-plugin/` and
  applies macOS **0001, 0002, 0004, 0005, 0011** for texture swizzling,
  external functions, device OOM log throttling, specialized names and
  a single Weather render retry for missing function constants. Patch
  0011 belongs to the frontend. The plugin stages the same ABI.
- The bridge copies `Cargo.toml` and `crates/` into a private directory.
  There it applies macOS **0006, 0007, 0008, 0009, 0010** for private
  aliases, compiler throttling and pipeline feedback, progress reporting,
  linked displacement and private render targets. Leave the shared tree
  untouched. Keep fat LTO, one codegen unit, the 8 MiB compiler stack,
  the TileReach guard and the `-rcpc2` target-feature setting.
- Build the bridge before the Rust host tests. The alias, allowlist and
  target replay tests read `cache/malimetal/bridge-out/Cargo.lock` and use
  cached Cargo dependencies. The lockfile is a build input outside this
  repository. Its reference SHA-256 was
  `f1b3dbafcd6b0577cd8a5786cbae81b290467e76cb0ccf3e0fa99dd90298049b`.
  Keep the default bridge output location for those tests.
- For PanVK, start with AOSP `external/mesa3d` 26.1.0-devel (`875160ed`).
  Apply MaliMetal `mesa-patches/0001…0012` to a disposable copy, followed
  by **iPadOS** 0005 and 0007. Supply this prepared tree as `MESA_SRC` and
  the iPadOS repository as `IPADOS_REPO`. The macOS
  `scripts/build-macos-panvk.sh` stages the Darwin DRM shim with iPadOS
  0006 and uses the Linux ARM64 tools `mesa_clc`, `panfrost_compile` and
  `vtn_bindgen2` via the `unixnu-build` VM. Set `HOST_BIN_LINUX` to their
  directory as seen by the VM.
- After building the bridge and PanVK, `scripts/build-macos-metal-and-addon.py`
  stages the frontend again and applies the **iPadOS**
  `0001-flush-readonly-iosurface-and-nocopy-buffers.patch` via
  `--patch-0001`. Provide matching `--malimetal`, `--unixnu`, `--bridge`,
  `--icd`, `--mesa-include` and the local 26C5035r restore image via
  `--ipsw`. Reserve a disposable directory for `--work-dir` because the
  script replaces its contents. Keep source checkouts and generated
  binaries outside this repository.

## Replay check

The five private m2v patches applied with zero fuzz and zero offsets,
changing 16 files. The bridge script computed the following source IDs
for the sparse layout. The ID includes the m2v commit and file hashes
under `crates/` plus `Cargo.toml`. Additional files can change it.

| Last macOS patch | `RUNTIME_ID` |
| --- | --- |
| 0009 | `9157c18b209a4ef74e1fd15d9331a959` |
| 0010 | `0dc950f0d5f77d5c34914460a4d70238` |

The 0010 ID also appears in the reference `libnative_metal_bridge.a`.
After building the bridge, run `python3 -B scripts/test-metal-target-replay.py`
from the repository root to exercise the allocator offline with simulated
Vulkan calls. Source replay and allocator tests cannot establish display
performance on hardware.
