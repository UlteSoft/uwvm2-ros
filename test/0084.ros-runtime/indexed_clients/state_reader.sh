#!/bin/bash
# Execute one generated SDK reader. Run inside the same restricted build environment as run.py.
set -euo pipefail
lang=$1
engine=$2
here=$(cd "$(dirname "$0")" && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
cd "$3/$lang/$engine"
python3 - "$here" <<'CHECK'
from pathlib import Path
import sys
sys.path[:0]=[sys.argv[1],str(Path(sys.argv[1]).parent)]
from relay import verify_output
from run_scene_vm import verify_gate
verify_gate()
verify_output(Path.cwd())
CHECK
export LANGROOT="$SDK/include/u2rosv2/platform/robot_state"
d=$LANGROOT
export TMPDIR=$PWD/tmp TMP=$PWD/tmp TEMP=$PWD/tmp
mkdir -p "$TMPDIR"
export LD_LIBRARY_PATH="$PWD:$LD_LIBRARY_PATH"
cc=clang-22
if [[ " as java kotlin typescript wat " != *" $lang "* ]]; then
 "$cc" -fPIC -O2 -c "$SDK/platform/robot_state/projection.c" -o projection.o
 "$cc" -shared projection.o -o libwros_state.so
fi
run_wasm() {
 "$RUNTIME" "--runtime-$engine" --runtime-compile-threads 1 --runtime-llvm-jit-cache-path disable --run "$1"
}
case "$lang" in
 ada)
   export GCC_EXEC_PREFIX="$OPT/lib/gcc/" ADA_INCLUDE_PATH="$ADA_INCLUDE" ADA_OBJECTS_PATH="$OPT/lib/gcc/x86_64-linux-gnu/15/adalib"
   gnatmake-15 -I"$d/ada" verify.adb -o check -largs projection.o -B/usr/lib/gcc/x86_64-linux-gnu/15/
   ./check ;;
 fortran)
   "$FC" -c "$d/fortran/wros_state.f90" test.f90 -ffree-line-length-none -fno-range-check
   gcc-15 wros_state.o test.o projection.o -l:libgfortran.so.5 -o check
   ./check ;;
 d) ldc2 "$d/d/wros_state.d" test.d projection.o -of=check; ./check ;;
 nim) nim c --nimcache:"$PWD/cache" --path:"$d/nim" --passL:projection.o --out:check -r verify.nim ;;
 pascal)
   "$PPCX64" -n -Fu"$PASCAL_RTL" -Fu"$d/pascal" -FU. -kprojection.o -k-lc -k-lm -k-dynamic-linker -k/lib64/ld-linux-x86-64.so.2 -ocheck verify.pas
   ./check ;;
 go)
   export GOPATH="$PWD/gopath" GOCACHE="$PWD/cache" GOTMPDIR="$TMPDIR" GOSUMDB=off GOPROXY=off GOTELEMETRY=off GOTOOLCHAIN=local GOMAXPROCS=2
   CGO_ENABLED=1 go run . ;;
 odin)
   "$ODIN_ROOT/bin/odin" build . -thread-count:1 -build-mode:obj -out:probe.o
   "$cc" -no-pie probe*.o projection.o -lm -o check
   ./check ;;
 zig)
   export ZIG_LOCAL_CACHE_DIR="$PWD/zig-local" ZIG_GLOBAL_CACHE_DIR="$PWD/zig-global"
   "$ZIG" build-exe verify.zig projection.o -lc -lm -O ReleaseSmall -femit-bin=check
   ./check ;;
 swift)
   libs="$(dirname "$SWIFT_FRONTEND")/../lib/swift/linux"
   "$SWIFT_FRONTEND" -emit-object -whole-module-optimization -module-name Probe -module-cache-path "$PWD/cache" -I "$d/swift" "$d/swift/Observation.swift" main.swift -o swift.o
   "$cc" swift.o projection.o -L"$libs" -lswiftCore -lswiftSwiftOnoneSupport -Wl,-rpath,"$libs" -o check
   ./check ;;
 csharp|fsharp|visual-basic)
   dn="$DOTNET_ROOT/dotnet"
   pack=$(echo "$DOTNET_ROOT"/sdk/*/FSharp/library-packs)
   "$dn" build test.*proj --disable-build-servers -p:UseSharedCompilation=false -p:RestoreSources="$pack" -m:1
   "$dn" bin/Debug/net10.0/test.dll ;;
 java|kotlin)
   javac -encoding utf8 -d . "$d/java/Observation.java"
   if test "$lang" = java; then
     javac -cp . Main.java
     java -cp . Main
   else
     kotlinc -cp . "$d/kotlin/Observation.kt" Main.kt -include-runtime -d check.jar
     java -cp .:check.jar MainKt
   fi ;;
 moonbit)
   moonc="$MOON_HOME/bin/moonc"
   "$moonc" build-package -target native -std-path "$MB_NATIVE" -pkg client -is-main -o client.core "$d/moonbit/observation.mbt" main.mbt
   "$moonc" link-core -target native -main client "$MB_NATIVE/builtin/builtin.core" "$MB_NATIVE/prelude/prelude.core" client.core -o check.c
   "$cc" -O2 -I"$MOON_HOME/include" check.c projection.o "$MOON_HOME"/lib/runtime/{runtime,env,utf,backtrace}.c "$MOON_HOME/lib/libbacktrace.a" -ffunction-sections -fdata-sections -Wl,--gc-sections -lm -o check
   ./check ;;
 r)
   "$cc" -shared -fPIC -I/usr/share/R/include "$d/r/bridge.c" projection.o -o wrosstate.so
   Rscript --vanilla test.R ;;
 tcl)
   "$cc" -shared -fPIC -I/usr/include/tcl "$d/tcl/bridge.c" projection.o -ltcl8.6 -o wrosstate.so
   tclsh test.tcl ;;
 cl)
   sbcl --noinform --disable-debugger --script test.lisp ;;
 objc|objcpp)
   "$cc" -O1 -I"$SDK/platform/robot_state" test.m* projection.o -l:libobjc.so.4 -o check
   ./check ;;
 typescript)
   node -e '
    const ts=require(process.argv[1]);
    const p=ts.createProgram(["main.mts"],{strict:true,lib:["lib.es2022.d.ts"],module:ts.ModuleKind.NodeNext,target:ts.ScriptTarget.ES2022});
    const errors=ts.getPreEmitDiagnostics(p);
    if(errors.length){console.error(errors.map(e=>e.messageText));process.exit(1);}
    if(p.emit().emitSkipped) process.exit(2);' "$SDK/src/compilers/typescript/compiler/typescript.js"
   node main.mjs ;;
 wat)
   wat2wasm test.wat -o result.wasm
   run_wasm result.wasm ;;
 as)
   src="$SDK/src/compilers/as"
   cp "$src/compile.mjs" .
   ln -s "$src/compiler" node_modules
   node --preserve-symlinks compile.mjs --address-bits 32
   run_wasm result.wasm ;;
 *) exit 2 ;;
esac
echo "PASS $lang $engine"
