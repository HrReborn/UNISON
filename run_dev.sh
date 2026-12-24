#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "[1/2] Creating Python virtual environment (.venv)..."
  python3 -m venv .venv
  echo "[2/2] Installing dependencies..."
  .venv/bin/pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ || .venv/bin/pip install -r requirements.txt
fi

echo "Starting CAD Workbench Dev Server at http://127.0.0.1:8765 ..."
cd demo
../.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8765 --reload
