# KnowDeep + AgentOS (MCP Enabled)

`workflow_report.py` remains the core workflow implementation.  
This repo now adds an AgentOS entrypoint that exposes the workflow via MCP.

## Start AgentOS

```bash
fastapi dev agent_os_app.py --port 6006
```

or

```bash
uvicorn agent_os_app:app --reload --host 0.0.0.0 --port 6006
```

After startup:
- AgentOS base: `http://localhost:6006`
- MCP endpoint: `http://localhost:6006/mcp`

## Local OpenAI-Compatible API

Run local OpenAI-compatible wrapper (API key format):

One-click startup:

```bash
./scripts/start_local_openai.sh
```

OpenAI-only startup (without AgentOS process):

```bash
./scripts/start_openai_only.sh
```

Or run manually:

```bash
export OPENAI_COMPAT_API_KEY="your-local-key"
export OPENAI_COMPAT_MODEL="knowdeep-report"
export OPENAI_COMPAT_WORKFLOW_ID="report_q4_financial"
export OPENAI_COMPAT_WEB_MODE="auto"
uvicorn openai_compat_app:app --host 0.0.0.0 --port 7001
```

`OPENAI_COMPAT_WEB_MODE` options:
- `auto` (default): if request contains uploaded-file structures (`files`/`attachments`/user content file items) or `workspace/...` paths then `use_web=false`, otherwise `use_web=true`
- `always`: always use web research mode
- `never`: never use web research mode

Endpoints:
- `GET http://localhost:7001/v1/models`
- `POST http://localhost:7001/v1/chat/completions`
- `GET http://localhost:7001/workspace/...` (static files for report/images/package)

Response behavior:
- Each request writes report output to `workspace/runs/<run_id>/report.md` by default.
- Uploaded files from Open WebUI-style payloads (`files` / `attachments` / user `type=file`) are materialized to `workspace/runs/<run_id>/uploads/` and automatically injected into workflow `input_paths`.
- Image links in report markdown are rewritten to accessible URLs under `/workspace/...`.
- Assistant response appends:
  - online markdown report link
  - full package download link (`report_bundle.zip`, includes markdown + images)

Quick test:

```bash
curl http://localhost:7001/v1/chat/completions \
  -H "Authorization: Bearer your-local-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "knowdeep-report",
    "messages": [{"role": "user", "content": "生成财务简报"}]
  }'
```

Open WebUI config:
- Base URL: `http://<your-host>:7001/v1`
- API Key: `your-local-key`

## OpenAPI via mcpo (Minimal)

Keep MCP server as-is, and run mcpo to expose it as OpenAPI:

Install mcpo first (local runtime):

```bash
python -m pip install -U mcpo
```

```bash
mcpo --port 8000 --server-type "streamable-http" -- http://localhost:6006/mcp
```

After startup:
- OpenAPI base: `http://localhost:8000`
- OpenAPI docs: `http://localhost:8000/docs`

## MCP Message Format (JSON string)

Default workflow IDs for MCP `run_workflow` (all are accepted):

```text
report_q4_financial
generate_financial_report
report_generation_workflow
KnowDeepReportWorkflow
```

You can override IDs with env var `KNOWDEEP_AGENTOS_WORKFLOW_IDS` (comma-separated).

When calling workflow via MCP `run_workflow`, pass `message` as a JSON string:

```json
{
  "input_paths": ["workspace/source_1.md", "workspace/source_2.md"],
  "out": "workspace/report.md",
  "goal": "生成正式报表并突出关键指标与趋势",
  "use_web": false
}
```

Notes:
- `out` and `output_path` are both supported.
- Relative paths are normalized under `./workspace`.
- Non-JSON message is treated as `goal` text.

## Docker (AgentOS + MCP)

Build and run with Docker Compose:

```bash
docker compose up --build -d
```

Check logs:

```bash
docker compose logs -f agentos
```

After startup:
- AgentOS base: `http://localhost:6006`
- MCP endpoint: `http://localhost:6006/mcp`

## Docker (AgentOS + MCP + OpenAPI)

This adds mcpo to expose MCP as OpenAPI on port 8000.

```bash
docker compose up --build -d
```

After startup:
- OpenAPI base: `http://localhost:8000`
- OpenAPI docs: `http://localhost:8000/docs`

Stop:

```bash
docker compose down
```
