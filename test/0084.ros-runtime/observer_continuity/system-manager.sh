# This fragment is appended to the guest's /init only in --system-manager mode.
# Have PID 1 consume the system units, including their real User and Group.
# Keep /run on ext4 across the lab power cuts. Never let the manager mount a RAM disk.
test "$$" = 1
test -c /dev/console
"$b" mkdir -p /dev/pts /etc/systemd/system /etc/systemd/system.conf.d /run/lock
test -c /dev/ptmx || "$b" mknod -m 0666 /dev/ptmx c 5 2
"$b" mount -t devpts devpts /dev/pts
for path in /dev /run /run/lock; do "$b" mount --bind "$path" "$path"; done
# Pre-mask the reserved API mountpoint with an empty, inaccessible,
# read-only ext4 directory. systemd cannot mount shared memory over it.
"$b" mkdir -p /etc/blocked /dev/shm
"$b" chmod 000 /etc/blocked
"$b" mount --bind /etc/blocked /dev/shm
"$b" mount -o bind,remount,ro /dev/shm
"$b" mount -o bind,remount,ro /dev
echo "$step" >/run/test-step
echo 'WROS_SYSTEM_GUEST=1' >/run/fixture.env
export SYSTEMD_UNIT_PATH=/work/units SYSTEMD_GENERATOR_PATH= SYSTEMD_ENVIRONMENT_GENERATOR_PATH=
export SYSTEMD_LOG_TARGET=console SYSTEMD_LOG_LEVEL=info SYSTEMD_LOG_COLOR=0
export container=wros-guest
unset LD_LIBRARY_PATH
trap - EXIT
exec /usr/lib/systemd/systemd --system --unit=default.target --log-target=console --show-status=no
