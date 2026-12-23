#!/usr/bin/env bash
# Report pid, port and health of the single-machine service.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

port=$(config_port 2>/dev/null || echo '?')
if ! pid_alive; then
    echo "状态=已停止 prefix=$PREFIX port=$port"
    exit 3
fi
if health_ok "$port"; then
    echo "状态=运行中 pid=$(cat "$PID_FILE") 监听=$(config_host):$port 页面=http://$(health_target):$port/"
    exit 0
fi
echo "状态=进程存在但健康检查失败 pid=$(cat "$PID_FILE") port=$port 日志=$PROCESS_LOG"
exit 4
