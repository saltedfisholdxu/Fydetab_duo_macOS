# Boot #15 登录后黑屏和图形内存回收

2026-12-28 12:40:21.680（Asia/Shanghai，UTC+8）收到 Boot #14 两项实测反馈。照片中第 4 项显示实色密码框、11:49 的 WindowServer 报告请求、黑底磁盘图标和鼠标、11:53 的黑底锁屏及问题报告。用户反馈第 8 项密码框正常，但仍回到登录页。照片上的分钟数和文件修改时间都不能用来精确确定崩溃时刻。

## 回传日志

日志编号与构建编号各自计数。boot-50.log 与 boot-51.log 均为 Darwin 25.5.0，插件标记和启动参数对应 Boot #14 第 4、8 项。boot-49.log 与 boot-52.log 属于 iPadOS，前者的 NativeLegacyDisplay panic 单独排查。以下行号指本次原始文件。

| 日志 | 实际发生的事件 |
| --- | --- |
| 50 第 1962、2029、2330–2331 行 | UNLOCKED，SecurityAgent 正常退出，Diagnostics Reporter 启动。后文记录的 WindowServer 死亡发生得更晚，首个弹窗可能来自先前一次异常。 |
| 50 第 3327、3534–3544、3571–3572、5114 行 | 图标服务持有 1,024 个缓冲句柄，其中 38 个大于 2 MiB。预留池已满，一次 38 MiB 内核分配返回 3，图标编码报告 Device OOM。Dock、Finder 均启动。+262 秒全局 BO 达 2,938 MiB。 |
| 50 第 5376–5397、5455、5496–5516 行 | WindowServer 的 1600×2560、fmt 115 纹理申请失败，PID 158 收到 SIGABRT，退出状态 0x6。新 PID 718 启动后，Finder 收到 SIGTERM，Dock、图标服务收到 SIGKILL。图标服务关闭时仍持有约 1,849 MiB，峰值 2,278 MiB。WindowServer 关闭时约 1,034 MiB，峰值 1,150 MiB。各进程峰值时间不同，不能相加。 |
| 50 第 5546、6347、6440、6620、7104 行 | 再次启动 SecurityAgent，第二次 UNLOCKED，SecurityAgent 正常退出。随后另一个 Dock 和 Problem Reporter 启动。 |
| 51 第 1270、3676、3752、3816–3817 行 | SecurityAgent 已退出该 Metal 插件路径。出现 UNLOCKED，SecurityAgent 正常退出，Dock 和 Finder 均启动。 |
| 51 第 3958、3987、5087–5088、6086、6153、6305、33596、33753 行 | +592 秒和 +1184 秒的显示计数均为 5486，中间未增加。早期已有 c5518/0 d5517。图标服务持有 1,024 个句柄时占 1,919 MiB。首条 Device OOM 在 +896 到 +899 秒之间，全局 BO 采样达到 3,079 MiB。24,573 行 Device OOM 都带图标进程前缀，重复文本不能作为独立失败计数。日志用完 4,193,792 字节有效槽位，未记录 WindowServer 最终退出。 |

两份 macOS 日志均未记录内核 panic。第 4 项的全屏纹理分配失败紧接 SIGABRT，这一段最能解释黑屏后返回锁屏。大块的内核分配返回 KERN_NO_SPACE，需要考虑可用地址范围和碎片。预留池用满后仍可回退分配，这些记录不能证明物理内存全部耗尽，也不能据此认定泄漏。每次解锁后各记录 5 次 usermanagerd 的 SIGABRT，进程地址和顺序与 WindowServer 不同，触发原因尚未定位。

两次分别记录 185,452.8 和 176,383.3 毫秒的 fixed_vert_lph_gen / fixed_frag_lph_cpf 管线创建（第 5003、5087 行）。同名与同为 343,915 个字的模块不保证特化值或缓存键相同。第 8 项首次停帧比首次记录的 Device OOM 至少早 304 秒。慢编译可能解释其中一部分，仍需区分提交、调度、完成与进程退出。

## 本次改动

1. scripts/build-macos-metal-and-addon.py 中 skipClientMetal 同时约束构造和设备选择。沿用第 8 项已在实机验证的登录视图路径，所有标准 macOS 项都不给 SecurityAgent 提供本插件的设备。WindowServer 保留 Metal。第 8 项相对第 4 项仅增加 mali-icon-metal=0，额外让 iconservicesagent 不用此插件。可能出现图标缺失或客户端回退失败。未修改认证逻辑、记录输入内容或关闭崩溃报告。
2. scripts/build-macos-panvk.sh 使用 stage-icon-tls.py 和 stage-panvk-ninja.py，在 macOS 构建目录暂存 CSF 源码和 Ninja 清单，共享 Mesa 源文件未改动。仅 iconservicesagent 的 TLS 池不再接入超出 64 KiB 的空闲大缓冲缓存。沿用 PanVK 现有 reset/cleanup 释放分支，不干预未完成命令。原有 64 KiB 小块复用、描述符池、其他进程和内核预留池保持不变。若高峰来自并发在用的缓冲或其他对象，释放空闲块可能仍不够，且再分配有开销。38 MiB 与稀疏核心索引跨度 19 × 2048 线程 × 1024 字节相符，缺少逐块类型标记，不能断定每块用途。
3. patches/malimetal/0004-macos-device-oom-log-rate.patch 只合并短且完全相同的 Device OOM 日志，按预热状态隔离，16 个轮转槽。保留每种的前三次，第 32 次及每 256 次输出累计摘要。失败返回、原始错误计数、最近两次和不同错误仍保留。
4. scripts/fydetab_commit_probe.py 用已有 10 秒轮询记录驱动缓存统计 vkcache 和最近 32 次提交里等待至少 1 秒的最早未完成项 EP。phase 为累积的十六进制位，01 进入提交，02 表面刷新完成，04 调用运行时，08 已受理，10 本地拒绝，20 进入完成回调，40 回调侧刷新结束，80 完成后不再报告。scheduled_us 为 -1 表示尚未观察到调度回调。没有 EP 不能排除更早的阻塞。原有 vkpipe 的缓存命中描述翻译结果，驱动是否实际命中要看 vkcache 和底层反馈支持。
5. 仍可见 custom_fn 与 private function 链接失败，尚未确认它和内存压力的联系。未猜测函数别名，也没有跳过绘制、关闭桌面合成或清空用户数据。

## 主机校验与复测

- 在原仓分支 fix/boot15-desktop-memory 上构建。沿用 Boot #14 内核和 Rust 桥接库，重新核对桥接 ABI，反汇编核验会话日志入口、32 KiB 线程栈与 16 KiB 中断栈。v10/v12/v13 三组 CSF 机器码确认进程比较、第四参数有条件置空和 reset 调用。
- 10 组 macOS 主机测试、21 项共享测试、SDMMC、100 组进程策略、8 个错误菜单、1,296 种通道映射和本机 4 个 Metal 库比对均通过。模拟 BO 分配配合实际 Mesa 池回收代码，在 ASan/UBSan 下验证 8 种进程 × 40 轮。提交探针覆盖换槽、乱序回调与拒绝。八线程限频和两份日志重放通过，第 51 份 12,287 条完整前端错误产生 66 条控制台输出及 17 次问题钩子输出。
- NGPUADD2 内 8 份内容与构建结果吻合，变化限于插件、PanVK 与包内签名资源。4 个签名和 4 个 TrustCache 模块通过。macOS 四项打包检查、模拟 ESP 写入与读回、临时目录回环上传、双系统各 5 份文件 mcopy 和 256 MiB HTTP 比对通过。macOS 载荷中 ADT、TrustCache、GPU 附加包有变化，内核和数据种子不变。未操作实体卡。
- 首次 HTTP 全量验收于 2026-12-28 12:59:23（UTC+8）。双启动 SHA-256 为 f80bed3fd8481b5f08f73e1b8cb2dd452a7cf39189a376076f9af5ef8fe19c17，合并时 iPadOS 源为 ea587c3bbae1，内核 e40e42795054，插件 81bac6379499，签名后 PanVK da22c38d4c14。iPadOS 后续独立更新可能改变整包哈希，可通过插件 build=b15 和菜单标题辨认 macOS 版本。主机验证日志位于共享工作区 .cache/boot15/。
- 实机先选双启动第 4 项 Desktop Log。看到报告可点 Cancel，无需上传。观察输入框、壁纸、图标、Dock、打开 Finder 和持续交互是否正常。如果仍然黑屏、长时间停住或退回锁屏，再选第 8 项 Icons No Metal Log。不要选第 6 项 Reset Data。一次启动后用 /log，连续两次用 /logs，避免中途插入其他系统启动。查看 b15 进程策略、EP、vkcache、Device OOM、session-exit 与新 PID。只有实际稳定停留桌面并能继续交互才能通过。
