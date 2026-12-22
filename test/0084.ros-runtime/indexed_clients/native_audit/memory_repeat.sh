#!/usr/bin/env bash
# Longer rechecks for two standard RMW cases and the ADM7 kernel flagged in the 12-14 run.
set -euo pipefail
export RAYON_NUM_THREADS=1
vm="$Z/build/paired/x86_64/uwvm2-ros"
if [[ ${1:-} == release ]];then
    vm="${LIMIT_VMS:-$V/.tmp/field-observation-1216/paired-1217/release}/x86_64/uwvm2-ros"
fi
export WASMTIME="${WASMTIME:-$(command -v wasmtime)}"
python3 -B -c 'from evidence import guard;guard()'
[[ $(sha256sum "$WASMTIME" |cut -d' ' -f1) == $(cat memory-bench/wasmtime) ]]
[[ $(sha256sum "$vm" |cut -d' ' -f1) == $(cat memory-bench/vm) ]]
jobs=()
while read -r kind cpu;do
    (
        dir="$PWD/memory-bench/$kind/repeat"
        mkdir "$dir"
        run=(taskset -c "$cpu" python3 -B "$RT/benchmark_ros_memories.py" --runtime "$vm" --output "$dir" --batches 17 --rounds 6)
        "${run[@]}" --wasmtime "$WASMTIME" --only rmw321-64-shared-byte rmw640-32-shared-byte >"$dir/wasmtime.jsonl"
        "${run[@]}" --thread-clock --only atomic640-32-shared-adm7 atomic640-32-shared >"$dir/extension.jsonl"
    ) </dev/null &
    jobs+=("$!")
done <memory-bench/cpus
failed=0
for job in "${jobs[@]}";do wait "$job" || failed=1;done
exit "$failed"
[[ $(sha256sum "$vm" |cut -d' ' -f1) == $(cat memory-bench/vm) ]]
