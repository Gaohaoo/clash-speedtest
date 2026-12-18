"""端到端真实测速验证脚本（调用本地运行的测速服务）。"""

import json
import sys

import httpx


def main(port: int = 8766) -> None:
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(timeout=30) as client:
        subs = client.get(f"{base}/api/subscriptions").json()
        profiles = subs.get("data", [])
        if not profiles:
            print("未找到 Clash Verge 本地订阅")
            return
        current = next((s for s in profiles if s["is_current"]), profiles[0])
        print(f"使用订阅: {current['name']}")

        resp = client.post(
            f"{base}/api/speedtest/start",
            json={"source": "verge", "file_path": current["file_path"], "profile": "fast"},
        )
        task_id = resp.json()["data"]["task_id"]
        results = []
        with client.stream("GET", f"{base}/api/speedtest/stream/{task_id}", timeout=60) as stream:
            for line in stream.iter_lines():
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                if ev["type"] == "init":
                    print(f"节点总数: {len(ev['nodes'])}")
                elif ev["type"] == "delays":
                    alive = sum(1 for d in ev["delays"] if d["delay_ms"])
                    print(f"延迟测试完成: {alive} 个节点有响应")
                elif ev["type"] == "node_done":
                    results.append(ev["result"])
                elif ev["type"] == "finished":
                    print(f"测速汇总: {ev['summary']}")
                    top = sorted(results, key=lambda x: -x["avg_mb_per_sec"])[:5]
                    for item in top:
                        name = item["name"][:28]
                        print(f"  {name:30s} 延迟={item['delay_ms']}ms 速度={item['avg_mb_per_sec']:.2f} MB/s ({item['status']})")
                    return
                elif ev["type"] in ("error", "stopped"):
                    print(f"任务结束: {ev.get('message')}")
                    return


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8766)
