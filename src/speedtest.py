"""基于多本地端口的并发真实下载测速引擎。"""

from __future__ import annotations

import asyncio
import logging
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from src.config import DEFAULT_FIRST_BYTE_TIMEOUT_SEC, SpeedProfile

logger = logging.getLogger(__name__)

BYTES_PER_MB = 1024 * 1024
PROGRESS_INTERVAL_SEC = 0.3
HTTP_WRITE_TIMEOUT_SEC = 5.0
HTTP_POOL_TIMEOUT_SEC = 5.0

ProgressCallback = Callable[[int, float, int], Awaitable[None]]

_SSL_CONTEXT: ssl.SSLContext | None = None
_SSL_LOCK = threading.Lock()


def _get_ssl_context() -> ssl.SSLContext:
    """全局共享 SSL 上下文，避免高并发下重复加载系统根证书阻塞事件循环。"""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        with _SSL_LOCK:
            if _SSL_CONTEXT is None:
                _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


@dataclass(frozen=True)
class NodeTarget:
    name: str
    port: int
    index: int
    delay_ms: int | None = None


@dataclass
class NodeResult:
    name: str
    index: int
    status: str = "pending"
    total_bytes: int = 0
    duration_sec: float = 0.0
    avg_bytes_per_sec: float = 0.0
    peak_bytes_per_sec: float = 0.0
    delay_ms: int | None = None
    error_message: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def speed_mb(self) -> float:
        return self.avg_bytes_per_sec / BYTES_PER_MB

    @property
    def peak_mb(self) -> float:
        return self.peak_bytes_per_sec / BYTES_PER_MB


class SpeedTester:
    """并发测速器：每个节点通过独立本地端口访问测速 URL。"""

    def __init__(
        self,
        max_concurrency: int = 128,
        download_urls: tuple[str, ...] = ("https://speed.cloudflare.com/__down?bytes=20971520",),
        chunk_size: int = 65536,
        first_byte_timeout_sec: float = DEFAULT_FIRST_BYTE_TIMEOUT_SEC,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._download_urls = download_urls
        self._chunk_size = chunk_size
        self._first_byte_timeout_sec = first_byte_timeout_sec
        self._clients: dict[int, httpx.AsyncClient] = {}

    def _get_client(self, target: NodeTarget) -> httpx.AsyncClient:
        if target.port not in self._clients:
            proxy_url = f"http://127.0.0.1:{target.port}"
            timeout = httpx.Timeout(
                connect=self._first_byte_timeout_sec,
                read=self._first_byte_timeout_sec,
                write=HTTP_WRITE_TIMEOUT_SEC,
                pool=HTTP_POOL_TIMEOUT_SEC,
            )
            self._clients[target.port] = httpx.AsyncClient(
                proxy=proxy_url,
                timeout=timeout,
                follow_redirects=True,
                verify=_get_ssl_context(),
                trust_env=False,
            )
        return self._clients[target.port]

    async def close(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)

    async def _open_proxy_stream(self, target: NodeTarget) -> AsyncIterator[bytes]:
        client = self._get_client(target)
        last_error: httpx.HTTPError | None = None
        for url in self._download_urls:
            try:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    async for chunk in resp.aiter_bytes(chunk_size=self._chunk_size):
                        yield chunk
                return
            except httpx.HTTPError as exc:
                last_error = exc
                logger.debug("节点 %s 测速源 %s 失败，尝试备用源: %s", target.name, url, exc)
                continue
        if last_error is not None:
            raise last_error

    async def measure_node(
        self,
        target: NodeTarget,
        profile: SpeedProfile,
        on_progress: ProgressCallback | None = None,
    ) -> NodeResult:
        result = NodeResult(name=target.name, index=target.index, delay_ms=target.delay_ms)
        start = time.perf_counter()
        last_report = start
        window_bytes = 0
        status = "done"
        stream = self._open_proxy_stream(target)
        try:
            while result.total_bytes < profile.max_bytes:
                remaining = profile.max_duration_sec - (time.perf_counter() - start)
                if remaining <= 0:
                    break
                try:
                    chunk = await asyncio.wait_for(stream.__anext__(), timeout=remaining)
                except StopAsyncIteration:
                    break
                now = time.perf_counter()
                result.total_bytes += len(chunk)
                window_bytes += len(chunk)
                if on_progress and (now - last_report) >= PROGRESS_INTERVAL_SEC:
                    instant_speed = window_bytes / (now - last_report)
                    if instant_speed > result.peak_bytes_per_sec:
                        result.peak_bytes_per_sec = instant_speed
                    await on_progress(target.index, instant_speed, result.total_bytes)
                    last_report = now
                    window_bytes = 0
            if result.total_bytes == 0:
                status = "timeout"
                result.error_message = f"{profile.max_duration_sec:.0f}秒内未收到数据（节点延迟过高或测速源受限）"
        except asyncio.TimeoutError:
            if result.total_bytes > 0:
                status = "done"
            else:
                status = "timeout"
                result.error_message = f"{profile.max_duration_sec:.0f}秒内未收到数据（节点延迟过高或测速源受限）"
        except (httpx.HTTPError, OSError) as exc:
            status = "error"
            result.error_message = str(exc) or type(exc).__name__
            logger.info("节点 %s 下载测速失败: %s", target.name, result.error_message)
        finally:
            try:
                await stream.aclose()
            except RuntimeError as exc:
                logger.debug("关闭测速流时忽略状态异常: %s", exc)
            result.duration_sec = max(time.perf_counter() - start, 1e-6)
            result.status = status
            result.avg_bytes_per_sec = result.total_bytes / result.duration_sec
            if result.peak_bytes_per_sec < result.avg_bytes_per_sec:
                result.peak_bytes_per_sec = result.avg_bytes_per_sec
        return result

    async def _worker(
        self,
        target: NodeTarget,
        profile: SpeedProfile,
        queue: asyncio.Queue[dict[str, Any]],
    ) -> None:
        async with self._semaphore:
            async def _report(idx: int, bps: float, total: int) -> None:
                await queue.put({"type": "progress", "index": idx, "bytes_per_sec": bps, "total_bytes": total})

            await queue.put({"type": "node_start", "index": target.index})
            try:
                result = await self.measure_node(target, profile, on_progress=_report)
            except Exception as exc:
                logger.exception("节点 %s 测速发生未预期异常", target.name)
                result = NodeResult(
                    name=target.name,
                    index=target.index,
                    status="error",
                    delay_ms=target.delay_ms,
                    error_message=str(exc) or type(exc).__name__,
                )
            await queue.put({"type": "node_done", "result": result})

    @staticmethod
    def _build_summary(results: list[NodeResult], elapsed: float) -> dict[str, Any]:
        done = [r for r in results if r.status == "done" and r.avg_bytes_per_sec > 0]
        speeds = sorted((r.avg_bytes_per_sec for r in done), reverse=True)
        return {
            "total": len(results),
            "success": len(done),
            "failed": len(results) - len(done),
            "max_mb_per_sec": round(speeds[0] / BYTES_PER_MB, 2) if speeds else 0.0,
            "avg_mb_per_sec": round((sum(speeds) / len(speeds)) / BYTES_PER_MB, 2) if speeds else 0.0,
            "elapsed_sec": round(elapsed, 3),
        }

    async def run_all(
        self, targets: list[NodeTarget], profile: SpeedProfile
    ) -> AsyncIterator[dict[str, Any]]:
        start = time.perf_counter()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        ordered_targets = sorted(targets, key=lambda t: (t.delay_ms is None, t.delay_ms or 0))
        yield {"type": "start", "total": len(targets)}

        tasks = [asyncio.create_task(self._worker(t, profile, queue)) for t in ordered_targets]
        results: list[NodeResult] = []
        try:
            while len(results) < len(targets):
                event = await queue.get()
                if event["type"] == "node_done":
                    results.append(event["result"])
                    yield {"type": "node_done", "result": self._serialize_result(event["result"])}
                else:
                    yield event
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()

        summary = self._build_summary(results, time.perf_counter() - start)
        yield {"type": "finished", "summary": summary}

    @staticmethod
    def _serialize_result(result: NodeResult) -> dict[str, Any]:
        return {
            "name": result.name,
            "index": result.index,
            "status": result.status,
            "total_bytes": result.total_bytes,
            "duration_sec": round(result.duration_sec, 3),
            "avg_bytes_per_sec": round(result.avg_bytes_per_sec, 2),
            "avg_mb_per_sec": round(result.speed_mb, 3),
            "peak_bytes_per_sec": round(result.peak_bytes_per_sec, 2),
            "peak_mb_per_sec": round(result.peak_mb, 3),
            "delay_ms": result.delay_ms,
            "error_message": result.error_message,
        }
