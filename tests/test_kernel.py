"""mihomo 内核配置生成测试。"""

from src.kernel import build_speedtest_config, find_mihomo_binary
from src.subscription import NodeInfo


def _make_nodes(count: int) -> list[NodeInfo]:
    return [
        NodeInfo(
            name=f"节点 {i}",
            type="ss",
            server=f"10.0.0.{i}",
            port=8388,
            raw={"name": f"节点 {i}", "type": "ss", "server": f"10.0.0.{i}", "port": 8388},
        )
        for i in range(count)
    ]


def test_build_speedtest_config_creates_listener_per_node() -> None:
    nodes = _make_nodes(3)
    cfg = build_speedtest_config(nodes, api_port=19297, base_port=19300)

    assert cfg["external-controller"] == "127.0.0.1:19297"
    assert len(cfg["proxies"]) == 3
    assert len(cfg["listeners"]) == 3

    ports = [item["port"] for item in cfg["listeners"]]
    assert ports == [19300, 19301, 19302]
    for listener, node in zip(cfg["listeners"], nodes):
        assert listener["proxy"] == node.name
        assert listener["type"] == "mixed"
        assert listener["listen"] == "127.0.0.1"


def test_build_speedtest_config_handles_special_chars() -> None:
    from dataclasses import replace

    base = _make_nodes(1)[0]
    renamed = '特殊 "引号" : 节点'
    nodes = [replace(base, name=renamed, raw={**base.raw, "name": renamed})]
    cfg = build_speedtest_config(nodes, api_port=19297, base_port=19300)
    assert cfg["listeners"][0]["proxy"] == renamed


def test_build_speedtest_config_inherits_runtime_dns_policy() -> None:
    runtime_cfg = {
        "ipv6": True,
        "tcp-concurrent": True,
        "sniffer": {"enable": True},
        "dns": {
            "enable": True,
            "ipv6": True,
            "enhanced-mode": "fake-ip",
            "nameserver": ["https://1.1.1.1/dns-query#节点选择"],
            "proxy-server-nameserver": ["https://223.5.5.5/dns-query#DIRECT"],
            "proxy-server-nameserver-policy": {
                "static-a7.jiandaoyun.com": ["udp://78.31.249.5:4003"],
            },
        },
    }
    cfg = build_speedtest_config(_make_nodes(1), api_port=19297, base_port=19300, runtime_config=runtime_cfg)

    assert cfg["ipv6"] is True
    assert cfg["tcp-concurrent"] is True
    assert cfg["sniffer"] == {"enable": True}
    assert cfg["dns"]["proxy-server-nameserver-policy"] == {
        "static-a7.jiandaoyun.com": ["udp://78.31.249.5:4003"],
    }
    assert cfg["dns"]["nameserver"] == ["https://1.1.1.1/dns-query"]
    assert cfg["dns"]["proxy-server-nameserver"] == ["https://223.5.5.5/dns-query#DIRECT"]


def test_resolve_profile_network_config_uses_profile_own_dns(tmp_path) -> None:
    import yaml

    from src.kernel import resolve_profile_network_config

    (tmp_path / "clash-verge.yaml").write_text(yaml.safe_dump({
        "ipv6": True,
        "dns": {"enable": True, "nameserver": ["https://1.1.1.1/dns-query#主组"],
                "proxy-server-nameserver": ["https://223.5.5.5/dns-query#DIRECT"]},
    }), encoding="utf-8")
    sub_b = tmp_path / "sub_b.yaml"
    sub_b.write_text(yaml.safe_dump({
        "tcp-concurrent": True,
        "dns": {"enable": True, "nameserver": ["https://doh.pub/dns-query"]},
    }), encoding="utf-8")

    merged = resolve_profile_network_config(tmp_path, sub_b)
    assert merged["ipv6"] is True
    assert merged["tcp-concurrent"] is True
    assert merged["dns"]["nameserver"] == ["https://doh.pub/dns-query"]
    assert merged["dns"]["proxy-server-nameserver"] == ["https://223.5.5.5/dns-query#DIRECT"]


def test_resolve_profile_network_config_applies_verge_merge(tmp_path) -> None:
    import yaml

    from src.kernel import resolve_profile_network_config

    (tmp_path / "profiles").mkdir()
    sub_path = tmp_path / "profiles" / "sub_a.yaml"
    sub_path.write_text(yaml.safe_dump({"proxies": []}), encoding="utf-8")
    (tmp_path / "profiles" / "merge_a.yaml").write_text(yaml.safe_dump({
        "dns": {"enable": True, "nameserver": ["https://dns.alidns.com/dns-query"]},
    }), encoding="utf-8")
    (tmp_path / "profiles.yaml").write_text(
        "items:\n  - uid: sub_a\n    file: sub_a.yaml\n    option:\n      merge: merge_a\n",
        encoding="utf-8",
    )

    merged = resolve_profile_network_config(tmp_path, sub_path)
    assert merged["dns"]["nameserver"] == ["https://dns.alidns.com/dns-query"]


def test_allocate_ports_skips_api_and_occupied_ports() -> None:
    import socket

    from src.kernel import allocate_ports

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s1, \
         socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s2, \
         socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s3:
        for idx, sock in enumerate((s1, s2, s3)):
            sock.bind(("127.0.0.1", 19310 + idx))
            sock.listen(1)
        api_port, node_ports = allocate_ports(5, base_port=19310, api_port=19311)

    assert api_port != 19311
    assert len(node_ports) == 5
    assert len(set(node_ports)) == 5
    assert 19310 not in node_ports
    assert 19311 not in node_ports
    assert 19312 not in node_ports
    assert api_port not in node_ports


def test_find_mihomo_binary_auto_discovers_in_search_roots(tmp_path) -> None:
    custom_dir = tmp_path / "D" / "Tools" / "Clash Verge"
    custom_dir.mkdir(parents=True)
    exe = custom_dir / "verge-mihomo.exe"
    exe.write_text("binary", encoding="utf-8")

    found = find_mihomo_binary(["C:/nonexistent/verge-mihomo.exe"], search_roots=[tmp_path / "D"])
    assert found == exe


def test_find_mihomo_binary_from_candidates(tmp_path) -> None:
    fake_bin = tmp_path / "verge-mihomo.exe"
    fake_bin.write_text("binary", encoding="utf-8")
    found = find_mihomo_binary([str(fake_bin)])
    assert found == fake_bin


def test_find_mihomo_binary_missing() -> None:
    found = find_mihomo_binary(["C:/nonexistent/mihomo.exe"])
    assert found is None


def test_measure_delay_logs_non_200_status(tmp_path, caplog) -> None:
    import asyncio
    import logging
    from unittest.mock import AsyncMock, MagicMock

    from src.config import load_config
    from src.kernel import MihomoRunner

    async def _run() -> None:
        cfg = load_config().kernel
        runner = MihomoRunner(tmp_path / "verge-mihomo.exe", tmp_path, cfg)
        runner._api_port = 19297
        resp = MagicMock()
        resp.status_code = 503
        client = AsyncMock()
        client.get = AsyncMock(return_value=resp)

        with caplog.at_level(logging.DEBUG, logger="src.kernel"):
            delay = await runner.measure_delay("dead-node", client)

        assert delay is None
        assert "503" in caplog.text

    asyncio.run(_run())


def test_mihomo_runner_hides_console_window(tmp_path) -> None:
    import asyncio
    import subprocess
    from unittest.mock import AsyncMock, MagicMock, patch

    from src.config import load_config
    from src.kernel import MihomoRunner

    async def _run() -> None:
        cfg = load_config().kernel
        runner = MihomoRunner(tmp_path / "verge-mihomo.exe", tmp_path, cfg)
        fake_proc = MagicMock()
        fake_proc.returncode = None
        fake_proc.wait = AsyncMock(return_value=0)
        with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=fake_proc) as m_exec:
            with patch.object(runner, "_wait_ready", new_callable=AsyncMock):
                async with runner:
                    await runner.start(_make_nodes(1))
        kwargs = m_exec.call_args.kwargs
        assert kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW
        si = kwargs.get("startupinfo")
        assert si is not None and si.wShowWindow == 0

    asyncio.run(_run())


def test_wait_ready_disables_system_proxy(tmp_path) -> None:
    """_wait_ready 必须禁用系统代理，否则本地 mihomo API 请求会被代理拦截返回 502。"""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from src.config import load_config
    from src.kernel import MihomoRunner

    async def _run() -> None:
        cfg = load_config().kernel
        runner = MihomoRunner(tmp_path / "verge-mihomo.exe", tmp_path, cfg)
        runner._api_port = 19297
        runner._process = MagicMock()
        runner._process.returncode = None

        captured_kwargs: dict = {}

        class FakeClient:
            def __init__(self, **kwargs):
                captured_kwargs.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kw):
                resp = MagicMock()
                resp.status_code = 200
                resp.json = MagicMock(return_value={"version": "test"})
                return resp

        with patch("src.kernel.httpx.AsyncClient", FakeClient):
            await runner._wait_ready()

        assert captured_kwargs.get("trust_env") is False, (
            f"_wait_ready 的 httpx.AsyncClient 必须设置 trust_env=False，实际: {captured_kwargs}"
        )

    asyncio.run(_run())
