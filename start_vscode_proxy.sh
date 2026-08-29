#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
PROJECT_ROOT="$SCRIPT_DIR"

RUN_BG=0
RELOAD=0
for arg in "$@"; do
  case "$arg" in
    --bg|--background|-d) RUN_BG=1 ;;
    --reload|-w|--dev) RELOAD=1 ;;
  esac
done

# 端口与代理前缀（VS Code proxy 模式访问地址: code-server 域名 + /proxy/${PORT}/）
# 默认 17888，避开 treasure_bowl(3200/16888/19825/8000/8001) 与 endless-team(3100/11111)
PORT="${PORT:-17888}"
BASE_PATH="${APR_BASE_PATH:-/proxy/${PORT}/}"

echo "========================================="
echo "  Agentic Paper Reading - VS Code Proxy 模式"
echo "========================================="
echo ""
echo "  访问地址: code-server 域名 + /proxy/${PORT}/"
echo "  本机调试: http://127.0.0.1:${PORT}/"
echo "  BASE_PATH: ${BASE_PATH}"
[ "$RELOAD" = 1 ] && echo "  热更新: 已开启 (--reload)"
echo ""

LOG_DIR="$SCRIPT_DIR/logs"
PID_FILE="$SCRIPT_DIR/.vscode-proxy.pid"
LOG_FILE="$LOG_DIR/vscode-proxy.log"
mkdir -p "$LOG_DIR"

_process_cwd() {
  lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1
}

_pid_in_repo() {
  local cwd
  cwd="$(_process_cwd "$1")"
  [ -n "$cwd" ] && [[ "$cwd" == "$PROJECT_ROOT"/* || "$cwd" == "$PROJECT_ROOT" ]]
}

restart_service() {
  command -v lsof &>/dev/null || { echo "[WARN] lsof not found; skip restart check"; return 0; }
  local pids pid any=0
  pids=$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)
  for pid in $pids; do
    if _pid_in_repo "$pid"; then
      echo "[..] Stopping previous instance on port ${PORT} (PID: ${pid})..."
      kill "$pid" 2>/dev/null || true
      any=1
    else
      echo "[ERROR] Port ${PORT} 被其他项目占用 (PID: ${pid})，请换端口: PORT=xxxx ./start_vscode_proxy.sh"
      exit 1
    fi
  done
  if [ "$any" = 1 ]; then
    sleep 2
    pids=$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)
    for pid in $pids; do
      if _pid_in_repo "$pid"; then kill -9 "$pid" 2>/dev/null || true; fi
    done
    echo "[OK] Previous instance stopped"
    echo ""
  fi
}
restart_service

echo "[..] Syncing dependencies (uv sync)..."
uv sync --quiet
echo "[OK] Dependencies ready"
echo ""

# 直接用 venv 内的 python 启动，避免 uv run 包装层导致 kill 后遗留孤儿进程
PY="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "[ERROR] $PY 不存在，请先运行 uv sync"
  exit 1
fi

UVICORN_ARGS=(--host 0.0.0.0 --port "$PORT")
[ "$RELOAD" = 1 ] && UVICORN_ARGS+=(--reload)

if [ "$RUN_BG" = 1 ]; then
  echo "[..] Starting server in background on port ${PORT}..."
  echo "     Log: ${LOG_FILE}"
  nohup env APR_BASE_PATH="$BASE_PATH" "$PY" -m uvicorn app.main:app "${UVICORN_ARGS[@]}" >>"$LOG_FILE" 2>&1 &
  echo $! >"$PID_FILE"
  disown -h "$(cat "$PID_FILE")" 2>/dev/null || true

  ok=0
  for _ in $(seq 1 15); do
    if curl -sf -o /dev/null "http://127.0.0.1:${PORT}/"; then ok=1; break; fi
    sleep 1
  done
  if [ "$ok" = 1 ]; then
    echo "[OK] Server running (PID $(cat "$PID_FILE"))"
    echo "     Open: code-server 域名 + /proxy/${PORT}/"
  else
    echo "[WARN] Health check failed — see ${LOG_FILE}"
    echo "       tail -30 ${LOG_FILE}"
  fi
  exit 0
fi

echo "[..] Starting server in foreground (Ctrl+C to stop)..."
echo "     (后台运行: ./start_vscode_proxy.sh --bg)"
env APR_BASE_PATH="$BASE_PATH" "$PY" -m uvicorn app.main:app "${UVICORN_ARGS[@]}" &
SERVER_PID=$!

cleanup() {
  echo ""
  echo "Stopping server..."
  kill "$SERVER_PID" 2>/dev/null
  wait "$SERVER_PID" 2>/dev/null
  echo "[OK] Stopped"
  exit 0
}
trap cleanup SIGINT SIGTERM

while kill -0 "$SERVER_PID" 2>/dev/null; do sleep 1; done
cleanup
