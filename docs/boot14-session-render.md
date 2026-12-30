# Boot #14 登录窗口与图形会话复测

2026-12-28 11:10:41.429（UTC+8）收到反馈。两张照片都显示 11:08，拍摄秒数未知。第一张照片里能看到插入光标，输入框和右侧按钮仍是实色矩形。第二张显示 WindowServer 意外退出的诊断报告请求。仅凭弹窗不能确定退出时间。

## 实机记录与判断

回传文件 `boot-48.log` 的序号与软件版本分开计数。第 2 行显示 32 KiB 线程栈，第 645 行的 53 个启动参数与 Boot #13 双系统第 4 项匹配。日志未写入完整 ESP 哈希。

| 位置 | 观测 | 解释边界 |
| --- | --- | --- |
| 1015–1021、1150 | WindowServer PID 155 和 SecurityAgent PID 265 加载带 rcpc2=off 的插件 | 未见本次 WindowServer 关闭连接、重新启动或 login-fatal |
| 1673–1678、1759、1766、1884 | A8 纹理降级、玻璃背景管线和 DontCare 加载差异，采样时 45 次缓存命中，0 次管线创建失败 | 管线创建成功不保证实际透明度或遮罩正确 |
| 1904、1922 | 11:08:16 设备记录 UNLOCKED。键盘报告序号和 HID 成功数均为 16，错误和丢弃数均为零 | 计数不代表密码长度。无法证明桌面已经可用 |
| 1917、1991、1997、2057 | usermanagerd 四个 PID 被拒绝生成转储，SecurityAgent 关闭 GPU 连接，诊断报告工具打开连接 | 缺少具体的退出状态，无法确定弹窗对应哪次崩溃 |
| 2239–2240、2292 起 | iconservicesagent 查询 externFunctionNames 得到 nil，之后有 custom_fn 缺失记录 | 出现在报告工具启动之后，不能单独解释先前的色块和弹窗 |
| 2924–2930、3259 | WindowServer 一个线程在约 94 秒内占用 96% CPU，之后仍有 GPU 调用。+174 秒时显示计数 1786，GPU 提交 89875，围栏超时 0 | 本次日志无内核 panic。高负载告警不能证明进程死亡，日志结束后状态未知 |

## 改动和风险

1. `patches/malimetal/0001-macos-texture-swizzle.patch` 同步修改 Objective-C++、C 和 Rust，把纹理描述符和视图的通道映射传给 Metal2Vulkan。显式全零与未指定映射分开处理。WindowServer 与 SecurityAgent 每进程分别最多打印 6 条描述符和 6 条视图的非默认映射，只含格式、尺寸、通道号。没有采样纹理或按键内容。
2. `0002-macos-extern-functions.patch` 补齐 Core Image 所查的外部函数列表、AIR64 切片、长名称处理及带完成回调的函数与计算管线入口。回调沿用同步创建路径。出现链接失败时额外报告 private 和 preloaded 数量。尚未证实 custom_fn 的链接问题已全部解决。两个构建阶段通过 `scripts/stage_macos_metal.py` 暂存同一套桥接代码。构建顺序为桥接库、插件与附加包、四项打包检查。
3. `scripts/build-macos-metal-and-addon.py` 默认让 QuartzCore 自己调度唤醒。之前的额外唤醒逻辑可能引起忙等，因果尚未确认。仅在明确设置 ca-free-wakeup=1 且运行时方法签名匹配时启用该逻辑。第 4、7、8 项使用 ca-mask-safe=1，按名称在 WindowServer 内请求关闭内联 SDF、SDF 混合优化和背景计算，并保留三缓冲设置。可能影响玻璃效果与性能。第 3 项不请求这三项关闭，仍使用相同的新桥接和调度代码。
4. `patches/xnu-12377/40-fydetab-session-events.patch` 记录 WindowServer、SecurityAgent、loginwindow、usermanagerd、Finder、Dock 和 iconservicesagent 的 session-exec、session-exit 和 login-fatal。保留原始等待状态和退出原因的命名空间、编号。没有修改认证结果、禁止崩溃报告或记录用户输入。没有进程退出记录时，仍要考虑日志截断。

## 主机验收

- 10 组 macOS 主机测试、21 项共享工作区测试通过。SDMMC、USB HID、图形前端等测试使用 ASan 和 UBSan。第 4 项打包检查曾读取无 args 的关机、重启项而中断，已对这两个动作单独校验。加入两套真实菜单和四个错误菜单用例，重新跑完主机测试与全部打包检查。
- 1296 种通道组合、未指定与全零、视图、越界和限流用例通过。主机 macOS 27.2.1 的原生 Metal 与本实现对四个 Core Image 库分别返回 615、232、0、0 个外部名称，排序后逐项和重复次数相同。隔离进程中的四个 QuartzCore 选项均可设置、读回并恢复。此测试未覆盖目标平板的 27.3 运行时。
- 可重复运行 `python3 -B scripts/test-metal-swizzle.py`、`python3 -B scripts/test-metal-session.py --native`、`python3 -B scripts/verify-session-kernel.py "$KERNEL"`。最后一项读取本版未剥离的 kernel.swpac.macho，LLVM_BIN 可指定 Homebrew LLVM 目录。它按本版编译结果校验地址引用、分支和栈布局，换编译器后需重新审查。五个内存反例均被拒绝，包括丢失调用、打印、格式字符串和两种栈尺寸错误。
- 最终内核反汇编确认 32 KiB 线程栈、16 KiB IRQ 栈和三处会话日志入口。Tier-1 fallback=0，已重封 FIPS HMAC。Metal 插件无 RCpc2 残留。NGPUADD2 解包后 8 项与构建输出逐字节一致，与上版相比仅 NativeMaliMetal 文件改变。四份签名、CDHash 集和四个 TrustCache 模块校验通过。
- 2026-12-28 11:36:50（UTC+8）完成首轮发布回读。通过 macOS 四项打包检查。合并时沿用当时的 iPadOS 源，没有重建 iPadOS。macOS 数据种子未变，内核、ADT、插件包和 TrustCache 已更新。共 15 项，最长参数 932 字节。两套系统各 5 份文件 mcopy 比对通过。模拟 SD 写入、回环上传、局域网 256 MiB 下载、三个脚本与两个 userdata 路由限制均通过。未操作实体卡。

| 产物 | 发布时 SHA-256 |
| --- | --- |
| 内核 | `e40e427950548424609d079a8952d43a3aeb1358aed6197b8264bd12d0d299fe` |
| NativeMaliMetal | `ed936ff9fc07dc6c7801b39b47d4dc5948fb5ccb326bacb4d4f6c1fed4df47ed` |
| macOS ESP | `4331ecadadffc0e9a70ba09cf8d1b999abc13910139074c697e62335c144d692` |
| 合并时的 iPadOS ESP | `838b2b320e069080a8be8b6361d15a6de4d62d857e79468cc87bbe0c2ced69bd` |
| 双启动 ESP | `9dc15d0072dcdfe98a076d4a71d40f20bd6850f08e71451f65d7aa591dbab51f` |

## 实机复测

1. 先选第 4 项 Mask Safe Log。观察输入一个无关字符、退格时的光标与掩码圆点，然后正常登录。若出现报告请求，点 Cancel。观察 Finder 和 Dock 能否出现并持续响应 35 秒。不要选第 6 项 Reset Data。
2. 若出现 panic，先回 FydeOS 回传本次日志。若画面仍是色块且能安全重启，再对照第 8 项 Login No Metal Log。该项只额外让 SecurityAgent 跳过 NativeMaliMetal，WindowServer 仍走新插件。单次用 /log，连续两次用 /logs，核对接收序号。
3. 查找 build=b14、ca-mask-safe、texture-swizzle、session-exec、session-exit、login-fatal 和 UNLOCKED。第 4 项预期 options-requested=0xf 和 options-set=0xf，后者仅表示调用了对应设置函数。核对同次启动中 WindowServer 的 PID、退出原因、重启和 Finder、Dock 状态。若两项都保留色块，应继续查共同的合成和采样路径。若仅第 8 项正常，应先查 SecurityAgent 的绘制路径。
