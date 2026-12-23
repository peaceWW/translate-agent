#!/usr/bin/env bash
# Shared paths and helpers for the packaged single-machine scripts.
# Installed layout:
#   <prefix>/app/{backend,frontend/dist,venv,runtime/python,wheels,scripts}
#   <prefix>/{data,logs,run}
#
# APP_CONFIG_STRICT keeps the packaged YAML authoritative: without it a login
# shell variable such as HOST (tcsh always exports one) would override it.
set -euo pipefail

export APP_CONFIG_STRICT=1

APP_DIR=${TA_APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)}
PREFIX=${TA_PREFIX:-$(cd "$APP_DIR/.." && pwd -P)}
DATA_DIR="$PREFIX/data"
LOG_DIR="$PREFIX/logs"
RUN_DIR="$PREFIX/run"
VENV_PY="$APP_DIR/venv/bin/python"
PID_FILE="$RUN_DIR/backend.pid"
PROCESS_LOG="$LOG_DIR/uvicorn.log"

ensure_layout() {
    mkdir -p "$DATA_DIR" "$LOG_DIR" "$RUN_DIR"
}

config_port() {
    ( cd "$APP_DIR/backend" && APP_PROFILE=local "$VENV_PY" -m app.serve local port )
}

config_host() {
    ( cd "$APP_DIR/backend" && APP_PROFILE=local "$VENV_PY" -c \
        'from app.system.config import get_settings; print(get_settings().host)' )
}

# Address to probe from this host: a wildcard bind still answers on loopback.
health_target() {
    local host
    host=$(config_host 2>/dev/null || echo 127.0.0.1)
    case "$host" in
        ''|0.0.0.0|::|[::]) host=127.0.0.1 ;;
    esac
    printf '%s\n' "$host"
}

pid_alive() {
    [[ -f "$PID_FILE" ]] || return 1
    local pid
    read -r pid < "$PID_FILE"
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

running() {
    pid_alive || return 1
    grep -q 'app.serve' "/proc/$(cat "$PID_FILE")/cmdline" 2>/dev/null
}

health_ok() {
    local host port=$1
    host=$(health_target)
    curl --noproxy "$host" -fsS --max-time 3 "http://$host:$port/api/health" >/dev/null 2>&1 &&
        curl --noproxy "$host" -fsS --max-time 3 "http://$host:$port/" >/dev/null 2>&1
}

require_runtime() {
    [[ -x "$VENV_PY" ]] || { echo "未找到运行环境：$VENV_PY（请重新安装）" >&2; exit 1; }
    [[ -f "$APP_DIR/backend/application-local.yml" ]] || {
        echo "未找到配置：$APP_DIR/backend/application-local.yml（请重新安装）" >&2; exit 1; }
}
