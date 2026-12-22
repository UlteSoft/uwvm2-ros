#!/usr/bin/env bash
# A warm kernel and WRJ1 comparison on one CPU of each available class.
set -euo pipefail
export RAYON_NUM_THREADS=1
vm="$Z/build/paired/x86_64/uwvm2-ros"
if [[ ${1:-} == release ]];then
    vm="${LIMIT_VMS:-$V/.tmp/field-observation-1216/paired-1217/release}/x86_64/uwvm2-ros"
fi
export WASMTIME="${WASMTIME:-$(command -v wasmtime)}"
python3 -B -c 'from evidence import guard;guard()'
mkdir memory-bench
sha256sum "$vm" |cut -d' ' -f1 >memory-bench/vm
"$WASMTIME" --version >memory-bench/version
sha256sum "$WASMTIME" |cut -d' ' -f1 >memory-bench/wasmtime
python3 -B - <<'PY' >memory-bench/cpus
from pathlib import Path
from core_timing import cpus
import os
groups = {k:cpus(Path("/sys/devices/cpu_"+k+"/cpus")) for k in ("core", "atom")}
if not all(groups.values()):
    groups={"host":sorted(os.sched_getaffinity(0))}
for k,v in groups.items():
    print(k,v[len(v)//2])
PY
[[ -s memory-bench/cpus ]]
jobs=()
while read -r kind cpu;do
    (
        dir="$PWD/memory-bench/$kind"
        mkdir "$dir"
        run=(taskset -c "$cpu" python3 -B "$RT/benchmark_ros_memories.py" --runtime "$vm" --output "$dir" --batches 9 --rounds 2)
        "${run[@]}" --wasmtime "$WASMTIME" --kind kernel mixed atomic32 atomic64 rmw32 rmw64 >"$dir/kernels.jsonl"
        "${run[@]}" --thread-clock --kind wire >"$dir/wire.jsonl"
    ) </dev/null &
    jobs+=("$!")
done <memory-bench/cpus
failed=0
for job in "${jobs[@]}"; do wait "$job" || failed=1; done
exit "$failed"
[[ $(sha256sum "$vm" |cut -d' ' -f1) == $(cat memory-bench/vm) ]]
