# 机器人 SDK、驱动和多内存复核

2026 年 12 月 17 日。本次对[原始目录](../ros-review-1216/native-methods.csv)里已有的 938 个样例单列统计。其余 **7,831 个名称中，6,004 个已有离线原厂代码执行或同名回包证据，1,827 个仍待验证**。相对[上一轮](../ros-device-1216/README.zh.md)增加 586 个。该数字不能用于声明实机成功率、全版本兼容或厂商认证。

## 查验一个方法

先从[逐方法进度](progress.csv)按平台和完整名称查询，或直接打开[待验证清单](remaining.csv)。[原始方法表](names.csv)保留上一层证据分类，便于和历史版本比较。[厂商库逐项对照](vendor-libraries.csv)给出相同符号的原生调用和 SDK 调用每轮的状态、短返回值或摘要。两份计数有重叠，进度表已去重。每行的 `full_equivalence` 均保留未验证标志。

| 证据 | 名称数 | 实际范围 |
|---|---:|---|
| 厂商方法体、内联、协议或传输实现 | 5,439 | 包含本次新增的 21 个 Hello Robot 方法 |
| 原厂库同名离线对照 | 565 | 七轮中原生侧与 SDK 侧的规范化结果一致，含拒绝和空返回 |
| 仅验证调用边界 | 900 | 含 112 个未满足原厂库对照条件的名称 |
| 仅验证声明或编译 | 218 | 需要更多可运行的原厂实现或运行环境 |
| 历史 ABB 对应关系未成立 | 260 | 不采用旧名称作为当前方法映射 |
| 只有接口规格 | 337 | 暂无对应可运行实现 |
| 原厂离线错误 | 112 | 保留 Pro630Client 的未配置失败 |

[两次独立生成](repeat.json)的[逐方法回执](evidence.json.gz)摘要一致。Hello Robot Stretch 实际执行方法体从 483 增到 504。新增的 9 个监测用例同时检查事件文字和状态，9 个队列用例检查消息编号、回调和排队顺序，3 个轨迹状态用例检查返回值。队列使用本地记录器和测试编码器。这些用例属于 Hello Robot，与波士顿动力 Stretch 分开统计。

## Doosan 和 Kinova

使用固定版本 [API-DRFL](https://github.com/DoosanRobotics/API-DRFL/tree/f2e3c641cdafc32599bf7a83022408aa5e275119) 和 [kinova-ros](https://github.com/Kinovarobotics/kinova-ros/tree/02a11b6ab8f2daf21ba464730723d308a041256f)。[七轮记录](vendor-runs.json.gz)包含七个原厂二进制摘要、每个方法的逐侧结果、库切换及超时检查。原厂库只在 Linux x86_64 测试。独立子进程分别执行直接编译的 C/C++ 参考调用和 SDK 驱动调用。每个子进程使用单独工作目录，测试网络只有回环接口，无真实设备。目录不分发原厂二进制。

| 平台 | 核验范围 | 稳定同名回包 | 没有计入的项目 |
|---|---:|---:|---|
| Doosan DRFL | 369 | 319 | 48 个超时、1 个连接结果波动、1 个旧名称别名 |
| Kinova JACO | 308 | 246 | 41 个需要设备、14 个库未导出、2 个固件入口未发送、2 个超时、3 个数据包结果波动 |

Doosan 的句柄只比较创建和释放语义，跨进程以 1 表示有效句柄。空返回只说明调用返回。旧名 `_MultiJog` 的目标是 `_multi_jog`，按一个符号计算。Kinova 的 246 个稳定回包中 81 个返回 1022，80 个返回 2101，40 个返回 1015。这些返回不能作为设备操作成功的证据。

`Ethernet_Communication_SendPacketList` 前三轮均返回 2004，后续原生侧出现 1 和 2003。该项和 `Ethernet_Communication_BroadcastSendPacket`、`usbcomm.SendPacket` 都保留为波动项。Doosan 的 `_connect_rt_control` 曾出现只有包装侧超时的情况。四项都没有计入稳定同名回包。

Kinova Linux 加载器检查实际映射对象的设备号和 inode。动态库常驻、描述符复用时会换用新描述符，无法核验时拒绝使用。每轮检查 16 次库切换、描述符数量和 8 个时限用例。普通请求跳过固件资源管理，调用前重新检查时限。Doosan 按已校验的库实例复用函数签名和缓冲区尺寸，批量打包基础类型数组。两家先前的 688 和 308 个接口回执与改动前一致。

[驱动对照数据](driver-bench.json)保留四组各十轮交替采样。表中是每组前后线程 CPU 耗时中位数的降幅，再对四组取中位数。使用同一 ABI 记录器，计时前比对回执。测量不含现场网络、控制器及机身延迟。

| 调用 | P 核 CPU 8 | E 核 CPU 24 |
|---|---:|---:|
| Doosan `_get_robot_state` | 29.7% | 36.6% |
| Doosan `_movej` | 18.3% | 19.6% |
| Doosan `_movesj` | 36.8% | 35.1% |
| Kinova `GetAPIVersion` | 6.2% | 6.1% |

## 语言、VM 与内存

* [32 种语言 × 36 个平台](languages.json.gz)完成 1,152 组客户端检查，包含 281,824 个名称查询结果和 4,608 个领域方法检查。[字段核对](field-receipts.json.gz)覆盖 262 个字段 × 32 种语言。Go AOT 首轮有 5 个 600 秒超时，全部使用原 VM、原来宾和相同参数延长时限复跑成功。首轮记录在 `typed_initial`，重试在 `go_retries`。语言矩阵包含直接 Wasm 和桥接路径，未逐语言调用全部原厂方法。
* [通用 ABI](generic.json)有 128 个运行结果。[配置矩阵](profiles.json.gz)用两个引擎检查 785 个配置的查询结果，每个平台另跑一个完整模块。配置数和平台数分别计算。
* [第一套 VM](hosts.json)使用固定的五个已有构建，分别为 x86_64、i686、QEMU AArch64、armhf 和 arm。复跑 360 个平台来宾、30 个名称查询和 30 个预期拒绝。[状态工作区](state-workspaces.json)复跑 72 次 C/C++，覆盖 wasm32、wasm64 和 wasm64_adm16，以及内存 0 和五个次级工作区。WASIp1 保留内存 0，ROS 的工作区索引属于调用模块。语言矩阵和五架构来宾矩阵分别执行。
* [完整内存基线](memory.json.gz)沿用上次实际运行的 1,392 条记录，本次重建来宾并[逐项核对检查点](memory-replay.json.gz)。另[实际复跑 472 项](memory-selected.json.gz)，包括本机两个架构的全部 424 项和 QEMU 的 48 项。剩余 920 项复用经过核对的记录。[中断恢复验证](resume.json)单列。
* 旧版包内 Clang 缺少本次跨内存复制及标签检查所需的内建函数。换用项目内支持这些操作的 Clang 23.1.5。第一套 VM 的 x86_64 AOT 对 12 个带标签 32 位批量复制用例触发 LLVM 断言，解释器按预期返回 122。原始结果在 `prior_bulk`。这套旧构建仍有问题。
* [第二套 VM](state-limits.json.gz)使用项目中已有的 `paired-1217/release`。使用相同的 72 个批量复制来宾重新对照，12 个旧版失败项目均返回预期错误。包含其他边界和工作区的[独立复测](state-limits-repeat.json.gz)共两轮，每轮 1,332 项。每轮按预期得到 780 次越界、480 次标签不匹配和 72 次正常返回。QEMU AOT 用 debug 编译策略，MTE 为 QEMU 模拟。两套 VM 有各自的哈希，原有性能数字不外推到这套构建。

## 仿真与范围

[MuJoCo 轨迹](simulation.json.gz)重新运行 74 个模型各 1,000 步，轨迹与历史摘要一致。另有 54 项状态测试、Digit C 结构和 SDK、VM、部署器路由检查。[配对计时](paired.json.gz)对比此前的状态 SDK 基线，73 个模型整步耗时降低，全部模型耗时比的中位数为 0.926。通用人形样例约慢 0.46%。这项对照使用状态 SDK，不能归因为本轮两家驱动改动。

模型包括 MuJoCo Menagerie 的 66 个条目、宇树的 3 个模型、bd-twins 的两个近似模型、旧版 DRC Atlas、研究用 Digit V3 和一个通用人形样例。Optimus 使用通用人形样例。现役 Optimus、Atlas、波士顿动力 Stretch 和 Digit 的完整官方仿真、原厂性能和实机部署均未获得证明。[Wasmtime 与扩展基准](memory-benchmark.json.gz)沿用并复核已归档数据，未重测旧版共享短帧或历史 ADM 回退。

测试使用 VM 项目磁盘 `.tmp` 和既有的 `wrosvendor.slice`，上限 64 GiB，禁用交换。系统临时目录和共享内存目录均被只读空目录遮蔽。详见[复跑方法](../../../test/0084.ros-runtime/indexed_clients/native_audit/README.zh.md)、[输入清单](inputs.json)、[独立校验器](verify.py)和[归档摘要](SHA256SUMS)。
