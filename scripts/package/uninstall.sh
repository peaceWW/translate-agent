#!/usr/bin/env bash
# Remove the program directory; data and logs are kept unless --purge is given.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)

# On NFS (/software_team lives on one) a deleted-but-open script is kept as a
# .nfs* silly-rename entry, so removing <app>/scripts would fail. Re-exec from a
# local temp copy first; TA_APP_DIR/TA_PREFIX keep the target paths explicit.
if [[ "${TA_UNINSTALL_REEXEC:-0}" != 1 ]]; then
    TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/ta-uninstall-XXXXXX")
    cp "$SCRIPT_DIR/uninstall.sh" "$SCRIPT_DIR/common.sh" "$TMP_DIR/"
    TA_UNINSTALL_REEXEC=1 \
    TA_APP_DIR="${TA_APP_DIR:-$(cd "$SCRIPT_DIR/.." && pwd -P)}" \
    TA_PREFIX="${TA_PREFIX:-$(cd "$SCRIPT_DIR/../.." && pwd -P)}" \
        exec bash "$TMP_DIR/uninstall.sh" "$@"
fi

# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"
trap 'rm -rf "$SCRIPT_DIR"' EXIT

PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        -h|--help) echo "用法: bash uninstall.sh [--purge]"; exit 0 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

if [[ -x "$APP_DIR/scripts/stop.sh" ]]; then
    bash "$APP_DIR/scripts/stop.sh" || true
fi

# A delay can appear on network filesystems even after the writer is gone.
remove_tree() {
    local path=$1 attempt
    for attempt in 1 2 3; do
        rm -rf "$path" 2>/dev/null || true
        [[ -e "$path" ]] || return 0
        sleep 1
    done
    rm -rf "$path"
}

echo "删除程序目录 $APP_DIR"
remove_tree "$APP_DIR"
for old in "$PREFIX"/app.old-*; do
    [[ -e "$old" ]] && remove_tree "$old"
done

if [[ "$PURGE" == 1 ]]; then
    echo "删除数据与日志：$DATA_DIR $LOG_DIR $RUN_DIR"
    remove_tree "$DATA_DIR"
    remove_tree "$LOG_DIR"
    remove_tree "$RUN_DIR"
    rmdir "$PREFIX" 2>/dev/null || true
else
    echo "已保留数据 $DATA_DIR 与日志 $LOG_DIR（如需彻底删除，重跑并加 --purge）"
fi
