"""订阅在线更新模块测试。"""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import yaml

from src.clash_control import ClashControlError
from src.subscription import SubscriptionError
from src.updater import update_profile


@pytest.fixture()
def verge_dir(tmp_path: Path) -> Path:
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "sub1.yaml").write_text(
        "proxies:\n  - {name: 旧节点, type: ss, server: 1.1.1.1, port: 80}\n",
        encoding="utf-8",
    )
    (tmp_path / "profiles.yaml").write_text(
        "current: sub1\nitems:\n"
        "  - uid: sub1\n    type: remote\n    name: 测试订阅\n    file: sub1.yaml\n"
        "    url: https://example.com/sub?token=abc\n"
        "    extra: {upload: 0, download: 0, total: 1000, expire: 0}\n",
        encoding="utf-8",
    )
    (tmp_path / "clash-verge.yaml").write_text(
        "mixed-port: 7897\nproxies: []\nproxy-groups: []\nrules: [MATCH,DIRECT]\n",
        encoding="utf-8",
    )
    return tmp_path


def test_validate_subscription_accepts_base64_uri() -> None:
    import base64

    from src.updater import _validate_subscription_content

    raw = "ss://YWVzLTEyOC1nY206cGFzc3dvcmQ=@1.2.3.4:8388#test-node\n"
    encoded = base64.b64encode(raw.encode()).decode()
    assert _validate_subscription_content(encoded) == 1


def test_update_profile_success_and_reload_active(verge_dir: Path) -> None:
    new_yaml = "proxies:\n  - {name: 新节点, type: ss, server: 2.2.2.2, port: 443}\n"
    headers = {"subscription-userinfo": "upload=500; download=1500; total=5000; expire=1893456000"}
    mock_resp = httpx.Response(200, text=new_yaml, headers=headers, request=httpx.Request("GET", "https://example.com"))

    async def _run() -> dict:
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
            with patch("src.clash_control.call_mihomo_api", return_value=(200, {})) as m_api:
                result = await update_profile(verge_dir, "sub1")
                return result, m_api

    import asyncio
    result, m_api = asyncio.run(_run())
    assert result["node_count"] == 1
    assert result["reloaded"] is True
    assert result["used_bytes"] == 2000
    assert m_api.called

    saved = yaml.safe_load((verge_dir / "profiles" / "sub1.yaml").read_text(encoding="utf-8"))
    assert saved["proxies"][0]["name"] == "新节点"
    assert (verge_dir / "profiles" / "sub1.yaml.bak_speedtest").exists()
    meta = yaml.safe_load((verge_dir / "profiles.yaml").read_text(encoding="utf-8"))
    assert meta["items"][0]["extra"]["expire"] == 1893456000


def test_update_profile_reload_failure_still_succeeds(verge_dir: Path) -> None:
    new_yaml = "proxies:\n  - {name: 新节点, type: ss, server: 2.2.2.2, port: 443}\n"
    mock_resp = httpx.Response(200, text=new_yaml, request=httpx.Request("GET", "https://example.com"))

    async def _run() -> dict:
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
            with patch("src.updater.reload_profile_config", side_effect=ClashControlError("invalid REALITY short ID")):
                return await update_profile(verge_dir, "sub1")

    import asyncio
    result = asyncio.run(_run())
    assert result["node_count"] == 1
    assert result["reloaded"] is False
    assert "手动" in result.get("warning", "")

    saved = yaml.safe_load((verge_dir / "profiles" / "sub1.yaml").read_text(encoding="utf-8"))
    assert saved["proxies"][0]["name"] == "新节点"


def test_update_profile_invalid_content_keeps_old_file(verge_dir: Path) -> None:
    mock_resp = httpx.Response(403, text="expired", request=httpx.Request("GET", "https://example.com"))

    async def _run() -> None:
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp):
            with pytest.raises(SubscriptionError):
                await update_profile(verge_dir, "sub1")

    import asyncio
    asyncio.run(_run())
    saved = yaml.safe_load((verge_dir / "profiles" / "sub1.yaml").read_text(encoding="utf-8"))
    assert saved["proxies"][0]["name"] == "旧节点"
