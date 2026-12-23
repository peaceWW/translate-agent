"""Pre-flight checks for the single-machine package.

Run by the installer before the first start: resolve the CJK compose font, make
sure the data directory is writable and the port is free, and probe the model
endpoint. Fonts and paths are blocking; model availability is a warning unless
``--strict-llm`` is passed, because the endpoint is often configured after install.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_FONTS = 3
EXIT_LLM = 4
EXIT_FONTS_AND_LLM = 5
EXIT_PORT = 6
EXIT_DATA = 7


def _settings():
    from app.system.config import get_settings

    get_settings.cache_clear()
    return get_settings()


def configure(prefix: Path, port: int | None, host: str | None) -> dict[str, Any]:
    """Point the install at its own data/log directories, keeping YAML comments."""
    from app.system.yaml_config import save_config_section

    prefix = prefix.resolve()
    # The single-machine package is meant to be opened from other machines on the
    # LAN, so it opts out of the loopback-only deployment rule.
    server: dict[str, Any] = {"data_dir": str(prefix / "data"), "allow_remote_bind": True}
    if port:
        server["port"] = int(port)
    if host:
        server["host"] = host
    save_config_section("server", server)
    save_config_section("log", {"dir": str(prefix / "logs")})
    return {"data_dir": server["data_dir"], "log_dir": str(prefix / "logs")}


def write_fonts() -> dict[str, Any]:
    from app.system.font_setup import detect, write_config

    result = detect()
    result["config_file"] = str(write_config(result) or "")
    return result


def check_fonts(settings) -> dict[str, Any]:
    from app.translation.services.pdf_fonts import resolve_cjk_font_files

    try:
        regular, bold = resolve_cjk_font_files(settings.llm_body_font)
    except Exception as exc:  # noqa: BLE001 - any resolution failure blocks compose
        return {"ok": False, "detail": str(exc)}
    return {"ok": True, "detail": f"{regular}" + (f"（粗体 {bold}）" if bold else "")}


def check_data_dir(settings) -> dict[str, Any]:
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.data_dir / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return {"ok": False, "detail": f"{settings.data_dir} 不可写：{exc}"}
    return {"ok": True, "detail": str(settings.data_dir)}


def check_port(settings) -> dict[str, Any]:
    try:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((settings.host, settings.port))
    except OSError as exc:
        return {"ok": False, "detail": f"{settings.host}:{settings.port} 不可用：{exc}"}
    return {"ok": True, "detail": f"{settings.host}:{settings.port}"}


def check_llm() -> dict[str, Any]:
    from app.system.model.provider import create_model_service

    try:
        result = asyncio.run(create_model_service().availability(force=True))
    except Exception as exc:  # noqa: BLE001 - probe failure is a normal install outcome
        return {"ok": False, "detail": str(exc)}
    return {"ok": bool(result.get("ok")), "detail": str(result.get("message") or "")}


def _exit_code(report: dict[str, Any], strict_llm: bool) -> int:
    fonts_ok = report["fonts"]["ok"]
    llm_ok = report["llm"]["ok"] if report.get("llm") else True
    if not fonts_ok and not llm_ok:
        return EXIT_FONTS_AND_LLM
    if not fonts_ok:
        return EXIT_FONTS
    if not report["data_dir"]["ok"]:
        return EXIT_DATA
    if not report["port"]["ok"]:
        return EXIT_PORT
    if not llm_ok and strict_llm:
        return EXIT_LLM
    return EXIT_OK


def _print_report(report: dict[str, Any], strict_llm: bool) -> None:
    fonts = report["fonts"]
    print(f"字体检查：{'通过' if fonts['ok'] else '失败'} - {fonts['detail']}")
    if report.get("llm"):
        llm = report["llm"]
        level = "失败" if not llm["ok"] and strict_llm else "警告" if not llm["ok"] else "通过"
        print(f"模型连通：{level} - {llm['detail']}")
    print(f"数据目录：{'通过' if report['data_dir']['ok'] else '失败'} - {report['data_dir']['detail']}")
    print(f"端口占用：{'通过' if report['port']['ok'] else '失败'} - {report['port']['detail']}")
    if not fonts["ok"]:
        print("提示：安装中文字体（如 google-noto-sans-cjk-fonts）或使用包内自带字体后重试。", file=sys.stderr)
    if report.get("llm") and not report["llm"]["ok"] and not strict_llm:
        print("提示：模型服务当前不可达，服务仍可安装；请确认 llm.base_url 后重启。", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configure", action="store_true", help="Write data/log paths and port into the local YAML")
    parser.add_argument("--prefix", type=Path, help="Install prefix for data/ and logs/")
    parser.add_argument("--port", type=int)
    parser.add_argument("--host")
    parser.add_argument("--write-fonts", action="store_true", help="Detect and persist the CJK font")
    parser.add_argument("--skip-llm", action="store_true", help="Do not probe the model endpoint")
    parser.add_argument("--strict-llm", action="store_true", help="Treat an unreachable model as a failure")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    os.environ.setdefault("APP_PROFILE", "local")

    configured: dict[str, Any] = {}
    if args.configure:
        if args.prefix is None:
            parser.error("--configure 需要 --prefix")
        configured = configure(args.prefix, args.port, args.host)
    fonts_written: dict[str, Any] | None = None
    if args.write_fonts:
        fonts_written = write_fonts()

    settings = _settings()
    report: dict[str, Any] = {
        "fonts": check_fonts(settings),
        "data_dir": check_data_dir(settings),
        "port": check_port(settings),
    }
    if not args.skip_llm:
        report["llm"] = check_llm()
    report["configured"] = configured
    report["fonts_written"] = fonts_written
    code = _exit_code(report, args.strict_llm)
    report["ok"] = code == EXIT_OK

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _print_report(report, args.strict_llm)
        if code == EXIT_FONTS_AND_LLM:
            print("安装检查失败：字体与模型服务都不可用。", file=sys.stderr)
        elif code:
            print("安装检查失败。", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
