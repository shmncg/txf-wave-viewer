@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在啟動 台指近全 即時 K 線看盤系統 (http://127.0.0.1:8000) ...
start "" "http://127.0.0.1:8000"
python -m uvicorn app:app --host 127.0.0.1 --port 8000
