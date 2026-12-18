@echo off
chcp 65001 >nul
title Clash 订阅节点测速
cd /d "%~dp0"
echo 正在启动 Clash 节点测速服务，浏览器将自动打开...
start "" http://127.0.0.1:8766
python -m uvicorn src.server:app --host 127.0.0.1 --port 8766
pause
