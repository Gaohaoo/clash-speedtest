"""验证跨订阅测速、切换节点、再切回原订阅的完整流程。"""

import json
from pathlib import Path

import httpx
import yaml

BASE = "http://127.0.0.1:8766"
VERGE = Path(r"C:\Users\Administrator\AppData\Roaming\io.github.clash-verge-rev.clash-verge-rev")


def run_speedtest(client: httpx.Client, file_path: str) -> list[dict]:
    resp = client.post(f"{BASE}/api/speedtest/start", json={"source": "verge", "file_path": file_path, "profile": "fast"})
    task_id = resp.json()["data"]["task_id"]
    results = []
    with client.stream("GET", f"{BASE}/api/speedtest/stream/{task_id}", timeout=60) as stream:
        for line in stream.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            if ev["type"] == "node_done":
                results.append(ev["result"])
            elif ev["type"] == "finished":
                return sorted(results, key=lambda x: -x["avg_mb_per_sec"])
    return results


def main() -> None:
    meta = yaml.safe_load((VERGE / "profiles.yaml").read_text(encoding="utf-8"))
    orig_uid = meta["current"]
    orig_profile = next(p for p in meta["items"] if p["uid"] == orig_uid)
    orig_node = next((s["now"] for s in orig_profile.get("selected", []) if s["name"] == orig_profile["name"]), None)
    print(f"原订阅: {orig_profile['name']} | 原节点: {orig_node}")

    with httpx.Client(timeout=30) as client:
        subs = client.get(f"{BASE}/api/subscriptions").json()["data"]
        target = next(p for p in subs if p["name"] == "速鹰666")
        results = run_speedtest(client, target["file_path"])
        print(f"速鹰666 测速完成: {len(results)} 个节点")
        # 回放历史事件验证
        active = client.get(f"{BASE}/api/speedtest/active", params={"file_path": target["file_path"]}).json()
        print("任务记录:", active["data"])

        best = next((r for r in results if r["avg_mb_per_sec"] > 0), None)
        if not best:
            print("无可用节点，跳过切换测试")
            return
        sw = client.post(f"{BASE}/api/clash/switch", json={"file_path": target["file_path"], "node_name": best["name"]})
        print("切换到速鹰666:", sw.json())
        cur = yaml.safe_load((VERGE / "profiles.yaml").read_text(encoding="utf-8"))
        print("切换后 current == 速鹰666:", cur["current"] == target["uid"])

        orig_path = next(p["file_path"] for p in subs if p["uid"] == orig_uid)
        back = client.post(f"{BASE}/api/clash/switch", json={"file_path": orig_path, "node_name": orig_node})
        print("切回原订阅:", back.json())
        final = yaml.safe_load((VERGE / "profiles.yaml").read_text(encoding="utf-8"))
        print("已恢复原订阅:", final["current"] == orig_uid)


if __name__ == "__main__":
    main()
