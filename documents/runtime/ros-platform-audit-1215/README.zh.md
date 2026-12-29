# SDK 和 VM 机器人平台组合验收

本机 x86_64，2026 年 12 月 14 至 15 日。**组合覆盖通过，上游字段无损检查失败，厂商完整验收未完成。**

[逐组合 CSV](cells.csv) 列出 3,744 个语言与测试目标组合。[逐字段 JSON](audit.json) 保存输入来源、版本、原始和重编码摘要、测试路径、各模型来源、二进制和清单摘要。测试入口见 [indexed_clients 运行说明](../../../test/0084.ros-runtime/indexed_clients/README.zh.md)。

## 范围和计数

| 测试对象 | 组合或调用 | 得到的证据 |
| --- | ---: | --- |
| 36 个扩展 × 32 种语言 | 1,152 | 平台样本编码、多内存选择和错误返回，解释器、AOT 均通过 |
| 通用 ABI × 32 种语言 | 32 | 授权及拒绝两条路径，两个引擎均通过 |
| 80 条状态路由 × 32 种语言 | 2,560 | 每种语言读取每条路由的两组真实 VM 输出，5,120 份结果 |
| 38 种安装选择 × 32 种语言 | 1,216 | 逐一计算 bindings 清单并核对 8,712 个不同文件的摘要 |
| C 和 C++ 示例 | 222 个构建 | 36 个平台及通用示例，各测三种 Wasm 目标，两个引擎共 444 次 |
| 扩展版本配置 | 785 | 执行 WAT 版本、配置、类型数和记录数查询，共 1,570 次 |
| 状态驱动 | 2,880 | C、C++、Rust 经配置器、VM 和状态驱动访问本地测试对端，每个样本、目标、引擎均单独运行 |
| 上游字段变更 | 8,384 | 262 个变更分别送入 32 种语言，按实际可调用接口做读值或编解码核对 |

安装器共 38 个选择，含 36 个扩展、`generic` 和 `robot_state`。把最后一项展开后得到 117 个测试目标。80 条路由共用同一状态扩展。基础设施、版本、路由、Go 的两套编译前端和多种 Wasm 目标均不能当作不同厂商。运行测试时核对了 SDK 的平台目录与注册表，未发现可单独安装的第 39 个平台。

最终打包使用独立的 SDK 快照。与上一份清单比对，变更为两份状态平台说明、一份新增的无人值守说明和 test_unattended.py，运行代码与语言绑定的清单摘要相同。快照的生成器检查核对了 7,602 个文件，VM 接口检查核对了 163 个导入。

## 如何阅读结果

- CSV 的 `int` 和 `aot` 只评价所列 VM 路径。扩展中的 C、C++、Rust、Go、Zig、AssemblyScript、WAT 直接运行 Wasm，其他 25 种语言使用本机 SDK 和实际调用 VM 的 Wasm 转接程序。通用 ABI 有 9 种直接客体和 23 种绑定回调。此处测试了一条选定平台调用及其边界条件，不能推断所有调用都通过了验收。
- 状态数据先由 VM 按版本读写并输出到磁盘。解释器使用来自固定输入的记录，AOT 使用改过时间、关节数组或 Digit 状态的另一份输入。C、C++、Rust 另对两份输入均完成两个引擎的驱动往返。WAT、AssemblyScript 运行 Wasm 读取器，其余语言运行各自的本机读取器、投影或桥接。读取断言的深度因 SDK 接口而异。部分读取器只核对路由、种类、计数或电量。
- C、C++ 的扩展测试覆盖私有、共享次级内存。Rust 覆盖混合布局。三者的主目标包括 `wasm32`、`wasm64`、`wasm64_adm16`。转接程序分别检查三组合法请求以及不可见索引、错误地址宽度、越界读写和长度回写等五组拒绝。WASIp1 传输仍使用 memory 0。未把该覆盖外推到全部语言与架构的笛卡尔积。
- 1,216 个包计划由本地安装器计算。C/C++ 示例使用提取的清单文件和单独提供的 SDK 工具链。通用示例使用 SDK 示例源文件。其他语言按实际绑定编译、解释或加载。没有对所有语言执行在线安装和出厂部署。
- 本轮测试及缓存位于项目磁盘 `.tmp`，使用现有 `wrosvendor.slice`，上限 64 GiB，禁止交换。系统临时目录及共享内存均被遮蔽。cgroup 未记录 OOM 或 OOM kill。此表仅统计本机 x86_64，未将其他轮次的主机、QEMU 或硬件 MTE 结果并入。

## 上游接口和包装

对每个扩展选取注册表指定的一种观测记录。固定输入来自 30 个 ROS 消息定义及 6 个其他接口。ROS 使用独立的 rosbags 编解码，并在具有大端样本的 18 个扩展上核对相应样本。其他接口分别使用 Spot 的 Protobuf 点云数据、Fourier 的 LCM 代码、Hello Robot 的 WACC P0 读取函数、LimX 的 C++ 编解码、GR00T 的 DROID 形状与字段映射、wasi-libc 的结构布局。JSON 中的 `sources` 列出实际参考文件。社区接口和结构布局检查的证据范围小于原厂验收。

将原始帧中已有的标量或数组元素逐个改动，保持其他内容不变。36 个原始样本均可往返。改变数据后，**110 个变更被保留，152 个变更又被写回原样本**。这些变化涉及 23 个扩展。以 Unitree 为例，`BmsState` 的 25 个变更中保留了 4 个，`version_high`、`version_low` 和 `status` 的变化都丢失了。Spot 两点 XYZ 样本中，改变第一个点的三个坐标也会丢失。用于读取少数字段时，这种行为可以符合投影设计。使用包装器修改后整帧回发时，调用者必须保留未投影字段，否则可能覆盖有效数据。

| 证据类型 | 数量 | 核对方式 |
| --- | ---: | --- |
| `captured-codec` | 12 种 | Python、C、C++、JavaScript、TypeScript、Lua、Ruby、Perl、PHP、Common Lisp、R、Tcl 实际输出相同。C/C++ 在 Wasm 两种引擎运行，TS 编译后使用同一 JS 库 |
| `typed-codec` | 12 种 | Go、Rust、Zig、AssemblyScript、Java、Kotlin、C#、F#、VB、D、Nim、Odin 逐字节匹配已测量的投影结果，前四种使用两个 Wasm 引擎 |
| `objc+underlying-codec` | 2 种 | Objective-C、Objective-C++ 运行包装方法并调用其公开头文件提供的 C 或 C++ 编解码，未独立实现新编码器 |
| `sdk-read` | 3 种 | WAT、Fortran 和 MoonBit 检查每个输入的公开读取字段和数值位模式 |
| `sample+sdk-c-read` | 3 种 | Ada、Swift、Pascal 运行公开样例和截断检查，变更字段经对应发行包的 C 桥接读取 |

逐语言一致性使用已经测量的投影结果作为参照。原始上游输入另外用于评价无损性。6 种只读路径不计无损往返。下表的分母是单条记录的受测变更位置数。`全保留` 仅限本次输入，任何一行都没有获得整套原厂 API 验收。登记的 3,812 个记录名全部可通过 Python 名称查询，原生方法数来自声明。名称命中不证明参数、返回值、异常、单位、时序和实际调用语义一致。

| 扩展 | 代表接口 | 版本数 | 登记记录 | 声明方法 | 保留变更 | 观测结论 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `abb` | `abb_rapid_msgs/Pos` | 2 | 139 | 508 | 3/3 | 全保留 |
| `agibot` | `aimdk_msgs/JointState` | 5 | 133 | 18 | 4/5 | 有丢失 |
| `agilex` | `scout_msgs/ScoutBmsStatus` | 14 | 20 | 16 | 4/9 | 有丢失 |
| `booster` | `booster_interface/ImuState` | 3 | 44 | 16 | 3/9 | 有丢失 |
| `boston_dynamics` | `bosdyn.api.PointCloud.data` | 5 | 1319 | 16 | 3/6 | 有丢失 |
| `clearpath` | `clearpath_dock_msgs/DockState` | 6 | 96 | 16 | 1/1 | 全保留 |
| `deep_robotics` | `drdds/ImuDataValue` | 21 | 44 | 16 | 4/9 | 有丢失 |
| `dobot` | `dobot_msgs_v4/RobotStatus` | 14 | 294 | 16 | 2/2 | 全保留 |
| `doosan` | `dsr_msgs/LogAlarm` | 15 | 356 | 688 | 3/6 | 有丢失 |
| `elephant` | `myarm_communication/MyArmPumpStatus` | 43 | 196 | 5187 | 3/3 | 全保留 |
| `fanuc` | `fanuc_msgs/ForceSensor` | 28 | 151 | 64 | 4/7 | 有丢失 |
| `flexiv` | `flexiv_msgs/Digital` | 38 | 80 | 55 | 2/2 | 全保留 |
| `fourier` | `simulator_pub_msg` | 107 | 45 | 16 | 5/23 | 有丢失 |
| `franka` | `franka_msgs/Elbow` | 121 | 200 | 64 | 5/10 | 有丢失 |
| `hello_robot` | `Wacc_Protocol_P0.unpack_status` | 175 | 120 | 168 | 5/12 | 有丢失 |
| `kinova` | `kortex_driver/ActuatorCyclic_Feedback` | 55 | 55 | 622 | 4/14 | 有丢失 |
| `kuka` | `kuka_driver_interfaces/KssStatus` | 104 | 67 | 24 | 4/9 | 有丢失 |
| `leju` | `kuavo_msgs/BatteryInfo` | 2 | 17 | 16 | 4/16 | 有丢失 |
| `limx` | `limxsdk::msg::perception_msgs::HeightEstimateResult` | 2 | 18 | 16 | 1/2 | 有丢失 |
| `nvidia` | `isaac_ros_nova_interfaces/EncoderTicks` | 1 | 19 | 16 | 3/6 | 有丢失 |
| `nvidia-groot` | `DROID observation.state` | 1 | 18 | 16 | 3/17 | 有丢失 |
| `nvidia-isaac-ros` | `isaac_ros_tensor_list_interfaces/TensorShape` | 1 | 18 | 16 | 2/3 | 有丢失 |
| `nvidia-isaac-sim` | `Isaac Sim ROS2 Publish Clock / rosgraph_msgs/Clock` | 1 | 19 | 16 | 2/2 | 全保留 |
| `pal` | `pal_device_msgs/BatteryState` | 2 | 18 | 16 | 2/2 | 全保留 |
| `realman` | `rm_ros_interfaces/Jointerrorcode` | 1 | 18 | 16 | 2/3 | 有丢失 |
| `robotis` | `turtlebot3_msgs/SensorState` | 2 | 18 | 16 | 4/14 | 有丢失 |
| `ros` | `geometry_msgs/Quaternion` | 2 | 16 | 16 | 4/4 | 全保留 |
| `ros1` | `std_msgs/Time` | 1 | 20 | 16 | 2/2 | 全保留 |
| `ros2` | `builtin_interfaces/Duration` | 4 | 21 | 16 | 2/2 | 全保留 |
| `trossen` | `interbotix_xs_msgs/JointTemps` | 2 | 19 | 16 | 1/4 | 有丢失 |
| `ubtech` | `grab_demo_msgs/GraspCandidate` | 1 | 18 | 16 | 2/16 | 有丢失 |
| `ufactory` | `xarm_msgs/IOState` | 2 | 20 | 16 | 4/4 | 全保留 |
| `unitree` | `unitree_go/BmsState` | 1 | 43 | 16 | 4/25 | 有丢失 |
| `universal_robots` | `ur_dashboard_msgs/SafetyStatus` | 1 | 96 | 16 | 1/1 | 全保留 |
| `wasi` | `__wasi_fdstat_t` | 1 | 18 | 18 | 4/4 | 全保留 |
| `yaskawa` | `motoros2_interfaces/ErrorInfo` | 1 | 19 | 16 | 4/5 | 有丢失 |

## 重点机型的证据边界

状态测试包括 70 个 MuJoCo 模型、8 个 ROS 2 站点输入和 2 个历史 Digit 协议输入。站点输入通过隔离的 ROS 2 Jazzy 发布订阅得到。各模型及其版本在 JSON 的 `robot_state` 中可查。通用或第三方模型用于检查状态数据传递，不证明设备控制、仿真性能或现役机器人的原厂兼容性。

| 机型 | 实际测试 | 仍缺的证据 |
| --- | --- | --- |
| [Tesla Optimus](https://www.tesla.com/SI) | 通用 MuJoCo 人形模型，明确标注 demo 的 ROS 2 JointState 两种输入 | Tesla 的机型接口、正式模型及设备验收 |
| [Boston Dynamics Atlas](https://bostondynamics.com/products/atlas/) | bd-twins 的 Atlas 模型与两条 ROS 2 路由 | 现役 Atlas 对应的 SDK、模型和设备验收 |
| [Boston Dynamics Stretch](https://bostondynamics.com/products/stretch/) | bd-twins 的 Stretch 模型与两条 ROS 2 路由 | 现役 Stretch 搬运接口、仿真和设备验收 |
| [Agility Digit](https://www.agilityrobotics.com/solutions/digit-5) | roadrunner 的 Digit v3、历史 LLAPI 头文件、两条 ROS 2 路由 | 当前 Digit 版本的授权 SDK、仿真和设备验收 |

[Spot SDK](https://dev.bostondynamics.com/) 的 PointCloud 数据只支持 Spot 相关结论。Hello Robot 与 Boston Dynamics 的产品也分别计量。本轮没有取得四款现役机型的原厂完整验收包。既未向实机发命令，也没有把接口资料缺失解释成厂商不提供接口。

## 回归和验收条件

修复了 Nim 通用能力绑定使用保留字、Unitree WAT 未随包提供 BmsState 读取器，以及 Digit C/C++ 测试把首帧状态当成固定期望值的问题。生成器和 VM 接口检查已通过。完整性检查会拒绝缺项、重复、摘要漂移和错误返回。`strict` 检查到字段丢失时退出 1，本次符合预期。后续只有在所需消息、方法、包装语义、错误路径、许可部署和对应版本的厂商仿真或硬件验收均有独立结果后，才能给出厂商级兼容结论。
