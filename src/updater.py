"""Clash Verge 订阅在线更新：拉取、校验、备份、更新流量信息并热重载。"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

from src.clash_control import BACKUP_SUFFIX, ClashControlError, reload_profile_config, write_yaml_atomic
from src.subscription import CLASH_USER_AGENT, FETCH_TIMEOUT_SEC, SubscriptionError, parse_subscription_text


def _parse_userinfo(header: str) -> dict[str, int]:
    """解析 subscription-userinfo 响应头 (upload=..; download=..; total=..; expire=..)。"""
    result: dict[str, int] = {}
    for part in header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and value.strip().isdigit():
            result[key.strip()] = int(value.strip())
    return result


def _validate_subscription_content(text: str) -> int:
    """校验拉取内容（Clash YAML 或 Base64 URI），返回节点数。"""
    return len(parse_subscription_text(text))


async def _download_subscription(url: str) -> tuple[str, dict[str, int]]:
    headers = {"User-Agent": CLASH_USER_AGENT}
    try:
        async with httpx.AsyncClient(headers=headers, timeout=FETCH_TIMEOUT_SEC, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise SubscriptionError(f"拉取订阅失败: {exc}") from exc
    userinfo = _parse_userinfo(resp.headers.get("subscription-userinfo", ""))
    return resp.text, userinfo


def _save_profile(verge_dir: Path, meta_path: Path, meta: dict[str, Any], profile: dict[str, Any], text: str, userinfo: dict[str, int]) -> None:
    profile_path = verge_dir / "profiles" / profile["file"]
    shutil.copy2(profile_path, profile_path.with_name(profile_path.name + BACKUP_SUFFIX))
    profile_path.write_text(text, encoding="utf-8")
    if userinfo:
        profile["extra"] = userinfo
    profile["updated"] = int(time.time())
    write_yaml_atomic(meta_path, meta)


async def update_profile(verge_dir: Path, uid: str) -> dict[str, Any]:
    """更新指定订阅；若该订阅正在使用，则同步热重载 mihomo。"""
    meta_path = verge_dir / "profiles.yaml"
    if not meta_path.exists():
        raise SubscriptionError("未找到 Clash Verge profiles.yaml")
    meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    profile = next((p for p in meta.get("items", []) if p.get("uid") == uid), None)
    if not profile or not profile.get("url"):
        raise SubscriptionError(f"未找到订阅 {uid} 或其订阅链接为空")

    text, userinfo = await _download_subscription(profile["url"])
    node_count = _validate_subscription_content(text)
    _save_profile(verge_dir, meta_path, meta, profile, text, userinfo)

    reloaded = meta.get("current") == uid
    warning = ""
    if reloaded:
        try:
            reload_profile_config(verge_dir, meta, profile)
            write_yaml_atomic(meta_path, meta)
        except ClashControlError as exc:
            reloaded = False
            warning = f"订阅已保存，但 Clash 热重载失败（{exc}）。请在 Clash Verge 中手动刷新订阅或重启核心。"

    extra = profile.get("extra") or {}
    return {
        "uid": uid,
        "name": profile.get("name") or uid,
        "node_count": node_count,
        "used_bytes": int(extra.get("upload", 0)) + int(extra.get("download", 0)),
        "total_bytes": int(extra.get("total", 0)),
        "expire": int(extra.get("expire", 0)),
        "reloaded": reloaded,
        "warning": warning,
    }
