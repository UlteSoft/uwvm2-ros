# Source after mounting the reviewed read-only suite and before the guest test.
"$b" mkdir -p /etc/wros /run/systemd/system /run/u /root /usr/lib/systemd /usr/bin /opt/wros/sdk /var/lib/wros/scratch
"$b" chmod 700 /run/u /var/lib/wros/scratch
if [ "$step" = 6 ]; then
    while read -r name; do
        if [ ! -e "/$name" ]; then
            "$b" mkdir -p "$("$b" dirname "/$name")"
            "$b" ln -s "/work/manager/$name" "/$name"
        fi
    done </work/manager.list
    "$b" ln -s /work/platform /opt/wros/sdk/platform
    "$b" ln -s /work/usr/bin/python3.?? /usr/bin/python3
    "$b" cp /work/rotation.json /etc/wros/observer.json
    echo "WROS_OBSERVER_PIN=$("$b" cat /work/rotation.pin)" >/etc/wros/observer.pin
    "$b" chmod 600 /etc/wros/observer.json /etc/wros/observer.pin
fi
"$b" cat /proc/mounts
test ! -e /tmp && test ! -e /dev/shm
