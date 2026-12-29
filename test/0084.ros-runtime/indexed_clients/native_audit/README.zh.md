# 逐名称离线验证

固定分母来自 [上一轮清单](../../../../documents/runtime/ros-review-1216/native-methods.csv)，以平台和完整名称为键。给同名方法更换类名、分组或版本前必须重新取证。结果和限制见[复核报告](../../../../documents/runtime/ros-confirm-1217/README.zh.md)。

## 运行

在 VM 仓库根目录执行。默认使用已存在的磁盘目录 `.tmp/wros-verify-1216d`。可用 `Z` 指向项目 `.tmp` 下已经准备好的同结构目录。每次输出均放在新的 `native-audit.*` 目录。运行器要求现有 `wrosvendor.slice` 的限制为 64 GiB 且交换空间为 0。子作用域沿用同一上限，文件系统只允许写入本次工作目录，网络独立，只提供 null 和 urandom 设备，系统临时目录及共享内存挂载为只读空目录。

```sh
runner=test/0084.ros-runtime/indexed_clients/native_audit/run.sh
bash "$runner" verify
bash "$runner" live
bash "$runner" languages
bash "$runner" languages-fields
bash "$runner" methods
bash "$runner" linked
bash "$runner" drivers
bash "$runner" limits
bash "$runner" profiles
bash "$runner" memory
bash "$runner" release-memory
bash "$runner" release-hosts
bash "$runner" release-performance
bash "$runner" compare-memory
bash "$runner" recheck
bash "$runner" workspaces
bash "$runner" simulations
bash "$runner" performance
bash "$runner" all
```

* `verify` 只读复核发布的归档并执行 90 个反向检查。只依赖 Python 标准库和外层隔离工具，要求磁盘工作目录已存在。
* `live` 对照归档摘要检查当前运行器、SDK 绑定、VM 测试源、两套 VM 和对应的工具链输入。能发现记录完成之后的改动。
* `languages` 运行 32 种语言的真实客户端，逐个验证 36 个平台的查询与高层方法。使用 `ros-review-1216/native-methods.csv` 和 ABB 头文件索引建立预期值。每个名称有独立的正向或反向预期。另测未知名称、空名、逗号和错误后缀。所有平台的 4 个领域方法均须与历史方法清单一致。
* `languages-fields` 先执行语言矩阵，再在同一工作区重建原始字段参考、类型化客户端和投影读取结果。输出分别位于 `reference`、`fields`、`typed` 与 `projected`。
* `methods` 从头生成 SDK 清单，重跑三个已有测试组、8 组厂商专项、全部 Elephant 调度和 Stretch 参数性能对比。生成阶段性表格和证据。
* `linked` 解包两份已校验的原厂归档，在独立目录中编译两次。核对原厂符号、回包、动态库切换和超时。固件、无连接时不能调用的 USB 命令、缺少导出符号的项保留原因。四个结果不稳定的调用不会计入精确匹配。
* `drivers` 两次对比 Doosan 和 Kinova 的改动前后实现。只在测试目录里用反向补丁构建旧模块，先核对源码哈希及记录器回执，再在 P 核和 E 核上交替采样。
* `limits` 使用支持跨内存复制和标签操作的项目 Clang 与另一组五架构 VM。重新编译 C/C++ 和三种地址模型，启动独立进程核对 1,260 个预期错误及 72 个正常工作区操作。QEMU AOT 使用 debug。
* `profiles` 执行 32 种语言的通用 ABI 允许和拒绝测试。每种平台的完整 WAT 模块用一个配置作对照，所有 785 个配置另在保留导入、内存和五个查询函数的精简模块上测试。两个引擎都核对实际返回值。
* `memory` 在五种架构重建多内存用例，另跑 QEMU AArch64 MTE。默认全部执行。中断后可把 `MEMORY_REUSE` 设为上次输出的 `memory-checkpoints` 绝对路径，仅限本机可信目录且不得含符号链接。运行器复制回执到新工作目录，重建来宾，核对 VM、脚本、模拟器、参数、来宾摘要和预期结果。更换 sysroot 内容后应从头复跑。每次结束后另用副本检查完整复用和损坏三条记录后的定向重跑。
* `memory-selected` 需要将 `MEMORY_REUSE` 指向一次完整运行生成的 `memory-checkpoints`。重建全部来宾，重跑本机 424 个和 QEMU 48 个重点用例，校验剩余 920 个检查点。用 `SELECTED_MEMORY` 将结果目录内的 `memory` 路径带入报告。
* `workspaces` 使用 `bin/packagecc` 编译当前完整的 `state_workspace_guest.c`。本机两个架构独立编译 C 和 C++ 的三个目标。Wasm 摘要必须一致，再用相同来宾在 QEMU 三种架构和额外的 AArch64 MTE 后端运行。QEMU AOT 使用 debug 编译策略，仅做正确性检查。
* `simulations` 执行 SDK 状态测试、VM 与部署器路由核对、Digit C 结构对照、74 条 MuJoCo 轨迹和计时。默认 `MODELS` 为 VM 项目的 `.tmp/field-observation-1216/startup-fix/models`，含预先准备的各模型仓库、`unitree_mujoco` 和 `humanoid.xml`。同进程交替测试使用 `patch` 在测试目录内恢复旧版的两个文件，验证 SHA-256 后分别加载新旧版。需要 Python 3.10、MuJoCo 3.9.0 和 NumPy。默认 `DEPLOYER` 为同级 `wros-deployer`。归档检查固定本机轨迹摘要，跨机器或版本的浮点差异需要重新审核。
* `performance` 在本机 P 核与 E 核上用同一份标准 Wasm 分别跑 VM AOT 和 Wasmtime。可用 `WASMTIME` 指定二进制。扩展和 24 字节帧只测本 VM。复测重点项目各六轮，每个方向 17 批。
* `all` 在上述基础上执行字段无损验收、C 完整名称表基准、五个 CPU 架构的 36 个平台来宾回放，重新构建 3 种 Wasm 名称查询来宾。每个架构运行解释器和 AOT 的正向与陷阱检查，最后校验回执并封存。复用固定 VM、平台来宾和部分桥接对象。Go 的完整 AOT 编译可能耗时较长。

### 复测新版 VM

`release-memory` 使用与 `limits` 相同的五个 VM、QEMU 和目标库目录。每次使用空的检查点目录，归档时拒绝任意标为复用的记录。`release-hosts` 重跑 36 个平台的来宾，编译三个目标的名称查询，并在五个架构执行正确和故意出错的来宾。调用 `all` 时，设置 `LIMIT_VMS` 指向新版构建目录可同时运行这些测试。单项模式的默认构建目录是 VM 仓库的 `.tmp/field-observation-1216/paired-1217/release`，可用 `LIMIT_SYSROOT` 指定五平台目标库的根目录。

`release-performance` 重跑完整基准和四个长采样项目。`recheck` 在相同核心复测七个标准操作，每引擎采集 204 批。`compare-memory` 在同一份 Wasm 上交替运行两套 VM，逐核测量 16 种 24 字节共享帧和 4 种原子操作。每个核心上慢于基线的共享帧都要用同一份来宾再测一次，保留两轮结果。该组使用线程 CPU 时钟，不与 Wasmtime 的单调时钟样本混算。归档校验会重新计算每一项中位数、检查来宾和两套 VM 指纹。

### 方法级回归

`methods` 在每个固定版本上验证 Hello Robot 的原厂回调、数据包、状态、等待和 NumPy 算法。调用者指定的可变输出参数分别通过位置序号与参数名回收。驱动依赖使用可观察的本地替身。Elephant 的串口、版本查询与状态用例会分别执行原方法和 SDK 工作进程并核对副作用。检查见 `method-cases.csv`。性能基线由 `stretch_before.diff` 在独立测试目录反向还原，并核对两个源文件的 SHA-256。过期请求和连续调用使用本地 Unix 套接字对校验。

## 证据边界

`contract_preview` 记录原契约中的截断预览，`embedded` 是完整 SDK 名称表的查询预期。命中名称不构成原厂方法验收。32 种语言执行的是各自的客户端测试，五种架构运行同一组 Wasm 来宾。两张矩阵单独计数。

UR 的非联网对照提取固定源包内的 11 个方法体与参数检查函数，替换构造连接、命令发送和状态输入。Stretch 的数值样例使用脱机工具配置。Pro630 对照严格限定在断开设备的测试对象内，原厂失败继续逐条记录。

字段测试中，Go AOT 超时才会触发一次独立重试。重试必须沿用相同来宾、VM 和启动参数，保留解释器已通过的记录和原始超时证据。校验器拒绝从其他失败类型恢复。超时记录与成功回执分别存放在 `field-receipts.json.gz` 的 `typed_initial` 和 `go_retries`。

## 复跑依赖

* `VENDOR_PACKAGES` 默认为 `$Z/native-plus/pinned-libraries`，其中的 `drfl-v3@1.33.5.tgz` 和 `jaco-v1.2.1@1.2.1.tgz` 须匹配 [sources.json](sources.json) 中的归档哈希。仅在隔离测试目录内使用厂商二进制。若需汇总更多独立对照，用 `EXTRA_LAYER_RUNS` 指定由系统路径分隔符隔开的测试目录列表。
* `limits` 的额外输入均在项目磁盘 `.tmp/field-observation-1216` 下。`TYPED_CLANG` 默认取 `bulk-fix/cc5/clang`，`LIMIT_VMS` 默认取 `paired-1217/release`，`LIMIT_SYSROOT` 默认取 `sysroot`。手动指定 `LIMIT_VMS` 时，`all` 也会追加这套验证。可用 `PRIOR_BULK` 指向原 VM 在同批来宾上生成的历史批量复制结果，核对每个来宾摘要。普通 `bin/packagecc` 中的旧版 Clang 无法编译这三个新增边界组。

* 默认 SDK 为同级目录 `uwvm2-ros-sdk-v2-new`，可设置 `SDK`。ABB 原始 Git 对象默认从 SDK 的 `.tmp/abb-upstream/abb_librws` 只读获取，可设置 `ABB_REPO`。必须含 `UPSTREAM.json` 固定的提交。脚本通过 git show 读取指定版本，替换传输的副本只写到本次工作目录。
* 工作区 `Z` 的 `env` 选择 Python 3.10、上一轮 `pkg`、`vendor-deps` 和 `spot-deps`，Stretch 语法解析使用系统的 Python 3.14。沿用 `unitree`、`interfaces`、`limx`、`bin/guestcc`、`bin/packagecc`、`rust-target`、`tools/usr` 下的 QEMU 与三套 sysroot、`build/paired`、`build/scripted`、`build/carriers-input` 和 `integrity/pins.json`。这些外部工具、二进制和厂商源代码不打包进报告。
* `Z/native-plus/upstream` 来自 [sources.json](sources.json)。准备阶段可在允许下载的相同磁盘和 cgroup 内运行 `sources.py --fetch`，只下载并核对清单中的归档和头文件。已安装的 pymycobot 4.0.8 单独检查。正常测试始终离线，输入缺失或摘要不符时停止。
* `Z/native-plus/deps` 包含 pybind11 2.13.6、bleak 0.22.3、dbus-fast 2.44.3、clang 19.1.7、pin 与 libpinocchio 3.8.0、cmeel-boost 1.89.0。使用 clang++-19 和系统 libclang-19。另将 Ubuntu 的 Eigen 3.4、Boost 1.83、fmt 10、POCO 1.14.2、protobuf 3.21.12 的开发文件、protoc 及相应运行库解包到 `Z/native-plus/tools/usr`。无需安装系统级软件包。
* `abb_run.py --index-only` 可以在已准备的工作目录里用新头文件生成 `cpp/abb/index.json`。需审核差异再更新 SDK 的 `src/platform/abb/declarations.json`。日常运行逐字节比较索引。保留旧名称与序号，未编号声明单列。

## 文件校验

`report.py` 对照固定目录、实际 SDK、方法回执、VM 文件、来宾和采集清单。每个名称只能进入一个证据层级。归档里的 `verify.py` 再从原始记录重算各表、性能中位数和分组，核对所有主机与来宾摘要。脚本的固定数量用于识别该快照发生的变化。新版本增减方法、修复失败项或提高证据层级时，应审阅差异并更新快照，不能混用两次运行的结果。

测试替换了设备、网络和部分依赖。对比原代码和 SDK 调用同一实现可以发现包装差异，双方共有的实现错误仍可能保留。结果不用于批准向实际设备发送命令。

在导出 P 核和 E 核 CPU 列表的机器上，运行器还会以 P、E、E、P 的顺序固定 CPU，使用四个独立进程采样。需要附上第二次比对时，先运行一次 methods，再将环境变量 `REPEAT_ARCHIVE` 指向该次输出下的 `archive` 目录运行 all。两次逐项证据必须完全一致，计时保留各自的测量值。

若还要比较两次语言矩阵，先运行一次 `languages`，将 `REPEAT_LANGUAGES` 指向它输出的 `languages.json.gz`，再运行 `all`。独立复跑比较绑定哈希、方法、引擎、查询数和型号交叉测试数。编译路径变化可能改变二进制哈希。

若需附上优化前的仿真原始计时，把 `SIM_REFERENCE` 设为测试区内上一版输出的轨迹文件目录。脚本逐一核对模型、版本和轨迹后才接受计时。两轮都用同一 MuJoCo 构建和相同 CPU。性能记录及校验只描述运行时测得的工作量与结果，不证明原厂设备时延。

可再用 `SIM_REPEAT` 指向一次独立的 `simulations` 输出中的 `simulation` 目录。两个目录都要通过模型与数据包摘要校验，整步计时在同一 CPU 上进行。

可选的 `REPEAT_MEMORY` 用于追加独立的复用核验。先运行全新的 `memory`，再用该次输出的 `memory-checkpoints` 作为 `MEMORY_REUSE` 另跑一次 `memory`。执行全新 `all` 时取消 `MEMORY_REUSE`，将 `REPEAT_MEMORY` 指向复用运行输出中的 `memory` 子目录。除复用标记外，六组回执的所有字段必须完全相同。
