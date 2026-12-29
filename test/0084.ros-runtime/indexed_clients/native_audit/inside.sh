#!/usr/bin/env bash
# Called inside the offline mount namespace by run.sh.
set -eu
[[ "$PWD" == "$N" && "$N" == "$Z"/native-audit.* ]]
export P="$SDK/src/platform"
export PYTHONPATH="$RUNNERS"
python3 -B -c 'from evidence import guard; guard()'
ln -s "$D" ros-review-1216
if [[ $1 == verify || $1 == live ]]; then
    ln -s "$V/documents/runtime/ros-confirm-1217" archive
    python3 -B archive/verify.py
    if [[ $1 == live ]]; then python3 -B "$RUNNERS/live_sources.py"; fi
    exec python3 -B "$RUNNERS/test_verify.py"
fi
source "$Z/env"
export CXX=clang++-19
export PYTHONPATH="$RUNNERS:$N/deps:$Z/vendor-deps:$Z/spot-deps:$PYTHONPATH"
export XDG_CONFIG_HOME="$N/config" XDG_DATA_HOME="$N/data" XDG_RUNTIME_DIR="$N/runtime"
export CLANG_MODULE_CACHE_PATH="$N/cache/clang" SWIFT_MODULECACHE_PATH="$N/cache/swift"
export DOTNET_CLI_HOME="$N/dotnet-home" NUGET_PACKAGES="$N/nuget"
export JAVA_TOOL_OPTIONS="-Djava.io.tmpdir=$TMPDIR -XX:-UsePerfData -XX:ActiveProcessorCount=2 -Duser.home=$HOME"
export GOCACHE="$N/cache/go" GOPATH="$HOME/go" PIP_CACHE_DIR="$N/cache/pip"
mkdir -p ref cpp config data runtime
chmod 700 runtime
run_languages() {
    cp -a "$Z/nuget" "$N/nuget"
    local -a jobs_to_wait=()
    for runner in names_typed names_native names_managed names_scripts; do
        python3 "$RUNNERS/$runner.py" &
        jobs_to_wait+=("$!")
    done
    failures=0
    for job in "${jobs_to_wait[@]}"; do
        wait "$job" || failures=1
    done
    [[ $failures == 0 ]]
    python3 "$RUNNERS/names_report.py"
}
run_profiles() {
    /usr/bin/python3 -B "$RUNNERS/generic_rust.py"
    export GUEST_CC="$Z/bin/guestcc" GENERIC_WRRS="$N/generic-rust/bin/wrrs"
    local -a common=(--runtime "$Z/build/paired/x86_64/uwvm2-ros" --sdk "$SDK")
    if [[ ! -d $N/nuget ]]; then cp -a "$Z/nuget" "$N/nuget"; fi
    python3 "$I/generic.py" "${common[@]}" --output "$N/generic" --jobs 4 --runtime-timeout 650 &
    local client_job=$! failed=0
    python3 "$RUNNERS/profile_probe.py" || failed=1
    wait "$client_job" || failed=1
    [[ $failed == 0 ]]
}
run_memory() {
    if [[ -n ${MEMORY_REUSE:-} ]]; then
        local old
        old=$(realpath -e "$MEMORY_REUSE")
        [[ $old == "$Z"/*/memory-checkpoints && -d $old && -z "$(find "$old" -type l -print -quit)" ]]
        cp -a "$old" "$N/memory-checkpoints"
    fi
    bash "$RUNNERS/host_memory.sh"
    python3 -B "$RUNNERS/check_resume.py"
}
run_performance() {
    bash "$RUNNERS/memory_bench.sh" "$@"
    bash "$RUNNERS/memory_repeat.sh" "$@"
}
if [[ $1 == recheck ]]; then exec bash "$RUNNERS/recheck.sh"; fi
if [[ $1 == compare-memory ]]; then
    exec python3 -B "$RUNNERS/memory_compare.py"
fi
if [[ $1 == release-performance ]]; then
    mkdir release-matrix
    cd release-matrix
    run_performance release
    exit
fi
if [[ $1 == performance ]]; then
    run_performance
    exit
fi
if [[ $1 == simulations ]]; then
    exec bash "$RUNNERS/simulations.sh"
fi
if [[ $1 == limits ]]; then
    export PYTHONPATH="$SDK/platform:$PYTHONPATH"
    exec python3 -B "$RUNNERS/state_limits.py"
fi
if [[ $1 == workspaces ]]; then
    exec python3 -B "$RUNNERS/state_workspaces.py"
fi
if [[ $1 == memory-selected ]]; then
    python3 -B "$RUNNERS/selected_memory.py"
    bash "$RUNNERS/host_memory.sh"
    python3 -B "$RUNNERS/check_resume.py"
    exec python3 -B "$RUNNERS/selected_memory.py" --verify
fi
run_release_hosts() (
    mkdir -p release-matrix
    cd release-matrix
    python3 -B "$RUNNERS/replay_native.py" --release
    python3 -B "$RUNNERS/lookup.py" --release
)
if [[ $1 == release-hosts ]]; then
    run_release_hosts
    exit
fi
if [[ $1 == release-memory ]]; then
    mkdir release-matrix
    cd release-matrix
    exec bash "$RUNNERS/host_memory.sh" release
fi
if [[ $1 == memory ]]; then
    run_memory
    exit
fi
if [[ $1 == profiles ]]; then
    run_profiles
    exit
fi
if [[ $1 == languages || $1 == languages-fields ]]; then
    run_languages
    if [[ $1 == languages-fields ]]; then bash "$RUNNERS/rerun_fields.sh"; fi
    exit
fi
for asset in tools deps upstream; do
    ln -s "$Z/native-plus/$asset" "$asset"
done
python3 "$RUNNERS/sources.py"
run_driver_bench() {
    python3 "$RUNNERS/driver_bench.py"
    mv driver-bench.json driver-bench-repeat.json
    python3 "$RUNNERS/driver_bench.py"
    python3 -B - <<'PY'
from evidence import ROOT, guard
from verify import load, verify_driver_bench
guard()
verify_driver_bench([load(ROOT / f"driver-bench{s}.json") for s in ("", "-repeat")])
PY
}
if [[ $1 == drivers ]]; then
    python3 "$RUNNERS/drfl_run.py"
    python3 "$RUNNERS/kinova_run.py"
    run_driver_bench
    exit
fi
if [[ $1 == linked ]]; then
    exec bash "$RUNNERS/link_layers.sh"
fi
python3 "$P/native_inventory.py" --out inventory.json
python3 "$I/vendor_methods.py" --sdk "$SDK" --runtime "$Z/build/paired/x86_64/uwvm2-ros" \
    --captures "$Z/build/scripted" --unitree "$Z/unitree" --interfaces "$Z/interfaces" \
    --limx "$Z/limx" --compiler "$Z/bin/guestcc" --output "$N/ref/vendor_methods.json"
python3 "$I/spot_methods.py" --sdk "$SDK" --capture "$Z/build/scripted/boston_dynamics/js/js.out" --output "$N/ref/spot"
python3 "$I/service_matrix.py" --sdk "$SDK" --output "$N/ref/services.json"
for task in dispatch elephant_run elephant_components enum_cases pro630_run device_factory elephant_arity fanuc_run ur_run drfl_run kinova_run franka_run; do
    python3 "$RUNNERS/$task.py"
done
/usr/bin/python3 -B "$RUNNERS/stretch_run.py"
python3 -B "$RUNNERS/stretch_arrays.py"
bash "$RUNNERS/abb.sh"
python3 "$RUNNERS/abb_run.py"
python3 "$RUNNERS/abb_link.py"
python3 "$RUNNERS/validation.py"
python3 "$RUNNERS/stretch_perf.py"
python3 "$RUNNERS/core_timing.py"
if [[ $1 == methods ]]; then
    exec python3 "$RUNNERS/report.py" --methods-only
fi
run_driver_bench
bash "$RUNNERS/link_layers.sh"
run_languages
bash "$RUNNERS/rerun_fields.sh"
run_profiles
run_memory
python3 -B "$RUNNERS/state_workspaces.py"
if [[ -n ${LIMIT_VMS:-} ]]; then
    (mkdir release-matrix && cd release-matrix && bash "$RUNNERS/host_memory.sh" release)
    run_release_hosts
    (cd release-matrix && run_performance release)
    python3 -B "$RUNNERS/memory_compare.py"
    bash "$RUNNERS/recheck.sh"
    PYTHONPATH="$SDK/platform:$PYTHONPATH" python3 -B "$RUNNERS/state_limits.py"
    if [[ -n ${PRIOR_BULK:-} ]]; then python3 -B "$RUNNERS/prior_bulk.py" "$PRIOR_BULK"; fi
fi
bash "$RUNNERS/simulations.sh"
run_performance
python3 "$RUNNERS/lookup_timing.py"
python3 "$RUNNERS/replay_native.py"
python3 "$RUNNERS/lookup.py"
python3 "$RUNNERS/report.py"
python3 archive/verify.py
python3 "$RUNNERS/test_verify.py"
