"""订阅解析模块测试。"""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.subscription import (
    NodeInfo,
    SubscriptionError,
    fetch_subscription_from_url,
    list_verge_profiles,
    parse_subscription_text,
)


def test_parse_clash_yaml_filters_non_nodes(sample_clash_yaml: str) -> None:
    nodes = parse_subscription_text(sample_clash_yaml)
    assert len(nodes) == 3
    assert all(isinstance(n, NodeInfo) for n in nodes)
    assert nodes[0].name == "香港节点 01"
    assert nodes[1].name == "日本节点"


def test_parse_clash_yaml_renames_duplicate_nodes(sample_clash_yaml: str) -> None:
    nodes = parse_subscription_text(sample_clash_yaml)
    names = [n.name for n in nodes]
    assert len(names) == len(set(names))
    assert names[2] != names[0]


def test_parse_clash_yaml_preserves_trailing_space_in_node_name() -> None:
    import yaml

    text = yaml.safe_dump({"proxies": [{"name": "V3-3759|香港|x1.5 ", "type": "ss", "server": "1.1.1.1", "port": 80}]})
    nodes = parse_subscription_text(text)
    assert nodes[0].name == "V3-3759|香港|x1.5 "
    assert nodes[0].raw["name"] == "V3-3759|香港|x1.5 "


def test_parse_base64_subscription() -> None:
    import base64

    raw = "ss://YWVzLTEyOC1nY206cGFzc3dvcmQ=@1.2.3.4:8388#TestNode\n"
    encoded = base64.b64encode(raw.encode()).decode()
    nodes = parse_subscription_text(encoded)
    assert len(nodes) == 1
    assert nodes[0].name == "TestNode"
    assert nodes[0].server == "1.2.3.4"


def test_parse_invalid_text_raises_error() -> None:
    with pytest.raises(SubscriptionError):
        parse_subscription_text("not a valid subscription")


def test_fetch_subscription_from_url_success() -> None:
    import asyncio

    async def _run() -> None:
        mock_resp = httpx.Response(
            200, text="proxies: []\n", request=httpx.Request("GET", "https://example.com/sub")
        )
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
            with patch("src.subscription.parse_subscription_text", return_value=[]) as m_parse:
                result = await fetch_subscription_from_url("https://example.com/sub")
                assert result == []
                m_parse.assert_called_once_with("proxies: []\n")

    asyncio.run(_run())


def test_fetch_subscription_http_error_raises() -> None:
    import asyncio

    async def _run() -> None:
        mock_resp = httpx.Response(404, request=httpx.Request("GET", "https://example.com/sub"))
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
            with pytest.raises(SubscriptionError):
                await fetch_subscription_from_url("https://example.com/sub")

    asyncio.run(_run())


def test_list_verge_profiles(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "abc123.yaml").write_text("proxies: []\n", encoding="utf-8")
    (profiles_dir / "def456.yaml").write_text("proxies: []\n", encoding="utf-8")
    (profiles_dir / "rule789.yaml").write_text("rules: []\n", encoding="utf-8")
    (tmp_path / "profiles.yaml").write_text(
        "current: abc123\nitems:\n"
        "  - uid: rule789\n    type: rules\n    name: null\n    file: rule789.yaml\n"
        "  - uid: def456\n    name: 第二订阅\n    type: remote\n"
        "  - uid: abc123\n    name: 我的订阅\n    type: remote\n    url: https://example.com\n"
        "    extra: {upload: 100, download: 200, total: 1000, expire: 1893456000}\n",
        encoding="utf-8",
    )
    profiles = list_verge_profiles(tmp_path)
    assert len(profiles) == 2
    assert {p["name"] for p in profiles} == {"我的订阅", "第二订阅"}
    current = next(p for p in profiles if p["is_current"])
    assert current["used_bytes"] == 300
    assert current["expire"] == 1893456000
