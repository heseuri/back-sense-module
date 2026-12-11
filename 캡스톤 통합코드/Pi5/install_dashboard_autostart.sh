#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
python_path=${1:-"${VIRTUAL_ENV:-"$project_dir/.venv"}/bin/python"}
if [[ $python_path != /* ]]; then
    python_path="$PWD/$python_path"
fi
"$python_path" "$project_dir/rear_dashboard.py" --help >/dev/null
config_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/autostart
mkdir -p -- "$config_dir"

# Exec follows the desktop-entry format, in which percent codes and backslashes are special.
desktop_quote() {
    case $1 in
        *$'\n'*|*$'\r'*) return 1 ;;
    esac
    local value=${1//%/%%}
    printf '"%s"' "$(printf '%s' "$value" | sed 's/[\\`"$]/\\&/g; s/\\/\\\\/g')"
}

{
    printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Rear Detection Dashboard'
    printf 'Exec='
    desktop_quote "$python_path"
    printf ' '
    desktop_quote "$project_dir/rear_dashboard.py"
    printf '\nTerminal=false\n'
} > "$config_dir/rear-detection-dashboard.desktop"
printf 'Dashboard enabled at desktop login: %s\n' "$config_dir/rear-detection-dashboard.desktop"
