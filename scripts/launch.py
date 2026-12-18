"""智能启动器：检测服务状态，未运行则后台启动，已在运行则直接打开网页。"""

import argparse
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HEALTH_URL = "http://127.0.0.1:8766/api/health"
WEB_URL = "http://127.0.0.1:8766"
LOG_PATH = PROJECT_ROOT / "server.log"
START_TIMEOUT_SEC = 8.0


def is_running() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=1.5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def start_server() -> None:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    with LOG_PATH.open("a", encoding="utf-8") as log_file:
        subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "src.server:app", "--host", "127.0.0.1", "--port", "8766"],
            cwd=str(PROJECT_ROOT),
            stdout=log_file,
            stderr=log_file,
            creationflags=creationflags,
            env=env,
        )
    deadline = time.monotonic() + START_TIMEOUT_SEC
    while time.monotonic() < deadline:
        if is_running():
            return
        time.sleep(0.25)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true", help="开机自启动模式：仅启动服务")
    args = parser.parse_args()

    if not is_running():
        start_server()
    if not args.no_browser:
        webbrowser.open(WEB_URL)


if __name__ == "__main__":
    main()
