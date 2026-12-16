#!/usr/bin/env bash
# 健康巡检：本机 /health 失败 → 重启 travel-api；
# 配了 TUNNEL_URL 时再探测公网 /health，失败 → 重启 altr-tunnel。
# 由 healthcheck.timer 每 2 分钟触发，或 crontab: */2 * * * * /opt/travel_api/deploy/healthcheck.sh
set -u

APP_DIR="${APP_DIR:-/opt/travel_api}"
PORT="${PORT:-8080}"
LOG_DIR="${LOG_DIR:-$APP_DIR/logs}"
LOG_FILE="$LOG_DIR/healthcheck.log"
HEALTH_URL="http://127.0.0.1:${PORT}/health"
mkdir -p "$LOG_DIR"

log() { echo "[$(date '+%F %T')] $*" >> "$LOG_FILE"; }

# 环境没传 TUNNEL_URL 时，从 .env 里读
if [ -z "${TUNNEL_URL:-}" ] && [ -f "$APP_DIR/.env" ]; then
  TUNNEL_URL=$(grep -E '^TUNNEL_URL=' "$APP_DIR/.env" | tail -n1 | cut -d= -f2- || true)
  TUNNEL_URL="${TUNNEL_URL%\"}"; TUNNEL_URL="${TUNNEL_URL#\"}"
fi
TUNNEL_URL="${TUNNEL_URL:-}"

has_systemd_unit() {
  command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "$1" 2>/dev/null | grep -q "^$1"
}

restart_api() {
  log "本机 /health 检查失败，重启 travel-api"
  if has_systemd_unit travel-api.service; then
    systemctl restart travel-api >> "$LOG_FILE" 2>&1
  else
    # 非 systemd 兜底：杀掉旧进程后用 nohup 拉起
    pkill -f "$APP_DIR/app.py" >> "$LOG_FILE" 2>&1 || true
    sleep 1
    ( cd "$APP_DIR" && nohup "$APP_DIR/.venv/bin/python" "$APP_DIR/app.py" >> "$LOG_DIR/app.log" 2>&1 & )
  fi
}

restart_tunnel() {
  log "公网隧道 /health 检查失败（${TUNNEL_URL%/}/health），重启 altr-tunnel"
  if has_systemd_unit altr-tunnel.service; then
    systemctl restart altr-tunnel >> "$LOG_FILE" 2>&1
  else
    pkill -f "tunnel-supervisor.sh" >> "$LOG_FILE" 2>&1 || true
    pkill -f "altr tunnel $PORT" >> "$LOG_FILE" 2>&1 || true
    sleep 1
    nohup "$APP_DIR/deploy/tunnel-supervisor.sh" >> "$LOG_FILE" 2>&1 &
  fi
}

# ---- 1. 本机检查 ----
if curl -fsS --max-time 5 "$HEALTH_URL" 2>/dev/null | grep -q '"status": *"ok"'; then
  log "OK 本机 $HEALTH_URL"
else
  restart_api
fi

# ---- 2. 公网隧道检查（可选，配了 TUNNEL_URL 才做）----
if [ -n "$TUNNEL_URL" ]; then
  TUNNEL_HEALTH="${TUNNEL_URL%/}/health"
  if curl -fsS --max-time 8 "$TUNNEL_HEALTH" 2>/dev/null | grep -q '"status": *"ok"'; then
    log "OK 隧道 $TUNNEL_HEALTH"
  else
    restart_tunnel
  fi
fi
