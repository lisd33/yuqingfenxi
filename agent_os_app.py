import os

from dotenv import load_dotenv

from agno.os import AgentOS

from src.workflow_report import build_workflow, _resolve_workspace


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _workflow_ids() -> list[str]:
    raw = os.getenv(
        "KNOWDEEP_AGENTOS_WORKFLOW_IDS",
        "report_q4_financial,generate_financial_report,report_generation_workflow,KnowDeepReportWorkflow",
    )
    ids: list[str] = []
    for item in raw.split(","):
        workflow_id = item.strip()
        if workflow_id and workflow_id not in ids:
            ids.append(workflow_id)
    if not ids:
        ids.append("generate_financial_report")
    return ids


load_dotenv()

workspace = _resolve_workspace()
default_use_web = _env_flag("KNOWDEEP_AGENTOS_DEFAULT_USE_WEB", default=False)
workflows = [
    build_workflow(workspace=workspace, use_web=default_use_web, workflow_id=workflow_id)
    for workflow_id in _workflow_ids()
]

agent_os = AgentOS(
    name="knowdeep-agentos",
    description="KnowDeep report workflow mounted on AgentOS with MCP enabled.",
    workflows=workflows,
    enable_mcp_server=True,
)

app = agent_os.get_app()
