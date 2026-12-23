#!/usr/bin/env bash
# Install the single-machine AcademicTranslate package into a user directory.
# No root, no systemd, no autostart.
set -euo pipefail

PACKAGE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
export APP_CONFIG_STRICT=1
PREFIX=${HOME}/academic-translate
PORT=9010
HOST=0.0.0.0
STRICT_LLM=0
SKIP_LLM=0
WRITE_FONTS=1

usage() {
    cat <<'EOF'
用法: bash install.sh [选项]

  --prefix DIR    安装目录（默认 ~/academic-translate）
  --port N        服务端口（默认 9010）
  --host ADDR     监听地址（默认 0.0.0.0）
  --strict-llm    模型服务不可达时安装失败（默认仅警告）
  --skip-llm      安装时跳过模型连通检查
  --no-fonts      不自动探测/写入字体配置（使用 YAML 现有值）
  -h, --help      显示本帮助

安装会创建: <prefix>/app（程序）、<prefix>/data（数据）、<prefix>/logs、<prefix>/run
升级会保留 data/logs，旧程序移到 <prefix>/app.old-<时间戳>。
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --prefix) PREFIX=${2:?}; shift 2 ;;
        --port) PORT=${2:?}; shift 2 ;;
        --host) HOST=${2:?}; shift 2 ;;
        --strict-llm) STRICT_LLM=1; shift ;;
        --skip-llm) SKIP_LLM=1; shift ;;
        --no-fonts) WRITE_FONTS=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
    esac
done

log() { printf '[安装] %s\n' "$*"; }
die() { printf '[安装] 失败: %s\n' "$*" >&2; exit 1; }

[[ -d "$PACKAGE_DIR/backend" && -d "$PACKAGE_DIR/runtime/python" && -d "$PACKAGE_DIR/wheels" ]] ||
    die "安装包不完整（需要 backend/、runtime/python/、wheels/）"
[[ -d "$PACKAGE_DIR/frontend/dist" ]] || die "安装包缺少 frontend/dist（页面无法提供）"
command -v tar >/dev/null || die "系统缺少 tar"

APP_DIR="$PREFIX/app"
DATA_DIR="$PREFIX/data"
LOG_DIR="$PREFIX/logs"
RUN_DIR="$PREFIX/run"
VENV_PY="$APP_DIR/venv/bin/python"

log "安装目录 $PREFIX"
mkdir -p "$PREFIX" "$DATA_DIR" "$LOG_DIR" "$RUN_DIR"

# Stop an existing installation before replacing its program directory.
if [[ -x "$APP_DIR/scripts/stop.sh" ]]; then
    bash "$APP_DIR/scripts/stop.sh" || log "旧服务停止未成功，继续安装"
fi

if [[ -d "$APP_DIR" ]]; then
    BACKUP="$PREFIX/app.old-$(date +%Y%m%d%H%M%S)"
    log "保留旧程序到 $BACKUP"
    mv "$APP_DIR" "$BACKUP"
    # Keep only the newest rollback copy; each one is a full runtime + wheelhouse.
    for old in "$PREFIX"/app.old-*; do
        [[ "$old" == "$BACKUP" ]] && continue
        rm -rf "$old" 2>/dev/null || true
    done
fi
mkdir -p "$APP_DIR"

log "复制程序文件"
cp -a "$PACKAGE_DIR/backend" "$APP_DIR/backend"
mkdir -p "$APP_DIR/frontend"
cp -a "$PACKAGE_DIR/frontend/dist" "$APP_DIR/frontend/dist"
cp -a "$PACKAGE_DIR/runtime" "$APP_DIR/runtime"
cp -a "$PACKAGE_DIR/wheels" "$APP_DIR/wheels"
cp -a "$PACKAGE_DIR/scripts" "$APP_DIR/scripts"

log "创建 Python 虚拟环境（使用包内运行时）"
"$APP_DIR/runtime/python/bin/python3" -m venv "$APP_DIR/venv" || die "创建虚拟环境失败"

log "离线安装依赖（wheelhouse）"
"$VENV_PY" -m pip install --no-cache-dir --disable-pip-version-check --no-index \
    --find-links "$APP_DIR/wheels" -r "$APP_DIR/backend/requirements.txt" ||
    die "依赖安装失败，请检查 wheels/ 是否完整"

log "写入数据目录、端口与字体配置"
PREFLIGHT_ARGS=(--configure --prefix "$PREFIX" --port "$PORT" --host "$HOST")
[[ "$WRITE_FONTS" == 1 ]] && PREFLIGHT_ARGS+=(--write-fonts)
[[ "$SKIP_LLM" == 1 ]] && PREFLIGHT_ARGS+=(--skip-llm)
[[ "$STRICT_LLM" == 1 ]] && PREFLIGHT_ARGS+=(--strict-llm)

cd "$APP_DIR/backend"
chmod 600 "$APP_DIR/backend/application-local.yml" 2>/dev/null || true
set +e
APP_PROFILE=local "$VENV_PY" -m app.preflight "${PREFLIGHT_ARGS[@]}"
CHECK_CODE=$?
set -e
chmod 600 "$APP_DIR/backend/application-local.yml" 2>/dev/null || true

if [[ $CHECK_CODE -ne 0 ]]; then
    case $CHECK_CODE in
        3) die "未找到可用的中文字体，安装中止。请安装中文字体（如 google-noto-sans-cjk-fonts）后重试。" ;;
        5) die "字体与模型服务都不可用，安装中止。请先解决字体，并确认 llm.base_url 可访问。" ;;
        4) die "模型服务不可达（--strict-llm），安装中止。请确认 llm.base_url 与网络。" ;;
        6) die "端口不可用，安装中止。请用 --port 指定其他端口。" ;;
        7) die "数据目录不可写，安装中止。请检查 $DATA_DIR 权限。" ;;
        *) die "安装检查失败（退出码 $CHECK_CODE）。" ;;
    esac
fi

cat <<EOF

[安装] 完成
  程序目录: $APP_DIR
  数据目录: $DATA_DIR（升级保留，备份此目录即可）
  日志目录: $LOG_DIR
  监听地址: $HOST:$PORT
  启动:  bash $APP_DIR/scripts/start.sh
  状态:  bash $APP_DIR/scripts/status.sh
  停止:  bash $APP_DIR/scripts/stop.sh
  卸载:  bash $APP_DIR/scripts/uninstall.sh --purge   # 保留数据时去掉 --purge
  页面:  http://<本机地址>:$PORT/
说明: 不需要开机自启；模型连接在 $APP_DIR/backend/application-local.yml 的 llm 段维护。
EOF
