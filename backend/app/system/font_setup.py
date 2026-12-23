"""Detect a CJK compose font and persist it into the local YAML.

The single-machine installer calls this before the first start: a Linux host
without a CJK font cannot compose translated pages, and the bundled fallback
keeps a fresh package usable when the host has no Chinese font installed.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.system.yaml_config import BACKEND_DIR, save_config_section

SAMPLE_TEXT = "中文排版测试"
BUNDLED_DIR = BACKEND_DIR / "assets" / "fonts"
BUNDLED = {
    "cjk_sans_regular": "NotoSansCJK-Regular.ttc",
    "cjk_sans_bold": "NotoSansCJK-Bold.ttc",
}
# Common Linux locations, checked after fontconfig so distro layouts still work.
SYSTEM_CANDIDATES = (
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
)
SYSTEM_BOLD_CANDIDATES = (
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJKsc-Bold.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
FONTCONFIG_REGULAR = ("Noto Sans CJK SC:style=Regular", "sans-serif:lang=zh-cn")
FONTCONFIG_BOLD = ("Noto Sans CJK SC:style=Bold", "sans-serif:lang=zh-cn:style=Bold")


def fontconfig_match(pattern: str) -> Path | None:
    executable = shutil.which("fc-match")
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "-f", "%{file}", pattern],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    candidate = Path(result.stdout.strip())
    return candidate if candidate.is_file() else None


def has_cjk_coverage(path: Path) -> bool:
    """Reject fontconfig fallbacks (DejaVu and friends) that cannot draw Chinese."""
    try:
        from fontTools.ttLib import TTFont

        font = TTFont(str(path), lazy=True, fontNumber=0)
        try:
            cmap = font.getBestCmap() or {}
        finally:
            font.close()
    except Exception:  # noqa: BLE001 - unreadable/odd font is simply not usable
        return False
    return all(ord(char) in cmap for char in SAMPLE_TEXT)


def _first_usable(candidates) -> Path | None:
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate is None or candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file() and has_cjk_coverage(candidate):
            return candidate
    return None


def _system_regular() -> Path | None:
    candidates = [fontconfig_match(pattern) for pattern in FONTCONFIG_REGULAR]
    candidates += [Path(path) for path in SYSTEM_CANDIDATES]
    return _first_usable(candidates)


def _system_bold() -> Path | None:
    candidates = [fontconfig_match(pattern) for pattern in FONTCONFIG_BOLD]
    candidates += [Path(path) for path in SYSTEM_BOLD_CANDIDATES]
    return _first_usable(candidates)


def _bundled(name: str) -> Path | None:
    candidate = BUNDLED_DIR / name
    return candidate if candidate.is_file() and has_cjk_coverage(candidate) else None


def detect() -> dict[str, Any]:
    """Return the font files to configure, preferring host fonts over the bundle."""
    regular = _system_regular()
    bold = _system_bold()
    source = "system"
    if regular is None:
        regular = _bundled(BUNDLED["cjk_sans_regular"])
        bold = _bundled(BUNDLED["cjk_sans_bold"]) or bold
        source = "bundled"
    if regular is None:
        return {"ok": False, "source": "none", "regular": None, "bold": None}
    return {
        "ok": True,
        "source": source,
        "regular": _config_path(regular),
        "bold": _config_path(bold) if bold and bold != regular else None,
    }


def _config_path(path: Path) -> str:
    """Store a path the way ``settings.config_path`` expects it."""
    try:
        return path.resolve().relative_to(BACKEND_DIR.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def write_config(result: dict[str, Any], path: Path | None = None) -> Path | None:
    if not result.get("ok"):
        return None
    updates = {
        "cjk_sans_regular": result["regular"],
        "cjk_sans_bold": result.get("bold") or "",
    }
    return save_config_section("fonts", updates, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Persist the detected fonts into the local YAML")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable result")
    args = parser.parse_args(argv)

    result = detect()
    written = write_config(result) if args.write and result["ok"] else None
    result["config_file"] = str(written) if written else ""
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result["ok"]:
        bold = result.get("bold") or "（跟随常规体）"
        print(f"字体来源：{result['source']}\n常规体：{result['regular']}\n粗体：{bold}")
    else:
        print("未找到可用的中文字体：系统未安装，包内兜底字体也缺失。", file=sys.stderr)
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
