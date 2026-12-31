# Boot 19.14 · 电池状态、屏幕亮度与左右声道测试

## 实机依据

2026-12-31 的 `boot-85.log` 第 352 行对应 macOS 19.13，第 648 行显示 addon 升级写入 2 项、复用 17 项、失败 0 项。用户反馈双指滑动已在 Finder 中生效，流畅度较 19.12 改善但仍偏卡；解锁后桌面壁纸正常、锁屏壁纸仍被拉伸；天气正常、桌面小组件仍不显示。按用户要求，锁屏壁纸与小组件先暂缓，本轮推进其他硬件功能。

### 19.13 横屏与手势实测

- 第 469 行确认 `2560×1600` 逻辑画面与 `1600×2560` 物理扫描。9 次拷贝采样（第 1、2、3、4、64、128、256、512、1024 帧，行 1430–5105）总耗时 `14634..23529` 微秒，中位 `16760` 微秒（19.12 前四帧为 `20703..23809` 微秒）。分阶段中位：`map=85`、`sync=9416`、`rotate=4892`（辅助线程承担 28–35 段 / 40 段）、`unmap=986`、`clean=721` 微秒。源缓存维护 `sync` 仍占一半以上耗时。全会话提交 1294 次、0 拒绝、0 超时（第 6711 行）。
- 第 4015、4020、4030、4153 行依次上报 `FydetabHid: gestures=0x1 -> 0x3 -> 0x7 -> 0xf`，双指识别、纵滚、横滚与右键提交全部成功且无错误位。
- 第 5579 行 `weather-state=0x3`、第 5581 行 `widget-log=0xa040`（`weather_reload`）确认天气刷新触发；第 3848、5089、5235、5580 行小组件扩展状态仍停留在 `4`。

### 电池与音频现状

- 第 402 行 `SC8886`（I2C6 `0x6b`）在线，会话期间持续上报 9 次 SBS 电池读数，从第 1517 行 `72% 11451 mV -1046 mA` 降至第 6629 行 `68% 11437 mV -769 mA`（`ext=0 chrg=0`）。第 6666–6710 行正常排空文件系统并经 `RK806 dev_off` 关机。
- 第 502 行注册 `Evb10Audio`（`hp=GPIO4_A4 spk=GPIO4_A5 det=GPIO1_C0`），第 1535 行 Core Audio 打开服务，第 6513–6515 行关机关闭服务；期间无 `request 0 (start out)` 播放请求，尚未实测扬声器发声。

## 本轮改动

### 屏幕亮度调节（仅限已点亮面板）

- `package/FydetabPower/FydetabPower.cpp` 在 `fydetab_power_start()` 映射 `PWM14`（`gPwm3`）后校验 UEFI 现有控制寄存器（`0x0b`）和周期（`600` ticks，40 kHz），按与 iPadOS 一致的 1..1024 曲线换算为 10%–100% 初始百分比，写入 `FydetabEthernetController` 的 `FydetabBrightness` 属性并打印 `fydetab-power: brightness=%u%%`。
- `package/FydetabEthernet/FydetabEthernet.cpp` 仅接受控制台会话或管理员权限提交的 32 位整数 `10..100`。`fydetab_brightness_set()` 使用原子互斥并检查 `fydetab_halting_system` 与 `gSpi2State` 关机标志，仅修改 `DUTY_LPR`（`0x28`），不写 `CTRL`/`CONLOCK`，不触动原有 `fydetab_backlight_off()` 与关机链路；写入后等待 25 微秒读回校验，确认一致才更新属性，失败时移除属性。

### 菜单栏“电池与亮度”与“测试左右声道…”

- `desktop/BoardControls.{h,m}` 挂接在 Fydetab 菜单的“蓝牙…”下方：
  - **电池与亮度**：仅在打开子菜单（`menuNeedsUpdate:`）且会话有效时读取一次 `FydetabBattery` 的 IORegistry 属性快照，不轮询、不直访硬件总线；将 32 位 `InstantAmperage` 还原为有符号毫安，显示电量百分比、供电状态（电池供电 / 外接电源 / 正在充电 / 已充满）与电压/电流；同时读取当前亮度并提供 `10%..100%`（步进 10%）档位，切换后回读校验，未确认时弹窗提示。状态均以文字与勾选标识区分。
  - **测试左右声道…**（`desktop/SpeakerTest.h`）：点击后先弹窗确认（提示拔下耳机并调低音量），不录音、不改全局路由、不改系统音量。核对默认输出为 `Evb10AudioDevice` 并仅绑定当前 `AudioQueue`，在后台线程生成约 1.3 秒的 48 kHz 16-bit 立体声 640 Hz 脉冲（先左后右，25 ms 淡入淡出，峰值低于 −24 dBFS，含首尾及声道间静音），等待消费并停止后在主线程汇报结果。
- `scripts/report-macos-session.py` 与 `scripts/test-session-report.py` 扩展支持 `b19.14`、`brightness_initial`、`battery_latest`、`audio_output_requests` 与 `audio_last_mix`。

## 主机验证

2026-12-31 16:09:14（UTC+8）完成局域网回读。

- 主机 23 组测试全部通过。新增 3 组 ASan/UBSan 测试：`package/FydetabPower/test-brightness.py` 覆盖 UEFI 初始值、10..100 全部 91 档往返、非法寄存器状态拒绝、发布失败与 10 步关机/重入交错；`scripts/test-board-controls.py` 覆盖电池电流符号、充放电状态、亮度档位回读/失败、会话门控与声道确认；`scripts/test-speaker-test.py` 使用真实 PCM 与 GCD 配合虚拟 HAL/AudioQueue 覆盖 16 种路由、超时与错误场景，不触碰宿主机音频设备。
- 最终内核校验（`verify-session-kernel.py`、`verify-keyboard.py`、9 组 CW90 反例与 `test-halt-sequence.py` 1152 组关机组合）全部通过。
- 重建后的 `NativeMaliMetal` 经逐节比对仅 UUID、N_OSO 构建元数据与签名变化。XNU 安装回放从 `19.13` 升级仅写入 `Fydetab` 与 `NativeMaliMetal` 2 项、复用 17 项，再次启动写 0 项，故障恢复通过。
- macOS 四门禁通过。双启动 15 项菜单，默认参数 878 字节，最长 999 字节，剩余空间 12.3 MiB。保留的 iPadOS 源与两套系统全部 10 个载荷、以及局域网 256 MiB 逐字节回读和路由限制验证全部通过。

## 19.14 实机初测（`boot-86.log`）

2026-12-31 刷写双启动 ESP 后运行第 4 项 `Desktop Log`，`boot-86.log` 第 364 行确认 `b19.14`，第 650 行确认 addon 升级写入 2 项、复用 17 项、失败 0 项。

- **电池与充电切换**：断电期间第 1558–6370 行由 `65% 11280 mV -1014 mA` 降至 `61% 11282 mV -767 mA`；接入电源后第 6658 行起切换为 `sc=0x8000 ext=1 chrg=1`，电压升至 `11668 mV`（第 8968 行），系统设置「电池」（`Charging: 61%`）与顶部状态栏图标正常切换。
- **硬件音量键**：第 8301–8415 行记录 36 次音量调节（`937/1000` 降至 `0/1000` 再回升至 `125/1000`），实时联动 CoreAudio。本次在办公环境未做扬声器外放听测，左右声道仍待安静环境复测。
- **屏幕亮度**：第 368 行记录 `fydetab-power: brightness=79%`，确认驱动已读出并发布初始亮度；系统设置/控制中心原生亮度滑块仍处于禁用状态（尚未接入系统显示亮度接口，本轮手动档位位于顶部菜单栏 `Fydetab` →「电池与亮度」子菜单）。
- **Wi-Fi 与小组件**：第 4003–4004 行手动连接 Wi-Fi 后收发正常（`rx=837563 tx=597757`，第 8706 行），每次启动仍需手动重连；天气主程序正常（第 4817 行 `weather_reload`），桌面小组件扩展仍未加载出内容（第 3728/4244/4367/4816 行状态为 `4`）。第 9082–9129 行正常经 `RK806` 关机。

| 发布文件 | SHA-256 |
| --- | --- |
| 双启动 ESP | `decb9db3deef889a34843a742f22b6e756c2a4117e68b7b200da43f926151801` |
| macOS ESP | `f114e5dcb9b28cf5fca5a4e453c2fc645f8e9f0915c7994117f15803c80ed73d` |
| macOS 内核 | `363548d66f40a97e9aaa19ecc9e1a0e98323f68fab7060b35b4d5174b301638c` |
| macOS addon | `d2d8aa9e243e3e37b1dc6d21ec1dfb3003e1598959d70dcc784d124bb225ea86` |
| macOS TrustCache | `ec7d500278e02f0cc4066390489a8ba4b0f23a888bcaf6a3f82c61fa59db99b2` |
| 保留的 iPadOS 源 | `995c587871fb597555cfb21c75c758b4c418e0da155ebffed7b0b91f5b3500be` |

## 一次登录复测

1. 只更新 microSD 第 2 分区，选 **4 · Desktop Log**，避开 **6 · Reset Data**。
2. 登录后点击菜单栏 Fydetab → **电池与亮度**：核对电量百分比、电压、电流与供电状态（可插拔充电器再重开菜单确认状态变化），切换几档屏幕亮度确认背光即时响应且勾选同步。
3. 拔下耳机并先调低音量，点 **测试左右声道…** → **播放**，确认先左声道、再右声道发声（若默认输出不是板载音频，先在系统设置“声音”中选择 Speaker 后再测）。
4. 正常关机后回到 FydeOS 回传日志，核对 `fydetab-power: brightness=`、电池读数以及 `fydetab: audio: request 0 (start out)` / `plug-in:` 混音峰值记录。

## 未覆盖场景与后续待办

- **原生亮度滑块与菜单调光**：本轮仅提供 `Fydetab` 菜单栏档位调节，系统设置「显示器」原生亮度滑块仍禁用，且尚未接入键盘亮度键或合盖息屏恢复。
- **Wi-Fi 自动重连**：当前每次重启仍需在菜单中手动选择并连接已知网络，需在后续迭代实现持久化配置与自动重连。
- **扬声器实测**：声道测试仅验证默认输出指向 `Evb10AudioDevice` 时的立体声脉冲投递，本次办公环境未外放听测，也不覆盖蓝牙音频、耳机热插拔音质或内置麦克风录音。
- **横屏性能、锁屏壁纸与小组件**：19.13 横屏拷贝中 `sync`（源缓存维护）中位仍为 `9.4 ms`，锁屏壁纸拉伸与桌面小组件内容问题留待后续推进。
