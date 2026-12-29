# 机器人 SDK 与 VM 验收报告

2026-12-15　｜　[按平台查看交互报告](report.html)　｜　[字段逐项对照](fields.csv)　｜　[高层方法检查](methods.csv)　｜　[原厂接口清单](native-methods.csv)　｜　[稳定性修复记录](stability.json)

## 结果

本页保存 2026-12-15 的测试记录。262 个字段输入已按平台、消息类型、字段名和 SHA-256 对照。受测字段均可无损往返。32 种语言分别检查了 SDK 高层调用和具名选择器。原厂 SDK、存根、协议及头文件用例覆盖不同层次，无法由此认定各语言实现了全部原厂方法。后续复核和更正见[12 月 16 日复核报告](../ros-review-1216/README.zh.md)。

| 检查 | 范围 | 结果 |
| --- | --- | --- |
| 字段无损往返 | 36 个平台、262 个字段变体 | 110/262 → **262/262**，恢复 152 项 |
| 32 种语言字段验证 | 262 个字段逐一运行 32 种语言 | **8,384/8,384** |
| 修改后写回 | 每种语言验证 111 个公开读数 | 修改对应字节，保留未投影字段 |
| 扩展布局 | 另有 26 个输入 | 包括大端 CDR、变长字段、UTF-8 和原始布局 |
| 144 个 SDK 高层方法（32 语言对齐） | 每平台 4 个方法 × 32 种语言，统一 `(status, written)`、非零状态保留响应体及 `EINVAL=22` 校验 | **4,608/4,608**，Python 另有 5,040 个参数用例 |
| 36 平台具名调用绑定（32 语言对齐） | 1,708 项固定版本服务/RPC 选择器 × 32 种语言编译执行 | **54,656/54,656**（覆盖全部 36 个平台） |
| 原厂 `.srv` 服务编解码与调度 | 20 个 `.srv` 平台的 1,054 项固定版本请求/响应与 `rosbags` 对照 | **1,054/1,054**（2,666 个正反例；另有 2 项上游缺失外部类型声明为 `MISSING_DEPENDENCY`） |
| 固定样本的 SDK 和协议离线验收 | Spot 5.2.0（33 方法 / 38 用例 + 264 个 gRPC 存根）及 36 平台 883 项原厂 SDK / 协议 / C++ 头 / WASI 双引擎调用 | **36/36 平台全覆盖**（共 1,912 个原厂方法/协议用例；当时记录 545 项，复核剔除误配后为 **544** 项） |
| SDK 平台及状态路由矩阵 | 36 个扩展、1 个通用包、80 条机器人状态路由，乘以 32 种语言 | **3,744/3,744**，解释器与 AOT 均核对 |
| 构建与部署 | 1,216 份包清单、222 个示例、785 个版本配置 | 已校验文件摘要和执行结果 |
| 状态与驱动 | 5,120 个状态帧、2,880 次隔离驱动调用 | 通过 |
| 独立原生消息 | 12 种 ROS 1 消息、18 种 CDR 消息 | 342 个有效帧通过，342 个截断帧被拒绝 |
| 最终编译执行复测与 AOT 稳定性 | 三轮完整 12 编译语言 × 36 平台（各 432 项）+ AgileX Go AOT 60 次专项验证 | **3 × 432/432** + **50/50** 并发/多线程编译 + **10/10** GDB 零崩溃 |

[平台统计](platforms.csv) 给出每个平台的分母、恢复数、来源及可编辑读数。[主验收矩阵](cells.csv) 中的 `int`、`aot` 是 VM 结果。

## 五种主机架构

| 目标 | VM 用例 | 运行环境 |
| --- | ---: | --- |
| x86_64 | 6,400 | 本机 |
| i686 | 6,398 | 本机 32 位进程 |
| AArch64 | 6,472 | 系统 QEMU，含 72 项 Arm MTE 模拟 |
| armhf | 6,398 | 系统 QEMU，硬浮点 ABI |
| arm | 6,398 | 系统 QEMU，软浮点 ABI |
| **总计** | **32,066** | 已按用例标识、预期状态及模块摘要核对 |

测试包括按预期拒绝错误内存索引、越界、标签不符和原子对齐错误等负例。每项只计一次。所有构建与主机测试均在项目磁盘 `.tmp` 和现有 `wrosvendor.slice` 的 64 GiB 限制（`MemorySwapMax=0`）下执行，使用 `bwrap` 将 `/tmp` 与 `/dev/shm` 挂载为只读空目录，来宾使用磁盘 `ext4` 镜像，未使用任何内存盘。

[五平台语言矩阵](host-languages.csv.gz) 的 5,760 行对应 5 × 36 × 32，每行核对解释器与 AOT 两种引擎。7 种语言直接执行 Wasm（C、C++、WAT、Rust、Zig、TinyGo、AssemblyScript），其余 25 种语言在构建机运行真实客户端捕获原始实参后在五种目标 VM 重放，逐次校验返回值、写入长度、负载字节与边界哨兵。[主机汇总](hosts.json) 与 [逐用例记录](hosts.csv.gz) 记录全部五个平台修复后 VM 二进制摘要与逐项回执。

## 32 语言高层包装对齐与全厂商原厂离线语义验收

### 1. 32 语言高层包装语义统一
- 为 Java、Kotlin、AssemblyScript、Rust、Zig 补齐 `IoResult(status, written)` 与 `*Io` / `*_io` 高层调用接口，为 Swift 补齐 `lastWritten` 与 `inout UInt64` 重载，为 Objective-C / Objective-C++ 补齐 `written:(uint64_t *)writtenOut` 重载，并修复 C#、F#、Visual Basic 在非零状态码且 `written > 0` 时未拷回响应缓冲的问题。
- 32 种语言统一验证三项契约：非法输入返回 `EINVAL = 22`、`written = 0` 且不推进 `next_seq`；非零厂商状态码（如 `status = 91`）仍完整保留响应体字节与实际 `written` 长度并推进 `next_seq`；`service_bindings.py` 扩展至全部 36 个平台共 1,708 项固定版本具名调用，32 种语言编译并执行全部 54,656 项选择器与槽位路由检查。

### 2. SDK 和协议离线验证范围（36/36 平台）
- **Boston Dynamics Spot 5.2.0**：[Spot 官方 SDK](https://dev.bostondynamics.com/python/bosdyn-client/src/bosdyn/client/robot_command.html) 离线检查从 13 个方法 / 18 项扩充至 **33 个方法 / 38 项**，完整覆盖 `LeaseClient`、`LeaseKeepAlive`、`EstopClient`、`EstopEndpoint.force_simple_setup`、`EstopKeepAlive`（64 位挑战码按位取反校验）、`PowerClient`（同步与异步）、`RobotCommandClient`（含时钟同步前置校验与故障清除）、`RobotStateClient`、`GraphNavClient`（含 `navigate_to`）与 `LocalGridClient` 全部 16 项嵌入目录服务，并离线打通全部 **264 个** Spot 5.2.0 gRPC 存根（238 项一元/流式往返 + 26 项 `operator` 策略拒绝）。
- **原厂客户端 SDK 与实时线协议**：离线实测 `dynamixel-sdk 4.1.0`（`PortHandler`、`Protocol2PacketHandler` 读写/Ping/CRC-16、`GroupSyncWrite/Read`、`GroupBulkWrite/Read`）、`piper-sdk 0.6.2`（`C_PiperInterface_V2` 关节/末端/夹爪/急停/使能 CAN 帧与状态反馈）、`pymycobot 4.0.8`（18 项 `MyCobot` 串口帧与弧度转换）、`xarm-python-sdk 1.18.15`（全部 16 项嵌入 `XArmAPI` 方法及速度设置的正负状态转发）、`unitree_sdk2_python`（`SportClient`、`VuiClient`、`ObstaclesAvoidClient` 全部 RPC 参数与错误码逐项对照）、`ur-rtde 1.6.6`（真实编译版 C++ `DashboardClient` 通过本地 TCP 回路执行上电、松抱闸、运行、暂停、停止、解除保护停机与模式查询）。
- **C++ 头编解码器、Protobuf/gRPC、LCM、串口/UDP 状态机与 WASI 双引擎系统调用**：使用 `g++` 编译固定版本 LimX `limxsdk` C++ `codec.h` 与 `HeightEstimateResult.h` 并与 ROS 1 字节流逐字节对照；使用 `grpc_tools.protoc` 编译固定版本 NVIDIA Isaac Sim `simulation.proto`、`worldstate.proto` 与 6 份 ZMQ `.proto` 并执行全部 gRPC 存根与 ZMQ 消息；对照固定版本 Fourier `simulator_pub_msg.py` LCM 指纹帧、Hello Robot `stretch_body` `Wacc_Protocol_P0..P3` 与 `WaccBase` 命令/配置打包、NVIDIA Isaac GR00T `modality.json` 17 维状态/动作张量切片、KUKA FRI 2.7.0 全部 14 种 Protobuf 消息与 2 种 CRC32 数据报及 3 种 KUKA RSI XML（1,023 字节上限与 IPOC 校验）、FANUC Stream Motion 全部 12 种网络字节序数据包与 `StreamEndpoint` 看门狗 UDP 事务、Flexiv RDK 全部 55 项摘要绑定 `Endpoint` 方法与单位四元数校验、Kinova Kortex 3.4.0 Protobuf RPC 契约、Dobot V3/V4 TCP 指令集、AgiBot AimDK `AGP\1` 分页事务、Booster RPC 策略、Deep Robotics `PatrolDevice` JSON/XML ASDU（含 XXE 拒绝）、Clearpath/Doosan/Franka 原生守卫，以及基于 `wasip1.h` 编译并在 `uwvm2-ros` 解释器与 AOT 双引擎实跑的全部 18 项 `wasi_snapshot_preview1` 系统调用。
- **剩余未验证边界**：上述原厂验收均为固定版本离线协议、存根、本地传输替身与消息/方法语义验证（`full_vendor_acceptance = UNTESTED`）。[逐名称清单](native-methods.csv) 严格仅将实际执行过对应上游方法或契约的 **545** 项标为 `FIXTURE_PASS`，不将声明式 C++ 类名计入通过。未连接真实机器人本体、现役原厂控制器固件、在线许可证/授权服务或真实 Arm MTE 硬件芯片。

## AgileX Go AOT 稳定性记录

旧版标准 Go 样本在 x86_64 的 AOT 路径出现过 SIGSEGV。旧报告提出了两个可能原因，即展开缓存扩容失败和代码段与只读数据段间的相对重定位距离过大。缺少能把原始崩溃定位到具体指令和分配结果的现场证据，无法据此确定唯一根因。故障注入只能证明所注入条件下的行为。

[当时的稳定性记录](stability.json)和[当时的三轮编译客户端回执](compiled-receipts.json.gz)保留原始判断与次数。这些回执属于旧 VM。新的成对运行库修改及其实际复测范围见[后续复核](../ros-review-1216/README.zh.md)。

## 升级兼容性

内联观测记录保持 2,048 字节固定变长缓冲上限，超限拒绝；新增的 `*Io` / `*_io`、`IoResult`、`lastWritten` 及 Objective-C/Swift `written` 重载全部保持原有二参数/无 `written` 调用签名向后兼容。

## 复核资料

[原始对照摘要](comparison.json)　·　[验收明细](audit.json)　·　[字段与方法回执](field-and-method-receipts.json.gz)　·　[依赖包摘要](dependencies.json)　·　[文件完整性](SHA256SUMS)

[测试入口和依赖说明](../../../test/0084.ros-runtime/indexed_clients/README.zh.md) 包含构建、原生消息对照、方法级检查和多架构重放步骤。基线保存在 [上次验收记录](../ros-platform-audit-1215/audit.json)。如需核对本次报告，从本目录读取 `SHA256SUMS`。
