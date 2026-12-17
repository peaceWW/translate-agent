#!/usr/bin/env bash
set -Eeuo pipefail
umask 027
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
mkdir -p ci-output
exec > >(tee -a "ci-output/${1:-unknown}.log") 2>&1
STAGE=${1:-unknown}
trap 'printf "[ERROR] line=%s stage=%s exit=%s\n" "$LINENO" "$STAGE" "$?" >&2' ERR
export PATH="/opt/academic-translate-tools/bin:$PATH"
PYTHON_BIN=python3.13
APP_PORT=${APP_PORT:-9011}
TARGET_HOST=${TARGET_HOST:-}
APP_HOME="${APP_HOME:-${HOME}/academic-translate}"
SERVICE=academic-translate
log() { printf '[%s] %s\n' "$(date -Is)" "$*"; }
on_target_host() {
    [[ "$(hostname -s)" == "$TARGET_HOST" ]] && return 0
    hostname -I 2>/dev/null | tr ' ' '\n' | grep -qx "$TARGET_HOST"
}
assert_release_target() {
    # Daily release only unpacks the build. It never copies or deletes an old home.
    local expect_host expect_home expect_user
    case "${DEPLOY_ENV:-}" in
        uat)
            expect_host=192.168.21.121
            expect_home=/software_team/app/academic-translate
            expect_user=wuzhiyuan
            ;;
        prd)
            expect_host=10.1.5.220
            expect_home=/home/webmaster/app/academic-translate
            expect_user=webmaster
            ;;
        *)
            log 'DEPLOY_ENV 必须是 uat 或 prd'
            exit 1
            ;;
    esac
    [[ "$TARGET_HOST" == "$expect_host" ]] || { log "目标主机 $TARGET_HOST 与环境 $DEPLOY_ENV 不匹配"; exit 1; }
    [[ "$APP_HOME" == "$expect_home" ]] || { log "部署目录 $APP_HOME 与环境 $DEPLOY_ENV 不匹配"; exit 1; }
    if [[ -n "${DEPLOY_SSH:-}" ]]; then
        [[ "$DEPLOY_SSH" == "$expect_user@$expect_host" ]] || { log "SSH 目标与环境不符"; exit 1; }
        return
    fi
    [[ "$(id -un)" == "$expect_user" ]] || { log "当前用户 $(id -un) 与环境 $DEPLOY_ENV 不匹配"; exit 1; }
    on_target_host || { log "当前节点不是目标 $TARGET_HOST"; exit 1; }
}
verify_dependencies() {
    local python=$1 requirements=$2
    "$python" - "$requirements" <<'PY'
import importlib.metadata as metadata
import pathlib
import sys

errors = []
for raw in pathlib.Path(sys.argv[1]).read_text(encoding="utf8").splitlines():
    line = raw.partition("#")[0].strip()
    if not line:
        continue
    package, sep, expected = line.partition("==")
    if not sep:
        sys.exit(f"无法校验未锁定版本的依赖 {line}")
    name = package.partition("[")[0]
    try:
        actual = metadata.version(name)
    except metadata.PackageNotFoundError:
        actual = "未安装"
    if actual != expected:
        errors.append(f"{line}（当前 {actual}）")
if errors:
    sys.exit("请在服务器手动安装或更新以下依赖：\n" + "\n".join(errors))
PY
    "$python" -m pip --isolated --disable-pip-version-check check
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
    local cmd
    local -a required=("$PYTHON_BIN" tar curl flock sha256sum)
    if [[ ${RELEASE_ONLY:-false} == true ]]; then
        required+=(systemctl sudo realpath cmp)
    else
        required+=(node npm git)
    fi
    for cmd in "${required[@]}"; do
        command -v "$cmd" >/dev/null || { log "节点 $(hostname) 缺少命令 $cmd，请检查安装路径及 PATH"; exit 1; }
    done
    if [[ ${RELEASE_ONLY:-false} != true ]]; then
        node -e 'let [a,b]=process.versions.node.split(".").map(Number); if(!((a===20&&b>=19)||(a===22&&b>=12)||a>22))process.exit(1)'
    fi
    "$PYTHON_BIN" -c 'import sys,venv; assert sys.version_info[:2] == (3,13), "需要 Python 3.13"'
    if [[ ${RELEASE_ONLY:-false} == true ]]; then
        local path action
        for path in "$APP_HOME" "$APP_HOME/releases" "$APP_HOME/shared" "$APP_HOME/shared"/{data,logs,fonts}; do
            [[ -d "$path" && -w "$path" && -x "$path" && "$(realpath -e "$path")" == "$path" ]] ||
                { log "请先初始化目录并核对属主、权限和链接：$path"; exit 1; }
        done
        [[ -r "$APP_HOME/shared/backend.env" ]] || { log "缺少可读的 shared/backend.env"; exit 1; }
        [[ ! -L "$APP_HOME/deploy.lock" && ( ! -e "$APP_HOME/deploy.lock" || -w "$APP_HOME/deploy.lock" ) ]] ||
            { log "deploy.lock 不可写或为链接"; exit 1; }
        [[ "$(systemctl show "$SERVICE" -p User --value)" == "$(id -un)" &&
           "$(systemctl show "$SERVICE" -p WorkingDirectory --value)" == "$APP_HOME/current/backend" &&
           "$(systemctl show "$SERVICE" -p ExecStart --value)" == *"$APP_HOME/current/.venv/bin/python "*"--port $APP_PORT "* ]] ||
            { log "请先核对预装服务的用户、工作目录、解释器和端口"; exit 1; }
        for action in restart stop; do
            sudo -n -l /usr/bin/systemctl "$action" "$SERVICE" >/dev/null ||
                { log "缺少免密 systemctl $action $SERVICE 权限"; exit 1; }
        done
    fi
    configure_fonts
    log '环境检查通过'
}
build() (
    check
    local staging
    staging=$(mktemp -d "$ROOT/ci-output/build.XXXXXXXX")
    trap 'rm -rf -- "$staging"' EXIT
    "$PYTHON_BIN" -m venv "$staging/venv"
    local python="$staging/venv/bin/python"
    # Only the temporary CI test environment installs dependencies.
    "$python" -m pip --isolated --disable-pip-version-check install --only-binary=:all: \
        --index-url "${BUILD_PYPI_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}" \
        --timeout 60 --retries 3 -r backend/requirements.txt
    verify_dependencies "$python" backend/requirements.txt
    # Temporary test data stays out of the deployable artifact.
    export DATA_DIR="$ROOT/ci-output/test-data"
    export BACKEND_LOG="$ROOT/ci-output/backend-test.log"
    export STORAGE_BACKEND=local UPLOAD_TRANSLATED_TO_OSS=false AUTH_MODE=local
    export DATABASE_URL="sqlite:///$DATA_DIR/accounts.sqlite3"
    mkdir -p "$DATA_DIR"
    (cd backend && "$python" -m scripts.migrate_database)
    # Build the four font faces before async tests start their timed operations.
    (cd backend && "$python" -c 'from app.services.pdf_fonts import _measurement_font; [_measurement_font(b,p) for p in ("yahei","simsun") for b in (False,True)]')
    (cd backend && "$python" -m unittest discover -s tests -v)
    (cd frontend && npm ci && npm run build)
    # Explicit allowlist: no API keys, source PDFs, runtime data or virtualenvs.
    tar --exclude=__pycache__ --exclude='*.pyc' -czf ci-output/academic-translate.tar.gz backend/app backend/scripts backend/requirements.txt frontend/dist scripts/jenkins.sh
    (cd ci-output && sha256sum academic-translate.tar.gz > academic-translate.sha256)
    log '构建、测试、打包完成'
)
remote_deploy() (
    assert_release_target
    [[ "$APP_PORT" =~ ^[1-9][0-9]{3,4}$ && "${BUILD_NUMBER:-0}" =~ ^[0-9]+$ ]] || exit 1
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
    cleanup_stage() {
        sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "rm -rf -- '$remote_stage'" || log "清理临时目录失败：$remote_stage"
    }
    trap cleanup_stage EXIT
    sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "mkdir -p '$remote_stage/scripts' '$remote_stage/ci-output'"
    sshpass -e scp "${opts[@]}" scripts/jenkins.sh "$DEPLOY_SSH:$remote_stage/scripts/jenkins.sh"
    sshpass -e scp "${opts[@]}" ci-output/academic-translate.tar.gz ci-output/academic-translate.sha256 "$DEPLOY_SSH:$remote_stage/ci-output/"
    log "发布到 $DEPLOY_SSH:$APP_HOME"
    # env works with both csh and POSIX login shells. Only validated values cross SSH.
    sshpass -e ssh "${opts[@]}" "$DEPLOY_SSH" "cd '$remote_stage' && env APP_HOME='$APP_HOME' APP_PORT='$APP_PORT' TARGET_HOST='$TARGET_HOST' DEPLOY_ENV='$DEPLOY_ENV' BUILD_NUMBER='${BUILD_NUMBER:-0}' RELEASE_ONLY=true /bin/bash scripts/jenkins.sh deploy"
)
deploy() {
    if [[ -n "${DEPLOY_SSH:-}" ]]; then
        remote_deploy
        return
    fi
    assert_release_target
    RELEASE_ONLY=true
    PYTHON_BIN="$APP_HOME/shared/.venv/bin/python"
    [[ -x "$PYTHON_BIN" ]] || { log "请先手动创建 Python 3.13 虚拟环境：$APP_HOME/shared/.venv 并安装 backend/requirements.txt"; exit 1; }
    check
    log "部署目录 $APP_HOME"
    exec 9>>"$APP_HOME/deploy.lock"
    flock -n 9 || { log '其他发布正在运行'; exit 1; }
    old=""
    if [[ -L "$APP_HOME/current" || -e "$APP_HOME/current" ]]; then
        old=$(readlink -e "$APP_HOME/current" || true)
        [[ -L "$APP_HOME/current" && "${old%/*}" == "$APP_HOME/releases" && -x "$old/.venv/bin/python" ]] ||
            { log "current 指向旧目录或不可用版本，请先完成迁移"; exit 1; }
    fi
    (cd ci-output && sha256sum -c academic-translate.sha256)
    release="$APP_HOME/releases/$(date +%Y%m%d%H%M%S)-${BUILD_NUMBER:-local}"
    mkdir "$release"
    tar -xzf ci-output/academic-translate.tar.gz -C "$release"
    verify_dependencies "$PYTHON_BIN" "$release/backend/requirements.txt"
    ln -s "$APP_HOME/shared/.venv" "$release/.venv"
    # Probe a real Chinese glyph using both configured fonts before switching.
    (cd "$release/backend" && DATA_DIR="$APP_HOME/shared/data" "$release/.venv/bin/python" -c 'from app.services.pdf_fonts import _measurement_font; assert all(_measurement_font(b,p).has_glyph(ord("中")) for p in ("yahei","simsun") for b in (False,True))')
    if systemctl is-active --quiet "$SERVICE"; then
        if [[ -f "$APP_HOME/shared/data/documents.json" ]]; then
            cp "$APP_HOME/shared/data/documents.json" "$release/tasks.json"
        else
            printf '[]' > "$release/tasks.json"
        fi
        "$release/.venv/bin/python" -c 'import json,sys; assert not any(x["status"] in {"queued","parsing","annotating","translating","qa","composing"} for x in json.load(open(sys.argv[1]))), "存在运行中的翻译任务，暂停发布"' "$release/tasks.json"
    fi
    switch_to() {
        ln -s "$1" "$APP_HOME/.next-$$"
        mv -Tf "$APP_HOME/.next-$$" "$APP_HOME/current"
    }
    rollback() {
        trap - ERR INT TERM
        if [[ "$(readlink "$APP_HOME/current" || true)" == "$release" ]]; then
            if [[ -n "$old" ]]; then
                switch_to "$old"
                sudo -n /usr/bin/systemctl restart "$SERVICE"
                log "已切回 $old，请检查服务健康状态"
            else
                sudo -n /usr/bin/systemctl stop "$SERVICE"
                unlink "$APP_HOME/current"
                log "首次发布失败，已停止服务并撤下链接"
            fi
        fi
    }
    trap 'rc=$?; rollback; exit "$rc"' ERR
    trap 'rollback; exit 130' INT TERM
    switch_to "$release"
    sudo -n /usr/bin/systemctl restart "$SERVICE"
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
