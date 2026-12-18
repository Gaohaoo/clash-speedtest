"""绿色版（PyInstaller）桌面入口：免控制台启动、进程内运行服务、快捷方式管理。"""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import APP_DIR, DEFAULT_CONFIG_PATH, IS_FROZEN, load_config  # noqa: E402

CFG = load_config(DEFAULT_CONFIG_PATH)
HEALTH_URL = f"http://{CFG.server.host}:{CFG.server.port}/api/health"
WEB_URL = f"http://{CFG.server.host}:{CFG.server.port}"
START_TIMEOUT_SEC = 8.0


def is_running() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _open_browser_when_ready() -> None:
    deadline = time.monotonic() + START_TIMEOUT_SEC
    while time.monotonic() < deadline:
        if is_running():
            webbrowser.open(WEB_URL)
            return
        time.sleep(0.2)


def _setup_logging() -> None:
    log_path = APP_DIR / "server.log"
    try:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            handlers=[logging.FileHandler(log_path, encoding="utf-8")],
        )
    except OSError:
        logging.basicConfig(level=logging.INFO)


def _create_shortcut(lnk_path: Path, target: str, arguments: str) -> None:
    ps_script = (
        f"$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{lnk_path}'); "
        f"$s.TargetPath = '{target}'; "
        f"$s.Arguments = '{arguments}'; "
        f"$s.WorkingDirectory = '{Path(target).parent}'; "
        f"$s.Save()"
    )
    kwargs: dict = {"check": True, "capture_output": True, "text": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], **kwargs)


def setup_shortcuts() -> None:
    desktop = Path.home() / "Desktop"
    startup = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    if IS_FROZEN:
        target, args = sys.executable, "--no-browser"
    else:
        target = sys.executable.replace("python.exe", "pythonw.exe")
        args = f'"{PROJECT_ROOT / "scripts" / "launch.py"}" --no-browser'
    _create_shortcut(desktop / "Clash节点测速.lnk", target, "")
    _create_shortcut(startup / "ClashSpeedtest.lnk", target, args)


def stop_server() -> bool:
    if not is_running():
        return False
    if not IS_FROZEN:
        return False
    kwargs: dict = {"capture_output": True, "text": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    result = subprocess.run(
        ["taskkill", "/F", "/IM", Path(sys.executable).name, "/FI", f"PID ne {os.getpid()}"],
        **kwargs,
    )
    return result.returncode == 0


def run_server(open_browser: bool) -> None:
    import uvicorn

    from src.server import app

    _setup_logging()
    if open_browser:
        threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    config = uvicorn.Config(
        app,
        host=CFG.server.host,
        port=CFG.server.port,
        log_config=None,
        access_log=False,
    )
    uvicorn.Server(config).run()


def main() -> None:
    parser = argparse.ArgumentParser(description="Clash 订阅节点测速（绿色版）")
    parser.add_argument("--no-browser", action="store_true", help="后台运行，不自动打开浏览器")
    parser.add_argument("--setup", action="store_true", help="创建桌面快捷方式和开机自启动")
    parser.add_argument("--stop", action="store_true", help="停止后台测速服务")
    args = parser.parse_args()

    if args.setup:
        setup_shortcuts()
        webbrowser.open(WEB_URL)
        return
    if args.stop:
        stop_server()
        return
    if is_running():
        if not args.no_browser:
            webbrowser.open(WEB_URL)
        return
    run_server(open_browser=not args.no_browser)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback

        try:
            (APP_DIR / "startup_error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise
