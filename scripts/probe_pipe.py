"""探测运行中的 mihomo 命名管道 HTTP API。"""

import os
import sys
from pathlib import Path


def find_pipe() -> str:
    for name in os.listdir(r"\\.\pipe\\"):
        if name.startswith("verge-mihomo-"):
            return r"\\.\pipe\\" + name
    raise RuntimeError("未找到 verge-mihomo 管道")


def call_pipe(pipe: str, method: str, path: str, body: bytes = b"") -> bytes:
    headers = [
        f"{method} {path} HTTP/1.1",
        "Host: localhost",
        "Authorization: Bearer set-your-secret",
        "Connection: close",
    ]
    if body:
        headers.append(f"Content-Length: {len(body)}")
        headers.append("Content-Type: application/json")
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode() + body
    with open(pipe, "r+b", buffering=0) as f:
        f.write(raw)
        chunks = []
        while True:
            data = f.read(65536)
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


if __name__ == "__main__":
    pipe_path = find_pipe()
    print("PIPE:", pipe_path)
    method = sys.argv[1] if len(sys.argv) > 1 else "GET"
    path = sys.argv[2] if len(sys.argv) > 2 else "/version"
    payload = sys.argv[3].encode() if len(sys.argv) > 3 else b""
    resp = call_pipe(pipe_path, method, path, payload)
    print(resp.decode("utf-8", errors="replace")[:600])
