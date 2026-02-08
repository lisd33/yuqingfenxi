# YuqingFenxi (OpenAI-Compatible API Only)

这个仓库现在只保留一种运行方式：`openai_compat_app.py` 提供 OpenAI 兼容接口。

## Quick Start

一键启动：

```bash
./scripts/start_openai_only.sh
```

手动启动：

```bash
export OPENAI_COMPAT_API_KEY="your-local-key"
export OPENAI_COMPAT_MODEL="舆情分析-报告"
export OPENAI_COMPAT_WORKFLOW_ID="yuqing_public_opinion_report"
export OPENAI_COMPAT_WEB_MODE="auto"
uvicorn openai_compat_app:app --host 0.0.0.0 --port 7001
```

默认服务地址：
- Base URL: `http://localhost:7001/v1`
- Models: `GET /v1/models`
- Chat Completions: `POST /v1/chat/completions`
- Static files: `GET /workspace/...`

## Runtime Behavior

- 每次请求默认输出到 `workspace/runs/<run_id>/report.md`。
- 上传文件（`files` / `attachments` / `input_file`）会落盘到 `workspace/runs/<run_id>/uploads/` 并注入 `input_paths`。
- 图片会被整理到 `workspace/runs/<run_id>/assets/`，并统一英文命名（如 `image_001.png`）。
- 回复文本会附带：
  - 在线报告链接
  - 打包下载链接（`report_bundle.zip`，包含 `report.md` + `assets`）

## Web Mode

`OPENAI_COMPAT_WEB_MODE`:
- `auto`：有文件输入则 `use_web=false`，无文件则 `use_web=true`
- `always`：始终联网
- `never`：始终不联网

## Quick Test

```bash
curl http://localhost:7001/v1/chat/completions \
  -H "Authorization: Bearer your-local-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "舆情分析-报告",
    "messages": [{"role": "user", "content": "生成舆情分析简报"}]
  }'
```

## Open WebUI

- Base URL: `http://<your-host>:7001/v1`
- API Key: `your-local-key`
