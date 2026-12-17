#!/usr/bin/env bash
set -euo pipefail
umask 027
home=$(cd "$(dirname "$0")" && pwd -P)
case "$home" in
    /software_team/app/academic-translate) port=9011 ;;
    /home/webmaster/app/academic-translate) port=9012 ;;
    *) echo "未知应用目录 $home" >&2; exit 1 ;;
esac
if [[ ${1:-} == --locked ]]; then
    shift
    flock -n 9 || exit 1
else
    exec 9>>"$home/deploy.lock"
    flock -n 9 || { echo '发布或服务操作正在进行'; exit 1; }
fi
shared="$home/shared"
pidfile="$shared/backend.pid"
python="$shared/.venv/bin/python"
args=("$python" -m uvicorn app.web:app --host 127.0.0.1 --port "$port" --workers 1 --no-access-log --env-file "$shared/backend.env")
running() {
    [[ -f "$pidfile" ]] || return 1
    read -r pid born < "$pidfile" || return 1
    [[ "$pid" =~ ^[1-9][0-9]+$ && -O /proc/$pid && -r /proc/$pid/stat ]] || return 1
    [[ "$(awk '{print $22}' "/proc/$pid/stat")" == "$born" ]] || return 1
    printf '%s\0' "${args[@]}" | cmp -s - "/proc/$pid/cmdline"
}
stop() {
    if ! running; then echo '服务未运行或 PID 不匹配，未发送信号'; return 0; fi
    kill -TERM "$pid"
    for ((i=0; i<300; i++)); do
        if ! running; then unlink "$pidfile"; return 0; fi
        sleep 1
    done
    echo '等待服务退出超时，拒绝强制终止' >&2
    return 1
}
start() {
    if running; then echo "已运行 PID=$pid"; return 0; fi
    local release
    release=$(readlink -e "$home/current")
    [[ "${release%/*}" == "$home/releases" && -f "$release/backend/app/web.py" && -r "$shared/backend.env" && -x "$python" ]]
    cd "$release/backend"
    "$python" -c 'import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("127.0.0.1", int(sys.argv[1])))' "$port"
    export DATA_DIR="$shared/data" FRONTEND_DIST="$release/frontend/dist"
    export BACKEND_LOG="$shared/logs/backend.log" PYTHONUNBUFFERED=1
    nohup setsid "${args[@]}" </dev/null >>"$shared/logs/uvicorn.log" 2>&1 9>&- &
    pid=$!
    born=$(awk '{print $22}' "/proc/$pid/stat")
    printf '%s %s\n' "$pid" "$born" > "$pidfile.tmp"
    mv -f "$pidfile.tmp" "$pidfile"
    sleep 2
    running || { echo "进程启动后退出，请查看 $shared/logs/uvicorn.log" >&2; return 1; }
    echo "服务已启动 PID=$pid port=$port"
}
case "${1:-}" in
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    status) running || { echo '未运行'; exit 3; }; echo "PID=$pid port=$port" ;;
    *) echo 'Usage: service.sh start|stop|restart|status'; exit 2 ;;
esac
