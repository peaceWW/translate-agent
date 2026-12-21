#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
locked=false
if [[ ${1:-} == --locked ]]; then
    locked=true
    shift
fi
COMMAND=${1:-status}
TARGET=${2:-all}

usage() {
    cat <<'EOF'
开发: bash manage.sh [setup|start|stop|restart|status] [all|backend|frontend]
部署: bash manage.sh {start|stop|restart|status} {uat|prd}
EOF
}

case "$COMMAND" in
    --help|-h) usage; exit 0 ;;
    setup|start|stop|restart|status) ;;
    *) usage >&2; exit 2 ;;
esac
case "$TARGET" in
    uat|prd) ;;
    all|backend|frontend) source "$ROOT/scripts/manage-local.sh"; exit ;;
    *) usage >&2; exit 2 ;;
esac
[[ "$COMMAND" != setup ]] || { usage >&2; exit 2; }

umask 027
if ! "$locked"; then
    exec 9>>"$ROOT/deploy.lock"
fi
flock -n 9 || { echo '发布或服务操作正在进行' >&2; exit 1; }

backend="$ROOT/backend"
python="$backend/.venv/bin/python"
pidfile="$ROOT/.runtime/backend.pid"
process_log="$ROOT/logs/uvicorn.log"

process_stamp() {
    local stat
    local -a fields
    [[ -O /proc/$1 ]] && IFS= read -r stat < "/proc/$1/stat" || return 1
    read -ra fields <<< "${stat##*) }"
    [[ ${fields[0]:-Z} != Z && -n ${fields[19]:-} ]] || return 1
    printf '%s\n' "${fields[19]}"
}

running() {
    local started_profile
    [[ -f "$pidfile" ]] && read -r pid timestamp started_profile < "$pidfile" || return 1
    [[ "$started_profile" == "$TARGET" ]] || return 1
    [[ "$pid" =~ ^[1-9][0-9]*$ && -n "$timestamp" ]] || return 1
    [[ "$(process_stamp "$pid")" == "$timestamp" ]] || return 1
    [[ "$(readlink -f "/proc/$pid/cwd")" == "$backend" ]] || return 1
    grep -zFxq app.serve "/proc/$pid/cmdline"
}

configured_port() {
    (cd "$backend" && "$python" -m app.serve "$TARGET" port)
}

health_ok() {
    local url="http://127.0.0.1:$1"
    curl --noproxy '*' -fsS --max-time 3 "$url/api/health" >/dev/null 2>&1 &&
        curl --noproxy '*' -fsS --max-time 3 "$url/" >/dev/null 2>&1
}

stop() {
    local pid timestamp
    if ! running; then
        echo '服务未运行'
        return
    fi
    kill -TERM "$pid" || return 1
    for ((i=0; i<300; i++)); do
        if ! running; then
            rm -f -- "$pidfile"
            echo '服务已停止'
            return
        fi
        sleep 1
    done
    echo '等待服务退出超时' >&2
    return 1
}

status() {
    local pid timestamp port
    if ! running; then
        echo "profile=$TARGET stopped log=$process_log"
        return 3
    fi
    port=$(configured_port) || return 4
    if ! health_ok "$port"; then
        echo "profile=$TARGET pid=$pid port=$port health=FAIL log=$process_log" >&2
        return 4
    fi
    echo "profile=$TARGET pid=$pid port=$port health=OK log=$process_log"
}

start() {
    local pid timestamp port
    if running; then
        status
        return
    fi
    command -v curl >/dev/null || { echo '缺少 curl' >&2; return 1; }
    [[ -x "$python" ]] || { echo "未找到 $python" >&2; return 1; }
    port=$(configured_port) || return 1
    (cd "$backend" && "$python" -m app.serve "$TARGET" check --bind) || return 1
    mkdir -p "$ROOT/.runtime" "$ROOT/logs"
    (
        cd "$backend"
        exec nohup "$python" -u -m app.serve "$TARGET" start
    ) </dev/null >>"$process_log" 2>&1 9>&- &
    pid=$!
    timestamp=$(process_stamp "$pid") || return 1
    printf '%s %s %s\n' "$pid" "$timestamp" "$TARGET" > "$pidfile.tmp"
    mv -f -- "$pidfile.tmp" "$pidfile"
    for ((i=0; i<45; i++)); do
        [[ "$(process_stamp "$pid")" == "$timestamp" ]] || break
        if running && health_ok "$port"; then
            return
        fi
        sleep 1
    done
    echo "启动失败或健康检查超时，查看 $process_log" >&2
    return 1
}

case "$COMMAND" in
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    status) status ;;
esac
