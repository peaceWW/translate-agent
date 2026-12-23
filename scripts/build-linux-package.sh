#!/usr/bin/env bash
# Build the offline single-machine Linux package.
#
# Must run on a Linux x86_64 host (the same family as the target). The package
# carries its own CPython runtime, the wheelhouse and the built SPA, so the
# target machine needs no Python, no network and no root.
#
#   bash scripts/build-linux-package.sh [--out DIR] [--version TAG]
#                                       [--skip-frontend] [--no-bundle-fonts]
#
# Environment:
#   PYTHON_RUNTIME  python-build-standalone directory (default: auto-detect
#                   /opt/academic-translate-python/cpython-*-linux-x86_64-gnu)
#   NODE_BIN_DIR    directory holding node/npm (default: /opt/nodejs/bin if present)
set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
OUT_DIR=$(cd "$REPO_DIR/.." && pwd -P)/translate-agent-dist
VERSION=$(date +%Y%m%d%H%M)
SKIP_FRONTEND=0
BUNDLE_FONTS=1
ARCH=$(uname -m)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --out) OUT_DIR=${2:?}; shift 2 ;;
        --version) VERSION=${2:?}; shift 2 ;;
        --skip-frontend) SKIP_FRONTEND=1; shift ;;
        --no-bundle-fonts) BUNDLE_FONTS=0; shift ;;
        -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "未知参数: $1" >&2; exit 2 ;;
    esac
done

log() { printf '[打包] %s\n' "$*"; }
die() { printf '[打包] 失败: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == Linux ]] || die "请在 Linux 上构建（当前 $(uname -s)）"
[[ "$ARCH" == x86_64 ]] || die "当前仅支持 x86_64 构建（当前 $ARCH）"

RUNTIME=${PYTHON_RUNTIME:-}
if [[ -z "$RUNTIME" ]]; then
    RUNTIME=$(ls -d /opt/academic-translate-python/cpython-*-linux-x86_64-gnu 2>/dev/null | head -1 || true)
fi
[[ -n "$RUNTIME" && -x "$RUNTIME/bin/python3" ]] ||
    die "未找到 python-build-standalone 运行时，请设置 PYTHON_RUNTIME"
log "Python 运行时: $RUNTIME ($("$RUNTIME/bin/python3" -V 2>&1))"

if [[ -d "${NODE_BIN_DIR:-/opt/nodejs/bin}" ]]; then
    export PATH="${NODE_BIN_DIR:-/opt/nodejs/bin}:$PATH"
fi

if [[ "$SKIP_FRONTEND" == 0 ]]; then
    command -v npm >/dev/null || die "缺少 npm；可用 --skip-frontend 并提前准备好 frontend/dist"
    log "构建前端"
    ( cd "$REPO_DIR/frontend" && npm ci --no-audit --no-fund && npm run build )
fi
[[ -f "$REPO_DIR/frontend/dist/index.html" ]] || die "缺少 frontend/dist/index.html"

NAME="translate-agent-single-$VERSION-linux-$ARCH"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/ta-build-XXXXXX")
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/$NAME"
mkdir -p "$STAGE"/{runtime/python,wheels,frontend,scripts}

log "复制 Python 运行时"
( cd "$RUNTIME" && tar -cf - --exclude='__pycache__' --exclude='*.pyc' . ) |
    ( cd "$STAGE/runtime/python" && tar -xf - )

log "下载依赖 wheel（离线镜像源）"
"$RUNTIME/bin/python3" -m pip download --no-cache-dir --disable-pip-version-check \
    --only-binary=:all: --dest "$STAGE/wheels" -r "$REPO_DIR/backend/requirements.txt" ||
    die "wheel 下载失败；请检查网络或 pip 源"

log "复制后端源码"
mkdir -p "$STAGE/backend"
( cd "$REPO_DIR/backend" && tar -cf - \
    --exclude='data' --exclude='.venv' --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='tmp' --exclude='tests' --exclude='.env' --exclude='application-uat.yml' \
    --exclude='application-prd.yml' . ) | ( cd "$STAGE/backend" && tar -xf - )

[[ -f "$STAGE/backend/application-local.yml" ]] ||
    die "缺少 backend/application-local.yml（本地单机配置必须随包分发）"

if [[ "$BUNDLE_FONTS" == 1 ]]; then
    FONT_SRC=/usr/share/fonts/google-noto-cjk
    if [[ -f "$FONT_SRC/NotoSansCJK-Regular.ttc" && -f "$FONT_SRC/NotoSansCJK-Bold.ttc" ]]; then
        log "打包兜底中文字体"
        mkdir -p "$STAGE/backend/assets/fonts"
        cp -a "$FONT_SRC/NotoSansCJK-Regular.ttc" "$FONT_SRC/NotoSansCJK-Bold.ttc" "$STAGE/backend/assets/fonts/"
    else
        log "未找到 $FONT_SRC/NotoSansCJK-*.ttc，跳过兜底字体（目标机必须有中文字体）"
    fi
fi

log "复制前端与安装脚本"
cp -a "$REPO_DIR/frontend/dist" "$STAGE/frontend/dist"
cp -a "$REPO_DIR/scripts/package/." "$STAGE/scripts/"
cp -a "$STAGE/scripts/install.sh" "$STAGE/install.sh"
rm -f "$STAGE/scripts/install.sh"
cp -a "$STAGE/scripts/INSTALL.txt" "$STAGE/INSTALL.txt" 2>/dev/null || true
chmod +x "$STAGE"/scripts/*.sh "$STAGE/install.sh"

cat > "$STAGE/VERSION" <<EOF
version=$VERSION
built_at=$(date -Iseconds)
built_on=$(hostname)
arch=$ARCH
python=$("$RUNTIME/bin/python3" -V 2>&1)
EOF

log "生成校验清单"
( cd "$STAGE" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z |
    xargs -0 sha256sum ) > "$STAGE/MANIFEST.sha256"

mkdir -p "$OUT_DIR"
TARBALL="$OUT_DIR/$NAME.tar.gz"
log "打包 $TARBALL"
tar -C "$WORK" -czf "$TARBALL" "$NAME"

SIZE=$(du -h "$TARBALL" | cut -f1)
SUM=$(sha256sum "$TARBALL" | cut -d' ' -f1)
cat <<EOF

[打包] 完成
  文件: $TARBALL
  大小: $SIZE
  SHA256: $SUM
  目标机安装: tar xzf $(basename "$TARBALL") && bash $(basename "$TARBALL" .tar.gz)/install.sh --prefix ~/academic-translate
EOF
