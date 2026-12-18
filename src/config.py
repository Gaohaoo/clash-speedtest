"""应用配置加载与数据模型。"""

from __future__ import annotations

import logging
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIRST_BYTE_TIMEOUT_SEC = 5.0


def resolve_app_paths(bundle_dir: Path, exe_dir: Path, frozen: bool) -> tuple[Path, Path]:
    """解析配置文件与静态资源目录；绿色版优先使用 exe 同级的外置配置。"""
    if not frozen:
        return PROJECT_ROOT / "config.yaml", PROJECT_ROOT / "static"
    external_cfg = exe_dir / "config.yaml"
    bundled_cfg = bundle_dir / "config.yaml"
    if not external_cfg.exists() and bundled_cfg.exists():
        try:
            shutil.copy2(bundled_cfg, external_cfg)
        except OSError as exc:
            logger.warning("无法在 exe 目录释放默认配置，改用内置配置: %s", exc)
            return bundled_cfg, bundle_dir / "static"
    return external_cfg, bundle_dir / "static"


IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else PROJECT_ROOT
DEFAULT_CONFIG_PATH, STATIC_DIR = resolve_app_paths(BUNDLE_DIR, APP_DIR, IS_FROZEN)


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    open_browser: bool


@dataclass(frozen=True)
class KernelConfig:
    binary_candidates: tuple[str, ...]
    verge_appdata_dir: str
    base_port: int
    api_port: int
    startup_timeout_sec: float
    delay_test_url: str
    delay_timeout_ms: int


@dataclass(frozen=True)
class SpeedProfile:
    name: str
    label: str = ""
    max_bytes: int = 3145728
    max_duration_sec: float = 4.0


@dataclass(frozen=True)
class SpeedtestConfig:
    default_profile: str
    max_concurrency: int
    first_byte_timeout_sec: float
    profiles: dict[str, SpeedProfile]
    download_urls: tuple[str, ...]
    chunk_size: int


@dataclass(frozen=True)
class AppConfig:
    server: ServerConfig
    kernel: KernelConfig
    speedtest: SpeedtestConfig


def _parse_profiles(raw_profiles: dict) -> dict[str, SpeedProfile]:
    return {
        name: SpeedProfile(
            name=name,
            label=str(item["label"]),
            max_bytes=int(item["max_bytes"]),
            max_duration_sec=float(item["max_duration_sec"]),
        )
        for name, item in raw_profiles.items()
    }


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """从 YAML 文件加载配置。"""
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    srv = raw["server"]
    krn = raw["kernel"]
    spd = raw["speedtest"]
    first_byte_timeout = float(spd.get("first_byte_timeout_sec", DEFAULT_FIRST_BYTE_TIMEOUT_SEC))
    if first_byte_timeout <= 0:
        raise ValueError(f"speedtest.first_byte_timeout_sec 必须为正数，当前值: {first_byte_timeout}")
    return AppConfig(
        server=ServerConfig(
            host=str(srv["host"]),
            port=int(srv["port"]),
            open_browser=bool(srv["open_browser"]),
        ),
        kernel=KernelConfig(
            binary_candidates=tuple(krn["binary_candidates"]),
            verge_appdata_dir=str(krn["verge_appdata_dir"]),
            base_port=int(krn["base_port"]),
            api_port=int(krn["api_port"]),
            startup_timeout_sec=float(krn["startup_timeout_sec"]),
            delay_test_url=str(krn["delay_test_url"]),
            delay_timeout_ms=int(krn["delay_timeout_ms"]),
        ),
        speedtest=SpeedtestConfig(
            default_profile=str(spd["default_profile"]),
            max_concurrency=int(spd["max_concurrency"]),
            first_byte_timeout_sec=first_byte_timeout,
            profiles=_parse_profiles(spd["profiles"]),
            download_urls=tuple(spd["download_urls"]),
            chunk_size=int(spd["chunk_size"]),
        ),
    )
