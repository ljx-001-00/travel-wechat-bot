#!/usr/bin/env bash
# 一键安装 systemd 单元（假定代码在 /opt/travel_api，可用 APP_DIR 覆盖）：
#   sudo APP_DIR=/opt/travel_api bash deploy/install-systemd.sh
set -eu

APP_DIR="${APP_DIR:-/opt/travel_api}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
UNIT_DIR="/etc/systemd/system"

if [ ! -d /run/systemd/system ]; then
  echo "[WARN] 当前环境没有运行 systemd（PID1 不是 systemd），无法安装单元。"
  echo "       非 systemd 容器请改用：deploy/start-tmux.sh + crontab 方案（见 deploy-runbook.md 第 7 步）。"
  exit 1
fi

mkdir -p "$UNIT_DIR" "$APP_DIR/logs"
chmod +x "$SCRIPT_DIR"/*.sh

for unit in travel-api.service altr-tunnel.service healthcheck.service healthcheck.timer; do
  sed "s#/opt/travel_api#$APP_DIR#g" "$SCRIPT_DIR/$unit" > "$UNIT_DIR/$unit"
done

systemctl daemon-reload
systemctl enable --now travel-api.service altr-tunnel.service
systemctl enable --now healthcheck.timer
systemctl --no-pager --lines=5 status travel-api.service altr-tunnel.service healthcheck.timer || true
echo "已启用: travel-api.service / altr-tunnel.service / healthcheck.timer"
