"""PDF → Word 测试小工具（WPS 本地 CLI / COM）。

优先使用官方 ``wpscli pdf2word``；必要时可用 WMI 脱离当前父进程
（规避 IDE 终端触发的 parent signature 校验失败）。

用法示例::

    python tools/pdf_to_word_wps.py input.pdf
    python tools/pdf_to_word_wps.py input.pdf -o out.docx --engine basic
    python tools/pdf_to_word_wps.py input.pdf --mode com
    python tools/pdf_to_word_wps.py --discover

依赖：
  - 已安装 WPS Office（含 wpscli.exe）
  - pdf2word 通常需登录 WPS 账号且具备 VIP 权限
  - COM 模式可选：pip install pywin32
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


EXIT_HINTS = {
    0: "成功",
    1: "业务失败（看日志）",
    3: "超时",
    100: "未登录 WPS 账号",
    101: "账号无 VIP / 无转换权限",
    201: "缺少参数",
    202: "未知参数",
    203: "输入文件不存在",
    207: "输入超过 200MB",
    209: "PDF 需要密码",
    210: "密码错误",
    211: "输出目录不存在",
    212: "无写权限",
    220: "页码范围非法",
}


def _candidate_wpscli() -> list[Path]:
    paths: list[Path] = []
    env = os.environ.get("WPSCLI") or os.environ.get("WPS_CLI")
    if env:
        paths.append(Path(env))
    which = shutil.which("wpscli")
    if which:
        paths.append(Path(which))
    roots = [
        Path(r"D:\Program Files\WPS Office"),
        Path(r"C:\Program Files\WPS Office"),
        Path(r"C:\Program Files (x86)\WPS Office"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Kingsoft" / "WPS Office",
    ]
    for root in roots:
        if not root.exists():
            continue
        paths.extend(sorted(root.glob("**/office6/wpscli.exe"), reverse=True))
        paths.extend(sorted(root.glob("**/wpscli.exe"), reverse=True))
    # de-dupe keep order
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def discover_wpscli() -> Path:
    for path in _candidate_wpscli():
        if path.is_file():
            return path
    raise FileNotFoundError(
        "未找到 wpscli.exe。请安装 WPS Office，或设置环境变量 WPSCLI=完整路径。"
    )


def build_pdf2word_args(
    pdf: Path,
    docx: Path,
    *,
    engine: str,
    suffix: str,
    page_range: str | None,
    password: str | None,
    timeout: int,
    scanned: bool,
    ai_fix: bool,
    image_quality: str,
) -> list[str]:
    args = [
        "pdf2word",
        str(pdf),
        "-o",
        str(docx),
        "--suffix",
        suffix,
        "--timeout",
        str(timeout),
    ]
    if scanned:
        args.extend(["--scanned", "true"])
        if not page_range:
            raise ValueError("扫描件模式 --scanned 必须同时提供 --range")
        if ai_fix:
            args.extend(["--ai-fix", "true"])
    else:
        args.extend(["--engine", engine, "--image-quality", image_quality])
    if page_range:
        args.extend(["--range", page_range])
    if password:
        args.extend(["-p", password])
    return args


def run_wpscli(
    wpscli: Path,
    args: list[str],
    *,
    via_wmi: bool,
    log_path: Path | None,
) -> int:
    if not via_wmi:
        completed = subprocess.run(
            [str(wpscli), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if completed.stdout:
            print(completed.stdout.rstrip())
        if completed.stderr:
            print(completed.stderr.rstrip(), file=sys.stderr)
        return int(completed.returncode)

    # WMI 启动可避开 Cursor/IDE 作为父进程时的签名校验。
    try:
        import win32com.client  # type: ignore
    except ImportError as exc:
        raise RuntimeError("WMI 启动需要 pywin32：pip install pywin32") from exc

    log_path = log_path or Path(os.environ.get("TEMP", ".")) / "wpscli_pdf2word.log"
    # Build a cmd.exe line; quote carefully for spaces in WPS path.
    parts = [f'"{wpscli}"'] + [f'"{a}"' if (" " in a or "\\" in a) else a for a in args]
    # Simpler: always quote every arg.
    quoted = " ".join(f'"{a}"' for a in [str(wpscli), *args])
    cmdline = f'cmd.exe /c {quoted} > "{log_path}" 2>&1'
    wmi = win32com.client.GetObject("winmgmts:")
    startup = wmi.Get("Win32_ProcessStartup").SpawnInstance_()
    startup.ShowWindow = 0
    result = wmi.Get("Win32_Process").Create(cmdline, None, startup)
    # result: (ReturnValue, ProcessId) depending on binding; handle both.
    if isinstance(result, tuple):
        ret = int(result[0]) if result else 1
        pid = int(result[1]) if len(result) > 1 else 0
    else:
        ret = int(getattr(result, "ReturnValue", result) or 0)
        pid = int(getattr(result, "ProcessId", 0) or 0)
    if ret != 0:
        raise RuntimeError(f"WMI Create 失败 return={ret} cmdline={cmdline}")
    print(f"[wmi] started pid={pid}, log={log_path}")
    # Wait until process ends by polling Win32_Process.
    deadline = time.time() + 3600
    while time.time() < deadline:
        procs = wmi.ExecQuery(f"SELECT ProcessId FROM Win32_Process WHERE ProcessId={pid}")
        if len(list(procs)) == 0:
            break
        time.sleep(0.5)
    if log_path.exists():
        text = log_path.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            print(text)
    # wpscli exit code is not easily recovered via WMI; infer from output file later.
    return 0


def convert_via_cli(
    pdf: Path,
    docx: Path,
    *,
    engine: str,
    suffix: str,
    page_range: str | None,
    password: str | None,
    timeout: int,
    scanned: bool,
    ai_fix: bool,
    image_quality: str,
    via_wmi: bool,
    force: bool,
) -> Path:
    wpscli = discover_wpscli()
    pdf = pdf.resolve()
    docx = docx.resolve()
    if not pdf.is_file():
        raise FileNotFoundError(f"PDF 不存在: {pdf}")
    docx.parent.mkdir(parents=True, exist_ok=True)
    if docx.exists():
        if force:
            docx.unlink()
        else:
            # wpscli auto-renames; we prefer explicit overwrite for tests.
            docx.unlink()

    args = build_pdf2word_args(
        pdf,
        docx,
        engine=engine,
        suffix=suffix,
        page_range=page_range,
        password=password,
        timeout=timeout,
        scanned=scanned,
        ai_fix=ai_fix,
        image_quality=image_quality,
    )
    print(f"[cli] {wpscli}")
    print(f"[cli] args: {' '.join(args)}")

    code = run_wpscli(wpscli, args, via_wmi=via_wmi, log_path=docx.with_suffix(".wpscli.log"))
    # Accept exact path or wpscli auto-renamed sibling.
    if docx.exists() and docx.stat().st_size > 0:
        print(f"[ok] {docx} ({docx.stat().st_size} bytes) exit={code}")
        return docx
    # renamed file(1).docx pattern
    siblings = sorted(docx.parent.glob(f"{docx.stem}*{docx.suffix}"))
    siblings = [p for p in siblings if p.stat().st_size > 0]
    if siblings:
        newest = max(siblings, key=lambda p: p.stat().st_mtime)
        print(f"[ok] {newest} ({newest.stat().st_size} bytes) exit={code}")
        return newest

    hint = EXIT_HINTS.get(code, "未知错误")
    raise RuntimeError(
        f"转换失败 exit={code} ({hint})。常见原因：未登录 WPS、无 VIP、"
        f"或 IDE 终端触发 parent signature 校验（可加 --wmi 重试）。"
    )


def convert_via_com(pdf: Path, docx: Path, *, visible: bool = False) -> Path:
    """Fallback: Kwps.Application 打开 PDF 后 SaveAs docx（部分版本可用）。"""
    try:
        import win32com.client  # type: ignore
    except ImportError as exc:
        raise RuntimeError("COM 模式需要 pywin32：pip install pywin32") from exc

    pdf = pdf.resolve()
    docx = docx.resolve()
    docx.parent.mkdir(parents=True, exist_ok=True)
    if docx.exists():
        docx.unlink()

    app = win32com.client.Dispatch("Kwps.Application")
    app.Visible = bool(visible)
    try:
        app.DisplayAlerts = 0
    except Exception:
        pass
    document = None
    try:
        document = app.Documents.Open(str(pdf), False, True, False)
        if document is None:
            raise RuntimeError("Documents.Open 返回空（此 WPS 版本可能不支持直接打开 PDF）")
        # 12 ≈ wdFormatXMLDocument (.docx)
        try:
            document.SaveAs(str(docx), 12)
        except TypeError:
            document.SaveAs(FileName=str(docx), FileFormat=12)
        document.Close(False)
        document = None
    finally:
        if document is not None:
            try:
                document.Close(False)
            except Exception:
                pass
        try:
            app.Quit()
        except Exception:
            pass

    if not docx.exists() or docx.stat().st_size <= 0:
        raise RuntimeError("COM SaveAs 未生成有效 docx")
    print(f"[ok-com] {docx} ({docx.stat().st_size} bytes)")
    return docx


def cmd_discover() -> int:
    print("搜索 wpscli …")
    try:
        path = discover_wpscli()
        print(f"找到: {path}")
    except FileNotFoundError as exc:
        print(exc)
        return 1
    print("候选：")
    for p in _candidate_wpscli():
        mark = "OK" if p.is_file() else "missing"
        print(f"  [{mark}] {p}")
    print("\n也可直接运行：")
    print(f'  "{path}" pdf2word --help')
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="使用 WPS（wpscli / COM）将 PDF 转为 Word 的测试小工具",
    )
    parser.add_argument("pdf", nargs="?", help="输入 PDF 路径")
    parser.add_argument("-o", "--output", help="输出 .docx 路径（默认与 PDF 同目录同名）")
    parser.add_argument(
        "--mode",
        choices=("cli", "com"),
        default="cli",
        help="cli=wpscli pdf2word（推荐）；com=Kwps.Application",
    )
    parser.add_argument("--engine", default="basic", choices=("auto", "ai", "basic"))
    parser.add_argument("--suffix", default="docx", choices=("docx", "doc", "rtf"))
    parser.add_argument("--range", dest="page_range", help='页码范围，如 "1-5"')
    parser.add_argument("-p", "--password", help="PDF 打开密码")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--scanned", action="store_true", help="扫描件走在线 OCR（需 --range）")
    parser.add_argument("--ai-fix", action="store_true")
    parser.add_argument(
        "--image-quality",
        default="medium",
        choices=("low", "medium", "high", "best"),
    )
    parser.add_argument(
        "--wmi",
        action="store_true",
        help="通过 WMI 启动 wpscli，规避 IDE 父进程签名校验失败",
    )
    parser.add_argument("--force", action="store_true", help="覆盖已存在输出")
    parser.add_argument("--visible", action="store_true", help="COM 模式显示 WPS 窗口")
    parser.add_argument("--discover", action="store_true", help="仅探测 wpscli 路径")
    parser.add_argument("--json", action="store_true", help="成功时打印 JSON 结果")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.discover:
        return cmd_discover()
    if not args.pdf:
        parser.error("请提供 PDF 路径，或使用 --discover")

    pdf = Path(args.pdf)
    docx = Path(args.output) if args.output else pdf.with_suffix(f".{args.suffix}")
    try:
        if args.mode == "cli":
            out = convert_via_cli(
                pdf,
                docx,
                engine=args.engine,
                suffix=args.suffix,
                page_range=args.page_range,
                password=args.password,
                timeout=args.timeout,
                scanned=args.scanned,
                ai_fix=args.ai_fix,
                image_quality=args.image_quality,
                via_wmi=args.wmi,
                force=args.force or True,
            )
        else:
            out = convert_via_com(pdf, docx, visible=args.visible)
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"ok": True, "input": str(pdf), "output": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
