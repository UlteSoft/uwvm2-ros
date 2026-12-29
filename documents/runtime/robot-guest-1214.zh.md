# Robot State Guest 与预编译工具链验收

2026 年 12 月 14 日 · Linux · 本地实验室 · 暂缓生产签发

本次交付支持在 x86_64 构建机上离线恢复缺失组合所需的 SDK 编译工具，并将生成的 Wasm 交给对应架构的 VM。目标机上原生安装这些编译器仍有缺口。Robot State 的 32 个客户端均完成了有签名的只读 Guest 会话。所有设备端点均为本地仿真。现场告警、控制周期、机械互锁、长稳和原厂兼容性仍待实机验收。

## 下载内容与验签边界

两个压缩包在实验室工作目录的 work 下，目录相对 VM 仓库为
~~~text
.tmp/robot-adapters-1213/partners/v2/ros-memory-types/perf-1214/guest-completion
~~~

| 文件 | 用途 | SHA-256 |
| --- | --- | --- |
| guest-prebuilt-744.tar.zst | 离线预编译工具链、目标 VM、安装脚本、配对清单 | 2f513dc002b52a7d93b6075f16e14909779ef391ce6b4b4c3099993bbfcf6c63 |
| robot-state-guest.tar.zst | 32 种语言源码和示例、静态库、内存布局模块、部分解释器模板及链接与导入检查脚本 | c517375a06092b64526967603b6f1293645f39bf8dd9bcdd9f8e6773c3fb4486 |

[验收总表与每次离线重编结果](robot-guest-1214/delivery.json)包含两个压缩包的长度和摘要。离线包的 SDK 标识为本地 review。编译部分语言仍需要系统提供的宿主依赖。清单摘要能校验内容一致性，不能证明发布者身份。正式发布须用受控构建主机和固定版本重建，在独立可信渠道确认脚本、清单和发布签名。禁止部署实验室信任根或复用测试审批。包中没有现场授权凭据。

### 离线安装与复核

在现有 64 GiB cgroup 内使用项目磁盘工作区，将 LAB 指向上述目录。解包前核对两个文件和安装程序。下列命令以新建工作目录为例，PIN 是本次确认的 index.json 摘要。新包应独立核验并替换该值。

~~~sh
set -eu
export TMPDIR="$LAB/work/offline-check"
mkdir "$TMPDIR"
export TMP="$TMPDIR" TEMP="$TMPDIR"
cd "$TMPDIR"
tar -I zstd -xf "$LAB/work/guest-prebuilt-744.tar.zst"
PIN=c40778f9b4ac4ef4d251adf43f6fedf602ede98a377683f5d4f77289e856d4a3
python3 -B install/prebuilt.py verify . --sha256 "$PIN"
python3 -B install/prebuilt.py install . --sha256 "$PIN" \
  --platform robot_state --language rust --deployment-host linux-armhf \
  --output "$TMPDIR/producer"
~~~

仅提取目标运行时可用 --runtime-only。完整安装需在相符的构建机执行，目标 ELF 在安装阶段不会运行。部署前仍要核实目标 CPU、系统库和驱动。现场须独立签名、审批与核对回执。包内 install/PREBUILT.zh.md 说明如何重新生成索引。

## 744 个缺口

对 [原始安装规划](industrial-sdk-complete-1214.csv) 和当前 SDK 重跑规划，38 平台 × 32 语言 × 5 宿主共有 6,080 项。5,336 项默认计划可解析，744 项仍缺目标宿主原生编译器。计划中也包括默认安装绑定源码的条目，不能据此宣称 5,336 次编译成功。独立的绑定安装及重装清单复核通过 6,080 项，该步骤使用五种宿主配置。

| 语言 | i686 | aarch64 | armhf | arm | 跨机构建合计 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rust | 38 | 38 | 38 | 38 | 152 |
| Ada | 37 | 37 | 37 | 37 | 148 |
| Swift | 37 | 0 | 37 | 37 | 111 |
| MoonBit | 37 | 0 | 37 | 37 | 111 |
| C# | 37 | 0 | 0 | 37 | 74 |
| F# | 37 | 0 | 0 | 37 | 74 |
| Visual Basic | 37 | 0 | 0 | 37 | 74 |
| **合计** | **260** | **75** | **149** | **260** | **744** |

[逐项安装与执行记录](robot-guest-1214/approved-pairs.csv)列出编译器、C 依赖、VM、Wasm、源码选择和运行证据的摘要。260 个不同的平台与语言组合各编译一次，Wasm32 产物复用于不同部署 ABI。301 份安装清单包括 260 个编译器选择、37 份 C 依赖和 4 个目标 VM 套件，去重后共有 13,304 份文件内容。740 项平台程序在目标 VM 上退出码为零并独立重跑，另 4 项 Rust 使用有审批和签名的 Robot State 站点会话。普通平台程序通过只说明样例可运行。

屏蔽旧安装目录，抽取覆盖所有 20 种前端和宿主搭配的 ABB 示例，从空目录恢复编译器和部署 VM，再编译并执行。20 项通过。Ada、MoonBit、Swift 的 10 项与原产物逐字节相同。Rust 和 .NET 的 10 项摘要有变化，Rust、C# 样本可见不同的绝对源码路径。产物必须按最终摘要重新审查。重编后的 Robot State Rust 也产生了新摘要，已在五个平台执行新的签名与授权流程。

## Guest 会话与部署

32 种语言包括 C、C++、Objective-C、Objective-C++、Rust、WAT、AssemblyScript、Ada、Swift、MoonBit、C#、F#、Visual Basic、D、Fortran、Nim、Odin、Zig、Java、Kotlin、Go、JavaScript、TypeScript、Lua、Ruby、Tcl、Pascal、Python、Perl、PHP、R 和 Common Lisp。

会话经过权限打开、连接、提交、取回、整帧校验、读取和断开。标量桥接使用 connect、poll、size、byte、read、disconnect。C 系与 Rust 也有直接客户端。实际导入须包含 3 个通用接口和 4 个 Robot State 接口。命令运行时只接受逐项审核过的 WASIp1 启动权限。R 和 ECL 显式申请按进程隔离的磁盘工作区。未批准工作区的 R 用例记录了失败回执。WASIp1 指针保留在内存 0，合并 Go 例程的状态会话使用内存 1。选择区域必须属于当前模块。

| 试验 | 结果 | 说明 |
| --- | ---: | --- |
| [主签名矩阵](robot-guest-1214/approved.json) | 230 | 每个宿主运行 32 个 wasm32 客户端。C 另覆盖剩余 4 个 wasm32 配置和 5 个配置的另两种 ABI |
| [额外 Rust 签名矩阵](robot-guest-1214/rust-signed.json) | 90 | 3 个 ARM 宿主 × 3 ABI × 5 个站点配置 × 2 引擎 |
| [离线重建后的签名部署](robot-guest-1214/restored-signed.json) | 5 | 新摘要、新清单、新审批和独立运行回执 |
| [双引擎矩阵](robot-guest-1214/engines.json) | 750 | 5 个宿主 × 5 种直接客户端 × 5 个配置 × 3 ABI × 2 引擎。独立于签名部署统计 |

325 个完成的签名会话具有不同的尝试编号和审批摘要。复核覆盖最终签名模块、运行时与驱动、导入清单、权限、清单与回执、站点数据交付和进程退出。每个宿主使用同一版部署器。引擎矩阵中解释器与 AOT 各 375 项，ARM Rust 的 AOT 使用 fast-compile。先前并发测试曾触发测试程序的 90 秒保护，降低并发后全部通过。测试时限保留在测试程序中。会话没有隐式截止时间。重复站点测试在上一个测试进程退出后清理其私有套接字。

五种宿主实际运行了对应 ABI 的 C 编译器、归档器和链接器，构建 wasm32、wasm64、wasm64_adm16 加 MTE 三个目标。x86_64 和 i686 在本地执行，aarch64、armhf、arm 的编译使用 QEMU 用户态，部署使用隔离系统来宾。32 位 ARM 使用 ARM64 内核及相应的 32 位用户态。32 种语言的共同验收目标是 wasm32。五平台原生前端编译只覆盖 C 工具链，其他语言的 Wasm 可跨宿主复用。本次未对所有语言逐一认证多内存、共享内存、线程、MTE 和自定义页大小，也未重新认证 VTune 或 Wasmtime 性能。

离线 Guest 包解包后，以已编译的前端输出或脚本重新链接、嵌入 17 个应用，逐字节匹配。其他客户端仍需对应的编译器或解释器构建流程。单独通过 WABT wasm2c 复核状态转换、分片重试、帧失效、损坏帧、断开和重连。部署器单元测试通过 57 项，SDK 状态测试 28 项，安装器测试 9 项。

## 仿真与发布边界

配置为 Optimus、Atlas、Stretch、Digit observation 和 Digit full。Digit full 使用既有 Newton 千步轨迹末帧，其他配置为协议样本。另有 Unitree 模型与轨迹回归。以上不能证明特斯拉、波士顿动力或 Agility Robotics 授权接口、官方仿真或实机验收。会话只读，未向机器人发送运动命令。

测试工作区使用磁盘，宿主位于已有 wrosvendor.slice，memory.max 为 68,719,476,736 字节，memory.swap.max 为 0。测试未将临时文件或共享内存放入 /tmp 或 /dev/shm。

一张未启动的测试盘曾在同步后产生稳定但不同的普通读取与直接读取摘要。测试拒绝了该盘，隔离后重新生成并回读验证。[最终读回清单](robot-guest-1214/guest-storage.json)覆盖 39 张测试盘及 15 个程序，另 5 张盘见离线部署记录。最终 44 张盘、15 个程序和两个压缩包的普通与直接读取均一致。原异常根因尚未查明。正式签发前应在确认存储可靠的独立环境重建并完成现场验收。

## 复核入口

测试代码位于 [运行时测试目录](../../test/0084.ros-runtime)。在保留完整实验室产物及同一 SDK 的前提下，先用 verify_guest_sessions.py 对签名磁盘和日志做逐项复核，verify_guest_toolchains.py 核对配对与独立重跑，verify_guest_engines.py 核对双引擎的日志与样本，verify_guest_storage.py 核对未挂载盘，verify_guest_restore.py 核对新签名，最后使用 verify_guest_delivery.py 交叉比较。所有复核均在项目磁盘工作区及已有 cgroup 内进行。以下命令检查已经生成的证据和交付包，不会启动设备。

~~~sh
python3 -B test/0084.ros-runtime/verify_guest_delivery.py "$LAB" --output "$LAB/proof/review.json"
~~~
