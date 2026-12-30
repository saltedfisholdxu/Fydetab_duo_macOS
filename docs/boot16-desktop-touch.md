# Boot #16 桌面合成、图标链接与触摸对照

用户于 2026-12-28 13:16:25.745（Asia/Shanghai，UTC+8）反馈 Boot #15 第 4 项。密码框正常，桌面壁纸黑，弹 WindowServer 报告，Dock 多个图标为空，Mail 打开后卡住。故障的精确时刻未知。下面行号对应 boot-53.log，604359 字节。随后收到的 boot-54.log 为 iPadOS 关机。

## 实机证据与因果边界

- 第 81、264、362–398、5012–5065 行。机型 Mac17,11，Himax 就绪，HID mode=1，触摸有按下和抬起。macOS 27.3 26C5035r 的本地 UniversalMac IPSW 支持 Mac17,11，ADT 包含 K114cAP 和 Mac17,11。[Apple 机型表](https://support.apple.com/en-ge/108052) 对应 14 英寸 PROLED XDR MacBook Pro。[Apple 触屏说明](https://www.apple.com/newsroom/2026/10/apple-unveils-groundbreaking-macbook-pro-with-proled-xdr-display/) 介绍了该系列的触摸功能。现有机型标识无法代替本板的 HID 报告、触摸路由与 Mali 图形驱动。
- 第 887、1029、1110、1954–2078 行。WindowServer[170] 只启动一次，SecurityAgent 跳过插件，解锁后正常退出，Dock、Finder 和图标服务启动。usermanagerd 四次以 0x6 退出。第 1972 行 WindowServer 线程有 CPU 占用告警，报告进程早于后面的 38 MiB 分配失败。未见 WindowServer 退出或换 PID，未见内核 panic。照片缺少报告时刻与异常类型，无法将弹窗归给这次内存错误。
- 第 2600、2626、5050–5051 行。单次管线创建最慢 145747 ms，发生在 Mail 之前。更新 PanVK 会改变缓存身份，首次冷启动不能验证跨重启命中。未移除 IOSurface 等待。第 2685–2711、2915–2939 行两组壁纸进程已取得图形设备，后续提交采样没有增长，不能据此断言资源丢失或解码故障。
- 第 3761、3984–3985 行。Mail[748] 打开 MaliClient 时被 MACF 拒绝。照片的 Add Account 提示服务器通信异常。未见 Mail 退出；未修改权限、认证、报告或邮件设置。第 4024、4492 行，+312 至 +339 秒显示帧 1775 → 1790，GPU 提交 100482 → 113502。第 5055 行 +373 秒已到 1861 帧，不能断言 GPU 永久挂起。
- 第 3567、4481–4521、4704、5026、5062 行。两个不同采样点 WindowServer 自有缓冲记录 787 → 2032 MiB；图标服务 1024 句柄时为 652 MiB。这些是各自采样，不能相加当全局峰值。两笔 0x2600000 即 38 MiB 的内核分配返回 3，随后图标服务和 WindowServer 先后报告 endEncoding 设备内存不足。KERN_NO_SPACE 无法单独证明物理内存耗尽。第 310 和 340 行还另有两笔早期 8 KiB 失败。

## 改动与反证

1. 显存。M2V 将多个已录制的子命令交给主命令执行。PanVK 把子命令的 TLS 大小上推，即使主命令没有自己的描述符也会申请临时缓冲。G610 的最高核心号加一为 19，按 2048 个槽和每线程 1024 字节计算恰为 38 MiB。另有命令池会保留大缓冲。日志没有逐笔调用栈，尚不能量化两处各自占比。scripts/stage-icon-tls.py 只让 WindowServer 和 iconservicesagent 在命令缓冲重置或清理时归还大 TLS 缓冲，并只在这两者的主命令 CPU 和 GPU 描述符均为空时跳过冗余申请。保留子命令、混合绘制、64 KiB 普通池、屏障和完成等待。代价可能是重分配增加，复测关注池外回退和锁等待。
2. 图标。第 3774 行起共有 357 行包含 custom_fn，全来自图标服务，包含重复报告。旧前端在函数描述符的两个创建分支都丢弃了 specializedName。0005 只给 iconservicesagent 显式声明的 custom_fn 保留别名，0006 仅在单个私有链接函数和同名可调用引用时改写本次解码副本。原入口、常量、签名校验保留。编译与归档键区分别名。插件前八次记录 b16 private alias。主机可以重现这一失败并验证修正，板端是否实际提供该别名仍待检查。
3. 触摸。第 7 项保留两个独立选项，Touch HID 只将 offline-hid-input 从 1 改为 2，Bound FPK 仅增加 mali-panvk-fpk=bound。基础参数不含重复 HID 键。第 4 和 8 项继续使用单指模拟指针。模式 2 独立上报最多十个触点，未验证 macOS 是否识别该 HID 或支持手势。若系统没有接收触摸，直接用键盘套触控板继续本轮测试。

## 主机验收

原仓分支 fix/boot16-windowserver。复用 Boot #14 内核 e40e427950548424609d079a8952d43a3aeb1358aed6197b8264bd12d0d299fe。反汇编核对 32 KiB 线程栈、16 KiB 中断栈、会话事件。0xfffffff00c3e720c 比较模式 2，0xfffffff00c3e7214 调用 native_hid_touch_allocate。macOS 独立编译三组 CSF 和 Rust 桥接库，保留 fat LTO、codegen-units=1、8 MiB 编译栈与 TileReach 限制。v10/v12/v13 均有两次进程名比较和跳过无用 TLS 的分支。插件 0x16d40 调用 0x98840 的别名设置函数。

- 10 组 macOS 主机测试、21 项共享脚本测试、SDMMC、14 个非法菜单、100 组插件策略、1296 组通道映射、4 个系统库的导出符号比对、提交探针和 OOM 回放通过。
- python3 -B scripts/test-icon-tls.py 验证 176 次分配分支和 440 次重置清理。python3 -B scripts/test-touch-hid.py 验证多指报告、坐标和抬起。另用真实前端方法加模拟桥接验证 128 个组合，均有 ASan/UBSan。
- python3 -B scripts/test-metal-alias.py 读取主机系统库。3 种 RenderBox 片元与 7 种 IconRendering 实现共 21 组通过 AIR 专门化、模拟 Vulkan 1.3 配置的 SPIR-V 编译和缓存回读。丢失别名、错误别名、公开列表、签名不匹配均正确拒绝。无板端 GPU 测试。
- 8 个插件包条目、4 个严格签名和信任缓存核对通过。插件 SHA-256 为 5bc1a47b91fef6e1bc012c3fa33a50ddc68d03be917f141b8276d9e54b5ce923。四项打包验证通过，含确认附加参数最多 932 字节。打包产物中 macOS 的 ADT、GPU 附件和信任缓存发生变化，内核及 Data 种子不变。合并时保留 iPadOS 源 28b59c1c572e178e326e430c59374e1258215ade0e9b6250d04755ca80913bcb。
- 2026-12-28 13:52:42 UTC+8 完成首次 HTTP 回读，双启动 ESP SHA-256 为 4e3cde7645bf1e2f2dcd0396981a1c4c779dc36da2873a673abb2503312944ce。模拟分区写入、mcopy 两套各五文件、256 MiB HTTP 逐字节比对、短入口和 userdata 路由限制通过。未写实体卡。

## 一次启动联合实测

已刷 Boot #16 直接选 **7 → Touch HID**。成品菜单与第 4 项共用 53 个参数，只有 `offline-hid-input` 从 1 变为 2。桌面修复和日志都保留。无需先启动第 4 项。

1. 用键盘套登录，观察密码框、壁纸、Dock 图标和 WindowServer 弹窗。
2. 打开 Finder 中能滚动的目录，在屏幕上试单指点选和双指滚动。若没有反应，使用键盘套触控板继续，记录哪些输入有效。
3. 最后再开 Mail，观察窗口内容和交互是否正常。无需添加账号。若卡住，记录最后可操作的界面。
4. 回到 FydeOS，先用 `/log` 回传本次日志，再做其他启动测试。核对 HID 模式、b16、alias、custom_fn、38 MiB 分配、进程退出及末段帧进度。手势是否生效以屏幕观察为准。

只有需要定位异常时才追加对照。第 4 项恢复单指模拟鼠标，第 8 项在第 4 项基础上关闭图标进程的 Metal，图标可能缺失。第 7 项的 Bound FPK 属于独立对照。不要选第 6 项 Reset Data。
