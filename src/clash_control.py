"""通过命名管道控制运行中的 Clash Verge / mihomo 切换订阅与节点。"""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from src.kernel import resolve_profile_network_config, sanitize_dns_config
from src.yaml_utils import dump_clash_yaml

logger = logging.getLogger(__name__)

PIPE_DIR = r"\\.\pipe\\"
PIPE_PREFIX = "verge-mihomo-"
RUNTIME_CONFIG_NAME = "clash-verge.yaml"
BACKUP_SUFFIX = ".bak_speedtest"


class ClashControlError(Exception):
    """切换 Clash 订阅或节点失败。"""


def find_mihomo_pipe(pipe_dir: Path | str = PIPE_DIR) -> str | None:
    """查找正在运行的 verge-mihomo 命名管道。"""
    try:
        for name in os.listdir(str(pipe_dir)):
            if name.startswith(PIPE_PREFIX):
                return os.path.join(str(pipe_dir), name)
    except OSError as exc:
        logger.debug("读取命名管道目录失败: %s", exc)
    return None


def call_mihomo_api(
    method: str, path: str, body: dict[str, Any] | None = None, pipe: str | None = None
) -> tuple[int, dict[str, Any]]:
    """通过 Windows 命名管道向运行中的 mihomo 发送 HTTP 请求。"""
    pipe_path = pipe or find_mihomo_pipe()
    if not pipe_path:
        raise ClashControlError("未找到运行中的 Clash Verge mihomo 管道，请确认 Clash 已启动")
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [
        f"{method} {path} HTTP/1.1",
        "Host: localhost",
        "Authorization: Bearer set-your-secret",
        "Connection: close",
    ]
    if payload:
        headers += [f"Content-Length: {len(payload)}", "Content-Type: application/json"]
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload
    try:
        with open(pipe_path, "r+b", buffering=0) as f:
            f.write(raw)
            chunks = []
            while data := f.read(65536):
                chunks.append(data)
    except OSError as exc:
        raise ClashControlError(f"连接 mihomo 管道失败: {exc}") from exc
    return _parse_http_response(b"".join(chunks))


def _decode_chunked(body: bytes) -> bytes:
    """解码 HTTP Transfer-Encoding: chunked 响应体。"""
    result = bytearray()
    pos = 0
    while pos < len(body):
        line_end = body.find(b"\r\n", pos)
        if line_end == -1:
            break
        size_str = body[pos:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_str, 16)
        except ValueError:
            break
        if size == 0:
            break
        start = line_end + 2
        result.extend(body[start:start + size])
        pos = start + size + 2
    return bytes(result)


def _parse_http_response(raw: bytes) -> tuple[int, dict[str, Any]]:
    head, _, body = raw.partition(b"\r\n\r\n")
    first_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    parts = first_line.split(" ")
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 500
    if b"transfer-encoding: chunked" in head.lower():
        body = _decode_chunked(body)
    try:
        data = json.loads(body.decode("utf-8")) if body.strip() else {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("解析 mihomo 响应失败: %s", exc)
        data = {"raw": body.decode("utf-8", errors="replace")}
    return status, data


def write_yaml_atomic(path: Path, data: dict[str, Any]) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp_speedtest")
    tmp_path.write_text(dump_clash_yaml(data), encoding="utf-8")
    os.replace(tmp_path, path)


def _pick_group(groups: list[dict[str, Any]], node_name: str, profile_name: str) -> str:
    select_groups = [g for g in groups if g.get("type") == "select" and node_name in (g.get("proxies") or [])]
    if not select_groups:
        raise ClashControlError(f"节点「{node_name}」不在任何手动选择代理组中")
    for preferred in (profile_name, "GLOBAL"):
        match = next((g for g in select_groups if g.get("name") == preferred), None)
        if match:
            return str(match["name"])
    return str(select_groups[0]["name"])


def reload_profile_config(verge_dir: Path, meta: dict[str, Any], profile: dict[str, Any]) -> None:
    """将指定订阅的节点/代理组/规则合并进运行时配置并让 mihomo 热重载。"""
    profiles_dir = verge_dir / "profiles"
    sub_cfg = yaml.safe_load((profiles_dir / profile["file"]).read_text(encoding="utf-8")) or {}
    runtime_path = verge_dir / RUNTIME_CONFIG_NAME
    runtime = yaml.safe_load(runtime_path.read_text(encoding="utf-8")) or {}
    backup_path = runtime_path.with_name(runtime_path.name + BACKUP_SUFFIX)
    shutil.copy2(runtime_path, backup_path)
    for key in ("proxies", "proxy-groups", "rules"):
        if key in sub_cfg:
            runtime[key] = sub_cfg[key]
    profile_path = profiles_dir / profile["file"]
    net_cfg = resolve_profile_network_config(verge_dir, profile_path)
    for key in ("ipv6", "tcp-concurrent", "sniffer"):
        if key in net_cfg:
            runtime[key] = net_cfg[key]
    if isinstance(net_cfg.get("dns"), dict):
        runtime["dns"] = {**runtime.get("dns", {}), **sanitize_dns_config(net_cfg["dns"])}
    write_yaml_atomic(runtime_path, runtime)
    status, resp = call_mihomo_api("PUT", "/configs?force=true", {"path": str(runtime_path)})
    if status >= 400:
        shutil.copy2(backup_path, runtime_path)
        msg = str(resp.get("message", "")) if isinstance(resp, dict) else str(resp)
        if "SAFE_PATHS" in msg or "subpath of home directory" in msg:
            raise ClashControlError(
                "当前 Clash Verge 开启了「服务模式」，跨订阅切换受系统目录权限限制。"
                "请先在 Clash Verge 中激活目标订阅后再切换节点，或在 Verge 设置中关闭「服务模式」后重试"
                "（同一订阅内的节点可直接切换，不受影响）。"
            )
        raise ClashControlError(f"mihomo 重载订阅配置失败 ({status}): {resp}")
    meta["current"] = profile["uid"]


def _get_main_group_name(verge_dir: Path) -> str | None:
    """读取当前激活订阅中第一个手动选择组（主代理组）的名称。"""
    meta_path = verge_dir / "profiles.yaml"
    if not meta_path.exists():
        return None
    meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    profile = next((p for p in meta.get("items", []) if p.get("uid") == meta.get("current")), None)
    if not profile:
        return None
    sub_cfg = yaml.safe_load((verge_dir / "profiles" / profile["file"]).read_text(encoding="utf-8")) or {}
    group = next((g for g in sub_cfg.get("proxy-groups", []) if g.get("type") == "select"), None)
    return str(group["name"]) if group else None


def get_active_nodes(verge_dir: Path | None = None) -> set[str]:
    """获取当前模式下真正生效的主出口节点（排除应用分流子组与 GLOBAL 干扰）。"""
    _, cfg = call_mihomo_api("GET", "/configs")
    mode = str(cfg.get("mode", "rule")).lower() if isinstance(cfg, dict) else "rule"
    status, data = call_mihomo_api("GET", "/proxies")
    if status >= 400:
        raise ClashControlError(f"查询当前节点失败 ({status})")
    proxies = data.get("proxies") or {}
    target: dict[str, Any] | None = None
    if mode == "global":
        target = proxies.get("GLOBAL")
    elif verge_dir is not None:
        try:
            main_group = _get_main_group_name(verge_dir)
            target = proxies.get(main_group) if main_group else None
        except (OSError, yaml.YAMLError) as exc:
            logger.debug("读取主代理组失败: %s", exc)
    if target is None:
        target = next(
            (g for k, g in proxies.items() if k != "GLOBAL" and isinstance(g, dict) and g.get("type") == "Selector"),
            None,
        )
    if isinstance(target, dict) and target.get("now") and target.get("now") != "DIRECT":
        return {str(target["now"])}
    return set()


def switch_node(verge_dir: Path, profile_uid: str, node_name: str) -> dict[str, Any]:
    """切换 Clash 当前订阅（如需要）并将指定代理组切换到目标节点。"""
    meta_path = verge_dir / "profiles.yaml"
    if not meta_path.exists():
        raise ClashControlError("未找到 Clash Verge profiles.yaml")
    meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    profile = next((p for p in meta.get("items", []) if p.get("uid") == profile_uid), None)
    if not profile:
        raise ClashControlError(f"未找到订阅 ID: {profile_uid}")

    sub_cfg = yaml.safe_load((verge_dir / "profiles" / profile["file"]).read_text(encoding="utf-8")) or {}
    known_nodes = {str(p.get("name")) for p in (sub_cfg.get("proxies") or []) if isinstance(p, dict)}
    if node_name not in known_nodes:
        raise ClashControlError(
            f"节点「{node_name}」已不在最新订阅中（可能订阅更新后节点已下线或改名），请重新测速后再切换。"
        )

    switched = meta.get("current") != profile_uid
    if switched:
        reload_profile_config(verge_dir, meta, profile)

    group_name = _pick_group(sub_cfg.get("proxy-groups", []), node_name, str(profile.get("name") or ""))
    status, resp = call_mihomo_api("PUT", f"/proxies/{quote(group_name, safe='')}", {"name": node_name})
    if status >= 400:
        raise ClashControlError(f"切换节点失败 ({status}): {resp}")

    selected = [s for s in (profile.get("selected") or []) if s.get("name") != group_name]
    selected.append({"name": group_name, "now": node_name})
    profile["selected"] = selected
    write_yaml_atomic(meta_path, meta)
    return {"profile_uid": profile_uid, "group": group_name, "node": node_name, "switched_profile": switched}
