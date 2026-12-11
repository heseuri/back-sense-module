#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID == 0 ]]; then
    echo "Run this script as the Pi user. The script calls sudo when needed." >&2
    exit 1
fi

project_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
python_path=
verify_only=false
if [[ ${1:-} == --verify-only ]]; then
    verify_only=true
    shift
fi
if [[ $# -gt 0 && $1 == --python ]]; then
    if [[ $# -lt 2 ]]; then
        echo "Usage: bash install_autostart.sh [--python PATH] [-- MONITOR_ARGS]" >&2
        exit 1
    fi
    python_path=$2
    shift 2
fi
if [[ $# -gt 0 && $1 == -- ]]; then
    shift
fi
if [[ -z $python_path ]]; then
    if [[ -v VIRTUAL_ENV && -x "$VIRTUAL_ENV/bin/python" ]]; then
        python_path="$VIRTUAL_ENV/bin/python"
    elif [[ -x "$project_dir/.venv/bin/python" ]]; then
        python_path="$project_dir/.venv/bin/python"
    else
        echo "Activate the existing YOLO virtual environment or pass --python /path/to/.venv/bin/python." >&2
        exit 1
    fi
fi
if [[ $python_path != /* ]]; then
    python_path="$PWD/$python_path"
fi
if [[ ! -x $python_path ]]; then
    printf 'Python executable not found: %s\n' "$python_path" >&2
    exit 1
fi
if ! "$verify_only" && ! command -v bluetoothctl >/dev/null; then
    echo "Install the bluez package before running this script." >&2
    exit 1
fi
for argument in "$@"; do
    if [[ $argument == --preview ]]; then
        echo "The boot service runs without a desktop. Omit --preview." >&2
        exit 1
    fi
done
(cd -- "$project_dir" && "$python_path" rear_monitor_ble.py --help >/dev/null)

systemd_literal() {
    if [[ $1 == *$'\n'* || $1 == *$'\r'* ]]; then
        echo "Service paths and arguments cannot contain line breaks." >&2
        return 1
    fi
    printf '%s' "$1" | sed 's/%/%%/g'
}

systemd_quote() {
    local literal
    literal=$(systemd_literal "$1") || return 1
    printf '"%s"' "$(printf '%s' "$literal" | sed 's/[\\"]/\\&/g')"
}

temp_dir=$(mktemp -d)
trap 'rm -f -- "$temp_dir/rear-detection.service"; rmdir -- "$temp_dir"' EXIT
service_file="$temp_dir/rear-detection.service"
user_name=$(id -un)
{
    cat <<'UNIT'
[Unit]
Description=Rear detection cameras, radar and wrist alerts
Wants=rear-detection-bluetooth.service
After=network.target rear-detection-bluetooth.service
StartLimitIntervalSec=0

[Service]
Type=simple
RuntimeDirectory=rear-detection
RuntimeDirectoryMode=0700
Environment=REAR_DASHBOARD_DIR=/run/rear-detection
UNIT
    printf 'User=%s\n' "$user_name"
    printf 'WorkingDirectory='
    systemd_literal "$project_dir"
    printf '\nExecStart=:'
    systemd_quote "$python_path"
    printf ' -u '
    systemd_quote "$project_dir/rear_monitor_ble.py"
    for argument in "$@"; do
        printf ' '
        systemd_quote "$argument"
    done
    cat <<'UNIT'

Restart=on-failure
RestartSec=4
KillMode=mixed
KillSignal=SIGINT
TimeoutStopSec=12

[Install]
WantedBy=multi-user.target
UNIT
} > "$service_file"

bluetooth_unit="$project_dir/rear-detection-bluetooth.service"
systemd-analyze verify "$service_file" "$bluetooth_unit"
if "$verify_only"; then
    exit 0
fi
for unit in rear-detection.service rear-detection-bluetooth.service; do
    installed="/etc/systemd/system/$unit"
    if sudo test -f "$installed" && ! sudo test -e "$installed.pre-final"; then
        sudo cp -p -- "$installed" "$installed.pre-final"
    fi
done
sudo install -m 0644 -- "$bluetooth_unit" /etc/systemd/system/rear-detection-bluetooth.service
sudo install -m 0644 -- "$service_file" /etc/systemd/system/rear-detection.service
sudo systemctl daemon-reload
sudo systemctl enable --now bluetooth.service
sudo systemctl enable rear-detection.service
sudo systemctl restart rear-detection.service
printf '\nAuto-start installed for %s.\n' "$user_name"
sudo systemctl --no-pager status rear-detection.service
