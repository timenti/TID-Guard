#!/bin/sh
# Install only the media watcher. Never reset USB, bind a gadget or load media here.
set -eu
[ "$(id -u)" = 0 ] || { echo "Run on the KVM as root"; exit 1; }
base=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
source_file="$base/server/tid_host_media.py"
unit=tid-host-media.service
dest=/usr/local/libexec/tid-host-media.py
service=/etc/systemd/system/$unit
image=${2:-/data/TID-Host.img}
expected=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
boot=$(cat /proc/sys/kernel/random/boot_id)
media=/var/lib/tid-host-media
test -f "$source_file" && test -f "$image" && test ! -h "$image" || exit 1
if [ -e "$dest" ] || [ -e "$service" ] || [ -e "$media" ] || systemctl is-active --quiet "$unit"; then
    echo "Existing watcher found. Stop here and keep it unchanged."
    exit 1
fi
umask 077
backup=$(mktemp -d /root/tid-host-media.XXXXXX)
cat > "$backup/rollback.sh" <<'ROLLBACK'
#!/bin/sh
set -eu
systemctl disable --now tid-host-media.service || :
rm -f /etc/systemd/system/tid-host-media.service /usr/local/libexec/tid-host-media.py
rm -f /var/lib/tid-host-media/TID-Host.img
rmdir /var/lib/tid-host-media || :
systemctl daemon-reload
ROLLBACK
chmod 700 "$backup/rollback.sh"
printf 'Rollback: %s/rollback.sh\n' "$backup"
mkdir -m 0700 "$media"
trap 'sh "$backup/rollback.sh"' EXIT
install -m 0400 "$image" "$media/TID-Host.img"
/usr/bin/python3 -I -B "$source_file" "$expected" --check
install -D -m 0644 "$source_file" "$dest"
cat > "$backup/$unit" <<UNIT
[Unit]
Description=TID Host read-only setup disk on USB reconnect
After=local-fs.target
[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -B -u $dest $expected --watch $boot
RuntimeDirectory=tid-host-media
RuntimeDirectoryMode=0700
RuntimeDirectoryPreserve=yes
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateDevices=yes
BindReadOnlyPaths=-/dev/shm/tmp
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=yes
CapabilityBoundingSet=
UMask=0077
[Install]
WantedBy=multi-user.target
UNIT
install -m 0644 "$backup/$unit" "$service"
systemctl daemon-reload
systemctl enable --now "$unit"
sleep 2
systemctl is-active --quiet "$unit"
test "$(cat /run/tid-host-media/boot)" = "$boot"
trap - EXIT
echo "Ready for physical reconnect."
