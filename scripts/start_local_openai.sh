#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

: "${AGENTOS_HOST:=0.0.0.0}"
: "${AGENTOS_PORT:=6006}"
: "${OPENAI_HOST:=0.0.0.0}"
: "${OPENAI_PORT:=7001}"
: "${OPENAI_COMPAT_API_KEY:=your-local-key}"
: "${OPENAI_COMPAT_MODEL:=knowdeep-report}"
: "${OPENAI_COMPAT_WORKFLOW_ID:=report_q4_financial}"
: "${OPENAI_COMPAT_WEB_MODE:=auto}"

export OPENAI_COMPAT_API_KEY
export OPENAI_COMPAT_MODEL
export OPENAI_COMPAT_WORKFLOW_ID
export OPENAI_COMPAT_WEB_MODE

cleanup() {
  trap - INT TERM EXIT
  if [[ -n "${OPENAI_PID:-}" ]] && kill -0 "${OPENAI_PID}" 2>/dev/null; then
    kill "${OPENAI_PID}" 2>/dev/null || true
  fi
  if [[ -n "${AGENTOS_PID:-}" ]] && kill -0 "${AGENTOS_PID}" 2>/dev/null; then
    kill "${AGENTOS_PID}" 2>/dev/null || true
  fi
  wait || true
}

trap cleanup INT TERM EXIT

echo "[start] AgentOS http://${AGENTOS_HOST}:${AGENTOS_PORT}"
uvicorn agent_os_app:app --host "${AGENTOS_HOST}" --port "${AGENTOS_PORT}" &
AGENTOS_PID=$!

echo "[start] OpenAI compat http://${OPENAI_HOST}:${OPENAI_PORT}/v1"
uvicorn openai_compat_app:app --host "${OPENAI_HOST}" --port "${OPENAI_PORT}" &
OPENAI_PID=$!

echo "[info] API key: ${OPENAI_COMPAT_API_KEY}"
echo "[info] workflow_id: ${OPENAI_COMPAT_WORKFLOW_ID}"
echo "[info] web_mode: ${OPENAI_COMPAT_WEB_MODE}"
echo "[info] Press Ctrl+C to stop all services"

wait -n "${AGENTOS_PID}" "${OPENAI_PID}"
echo "[error] One service exited unexpectedly"
exit 1
