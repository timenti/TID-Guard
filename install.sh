#!/bin/sh
# Local installation. The explicit --suite mode also installs system services.
set -eu
cd "$(dirname "$0")"
if test "${1:-}" = --suite; then
    test -f tools/suite.py || { echo "Use the full source release for --suite."; exit 1; }
    shift
    exec python3 -EBs tools/suite.py "$@"
fi
test "$(id -u)" = 0 || { echo "Run the installer as the device administrator."; exit 1; }
for name in python3 useradd runuser install getent; do
    command -v "$name" >/dev/null || { echo "Missing: $name"; exit 1; }
done
python3 -I -c 'import ssl,sys,platform; sys.exit(0 if sys.version_info >= (3,10) and platform.machine() in ("aarch64","x86_64") else "Linux ARM64 or x86_64 with Python 3.10+ required")'
test -r /etc/kvm/server.crt || { echo "No NanoKVM public certificate. See docs/SETUP.md."; exit 1; }
python3 -I -c 'import ssl,pathlib; ssl.PEM_cert_to_DER_cert(pathlib.Path("/etc/kvm/server.crt").read_text())'
app=/opt/tid-guard
home=/var/lib/tid-guard
if test -e "$app" || test -e "$home" || getent passwd tid-guard >/dev/null || getent group tid-guard >/dev/null; then
    echo "Existing installation or account. Nothing overwritten."
    exit 1
fi
echo "Install TID Guard into $app with a dedicated non-login account?"
printf 'Type TID to continue: '
read -r answer
test "$answer" = TID || exit 1
umask 022
mkdir "$app"
trap 'echo "Installation interrupted. See docs/SETUP.md."' EXIT
for module in start atx approve_iso mcp_extra monitor_view tid_host_media windows_read pc_access_v5 pc_screen_v5 pc_console_v5 pc_panel_v5 pc_unlock_v5 pc_binding_v5 nanokvm_control nanokvm_hid nanokvm_hid_reset nanokvm_media nanokvm_observer nanokvm_observer_capture nanokvm_transfer nanokvm_pc_hid_backend nanokvm_windows_jobs nanokvm_pc_access rotate-transfers-v1; do
    install -m 0644 "server/$module.py" "$app/$module.py"
done
install -d -m 0755 "$app/windows-jobs"
for asset in archive monitors recovery runner; do
    install -m 0644 "server/windows-jobs/$asset.ps1" "$app/windows-jobs/$asset.ps1"
done
install -m 0755 tid "$app/tid"
useradd --system --user-group --home-dir "$home" --no-create-home --shell /usr/sbin/nologin tid-guard
install -d -m 0700 -o tid-guard -g tid-guard "$home"
python3 -I -c 'import ssl,pathlib; der=ssl.PEM_cert_to_DER_cert(pathlib.Path("/etc/kvm/server.crt").read_text()); pathlib.Path("/opt/tid-guard/device.crt").write_text(ssl.DER_cert_to_PEM_cert(der))'
trap - EXIT
exec "$app/tid" "$@"
