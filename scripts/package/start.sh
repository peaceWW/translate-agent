#!/usr/bin/env bash
# Start the single-machine service (no systemd / no autostart).
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

require_runtime
ensure_layout

if running; then
    port=$(config_port)
    if health_ok "$port"; then
        echo "服务已在运行，pid=$(cat "$PID_FILE") 监听=$(config_host):$port"
        exit 0
    fi
    echo "检测到旧进程但健康检查未通过，请先执行 stop.sh" >&2
    exit 1
fi
rm -f "$PID_FILE"

port=$(config_port) || { echo "读取端口失败，请检查 application-local.yml" >&2; exit 1; }
command -v curl >/dev/null || { echo "缺少 curl，无法做健康检查" >&2; exit 1; }
( cd "$APP_DIR/backend" && APP_PROFILE=local "$VENV_PY" -m app.serve local check --bind ) || {
    echo "端口 $port 不可用（可能被占用），请修改配置后重试" >&2; exit 1; }

# exec keeps $! equal to the server pid (a plain subshell would record the wrapper).
(
    cd "$APP_DIR/backend"
    exec env APP_PROFILE=local nohup "$VENV_PY" -u -m app.serve local start
) </dev/null >>"$PROCESS_LOG" 2>&1 &
pid=$!
printf '%s\n' "$pid" > "$PID_FILE.tmp"
mv -f "$PID_FILE.tmp" "$PID_FILE"

for _ in $(seq 1 60); do
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "服务启动失败，最近日志：" >&2
        tail -n 20 "$PROCESS_LOG" >&2 || true
        rm -f "$PID_FILE"
        exit 1
    fi
    if health_ok "$port"; then
        echo "服务已启动 pid=$pid 监听=$(config_host):$port"
        echo "本机访问：http://$(health_target):$port/"
        echo "局域网访问：http://<本机IP>:$port/（监听 0.0.0.0 时任意地址可访问）"
        echo "日志：$PROCESS_LOG  应用日志：$LOG_DIR/"
        exit 0
    fi
    sleep 1
done

echo "健康检查超时（60 秒），查看 $PROCESS_LOG" >&2
exit 1
