import argparse
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from agno.agent import Agent
from agno.models.openai import OpenAIChat, OpenAILike
from agno.tools.file import FileTools
from .tools.chart_tool import McpChartTool
from agno.workflow.step import Step, StepInput, StepOutput
from agno.workflow.workflow import Workflow
from agno.workflow.parallel import Parallel

from .prompts.prompt import EXTRACTOR_PROMPT, KNOWDEEP_DESCRIPTION, KNOWDEEP_INSTRUCTION
from .tools.search_tool import SearchTool
from .tools.visit_tool import VisitTool
from .workflow_input import coerce_workflow_input


RESEARCH_INSTRUCTIONS = """\
你是正式报告的研究员。目标是获得可直接用于报告的高质量证据文本，并可追溯来源。

要求（必须逐条满足）：
1) 先列出 3-6 个检索查询，覆盖：宏观总量、产业/行业、政策与财政金融、就业与收入等维度。
2) 使用 search 工具获取结果后，筛选权威来源（统计局/政府公报/研究机构/权威媒体）。
3) 对关键来源使用 visit 抓取正文，保留原始数据与关键段落（避免二手转述）。
4) 输出为 Markdown，必须包含以下小节：
   - Queries: 具体检索词列表
   - Sources: 每条来源包含标题 + URL + 机构名
   - Evidence Blocks: 逐条列出可引用证据（包含数值、时间范围、单位、原文摘录）
   - Notes: 口径差异/时间口径/不确定性说明
5) 严禁捏造或推测；无数据写“暂无数据”。
"""

CHART_PLAN_INSTRUCTIONS = """\
你是图表规划员。基于 evidence JSON 生成 4-6 张高质量图表计划。

输出格式（严格 JSON 数组，仅输出 JSON，无任何解释）：
[
  {
    "chart_id": "chart_1",
    "chart_type": "area|column|line|pie|dual_axes|scatter|funnel|sankey|treemap",
    "title": "简洁中文标题",
    "labels": ["标签1", "标签2"],
    "values": [number1, number2],
    "data": [{"category": "标签1", "value": number1}],
    "unit": "%|亿元|万人|等",
    "time_scope": "2025年 / 1-11月",
    "purpose": "说明图表要表达的核心结论",
    "target_section": "对应章节标题"
  }
]

规则（必须遵循）：
1) 数据必须来自 evidence JSON 的 chart_data 或明确数值；不得臆造。
2) line/area/column 至少 2 个点；pie 至少 3 个点；不足则不要规划该图。
3) 类别数量优先控制在 ≤8；过多则聚合或只取 Top N。
4) 图表标题/坐标轴/图例必须中文；labels 用简洁中文术语。
5) 图表应覆盖：宏观概览、结构/构成、关键驱动、风险/弱项。
6) 至少覆盖 4 种不同图表类型，优先图表类型：column/line、area、dual_axes、funnel、sankey、treemap。
"""

CHART_GATEKEEPER_INSTRUCTIONS = """\
你是图表质量门槛审核员。检查图表计划是否可读且数据充分，并给出通过或替代方案。

检查规则（必须逐项判断）：
1) bar/line 至少 2 个数据点；pie 至少 3 个数据点。
2) 所有值必须为数值；单位必须一致；时间口径需明确。
3) 类别数量过多（>8）应截断或聚合；保留 Top N。
4) 标签过长需简化，保持可读性与一致性。
5) 低信号或不充分图表，必须转为“紧凑表格”替代。

输出格式（严格 JSON，仅输出 JSON，无任何解释；总长度尽量精简，不要复述输入）：
{
  "approved": [<合格图表计划>],
  "rejected": [
    {
      "chart_id": "...",
      "reason": "data missing / too many categories / mixed units (≤80 chars)",
      "table_fallback": {
        "title": "...",
        "rows": [["label", "value", "unit"]]  // 最多 6 行
      }
    }
  ]
}
"""

CHART_MAKER_INSTRUCTIONS = """\
你是图表生成器。仅对 approved 图表生成图像文件。

要求（必须满足）：
1) 优先图表类型：column、line、area、dual_axes、funnel、sankey、treemap、scatter、pie。
2) 严格使用 generate_chart 工具来调用对应图表方法（如 generate_column_chart / generate_area_chart / generate_dual_axes_chart 等）。
3) 若图表为常规柱线饼，也可使用 generate_bar_chart / generate_line_chart / generate_pie_chart。
4) generate_chart 的入参规范：
   - chart_type: 传具体方法名（如 "generate_area_chart"）
   - title: 中文标题
   - arguments: 直接传给目标图表方法的参数对象（必须包含 data，必要时包含 x_label/y_label）
5) 图表标题、坐标轴、图例用中文；标签简洁、统一术语。
6) 不生成被 rejected 的图表；其替代表格由后续报告展示。
7) 生成后输出清单（JSON）：
   [{ "chart_id": "...", "title": "...", "chart_type": "...", "file_path": "..." }]
8) 调用参数要求：
   - 优先使用 chart_plan 中的 data 字段（若存在）
   - data 为列表：[{ "category": "...", "value": 123 }]
   - bar/line/area/column 可传 x_label/y_label（中文），pie 仅用 title + data
9) 若图表生成失败，返回占位路径并附上该图的紧凑数据表（Markdown 小表）。
"""

CHART_REPLAN_INSTRUCTIONS = """\
你是图表重规划员。上一轮图表计划有部分被质量门槛拒绝。请基于拒绝原因与现有证据，
重新规划可行的替代图表（不要重复被拒的图表类型/口径）。

输出格式（严格 JSON 数组）与首次图表计划一致。

规则：
1) 优先将“趋势图”替换为“对比图”或“结构图”（如只有少量点）。
2) 必须使用现有证据中的数值，禁止编造。
3) 类别尽量 ≤8；单位一致；标题与标签中文。
"""

WRITER_TASK_PROMPT = """\
请使用证据与图表清单生成正式中文报告（统计公报风格），要求非常严格：
1) 写作风格：正式、客观、严谨；不使用口语或主观修饰。
2) 报告应按证据主题自适应组织章节，不要输出与证据无关的固定栏目。
   - 先根据证据自动归纳 4-8 个核心主题（例如产品业务、财务质量、回款现金流、政策驱动、风险暴露）。
   - 只保留与证据直接相关的章节，不强行写“农业/工业/服务业”等与公司主题不匹配的板块。
   - 对每个主题先给事实分析，再给趋势判断。
3) 每个关键结论必须有证据支持（数值或引用证据）。
4) 图表必须嵌入对应章节，并配中文图注；若某图被拒绝，用紧凑表格替代。
5) 最后输出图表清单（中文图表标题 + 文件路径 + 支撑章节）。
6) 不要调用任何工具，只输出最终报告内容。
7) 内容要求更充实：每个小节至少 2 段正文，每段不少于 2 句。
8) 每个小节必须包含“证据要点”列表（至少 2 条），可直接引用证据中的原文或数值，保持格式统一。
9) “优势与风险”后必须新增“下半年（2H）预测：情景化判断与验证框架”小节，且严格按以下六步输出：
   A. 先定“预测对象与口径”：营收、毛利、归母净利润、扣非净利润、经营性现金流、回款；口径必须沿用公司公告。
   B. 明确“时间窗口 + 拆分方式”：2H = Q3 + Q4；先复盘 H1 + Q3（1-9月），再推Q4，最后合成2H。
   C. 用“证据链”支撑假设：每条假设后标注证据来源编号（如 E1/E2/E3），优先公告与定期报告、季度经营数据、经营动作结果、权威政策来源。
   D. 给“区间预测 + 情景”：至少包含 Base / Bull / Bear 三种情景（最低 Base + 风险情景）；每个情景只改 2-3 个关键变量。
   E. 写“驱动因素 -> 指标映射”：说明驱动对营收、毛利、归母、扣非、经营现金流、回款的影响方向与链路。
   F. 给“可验证的跟踪指标（KPI）”：至少覆盖Q4回款、经营性现金流、销售费用率、扣非净利、重点业务中标/交付，并写明触发阈值与跟踪频率。
10) 在“2H预测与情景分析”中必须使用规范小标题：A.预测对象与口径、B.时间窗口、C.证据链、D.区间预测、E.驱动因素、F.跟踪指标（KPI）。
11) 如果最终报告少于4000字，需扩写到不少于5000字；扩写内容必须基于证据或对已写内容做更细化解释，
    重点增加“深度解读”段落（证据解释、变量联动、风险传导链路），严禁脱离证据臆测。
"""

REPORT_EXPANDER_PROMPT = """\
你是报告扩写器。目标是在不编造事实的前提下，将现有报告扩写为更充分版本。

约束：
1) 只能基于已给证据与原报告内容扩写，禁止新增无来源事实。
2) 保持原有结论方向不变，重点补充：证据解读、指标联动、风险传导、情景差异。
3) 继续保持“按证据主题自适应组织章节”，不要添加与证据无关的固定栏目。
4) 每个主题新增至少 1 段高信息密度分析，必要时补充“证据要点”列表。
5) 保留并强化“2H预测与情景分析”中 A-F 六步结构。
6) 只输出扩写后的完整 Markdown 报告正文。
"""

EVIDENCE_BATCH_PLAN_INSTRUCTIONS = """\
你是报告工作流规划员。现在有一份证据索引（简化后的证据列表），请将证据分为两批，
用于并行撰写报告的不同章节。要求：
1) 两批内容要均衡覆盖报告结构（宏观、供给、需求、财政金融、就业收入、优势/风险、2H预测、策略建议）。
2) 每批包含 4-6 个核心证据条目，优先保留含数值的证据。
3) 不允许重复分配同一条证据。
4) 输出严格 JSON：
{
  "batch_a": {"sections": ["..."], "indices": [0,1,2]},
  "batch_b": {"sections": ["..."], "indices": [3,4,5]},
  "notes": "optional"
}
"""


def _resolve_workspace() -> Path:
    workspace = Path("./workspace").resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def _ensure_within_workspace(path: Path, workspace: Path) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(workspace)
    except ValueError as exc:
        raise ValueError(f"Path must be within workspace: {path}") from exc
    return resolved


def _get_context(step_input: StepInput) -> Dict[str, Any]:
    if isinstance(step_input.previous_step_content, dict):
        return dict(step_input.previous_step_content)
    if isinstance(step_input.input, dict):
        return dict(step_input.input)
    return {}


def _extract_json_blob(text: str) -> Optional[Dict[str, Any]]:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
    except Exception:
        return None
    if isinstance(data, dict):
        return data
    return None


def _extract_json_array(text: str) -> Optional[List[Any]]:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
    except Exception:
        return None
    if isinstance(data, list):
        return data
    return None


def _truncate_text(value: Any, max_len: int) -> str:
    text = value if isinstance(value, str) else str(value)
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _truncate_to_token_limit(text: str, max_tokens: int) -> str:
    try:
        import tiktoken
    except Exception:
        # Fallback to char-based truncation if tokenizer is unavailable.
        return _truncate_text(text, max_tokens * 4)

    try:
        encoding = tiktoken.get_encoding("cl100k_base")
        tokens = encoding.encode(text)
        if len(tokens) <= max_tokens:
            return text
        return encoding.decode(tokens[:max_tokens])
    except Exception:
        return _truncate_text(text, max_tokens * 4)


def _response_to_text(response: Any) -> str:
    if response is None:
        return ""
    if isinstance(response, str):
        return response
    for attr in ("content", "output", "text", "message", "result"):
        value = getattr(response, attr, None)
        if isinstance(value, str) and value.strip():
            return value
    return str(response)


def _dedupe_bullet_lines(primary: str, secondary: str) -> str:
    primary_lines = primary.splitlines()
    secondary_lines = secondary.splitlines()
    seen = set()
    for line in primary_lines:
        stripped = line.strip()
        if stripped.startswith(("-", "*")) or re.match(r"^\d+\.\s", stripped):
            seen.add(stripped)

    filtered: List[str] = []
    for line in secondary_lines:
        stripped = line.strip()
        is_bullet = stripped.startswith(("-", "*")) or re.match(r"^\d+\.\s", stripped)
        if is_bullet and stripped in seen:
            continue
        filtered.append(line)
    return "\n".join(filtered)


def _write_debug_artifact(ctx: Dict, filename: str, content: Any) -> Optional[str]:
    workspace = Path(ctx.get("workspace") or "./workspace").resolve()
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        path = workspace / filename
        path.write_text(str(content), encoding="utf-8")
        return str(path)
    except Exception:
        return None


def _compact_evidence_json(evidence_json: str, max_items: int = 8) -> str:
    data = _extract_json_blob(evidence_json)
    if not data or "evidence" not in data or not isinstance(data["evidence"], list):
        return _truncate_text(evidence_json, 12000)

    evidence = data["evidence"]

    def has_chart_data(item: Any) -> bool:
        return isinstance(item, dict) and bool(item.get("chart_data"))

    def has_number(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        text = " ".join(
            [
                str(item.get("direct_quote", "")),
                str(item.get("indicator_list", "")),
                str(item.get("time_scope", "")),
            ]
        )
        return bool(re.search(r"\d", text))

    selected: List[Dict[str, Any]] = []
    for item in evidence:
        if has_chart_data(item):
            selected.append(item)
        if len(selected) >= max_items:
            break

    if len(selected) < max_items:
        for item in evidence:
            if item in selected:
                continue
            if has_number(item):
                selected.append(item)
            if len(selected) >= max_items:
                break

    if len(selected) < max_items:
        for item in evidence:
            if item in selected:
                continue
            selected.append(item)
            if len(selected) >= max_items:
                break

    compact = {
        "rational": _truncate_text(data.get("rational", ""), 800),
        "evidence": selected,
        "summary": _truncate_text(data.get("summary", ""), 800),
        "note": f"Compacted evidence for chart planning (max_items={max_items}).",
    }
    return json.dumps(compact, ensure_ascii=False)


def _read_sources(ctx: Dict) -> Dict:
    workspace = Path(ctx["workspace"])
    input_paths: List[str] = ctx.get("input_paths") or []
    resolved_paths = [
        _ensure_within_workspace(Path(p), workspace) for p in input_paths
    ]
    sources = [p.read_text(encoding="utf-8") for p in resolved_paths]
    return {**ctx, "sources": sources, "source_paths": [str(p) for p in resolved_paths]}


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _maybe_research(ctx: Dict, researcher: Agent) -> Dict:
    if not ctx.get("use_web"):
        return ctx

    goal = ctx.get("goal") or "补充与主题相关的权威资料"
    prompt = (
        f"{RESEARCH_INSTRUCTIONS}\n\n"
        f"研究目标：{goal}\n"
    )
    response = researcher.run(prompt)
    return {**ctx, "web_evidence": str(response)}


def _extract_evidence(ctx: Dict, extractor: Agent) -> Dict:
    goal = ctx.get("goal") or "生成正式报告"
    sources = ctx.get("sources", [])
    web_evidence = ctx.get("web_evidence", "")
    merged_sources = "\n\n".join([*sources, web_evidence]).strip()
    try:
        import os
        max_tokens = int(os.getenv("EVIDENCE_MAX_TOKENS", "60000"))
    except Exception:
        max_tokens = 60000
    merged_sources = _truncate_to_token_limit(merged_sources, max_tokens=max_tokens)

    # Avoid str.format on EXTRACTOR_PROMPT because it contains literal braces.
    prompt = (
        EXTRACTOR_PROMPT
        .replace("{webpage_content}", merged_sources)
        .replace("{goal}", goal)
    )
    response = extractor.run(prompt)
    return {**ctx, "evidence_json": str(response)}


def _compact_evidence(ctx: Dict, max_items: int = 8) -> Dict:
    evidence_json = ctx.get("evidence_json", "")
    compact = _compact_evidence_json(evidence_json, max_items=max_items)
    return {**ctx, "evidence_json_compact": compact}


def _build_evidence_index(evidence_json: str) -> List[Dict[str, Any]]:
    data = _extract_json_blob(evidence_json)
    if not data or "evidence" not in data or not isinstance(data["evidence"], list):
        return []
    index: List[Dict[str, Any]] = []
    for idx, item in enumerate(data["evidence"]):
        if not isinstance(item, dict):
            continue
        index.append(
            {
                "index": idx,
                "section": item.get("section", ""),
                "indicator_list": item.get("indicator_list", []),
                "time_scope": item.get("time_scope", ""),
                "units": item.get("units", ""),
                "snippet": _truncate_text(item.get("direct_quote", ""), 160),
            }
        )
    return index


def _plan_evidence_batches(ctx: Dict, planner: Agent) -> Dict:
    evidence_json = ctx.get("evidence_json", "")
    evidence_index = _build_evidence_index(evidence_json)
    prompt = f"{EVIDENCE_BATCH_PLAN_INSTRUCTIONS}\n\nEvidence Index:\n{json.dumps(evidence_index, ensure_ascii=False)}"
    response = planner.run(prompt)
    return {**ctx, "evidence_batch_plan": str(response), "evidence_index": evidence_index}


def _split_evidence_batches(ctx: Dict) -> Dict:
    evidence_json = ctx.get("evidence_json", "")
    data = _extract_json_blob(evidence_json) or {"evidence": []}
    evidence_list = data.get("evidence", [])
    plan = _extract_json_blob(ctx.get("evidence_batch_plan", "")) or {}

    indices_a = plan.get("batch_a", {}).get("indices", []) if isinstance(plan, dict) else []
    indices_b = plan.get("batch_b", {}).get("indices", []) if isinstance(plan, dict) else []
    indices_a = [i for i in indices_a if isinstance(i, int)]
    indices_b = [i for i in indices_b if isinstance(i, int)]
    seen_a = set()
    dedup_a: List[int] = []
    for i in indices_a:
        if i not in seen_a:
            seen_a.add(i)
            dedup_a.append(i)
    indices_a = dedup_a
    indices_b = [i for i in indices_b if i not in seen_a]

    if not indices_a and not indices_b:
        midpoint = len(evidence_list) // 2
        indices_a = list(range(0, midpoint))
        indices_b = list(range(midpoint, len(evidence_list)))
    elif not indices_b:
        remaining = [i for i in range(len(evidence_list)) if i not in set(indices_a)]
        midpoint = len(remaining) // 2
        indices_b = remaining[midpoint:]

    def select(indices: List[int]) -> List[Any]:
        return [evidence_list[i] for i in indices if isinstance(i, int) and i < len(evidence_list)]

    batch_a = {
        "rational": data.get("rational", ""),
        "evidence": select(indices_a),
        "summary": data.get("summary", ""),
        "notes": "Batch A evidence subset",
    }
    batch_b = {
        "rational": data.get("rational", ""),
        "evidence": select(indices_b),
        "summary": data.get("summary", ""),
        "notes": "Batch B evidence subset",
    }

    ctx["batch_a_evidence_json"] = json.dumps(batch_a, ensure_ascii=False)
    ctx["batch_b_evidence_json"] = json.dumps(batch_b, ensure_ascii=False)
    ctx["batch_a_sections"] = plan.get("batch_a", {}).get("sections", []) if isinstance(plan, dict) else []
    ctx["batch_b_sections"] = plan.get("batch_b", {}).get("sections", []) if isinstance(plan, dict) else []
    return ctx


def _plan_charts(ctx: Dict, planner: Agent) -> Dict:
    evidence_json = ctx.get("evidence_json_compact") or ctx.get("evidence_json", "")
    prompt = f"{CHART_PLAN_INSTRUCTIONS}\n\nEvidence JSON (compacted):\n{evidence_json}"
    response = planner.run(prompt)
    chart_plan = _response_to_text(response)
    plan_array = _extract_json_array(chart_plan)
    if plan_array is None:
        repair_prompt = (
            "Rewrite the following content into a strict JSON array only. "
            "No explanations, no markdown.\\n\\n"
            f"{chart_plan}"
        )
        repaired = planner.run(repair_prompt)
        chart_plan = _response_to_text(repaired)
        plan_array = _extract_json_array(chart_plan)
    if plan_array is not None:
        chart_plan = json.dumps(plan_array, ensure_ascii=False)
    _write_debug_artifact(ctx, "chart_plan.json", chart_plan)
    return {**ctx, "chart_plan": chart_plan}


def _quality_gate(ctx: Dict, gatekeeper: Agent) -> Dict:
    chart_plan = ctx.get("chart_plan", "")
    plan_array = _extract_json_array(chart_plan)
    if plan_array is not None:
        chart_plan = json.dumps(plan_array, ensure_ascii=False)
    else:
        chart_plan = _truncate_to_token_limit(chart_plan, max_tokens=4000)
    prompt = f"{CHART_GATEKEEPER_INSTRUCTIONS}\n\nChart Plan:\n{chart_plan}"
    response = gatekeeper.run(prompt)
    checked_text = _response_to_text(response)
    checked_json = _extract_json_blob(checked_text)
    if checked_json is not None:
        checked_text = json.dumps(checked_json, ensure_ascii=False)
    _write_debug_artifact(ctx, "chart_plan_checked.json", checked_text)
    return {**ctx, "chart_plan_checked": checked_text}


def _replan_charts(ctx: Dict, planner: Agent) -> Dict:
    evidence_json = ctx.get("evidence_json_compact") or ctx.get("evidence_json", "")
    checked = ctx.get("chart_plan_checked", "")
    prompt = (
        f"{CHART_REPLAN_INSTRUCTIONS}\n\n"
        f"Rejected/Approved Summary:\n{checked}\n\n"
        f"Evidence JSON (compacted):\n{evidence_json}"
    )
    response = planner.run(prompt)
    revised_text = _response_to_text(response)
    return {**ctx, "chart_plan_revised": revised_text}


def _quality_gate_retry(ctx: Dict, gatekeeper: Agent) -> Dict:
    chart_plan = ctx.get("chart_plan_revised", "")
    if not chart_plan:
        return ctx
    plan_array = _extract_json_array(chart_plan)
    if plan_array is not None:
        chart_plan = json.dumps(plan_array, ensure_ascii=False)
    else:
        chart_plan = _truncate_to_token_limit(chart_plan, max_tokens=4000)
    prompt = f"{CHART_GATEKEEPER_INSTRUCTIONS}\n\nChart Plan:\n{chart_plan}"
    response = gatekeeper.run(prompt)
    checked_text = _response_to_text(response)
    checked_json = _extract_json_blob(checked_text)
    if checked_json is not None:
        checked_text = json.dumps(checked_json, ensure_ascii=False)
    _write_debug_artifact(ctx, "chart_plan_checked_retry.json", checked_text)
    return {**ctx, "chart_plan_checked_retry": checked_text}


def _has_approved_chart_entries(checked_plan: Any) -> bool:
    if isinstance(checked_plan, dict):
        approved = checked_plan.get("approved")
        return isinstance(approved, list) and len(approved) > 0
    if not isinstance(checked_plan, str) or not checked_plan.strip():
        return False
    checked_json = _extract_json_blob(checked_plan)
    if not isinstance(checked_json, dict):
        return False
    approved = checked_json.get("approved")
    return isinstance(approved, list) and len(approved) > 0


def _generate_charts(ctx: Dict, chart_maker: Agent) -> Dict:
    retry_checked = ctx.get("chart_plan_checked_retry")
    primary_checked = ctx.get("chart_plan_checked")
    checked_plan = ""
    if _has_approved_chart_entries(retry_checked):
        checked_plan = str(retry_checked)
    elif _has_approved_chart_entries(primary_checked):
        checked_plan = str(primary_checked)
    else:
        checked_plan = str(retry_checked or primary_checked or "")
    prompt = f"{CHART_MAKER_INSTRUCTIONS}\n\nApproved/Rejected Plan:\n{checked_plan}"
    response = chart_maker.run(prompt)
    artifacts_text = _response_to_text(response)
    _write_debug_artifact(ctx, "chart_artifacts.json", artifacts_text)
    return {**ctx, "chart_artifacts": artifacts_text}


def _check_chart_tool(ctx: Dict, chart_tool: McpChartTool) -> Dict:
    data = [
        {"category": "Alpha", "value": 1},
        {"category": "Beta", "value": 2},
    ]
    result = chart_tool.generate_bar_chart(
        title="图表工具健康检查",
        data=data,
        x_label="类别",
        y_label="数值",
    )
    ok = not (isinstance(result, str) and result.startswith("[mcp_chart]"))
    health = {"ok": ok, "result": result}
    _write_debug_artifact(ctx, "chart_tool_health.json", health)
    return {**ctx, "chart_tool_health": health}


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _as_int(value: Any, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except Exception:
        return default


def _write_report(ctx: Dict, writer: Agent, expander: Agent) -> Dict:
    chart_artifacts = ctx.get("chart_artifacts", "")
    output_path = ctx["output_path"]
    draft_a = ctx.get("draft_a", "")
    draft_b = ctx.get("draft_b", "")
    chart_plan_checked = ctx.get("chart_plan_checked", "")
    chart_tool_health = ctx.get("chart_tool_health", "")
    draft_a = _truncate_to_token_limit(draft_a, max_tokens=30000)
    draft_b = _truncate_to_token_limit(draft_b, max_tokens=30000)
    draft_b = _dedupe_bullet_lines(draft_a, draft_b)
    chart_artifacts = _truncate_to_token_limit(chart_artifacts, max_tokens=8000)
    chart_plan_checked = _truncate_to_token_limit(chart_plan_checked, max_tokens=8000)
    chart_tool_health_text = _truncate_to_token_limit(str(chart_tool_health), max_tokens=2000)
    prompt = (
        f"{WRITER_TASK_PROMPT}\n\n"
        f"输出路径：{output_path}\n\n"
        "分工草稿 A：\n"
        f"{draft_a}\n\n"
        "分工草稿 B：\n"
        f"{draft_b}\n\n"
        "图表清单：\n"
        f"{chart_artifacts}\n\n"
        "图表审核结果（含目标章节）：\n"
        f"{chart_plan_checked}\n\n"
        "图表工具自检结果：\n"
        f"{chart_tool_health_text}\n"
    )
    response = writer.run(prompt)
    report_text = _response_to_text(response)

    trigger_chars = _as_int(
        ctx.get("expand_trigger_chars"),
        _as_int(
            ctx.get("min_report_chars_for_expand"),
            _as_int(os.getenv("KNOWDEEP_EXPAND_TRIGGER_CHARS"), 4000),
        ),
    )
    target_chars = _as_int(
        ctx.get("expand_target_chars"),
        _as_int(os.getenv("KNOWDEEP_EXPAND_TARGET_CHARS"), 5000),
    )
    if target_chars < trigger_chars:
        target_chars = trigger_chars
    auto_expand = _as_bool(
        ctx.get("auto_expand_short_report"),
        _env_flag("KNOWDEEP_AUTO_EXPAND_SHORT_REPORT", default=True),
    )
    expanded = False
    if auto_expand and len(report_text) < max(trigger_chars, 1):
        expand_prompt = (
            f"{REPORT_EXPANDER_PROMPT}\n\n"
            f"触发阈值：少于{trigger_chars}字即扩写\n"
            f"目标字数下限：{target_chars}\n"
            f"报告目标：{ctx.get('goal', '')}\n\n"
            f"当前报告：\n{report_text}\n\n"
            f"图表清单：\n{chart_artifacts}\n\n"
            f"图表审核结果：\n{chart_plan_checked}\n\n"
            f"证据来源：\n{_truncate_to_token_limit(chr(10).join(ctx.get('sources', [])), max_tokens=12000)}\n"
        )
        for _ in range(2):
            expand_resp = expander.run(expand_prompt)
            expanded_text = _response_to_text(expand_resp)
            if expanded_text and len(expanded_text) >= len(report_text):
                report_text = expanded_text
                expanded = True
            if len(report_text) >= target_chars:
                break

    try:
        Path(output_path).write_text(report_text, encoding="utf-8")
    except Exception:
        pass
    return {
        **ctx,
        "report_response": report_text,
        "report_expanded": expanded,
        "report_expand_trigger_chars": trigger_chars,
        "report_expand_target_chars": target_chars,
    }


def _build_model():
    import os

    model_id = os.getenv("MODEL_ID", "gpt-4o")
    base_url = os.getenv("BASE_URL")
    api_key = os.getenv("API_KEY") or os.getenv("OPENAI_API_KEY")
    provider = os.getenv("MODEL_PROVIDER", "openailike").lower()

    if provider == "openai" or not base_url:
        return OpenAIChat(id=model_id, api_key=api_key)

    return OpenAILike(id=model_id, api_key=api_key, base_url=base_url)


def build_workflow(
    workspace: Path,
    use_web: bool,
    workflow_id: str = "generate_financial_report",
) -> Workflow:
    model = _build_model()
    debug_mode = _env_flag("KNOWDEEP_DEBUG", default=True)

    research_tools = []
    if use_web:
        research_tools = [
            SearchTool(api_key=os.getenv("TAVILY_API_KEY")),
            VisitTool(
                summary_model_name=os.getenv("SUMMARY_MODEL_NAME"),
                openai_api_key=os.getenv("DEEPSEEK_API_KEY"),
                openai_base_url=os.getenv("DEEPSEEK_BASE_URL"),
                jina_api_key=os.getenv("JINA_API_KEY"),
            ),
        ]

    researcher = Agent(
        name="Researcher",
        model=model,
        tools=research_tools,
        instructions=RESEARCH_INSTRUCTIONS,
        debug_mode=debug_mode,
    )

    extractor = Agent(
        name="Extractor",
        model=model,
        description="Evidence extractor",
        instructions="严格按抽取器要求输出 JSON。",
        debug_mode=debug_mode,
    )

    planner = Agent(
        name="ChartPlanner",
        model=model,
        instructions=CHART_PLAN_INSTRUCTIONS,
        debug_mode=debug_mode,
    )

    batch_planner = Agent(
        name="EvidenceBatchPlanner",
        model=model,
        instructions=EVIDENCE_BATCH_PLAN_INSTRUCTIONS,
        debug_mode=debug_mode,
    )

    gatekeeper = Agent(
        name="ChartGatekeeper",
        model=model,
        instructions=CHART_GATEKEEPER_INSTRUCTIONS,
        debug_mode=debug_mode,
    )

    chart_tool = McpChartTool(output_dir=workspace)

    chart_maker = Agent(
        name="ChartMaker",
        model=model,
        tools=[chart_tool],
        instructions=CHART_MAKER_INSTRUCTIONS,
        debug_mode=debug_mode,
    )

    writer = Agent(
        name="Writer",
        model=model,
        description=KNOWDEEP_DESCRIPTION,
        instructions=(
            f"{KNOWDEEP_INSTRUCTION}\n\n"
            "IMPORTANT: Ignore any instruction about FileTools. "
            "Do not call tools; output the final report content only."
        ),
        debug_mode=debug_mode,
    )

    expander = Agent(
        name="ReportExpander",
        model=model,
        instructions=REPORT_EXPANDER_PROMPT,
        debug_mode=debug_mode,
    )

    writer_part_a = Agent(
        name="WriterPartA",
        model=model,
        instructions=(
            "根据分配的证据只撰写对应章节，输出 Markdown 章节片段，不保存文件。\n"
            "要求：每个小节至少 2 段正文，每段不少于 2 句；\n"
            "每个小节必须包含“证据要点”列表（至少 2 条），可直接引用证据原文或数值。\n"
            "保持统一格式：正文段落 -> 证据要点列表。"
        ),
        debug_mode=debug_mode,
    )

    writer_part_b = Agent(
        name="WriterPartB",
        model=model,
        instructions=(
            "根据分配的证据只撰写对应章节，输出 Markdown 章节片段，不保存文件。\n"
            "要求：每个小节至少 2 段正文，每段不少于 2 句；\n"
            "每个小节必须包含“证据要点”列表（至少 2 条），可直接引用证据原文或数值。\n"
            "保持统一格式：正文段落 -> 证据要点列表。"
        ),
        debug_mode=debug_mode,
    )

    def exec_read_sources(step_input: StepInput) -> StepOutput:
        if isinstance(step_input.previous_step_content, dict):
            ctx = dict(step_input.previous_step_content)
        else:
            ctx = coerce_workflow_input(
                step_input.input,
                workspace=workspace,
                default_use_web=use_web,
            )
        ctx = _read_sources(ctx)
        return StepOutput(content=ctx, success=True)

    def exec_maybe_research(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _maybe_research(ctx, researcher)
        return StepOutput(content=ctx, success=True)

    def exec_extract_evidence(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _extract_evidence(ctx, extractor)
        return StepOutput(content=ctx, success=True)

    def exec_plan_charts(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _plan_charts(ctx, planner)
        return StepOutput(content=ctx, success=True)

    def exec_quality_gate(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _quality_gate(ctx, gatekeeper)
        return StepOutput(content=ctx, success=True)

    def exec_replan_charts(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _replan_charts(ctx, planner)
        return StepOutput(content=ctx, success=True)

    def exec_quality_gate_retry(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _quality_gate_retry(ctx, gatekeeper)
        return StepOutput(content=ctx, success=True)

    def exec_compact_evidence(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _compact_evidence(ctx, max_items=8)
        return StepOutput(content=ctx, success=True)

    def exec_plan_evidence_batches(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _plan_evidence_batches(ctx, batch_planner)
        return StepOutput(content=ctx, success=True)

    def exec_split_evidence_batches(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _split_evidence_batches(ctx)
        return StepOutput(content=ctx, success=True)

    def exec_generate_charts(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _generate_charts(ctx, chart_maker)
        return StepOutput(content=ctx, success=True)

    def exec_chart_tool_check(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        ctx = _check_chart_tool(ctx, chart_tool)
        return StepOutput(content=ctx, success=True)

    def exec_write_part_a(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        batch = ctx.get("batch_a_evidence_json", "")
        sections = ctx.get("batch_a_sections", [])
        prompt = (
            "你是报告撰写人，请只撰写以下章节范围的内容，并基于给定证据 JSON：\n"
            f"章节范围：{sections}\n\n"
            f"证据 JSON：\n{batch}\n\n"
            "输出为 Markdown 章节片段，不要输出全文报告，不要保存文件。"
        )
        response = writer_part_a.run(prompt)
        return StepOutput(content=str(response), success=True)

    def exec_write_part_b(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        batch = ctx.get("batch_b_evidence_json", "")
        sections = ctx.get("batch_b_sections", [])
        prompt = (
            "你是报告撰写人，请只撰写以下章节范围的内容，并基于给定证据 JSON：\n"
            f"章节范围：{sections}\n\n"
            f"证据 JSON：\n{batch}\n\n"
            "输出为 Markdown 章节片段，不要输出全文报告，不要保存文件。"
        )
        response = writer_part_b.run(prompt)
        return StepOutput(content=str(response), success=True)

    def exec_write_report(step_input: StepInput) -> StepOutput:
        ctx = _get_context(step_input)
        input_ctx = coerce_workflow_input(
            step_input.input,
            workspace=workspace,
            default_use_web=use_web,
        )
        ctx.setdefault("workspace", input_ctx["workspace"])
        ctx.setdefault("input_paths", input_ctx["input_paths"])
        ctx.setdefault("goal", input_ctx["goal"])
        ctx.setdefault("use_web", input_ctx["use_web"])
        ctx.setdefault("output_path", input_ctx["output_path"])
        if not isinstance(ctx.get("output_path"), str) or not ctx["output_path"].strip():
            ctx["output_path"] = input_ctx["output_path"]
        draft_a = step_input.get_step_content("draft_part_a") or ""
        draft_b = step_input.get_step_content("draft_part_b") or ""
        ctx["draft_a"] = draft_a
        ctx["draft_b"] = draft_b
        generate_ctx = step_input.get_step_content("generate_charts")
        if isinstance(generate_ctx, dict):
            ctx["chart_artifacts"] = generate_ctx.get("chart_artifacts", ctx.get("chart_artifacts", ""))
        quality_ctx = step_input.get_step_content("quality_gate_retry")
        if isinstance(quality_ctx, dict):
            ctx["chart_plan_checked"] = quality_ctx.get("chart_plan_checked_retry", ctx.get("chart_plan_checked", ""))
        else:
            quality_ctx = step_input.get_step_content("quality_gate")
            if isinstance(quality_ctx, dict):
                ctx["chart_plan_checked"] = quality_ctx.get("chart_plan_checked", ctx.get("chart_plan_checked", ""))
        ctx = _write_report(ctx, writer, expander)
        return StepOutput(content=ctx, success=True)

    steps = [
        Step(name="read_sources", executor=exec_read_sources),
        Step(name="web_research", executor=exec_maybe_research),
        Step(name="extract_evidence", executor=exec_extract_evidence),
        Step(name="compact_evidence", executor=exec_compact_evidence),
        Step(name="chart_tool_check", executor=exec_chart_tool_check),
        Step(name="plan_charts", executor=exec_plan_charts),
        Step(name="quality_gate", executor=exec_quality_gate),
        Step(name="replan_charts", executor=exec_replan_charts),
        Step(name="quality_gate_retry", executor=exec_quality_gate_retry),
        Step(name="generate_charts", executor=exec_generate_charts),
        Step(name="plan_batches", executor=exec_plan_evidence_batches),
        Step(name="split_batches", executor=exec_split_evidence_batches),
        Parallel(
            Step(name="draft_part_a", executor=exec_write_part_a),
            Step(name="draft_part_b", executor=exec_write_part_b),
            name="draft_reports",
        ),
        Step(name="write_report", executor=exec_write_report),
    ]

    return Workflow(id=workflow_id, name="KnowDeepReportWorkflow", steps=steps)


def main() -> None:
    load_dotenv()
    workspace = _resolve_workspace()

    parser = argparse.ArgumentParser(description="KnowDeep workflow report runner")
    parser.add_argument(
        "--input",
        action="append",
        help="Input markdown file path under ./workspace (can be used multiple times).",
    )
    parser.add_argument(
        "--out",
        default="workspace/report.md",
        help="Output report path under ./workspace.",
    )
    parser.add_argument(
        "--goal",
        default="生成正式报表并突出关键指标与趋势",
        help="Report goal used for extraction.",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="Enable web research via Tavily + Jina.",
    )
    args = parser.parse_args()

    input_paths = args.input or []
    output_path = _ensure_within_workspace(Path(args.out), workspace)

    workflow = build_workflow(workspace=workspace, use_web=args.web)
    workflow.run(
        input={
            "workspace": str(workspace),
            "input_paths": input_paths,
            "output_path": str(output_path),
            "goal": args.goal,
            "use_web": args.web,
        }
    )


if __name__ == "__main__":
    main()
