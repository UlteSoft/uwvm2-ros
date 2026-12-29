# 机器人只读接入验收

本文保留 75 个配置的初版记录。更新后的 80 个配置、连续仿真、签名部署及性能结果见[三种 Wasm 目标的五平台验收](robot-state-abi.md)。

日期为 2026 年 12 月 13 日。逐项结果见 [验收记录](robot-state-qualification-20261213.json)。记录含五个架构的 VM、驱动、部署器和验签程序 SHA-256，运行日志摘要，75 个配置的关节数、响应大小及样本摘要。日志路径相对于项目 `.tmp/robot-adapters-1213/partners`。

## 覆盖边界

使用官方 MuJoCo 3.9.0，对 70 份配置分别执行两轮八步仿真，逐关节核对引擎的原始位置、速度、时间戳和 WRS1 解码结果。传统矩阵另有 36 个既有配置完成加载与步进复检，其模型与新目录存在交集。没有按两套目录相加统计厂商数。

| 资产 | 记录 | 公开来源 |
| --- | ---: | --- |
| 多厂商模型 | 66 | [Google DeepMind MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie/tree/526cc497b73413ecd990200b926be9357c6e6b26)，模型许可和真实性级别各不相同。 |
| Atlas 与 Stretch | 2 | [bd-twins 独立模型](https://github.com/edsonpetrinijr/bd-twins/tree/a989488aba685e3084143ade39805ce31526f557)，分别读取 28 和 10 个关节。两者均没有仿真执行器。 |
| Atlas v5 | 1 | [OSRF DRC 历史描述](https://github.com/osrf/drcsim/tree/020259c1a12f5cb12fe0dc5151fdbd5a2edbeb68)，使用简化碰撞几何和 Multisense v4 头部。 |
| Digit v3 | 1 | [OSU Roadrunner 研究版](https://github.com/osudrl/roadrunner/tree/55a092eb326f18606d61ed69c6120ae78bb9596d/sim/digit_sim)，读取 30 个具名关节。 |
| Digit LLAPI | 1 | 同一研究仓库保存的历史 `lowlevelapi.h`。用合成观测验证全部 20 个电机的名称、位置、速度及力矩映射。 |
| 现场 ROS 2 | 4 | Jazzy、Fast DDS 本地 UDP、独立测试发布进程。Atlas、Stretch 和 Digit 使用上述模拟样本，Optimus 使用带测试标记的两个关节。另用 [MuJoCo 通用人形](https://github.com/google-deepmind/mujoco/blob/e55fff5dea6f1d5dd7963ca52eecc41d05ad0922/model/humanoid/humanoid.xml) 跑通 21 个带 `demo/` 前缀的关节。 |

上述四款现役机型均没有实机或原厂专用仿真验收。现场标签不证明厂商原生兼容性。所有测试只读取观测，未对真实设备发出运动、任务或更新指令。独立模型的通过结果不能用于评估负载、稳定性或实机安全。

## 运行与签名部署

| 目标 ABI | 编解码和驱动读回 | 完整签名部署 | 错误授权被拒 |
| --- | ---: | ---: | ---: |
| x86_64 | 150 | 75 | 1 |
| i686 | 150 | 75 | 1 |
| aarch64 | 150 | 75 | 6 |
| armhf | 150 | 75 | 6 |
| arm 软浮点 | 150 | 75 | 6 |

- 每行包含 75 个配置，分别运行解释器和 LLVM AOT。每个用例执行 VM 主机编解码、错误帧拒绝、Rust 附件配置、驱动握手和逐字节读回。另有 C++ 测试检查每个截断长度、非有限数、错序、错配关节名和输出容量。
- x86_64 与 i686 的执行测试为本机进程，仿真来源在宿主机实时步进。ARM 用 QEMU 整机虚机和 ext4 磁盘回放同一组经核对的帧，32 位进程运行在兼容 AArch32 的 Linux 内核上。ARM 虚机未运行厂商中间件。
- 两种本机 ABI 各完成四个现场配置的实时 ROS 2 试验，每个配置分别运行两种引擎。另有一轮通用人形输入复测。C Wasm 客户端在 x86_64 上通过 22 组双次读取，覆盖普通帧和分片帧。
- 完整部署在离线 Linux 系统虚机中执行。每个 ABI 使用相应架构的实际部署器、验签程序、VM 和原生驱动。按配置标识奇偶选择 AOT 或解释器，每个配置运行一次。签名测试使用临时 ES384 测试根、签名 Wasm、带签名的 ELF、Unix 流样本回放及测试终端。测试终端只批准生成的测试包。每一批还以错误读取权限验证拒绝路径。独立复测用 SDK 清单生成器在 x86_64 完成 75 次部署，不重复计入上表。
- 所有构建与测试在已有 `wrosvendor.slice` 下，内存上限 68719476736，交换上限 0。测试工作目录、缓存、临时文件和虚机镜像留在项目磁盘 `.tmp`。系统虚机使用 ext4 根盘，无内存根盘，未使用系统临时目录或共享内存盘。受管观察程序使用私有磁盘工作树和只读根目录。

## 复核入口

在上述资源环境内，按 SDK 的 `platform/robot_state/README.zh.md` 准备模型仓库、Digit 头文件和 ROS 样本。下面从独立的测试工作目录运行。执行测试需要匹配当前 VM 的原生驱动和 WROS 的 `attachment-provisioner` 示例程序。

```sh
python3 "$VM/test/0084.ros-runtime/check_robot_state.py" \
  --vm "$VM_BINARY" --driver "$DRIVER" --provisioner "$PROVISIONER" \
  --sdk "$SDK" --output "$WORK/fixtures" --samples "$OUT" --sources "$SOURCES"
python3 "$VM/test/0084.ros-runtime/check_robot_state.py" \
  --sdk "$SDK" --output "$WORK/unsigned" --samples "$OUT" --emit-deployment-guests
```

第二条命令生成未签名的回放模块，使用 `steady` 和 `joint-state` 两个别名。测试程序将反馈与指定样本逐字节比较。动态现场数据应交给正式观察程序。不要将测试模块当作生产控制器。额外的签名测试细节见部署器 `document/zh/robot-state.md`。本次具体使用的五架构构建和虚机脚本位于验收工作目录下的 `tools/`，其中的本机工具链路径依赖当前工作区。
