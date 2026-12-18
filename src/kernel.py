"""mihomo 内核生命周期与多端口配置生成。"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

from src.config import KernelConfig
from src.subscription import NodeInfo
from src.yaml_utils import dump_clash_yaml

logger = logging.getLogger(__name__)

GEO_FILES = ("Country.mmdb", "ASN.mmdb", "geoip.dat", "geosite.dat")
MAX_PORT_SCAN = 1024


def _is_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def allocate_ports(count: int, base_port: int, api_port: int) -> tuple[int, list[int]]:
    """为测速节点和 API 分配互不冲突的空闲本地端口，避免多任务或节点过多时撞端口。"""
    node_ports: list[int] = []
    port = base_port
    scanned = 0
    while len(node_ports) < count and scanned < MAX_PORT_SCAN:
        if port != api_port and _is_port_free(port):
            node_ports.append(port)
        port += 1
        scanned += 1
    if len(node_ports) < count:
        raise RuntimeError(f"可用本地端口不足，需要 {count} 个，仅找到 {len(node_ports)} 个")
    chosen_api = api_port if api_port not in node_ports and _is_port_free(api_port) else port
    while chosen_api in node_ports or not _is_port_free(chosen_api):
        chosen_api += 1
        if chosen_api - base_port > MAX_PORT_SCAN * 2:
            raise RuntimeError("未找到可用的 API 监听端口")
    return chosen_api, node_ports


MIHOMO_EXE_NAMES = ("verge-mihomo.exe", "verge-mihomo-alpha.exe")
SKIP_SEARCH_DIRS = {"windows", "programdata", "$recycle.bin", "system volume information", "node_modules", "users"}


def _default_search_roots() -> list[Path]:
    roots = [Path(f"{drive}:/") for drive in "CDEFGHIJ" if Path(f"{drive}:/").exists()]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Programs")
    return roots


def _search_mihomo_in_dir(directory: Path, depth: int) -> Path | None:
    if depth <= 0 or not directory.is_dir():
        return None
    try:
        for exe_name in MIHOMO_EXE_NAMES:
            exe = directory / exe_name
            if exe.is_file():
                return exe
        for child in directory.iterdir():
            if not child.is_dir() or child.name.lower() in SKIP_SEARCH_DIRS:
                continue
            name_lower = child.name.lower()
            if any(k in name_lower for k in ("clash", "verge")):
                found = _search_mihomo_in_dir(child, 1)
            elif depth >= 2 and name_lower in ("tools", "apps", "software", "portable", "programs"):
                found = _search_mihomo_in_dir(child, 1)
            else:
                continue
            if found:
                return found
    except OSError:
        return None
    return None


def find_mihomo_binary(
    candidates: list[str] | tuple[str, ...],
    search_roots: list[Path] | None = None,
) -> Path | None:
    """优先按候选路径查找；不存在时在常见安装目录浅层自动搜索。"""
    for item in candidates:
        path = Path(item)
        if path.is_file():
            return path
    for root in (search_roots if search_roots is not None else _default_search_roots()):
        found = _search_mihomo_in_dir(root, depth=2)
        if found:
            logger.info("自动发现 mihomo 内核: %s", found)
            return found
    return None


NETWORK_KEYS = ("dns", "ipv6", "tcp-concurrent", "sniffer")


def _pick_network_fields(data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    return {k: copy.deepcopy(data[k]) for k in NETWORK_KEYS if k in data}


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("读取配置 %s 失败: %s", path, exc)
        return {}


def _merge_network_fields(base: dict[str, Any], override: dict[str, Any]) -> None:
    for key, value in _pick_network_fields(override).items():
        if key == "dns" and isinstance(value, dict) and isinstance(base.get("dns"), dict):
            base["dns"] = {**base["dns"], **value}
        else:
            base[key] = value


def resolve_profile_network_config(verge_dir: Path, profile_path: Path | None = None) -> dict[str, Any]:
    """按 主运行时配置 < 被测订阅配置 < Verge Merge 配置 的优先级合并网络设置。"""
    merged = _pick_network_fields(_load_yaml_dict(verge_dir / "clash-verge.yaml"))
    if profile_path is None:
        return merged
    _merge_network_fields(merged, _load_yaml_dict(profile_path))
    meta = _load_yaml_dict(verge_dir / "profiles.yaml")
    item = next((i for i in meta.get("items", []) if i.get("file") == profile_path.name), None)
    merge_uid = (item.get("option") or {}).get("merge") if item else None
    if merge_uid:
        merge_data = _load_yaml_dict(verge_dir / "profiles" / f"{merge_uid}.yaml")
        _merge_network_fields(merged, merge_data)
    return merged


def sanitize_dns_config(dns_cfg: dict[str, Any]) -> dict[str, Any]:
    """清理 DNS 中指向代理组的 #引用（保留内置 #DIRECT），避免引用不存在的代理组。"""
    cleaned = copy.deepcopy(dns_cfg)
    for field in ("nameserver", "fallback"):
        if isinstance(cleaned.get(field), list):
            cleaned[field] = [
                item.split("#", 1)[0] if isinstance(item, str) and not item.endswith("#DIRECT") else item
                for item in cleaned[field]
            ]
    return cleaned


def _inherit_network_settings(cfg: dict[str, Any], runtime_config: dict[str, Any] | None) -> None:
    """继承主配置的 DNS/IPv6/嗅探设置，避免机场专用 DNS 策略丢失导致节点解析失败。"""
    if not runtime_config:
        return
    for key in ("ipv6", "tcp-concurrent", "sniffer"):
        if key in runtime_config:
            cfg[key] = runtime_config[key]
    if isinstance(runtime_config.get("dns"), dict):
        cfg["dns"] = sanitize_dns_config(runtime_config["dns"])


def build_speedtest_config(
    nodes: list[NodeInfo],
    api_port: int,
    base_port: int,
    runtime_config: dict[str, Any] | None = None,
    node_ports: list[int] | None = None,
) -> dict[str, Any]:
    """为每个节点生成独立的 mixed listener，实现并发测速互不干扰。"""
    ports = node_ports or [base_port + idx for idx in range(len(nodes))]
    listeners = [
        {
            "name": f"speedtest-{idx}",
            "type": "mixed",
            "listen": "127.0.0.1",
            "port": ports[idx],
            "proxy": node.name,
        }
        for idx, node in enumerate(nodes)
    ]
    cfg: dict[str, Any] = {
        "log-level": "info",
        "external-controller": f"127.0.0.1:{api_port}",
        "allow-lan": False,
        "mode": "rule",
        "dns": {"enable": True, "nameserver": ["https://223.5.5.5/dns-query", "https://doh.pub/dns-query"]},
        "proxies": [node.raw for node in nodes],
        "listeners": listeners,
        "rules": ["MATCH,DIRECT"],
    }
    _inherit_network_settings(cfg, runtime_config)
    return cfg


class MihomoRunner:
    """独立临时 mihomo 进程管理器，不干扰正在运行的 Clash 客户端。"""

    def __init__(self, binary: Path, resource_dir: Path, config: KernelConfig) -> None:
        self._binary = binary
        self._resource_dir = resource_dir
        self._config = config
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._api_port = config.api_port
        self._node_ports: list[int] = []

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self._api_port}"

    @property
    def node_ports(self) -> list[int]:
        return list(self._node_ports)

    def _copy_resources(self, work_dir: Path) -> None:
        for name in GEO_FILES:
            src = self._resource_dir / name
            if src.exists():
                shutil.copy2(src, work_dir / name)

    async def __aenter__(self) -> "MihomoRunner":
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="clash_speedtest_")
        work_dir = Path(self._tmp_dir.name)
        self._copy_resources(work_dir)
        return self

    def _load_runtime_config(self, profile_path: Path | None = None) -> dict[str, Any]:
        if profile_path is not None:
            return resolve_profile_network_config(self._resource_dir, profile_path)
        return _load_yaml_dict(self._resource_dir / "clash-verge.yaml")

    @staticmethod
    def _hidden_process_kwargs() -> dict[str, Any]:
        """Windows 下隐藏子进程控制台窗口，避免测速时弹出黑框。"""
        if os.name != "nt":
            return {}
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            "startupinfo": startupinfo,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        }

    async def start(self, nodes: list[NodeInfo], profile_path: Path | None = None) -> None:
        if self._tmp_dir is None:
            raise RuntimeError("MihomoRunner 必须在 async with 上下文中使用")
        work_dir = Path(self._tmp_dir.name)
        runtime_cfg = self._load_runtime_config(profile_path)
        api_port, node_ports = allocate_ports(len(nodes), self._config.base_port, self._config.api_port)
        self._api_port = api_port
        self._node_ports = node_ports
        cfg = build_speedtest_config(nodes, api_port, self._config.base_port, runtime_cfg, node_ports)
        cfg_path = work_dir / "speedtest.yaml"
        cfg_path.write_text(dump_clash_yaml(cfg), encoding="utf-8")

        self._process = await asyncio.create_subprocess_exec(
            str(self._binary), "-d", str(work_dir), "-f", str(cfg_path),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            **self._hidden_process_kwargs(),
        )
        await self._wait_ready()

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + self._config.startup_timeout_sec
        async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
            while time.monotonic() < deadline:
                if self._process and self._process.returncode is not None:
                    raise RuntimeError(f"mihomo 启动失败，退出码: {self._process.returncode}")
                try:
                    resp = await client.get(f"{self.api_base}/version")
                    if resp.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
        raise RuntimeError("mihomo 内核启动超时")

    async def measure_delay(self, node_name: str, client: httpx.AsyncClient) -> int | None:
        """通过 mihomo API 测试单个节点延迟（毫秒）。"""
        encoded_name = quote(node_name, safe="")
        url = f"{self.api_base}/proxies/{encoded_name}/delay"
        try:
            resp = await client.get(
                url,
                params={"url": self._config.delay_test_url, "timeout": self._config.delay_timeout_ms},
            )
            if resp.status_code == 200:
                return int(resp.json().get("delay", 0))
            logger.debug("节点 %s 延迟测试返回 HTTP %s", node_name, resp.status_code)
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("节点 %s 延迟测试失败: %s", node_name, exc)
        return None

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None
