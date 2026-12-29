# ROS 多内存接口和 VM 对照测试

2026-12-14。以下数据来自本地测试构建，覆盖 SDK 声明、Wasm 调用、隔离场景和软件标签。接口背景见[内存选择约定](ros-memory-selection.zh.md)。本轮独立计数，没有沿用早期仿真或部署的成绩。

## 接口与授权

- 每次调用按直接调用模块的索引空间选择内存，先导入、后本地。转导出、同一内存的多个别名、其他模块的私有内存和动态扩容均有回归测试。索引不能增加模块权限。请求、输出、8 字节小端长度槽同属所选内存，传递原始 64 位偏移。WASIp1 保留内存 0。
- `wasm64` 和 `wasm64_adm16` 的参数宽度相同。前者检查完整地址，后者忽略高 16 位寻址，启用 MTE 时还检查标签。内存声明、任意高位地址和标签不能互换。普通主内存指针和切片不能直接搭配非零索引。对共享内存逐字节使用宽松原子操作，整条记录的同步仍归调用方。
- 32 种语言的生成物均核对了 161 个有地址的通用操作以及 36 个平台合计 218 个有地址的操作。`abi`、`capability.close` 和平台的 `version`、`profile` 没有地址。Robot State 的 4 个额外入口单独测试。VM 的 383 个入口都接受了非法索引探测，检查返回失败和输出哨兵。部分调用会先被权限或参数检查拒绝。编解码另测非零索引正例。该项不能证明所有受权业务路径均成功。
- 通用安装工具 `tools/secondary_memories.py` 在签名打包前追加本地内存。32 种语言的安装选择逐项抽取工具和依赖，并对相同 Go 输入生成逐字节相同的模块。现有内存、导入、导出和指令保持不变。对附加内存的初始化先校验索引及声明的初始范围。
- 7 个解释器分别执行 2,658 个用例，包括 1,137 次有效回调。Lua、Ruby、Perl、PHP、Tcl、R 和 Common Lisp 需要嵌入方注册按当前模块分派的回调，未绑定返回 95。另有 6 种语言的 C 桥接测试，用测试替身核对宽度及参数顺序。其余类型或声明检查、编译和安装检查不能推算成 32 种语言均有端到端 Wasm 实测。SDK 兼容性、适配方式和需重新编译的包装见同级 SDK 仓库 `document/zh/ros-memory.md`。

## 五宿主结果

x86_64、i686 在本机执行。AArch64、armhf、arm 使用 QEMU system、Linux 和磁盘上的 ext4 根文件系统，后两者为 32 位用户态。每个用例按宿主、模块和执行方式计数，包含解释执行和 LLVM AOT。表内为通过数，预期拒绝或受控陷阱须匹配对应判据。

| 宿主 | VM 优化前 | VM 优化后 | 优化后 C/C++/Rust 客户端 | 优化后 Robot State | WASIp1 多内存每版 |
| --- | ---: | ---: | ---: | ---: | ---: |
| x86_64 | 522 | 522 | 1,080 | 16 | 42 |
| i686 | 520 | 520 | 1,080 | 16 | 42 |
| AArch64 | 522 | 522 | 1,080 | 16 | 42 |
| armhf | 520 | 520 | 1,080 | 16 | 42 |
| arm | 520 | 520 | 1,080 | 16 | 42 |
| 合计 | 2,604 | 2,604 | 5,400 | 80 | 210 |

- 每版每宿主含内存类型 212 次、导入分组 76 次、调用者隔离 8 次、平台 C 桥接 216 次和追加内存 8 次。64 位宿主另有超过 4 GiB 的隔离用例 2 次。内存类型包括 mem32、mem64、ADM、MTE、1 字节页、64 KiB 页、共享、工作线程、越界和未对齐原子访问。用例更新时对 Wasm 文件逐字节比较，新增 14 个模块，替换 33 个已有模块，两种执行方式的重跑不重复计数。
- 平台客户端共有 540 个 Wasm 模块，覆盖 36 个平台、3 种主内存 ABI、C 和 C++ 各两种共享性以及 Rust 混合布局。两个本机宿主上额外执行 Zig 和 AssemblyScript 的 ABB 编解码 48 次。Go WASIp1 使用主内存和带标签的附加内存，在 x86_64 两个引擎执行。Robot State 的 `guest.h` 用 8 个 C/C++ 模块绑定内存 1 至 4，结合 Optimus 数据包与隔离驱动进行测试。现场协议夹具无法替代厂商授权 SDK、实机或官方物理仿真。
- WASIp1 测试为内存 0 追加 256 字节共享 ADM16 memory64，检查 `fd_write`、嵌套 iovec、结果位置、`random_get` 与拒绝授权。每宿主 24 次错标均要求受控退出 122、内存 0、错标诊断和无有效负载输出。单内存控制组在两个本机宿主每版另测 84 次。默认故障策略最初产生信号，测试现显式请求同步、软件标签和受控退出。解释器与 LLVM 的原因文本略有不同，复跑时保留了两者各自的错标诊断检查。
- 每宿主的 [host_access.cc](../../test/0086.memtag/host_access.cc) 通过 66,047 个断言，含 32,776 次双向共享拷贝。源和目标独立贴近前后保护页，长度 0 至 4,096 字节。x86_64 同时启用 ASan 和 UBSan。仅此组件使用这两种检测器。

## 性能

Antigravity CLI 选用 `gemini-4-carbon-high`，修改范围限于 [host_access.h](../../src/uwvm2/runtime/memtag/host_access.h) 和 [uwvm_runtime_ros_records.h](../../src/uwvm2/runtime/lib/uwvm_runtime_ros_records.h)。与实测文件的散列相符。主要改动为共享字节原子拷贝展开、普通与带标签地址的分派和结果写回检查。调用前后分别取得长度快照，跨调用不保存数据指针。结果长度写入不构成发布屏障。

在 Intel Core i9-14900HX 上用 VTune 硬件采样定位共享拷贝和记录检查。对照构建使用相同 JIT 与优化前的两个头文件。每组 32 种内存配置，24 和 731 字节两种输入，分两轮在 P 核 8、12 和 E 核 19、26 上比较。`perf stat` 计用户态进程周期，包含启动开销。另记客体测量区段线程 CPU 时间。下表是每个场景优化版与对照版比值的中位数换算出的变化，负数表示开销减少。

| 731 字节输入 | 周期第一轮 | 周期第二轮 | 线程时间第一轮 | 线程时间第二轮 |
| --- | ---: | ---: | ---: | ---: |
| E 核共享内存 | −15.87% | −17.93% | −19.15% | −20.24% |
| P 核共享内存 | −0.30% | −0.51% | −0.22% | +0.79% |
| P 核普通私有内存 | +4.98% | +6.21% | +5.79% | +10.13% |
| E 核普通私有内存 | +1.97% | +3.39% | +3.72% | +4.16% |

保留该实现的依据是共享大帧在 E 核的收益。普通私有内存有回退，短帧也没有一致收益。汇总 JSON 保留各组样本数、指令数及两轮数据。

Wasmtime 42.0.1 与本 VM 运行同一标准内存微基准，按单调时钟比较。两轮各 56 项，分别 52 项和 54 项更快，耗时比中位数 0.449 和 0.387。第二轮最慢项为共享 1 字节页的 64 位原子读改写，耗时比 1.022。该对比只覆盖内存指令。ADM 和软件 MTE 另用本 VM 的同布局普通内存作对照。第二轮 14 项 ADM16 中位比 1.002，最高 1.070。共享软件 MTE 与私有内存交替写的极短循环最高达 30.36 倍。用线程时钟复测，32/64 位分别为 13.75/14.38 ns，无 MTE 时为 0.47/0.46 ns。相同 JIT 的原头文件版为 13.89/13.48 ns。此处没有消除共享软件标签开销。

## 重试和复核

- 使用项目磁盘 `.tmp/ros-unified-1214` 和已有 `wrosvendor.slice`，64 GiB 上限、禁用交换。首次高并发编译触发一次 cgroup OOM，降低并发后成功。早期 GNAT 在 SDK 源码旁生成 37 个临时汇编文件，已移到项目 `.tmp`，并在源码只读环境复查 73 个 Ada 文件。
- 宿主中途重启，原因未确定。多次 QEMU 进程异常、一次 ARM NVIDIA Isaac ROS 用例信号退出和三个工作线程用例失败。按启动清单、参数与预期状态保留中断前完整的单条 PASS，重启后补跑 704 项，包含所有记录到的失败。ARM Isaac ROS 在两版各隔离重跑 8 次均通过，首次信号原因仍未定位。arm 和 armhf 的状态测试遇到超时和陷阱，最终使用 QEMU 指令计数虚拟时钟完成功能验证，不能用于延迟结论。
- 本地 `qualification.json` 保存原始分组、恢复来源、日志摘要和 VM 散列。`metrics.json` 保存基准摘要。本地生成的 `documents/runtime/ros-sdk-memory-qualification.json` 按项目规则由 Git 忽略，另记录增量原子用例、WASIp1、组件测试与关键文件散列。日志保留在项目临时目录，清理后需重跑。

### 复跑入口

在已有限额的 cgroup 中，把当前目录、编译产物、工具缓存及临时目录设置到项目磁盘 `.tmp` 下。以下示例假设 `VM`、`SDK`、`BIN`、`OUT` 均为绝对路径，`OUT` 是新的输出目录。`FIXTURES` 为 `wasi_host_matrix.py --clang` 产出的 21 个 Wasm 与编译清单，使用支持 WasmMTE 的编译器。

```sh
set -eu
cd "$OUT"
export TMPDIR="$OUT" TEMP="$OUT" TMP="$OUT" PYTHONDONTWRITEBYTECODE=1
rt="$VM/test/0084.ros-runtime"
bindings="$SDK/src/qualification/bindings"
python3 "$bindings/all_memory_surfaces.py" --output "$OUT/surfaces"
python3 "$bindings/indexed_interpreters.py" --output "$OUT/interpreters"
python3 "$bindings/test_secondary_memories.py"
python3 "$rt/run_ros_memory_types.py" --runtime "$BIN" --output "$OUT/types"
python3 "$rt/run_ros_memory_callers.py" --runtime "$BIN" --output "$OUT/callers"
python3 "$rt/run_ros_memory_indices.py" --sdk "$SDK" --runtime "$BIN" --output "$OUT/indices"
python3 "$rt/run_ros_secondary_sdk.py" --sdk "$SDK" --runtime "$BIN" --output "$OUT/postlink"
python3 "$VM/test/0086.memtag/wasi_host_matrix.py" --vm "$BIN" --out "$OUT/wasi" --fixtures "$FIXTURES" --sdk "$SDK"
```

以上命令已在本机 x86_64 用空输出目录复跑通过。64 位宿主的调用者测试另加 `--wide`。平台测试见 [run_ros_indexed_sdk.py](../../test/0084.ros-runtime/run_ros_indexed_sdk.py) 的 `--bridges`、`--shared` 和 [run_ros_sdk_matrix.py](../../test/0084.ros-runtime/run_ros_sdk_matrix.py)。性能入口为 [benchmark_ros_memories.py](../../test/0084.ros-runtime/benchmark_ros_memories.py)。
