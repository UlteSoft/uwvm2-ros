#!/bin/sh
set -eu
exec </dev/console >/dev/console 2>&1
b=/bin/busybox
fail() {
    echo CONTINUITY_FAILED
    "$b" sync
    "$b" poweroff -f
}
trap fail EXIT
ulimit -c 0
"$b" mount -t proc proc /proc
"$b" mount -t sysfs sysfs /sys
"$b" grep -q ' / ext4 ' /proc/mounts
test ! -e /tmp
test ! -e /dev/shm
"$b" mount -t cgroup2 none /sys/fs/cgroup
g=/sys/fs/cgroup
"$b" mkdir "$g/manager" "$g/workloads"
echo $$ >"$g/manager/cgroup.procs"
echo '+cpu +memory +pids' >"$g/cgroup.subtree_control"
echo '+cpu +memory +pids' >"$g/workloads/cgroup.subtree_control"
for name in workloads manager;do
    echo 1610612736 >"$g/$name/memory.max"
    echo 0 >"$g/$name/memory.swap.max"
done
dev=$("$b" cat /sys/class/block/vdb/dev)
test -b /dev/vdb || "$b" mknod /dev/vdb b "$(echo "$dev" | "$b" cut -d: -f1)" "$(echo "$dev" | "$b" cut -d: -f2)"
"$b" mount -t ext4 -o ro /dev/vdb /work
"$b" mkdir -p /run/staging
"$b" chmod 700 /run/staging
export HOME=/run/staging TMPDIR=/run/staging TEMP=/run/staging TMP=/run/staging PATH=/bin
for arg in $("$b" cat /proc/cmdline);do
    case "$arg" in
      bootstep=*) step=$(echo "$arg" | "$b" cut -d= -f2);;
      epoch=*) "$b" date -u -s "@$(echo "$arg" | "$b" cut -d= -f2)";;
    esac
done
LD_LIBRARY_PATH=/work/lib /work/usr/bin/python3.?? -IBS /work/bench.py "$step"
test ! -e /tmp
test ! -e /dev/shm
test -z "$("$b" ls -A /run/scratch)"
"$b" sync
echo "CONTINUITY_PASS $step"
trap - EXIT
"$b" poweroff -f
