#!/usr/bin/env bash
# 测试管理平台 · 更新并后台重启脚本
#
# 用法（在服务器上，仓库根目录执行）：
#   bash scripts/update.sh
#
# 做了什么：
#   1. git pull 拉取最新代码（含开发机构建好的 frontend/dist）
#   2. 若 requirements.txt 有变化，自动重装后端依赖
#   3. 停掉旧进程（按 app.pid），用 nohup 后台重启，日志写 app.log
#
# 端口：默认 4173，可用环境变量覆盖：PORT=8000 bash scripts/update.sh
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PORT="${PORT:-4173}"
BACKEND="$ROOT/backend"
VENV="$BACKEND/.venv"
PIDFILE="$ROOT/app.pid"
LOGFILE="$ROOT/app.log"

if [ ! -x "$VENV/bin/uvicorn" ]; then
  echo "!! 未找到虚拟环境 $VENV。请先跑一次首次部署：bash scripts/deploy.sh" >&2
  exit 1
fi

# ---- 1. 拉取最新代码，顺带看 requirements 是否变化 ----
echo "==> git pull"
REQ_STAMP="$VENV/.qalab-requirements-hash"

# 拉取封装：应对到 GitHub 的偶发 TLS 握手中断
#   (gnutls_handshake() failed / TLS connection was non-properly terminated)
# 策略：正常重试 3 次；仍失败则临时降 HTTP/1.1 再试 2 次（HTTP/2 握手不稳时有效）。
robust_git_pull() {
  local i
  for i in 1 2 3; do
    if git pull; then return 0; fi
    echo "   git pull 第 $i 次失败，3 秒后重试…" >&2
    sleep 3
  done
  echo "   多次失败，改用 HTTP/1.1 重试（应对 HTTP/2 握手中断）…" >&2
  for i in 1 2; do
    if git -c http.version=HTTP/1.1 -c http.postBuffer=524288000 pull; then return 0; fi
    echo "   HTTP/1.1 第 $i 次失败，3 秒后重试…" >&2
    sleep 3
  done
  echo "!! git pull 反复失败。多为服务器到 GitHub 的网络问题，可稍后重试，" >&2
  echo "   或改用 SSH 远程：git remote set-url origin git@github.com:lixueyuan1121-ops/test-management-platform.git" >&2
  return 1
}
robust_git_pull
REQ_HASH="$(git hash-object "$BACKEND/requirements.txt")"

# ---- 1.5 同步已安装日报 skill 的仓库适配器 ----
# 原始 skill 仍保存在服务器私有目录，适配器和样式随代码发布自动更新。
echo "==> 同步任务日报 skill 适配器"
"$VENV/bin/python" "$BACKEND/scripts/install_task_daily_report_skill.py" --sync --quiet

# ---- 2. 依赖变化才重装 ----
if [ ! -r "$REQ_STAMP" ] || [ "$(cat "$REQ_STAMP")" != "$REQ_HASH" ]; then
  echo "==> 同步当前版本的后端依赖"
  "$VENV/bin/pip" install -r "$BACKEND/requirements.txt"
  echo "$REQ_HASH" > "$REQ_STAMP"
else
  echo "==> requirements.txt 无变化，跳过装依赖"
fi

# ---- 3. 停旧进程 ----
if [ -f "$PIDFILE" ]; then
  OLD_PID="$(cat "$PIDFILE" 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "==> 停止旧进程 PID=$OLD_PID"
    kill "$OLD_PID" 2>/dev/null || true
    # 等待优雅退出，最多 5 秒
    for _ in 1 2 3 4 5; do
      kill -0 "$OLD_PID" 2>/dev/null || break
      sleep 1
    done
    kill -9 "$OLD_PID" 2>/dev/null || true
  fi
  rm -f "$PIDFILE"
fi

# ---- 3.5 端口兜底：杀掉仍占用 $PORT 的任何进程（孤儿进程 / 手动起的 / pid 对不上）----
free_port() {
  local pids=""
  if command -v lsof >/dev/null 2>&1; then
    pids="$(lsof -ti:"$PORT" 2>/dev/null || true)"
  elif command -v fuser >/dev/null 2>&1; then
    pids="$(fuser "$PORT"/tcp 2>/dev/null || true)"
  else
    echo "   （无 lsof/fuser，跳过端口占用检查）"
    return 0
  fi
  if [ -n "$pids" ]; then
    echo "==> 端口 $PORT 被占用 (PID: $pids)，正在清理"
    kill $pids 2>/dev/null || true
    sleep 2
    # 复查仍在的强杀
    local still=""
    if command -v lsof >/dev/null 2>&1; then
      still="$(lsof -ti:"$PORT" 2>/dev/null || true)"
    fi
    [ -n "$still" ] && { echo "   仍占用，强杀 (PID: $still)"; kill -9 $still 2>/dev/null || true; }
  fi
}
free_port

# ---- 4. 后台重启 ----
echo "==> 后台启动 uvicorn (端口 $PORT)"
if [ -f "$LOGFILE" ]; then
  mv "$LOGFILE" "${LOGFILE}.$(date +%Y%m%d-%H%M%S).$$"
fi
cd "$BACKEND"
nohup "$VENV/bin/uvicorn" app.main:app --host 0.0.0.0 --port "$PORT" > "$LOGFILE" 2>&1 &
NEW_PID=$!
echo "$NEW_PID" > "$PIDFILE"

# 等几秒确认起得来
sleep 4
if kill -0 "$NEW_PID" 2>/dev/null; then
  echo "==> 已启动 PID=$NEW_PID"
  echo "    日志: tail -f $LOGFILE"
  echo "    验证: curl http://127.0.0.1:$PORT/api/health"
  echo "    访问: http://<服务器IP>:$PORT"
else
  echo "!! 进程未能持续运行，请查看日志：" >&2
  tail -n 30 "$LOGFILE" >&2
  exit 1
fi
