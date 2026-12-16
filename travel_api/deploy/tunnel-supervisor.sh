#!/usr/bin/env bash
# Altare 隧道守护：隧道进程退出后自动重连（退避 2s→30s，稳定运行 60s 后重置）。
# 同时把隧道输出落日志，并把解析到的 https 地址写入 logs/tunnel_url.txt；
# 发现 URL 变更只在日志里告警（公众号后台的服务器配置仍需人工去改）。
#
# 可用环境变量：PORT（默认 8080）、LOG_DIR（默认 /opt/travel_api/logs）
set -u

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8080}"
LOG_DIR="${LOG_DIR:-$APP_DIR/logs}"
LOG_FILE="$LOG_DIR/tunnel.log"
URL_FILE="$LOG_DIR/tunnel_url.txt"
mkdir -p "$LOG_DIR"

log() { echo "[$(date '+%F %T')] $*" >> "$LOG_FILE"; }

backoff=2
while true; do
  start_ts=$(date +%s)
  log "启动隧道: altr tunnel $PORT"
  altr tunnel "$PORT" 2>&1 | tee -a "$LOG_FILE" >/dev/null
  code=${PIPESTATUS[0]}
  log "隧道进程退出 (exit=$code)"

  # 从日志里取最近一次出现的 https 地址，检测是否变化
  url=$(grep -oE 'https://[A-Za-z0-9._-]+' "$LOG_FILE" 2>/dev/null | tail -n1 || true)
  if [ -n "$url" ]; then
    if [ -f "$URL_FILE" ] && [ "$(cat "$URL_FILE" 2>/dev/null)" != "$url" ]; then
      log "[WARN] 隧道 URL 变更: $(cat "$URL_FILE") -> $url ；请到公众号后台更新服务器配置并重新启用"
    fi
    printf '%s\n' "$url" > "$URL_FILE"
  fi

  # 稳定运行超过 60 秒就重置退避，否则指数退避（2/4/8/16/30 封顶）
  runtime=$(( $(date +%s) - start_ts ))
  if [ "$runtime" -ge 60 ]; then
    backoff=2
  fi
  log "${backoff}s 后重连"
  sleep "$backoff"
  if [ "$runtime" -lt 60 ] && [ "$backoff" -lt 30 ]; then
    backoff=$(( backoff * 2 ))
    [ "$backoff" -gt 30 ] && backoff=30
  fi
done
