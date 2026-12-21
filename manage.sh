#!/usr/bin/env bash
# Unified Linux entry: local start/status/stop, or production process control.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")" && pwd -P)
COMMAND=${1:-status}
TARGET=${2:-all}

usage() {
    cat <<'EOF'
AcademicTranslate 项目管理
Usage: manage.sh [setup|start|stop|status|restart] [all|backend|frontend]
       manage.sh --locked start|stop|restart|status
EOF
}

is_production_home() {
    [[ -d "$ROOT/shared" && ( -L "$ROOT/current" || -d "$ROOT/releases" ) ]]
}

production_control() {
    umask 027
    local home=$ROOT
    local port
    case "$home" in
        /software_team/app/academic-translate) port=9011 ;;
        /home/webmaster/app/academic-translate) port=9012 ;;
        *) echo "未知应用目录 $home" >&2; exit 1 ;;
    esac
    if [[ ${1:-} == --locked ]]; then
        shift
    else
        exec 9>>"$home/deploy.lock"
        flock -n 9 || { echo '发布或服务操作正在进行'; exit 1; }
    fi
    local shared="$home/shared"
    local pidfile="$shared/backend.pid"
    local python="$shared/.venv/bin/python"
    local args=("$python" -m uvicorn app.web:app --host 127.0.0.1 --port "$port" --workers 1 --no-access-log --env-file "$shared/backend.env")
    running() {
        [[ -f "$pidfile" ]] || return 1
        read -r pid born < "$pidfile" || return 1
        [[ "$pid" =~ ^[1-9][0-9]+$ && -O /proc/$pid && -r /proc/$pid/stat ]] || return 1
        [[ "$(awk '{print $22}' "/proc/$pid/stat")" == "$born" ]] || return 1
        printf '%s\0' "${args[@]}" | cmp -s - "/proc/$pid/cmdline"
    }
    stop() {
        local pid born
        if ! running; then echo '服务未运行或 PID 不匹配，未发送信号'; return 0; fi
        read -r pid born < "$pidfile"
        kill -TERM "$pid"
        for ((i=0; i<300; i++)); do
            if ! running; then unlink "$pidfile"; return 0; fi
            sleep 1
        done
        echo '等待服务退出超时，拒绝强制终止' >&2
        return 1
    }
    start() {
        local pid born release
        if running; then echo "已运行 PID=$pid"; return 0; fi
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
        *) usage; exit 2 ;;
    esac
}

runtime_dir="$ROOT/.runtime"
backend_dir="$ROOT/backend"
frontend_dir="$ROOT/frontend"
backend_port=9010
frontend_port=5173
backend_host=127.0.0.1
listen_address=0.0.0.0

ensure_runtime() { mkdir -p "$runtime_dir"; }
pid_file() { printf '%s/%s.pid' "$runtime_dir" "$1"; }
log_file() { printf '%s/%s.log' "$runtime_dir" "$1"; }

read_pid() {
    local file
    file=$(pid_file "$1")
    [[ -f "$file" ]] || return 0
    tr -d '[:space:]' < "$file"
}

write_pid() { ensure_runtime; printf '%s\n' "$2" > "$(pid_file "$1")"; }
clear_pid() { rm -f "$(pid_file "$1")"; }

pid_alive() {
    local pid=$1
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

port_pids() {
    local port=$1
    if command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | awk -v p=":$port" '$4 ~ p {print}' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u
    elif command -v lsof >/dev/null 2>&1; then
        lsof -t -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | sort -u
    fi
}

http_ok() {
    local url=$1
    if command -v curl >/dev/null 2>&1; then
        curl -fsS -m 2 "$url" >/dev/null 2>&1
    else
        python3 - "$url" <<'PY'
import sys, urllib.request
try:
    urllib.request.urlopen(sys.argv[1], timeout=2)
except Exception:
    raise SystemExit(1)
PY
    fi
}

backend_python() {
    if [[ -x "$backend_dir/.venv/bin/python" ]]; then
        printf '%s\n' "$backend_dir/.venv/bin/python"
    elif [[ -x "$ROOT/.venv/bin/python" ]]; then
        printf '%s\n' "$ROOT/.venv/bin/python"
    fi
}

service_state() {
    local name=$1 port=$2 health=$3
    local pid port_pid health_ok=0 port_open=0
    pid=$(read_pid "$name" || true)
    port_pid=$(port_pids "$port" | head -n 1 || true)
    [[ -n "$port_pid" ]] && port_open=1
    if [[ "$port_open" -eq 1 ]] && http_ok "$health"; then
        health_ok=1
    fi
    if [[ "$health_ok" -eq 1 ]]; then
        printf 'running'
    elif [[ "$port_open" -eq 1 ]] || pid_alive "${pid:-0}"; then
        printf 'starting_or_unhealthy'
    else
        printf 'stopped'
    fi
}

stop_tree() {
    local pid=$1
    pid_alive "$pid" || return 0
    kill -TERM "$pid" 2>/dev/null || true
    sleep 1
    pid_alive "$pid" && kill -KILL "$pid" 2>/dev/null || true
}

stop_local() {
    local name=$1 port=$2 pid p
    pid=$(read_pid "$name" || true)
    if [[ -n "${pid:-}" ]]; then
        echo "[stop] 停止 $name (pid=$pid)"
        stop_tree "$pid"
    fi
    for p in $(port_pids "$port"); do
        echo "[stop] 释放端口 $port (pid=$p)"
        stop_tree "$p"
    done
    clear_pid "$name"
}

start_backend() {
    local python log state
    ensure_runtime
    if [[ ! -f "$backend_dir/.env" && -f "$backend_dir/.env.example" ]]; then
        cp "$backend_dir/.env.example" "$backend_dir/.env"
        echo "[setup] 已从 .env.example 复制 backend/.env"
    fi
    state=$(service_state backend "$backend_port" "http://$backend_host:$backend_port/api/health")
    if [[ "$state" == running ]]; then
        echo "[start] 后端已在运行 (port=$backend_port)"
        return
    fi
    if [[ -n "$(port_pids "$backend_port")" ]]; then
        echo "端口 $backend_port 已被占用，请先执行 stop" >&2
        exit 1
    fi
    python=$(backend_python || true)
    [[ -n "$python" ]] || { echo "未找到 Python 虚拟环境。请先运行: ./manage.sh setup" >&2; exit 1; }
    log=$(log_file backend)
    echo "[start] 启动后端 -> http://$backend_host:$backend_port"
    (
        cd "$backend_dir"
        nohup "$python" -m uvicorn app.main:app --host "$listen_address" --port "$backend_port" --reload >"$log" 2>&1 &
        echo $! > "$(pid_file backend)"
    )
    echo "[start] 后端 pid=$(read_pid backend)，日志: $log"
}

start_frontend() {
    local log state
    ensure_runtime
    state=$(service_state frontend "$frontend_port" "http://$backend_host:$frontend_port/")
    if [[ "$state" == running ]]; then
        echo "[start] 前端已在运行 (port=$frontend_port)"
        return
    fi
    if [[ -n "$(port_pids "$frontend_port")" ]]; then
        echo "端口 $frontend_port 已被占用，请先执行 stop" >&2
        exit 1
    fi
    command -v npm >/dev/null 2>&1 || { echo "未找到 npm，请先安装 Node.js" >&2; exit 1; }
    [[ -d "$frontend_dir/node_modules" ]] || { echo "未找到 frontend/node_modules。请先运行: ./manage.sh setup" >&2; exit 1; }
    log=$(log_file frontend)
    echo "[start] 启动前端 -> http://$backend_host:$frontend_port"
    (
        cd "$frontend_dir"
        nohup npm run dev -- --host "$listen_address" --port "$frontend_port" --strictPort >"$log" 2>&1 &
        echo $! > "$(pid_file frontend)"
    )
    echo "[start] 前端 pid=$(read_pid frontend)，日志: $log"
}

wait_ready() {
    local name=$1 port=$2 health=$3 timeout=${4:-45} i
    for ((i=0; i<timeout; i++)); do
        if [[ "$(service_state "$name" "$port" "$health")" == running ]]; then
            echo "[ready] $name 已就绪"
            return 0
        fi
        sleep 1
    done
    echo "[warn] $name 在 ${timeout}s 内未就绪，请查看日志: $(log_file "$name")"
    return 0
}

show_status() {
    local name port health state pid
    echo
    echo "AcademicTranslate 本地环境状态"
    echo "========================================================"
    for name in backend frontend; do
        if [[ "$name" == backend ]]; then
            port=$backend_port
            health="http://$backend_host:$backend_port/api/health"
        else
            port=$frontend_port
            health="http://$backend_host:$frontend_port/"
        fi
        state=$(service_state "$name" "$port" "$health")
        pid=$(read_pid "$name" || true)
        printf '%-9s %-22s pid=%-8s port=%-5s health=%s\n' "$name" "$state" "${pid:--}" "$port" "$([[ "$state" == running ]] && echo OK || echo NO)"
        echo "          log: $(log_file "$name")"
    done
    echo "========================================================"
    echo "后端健康: http://$backend_host:$backend_port/api/health"
    echo "前端页面: http://$backend_host:$frontend_port/"
    echo
}

setup_local() {
    local python
    python=$(command -v python3.13 || command -v python3 || true)
    [[ -n "$python" ]] || { echo "未找到 python3.13/python3" >&2; exit 1; }
    if [[ ! -x "$backend_dir/.venv/bin/python" ]]; then
        echo "[setup] 创建 backend/.venv ..."
        "$python" -m venv "$backend_dir/.venv"
    fi
    "$backend_dir/.venv/bin/python" -m pip install -U pip
    "$backend_dir/.venv/bin/python" -m pip install -r "$backend_dir/requirements.txt"
    if [[ ! -f "$backend_dir/.env" && -f "$backend_dir/.env.example" ]]; then
        cp "$backend_dir/.env.example" "$backend_dir/.env"
    fi
    command -v npm >/dev/null 2>&1 || { echo "未找到 npm，请先安装 Node.js" >&2; exit 1; }
    (cd "$frontend_dir" && npm install)
}

local_control() {
    case "$COMMAND" in
        setup) setup_local ;;
        start)
            if [[ "$TARGET" == all || "$TARGET" == backend ]]; then
                start_backend
                wait_ready backend "$backend_port" "http://$backend_host:$backend_port/api/health"
            fi
            if [[ "$TARGET" == all || "$TARGET" == frontend ]]; then
                start_frontend
                wait_ready frontend "$frontend_port" "http://$backend_host:$frontend_port/"
            fi
            show_status
            ;;
        stop)
            if [[ "$TARGET" == all || "$TARGET" == frontend ]]; then
                stop_local frontend "$frontend_port"
            fi
            if [[ "$TARGET" == all || "$TARGET" == backend ]]; then
                stop_local backend "$backend_port"
            fi
            sleep 1
            show_status
            ;;
        status) show_status ;;
        restart)
            "$ROOT/manage.sh" stop "$TARGET"
            "$ROOT/manage.sh" start "$TARGET"
            ;;
        *) usage; exit 2 ;;
    esac
}

if [[ "$COMMAND" == "-h" || "$COMMAND" == "--help" ]]; then
    usage
    exit 0
fi

if is_production_home; then
    if [[ "$COMMAND" == --locked ]]; then
        production_control "$@"
    else
        production_control "$COMMAND"
    fi
else
    local_control
fi
