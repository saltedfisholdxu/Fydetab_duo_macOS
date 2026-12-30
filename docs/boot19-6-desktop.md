# Boot #19.6 终端、菜单栏及拖动复测

2026-12-30 10:29:46（Asia/Shanghai）完成主机回读。**实机未测**。本轮没有写设备。#68 来自 #19.5，沿用了 b19.4 的内核日志标识，不能只凭这个标识识别旧包。新包会输出 b19.6。

## 两个窗口都白屏，进程还在

- #68 第 2686、3355、3480 行为 Terminal 468、login 629 和 zsh 644。Fydetab 612 在第 3365 行，第二个 zsh 1051 在第 6153 行。同 PID 先 exec 后出现旧映像的 exit 不能当作新 shell 崩溃。第 3908 行 Fydetab 686 的等待状态 0xb00 解码为壁纸子程序返回 Confirmed（11）。
- Terminal 468 和 Fydetab 612 到关机阶段才以 0 退出（8175、8215 行），期间两个 shell 均有存续证据。未见目标进程致命信号、设备 OOM、MACF 拒绝或高 CPU 告警。#67 的两次目标进程高 CPU 告警没有在 #68 复现。#68 的后台告警涉及 audiomxd、ReportMemoryExce 和 STExtractionServ。仍缺当时的主线程栈和窗口内容证据。
- #68 在桌面助手运行前约 30 秒就启动了系统终端。NSWorkspace 复用已有实例时不会重新传入启动参数。现在首次从控制菜单点「终端」时请求新实例，带 `-ApplePersistenceIgnoreState YES`，不杀旧进程、不改保存的偏好。请求期间防重复，首次成功后再次打开允许复用。Dock 和系统自动恢复不经过这个入口。
- 本地命令窗口保留当前用户 PTY、复制、滚动和关闭逻辑。文本更新缩小到变化区间，窗口使用不透明 sRGB 并请求 8 位图层。第 6175 行 1600×1000 RGBA16Float 与视图尺寸相符，尚无窗口归属证明。offset 256 不满足 4096 字节线性图像对齐，桥接层按原偏移和行距做中间拷贝，单凭 shadowed-texture 提示不能断定像素出错。
- 新增 44 号补丁在 PTY 主端收到实际载荷且释放 tty 锁后，每个进程最多报一次 `pty-data`，全局 8 个 PID。只认 Terminal、Fydetab，不读出或记录文本。独立的 `console-stage` 标记仅用于本地窗口，按阶段去重。0–3 为请求、视图完成、PTY 创建、窗口前置返回，4–7 为首次轮询、收到字节、开始和结束文本更新，8/9 为带正文的绘制进入和返回，10/11/12 为观测到 8 位、超过 8 位、位宽未知，13/14 为启动失败、PTY 结束。缺记录按未知处理。绘制返回无法证明屏上已可见。

## 菜单栏

#68 只有登录前的 MenuBarAgent 260（1202 行启动、2630 行 SIGTERM）。3704、3892、4105 行表明原生任务两次查找返回 113，enable 与 bootstrap 返回 0，备用注册和 kickstart 也返回 0。ex=255 代表没有取到退出码。桌面最终为 0xc3b7，缺 MenuProcess，已有 TopInset 不保证菜单可见。#67 备用注册后约 250 秒才出现新进程。

26C5035r 原生应用声明 LSLaunchDLabel 为 com.apple.MenuBarAgent。现于首次可用 Aqua 会话立即尝试，遇到 113/0/0/113 时仅一次请求按 Aqua 加载系统原始 plist，再 kickstart 并检查实际运行状态。确认原生任务已有 PID 或正在运行时不抢占。保留有限重试，不用 kickstart -k。#68 从解锁至助手 exec 约 36 秒，提前首检仍不能保证解锁后几秒可见。

用 `python3 -B scripts/report-macos-session.py --pretty /path/to/boot-N.log` 检查 menu_diag、menu_trace、pty_data、console_stages、session 和 gpu。menu_trace 中 system_rc / fallback_rc 对应两次 print，flags 的 1、2、4、8 分别对应 running、有 PID、有 execs、有 runs。system_path 表示尝试过额外原生加载。最终看解锁后的 session-exec、MenuProcess 与实测可见性。

## 拖动与小组件

| 样本 | 全程 G 平均 ms | 桌面 K 样本 ctc / gpu / st 中位 ms | K ctc P95 ms | BO 峰值 / 640 | 池未命中 |
| --- | ---: | --- | ---: | ---: | ---: |
| #66 | 38.750 | 35.84 / 20.92 / 13.41 | 111.92 | 591 | 0 |
| #67 | 20.948 | 18.90 / 13.81 / 2.72 | 89.62 | 640 | 42 |
| #68 | 11.852 | 9.53 / 6.66 / 2.17 | 57.97 | 502 | 0 |

三轮负载和时长不同。K 只采样近期提交，不能当作全部帧。#68 的 5055 次验证没有拒绝，5052 次 VOP 更新、3 次 xfer，late/fw/to 均为 0。+585 至 +600 秒有 1731 次鼠标上报和 193 次 VOP 更新，附近两次合成统计间新增 497 次 BO 创建，累计 1313 ms，管线新增仅 41 ms。同期 GPU 多在 800 MHz，未见热降频。末段触摸样本 GPU 中位 23.05 ms。上报和更新无法一一对应，不能从这里计算端到端输入延迟。

原 PanVK TLS 单槽会被 1216 KiB 的旧项长期占据。改为仅在同设备同标志下按预算差额保留更大的合格项，精确尺寸取用、锁外释放。保留 38 MiB 上限和原 1024 份预算。模拟 32 次大块重置只需新建 1 次。并非所有大块都来自 TLS。保留原 OHCI 节奏、同步保护和 DVFS。下次看 vkslabs、线性纹理及 no-copy 计数。

apfs_is_valid_class 在 #66、#67、#68 分别为 14、16、0 条。#68 有 chronod、calaccessd、containermanagerd、linkd、NotificationCenter，11 条 nc-tex 记录均 ok=1。WeatherWidget 661 被终止后 721 再启动。没抓到 CalendarWidgetExtension 或 WorldClockWidget 的启动，显示结果待测。

## 发布核验

- 23 组 macOS 测试通过，含 35 项选定 m2v 测试和 145 个 Aqua 场景。共享仓 SDMMC、launchd 与额外 22 项 ESP 和回传测试通过。内核重写 794790 条，fallback 0。反汇编确认 35 个进程标签，PTY 调用点 0xfffffff00c087cdc，线程栈 32 KiB、IRQ 栈 16 KiB。
- macOS 四门禁及双启动合并通过，15 项，默认内核参数 878 字节，含确认参数最长 991 字节。与合并时的 iPadOS 源及独立 macOS 镜像比对，两侧各 5 件一致。设备树复生成对照 18092 个固定字节，另核 256 字节随机种子。
- ASan/UBSan 用构建树 kern_exec.c 和内存 vnode 回放，全新安装写入 19 项，从 #19.5 升级写入 4 项、保留 15 项，再启动 0 写入。模拟故障可恢复。HTTP 下载 268435456 字节，逐块、SHA-256、临时文件重读、下载前后状态与三个脚本入口均通过。
- 发布时双启动 ESP 为 `e2567f3ba358c184b76b24eeb3272ff1986d8aa9c2219c9205bce5f6600bc7cc`，macOS 内核为 `e00c5da4f265577a85c0a208def855f0c828503259201658a9699ccc669e1020`，addon 为 `c3215eec3217361953dbc40172ba93877e1eb65851d56c0d0d0b73d2ec99e3d8`。iPadOS 在本轮编译期间独立更新，合并保留 `020a2f07bda8cacb3a623fd9ac6d0dcd0da1936dbbfcf4a8b7f039f27d154424`。后续任一侧更新都可能改变整包摘要。

只需第 4 项 Desktop Log 一次。在手动恢复前先观察菜单栏，按 Ctrl+Option+P 打开控制菜单，分别从「终端」和「本地命令窗口」执行 `echo ok`，最后快速拖动访达。第 6 项重置数据，勿选。
