"""Clash 订阅获取与解析。"""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
import yaml

logger = logging.getLogger(__name__)

CLASH_USER_AGENT = "mihomo/v1.19.33"
BUILTIN_PROXY_NAMES = {"DIRECT", "REJECT", "REJECT-DROP", "COMPATIBLE", "PASS"}
GROUP_TYPES = {"selector", "url-test", "fallback", "load-balance", "relay"}
FETCH_TIMEOUT_SEC = 15.0


class SubscriptionError(Exception):
    """订阅拉取或解析失败。"""


@dataclass(frozen=True)
class NodeInfo:
    name: str
    type: str
    server: str
    port: int
    raw: dict[str, Any]


def _decode_base64_if_needed(text: str) -> str:
    stripped = text.strip()
    if "://" in stripped or stripped.startswith("proxies:"):
        return stripped
    try:
        decoded = base64.b64decode(stripped + "===", validate=False).decode("utf-8")
        return decoded
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return stripped


def _unique_name(name: str, seen: set[str]) -> str:
    if name not in seen:
        seen.add(name)
        return name
    idx = 2
    while f"{name} ({idx})" in seen:
        idx += 1
    final = f"{name} ({idx})"
    seen.add(final)
    return final


def _parse_clash_dict(data: dict[str, Any]) -> list[NodeInfo]:
    nodes: list[NodeInfo] = []
    seen: set[str] = set()
    for item in data.get("proxies") or []:
        if not isinstance(item, dict):
            continue
        original_name = str(item.get("name", ""))
        ptype = str(item.get("type", "")).lower()
        if not original_name.strip() or original_name.upper() in BUILTIN_PROXY_NAMES or ptype in GROUP_TYPES:
            continue
        clean_name = _unique_name(original_name, seen)
        raw = dict(item)
        raw["name"] = clean_name
        nodes.append(
            NodeInfo(
                name=clean_name,
                type=ptype,
                server=str(item.get("server", "")),
                port=int(item.get("port", 0)),
                raw=raw,
            )
        )
    return nodes


def _parse_uri_lines(text: str) -> list[NodeInfo]:
    """解析 ss:// 和 vmess:// 等 base64 订阅链接。"""
    import json

    nodes: list[NodeInfo] = []
    seen: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or "://" not in line:
            continue
        scheme, rest = line.split("://", 1)
        name = unquote(rest.split("#", 1)[1]) if "#" in rest else f"{scheme}-{len(nodes) + 1}"
        clean_name = _unique_name(name, seen)
        try:
            if scheme == "ss":
                userinfo = base64.b64decode(rest.split("@")[0] + "==").decode()
                method, password = userinfo.split(":", 1)
                host_port = rest.split("@")[1].split("#")[0].split("?")[0]
                host, port = host_port.rsplit(":", 1)
                raw = {"name": clean_name, "type": "ss", "server": host, "port": int(port),
                       "cipher": method, "password": password}
            elif scheme == "vmess":
                payload = json.loads(base64.b64decode(rest.split("#")[0] + "=="))
                raw = {"name": clean_name, "type": "vmess", "server": payload["add"],
                       "port": int(payload["port"]), "uuid": payload["id"],
                       "alterId": int(payload.get("aid", 0)), "cipher": payload.get("scy", "auto")}
            else:
                parsed = urlparse(line)
                raw = {"name": clean_name, "type": scheme, "server": parsed.hostname,
                       "port": parsed.port, "password": parsed.password, "uuid": parsed.username}
        except (ValueError, KeyError, binascii.Error) as exc:
            logger.warning("跳过无法解析的节点 %s: %s", clean_name, exc)
            continue
        nodes.append(NodeInfo(clean_name, str(raw["type"]), str(raw["server"]), int(raw["port"]), raw))
    return nodes


def parse_subscription_text(text: str) -> list[NodeInfo]:
    """解析订阅文本（支持 Clash YAML 或 Base64 订阅）。"""
    decoded = _decode_base64_if_needed(text)
    try:
        data = yaml.safe_load(decoded)
    except yaml.YAMLError:
        data = None
    if isinstance(data, dict) and "proxies" in data:
        nodes = _parse_clash_dict(data)
        if nodes:
            return nodes
    nodes = _parse_uri_lines(decoded)
    if not nodes:
        raise SubscriptionError("未能从订阅中解析出有效代理节点")
    return nodes


async def fetch_subscription_from_url(url: str) -> list[NodeInfo]:
    """从订阅链接拉取配置（使用 mihomo UA 以获取 Clash 格式）。"""
    headers = {"User-Agent": CLASH_USER_AGENT}
    try:
        async with httpx.AsyncClient(headers=headers, timeout=FETCH_TIMEOUT_SEC, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return parse_subscription_text(resp.text)
    except (httpx.HTTPError, SubscriptionError) as exc:
        raise SubscriptionError(f"订阅拉取失败: {exc}") from exc


SUBSCRIPTION_TYPES = {"remote", "local"}


def list_verge_profiles(verge_dir: Path) -> list[dict[str, Any]]:
    """读取 Clash Verge Rev 订阅列表（排除 merge/rules/script 等增强配置）。"""
    meta_file = verge_dir / "profiles.yaml"
    if not meta_file.exists():
        return []
    with meta_file.open("r", encoding="utf-8") as f:
        meta = yaml.safe_load(f) or {}
    current = meta.get("current")
    result = []
    for item in meta.get("items") or []:
        uid = item.get("uid")
        ptype = item.get("type", "remote")
        if not uid or ptype not in SUBSCRIPTION_TYPES:
            continue
        file_path = verge_dir / "profiles" / (item.get("file") or f"{uid}.yaml")
        if not file_path.exists():
            continue
        extra = item.get("extra") or {}
        result.append({
            "uid": uid,
            "name": item.get("name") or uid,
            "type": ptype,
            "is_current": uid == current,
            "file_path": str(file_path),
            "used_bytes": int(extra.get("upload", 0)) + int(extra.get("download", 0)),
            "total_bytes": int(extra.get("total", 0)),
            "expire": int(extra.get("expire", 0)),
        })
    result.sort(key=lambda p: not p["is_current"])
    return result
