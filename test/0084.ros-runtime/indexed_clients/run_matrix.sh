#!/usr/bin/env bash
# Run in an already isolated disk-backed workspace. See README.zh.md for prerequisites.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
here=$(cd "$(dirname "$0")" && pwd -P)
rt=$(dirname "$here")
vm=$(cd "$rt/../.." && pwd -P)
SDK=$(realpath -e "${SDK:?export SDK}")
RUNTIME=$(realpath -e "${RUNTIME:?export RUNTIME}")
export SDK RUNTIME
export PYTHONPATH="$SDK/platform:$rt:${PYTHONPATH:-}"
export OPENBLAS_NUM_THREADS=1
ulimit -c 0
python3 - "$here" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from relay import verify_output
from run_scene_vm import verify_gate
verify_gate()
for p in (Path.cwd(),*[Path(os.environ[k]) for k in ("HOME","TMP","TEMP","TMPDIR")]):
    verify_output(p.resolve())
for path in ("/tmp","/dev/shm"):
    if Path(path).exists() and not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise RuntimeError("mask "+path+" with a read-only empty directory before running")
PY
# Detect a changed executable between stages, including runs split across invocations.
vm_digest=$(sha256sum -- "$RUNTIME")
vm_digest=${vm_digest%% *}
if [[ -n ${RUNTIME_SHA256:-} && "$RUNTIME_SHA256" != "$vm_digest" ]]; then
    echo "VM digest differs from RUNTIME_SHA256" >&2
    exit 1
fi
verify_runtime_image() {
    local current
    current=$(sha256sum -- "$RUNTIME") || return 1
    if [[ ${current%% *} != "$vm_digest" ]]; then
        echo "VM changed since the beginning of this run" >&2
        return 1
    fi
}
work=$PWD
jobs=${JOBS:-5}
host=$(dirname "$RUNTIME")
state="$SDK/platform/robot_state"
bindings="$SDK/src/qualification/bindings"
common=(--sdk "$SDK" --runtime "$RUNTIME")
mkdir -p build logs
stage() {
    local log=$1
    shift
    verify_runtime_image
    echo "Running $log"
    "$@" >"logs/$log" 2>&1 || { tail -30 "logs/$log" >&2; return 1; }
    verify_runtime_image
}

contracts() {
    local item
    for item in src/abi/generate_language_bindings.py src/compilers/zig/generate_bindings.py src/platform/generate.py src/platform/generate_vendor_rpc_catalog.py; do
        python3 "$SDK/$item" --check || return 1
    done
    python3 "$SDK/src/abi/generate.py" --vm "$vm" --check
}

extensions() {
    local bundle="$rt/run_ros_sdk_matrix.py"
    local label
    for label in private shared; do
        local flags=()
        if [[ $label == shared ]]; then flags+=(--shared); fi
        stage "$label" python3 "$rt/run_ros_indexed_sdk.py" "${common[@]}" --compiler "$GUEST_CC" \
            --output "build/$label" --jobs "$jobs" "${flags[@]}"
    done
    stage rust python3 "$rt/run_ros_indexed_rust.py" --sdk "$SDK" --prefixes "$PREFIXES" --output build/rust --jobs "$jobs"
    python3 "$bundle" pack --sdk "$SDK" --private build/private --shared build/shared --bundle build/c-bundle
    python3 "$bundle" pack-rust --sdk "$SDK" --mixed build/rust --bundle build/rust-bundle
    for label in c rust; do
        stage "$label-run" python3 "$bundle" run --runtime "$RUNTIME" --bundle "build/$label-bundle" \
            --output "build/$label-run" --jobs "$jobs"
    done
    local client=(python3 "$here/platform_matrix.py" "${common[@]}" --prefixes "$PREFIXES" --jobs "$jobs")
    stage main "${client[@]}" --output build/main --languages wat go as zig ada fortran pascal swift \
        moonbit java kotlin csharp fsharp visual-basic d nim odin objc objcpp
    stage second "${client[@]}" --output build/second --languages lua ruby perl php r tcl cl py js typescript
    stage standard "${client[@]}" --output build/standard --languages go --go-frontend standard
    stage profiles python3 "$here/platform_profiles.py" "${common[@]}" --output build/profiles --jobs "$jobs"
    stage generic python3 "$here/generic.py" "${common[@]}" --output build/generic --jobs "$jobs"
}

state_detail() (
    set -eu
    local d="$work/build/detail" l e
    mkdir "$d"
    cd "$d"
    for l in js php ruby lua perl; do
        ln -s "$SDK/include/u2rosv2/platform/robot_state/$l" "$l"
    done
    gcc -O2 -I"$state" "$state/projection.c" "$bindings/robot_state_projection.c" -o verify -lm
    for e in int aot; do
        python3 "$bindings/robot_state_frames.py" "$work/build/corpus/c/$e" >"$e.tsv"
        ./verify <"$e.tsv"
        for l in js php ruby lua perl; do
            python3 "$bindings/robot_state_scripts.py" "$work/build/corpus/$l/$e" --language "$l" --root "$d"
        done
    done
)

state_matrix() {
    local d lang engine compiler secondary prefix group target
    stage corpus python3 "$here/state_corpus.py" "${common[@]}" --samples build/samples --output build/corpus --jobs "$jobs"
    stage reader-prepare python3 "$here/state_readers.py" --sdk "$SDK" --corpus build/corpus --output build/readers
    : >logs/readers
    for d in build/readers/*; do
        lang=$(basename "$d")
        for engine in int aot; do
            stage "readers-$lang-$engine" bash "$here/state_reader.sh" "$lang" "$engine" "$work/build/readers"
            tail -1 "logs/readers-$lang-$engine" >>logs/readers
        done
    done
    state_detail >logs/detail
    for lang in c c++ rust; do
        compiler=$GUEST_CC
        secondary=4
        if [[ $lang == rust ]]; then compiler=$STATE_WRRS; secondary=1; fi
        for engine in int aot; do
            if [[ $engine == int ]]; then prefix=state; group=abi; else prefix=round2; group=round2; fi
            for target in wasm32 wasm64 wasm64_adm16; do
                stage "$group-$lang-$target" python3 "$rt/robot_state_abi.py" --sdk "$SDK" \
                    --samples "$work/build/corpus/$lang/$engine" --host "$host" --compiler "$compiler" \
                    --language "$lang" --target "$target" --secondary "$secondary" --unbounded \
                    --jobs "$jobs" --output "$work/build/$prefix-$lang-$target"
            done
        done
    done
}

references() {
    stage reference python3 "$here/upstream_matrix.py" --sdk "$SDK" --output build/reference \
        --interfaces "$INTERFACES" --aimdk "$AIMDK" --limx "$LIMX"
    local options=("${common[@]}" --jobs "$jobs" --reference build/reference)
    stage fields python3 "$here/field_matrix.py" "${options[@]}" --compiler "$GUEST_CC" --output build/fields
    stage typed python3 "$here/field_clients.py" "${options[@]}" --prefixes "$PREFIXES" --clients build/main --output build/typed --runtime-timeout "${RUNTIME_TIMEOUT:-120}"
    stage projected python3 "$here/field_readers.py" "${options[@]}" --clients build/main --output build/projected
}

if [[ $# == 0 ]]; then set -- contract extensions packages state reference methods verify; fi
for task in "$@"; do
    verify_runtime_image
    case "$task" in
        contract) stage contract contracts ;;
        extensions) extensions ;;
        packages) stage examples python3 "$here/packaged_examples.py" "${common[@]}" \
            --compiler "$GUEST_CC" --output build/examples --jobs "$jobs" --check-services --runtime-timeout "${RUNTIME_TIMEOUT:-100}" ;;
        state) state_matrix ;;
        reference) references ;;
        native-messages)
            stage native-messages python3 "$here/native_messages.py" --sdk "$SDK" \
                --reference build/reference --interfaces "$INTERFACES" --aimdk "$AIMDK" \
                --dds "$DDS_PREFIX" --ros1 "$ROS1_SOURCE" --output build/native-messages ;;
        methods)
            stage methods python3 "$here/domain_methods.py" --sdk "$SDK" --output build/methods
            stage wrappers python3 "$here/method_clients.py" "${common[@]}" --output build/wrappers --jobs "$jobs"
            stage scripted python3 "$here/method_scripts.py" --sdk "$SDK" --output build/scripted --jobs "$jobs"
            stage method-typed python3 "$here/method_typed.py" --sdk "$SDK" --clients build/main --prefixes "$PREFIXES" \
                --output build/method-typed --jobs "$jobs" ;;
        spot)
            stage spot python3 "$here/spot_methods.py" --sdk "$SDK" --capture build/scripted/boston_dynamics/js/js.out \
                --output build/spot-methods ;;
        spot-rpc)
            stage spot-rpc python3 "$here/spot_rpc.py" --sdk "$SDK" --output build/spot-rpc.json ;;
        kortex)
            stage kortex python3 "$here/kortex_clients.py" --sdk "$SDK" --wheels "$KORTEX_WHEELS" \
                --deps "$KORTEX_DEPS" --output build/kortex ;;
        services)
            stage service-matrix python3 "$here/service_matrix.py" --sdk "$SDK" --output build/services.json
            stage service-clients python3 "$here/service_clients.py" --sdk "$SDK" --output build/service-clients --jobs "$jobs" ;;
        vendor-methods)
            stage vendor-methods python3 "$here/vendor_methods.py" "${common[@]}" \
                --captures build/scripted --unitree "$UNITREE_SOURCE" \
                --interfaces "$INTERFACES" --limx "$LIMX" --compiler "$GUEST_CC" \
                --output build/vendor-methods/vendor_methods.json ;;
        verify|strict|strict-native|strict-all)
            extra=()
            if [[ $task != verify ]]; then extra+=(--require-lossless); fi
            if [[ $task == strict-native || $task == strict-all ]]; then extra+=(--require-native-messages); fi
            if [[ $task == strict-all ]]; then extra+=(--require-methods --require-spot --require-services --require-packaged-services --require-vendor-methods); fi
            if [[ $task == strict-all && -d build/kortex ]]; then extra+=(--require-kortex); fi
            python3 "$here/verify_matrix.py" "${common[@]}" --work "$work" \
                --output "${EVIDENCE:-$work/evidence/$task}" "${extra[@]}" ;;
        *) echo "Unknown stage $task" >&2; exit 2 ;;
    esac
    verify_runtime_image
done
