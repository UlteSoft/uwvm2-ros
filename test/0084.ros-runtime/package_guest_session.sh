#!/bin/bash
# Package a local session kit after stage_guest_session_kit.py and the
# language matrix have both passed. No signer, provider or device credential.
set -euo pipefail
sdk=$(realpath "$1")
kit=$(realpath "$2")
out=$(realpath -m "$3")
test ! -e "$out"
test -s "$kit/index.json"
scratch=$(mktemp -d -p "$(dirname "$out")" session.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
cat >"$scratch/README.md" <<'MD'
# robot_state Guest kit

[中文会话指南](platform/robot_state/GUEST.zh.md) · [Guest sessions](platform/robot_state/GUEST.md)

本地验收包提供 32 种语言的会话源码、示例、链接和导入检查脚本。prebuilt 目录提供三种地址配置的静态库、两个内存布局的会话模块，以及部分语言的 wasm32 运行时模板。模板清单见 prebuilt/index.json。各语言编译器、外部链接器、Python 解释器和目标 VM 需另行准备。模板不能代替签名应用或设备驱动。不要从设备权限或模拟输入推断实机已获授权。

The prebuilt directory contains the libraries, memory-layout modules and selected Wasm32 interpreter templates listed in prebuilt/index.json. Use a matching build toolchain and a separate target VM. Production use requires its own review, signing and device commissioning.

~~~sh
python3 -B src/qualification/bindings/robot_state_session_build.py embed lua \
  --entry platform/robot_state/examples/session/lua/main.lua \
  --runtime prebuilt/wasm32/runtime/lua.wasm -o "$PROJECT/guest.wasm"
~~~
MD
cp -r "$kit" "$scratch/prebuilt"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 --exclude=__pycache__ --exclude=tests \
    --exclude='*.pyc' --exclude=target --exclude=.tmp -c \
    -C "$scratch" README.md prebuilt \
    -C "$sdk" LICENSE platform/robot_state include/u2rosv2/platform/robot_state \
    include/u2rosv2/universal/rust/uwrosv2 src/qualification/bindings/robot_state_session_build.py \
    src/compilers/cc/policy/{artifacts,imports}.py src/compilers/js/project_image.py \
    src/runtimes/{lua/project,mruby/ruby_project,tcl/bundle,r/project,perl/project,php/project,ecl/project}.py \
    | zstd -q -3 -T2 -o "$scratch/archive.tar.zst"
mv "$scratch/archive.tar.zst" "$out"
sha256sum "$out"
