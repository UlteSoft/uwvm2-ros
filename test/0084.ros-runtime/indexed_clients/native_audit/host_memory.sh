#!/usr/bin/env bash
set -euo pipefail
python3 -B -c 'from evidence import guard; guard()'
mkdir -p memory
vm_base="$Z/build/paired"
sysroot=""
if [[ ${1:-} == release ]]; then
    vm_base="${LIMIT_VMS:-$V/.tmp/field-observation-1216/paired-1217/release}"
    sysroot="${LIMIT_SYSROOT:-$V/.tmp/field-observation-1216/sysroot}"
fi
probe_memory() {
    local arch=$1 target=$2 backend=$3 threads=$4
    local prefix="$Z/tools/usr/$target"
    if [[ -n ${sysroot:-} ]]; then prefix="$sysroot/$arch"; fi
    local name="$arch-$backend"
    local -a runner=()
    if [[ -n $target ]]; then
        local qemu=qemu-arm
        [[ $arch != aarch64 ]] || qemu=qemu-aarch64
        runner=(--qemu-user "$Z/tools/usr/bin/$qemu" --qemu-prefix "$prefix")
    fi
    python3 -B "$RT/run_ros_memory_types.py" --runtime "$vm_base/$arch/uwvm2-ros" \
        --output "$PWD/memory/$name" --checkpoint-dir "$PWD/memory-checkpoints" --backend "$backend" --jobs "$threads" --runtime-timeout 1600 \
        "${runner[@]}" >"memory/$name.log" 2>&1
}
jobs_to_wait=()
probe_memory x86_64 '' software 2 & jobs_to_wait+=("$!")
probe_memory i686 '' software 2 & jobs_to_wait+=("$!")
probe_memory aarch64 aarch64-linux-gnu software 5 & jobs_to_wait+=("$!")
probe_memory armhf arm-linux-gnueabihf software 6 & jobs_to_wait+=("$!")
probe_memory arm arm-linux-gnueabi software 6 & jobs_to_wait+=("$!")
probe_memory aarch64 aarch64-linux-gnu arm-mte 4 & jobs_to_wait+=("$!")
failures=0
for job in "${jobs_to_wait[@]}"; do wait "$job" || failures=1; done
for result in memory/*.log; do tail -n 2 "$result"; done
exit "$failures"
