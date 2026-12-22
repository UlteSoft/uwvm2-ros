# SDK 多内存端到端测试

测试分为两条路径。两条都运行指定的 VM，并分别要求解释器和 LLVM AOT 返回预期结果。

- C、C++、Rust、Zig、AssemblyScript、Go、WAT 直接执行 Wasm。C/C++ 和 Rust 复用平台矩阵的源码生成器，WAT 使用 SDK 的实际导入声明。标准 Go 运行时在 memory 0 使用 WASIp1。加上 `--go-frontend both` 还会用 `wrgo --tinygo` 生成三种主内存宽度配置。
- 其余 25 种语言在本机运行 SDK 客户端。每个客户端使用自身的回调或外部函数接口发送 7 个标量。测试器把实参送到 WAT 模块，执行真实的 `abb.wire.encode`，再把 VM 返回的状态送回同一客户端。C 桥没有编码器。Objective-C 和 Objective-C++ 会先调用绑定类，再走各自头文件提供的 C 和 C++ 索引接口。

每次桥接验证 memory 0、带 ADM16 和标签的共享 memory64、单字节页的 memory32。还会请求不存在的内存、带高位的 memory32 地址，以及越过内存末尾的读、写和长度回写。模块为不同内存放入不同数据，逐一检查输出、长度和哨兵。WASIp1 的读写只走 memory 0。测试覆盖一条真实的跨语言编码路径，其他接口的静态清单和 C/C++、Rust 全平台执行矩阵另行核对。

机器人 SDK 的方法目录、32 种语言、字段和五架构验收见[最新复核报告](../../../documents/runtime/ros-confirm-1217/README.zh.md)。[复跑步骤](native_audit/README.zh.md)包括当前源码哈希核验。另保留[原始逐名称基线](../../../documents/runtime/ros-native-1216/README.zh.md)，便于核对原厂代码、接口边界、仅声明、调用失败和未匹配项。

## 运行

从已有 64 GiB、禁用交换的测试 cgroup 进入项目磁盘上的 `.tmp`，将 HOME、TMPDIR、TMP、TEMP、工具链缓存和构建输出放在该目录下。测试使用 Linux 工具链。设置 VM、SDK、WORK 为 VM 源目录、SDK 源目录和本轮独立工作目录的绝对路径，RUNTIME 指向要验证的可执行文件。

```sh
export PYTHONDONTWRITEBYTECODE=1
testdir="$VM/test/0084.ros-runtime/indexed_clients"
python3 "$testdir/run.py" --runtime "$RUNTIME" --output "$WORK/clients-dev" --go-frontend both
python3 "$testdir/replay.py" --arch aarch64 --runtime "$ARM_VM" \
  --clients "$WORK/clients-dev" --output "$WORK/replay-aarch64" \
  --kernel "$IMAGE" --sysroot "$ARM_SYSROOT" --cross-cc "$ARM_CC" --qemu-prefix "$QEMU_PREFIX"
```

单独选择语言可以加 `--languages wat c c++ py lua`。全量测试会生成每种语言的报告和一份汇总。重放需要全部 25 个本机客户端，只读取本地可信的测试构建，使用与首次编译相同的工具链环境。宿主客户端仍在本机运行，Wasm 调用方和 VM 在目标系统运行。QEMU 从磁盘 ext4 镜像启动，内核需要支持 virtio 磁盘、串口和 AArch32 兼容模式。AArch64 额外要求 MTE 能力并强制使用 arm-mte。

| 工具链 | 需要的设置 |
| --- | --- |
| SDK 和 Wasm | 导出 SDK、GUEST_CC、WRRS、WRGO、ZIG、ZIG_LIB_DIR。GUEST_CC 接受目标名作为首个参数，WRRS 使用已安装的 ABB 选择。需要 wat2wasm、Node 和 Go。 |
| 本机编译 | 默认使用 clang-22。按需设置 CC、FC、PPCX64、PASCAL_RTL、GNAT1、ADA_INCLUDE、SWIFT_FRONTEND、SWIFT_MODULECACHE_PATH、CLANG_MODULE_CACHE_PATH、ODIN_ROOT、MOON_HOME、MB_NATIVE。另需 ldc2、Nim、libobjc 和相应的动态库搜索路径。 |
| JVM 和 .NET | 设置 TEAVM_JAR、DOTNET_ROOT、DOTNET_CLI_HOME。使用 javac、kotlinc、.NET 10 和本地 FSharp.Core。为 JVM 指定工作区 java.io.tmpdir 并关闭 PerfData，为 .NET 禁用诊断和构建服务器。 |
| 脚本 | Lua、Ruby、Perl、PHP、Rscript、tclsh、SBCL、Python、Node 和 SDK 随附的 TypeScript 编译器。 |

附加 MTE 用例由同级目录的 `run_ros_memory_types.py --backend arm-mte` 生成。Linux arm64 缺少 HWCAP2_MTE 时测试会立即退出。测试报告还需说明执行环境是 QEMU 还是实体处理器。

多线程用例让两个 WASI 工作线程在原子屏障上汇合，收发 256 次后验证各自的数据和共享计数。每次等待均重新检查计数，若超过目标立即失败。AOT 可能在第一个线程就绪后才编译另一个线程，因此通过原子通知唤醒，由父进程的 `--runtime-timeout` 限制每个引擎的总执行时间。`--workers-only` 仅运行 24 个多线程模块的两个引擎，回执包含 `subset=workers`，不可作为全量内存测试回执。

Spot 5.2.0 的离线测试区分 Python 构造时的后台心跳、手动续租、失败回调和归还。导航样本只固定本地时钟输入，验证原厂代码生成的时间戳与时钟标识。该版本的导航构造器没有把单独传入的 `leases` 写入请求。安装 `LeaseWallet` 处理器后另验序号推进和请求携带的租约。这些结果只适用于固定版本的离线存根。

Elephant 的 `pymycobot@4.0.8` 通过 63 个原厂源码文件核对 5,187 个类限定名称的声明、参数种类、默认值、协程和属性。调用包装器后在内存中解码参数，另测 419 条周期调用路径。7 个同时接受任意位置和关键字参数的方法无法构成多传参数的反例。394 个无参查询单独使用原厂方法和帧生成器，检查帧字节、应答及异步标志。把捕获的帧作为响应编码样本，无真实传感器读数。签名核对、请求构造、厂商响应与实机行为应分别计数。

## 机器人状态流

`robot_state_stream.py`、`robot_state_ros_stream.py` 和 `robot_state_digit_stream.py` 共用同一个 C 客体。省略 `--secondary` 时使用普通指针。指定 `--secondary 1`、`2`、`3` 或 `4` 时，客体把 SDK 会话绑定到所选内存，依次对应 memory32、memory64、无标签的 memory64 ADM16、带标签的 memory64 ADM16。主内存通过 `--target` 单独选择。每个运行目录只用于一次测试。

从前述测试环境运行下例。令 `HOST` 指向包含 `uwvm2-ros`、`attachment-provisioner` 和 `state-driver` 的目录。`UNITREE_ROOT` 的版本及依赖见 SDK 的 `platform/robot_state/README.zh.md`。

```sh
export PYTHONPATH="$SDK/platform:$VM/test/0084.ros-runtime"
python3 "$SDK/platform/robot_state/tests/trajectory.py" "$UNITREE_ROOT" --unitree --steps 1000 > "$WORK/unitree.jsonl"
for i in 1 2 3 4
do
  python3 "$VM/test/0084.ros-runtime/robot_state_stream.py" --unitree --sources "$UNITREE_ROOT" \
    --sdk "$SDK" --compiler "$GUEST_CC" --traces "$WORK/unitree.jsonl" --host "$HOST" \
    --target wasm32 --target wasm64 --target wasm64_adm16 --secondary "$i" --output "$WORK/stream-$i"
done
```

`--unitree` 模式核对轨迹来源、版本、模型摘要和 MuJoCo 引擎版本。普通模式读取默认模型目录。ROS 2 回放需要隔离图中的独立发布者与订阅者。每个客体从零开始播放，因此订阅也随客体重新创建。测试在收发两端都匹配后才发布第一帧。每帧校验仍包括递增时间戳、发布者身份以及完整的编码结果。

## 配对测量

在带混合内核的 Intel 机器上，选择与 `--pmu` 一致的单个逻辑 CPU，按需更换 CPU 编号。使用真实的 WRJ1 文件作为 `FRAME`。测试同时生成 24 字节空帧。第二轮在另一核心使用 `--rotate 1`，并更换输出目录。

```sh
taskset -c 8 python3 "$VM/test/0084.ros-runtime/benchmark_ros_wire_cycles.py" \
  --vm before="$BEFORE" --vm after="$RUNTIME" --pmu core --frame "$FRAME" \
  --output "$WORK/pair-core1" > "$WORK/pair-core1.jsonl"
```

每个用例按给定顺序执行所有 VM，再反向执行一次。每次进程内采集九批线程 CPU 时间。硬件计数器覆盖整个进程，包含编译和启动成本。标准内存指令的 Wasmtime 对照请使用 `benchmark_ros_memories.py` 的单调时钟模式。

## 全部语言与平台的组合验收

在上面的隔离条件下，从新的项目磁盘工作目录运行 `run_matrix.sh`。入口检查当前 64 GiB cgroup、禁用交换、临时目录、HOME 和只读遮蔽。执行前用只读空目录遮蔽系统临时目录和共享内存，保持 SDK 与 VM 源树只读。工具链、运行时和已授权的离线输入由调用环境提供，入口不会联网安装或向设备发送指令。

- `PREFIXES/<platform>/bin/wrrs` 为每个平台的 Rust 编译入口。`GENERIC_WRRS` 与 `STATE_WRRS` 分别是通用及状态平台的编译入口。`RUNTIME` 所在目录同时包含 `attachment-provisioner` 和 `state-driver`。`OPT` 指向含 GNAT 15 的工具链 usr 目录。其余语言工具见上表。
- `INTERFACES` 采用 `owner--repo/receipt.json` 与 `owner--repo/source/...` 目录。来源版本和摘要在 `platform/<platform>/platform.json`、Unitree 的 `src/platform/unitree/UPSTREAM.json` 以及报告的 `sources` 内。`AIMDK` 指向固定版本的厂商 ZIP。`LIMX` 是包含 `limxsdk/msg/std_msgs/Header.h` 的目录。使用可信、已核对版本的源文件，测试会编译或加载部分上游代码。复测使用 rosbags 0.10.11、NumPy 2.2.6、grpcio-tools 1.70.0、protobuf 5.29.6 和 g++。
- `build/samples` 放入每条 `robot_state` 路由的同名二进制输入。用 SDK 的 `platform/robot_state/tests/samples.py` 生成。`--sources` 读取固定版本的 MuJoCo 模型。`--generic-humanoid-xml` 生成带 demo 标签的通用输入。`--digit-packet` 和 `--digit-full-packet` 分别读取 `digit.c`、`digit_full.c` 使用匹配的 `--digit-header` 生成的记录。`--ros --use-generic` 在仅启用 UDP 的隔离 ROS 2 图里生成 8 条站点输入。保留采集日志，离线回放本身无法证明设备来源。

```sh
cd "$WORK"
runner="$VM/test/0084.ros-runtime/indexed_clients"
bash "$runner/run_matrix.sh"
python3 "$runner/test_verify_matrix.py"
bash "$runner/run_matrix.sh" strict
```

可独立运行 `contract extensions packages state reference methods verify`。`reference` 和 `methods` 使用 `extensions` 编译的客户端、类和桥接对象。每个编译阶段使用全新的输出目录。修改 SDK 文件后需重新打包，校验会逐个检查清单和源文件的摘要。

### 消息和方法级验收

`strict` 在常规验证之上要求每个受测字段往返后的字节相同。`strict-native` 还要求用 ROS 1 原生序列化器或 Cyclone DDS C++ 完成消息对照。`strict-all` 同时检查 32 种语言的每个 SDK 子系统调用及独立的 Spot 方法用例。以上名称只表示当前测试覆盖范围。

`DDS_PREFIX` 应指向安装好的 Cyclone DDS 和 Cyclone DDS C++ 0.10.2。`ROS1_SOURCE` 需要 genmsg 0.6.0、gencpp 0.7.0、roscpp_core 0.7.3 和 Boost 头文件。`spot` 使用 bosdyn-api、bosdyn-client、bosdyn-core、bosdyn-mission 5.2.0 及其 Python 依赖。它从 JavaScript 调用捕获记录中读取样本，使用官方 SDK 的消息构造器及本地响应替身。测试没有 gRPC 连接或实机指令。

```sh
bash "$runner/run_matrix.sh" native-messages spot strict-all
python3 "$runner/compare_fields.py" --previous "$BASELINE/audit.json" \
  --current "$WORK/evidence/strict-all/audit.json" --sdk "$SDK" --output "$WORK/comparison"
```

`cells.csv` 的 `int` 和 `aot` 表示 `path` 对应的 VM 测试。`field_check` 与 `fidelity` 记录另行执行的字段检查。`methods.csv` 记录语言、方法、检查方式和摘要。Java 与 Kotlin 在 JVM 上使用 TeaVM 地址替身及 JNI 接收端，四种 Wasm 编译语言的方法用例通过 Node 导入接收端运行。WAT 方法另在解释器与 AOT 上运行。`UNTESTED` 和 `UNVERIFIED` 表示缺少原厂完整验收。`native-methods.csv` 将提取名称、嵌入标志和独立厂商用例分列。

### 五种主机架构

`host_matrix.py` 读取主验收目录。把同一版本的目标 VM 放到 `build/vm/<arch>/uwvm2-ros`，准备阶段每个测试组只运行一次。`WRGO` 提供 TinyGo 编译入口。`carriers` 把 25 种宿主语言的真实调用记录按平台编到独立 Wasm 模块，检查模块内存、结果和输出区哨兵。宿主语言仍在构建机执行。`frames` 运行 C、C++ 和 WAT 的字节检查，`codecs` 运行 Rust、Zig、TinyGo 和 AssemblyScript 的观测记录编解码。`delivery` 运行打包样例及 Rust 组合。`dispatch` 执行 WAT 方法。`tagged` 在启用 MTE 的 AArch64 QEMU 里重放 `carriers`。

```sh
for group in carriers tagged frames codecs delivery dispatch; do
  python3 "$runner/host_matrix.py" prepare "$group" --sdk "$SDK"
done
for group in carriers frames codecs delivery dispatch; do
  for arch in x86_64 i686; do
    python3 "$runner/host_matrix.py" run "$group" --sdk "$SDK" --host "$arch"
  done
  for arch in aarch64 armhf arm; do
    python3 "$runner/host_matrix.py" run "$group" --sdk "$SDK" --host "$arch" \
      --kernel "$KERNEL" --sysroot "$SYSROOTS/$arch" --cross-cc "$CROSS_CC/$arch-cc" --qemu-prefix "$QEMU_PREFIX"
  done
done
python3 "$runner/host_matrix.py" run tagged --sdk "$SDK" --host aarch64 \
  --kernel "$KERNEL" --sysroot "$SYSROOTS/aarch64" --cross-cc "$CROSS_CC/aarch64-cc" --qemu-prefix "$QEMU_PREFIX"
python3 "$runner/verify_hosts.py" --sdk "$SDK" --groups carriers frames codecs delivery dispatch \
  --with-arm-mte --output "$WORK/host-results"
```

长任务可用 `--parts N --shard i` 分片，i 从 0 到 N−1，每片包含同一批模块的两种引擎。请为每个分片运行一次该命令并按可用资源限制并发。完整工作区若另有 `core` 和 `vm` 基线回执，可省略 `--groups`。重试记录须使用同一命令和模块，检查器只允许为收到 SIGALRM 的 Go AOT 用例补录独立的成功回执。

### 离线服务和厂商用例

默认 1,708 个选择器包括 1,054 个 ROS 服务和 654 个厂商协议入口。Leju 另有两个服务缺少上游消息依赖。只有显式开启 `allow_leju_compat=True` 才能使用同一版本下服务定义摘要相同的兼容布局。回执将它们单列，不能以此认定原始依赖已齐备。32 种语言的选择器测试检查函数名、编号及调度，服务请求和响应另用独立序列化器对照。Kortex 的 `--require-kortex` 要求固定版本客户端离线回执。它不建立机器人连接。

每个宿主语言客户端在同一平台、同一引擎的一次 VM 运行中依次收发八条请求。测试逐条核对参数、状态与输出，结束时检查额外输出和退出码。跨架构回放保留了这些参数的来源摘要。它不能证明所有宿主语言运行时都在目标处理器上执行。

### Linux 用户态 QEMU

可以在已有的磁盘测试目录中复用 `prepare` 的输入和 `build/vm/<arch>/uwvm2-ros`。以下命令在屏蔽系统临时目录并进入指定 cgroup 后执行。用户态 QEMU 不启动来宾内核，回执以 `.linux-user.json` 结尾。整机验证默认不会接受这些回执。

```sh
python3 "$runner/host_matrix.py" run frames --sdk "$SDK" --host aarch64 \
  --qemu-user "$QEMU_AARCH64" --qemu-prefix "$ARM64_SYSROOT" --jobs 2
python3 "$runner/verify_hosts.py" --sdk "$SDK" --hosts aarch64 --groups frames \
  --linux-user --output "$WORK/evidence/arm64-frames"
```

`--qemu-prefix` 在用户态模式下指向含有目标动态加载器的根目录。工具会核对 ELF 架构、32 位 ARM 浮点 ABI、模拟器和加载器摘要。`run_ros_memory_types.py` 同样接受这两个参数，选择 `--backend arm-mte` 时还会检查来宾的 HWCAP2_MTE 和对应的同步故障。模拟结果不代表芯片性能。

用户态 QEMU 的 `run` 支持 `--linux-aot-policy debug` 等显式 LLVM 策略。解释器命令保持原样。选择策略后，运行器在 AOT 命令中加入 `--wasm-policy-global runtime.llvm.policy`，同时记录策略和最终命令表的 SHA-256。验收工具依据原始命令和策略重建命令表，校验摘要并在对应批次列出策略。`debug` 关闭 LLVM 优化，适合检验语义。比较发布性能应使用相同目标、构建和优化策略。

### 会话内存与调用方边界

在同一隔离目录中使用 `run_ros_indexed_sdk.py --state-workspaces`，同时传入 `--runtime`、`--sdk`、`--compiler` 和全新 `--output`。选项独立于 `--shared` 和 `--bridges`。每个 C 和 C++ 模块都同时包含普通指针对应的 memory 0、memory32、memory64、带忽略位的 memory64 和带标签及原子暂存的共享次级内存。C++ 使用独立来宾的 `-fno-exceptions -fno-rtti` 配置。

`state_workspace_guest.c` 在同一偏移写入不同标记，轮换会话工作区，验证绑定快照、会话使用中拒绝切换、长度查询、字节往返、其他内存的标记及无效索引。另用 `run_ros_memory_indices.py` 检查带内存参数的导入项。`run_ros_memory_callers.py` 检查模块间的索引和授权隔离。在 64 位主机上加 `--wide` 可覆盖超过 4 GiB 的有效地址。

### 安装清单与调用入口

`packages` 阶段将共享目录的四个文件从本地 SDK 选择清单复制到每个扩展语言包中。它从各自目录执行生成器，并将接口片段和编号表与默认目录逐字节核对。`strict-all` 通过 `--require-packaged-services` 要求相应回执。这一步验证本地选择结果。发布仓库的安装还需要把目录文件随发布提交一起交付。

慢速构建可以设置正整数环境变量 `RUNTIME_TIMEOUT`，单位为秒。它只调整 `typed` 与 `packages` 的单次 VM 运行时限。超过时限仍按失败处理。

`run_matrix.sh` 在同一次运行的各阶段之间核对 VM 文件的 SHA-256。分次执行时，可以用环境变量 `RUNTIME_SHA256` 指定首次核对过的摘要。若读取的文件与该值不一致，本次检查将在调用测试前停止。摘要只能确认采样时的文件内容。
