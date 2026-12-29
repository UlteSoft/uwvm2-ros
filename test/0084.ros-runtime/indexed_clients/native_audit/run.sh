#!/usr/bin/env bash
# Run from the VM checkout. The parent slice must already exist.
set -euo pipefail
export V="$(pwd -P)" VM="$(pwd -P)"
export I="$V/test/0084.ros-runtime/indexed_clients" RT="$V/test/0084.ros-runtime"
export D="$V/documents/runtime/ros-review-1216" SDK="${SDK:-$V/../uwvm2-ros-sdk-v2-new}"
export Z="${Z:-$V/.tmp/wros-verify-1216d}"
export RUNNERS="$(cd "$(dirname "$0")" && pwd -P)"
mode=${1:-verify}
case "$mode" in
    verify|live|methods|languages|languages-fields|linked|drivers|profiles|memory|release-memory|release-hosts|memory-selected|workspaces|limits|simulations|performance|release-performance|compare-memory|recheck|all) ;;
    *) echo "Usage: bash $0 [verify|live|methods|languages|languages-fields|linked|drivers|profiles|memory|release-memory|release-hosts|memory-selected|workspaces|limits|simulations|performance|release-performance|compare-memory|recheck|all]" >&2; exit 2 ;;
esac
[[ "$(realpath -e "$Z")" == "$V"/.tmp/* && "$(findmnt -n -T "$Z" -o FSTYPE)" == ext4 ]]
systemctl --user is-active --quiet wrosvendor.slice
export CG=/sys/fs/cgroup$(systemctl --user show wrosvendor.slice -p ControlGroup --value)
[[ "$(cat "$CG/memory.max")" == 68719476736 && "$(cat "$CG/memory.swap.max")" == 0 ]]
exec systemd-run --user --scope --quiet --slice=wrosvendor.slice \
    -p MemoryMax=68719476736 -p MemorySwapMax=0 bash -ec '
    set -u
    [[ $(cat /proc/self/cgroup) == */wrosvendor.slice/* ]]
    ulimit -c 0
    cd "$Z"
    export N="$(mktemp -d "$Z/native-audit.XXXXXXXX")"
    [[ -n $N && -d $N ]]
    printf "Output %s\n" "$N"
    export HOME="$N/home" TMPDIR="$N/tmp" TMP="$N/tmp" TEMP="$N/tmp" XDG_CACHE_HOME="$N/cache"
    export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
    mkdir -p "$N"/{home,tmp,cache,empty,nodev/shm}
    touch "$N"/nodev/{null,urandom}
    # Run one coherent version even if the checkout changes during the long replay.
    if [[ $1 != verify && $1 != live ]]; then
        mkdir "$N/runners"
        cp -p "$RUNNERS"/*.{py,sh,cpp,diff} "$RUNNERS/sources.json" "$RUNNERS/usb_requires_device.json" "$N/runners/"
        export RUNNERS="$N/runners"
    fi
    exec bwrap --die-with-parent --unshare-net --unshare-pid --ro-bind / / \
        --ro-bind "$N/nodev" /dev --bind "$N" "$N" --ro-bind "$N/empty" /tmp \
        --ro-bind "$N/empty" /dev/shm --dev-bind /dev/null /dev/null \
        --dev-bind /dev/urandom /dev/urandom --chdir "$N" bash "$RUNNERS/inside.sh" "$1"
' bash "$mode"
