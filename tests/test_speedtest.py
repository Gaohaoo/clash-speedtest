"""并发测速引擎测试。"""

import asyncio
from unittest.mock import patch

import httpx
import pytest

from src.speedtest import NodeTarget, SpeedProfile, SpeedTester


def test_measure_single_node_completes_on_byte_limit() -> None:
    async def _run() -> None:
        tester = SpeedTester()
        profile = SpeedProfile(name="test", max_bytes=1024, max_duration_sec=5.0)
        target = NodeTarget(name="node-a", port=19901, index=0)

        async def fake_stream_chunks():
            for _ in range(4):
                yield b"x" * 512

        with patch.object(tester, "_open_proxy_stream", return_value=fake_stream_chunks()):
            result = await tester.measure_node(target, profile)

        assert result.status == "done"
        assert result.total_bytes == 1024
        assert result.avg_bytes_per_sec > 0
        assert result.duration_sec >= 0

    asyncio.run(_run())


def test_measure_single_node_timeout() -> None:
    async def _run() -> None:
        tester = SpeedTester()
        profile = SpeedProfile(name="test", max_bytes=10_000_000, max_duration_sec=0.15)
        target = NodeTarget(name="node-slow", port=19902, index=0)

        async def slow_stream():
            while True:
                await asyncio.sleep(0.05)
                yield b"x" * 256

        with patch.object(tester, "_open_proxy_stream", return_value=slow_stream()):
            result = await tester.measure_node(target, profile)

        assert result.status == "done"
        assert result.total_bytes < 10_000_000
        assert result.duration_sec >= 0.14

    asyncio.run(_run())


def test_measure_node_failure_marks_error() -> None:
    async def _run() -> None:
        tester = SpeedTester()
        profile = SpeedProfile(name="test", max_bytes=1024, max_duration_sec=1.0)
        target = NodeTarget(name="node-err", port=19903, index=0)

        async def failing_stream():
            raise httpx.ConnectError("connection refused")
            yield b""

        with patch.object(tester, "_open_proxy_stream", return_value=failing_stream()):
            result = await tester.measure_node(target, profile)

        assert result.status == "error"
        assert result.error_message != ""

    asyncio.run(_run())


def test_run_all_emits_progress_events() -> None:
    async def _run() -> None:
        tester = SpeedTester(max_concurrency=4)
        targets = [NodeTarget(name=f"n{i}", port=20000 + i, index=i) for i in range(3)]
        profile = SpeedProfile(name="test", max_bytes=512, max_duration_sec=2.0)
        events: list[dict] = []

        async def fake_stream_chunks():
            yield b"y" * 512

        with patch.object(tester, "_open_proxy_stream", side_effect=lambda target: fake_stream_chunks()):
            async for event in tester.run_all(targets, profile):
                events.append(event)

        types = [e["type"] for e in events]
        assert types[0] == "start"
        assert types[-1] == "finished"
        finished = events[-1]
        assert finished["summary"]["total"] == 3
        assert finished["summary"]["success"] == 3
        assert finished["summary"]["elapsed_sec"] >= 0

    asyncio.run(_run())


def test_open_proxy_stream_follows_redirects() -> None:
    async def _run() -> None:
        tester = SpeedTester(download_urls=("https://github.example.com/release.zip",))
        target = NodeTarget(name="node-redir", port=19905, index=0)
        captured: dict = {}

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

            async def aiter_bytes(self, chunk_size: int):
                yield b"data"

        class FakeStreamCtx:
            async def __aenter__(self):
                return FakeResp()

            async def __aexit__(self, *args):
                return False

        class FakeClient:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str):
                return FakeStreamCtx()

        with patch("src.speedtest.httpx.AsyncClient", FakeClient):
            chunks = [c async for c in tester._open_proxy_stream(target)]

        assert chunks == [b"data"]
        assert captured.get("follow_redirects") is True

    asyncio.run(_run())


def test_run_all_prioritizes_nodes_with_delay() -> None:
    async def _run() -> None:
        tester = SpeedTester(max_concurrency=1)
        targets = [
            NodeTarget(name="dead", port=19910, index=0, delay_ms=None),
            NodeTarget(name="alive", port=19911, index=1, delay_ms=120),
        ]
        profile = SpeedProfile(name="test", max_bytes=10, max_duration_sec=0.2)
        started: list[str] = []

        async def fake_stream(target):
            started.append(target.name)
            yield b"x"

        with patch.object(tester, "_open_proxy_stream", side_effect=fake_stream):
            async for _ in tester.run_all(targets, profile):
                pass

        assert started == ["alive", "dead"]

    asyncio.run(_run())


def test_open_proxy_stream_falls_back_on_read_timeout() -> None:
    async def _run() -> None:
        tester = SpeedTester(
            download_urls=("https://primary.example.com/down", "https://backup.example.com/down"),
        )
        target = NodeTarget(name="node-fb", port=19906, index=0)
        attempted: list[str] = []

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

            async def aiter_bytes(self, chunk_size: int):
                yield b"ok"

        class FakeStreamCtx:
            def __init__(self, url: str):
                self._url = url

            async def __aenter__(self):
                if "primary" in self._url:
                    raise httpx.ReadTimeout("timed out")
                return FakeResp()

            async def __aexit__(self, *args):
                return False

        class FakeClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str):
                attempted.append(url)
                return FakeStreamCtx(url)

        with patch("src.speedtest.httpx.AsyncClient", FakeClient):
            chunks = [c async for c in tester._open_proxy_stream(target)]

        assert chunks == [b"ok"]
        assert len(attempted) == 2

    asyncio.run(_run())


def test_run_all_survives_unexpected_worker_exception() -> None:
    async def _run() -> None:
        tester = SpeedTester(max_concurrency=1)
        targets = [NodeTarget(name="broken", port=19907, index=0)]
        profile = SpeedProfile(name="test", max_bytes=10, max_duration_sec=0.2)
        events: list[dict] = []

        with patch.object(tester, "_open_proxy_stream", side_effect=ValueError("bad timeout")):
            async for ev in tester.run_all(targets, profile):
                events.append(ev)

        assert events[-1]["type"] == "finished"
        assert events[-1]["summary"]["failed"] == 1
        done_events = [e for e in events if e["type"] == "node_done"]
        assert done_events[0]["result"]["status"] == "error"

    asyncio.run(_run())


def test_open_proxy_stream_reuses_client_and_ssl_context() -> None:
    async def _run() -> None:
        tester = SpeedTester(download_urls=("https://speed.example.com/down",))
        target = NodeTarget(name="node-pool", port=19908, index=0)
        sentinel_ctx = object()
        clients: list[object] = []

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

            async def aiter_bytes(self, chunk_size: int):
                yield b"data"

        class FakeStreamCtx:
            async def __aenter__(self):
                return FakeResp()

            async def __aexit__(self, *args):
                return False

        class FakeClient:
            def __init__(self, **kwargs):
                clients.append(self)
                assert kwargs.get("verify") is sentinel_ctx

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str):
                return FakeStreamCtx()

            async def aclose(self) -> None:
                return None

        with patch("src.speedtest.httpx.AsyncClient", FakeClient), \
             patch("src.speedtest._get_ssl_context", return_value=sentinel_ctx):
            assert [c async for c in tester._open_proxy_stream(target)] == [b"data"]
            assert [c async for c in tester._open_proxy_stream(target)] == [b"data"]
            assert len(clients) == 1
            await tester.close()
            assert [c async for c in tester._open_proxy_stream(target)] == [b"data"]
            assert len(clients) == 2
            await tester.close()

    asyncio.run(_run())


def test_run_all_closes_pooled_clients() -> None:
    async def _run() -> None:
        tester = SpeedTester(max_concurrency=2)
        targets = [NodeTarget(name="n0", port=19909, index=0)]
        profile = SpeedProfile(name="test", max_bytes=10, max_duration_sec=0.2)

        async def fake_stream(target):
            yield b"x"

        with patch.object(tester, "_open_proxy_stream", side_effect=fake_stream), \
             patch.object(tester, "close", wraps=tester.close) as mock_close:
            async for _ in tester.run_all(targets, profile):
                pass

        mock_close.assert_awaited_once()

    asyncio.run(_run())


def test_timeout_without_data_records_reason() -> None:
    async def _run() -> None:
        tester = SpeedTester()
        profile = SpeedProfile(name="test", max_bytes=10_000_000, max_duration_sec=0.1)
        target = NodeTarget(name="node-slow", port=19904, index=0)

        async def silent_stream():
            await asyncio.sleep(5)
            yield b""

        with patch.object(tester, "_open_proxy_stream", return_value=silent_stream()):
            result = await tester.measure_node(target, profile)

        assert result.status == "timeout"
        assert "未收到数据" in result.error_message

    asyncio.run(_run())


def test_speedtest_client_disables_system_proxy() -> None:
    """测速客户端必须禁用系统代理，否则请求会被 Clash 系统代理拦截。"""
    async def _run() -> None:
        tester = SpeedTester(download_urls=("https://speed.example.com/down",))
        target = NodeTarget(name="node-proxy", port=19912, index=0)
        captured: dict = {}

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

            async def aiter_bytes(self, chunk_size: int):
                yield b"data"

        class FakeStreamCtx:
            async def __aenter__(self):
                return FakeResp()

            async def __aexit__(self, *args):
                return False

        class FakeClient:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str):
                return FakeStreamCtx()

        with patch("src.speedtest.httpx.AsyncClient", FakeClient):
            _ = [c async for c in tester._open_proxy_stream(target)]

        assert captured.get("trust_env") is False, (
            f"测速客户端必须设置 trust_env=False，实际: {captured}"
        )

    asyncio.run(_run())


def test_measure_node_tracks_peak_speed() -> None:
    """测速结果必须包含峰值速度（最高瞬时速度）。"""
    async def _run() -> None:
        tester = SpeedTester()
        profile = SpeedProfile(name="test", max_bytes=4096, max_duration_sec=5.0)
        target = NodeTarget(name="node-peak", port=19920, index=0)

        async def fake_stream():
            # 模拟先快后慢的下载
            for _ in range(4):
                yield b"x" * 1024

        with patch.object(tester, "_open_proxy_stream", return_value=fake_stream()):
            result = await tester.measure_node(target, profile)

        assert result.status == "done"
        assert result.total_bytes == 4096
        assert result.peak_bytes_per_sec > 0
        assert result.peak_bytes_per_sec >= result.avg_bytes_per_sec

    asyncio.run(_run())


def test_serialize_result_includes_peak_speed() -> None:
    """序列化结果必须包含峰值速度字段。"""
    from src.speedtest import NodeResult

    result = NodeResult(name="test", index=0)
    result.peak_bytes_per_sec = 1048576.0
    serialized = SpeedTester._serialize_result(result)
    assert "peak_bytes_per_sec" in serialized
    assert "peak_mb_per_sec" in serialized
    assert serialized["peak_mb_per_sec"] == 1.0
