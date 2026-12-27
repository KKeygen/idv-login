#!/bin/bash
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
umask 022
APP_ROOT='/Library/Application Support/IDV-LOGIN/app'
if [ "$(cd -- "$(dirname -- "$0")" && pwd -P)" != "$APP_ROOT" ]; then
    echo "请先使用 run-mac-staging.sh 安装，再通过桌面快捷方式启动。" >&2
    exit 1
fi
PYTHON="$APP_ROOT/runtime/Python3.framework/Versions/Current/bin/python3"
if [ ! -x "$PYTHON" ]; then
    echo "Python 运行时缺失，请重新安装工具。" >&2
    exit 1
fi
if [ "${1:-}" = "--create-shortcut" ]; then
    exec "$PYTHON" -I -B "$APP_ROOT/bootstrap.py" "$@"
fi
cd "$APP_ROOT"
if [ "$#" -eq 0 ]; then
    set -- --open-ui
fi
if [ "$(id -u)" -eq 0 ]; then
    exec "$PYTHON" -I -B "$APP_ROOT/bootstrap.py" "$@"
fi
exec /usr/bin/sudo -- "$APP_ROOT/launch.command" "$@"
