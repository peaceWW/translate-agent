#!/usr/bin/env bash
# Stop the single-machine service started by start.sh.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

if ! pid_alive; then
    echo "服务未运行"
    rm -f "$PID_FILE"
    exit 0
fi

pid=$(cat "$PID_FILE")
kill -TERM "$pid" 2>/dev/null || true
for _ in $(seq 1 60); do
    if ! kill -0 "$pid" 2>/dev/null; then
        rm -f "$PID_FILE"
        echo "服务已停止"
        exit 0
    fi
    sleep 1
done

echo "等待进程 $pid 退出超时，可手动检查后执行 kill -9 $pid" >&2
exit 1
