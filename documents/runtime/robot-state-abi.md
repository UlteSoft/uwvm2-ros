# 机器人状态扩展的 Wasm 兼容性与性能验收

2026 年 12 月 13 日。**可证明的全覆盖范围是本项目发布的 3 种 Wasm 客户端 ABI、80 个只读配置和 6 个扩展导入。** 现役 Optimus、Atlas、Stretch、Digit 的整机 SDK、控制接口、原厂仿真和实机性能仍未获验收。

[本机逐项数据和 SHA-256](robot-state-abi-20261213.json) · [复核程序](../../test/0084.ros-runtime/verify_robot_state_evidence.py) · [初版记录及资产出处](robot-state-qualification.md)

## 接口与参照物

| 对照范围 | 已验证 | 边界 |
| --- | --- | --- |
| WROS `robot_state.v1` | `version`、`profile`、`wire.encode`、`wire.decode`、`feedback.submit`、`feedback.take` 均经 C 和 C++ 客户端执行。WRS1 的 75 个原合约逐项相同 | 无伺服、动作、急停或任务接口。外部进程持有模型、ROS 环境或设备凭证 |
| [ROS 2 Jazzy JointState](https://github.com/ros2/common_interfaces/blob/jazzy/sensor_msgs/msg/JointState.msg) | 四个 `-site-full` 配置保留秒、纳秒、frame_id、原始名称顺序、位置、速度、力矩。覆盖三种数值通道的 8 种组合。rclcpp 164 例、rclpy 100 例逐字段相等 | WRJ1 最多 128 个关节，单名 1 至 95 字节，frame_id 至多 255 字节，记录至多 15,380 字节。要求 UTF-8、无 NUL、有限数值。现场要求非空唯一的关节白名单。CDR 与 WRJ1 不能直接替换 |
| [历史 Digit LLAPI 头文件](https://github.com/osudrl/roadrunner/blob/55a092eb326f18606d61ed69c6120ae78bb9596d/sim/digit_sim/digit_ar_sim/llapi/lowlevelapi.h) | `agility-digit-observation` 对照 `llapi_observation_t`，覆盖时间、错误位、电池、基座、IMU、20 电机、10 被动关节。原生结构与 872 字节 WDO1 双向转换。保留原 20 电机 WRS1 子集 | 使用固定版本头文件和合成观测。未运行厂商控制程序，不能推断现役 Digit 或 Arc 接口 |
| SDK 安装与部署 | 三种绑定包逐文件校验，Python 12 项、部署器 Rust 49 项测试通过。注册表同步检查及 VM 扩展合约检查通过 | C 与 C++ 用于 Wasm，Python 用于现场和工具。没有为此扩展发布 Rust 绑定 |

四款机器人均未取得可供本次复核的现役原厂控制 SDK、完整仿真资产和实机访问权限。公开资料分别见 [Tesla 开发者平台](https://developer.tesla.com/docs)、[Atlas](https://bostondynamics.com/products/atlas/)、[Stretch](https://bostondynamics.com/products/stretch/) 与 [Agility 的 Isaac Lab 实践](https://www.agilityrobotics.com/content/crossing-sim2real-gap-with-isaaclab)。站点名称只选择 WROS 合约。它不能认证设备来源。接入现场仍需核对厂商版本、发布者身份、关节定义、单位、时间基准及授权。

## 五平台矩阵

目标集合从配套 SDK 的 `install/install.py` 中读取 `GUEST_PACKAGE_ABIS`。使用 Clang 23.1.5 和对应 wasm-ld 编译独立的 C 与 C++ 模块。每个格子执行 80 个配置 × 2 种语言 × 解释器和 LLVM AOT 两种模式。每例都经过真实 VM、独立原生驱动、Rust 附件配置和只读来源进程，核对响应、截断拒绝和编解码结果。通过的 C 与 C++ 用例分别计数。对 480 个模块及其样本重新编译和生成，逐字节比较均一致。

| 宿主 | wasm32-wasip1 | wasm64-wasip1 | wasm64_adm16-wasip1 | 签名通过 | 错路由拒绝 |
| --- | ---: | ---: | ---: | ---: | ---: |
| x86_64 本机 | 320 | 320 | 320 | 95 | 4 |
| i686 本机 | 320 | 320 | 320 | 95 | 4 |
| aarch64 QEMU | 320 | 320 | 320 | 95 | 9 |
| armhf QEMU | 320 | 320 | 320 | 95 | 9 |
| arm 软浮点 QEMU | 320 | 320 | 320 | 95 | 9 |
| 合计 | 1,600 | 1,600 | 1,600 | 475 | 35 |

- 4,800 次运行使用最终驱动。样本哈希针对实际观测，模块哈希针对写入本次运行绝对截止时间之前的模板。测试端在启动时写入截止时间。独立编解码 WAT 对照模块使用受限的 Wasm32 指令集。标准 32 位与 64 位客户模块经 WABT 校验，64 位启用 memory64。ADM16 使用配套工具链和内存标签，在 VM 实际运行。
- 三种发行目标描述指针宽度和项目扩展。它们与 [WebAssembly 核心规范版本](https://webassembly.org/news/2025-09-17-wasm-3.0/) 是不同维度。这些用例不涵盖每条 Wasm 指令、WASI 全部系统调用、每一种 ADM 位宽、SDK 中其他语言或其它机器人扩展。
- ARM 使用 QEMU 10.2.1 整机仿真，Linux 6.8.0-147，armhf 与 arm 运行在 AArch32 兼容模式。虚机使用已对照的观测回放。MuJoCo 和 ROS 2 在本机运行，未将 ARM 回放计作原生物理仿真。
- 签名部署单独使用离线系统虚机，五种架构均运行对应的部署器、验签工具、VM 和驱动。每个平台先按配置选择解释器或 AOT，执行 80 个 WAT 场景。再用新增的 5 个合约 × 3 种 ABI 运行 15 个 C 客户端，后者使用解释器、独立授权的编解码和稳态时钟。该组对照没有遍历全部语言和引擎组合。
- 35 批签名试验均使用临时测试信任根、ES384 签名、签名 ELF、受控本地 Unix 流与独立身份。每批还拒绝一次错误读取路由。没有生产凭证。初期高并发虚机发生调度超时，分批重跑，保留生产监管时限。仅在测试配置器中为整机模拟的进程等待提供显式选项。

一次 aarch64 上的 C ADM16 运行中，宿主 QEMU 进程收到 SIGSEGV，退出原因未确定。原批次没有完成标志，整批从统计中排除。相同的 40 个配置、两种模式使用原构件拆成四批独立重跑，复核要求每批都有完整结束标志和无重复的通过集合。中断记录的摘要保存在 `interruptions`。这项运行环境风险仍需与虚机内的通过结果分开判断。

## 连续仿真和中间件

使用 [MuJoCo 3.9.0](https://mujoco.readthedocs.io/en/stable/APIreference/APIfunctions.html) 的 CPU 引擎。70 个模型各步进 1,000 次。每次对照独立 `MjData` 的时间戳、具名铰链与滑动关节位置和速度，检查引擎警告并逐帧回编码。合计 70,000 个参考帧。另以 [MuJoCo 通用人形示例](https://github.com/google-deepmind/mujoco/blob/e55fff5dea6f1d5dd7963ca52eecc41d05ad0922/model/humanoid/humanoid.xml) 运行 1,000 步，单列为 `generic_example`。

| 站点 | 动态输入 | 关节数 |
| --- | --- | ---: |
| Optimus | 通用人形示例，名称带 `demo/` 前缀，未使用 Tesla 机身参数 | 21 |
| Atlas | [bd-twins 独立模型](https://github.com/edsonpetrinijr/bd-twins/tree/a989488aba685e3084143ade39805ce31526f557)，无仿真执行器 | 28 |
| Stretch | 同一项目的波士顿动力近似模型，无仿真执行器 | 10 |
| Digit | [OSU Roadrunner Digit v3 研究模型](https://github.com/osudrl/roadrunner/tree/55a092eb326f18606d61ed69c6120ae78bb9596d/sim/digit_sim) | 30 |

[连续读取](../../test/0084.ros-runtime/robot_state_stream.py)覆盖 70 个模型。[四个完整站点](../../test/0084.ros-runtime/robot_state_ros_stream.py)还通过独立 Jazzy 环境内的真实发布和订阅，使用 Fast DDS 的 UDPv4 传输。每个组合保持一次驱动连接，按请求步进。现场逐字节比较参考帧，客户端再检查字段、顺序对应的逐帧校验值和完整编解码结果。FNV 仅用于测试定位，轨迹和构件使用 SHA-256。

共 74 个来源 × 2 个本机 ABI × 3 种 Wasm 目标 × 2 种引擎 × 1,000 帧，合计 **888,000 帧**，其中 48,000 帧经过 ROS 2。该项使用 C 客户端，同一资产重复测试。另有本机 320 个单帧链路检查和 32 个 ROS 站点检查。上述数量不得相加推算独立模型或厂商数量。按请求同步传输只验证内容与顺序，不能据此估算带负载行走、真机采样率或实时控制表现。

## 性能对照

倍率取旧版耗时除以新版耗时。超过 1 表示提速。详细记录保存分组的中位数、P95 和原始轮次统计。计时在本机执行，未使用 QEMU 时间推算原生 ARM 速度。

| 测量对象 | x86_64 | i686 | 取样 |
| --- | ---: | ---: | --- |
| 相同输入的 VM 编解码导入 | 1.729× | 1.735× | 6 个原配置 × 2 引擎 × 编码与解码 |
| 四站点从 WRS1 升级到 WRJ1 | 0.917× | 1.069× | 每架构 16 组。按关节名对齐，比对时间和数值 |
| 原 Optimus 站点单独复测 | 1.010× | 1.065× | 关闭并发系统虚机后，5 轮 × 4 组 |

[Wasm 内计时程序](../../test/0084.ros-runtime/benchmark_robot_state.py) 在同一逻辑 CPU 上按旧、新、新、旧顺序启动。预热 500 次，每轮每版本取 22 批，每批 12,000 次。计时使用单调时钟，每批结束后核对长度与全部输出字节，排除启动和编译。各组先求每轮中位耗时的比值，再取轮间中位数与各组中位数，即数据中的 `paired_speedup`。除单项复测外均为 3 轮。

首轮实验的 48 组中 45 组提速。其余均为 WRS1 原 Optimus 站点的 AOT 路径，x86_64 编码、解码和 i686 编码分别为 0.9935×、0.7571× 和 0.8408×。最慢组耗时约增加 32%。之后的独立复测未复现同幅度下降。升级至保留完整字段的 WRJ1 时，x86_64 的耗时中位数约增加 9%。因此不能保证每组更快。

Python SDK 在 75 个原配置上复用已校验的布局与二进制结构，编码和解码的中位提速分别为 **4.607×、5.520×**。每配置 21 批，每批 60 次，逐批轮换次序。VM 对已注册的关节集合直接核对数量和规范顺序，先验证长度和浮点值，再处理输出。现场模拟进程预先保存关节索引，按帧检查引擎告警。

### ROS 2 官方序列化对照

同一 28 关节、三个数值通道俱全的 ROS 2 消息，单位为纳秒每次。对照还覆盖 10、20、128 个关节。C++ 每项为 21 批 × 4,000 次，Python 为 21 批 × 500 次。表中给出每批平均值的中位数。

| 路径 | 官方 CDR 编码 | SDK WRJ1 编码 | 官方 CDR 解码 | SDK WRJ1 解码 |
| --- | ---: | ---: | ---: | ---: |
| C++ rclcpp | 825.04 | 210.45 | 784.17 | 294.41 |
| Python rclpy | 4,765 | 4,115 | 9,319 | 7,332 |

Python 计入与 ROS 消息对象之间的转换。两种格式携带相同的受支持字段，编码与内存分配策略不同。这里比较的是本机序列化成本，不含 DDS 传输、驱动、签名验证或物理设备时延。

### MuJoCo 官方引擎对照

每项 21 批 × 40 次。单位为微秒每帧，取中位数。

| 模型 | 单独 mj_step | 步进并按名称读取 | 旧 SDK 读取 | 新 SDK 读取 |
| --- | ---: | ---: | ---: | ---: |
| Atlas 近似模型 | 20.72 | 52.06 | 116.95 | 30.99 |
| Stretch 近似模型 | 9.31 | 20.91 | 79.51 | 16.60 |
| Digit v3 | 48.68 | 83.98 | 154.56 | 60.42 |
| OSRF Atlas v5 | 123.50 | 156.88 | 223.85 | 133.53 |

SDK 读取包含步进、选取关节、验证和打包。与单独步进相比，每帧增加约 7 至 12 微秒。上述结果支持本机接口性能比较，不能证明达到未取得的厂商 SDK 端到端性能。

## 复核

所有构建、缓存、测试工作目录和系统虚机镜像位于项目磁盘 `.tmp`。使用已有的 `wrosvendor.slice`，内存上限 68,719,476,736 字节，交换上限 0。系统虚机使用 ext4 根盘，关闭外部网络。未使用系统临时目录、共享内存盘或内存根盘。

在 VM 仓库根目录执行。需要配套 SDK 和部署器工作树。日期后缀的 JSON 为本地生成的验收记录，按仓库约定不纳入 Git。跨机器复核须单独携带该记录，或用 `--report` 指向副本。保留原始验收目录时，脚本会复查本机和虚机日志、签名部署串口结果、连续测试、模块模板、样本与程序摘要。没有原始目录时，省略 `--lab "$LAB"` 可仅核对源码、配置、统计和记录的内部一致性。复核不是第三方签发的证书。

```sh
VM="$PWD"
SDK="$VM/../uwvm2-ros-sdk-v2-new"
DEP="$VM/../wros-deployer"
LAB="$VM/.tmp/robot-adapters-1213/partners/v2"
systemd-run --user --quiet --scope --slice=wrosvendor.slice \
  env TMPDIR="$VM/.tmp" TMP="$VM/.tmp" TEMP="$VM/.tmp" PYTHONDONTWRITEBYTECODE=1 \
  bash -ec 'cd "$1/.tmp" && shift && exec python3 "$@"' verify "$VM" \
  "$VM/test/0084.ros-runtime/verify_robot_state_evidence.py" \
  --sdk "$SDK" --deployer "$DEP" --lab "$LAB"
```

复跑输入与脚本按以下位置组织。

1. 按 SDK 的 `platform/robot_state/README.zh.md` 取得固定版本的模型、头文件及本机 Jazzy 环境。用 `tests/samples.py` 生成样本。用 `tests/trajectory.py` 生成逐模型 JSONL 及单独标识的通用人形轨迹。测试目录和缓存继续使用上述磁盘及资源限制。
2. [robot_state_abi.py](../../test/0084.ros-runtime/robot_state_abi.py) 接收 `--sdk`、`--samples`、`--output`、`--target`、`--language`、`--compiler`、`--host`。每种目标和语言使用独立输出目录。`--host` 是对应 ABI 的 `uwvm2-ros`、`state-driver`、`attachment-provisioner` 所在目录。显式指定编译器时生成样本和模块，只指定宿主时复用生成的文件。
3. 编译器包装脚本的第一个参数为 `wasm32`、`wasm64` 或 `wasm64_adm16`，其余参数直接传给 Clang。公共设置为对应的 `--target=wasm32-unknown-wasip1` 或 `--target=wasm64-unknown-wasip1`、`-ffreestanding -O3 -ffp-contract=off -nostdlib -Wl,--no-entry -Wl,-z,stack-size=16384`。C++ 追加 `-fno-exceptions -fno-rtti`。ADM16 追加 `-madm -mwasm-adm-bits=16 -Wl,--memory-adm-bits=16 -mmte -fsanitize=memorytag -Wl,--memtag-memory`。
4. 连续测试指定 `--sources`、`--traces`、`--sdk`、`--output`、`--compiler`，按需多次指定 `--host` 和 `--target`。模型测试输入 70 条轨迹。站点测试输入再含通用人形那一条，并提供 `--generic-humanoid-xml` 和 `--ros-runner`。后者在独立的 UDPv4 测试图中启动 SDK 的 `tests/ros_relay.py`，标准输入输出专用于带长度的测试数据。
5. 签名及部署的权限配置见部署器 `document/zh/robot-state.md`。验收目录下 `tools/` 的构建、签名、离线镜像和数据汇总程序依赖本工作区工具链与目录。验收报告公开摘要，不分发私钥、第三方模型或原始虚机磁盘。
