"""一键打包绿色免安装版（PyInstaller），输出到 ClashSpeedtest_Portable 目录。"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "ClashSpeedtest_Portable"
BUILD_DIR = PROJECT_ROOT / "build" / "pyinstaller"

HIDDEN_IMPORTS = [
    "uvicorn.logging",
    "uvicorn.lifespan.on",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "yaml",
    "httpx",
]

INSTALL_BAT = "@echo off\r\nchcp 65001 >nul\r\n\"%~dp0ClashSpeedtest.exe\" --setup\r\npause\r\n"
STOP_BAT = "@echo off\r\nchcp 65001 >nul\r\n\"%~dp0ClashSpeedtest.exe\" --stop\r\necho 测速服务已停止。\r\npause\r\n"
README_TXT = """Clash 订阅节点测速 - 绿色免安装版
====================================

1. 双击 ClashSpeedtest.exe：后台启动测速服务并自动打开浏览器（无黑窗口）。
2. 双击「一键安装（快捷方式+开机自启）.bat」：在桌面创建快捷方式，并加入开机自启动。
3. 双击「停止测速服务.bat」：停止后台运行的测速服务。
4. config.yaml 为外置配置，可修改端口、测速档位和下载源；修改后重启 exe 生效。
5. 整个文件夹可随意拷贝到其他 Windows 电脑使用，无需安装 Python 或下载任何依赖。
   （另一台电脑需已安装并运行 Clash Verge Rev）
"""


EXCLUDE_MODULES = [
    "matplotlib", "numpy", "tkinter", "_tkinter", "pytest", "_pytest",
    "IPython", "jedi", "parso", "pandas", "scipy", "PIL", "lxml",
    "zope", "sqlite3", "setuptools", "pkg_resources", "traitlets",
]

CONDA_DLLS = ("ffi.dll", "liblzma.dll", "libexpat.dll")


def _conda_dll_args() -> list[str]:
    conda_bin = Path(sys.executable).resolve().parent / "Library" / "bin"
    args: list[str] = []
    for name in CONDA_DLLS:
        dll = conda_bin / name
        if dll.is_file():
            args.extend(["--add-binary", f"{dll};."])
    return args


def _pyinstaller_args() -> list[str]:
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--windowed",
        "--name", "ClashSpeedtest",
        "--distpath", str(OUTPUT_DIR),
        "--workpath", str(BUILD_DIR / "work"),
        "--specpath", str(BUILD_DIR),
        "--paths", str(PROJECT_ROOT),
        "--add-data", f"{PROJECT_ROOT / 'static'};static",
        "--add-data", f"{PROJECT_ROOT / 'config.yaml'};.",
    ]
    for mod in HIDDEN_IMPORTS:
        args.extend(["--hidden-import", mod])
    for mod in EXCLUDE_MODULES:
        args.extend(["--exclude-module", mod])
    args.extend(_conda_dll_args())
    args.append(str(PROJECT_ROOT / "scripts" / "desktop_entry.py"))
    return args


def _write_companion_files() -> None:
    app_dir = OUTPUT_DIR / "ClashSpeedtest"
    shutil.copy2(PROJECT_ROOT / "config.yaml", app_dir / "config.yaml")
    (app_dir / "一键安装（快捷方式+开机自启）.bat").write_bytes(INSTALL_BAT.encode("utf-8"))
    (app_dir / "停止测速服务.bat").write_bytes(STOP_BAT.encode("utf-8"))
    (app_dir / "使用说明.txt").write_bytes(README_TXT.encode("utf-8-sig"))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    subprocess.run(_pyinstaller_args(), cwd=str(PROJECT_ROOT), check=True)
    _write_companion_files()
    logging.info("绿色版已生成: %s", OUTPUT_DIR / "ClashSpeedtest")


if __name__ == "__main__":
    main()
