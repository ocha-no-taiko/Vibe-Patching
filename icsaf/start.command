#!/bin/zsh
# ダブルクリックで起動。止めるときは Ctrl+C か、このウインドウを閉じる。
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PORT=$(python3 -c 'import json; print(json.load(open("config.json")).get("stage_port", 8000))')
(sleep 2; open "http://127.0.0.1:${PORT}/") &
exec caffeinate -i python3 server.py
