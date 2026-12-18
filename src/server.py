"""FastAPI 本地 Web 服务：提供订阅管理、测速控制、SSE 实时进度与节点切换。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Literal, Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from src.clash_control import ClashControlError, get_active_nodes, switch_node
from src.config import DEFAULT_CONFIG_PATH, STATIC_DIR, AppConfig, load_config
from src.kernel import MihomoRunner, find_mihomo_binary
from src.speedtest import NodeTarget, SpeedTester
from src.subscription import (
    SubscriptionError,
    fetch_subscription_from_url,
    list_verge_profiles,
    parse_subscription_text,
)
from src.updater import update_profile

logger = logging.getLogger(__name__)

CONFIG: AppConfig = load_config(DEFAULT_CONFIG_PATH)
VALID_PROFILES = tuple(CONFIG.speedtest.profiles.keys())
MAX_HISTORY_TASKS = 20
DELAY_MAX_CONCURRENCY = 24
MAX_NODES_PER_BATCH = 64


class StartRequest(BaseModel):
    source: Literal["verge", "url", "file"]
    profile: str = CONFIG.speedtest.default_profile
    url: Optional[str] = None
    file_path: Optional[str] = None
    skip_delay: bool = False

    @field_validator("profile")
    @classmethod
    def check_profile(cls, value: str) -> str:
        if value not in VALID_PROFILES:
            raise ValueError(f"不支持的测速模式: {value}")
        return value


class SwitchRequest(BaseModel):
    file_path: str
    node_name: str


class UpdateRequest(BaseModel):
    file_path: str


class TaskManager:
    """管理后台测速任务：保存事件历史并广播给多个 SSE 订阅者。"""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task] = {}
        self._history: dict[str, list[Optional[dict[str, Any]]]] = {}
        self._subscribers: dict[str, list[asyncio.Queue[Optional[dict[str, Any]]]]] = {}
        self._profile_map: dict[str, str] = {}
        self._task_profiles: dict[str, str] = {}

    def create(self, gen: AsyncIterator[dict[str, Any]], profile_key: Optional[str] = None) -> str:
        existing = self.find_task_by_profile(profile_key) if profile_key else None
        if existing and self.is_running(existing):
            return existing
        task_id = uuid.uuid4().hex[:12]
        if profile_key:
            old_id = self._profile_map.get(profile_key)
            if old_id and old_id != task_id:
                self._discard_history(old_id)
            self._profile_map[profile_key] = task_id
            self._task_profiles[task_id] = profile_key
        self._history[task_id] = []
        self._subscribers[task_id] = []
        self._prune_history()

        async def _runner() -> None:
            try:
                async for event in gen:
                    self._publish(task_id, event)
            except asyncio.CancelledError:
                self._publish(task_id, {"type": "stopped", "message": "测速已取消"})
            except (RuntimeError, SubscriptionError, OSError) as exc:
                logger.exception("测速任务异常")
                self._publish(task_id, {"type": "error", "message": str(exc)})
            finally:
                self._publish(task_id, None)
                self._subscribers.pop(task_id, None)

        task = asyncio.create_task(_runner())
        self._tasks[task_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(task_id, None))
        return task_id

    def _discard_history(self, task_id: str) -> None:
        self._history.pop(task_id, None)
        self._subscribers.pop(task_id, None)

    def _prune_history(self) -> None:
        finished = [tid for tid in self._history if tid not in self._tasks]
        while len(finished) > MAX_HISTORY_TASKS:
            oldest = finished.pop(0)
            self._discard_history(oldest)
            profile_key = self._task_profiles.pop(oldest, None)
            if profile_key and self._profile_map.get(profile_key) == oldest:
                self._profile_map.pop(profile_key, None)

    def clear_profile(self, profile_key: str) -> None:
        task_id = self._profile_map.pop(profile_key, None)
        self._task_profiles.pop(task_id or "", None)
        if task_id and not self.is_running(task_id):
            self._discard_history(task_id)

    def _publish(self, task_id: str, event: Optional[dict[str, Any]]) -> None:
        self._history[task_id].append(event)
        for sub in self._subscribers.get(task_id, []):
            sub.put_nowait(event)

    def subscribe(self, task_id: str) -> tuple[list[Optional[dict[str, Any]]], asyncio.Queue[Optional[dict[str, Any]]]]:
        snapshot = list(self._history.get(task_id, []))
        queue: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
        if task_id in self._subscribers:
            self._subscribers[task_id].append(queue)
        return snapshot, queue

    def get_history(self, task_id: str) -> list[dict[str, Any]]:
        return [e for e in self._history.get(task_id, []) if e is not None]

    def find_task_by_profile(self, profile_key: str) -> Optional[str]:
        return self._profile_map.get(profile_key)

    def is_running(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        return task is not None and not task.done()

    def stop(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if task and not task.done():
            task.cancel()
            return True
        return False


TASKS = TaskManager()


def get_verge_dir() -> Path:
    return Path(os.environ["APPDATA"]) / CONFIG.kernel.verge_appdata_dir


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    yield


app = FastAPI(title="Clash 订阅节点测速", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"success": True, "data": {"status": "ok"}}


@app.get("/api/subscriptions")
async def get_subscriptions() -> dict[str, Any]:
    return {"success": True, "data": list_verge_profiles(get_verge_dir())}


@app.get("/api/speedtest/profiles")
async def get_speedtest_profiles() -> dict[str, Any]:
    return {
        "success": True,
        "data": [
            {
                "id": key,
                "label": p.label,
                "max_bytes": p.max_bytes,
                "max_duration_sec": p.max_duration_sec,
            }
            for key, p in CONFIG.speedtest.profiles.items()
        ],
    }


@app.post("/api/speedtest/start")
async def start_speedtest(req: StartRequest) -> dict[str, Any]:
    binary = find_mihomo_binary(CONFIG.kernel.binary_candidates)
    if binary is None:
        raise HTTPException(status_code=500, detail="未找到 mihomo 内核，请检查 config.yaml 配置")
    profile_key = req.file_path or req.url
    task_id = TASKS.create(_speedtest_pipeline(req, binary), profile_key=profile_key)
    return {"success": True, "data": {"task_id": task_id}}


@app.get("/api/speedtest/active")
async def get_active_task(file_path: str) -> dict[str, Any]:
    task_id = TASKS.find_task_by_profile(file_path)
    if not task_id:
        return {"success": True, "data": {"task_id": None, "running": False}}
    return {"success": True, "data": {"task_id": task_id, "running": TASKS.is_running(task_id)}}


@app.post("/api/speedtest/stop/{task_id}")
async def stop_speedtest(task_id: str) -> dict[str, Any]:
    return {"success": TASKS.stop(task_id)}


@app.get("/api/speedtest/stream/{task_id}")
async def stream_speedtest(task_id: str) -> StreamingResponse:
    if task_id not in TASKS._history:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def _sse() -> AsyncIterator[str]:
        snapshot, queue = TASKS.subscribe(task_id)
        for event in snapshot:
            if event is not None:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        while TASKS.is_running(task_id) or not queue.empty():
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(_sse(), media_type="text/event-stream")


@app.post("/api/subscriptions/update")
async def update_subscription(req: UpdateRequest) -> dict[str, Any]:
    profiles = list_verge_profiles(get_verge_dir())
    target = next((p for p in profiles if p["file_path"] == req.file_path), None)
    if not target:
        raise HTTPException(status_code=404, detail="未找到对应的 Clash Verge 订阅")
    try:
        info = await update_profile(get_verge_dir(), target["uid"])
    except SubscriptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    TASKS.clear_profile(req.file_path)
    return {"success": True, "data": info}


@app.get("/api/clash/active-nodes")
async def active_nodes() -> dict[str, Any]:
    try:
        nodes = await asyncio.to_thread(get_active_nodes, get_verge_dir())
    except ClashControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "data": sorted(nodes)}


@app.post("/api/clash/switch")
async def switch_clash_node(req: SwitchRequest) -> dict[str, Any]:
    profiles = list_verge_profiles(get_verge_dir())
    target = next((p for p in profiles if p["file_path"] == req.file_path), None)
    if not target:
        raise HTTPException(status_code=404, detail="未找到对应的 Clash Verge 订阅")
    try:
        info = await asyncio.to_thread(switch_node, get_verge_dir(), target["uid"], req.node_name)
    except ClashControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "data": info}


async def _load_nodes(req: StartRequest) -> list[Any]:
    if req.source == "url":
        if not req.url:
            raise SubscriptionError("请提供订阅链接")
        return await fetch_subscription_from_url(req.url)
    if not req.file_path:
        raise SubscriptionError("请提供订阅文件路径")
    path = Path(req.file_path)
    if not path.is_file():
        raise SubscriptionError("订阅文件不存在")
    return parse_subscription_text(path.read_text(encoding="utf-8"))


def _resolve_profile_path(req: StartRequest, verge_dir: Path) -> Optional[Path]:
    if req.source == "url" or not req.file_path:
        return None
    path = Path(req.file_path)
    if req.source == "verge":
        known = {p["file_path"] for p in list_verge_profiles(verge_dir)}
        if req.file_path not in known:
            raise SubscriptionError("该订阅已不在 Clash Verge 订阅列表中，请刷新后重试")
    return path


async def _speedtest_pipeline(req: StartRequest, binary: Path) -> AsyncIterator[dict[str, Any]]:
    nodes = await _load_nodes(req)
    profile = CONFIG.speedtest.profiles[req.profile]
    verge_dir = get_verge_dir()
    profile_path = _resolve_profile_path(req, verge_dir)
    yield {
        "type": "init",
        "nodes": [{"index": i, "name": n.name, "proto": n.type} for i, n in enumerate(nodes)],
    }

    batches = [nodes[i:i + MAX_NODES_PER_BATCH] for i in range(0, len(nodes), MAX_NODES_PER_BATCH)]
    global_offset = 0
    for batch_idx, batch in enumerate(batches):
        if len(batches) > 1:
            yield {"type": "phase", "phase": "batch", "message": f"批次 {batch_idx + 1}/{len(batches)}（{len(batch)} 个节点）"}
        async with MihomoRunner(binary, verge_dir, CONFIG.kernel) as runner:
            await runner.start(batch, profile_path=profile_path)
            targets = [
                NodeTarget(name=n.name, port=port, index=global_offset + i)
                for i, (n, port) in enumerate(zip(batch, runner.node_ports))
            ]
            if not req.skip_delay:
                yield {"type": "phase", "phase": "delay", "message": "正在并发测试节点延迟..."}
                targets = await _test_all_delays(runner, targets)
                yield {
                    "type": "delays",
                    "delays": [{"index": t.index, "delay_ms": t.delay_ms} for t in targets],
                }
            tester = SpeedTester(
                max_concurrency=CONFIG.speedtest.max_concurrency,
                download_urls=CONFIG.speedtest.download_urls,
                chunk_size=CONFIG.speedtest.chunk_size,
                first_byte_timeout_sec=CONFIG.speedtest.first_byte_timeout_sec,
            )
            yield {"type": "phase", "phase": "download", "message": f"正在并发下载测速 ({profile.label})..."}
            async for event in tester.run_all(targets, profile):
                yield event
        global_offset += len(batch)


async def _test_all_delays(runner: MihomoRunner, targets: list[NodeTarget]) -> list[NodeTarget]:
    semaphore = asyncio.Semaphore(DELAY_MAX_CONCURRENCY)

    async def _bounded_measure(target: NodeTarget, client: httpx.AsyncClient) -> Optional[int]:
        async with semaphore:
            return await runner.measure_delay(target.name, client)

    async with httpx.AsyncClient(timeout=CONFIG.kernel.delay_timeout_ms / 1000 + 1.0, trust_env=False) as client:
        delays = await asyncio.gather(*(_bounded_measure(t, client) for t in targets))
    return [
        NodeTarget(name=t.name, port=t.port, index=t.index, delay_ms=delay)
        for t, delay in zip(targets, delays)
    ]


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
