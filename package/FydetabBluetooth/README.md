# Fydetab Duo macOS 蓝牙

只在传入 `fydetab-bt=1` 时开启独立内核线程。未启用时跳过 MMIO。驱动只使用 AP6275P 蓝牙侧，不写入存储、RTC 时间、PCIe、Wi-Fi 供电及复位线，不配置 IRQ 或 DMA。未做 macOS 实机配对、蓝牙音频或睡眠恢复验证。

## 板级证据

在 iPadOS 的 `boot-59.log:530`、`boot-60.log:528`、`boot-62.log:528` 中，HCI Reset 没有读到完整回复。LSR 0x60 表示读取时发送 FIFO 和移位寄存器均已空，MSR 0x10 表示 CTS 有效。旧版没有统计实际 RX 字节数，这些值无法区分迟发、部分接收和全程静默。

FydeOS 采样的 `clk_summary.txt:78,410-413,1095` 显示 HYM8563 32768 Hz、UART9 24 MHz、APB 100 MHz。`gpio.txt:7-10` 记录了主机唤醒输入、电源和模块唤醒高电平。这些记录不能证明进入 macOS 时 CLKOUT 的实际状态。

[板级设备树](https://github.com/Linux-for-Fydetab-Duo/linux-fydetabduo/blob/d3afa2e0da9b98db0969234bfa5a3c6138c082b3/arch/arm64/boot/dts/rockchip/rk3588s-fydetab_duo.dts#L394-L404) 选择 UART9 M2。GPIO3_D2 至 D5 顺序为 RTSn、CTSn、RX、TX。按 [M2 引脚配置](https://github.com/Linux-for-Fydetab-Duo/linux-fydetabduo/blob/d3afa2e0da9b98db0969234bfa5a3c6138c082b3/arch/arm64/boot/dts/rockchip/rk3588-base-pinctrl.dtsi#L3378-L3398) 写入 D4、D5 上拉，使用独立 4 KiB 页映射 VCCIO3_5。只改相关字段并回读。参考 [Rockchip rfkill 时序](https://raw.githubusercontent.com/rockchip-linux/kernel/develop-5.10/net/rfkill/rfkill-bt.c#L318-L350) 上电 20 ms 后将 RTSn 拉低 100 ms。这一步通过 UART MCR 实现，GPIO3 数据和方向寄存器保持只读。参考板级 bluetooth-fix 的一秒稳定等待。

### 共用时钟和控制器断电

[板级设备树的蓝牙节点](https://github.com/Linux-for-Fydetab-Duo/linux-fydetabduo/blob/d3afa2e0da9b98db0969234bfa5a3c6138c082b3/arch/arm64/boot/dts/rockchip/rk3588s-fydetab_duo.dts#L394-L404)指定 HYM8563 提供外部时钟。RTC 早期初始化在启用板级电源并且参数精确为 `fydetab-bt=1` 时检查 CLKOUT。它沿用电源驱动的 `gI2c6`，与 RTC 和 SC8886 共用每笔总线事务的锁，检查发生在注册 RTC 回调和启动其他客户端之前。只在输出关闭时写 HYM8563 的 `0x0d`，保留其他位，开启 32768 Hz 并回读。启用中的其他频率保持原值。读写或回读失败只报阶段，不重试写入，不阻止 RTC 和 UART 初始化。Wi-Fi 共用该时钟，蓝牙退出不会将其关闭。

`boot-59/60/62` 的 `GPIO0_D4` 是 BT_EN，高电平有效。三次初始化时 `DR_H` 和 `DDR_H` 都为 `0x180`，第 12 位均为零，外部采样第 28 位为一，即输入高。采样不能判断上拉位置。另一路 `GPIO3_D4` 是 UART9 RX。若 BT_EN 或 DEVICE_WAKE 已为输出高，驱动返回 `bt-in-use` 并放弃接管。BT_EN 初始为高且允许接管时沿用同板启动脚本的 2 秒断电间隔，初始为低时保持 50 ms。

若 GPIO 接管未完成，先恢复方向再恢复输出锁存值。成功接管后，退出时只拉低 BT_EN，恢复 UART 引脚和 `GPIO0_C6`，保持 BT_EN 为低电平输出，并在恢复前后检查电平。主机注入 Reset 静默和输入高时，旧版释放后 BT_EN 再次读高，修订版保持低。旧日志无法证实控制器完全静默，实机仍需核对时钟、HCI Reset、固件和系统接管。

## 如何判读

1. 先检查 `fydetab-bt:`。已占用的 UART、引脚、复位或上电输出会阻止启动。`loop-*` 表示未把 UART 接到模块前内部环回已经失败。16 帧 8N1 在 115385 波特率下理论传输时间约 1.39 ms，实测值含线程调度。环回通过只证明片内路径。
2. `cts-timeout` 是对端未允许完整发送。`tx-not-empty` 表示等待结束时发送尚未排空。`rx-line` 为串口错误，`rx-failed` 需配合 RX 字节数看是否有半包。只在首次 Reset 完整发出、移位寄存器清空且没有收到任何字节时切换到手动 RTS 再试一次。首次发送后进入手动 RTS 的 600 ms 等待时，若已排入数据，先只读校验并停止重发。第二次等待结束时也检查 FIFO。普通命令的发送和接收共用 400 ms，最多消费 16 个事件。若复位发送截止时还未收到字节但后续发现队列有内容，允许一次仅接收的有界处理，仍检查超时、类型、长度、状态、命令码和信用。
3. `pads` 三个十六进制数是上电前、上电稳定后和 Reset 完成或失败时的 GPIO3_D2..D5 输入采样，位 0 至位 3 依次对应 RTSn、CTSn、RX、TX。GPIO 采样不能替代示波器。`hostwake` 和 `cts` 的 1 表示采到低或未断言，2 表示采到高或已断言，3 表示两种状态均出现。GPIO0_C5 保持输入，不主动驱动。
4. Broadcom 厂商 15 且 [UART ROM subversion 为 0x1111](https://raw.githubusercontent.com/torvalds/linux/master/drivers/bluetooth/btbcm.c#L485) 才加载本地固定 SHA-256 的 BCM4362A2.hcd。构建脚本验证文件，运行时检查所有命令的结构和末帧。只下载到易失 RAM，每帧检查匹配的 Command Complete。总预算 24 秒，在每帧开始前检查。重新 Reset 并确认固件版本后，只读查询本机地址，转换为网络字节序再判断组播位。全零、全 FF、其他全同、组播、模板分别报告 `bdaddr-zero`、`bdaddr-ff`、`bdaddr-uniform`、`bdaddr-group`、`bdaddr-template`。模板条件沿用同板 iPadOS 策略，包含 AP6275P 参考前缀和三条已知单播占位值。失败时拉低蓝牙电源并还原寄存器，不写地址，不打印地址。
5. `worker start_ms` 记录独立线程启动时刻，`wait_ms=5000` 保留现有等待，直到设备节点和共用引脚的准备时序有实机证据。`stages` 在请求注册服务后或提前失败时打印一次。`map_ms`、`rom_ms`、`firmware_ms`、`tty_ms` 和 `service_ms` 分别代表映射完成、读到 ROM 版本、补丁后版本核验通过、创建串口成功和异步注册请求返回。它们与 `start_ms` 一样按开机起毫秒计，零表示尚未到达该阶段。`off_ms` 记录请求的断电等待时间。零表示未完成引脚接管，50 表示初始为低，2000 表示初始为高。它不测量外部供电轨的实际电压。`registered` 仅记录此时的注册状态位，异步请求返回时为零可能是正常现象。
6. `cu.BLTH ready` 表示已创建 root 专用 BSD 设备并请求异步发布 bluetooth IOService。`cu.BLTH opened count` 是成功打开次数，不包含离线或占用时被拒绝的请求。用户态服务是否接管，以及设置能否配对，仍需独立验证。串口固定 115200，客户端 termios 设置仅保存在虚拟接口。底层参考 UniXNU-pipa-macos27 的 BSD 串口方案，未移植其用户态修改。持续轮询只在设备就绪后发生，未打开时每 100 ms 检查一次，打开时每次最多收发各 64 字节。

## #19.3 首次应答

- GPIO0_C5 若在探测前已配置为输出，返回 `hostwake-output`，不会接管该引脚。在上电 20 ms 后、正式发包前和重发前检查 BT_EN 与 DEVICE_WAKE。CTS、手动 RTS 回读和 UART 接收线错误单独报告。
- ROM Reset 的状态和完成事件各有 7 个字节。以 115200 8N1 传输，单份事件约 608 µs，可能在 1 ms 的末次轮询中间到达。已收到前缀时，截止后最多再取 FIFO 里已有的 14 个字节，不等待新字节。这个上限与整条会话收到的累计字节数独立。校验失败或缺少末尾时不重发。
- `late_ack=1` 表示完整、通过校验的 Reset 应答经过补读或只读处理。这个标志不能证明补丁、设备注册和配对成功。`reset-no-rx` 时结合 `tx`、`rx`、`lsr`、`msr` 及 `pads` 查看供电、串口与流控。固件下载后的 Reset 不走此补读逻辑。

## 主机测试

从 macOS 外置仓根运行。第二条命令可不传固件，仅测串口队列。模拟测试不访问控制器。

```sh
clang++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all package/FydetabBluetooth/tests/test-bluetooth-host.cpp -o "$TMPDIR/bt-host"
"$TMPDIR/bt-host"
python3 -B scripts/test-fydetab-bluetooth.py --hcd "$FYDETAB_FW_DIR/BCM4362A2.hcd"
```
