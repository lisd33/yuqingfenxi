#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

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

echo "[start] OpenAI compat http://${OPENAI_HOST}:${OPENAI_PORT}/v1"
echo "[info] API key: ${OPENAI_COMPAT_API_KEY}"
echo "[info] workflow_id: ${OPENAI_COMPAT_WORKFLOW_ID}"
echo "[info] web_mode: ${OPENAI_COMPAT_WEB_MODE}"

exec uvicorn openai_compat_app:app --host "${OPENAI_HOST}" --port "${OPENAI_PORT}"
