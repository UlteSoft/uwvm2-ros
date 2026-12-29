#!/usr/bin/env bash
# Explicit set of slower standard operations from the 12-17 run plus the two earlier near ties.
set -euo pipefail
export RAYON_NUM_THREADS=1
export WASMTIME="${WASMTIME:-$(command -v wasmtime)}"
vm="${LIMIT_VMS:-$V/.tmp/field-observation-1216/paired-1217/release}/x86_64/uwvm2-ros"
python3 -B -c 'from evidence import guard;guard()'
mkdir recheck
sha256sum "$vm" |cut -d' ' -f1 >recheck/vm
sha256sum "$WASMTIME" |cut -d' ' -f1 >recheck/wasmtime
python3 -B - <<'PY' >recheck/cpus
from pathlib import Path
from core_timing import cpus
import os
groups={k:cpus(Path("/sys/devices/cpu_"+k+"/cpus")) for k in ("core","atom")}
if not all(groups.values()):groups={"host":sorted(os.sched_getaffinity(0))}
for k,v in groups.items():print(k,v[len(v)//2])
PY
cases=(mixed1-32-shared rmw320-32-shared rmw320-64-shared rmw641-64-shared-byte atomic641-32-shared rmw321-64-shared-byte rmw640-32-shared-byte)
jobs=()
while read -r kind cpu; do
    (
        dir="$PWD/recheck/$kind"
        mkdir "$dir"
        taskset -c "$cpu" python3 -B "$RT/benchmark_ros_memories.py" --runtime "$vm" --output "$dir" \
            --wasmtime "$WASMTIME" --batches 17 --rounds 6 --only "${cases[@]}" >"$dir/cases.jsonl"
    ) </dev/null &
    jobs+=("$!")
done <recheck/cpus
failed=0
for job in "${jobs[@]}";do wait "$job" || failed=1;done
[[ $(sha256sum "$vm"|cut -d' ' -f1) == $(cat recheck/vm) && $(sha256sum "$WASMTIME"|cut -d' ' -f1) == $(cat recheck/wasmtime) ]]
exit "$failed"
