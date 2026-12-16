#!/usr/bin/env bash
set -Eeuo pipefail
umask 027
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
mkdir -p ci-output
exec > >(tee -a "ci-output/${1:-unknown}.log") 2>&1
trap 'printf "[ERROR] line=%s stage=%s exit=%s\n" "$LINENO" "${1:-unknown}" "$?" >&2' ERR
PYTHON_BIN=${PYTHON_BIN:-python3.13}
APP_PORT=${APP_PORT:-9011}
TARGET_HOST=${TARGET_HOST:-sh-AI-WS121}
APP_HOME="${APP_HOME:-${HOME}/academic-translate}"
SERVICE=academic-translate
log() { printf '[%s] %s\n' "$(date -Is)" "$*"; }
on_target_host() {
    [[ "$(hostname -s)" == "$TARGET_HOST" ]] && return 0
    hostname -I 2>/dev/null | tr ' ' '\n' | grep -qx "$TARGET_HOST"
}
align_preinstalled_home() {
    # The installed unit may keep a fixed path. sudoers only allows restart/stop,
    # so a new APP_HOME is linked from that path instead of rewriting the unit.
    [[ ${SYSTEMD_PREINSTALLED:-false} == true ]] || return 0
    local work unit_home
    work=$(systemctl show "$SERVICE" -p WorkingDirectory --value 2>/dev/null || true)
    [[ -n "$work" ]] || return 0
    unit_home=${work%/current/backend}
    [[ "$unit_home" == "$APP_HOME" ]] && return 0
    [[ "$unit_home" =~ ^/[a-zA-Z0-9_./-]+$ ]] || { log "预安装服务路径无法识别：$work"; exit 1; }
    if [[ -e "$APP_HOME" && ! -d "$APP_HOME" ]]; then
        log "部署目录已存在且不是目录：$APP_HOME"
        exit 1
    fi
    if [[ -d "$unit_home" && ! -L "$unit_home" ]]; then
        if [[ ! -d "$APP_HOME" ]]; then
            mkdir -p "$(dirname "$APP_HOME")"
            mv "$unit_home" "$APP_HOME"
        elif [[ -z "$(ls -A "$APP_HOME")" ]]; then
            cp -a "$unit_home"/. "$APP_HOME"/
            rm -rf "$unit_home"
        else
            log "预安装目录 $unit_home 与 $APP_HOME 都已有内容，停止部署"
            exit 1
        fi
    fi
    mkdir -p "$APP_HOME"
    ln -sfn "$APP_HOME" "$unit_home"
    log "预安装服务路径 $unit_home 已指向 $APP_HOME"
}
install_dependencies() {
    if command -v uv >/dev/null 2>&1; then
        uv pip install --python "$1" -r "${2:-backend/requirements.txt}"
    else
        "$1" -m pip install -r "${2:-backend/requirements.txt}"
    fi
}
configure_fonts() {
    # Package-provided Noto fonts, or administrator-supplied files. Never silently
    # copy Windows fonts or download an unpinned font during a deployment.
    sans=$(find "$APP_HOME/shared/fonts" /usr/share/fonts -type f \( -name NotoSansCJK-Regular.ttc -o -name NotoSansCJKsc-Regular.otf \) -print -quit 2>/dev/null || true)
    serif=$(find "$APP_HOME/shared/fonts" /usr/share/fonts -type f \( -name NotoSerifCJK-Regular.ttc -o -name NotoSerifCJKsc-Regular.otf \) -print -quit 2>/dev/null || true)
    [[ -n "$sans" && -n "$serif" ]] || { log "请安装 Noto CJK Sans/Serif 字体，或放入 $APP_HOME/shared/fonts"; exit 1; }
    sans_bold=$(find "$APP_HOME/shared/fonts" /usr/share/fonts -type f \( -name NotoSansCJK-Bold.ttc -o -name NotoSansCJKsc-Bold.otf \) -print -quit 2>/dev/null || true)
    serif_bold=$(find "$APP_HOME/shared/fonts" /usr/share/fonts -type f \( -name NotoSerifCJK-Bold.ttc -o -name NotoSerifCJKsc-Bold.otf \) -print -quit 2>/dev/null || true)
    [[ -n "$sans_bold" && -n "$serif_bold" ]] || { log '还需要对应的 Noto CJK Bold 字体'; exit 1; }
    export CJK_SANS_REGULAR="$sans" CJK_SANS_BOLD="$sans_bold" CJK_SERIF_REGULAR="$serif" CJK_SERIF_BOLD="$serif_bold"
}
check() {
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || { log '需要 Linux x86_64 Jenkins 节点'; exit 1; }
    [[ "$APP_PORT" =~ ^[1-9][0-9]{3,4}$ ]] && (( APP_PORT >= 1024 && APP_PORT <= 65535 )) || { log "APP_PORT 必须在 1024–65535 之间"; exit 1; }
    [[ "$APP_HOME" =~ ^/[a-zA-Z0-9_./-]+$ ]] || { log '部署路径不得含空格或特殊字符'; exit 1; }
    if [[ ${RELEASE_ONLY:-false} == true ]]; then
        for cmd in "$PYTHON_BIN" tar curl flock; do command -v "$cmd" >/dev/null; done
    else
        for cmd in "$PYTHON_BIN" node npm git tar curl flock; do command -v "$cmd" >/dev/null; done
        node -e 'let [a,b]=process.versions.node.split(".").map(Number); if(!((a===20&&b>=19)||(a===22&&b>=12)||a>22))process.exit(1)'
    fi
    "$PYTHON_BIN" -c 'import sys,venv; assert sys.version_info[:2] == (3,13), "需要 Python 3.13"'
    if [[ ${DEPLOY:-true} == true ]]; then
        on_target_host || { log "当前节点不是目标 $TARGET_HOST"; exit 1; }
        command -v systemctl >/dev/null
        if [[ ${SYSTEMD_PREINSTALLED:-false} == true ]]; then
            systemctl cat "$SERVICE" >/dev/null
            [[ "$(systemctl show "$SERVICE" -p ExecStart --value)" == *"--port $APP_PORT "* ]] || { log 'APP_PORT 与预安装的服务端口不一致'; exit 1; }
            sudo -n -l /usr/bin/systemctl restart "$SERVICE" >/dev/null || { log '需要重启本项目服务的 sudo 权限'; exit 1; }
        else
            sudo -n true || { log '注册 systemd 服务需要节点已有非交互 sudo 权限'; exit 1; }
        fi
    fi
    configure_fonts
    log '环境检查通过'
}
build() {
    check
    "$PYTHON_BIN" -m venv .ci-venv
    install_dependencies .ci-venv/bin/python
    # Temporary test data stays out of the deployable artifact.
    export DATA_DIR="$ROOT/ci-output/test-data"
    export BACKEND_LOG="$ROOT/ci-output/backend-test.log"
    export STORAGE_BACKEND=local UPLOAD_TRANSLATED_TO_OSS=false AUTH_MODE=local
    export DATABASE_URL="sqlite:///$DATA_DIR/accounts.sqlite3"
    mkdir -p "$DATA_DIR"
    (cd backend && ../.ci-venv/bin/python -m scripts.migrate_database)
    # Build the four font faces before async tests start their timed operations.
    (cd backend && ../.ci-venv/bin/python -c 'from app.services.pdf_fonts import _measurement_font; [_measurement_font(b,p) for p in ("yahei","simsun") for b in (False,True)]')
    (cd backend && ../.ci-venv/bin/python -m unittest discover -s tests -v)
    (cd frontend && npm ci && npm run build)
    # Explicit allowlist: no API keys, source PDFs, runtime data or virtualenvs.
    tar --exclude=__pycache__ --exclude='*.pyc' -czf ci-output/academic-translate.tar.gz backend/app backend/scripts backend/requirements.txt frontend/dist scripts/jenkins.sh
    (cd ci-output && sha256sum academic-translate.tar.gz > academic-translate.sha256)
    log '构建、测试、打包完成'
}
remote_deploy() {
    [[ -n "${DEPLOY_SSH_PASSWORD:-}" ]] || { log '缺少远程部署口令'; exit 1; }
    [[ "$DEPLOY_SSH" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$ ]] || { log 'DEPLOY_SSH 无效'; exit 1; }
    [[ "$TARGET_HOST" =~ ^[A-Za-z0-9._-]+$ ]] || { log 'TARGET_HOST 无效'; exit 1; }
    [[ -f ci-output/academic-translate.tar.gz && -f ci-output/academic-translate.sha256 ]] || { log '缺少发布包，请先构建'; exit 1; }
    command -v sshpass >/dev/null || { log '远程部署需要 sshpass'; exit 1; }
    local opts=(-o StrictHostKeyChecking=accept-new -o PreferredAuthentications=password -o PubkeyAuthentication=no -o NumberOfPasswordPrompts=1)
    export SSHPASS="$DEPLOY_SSH_PASSWORD"
    local remote_stage
    remote_stage=$(sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" 'mktemp -d /tmp/academic-translate-deploy.XXXXXX')
    remote_stage=${remote_stage//$'\r'/}
    remote_stage=${remote_stage//$'\n'/}
    [[ "$remote_stage" =~ ^/tmp/academic-translate-deploy\.[A-Za-z0-9]+$ ]] || { unset SSHPASS; log '远程临时目录无效'; exit 1; }
    sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "mkdir -p '$remote_stage/scripts' '$remote_stage/ci-output'"
    sshpass -e scp "${opts[@]}" scripts/jenkins.sh "$DEPLOY_SSH:$remote_stage/scripts/jenkins.sh"
    sshpass -e scp "${opts[@]}" ci-output/academic-translate.tar.gz ci-output/academic-translate.sha256 "$DEPLOY_SSH:$remote_stage/ci-output/"
    log "发布到 $DEPLOY_SSH:$APP_HOME"
    local rc=0
    sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "cd '$remote_stage' && APP_HOME='$APP_HOME' APP_PORT='$APP_PORT' TARGET_HOST='$TARGET_HOST' PYTHON_BIN='$PYTHON_BIN' SYSTEMD_PREINSTALLED='${SYSTEMD_PREINSTALLED:-false}' BUILD_NUMBER='${BUILD_NUMBER:-}' RELEASE_ONLY=true bash scripts/jenkins.sh deploy" || rc=$?
    sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "rm -rf '$remote_stage'" || true
    unset SSHPASS
    [[ "$rc" -eq 0 ]]
}
deploy() {
    if [[ -n "${DEPLOY_SSH:-}" ]]; then
        remote_deploy
        return
    fi
    check
    align_preinstalled_home
    log "部署目录 $APP_HOME"
    mkdir -p "$APP_HOME/releases" "$APP_HOME/shared/data" "$APP_HOME/shared/logs" "$APP_HOME/shared/fonts"
    exec 9>"$APP_HOME/deploy.lock"
    flock -n 9 || { log '其他发布正在运行'; exit 1; }
    (cd ci-output && sha256sum -c academic-translate.sha256)
    release="$APP_HOME/releases/$(date +%Y%m%d%H%M%S)-${BUILD_NUMBER:-local}"
    mkdir "$release"
    tar -xzf ci-output/academic-translate.tar.gz -C "$release"
    "$PYTHON_BIN" -m venv "$release/.venv"
    install_dependencies "$release/.venv/bin/python" "$release/backend/requirements.txt"
    envfile="$APP_HOME/shared/backend.env"
    if [[ ! -f "$envfile" ]]; then
        printf '# Optional model and runtime settings; configure model credentials in the web UI.\n' > "$envfile"
        chmod 600 "$envfile"
    fi
    configure_fonts
    # Probe a real Chinese glyph using both configured fonts before switching.
    (cd "$release/backend" && DATA_DIR="$APP_HOME/shared/data" "$release/.venv/bin/python" -c 'from app.services.pdf_fonts import _measurement_font; assert all(_measurement_font(b,p).has_glyph(ord("中")) for p in ("yahei","simsun") for b in (False,True))')
    old=$(readlink -f "$APP_HOME/current" || true)
    if systemctl is-active --quiet "$SERVICE"; then
        if [[ -f "$APP_HOME/shared/data/documents.json" ]]; then
            cp "$APP_HOME/shared/data/documents.json" "$release/tasks.json"
        else
            printf '[]' > "$release/tasks.json"
        fi
        "$release/.venv/bin/python" -c 'import json,sys; assert not any(x["status"] in {"queued","parsing","annotating","translating","qa","composing"} for x in json.load(open(sys.argv[1]))), "存在运行中的翻译任务，暂停发布"' "$release/tasks.json"
    fi
    unit="$release/$SERVICE.service"
    cat > "$unit" <<EOF
[Unit]
Description=AcademicTranslate API and Web
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=$(id -un)
WorkingDirectory=$APP_HOME/current/backend
EnvironmentFile=$envfile
Environment="DATA_DIR=$APP_HOME/shared/data"
Environment="FRONTEND_DIST=$APP_HOME/current/frontend/dist"
Environment="BACKEND_LOG=$APP_HOME/shared/logs/backend.log"
Environment="CJK_SANS_REGULAR=$sans"
Environment="CJK_SANS_BOLD=$sans_bold"
Environment="CJK_SERIF_REGULAR=$serif"
Environment="CJK_SERIF_BOLD=$serif_bold"
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP_HOME/current/.venv/bin/python -m uvicorn app.web:app --host 127.0.0.1 --port $APP_PORT --workers 1 --no-access-log
Restart=on-failure
RestartSec=5
TimeoutStopSec=300
UMask=0027
[Install]
WantedBy=multi-user.target
EOF
    previous_unit="$release/previous.service"
    if [[ -f /etc/systemd/system/$SERVICE.service ]]; then cp "/etc/systemd/system/$SERVICE.service" "$previous_unit"; fi
    switched=false
    rollback() {
        log '部署失败，执行回退'
        if [[ "$switched" == true ]]; then
            if [[ -n "$old" && -f "$previous_unit" ]]; then
                ln -sfn "$old" "$APP_HOME/current.next"
                mv -Tf "$APP_HOME/current.next" "$APP_HOME/current"
                if [[ ${SYSTEMD_PREINSTALLED:-false} != true ]]; then
                    sudo -n install -m 644 "$previous_unit" "/etc/systemd/system/$SERVICE.service"
                    sudo -n systemctl daemon-reload
                fi
                sudo -n systemctl restart "$SERVICE"
                log '已恢复旧版本；请检查服务状态'
            else
                if [[ ${SYSTEMD_PREINSTALLED:-false} == true ]]; then
                    sudo -n /usr/bin/systemctl stop "$SERVICE" || true
                else
                    sudo -n systemctl disable --now "$SERVICE" || true
                fi
                log '首次部署失败，没有旧版本可恢复'
            fi
        fi
    }
    trap 'rc=$?; trap - ERR INT TERM; rollback; exit "$rc"' ERR
    trap 'trap - ERR INT TERM; rollback; exit 130' INT TERM
    # Mark before the first system change so partial installation also rolls back.
    switched=true
    if [[ ${SYSTEMD_PREINSTALLED:-false} != true ]]; then
        sudo -n install -m 644 "$unit" "/etc/systemd/system/$SERVICE.service"
        sudo -n systemctl daemon-reload
    fi
    ln -sfn "$release" "$APP_HOME/current.next"
    mv -Tf "$APP_HOME/current.next" "$APP_HOME/current"
    if [[ ${SYSTEMD_PREINSTALLED:-false} != true ]]; then
        sudo -n systemctl enable "$SERVICE"
    fi
    sudo -n systemctl restart "$SERVICE"
    healthy=false
    for i in {1..30}; do
        if curl -fsS --max-time 3 "http://127.0.0.1:$APP_PORT/api/health" > "$release/health.json" &&
           curl -fsS --max-time 3 "http://127.0.0.1:$APP_PORT/" > "$release/index.html" &&
           cmp -s "$release/index.html" "$release/frontend/dist/index.html"; then healthy=true; break; fi
        sleep 2
    done
    [[ "$healthy" == true ]]
    trap - ERR INT TERM
    log "部署完成：HTTPS9010；后端回环端口$APP_PORT；日志：$APP_HOME/shared/logs/backend.log"
}
case "${1:-}" in
    check) check ;;
    build) build ;;
    deploy) deploy ;;
    *) echo 'Usage: bash scripts/jenkins.sh check|build|deploy'; exit 2 ;;
esac
