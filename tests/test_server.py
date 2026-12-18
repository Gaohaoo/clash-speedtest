"""Web 服务 API 测试。"""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from src.server import app


def test_resolve_profile_path_for_verge_source(tmp_path: Path) -> None:
    from src.server import StartRequest, _resolve_profile_path

    fake_profiles = [{"uid": "u1", "file_path": str(tmp_path / "u1.yaml"), "is_current": False}]
    with patch("src.server.list_verge_profiles", return_value=fake_profiles):
        req = StartRequest(source="verge", file_path=str(tmp_path / "u1.yaml"))
        assert _resolve_profile_path(req, tmp_path) == (tmp_path / "u1.yaml")


def test_resolve_profile_path_rejects_unknown_verge_file(tmp_path: Path) -> None:
    from src.server import StartRequest, _resolve_profile_path
    from src.subscription import SubscriptionError

    with patch("src.server.list_verge_profiles", return_value=[]):
        req = StartRequest(source="verge", file_path=str(tmp_path / "other.yaml"))
        with pytest.raises(SubscriptionError):
            _resolve_profile_path(req, tmp_path)


def test_task_manager_reuses_running_task_and_clears_profile() -> None:
    from src.server import TaskManager

    async def _run() -> None:
        import asyncio

        tm = TaskManager()

        async def _slow_gen():
            yield {"type": "init"}
            await asyncio.sleep(0.2)
            yield {"type": "finished"}

        t1 = tm.create(_slow_gen(), profile_key="sub_a")
        assert tm.create(_slow_gen(), profile_key="sub_a") == t1
        tm.clear_profile("sub_a")
        assert tm.find_task_by_profile("sub_a") is None
        assert tm.get_history(t1) == []
        for task in list(tm._tasks.values()):
            task.cancel()
        await asyncio.gather(*tm._tasks.values(), return_exceptions=True)

    import asyncio
    asyncio.run(_run())


def test_test_all_delays_limits_concurrency() -> None:
    import asyncio

    from src.server import _test_all_delays
    from src.speedtest import NodeTarget

    async def _run() -> None:
        active = 0
        peak = 0

        async def fake_measure(name: str, client) -> int:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return 100

        runner = AsyncMock()
        runner.measure_delay = fake_measure
        targets = [NodeTarget(name=f"n{i}", port=20000 + i, index=i) for i in range(60)]
        result = await _test_all_delays(runner, targets)
        assert len(result) == 60
        assert peak <= 24

    asyncio.run(_run())


def test_speedtest_profiles_api_exposes_max_bytes() -> None:
    client = TestClient(app)
    resp = client.get("/api/speedtest/profiles")
    assert resp.status_code == 200
    profiles = {p["id"]: p for p in resp.json()["data"]}
    assert profiles["fast"]["max_bytes"] == 10485760
    assert profiles["deep"]["max_bytes"] == 52428800


def test_index_page_served() -> None:
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


def test_list_verge_subscriptions_api(tmp_path: Path) -> None:
    fake_profiles = [
        {
            "uid": "u1",
            "name": "测试订阅",
            "is_current": True,
            "file_path": str(tmp_path / "u1.yaml"),
        }
    ]
    with patch("src.server.list_verge_profiles", return_value=fake_profiles):
        client = TestClient(app)
        resp = client.get("/api/subscriptions")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"][0]["name"] == "测试订阅"


def test_start_speedtest_rejects_invalid_profile() -> None:
    client = TestClient(app)
    resp = client.post(
        "/api/speedtest/start",
        json={"source": "url", "url": "https://example.com/sub", "profile": "invalid_mode"},
    )
    assert resp.status_code == 422


def test_health_api() -> None:
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "ok"


def test_speedtest_pipeline_batches_large_node_sets() -> None:
    """节点数超过 MAX_NODES_PER_BATCH 时必须分批启动 mihomo，避免单实例负载过高。"""
    import asyncio

    from src.server import MAX_NODES_PER_BATCH, StartRequest, _speedtest_pipeline
    from src.subscription import NodeInfo

    total = MAX_NODES_PER_BATCH + 10
    nodes = [
        NodeInfo(name=f"n{i}", type="ss", server=f"10.0.0.{i}", port=8388,
                 raw={"name": f"n{i}", "type": "ss", "server": f"10.0.0.{i}", "port": 8388})
        for i in range(total)
    ]

    batch_sizes: list[int] = []

    class FakeRunner:
        def __init__(self, binary, resource_dir, config):
            self._ports: list[int] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def start(self, batch_nodes, profile_path=None):
            batch_sizes.append(len(batch_nodes))
            self._ports = list(range(20000, 20000 + len(batch_nodes)))

        @property
        def node_ports(self):
            return self._ports

    class FakeTester:
        def __init__(self, **kwargs):
            pass

        async def run_all(self, targets, profile):
            yield {"type": "start", "total": len(targets)}
            for t in targets:
                from src.speedtest import NodeResult
                r = NodeResult(name=t.name, index=t.index, status="done", total_bytes=1024)
                r.avg_bytes_per_sec = 1024.0
                yield {"type": "node_done", "result": {
                    "name": r.name, "index": r.index, "status": "done",
                    "total_bytes": 1024, "duration_sec": 1.0,
                    "avg_bytes_per_sec": 1024.0, "avg_mb_per_sec": 0.001,
                    "peak_bytes_per_sec": 1024.0, "peak_mb_per_sec": 0.001,
                    "delay_ms": None, "error_message": "",
                }}
            yield {"type": "finished", "summary": {"total": len(targets), "success": len(targets)}}

    async def _run() -> None:
        req = StartRequest(source="url", url="https://example.com/sub", skip_delay=True)
        with patch("src.server._load_nodes", new_callable=AsyncMock, return_value=nodes):
            with patch("src.server.MihomoRunner", FakeRunner):
                with patch("src.server.SpeedTester", FakeTester):
                    events = []
                    async for ev in _speedtest_pipeline(req, Path("fake-mihomo")):
                        events.append(ev)
                    done_events = [e for e in events if e["type"] == "node_done"]
                    assert len(done_events) == total

    asyncio.run(_run())
    assert len(batch_sizes) == 2
    assert batch_sizes[0] == MAX_NODES_PER_BATCH
    assert batch_sizes[1] == 10


def test_task_manager_replays_history_after_finish() -> None:
    from src.server import TaskManager

    async def _run() -> None:
        import asyncio

        tm = TaskManager()

        async def _gen():
            yield {"type": "init", "nodes": []}
            yield {"type": "finished", "summary": {"total": 0}}

        task_id = tm.create(_gen(), profile_key="sub_a")
        await asyncio.sleep(0.05)
        history = tm.get_history(task_id)
        assert [e["type"] for e in history] == ["init", "finished"]
        assert tm.find_task_by_profile("sub_a") == task_id

    import asyncio
    asyncio.run(_run())


def test_switch_node_api_success(tmp_path: Path) -> None:
    fake_profiles = [{"uid": "u1", "file_path": str(tmp_path / "u1.yaml"), "is_current": True}]
    with patch("src.server.list_verge_profiles", return_value=fake_profiles):
        with patch("src.server.switch_node", return_value={"group": "G", "node": "N", "switched_profile": False}) as m_sw:
            client = TestClient(app)
            resp = client.post("/api/clash/switch", json={"file_path": str(tmp_path / "u1.yaml"), "node_name": "N"})
            assert resp.status_code == 200
            assert resp.json()["data"]["node"] == "N"
            m_sw.assert_called_once()


def test_switch_node_api_unknown_profile() -> None:
    with patch("src.server.list_verge_profiles", return_value=[]):
        client = TestClient(app)
        resp = client.post("/api/clash/switch", json={"file_path": "C:/none.yaml", "node_name": "N"})
        assert resp.status_code == 404


def test_update_subscription_api_success(tmp_path: Path) -> None:
    fake_profiles = [{"uid": "u1", "file_path": str(tmp_path / "u1.yaml"), "is_current": True}]
    fake_info = {"uid": "u1", "name": "订阅1", "node_count": 10, "reloaded": True}
    with patch("src.server.list_verge_profiles", return_value=fake_profiles):
        with patch("src.server.update_profile", new_callable=AsyncMock, return_value=fake_info):
            client = TestClient(app)
            resp = client.post("/api/subscriptions/update", json={"file_path": str(tmp_path / "u1.yaml")})
            assert resp.status_code == 200
            assert resp.json()["data"]["node_count"] == 10
