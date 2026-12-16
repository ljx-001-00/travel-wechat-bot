#!/usr/bin/env bash
# 非 systemd 容器兜底：用 tmux 拉起 app 与隧道守护（可重复执行，已有会话不重复启动）。
# 用法：APP_DIR=/opt/travel_api bash deploy/start-tmux.sh
set -u

APP_DIR="${APP_DIR:-/opt/travel_api}"
cd "$APP_DIR" || exit 1
mkdir -p logs

if ! command -v tmux >/dev/null 2>&1; then
  echo "[ERROR] 未安装 tmux"
  exit 1
fi

if ! tmux has-session -t travel-api 2>/dev/null; then
  tmux new-session -d -s travel-api \
    "cd $APP_DIR && set -a && . ./.env && set +a && exec $APP_DIR/.venv/bin/python $APP_DIR/app.py >> $APP_DIR/logs/app.log 2>&1"
fi

if ! tmux has-session -t altr-tunnel 2>/dev/null; then
  tmux new-session -d -s altr-tunnel \
    "cd $APP_DIR && set -a && . ./.env && set +a && exec $APP_DIR/deploy/tunnel-supervisor.sh"
fi

tmux ls
