# Boot #17 性能解堵、触屏坐标对齐、菜单栏/沙盒与 usermanagerd 修复

用户于 2026-12-28 16:02:46（Asia/Shanghai，UTC+8）反馈 Boot #16 第 4 项（`boot-55.log`，14:04:14 启动至 +222s 强制关机）：渲染速度明显变快，但触屏方向翻转（往左点光标往右跑）、系统仍卡顿（点击 Finder 卡死/疑似崩溃）、顶部苹果菜单栏未出现、壁纸全黑、Dock 仍有约 9 个白块图标。

## 实机证据与待验证的解释（基于 `boot-55.log`、实机照片与 26C5035r 二进制分析）

1. **Boot #16 生效部分**：38 MiB 分配失败与 Device OOM 归零，WindowServer 零重启、零 panic，`val=1632/0`（平均 14–15 ms），`custom_fn` 链接报错归零。
2. **5 核 100% 烧核（3042 mW / 71.1°C）与 12 秒冻屏**：
   - `board.toml` 使用 `cpumask=31`（仅上线 4×A76 + 1×A55，3 颗 A55 离线）。
   - `WindowServer[171]` 的 tid 1219 累计使用 90.055 秒 CPU。`fixed_vert_lph_gen` 的编译和并发压力是待验证的解释。本次记录不足以分离各编译阶段的用时，后续证据见 [Boot 18](boot18-desktop-stall.md)。
   - `Mali.cpp` 全局大锁 `gLock` 包裹 `MALI_LOG`、`boCreate`/`boCreateHost` 及绕过 `gBoPool` 的 `heapCreate(owner=nullptr)`（2,560 次散页 `pmap_set_cache_attributes` + 10 MiB `memset`），导致 `slow call` 锁等待高达 508–590 ms，`replayd` 打开 Metal 被拖至 19.4s。
   - 日志没有记录 `Finder[410]` 崩溃。+141s 至 +153s 出现约 12 秒停帧，触摸方向也有异常，是否发生误点尚无证据。
3. **触屏方向反转（实为纯 Y 轴镜像）与原生 10 指 Touch HID 隐患**：
   - 照片与 UEFI/Himax 坐标系证实 VOP2 与 Himax 1:1 重合（`(0,0)` 在物理左下，`+X` 物理向上，`+Y` 物理向右）。`FydetabMacHidInput.cpp` 默认 `invertPointerY = true` 导致 `mode=1` 横放时左右反向、上下正常。
   - 顺带查出 `mode=2` 漏发布 `kUSBContainerID`/`displayUUID`（会被 WindowServer `handle_digitizer_added` 直接丢弃）、满 10 指换指 lift 饥饿、`scaleCoord` 除以 `maxVal` 而非 `maxVal - 1` 的 off-by-one。
4. **顶部菜单栏缺失、MACF 拒绝、黑壁纸与 `usermanagerd` 4× `SIGABRT`**：
   - `Mali.cpp` 已放行 `MenuBarAgent`/`Installer Progress`，但插件 `clientProcess()` 漏配导致静默返 `nil`（且 `bundleLoaded()` 对拒载进程误装 swizzle/fault handler、`initWithAcceleratorPort:` 先加 `kept` 泄漏）。
   - `VTDecoderXPCService`、`Mail`、`Siri AI`、`avconferenced` 遭 `MaliClient` MACF 拒绝（4K 10-bit HEVC 默认壁纸无法硬解）；`talagentd` 被误加入 GPU 白名单导致 `IOSurfaceRootUserClient` MACF 拒绝并白耗资源。
   - `board.toml` `[payload.adt]` 漏 `persistent_data = true` 导致 ADT 写入 `/chosen/ephemeral-storage=1`，使 `usermanagerd` 跳过 `_gPersonaManager` 初始化并在解锁 RPC 连续 4 次 `abort_with_reason(2, 6)`。
   - `40-fydetab-session-events.patch` 仅监控 7 个进程，缺失对 `MenuBarAgent`/`ControlCenter`/`SystemUIServer`/`WindowManager` 的观测。
5. **Dock 白块图标与 `vkcache hit=0`**：
   - `_conv3x3sym`/`_outerGorS` 的 `EntryNotFound(available: 232)` 属 CoreImage `error:NULL` 查 `ci_stdlib_stitchable` 首轮正常未命中（第 2 轮已命中 `ci_filters_stitchable` 566 入口），被前端误记为 `first problem`。
   - 9 个白块的待查因素包括旧 `IconServices` 盘缓存和 `0005`/`0006` 仅限 `iconservicesagent` + `custom_fn` 单链接的缺口；`vkcache` 除重建冷启外，PanVK GPL 路径未挂 `VkPipelineCreationFeedbackCreateInfo` 导致图形命中率无法计入 `vkcache hit=`。

## Boot #17 修复清单

1. **触屏与 HID（`package/FydetabHid/FydetabMacHidInput.cpp`）**：
   - `invertPointerY` 默认改 `false`（保留 `fydetab-touch-flipy=1` 开关），`scaleCoord` 改为 `maxVal - 1`。
   - `kRoleTouchScreen::start()` 在 `IOHIDDevice::start()` 前按 `NativeLegacyDisplay` 同算法发布 `kUSBContainerID` 与 `displayUUID`；修复 10 指满指换指先发 lift 帧。
2. **CPU 烧核、编译器节流与 GPL 缓存观测（`patches/malimetal/0007-macos-rk3588-compiler-throttle-and-gpl-feedback.patch` + `scripts/build-macos-bridge.sh`）**：
   - `predicted.rs` 跳过 `>64,000` words 超大 shader 同步冷编（拦住 343k-word `fixed_vert_lph_gen`，首次 draw 仍按需编）。
   - `budget.rs`/`pool.rs`/`exit_guard.rs`/`compiles.rs`：`APPLE_TURNS=2`、`FEWEST_MAKERS=2`，编译线程与 8 MiB 栈卸载线程统一下调至 `QOS_CLASS_UTILITY`（避让 4×A76，保留 8 MiB 编译栈与 fat-LTO）。
   - `graphics.rs` 为 GPL 含 shader 部分挂载 `VkPipelineCreationFeedbackCreateInfo` 并上报 `driver_reported()`。
3. **Mali 拆锁、MIG 二阶沙盒、白名单对齐与 `usermanagerd` 根治**：
   - `package/Mali/Mali.cpp`：`heapCreate` 走 `gBoPool`（修池化 BO `kva` 取值），`MALI_LOG` 与 `boCreate`/`boCreateHost`/`boDestroy` 重型路径移出 `gLock`（严守 `gLock -> gPoolLock` 锁序且 `boFree` 先释放 `bo->md` 再归还 granule）。
   - `Mali.cpp`（43 项含 `WindowServer`）与 `build-macos-metal-and-addon.py`（`b17`，42 项）100% 逐字对齐（增 `MenuBarAgent`/`Installer Progress`/`VTDecoderXPCService`/`Mail`/`TextInputMenuAgent`/`CursorUIViewService`/`com.apple.dock.extra`/`Siri AI`/`avconferenced`，删 `talagent`/`talagentd`）；非白名单进程 `+allocWithZone:` 早退 + `fydetabShellDealloc`（实测根除 `IOGPUMetalDevice dealloc` SIGSEGV）且跳过 `bundleLoaded` 副作用。
   - `patches/xnu-12377/41-fydetab-gpu-sandbox-mig.patch`：移植 MIG `IOConnectMapMemory*`、自任务 VM、只读 `CTL_HW/{HW_PAGESIZE,HW_MEMSIZE}` 放行。
   - `package/KeyStoreProbe.cpp` + `board.toml` 成对启用 `persistent_data = true`（移除 ADT `ephemeral-storage`）与 `sheng-data-persist` 放行。
   - `patches/xnu-12377/40-fydetab-session-events.patch` 扩展监控至 17 个桌面/外壳关键进程。
4. **图标泛化与 PanVK TLS 泛化**：
   - `0005` + `0006` 泛化到全进程所有 `MTLFunctionTypeVisible` `specializedName` 与多链接函数（兼容 `custom_fn` + `custom_blend`），静默 `error==NULL` 的 `EntryNotFound`。
   - `scripts/stage-icon-tls.py` 将 >64 KiB 大 TLS BO 释放与无描述符主命令跳过泛化到全部 macOS Metal 客户端（`FYDETAB_TLS_KEEP_BIG=1` 可回退）。

## 主机验收证据

- **蓝军全量 diff 交叉审查**：`APPROVED`（0 BLOCKER；NIT #1 `boFree` 顺序已同步修复）。
- **主机测试**：`bash scripts/run-host-tests.sh` **14/14 全部通过** + `test-touch-hid.py` ASan/UBSan 通过 + `metal2vulkan-runtime` **29/29 通过** + 共享仓全部 29 项单元测试通过。
- **二进制与反汇编核验**：
  - `kernel.swpac.macho`：`52b12f8e5f878d48b15c8804af8ec6bc0a1463a5c5aabb1e89d0bbc5ab03191d`（Tier-1 `rewritten=794520, fallback=0`，corecrypto FIPS HMAC 重封通过，`verify-session-kernel.py` 全过，32 KiB 线程栈 / 16 KiB 中断栈）。
  - `NativeMaliMetal` (b17)：`9ae1951949048770dc85755ae72856bc61e8d68c6c8d1457e523afc02c365013`（`metal_isa` 0 陷阱，全部 `b17` 标记命中，无 `talagent*`）。
  - `libvulkan_panfrost.dylib`：`8bb710f9e25ad3949ca7cc6bb9102378004f912f6298de4436dae22246ce4026`（`metal_isa` 0 陷阱，8B 对齐 LINKEDIT）。
- **四门禁打包 & 双启动 10 文件回读 & HTTP 256 MiB 实测**：
  - 单系统 `macos-esp.img`：`db39b6a9bdc613fe4211a94324c051dc03650eb091a169235ae64566e4e49867`（Gate 3 确认无 `ephemeral-storage`）。
  - 双启动 `esp-dualboot.img`：`e2d62356f8a93f55bf309941edf22ed0488cae43c526ff1a3d2eb8c32c679e86`（保留最新 iPadOS 源 `9bcf4acccd13b36c59c7ea360c827ccf15296f46ee26ac777a8b84b0c94538a6`，两套共 10 个文件 `mcopy` 逐字节一致，15 个菜单项最大 939/999B）。
  - `http://<HOST_IP>:18765`（`--esp-only`）：`/dualboot-status`、`/esp`、`/log`、`/logs` 200 OK，`userdata` 路由全 404，256 MiB 流式下载与模拟写入回读 SHA-256 100% 一致。实机效果待测。

## 一次启动联合实测

刷完 ESP 后，直接选 **第 4 项 `macOS 27.3 (Desktop Log)`** 一次合测全部修复（精准触屏 + 性能/不烧核 + 顶栏 + 壁纸 + Mail + Finder + `usermanagerd` 零崩）。第 7 项提供可选诊断：`Touch HID`（已补 `displayUUID` 的原生 10 指）、`8-Core (cpumask=255)`、`Bound FPK`。不要选第 6 项 `Reset Data`。

若 Dock 上原 Boot #15 留下的白块图标仍被盘缓存命中，可在 macOS 终端执行一次清图标缓存验证重绘（不删用户数据）：

```bash
sudo rm -rf /Library/Caches/com.apple.iconservices.store /var/folders/*/*/C/com.apple.iconservices && killall iconservicesagent Dock
```
