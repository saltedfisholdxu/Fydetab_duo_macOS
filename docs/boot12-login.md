# Boot #12 登录问题复测记录

## 已定位的现象

2026-12-27 16:40:27（UTC+8）收到实机反馈。锁屏背景、时间和账户名能显示，输入框及按钮呈色块，输入密码后黑屏，指针仍可见。照片没有精确的按键时刻，无法据此确认认证结果。

- `boot-43.log` 的启动参数匹配第 2 项 iPadOS。`boot-44.log` 第 641 行匹配第 4 项 macOS Live Log。多个历史构建使用相同参数，参数本身不能唯一标识内核。
- 第 1955–1967 行记录了启动后第 99 至 102 秒的变化。`SecurityAgent[266]` 收到 SIGILL，随后它和 loginwindow 先后关闭 Mali 连接。AMFI 拒绝生成 core 的记录在致命信号之后。
- 第 1967–2154 行内，显示计数停在 288，GPU 提交停在 15805。心跳从 +102 秒到 +153 秒仍在，+150 秒后 WindowServer 关闭 Mali 连接。日志没有记录 kernel panic。
- 第 1858 和 2041 行之间，USB 键盘报告序号从 4 增至 16，轮询错误为零。这些数字不能说明每个按键都到达了输入框，也不能据此推断密码。

## 旧镜像与候选修复

从上次 HTTP 回读的双系统镜像（SHA-256 前缀 a827e3dda009）解出 macOS NGPUADD2 插件并比对旧构建哈希。假设插件按 4 KiB 对齐加载，旧插件代码段 729 处 RCpc2 中只有 0x9074ec 符合 PC 页内偏移。它是渲染管线释放函数内的 LDAPUR，返回地址对应的前一条指令 0x907444 正好调用该函数的入口 0x9074b8。PanVK 动态库中没有同类匹配。

实际加载基址没有保存在旧日志中，且内核已有该指令的模拟路径。因此这是崩溃候选位置，尚不能认定它也是色块的根因。

Boot #12 保留 fat LTO、单一代码生成单元、8 MiB 编译线程栈和 TileReach 限制。插件的代码段中不再检出 RCpc2，相应读取变成 ADD 和 LDAR。内核补充 kbd_drop、hid_ok、hid_err 汇总计数。它们分别统计队列丢弃和 IOHID 提交成功、失败的报告数。按下与释放会分别上报，不能按这个数推断密码字符数或认证结果。

## 2026-12-28 主机验收

工作卷为 FydetabMacOSWork，仓库分支为 `fix/boot12-login-metal`。复用 2026-12-27 构建的内核和插件，分别比对了校验值、反汇编和包内文件。主机复跑 10 组测试、12 项 Python 用例及 SDMMC、USB HID 的 ASan/UBSan。用实际双启动菜单的六组 macOS 参数运行登录策略和键盘报告计数的 ASan/UBSan 测试，通过。仅第 8 项的 SecurityAgent 拒绝创建 NativeMaliMetal 设备，loginwindow、WindowServer 和 Finder 不受该开关影响。

macOS 通过 `bash scripts/pack-fydetab-macos-esp.sh --publish` 四项检查，双启动合并检查通过。用 mcopy 逐字节核对了两套系统各 5 个文件，解开 NGPUADD2 再对比 8 个文件，4 个可执行文件的签名和包内 Owner TrustCache 一致。双启动菜单 15 项，默认第 2 项 iPadOS，最长参数 927 字节。第 6 项 Reset Data 仍需确认。保留了 iPadOS 的 9 个原菜单项。

| 产物 | SHA-256 |
| --- | --- |
| macOS 内核 | `39460a7c0d76cd634cecaa1223e7b153e51c0baaddc0a9db148c56306a35dc9a` |
| NativeMaliMetal | `139f4682491daea31f9111717fea15cc66a02ec6901c457d1cd4fe6a73d5752a` |
| iPadOS 原镜像 | `7b9ea60071a1ea9c5285d03bb21081e50b24d4d6948202d85ebfc2dc02f00b48` |
| 独立 macOS ESP | `6c05e23c766c49f2e68b974406134fbaf13df0d9a559777ebfa4c5a51723ef99` |
| 首次合并的双启动 ESP | `bbcfe91d0410e544c143063507ef8dbb43c8a2c5f542358386d9c308b124da91` |

复测前核对包内内核和插件哈希。若单独更新 iPadOS，合并后整包哈希可能变化。回环地址临时服务已通过 256 MiB 全量下载、三个短入口、受限路由和临时目录日志上传测试。真实镜像通过内存模拟的 SD 第 2 分区写入与回读，未对平板执行刷写。

## 实机复测

1. 确认现有双系统卡的 ESP 回读验证成功。先测第 4 项 Live Log，查看锁屏输入框和按钮是否正常。可先按一个无关字符再退格，观察遮罩圆点能否出现和消失。登录后观察 Finder 和 Dock 是否持续响应。
2. 若仍异常，再用第 8 项 Login No Metal Log 对照。它只多一个 `mali-login-metal=0`。若画面黑屏，等至少 35 秒，覆盖一次 30 秒的 USB 统计周期。第 6 项会重置数据，勿选。只回传现象和日志，无需账号密码。
3. 第 4 项检查 `rcpc2=off`、插件基址和 `login-fatal` 的进程名、PID 是否匹配。第 8 项查 `login view opted out`，再确认 SecurityAgent 没有打开设备。不能预设系统具备软件渲染回退。对比两次的 USB/HID 计数、显示帧数、GPU 提交和末尾心跳。
