"""Clash 运行状态切换模块测试。"""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from src.clash_control import ClashControlError, find_mihomo_pipe, switch_node


@pytest.fixture()
def verge_fixture(tmp_path: Path) -> Path:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "sub_a.yaml").write_text(
        yaml.safe_dump({
            "proxies": [{"name": "节点A", "type": "ss", "server": "1.1.1.1", "port": 80}],
            "proxy-groups": [{"name": "订阅A", "type": "select", "proxies": ["节点A"]}],
            "rules": ["MATCH,订阅A"],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (profiles_dir / "sub_b.yaml").write_text(
        yaml.safe_dump({
            "proxies": [{"name": "节点B", "type": "ss", "server": "2.2.2.2", "port": 80}],
            "proxy-groups": [{"name": "订阅B", "type": "select", "proxies": ["节点B"]}],
            "rules": ["MATCH,订阅B"],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (tmp_path / "profiles.yaml").write_text(
        "current: sub_a\nitems:\n"
        "  - uid: sub_a\n    type: remote\n    name: 订阅A\n    file: sub_a.yaml\n"
        "  - uid: sub_b\n    type: remote\n    name: 订阅B\n    file: sub_b.yaml\n",
        encoding="utf-8",
    )
    (tmp_path / "clash-verge.yaml").write_text(
        yaml.safe_dump({
            "mixed-port": 7897,
            "external-controller-pipe": "pipe-name",
            "proxies": [{"name": "节点A", "type": "ss", "server": "1.1.1.1", "port": 80}],
            "proxy-groups": [{"name": "订阅A", "type": "select", "proxies": ["节点A"]}],
            "rules": ["MATCH,订阅A"],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    return tmp_path


def test_reload_profile_config_syncs_dns_and_sanitizes_group_refs(verge_fixture: Path) -> None:
    from src.clash_control import reload_profile_config

    sub_b_path = verge_fixture / "profiles" / "sub_b.yaml"
    sub_b = yaml.safe_load(sub_b_path.read_text(encoding="utf-8"))
    sub_b["ipv6"] = True
    sub_b["dns"] = {
        "enable": True,
        "nameserver": ["https://1.1.1.1/dns-query#旧主组"],
        "proxy-server-nameserver": ["https://223.5.5.5/dns-query#DIRECT"],
    }
    sub_b_path.write_text(yaml.safe_dump(sub_b, allow_unicode=True), encoding="utf-8")

    meta = yaml.safe_load((verge_fixture / "profiles.yaml").read_text(encoding="utf-8"))
    profile = next(p for p in meta["items"] if p["uid"] == "sub_b")
    with patch("src.clash_control.call_mihomo_api", return_value=(200, {})):
        reload_profile_config(verge_fixture, meta, profile)

    runtime = yaml.safe_load((verge_fixture / "clash-verge.yaml").read_text(encoding="utf-8"))
    assert runtime["ipv6"] is True
    assert runtime["dns"]["nameserver"] == ["https://1.1.1.1/dns-query"]
    assert runtime["dns"]["proxy-server-nameserver"] == ["https://223.5.5.5/dns-query#DIRECT"]


def test_switch_node_same_profile_updates_group_and_selected(verge_fixture: Path) -> None:
    calls: list[tuple] = []
    with patch("src.clash_control.call_mihomo_api", side_effect=lambda m, p, b=None: calls.append((m, p, b)) or (200, {})):
        info = switch_node(verge_fixture, "sub_a", "节点A")

    assert info["group"] == "订阅A"
    assert ("PUT", "/proxies/%E8%AE%A2%E9%98%85A", {"name": "节点A"}) in calls
    meta = yaml.safe_load((verge_fixture / "profiles.yaml").read_text(encoding="utf-8"))
    assert meta["items"][0]["selected"] == [{"name": "订阅A", "now": "节点A"}]


def test_switch_node_cross_profile_reloads_config(verge_fixture: Path) -> None:
    calls: list[tuple] = []
    with patch("src.clash_control.call_mihomo_api", side_effect=lambda m, p, b=None: calls.append((m, p, b)) or (200, {})):
        info = switch_node(verge_fixture, "sub_b", "节点B")

    assert info["switched_profile"] is True
    reload_calls = [c for c in calls if c[0] == "PUT" and c[1].startswith("/configs")]
    assert len(reload_calls) == 1
    runtime = yaml.safe_load((verge_fixture / "clash-verge.yaml").read_text(encoding="utf-8"))
    assert runtime["proxies"][0]["name"] == "节点B"
    assert runtime["mixed-port"] == 7897
    meta = yaml.safe_load((verge_fixture / "profiles.yaml").read_text(encoding="utf-8"))
    assert meta["current"] == "sub_b"
    assert (verge_fixture / "clash-verge.yaml.bak_speedtest").exists()


def test_switch_node_missing_node_raises(verge_fixture: Path) -> None:
    with pytest.raises(ClashControlError):
        switch_node(verge_fixture, "sub_a", "不存在的节点")


def test_switch_node_removed_from_subscription_gives_clear_hint(verge_fixture: Path) -> None:
    with patch("src.clash_control.call_mihomo_api", return_value=(200, {})):
        with pytest.raises(ClashControlError, match="重新测速"):
            switch_node(verge_fixture, "sub_a", "已下线的旧节点")


def test_switch_node_with_trailing_space_name(verge_fixture: Path) -> None:
    profiles_dir = verge_fixture / "profiles"
    cfg = yaml.safe_load((profiles_dir / "sub_a.yaml").read_text(encoding="utf-8"))
    cfg["proxies"][0]["name"] = "节点A "
    cfg["proxy-groups"][0]["proxies"] = ["节点A "]
    (profiles_dir / "sub_a.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    calls = []
    with patch("src.clash_control.call_mihomo_api", side_effect=lambda m, p, b=None: calls.append((m, p, b)) or (200, {})):
        info = switch_node(verge_fixture, "sub_a", "节点A ")
    assert info["node"] == "节点A "
    assert ("PUT", "/proxies/%E8%AE%A2%E9%98%85A", {"name": "节点A "}) in calls


def test_switch_node_service_mode_rolls_back_and_gives_clear_hint(verge_fixture: Path) -> None:
    def _fake_api(method: str, path: str, body=None):
        if path.startswith("/configs"):
            return 400, {"message": "path is not subpath of home directory or SAFE_PATHS"}
        return 200, {}

    with patch("src.clash_control.call_mihomo_api", side_effect=_fake_api):
        with pytest.raises(ClashControlError, match="服务模式"):
            switch_node(verge_fixture, "sub_b", "节点B")

    runtime = yaml.safe_load((verge_fixture / "clash-verge.yaml").read_text(encoding="utf-8"))
    assert runtime["proxies"][0]["name"] == "节点A"
    meta = yaml.safe_load((verge_fixture / "profiles.yaml").read_text(encoding="utf-8"))
    assert meta["current"] == "sub_a"


def test_find_mihomo_pipe(tmp_path: Path) -> None:
    assert find_mihomo_pipe(tmp_path) is None


def _mock_configs_and_proxies(mode: str, proxies: dict) -> object:
    def _fake_api(method: str, path: str, body=None):
        if path == "/configs":
            return 200, {"mode": mode}
        return 200, {"proxies": proxies}
    return _fake_api


def _write_main_group_profile(tmp_path: Path, groups: list[str]) -> Path:
    (tmp_path / "profiles").mkdir(exist_ok=True)
    (tmp_path / "profiles" / "cur.yaml").write_text(
        yaml.safe_dump({"proxy-groups": [{"name": g, "type": "select", "proxies": ["香港HKT1"]} for g in groups]}),
        encoding="utf-8",
    )
    (tmp_path / "profiles.yaml").write_text(
        "current: cur\nitems:\n  - uid: cur\n    type: remote\n    file: cur.yaml\n",
        encoding="utf-8",
    )
    return tmp_path


def test_get_active_nodes_rule_mode_ignores_sub_groups(tmp_path: Path) -> None:
    from src.clash_control import get_active_nodes

    verge_dir = _write_main_group_profile(tmp_path, ["节点选择", "流媒体", "Claude", "Antigravity"])
    fake_proxies = {
        "Antigravity": {"type": "Selector", "now": "普通 | 日本01"},
        "Claude": {"type": "Selector", "now": "普通 | 日本01"},
        "GLOBAL": {"type": "Selector", "now": "DIRECT"},
        "节点选择": {"type": "Selector", "now": "香港HKT1"},
        "自动选择": {"type": "URLTest", "now": "台湾家宽"},
    }
    with patch("src.clash_control.call_mihomo_api", side_effect=_mock_configs_and_proxies("rule", fake_proxies)):
        nodes = get_active_nodes(verge_dir)
    assert nodes == {"香港HKT1"}


def test_get_active_nodes_global_mode_uses_global_group(tmp_path: Path) -> None:
    from src.clash_control import get_active_nodes

    fake_proxies = {
        "GLOBAL": {"type": "Selector", "now": "普通 | 日本01"},
        "节点选择": {"type": "Selector", "now": "香港HKT1"},
    }
    with patch("src.clash_control.call_mihomo_api", side_effect=_mock_configs_and_proxies("global", fake_proxies)):
        nodes = get_active_nodes(tmp_path)
    assert nodes == {"普通 | 日本01"}


def test_get_active_nodes_single_selector_fallback(tmp_path: Path) -> None:
    from src.clash_control import get_active_nodes

    fake_proxies = {
        "极简": {"type": "Selector", "now": "香港节点 01"},
        "自动选择": {"type": "URLTest", "now": "日本节点"},
        "GLOBAL": {"type": "Selector", "now": "DIRECT"},
    }
    with patch("src.clash_control.call_mihomo_api", side_effect=_mock_configs_and_proxies("rule", fake_proxies)):
        nodes = get_active_nodes(tmp_path)
    assert nodes == {"香港节点 01"}


def test_parse_chunked_http_response() -> None:
    from src.clash_control import _parse_http_response

    body = b'{"proxies": {"G": {"type": "Selector", "now": "N1"}}}'
    mid = len(body) // 2
    chunked = f"{mid:x}\r\n".encode() + body[:mid] + f"\r\n{len(body) - mid:x}\r\n".encode() + body[mid:] + b"\r\n0\r\n\r\n"
    raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked
    status, data = _parse_http_response(raw)
    assert status == 200
    assert data["proxies"]["G"]["now"] == "N1"
