import json
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_GOAL = "生成正式报表并突出关键指标与趋势"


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


def _extract_json_object(text: str) -> Dict[str, Any] | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _ensure_within_workspace(path: Path, workspace: Path) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(workspace)
    except ValueError as exc:
        raise ValueError(f"Path must be within workspace: {path}") from exc
    return resolved


def _resolve_workspace_path(path_value: str, workspace: Path) -> Path:
    raw = Path(path_value.strip())
    if raw.is_absolute():
        candidate = raw
    elif raw.parts and raw.parts[0] == workspace.name:
        candidate = workspace.parent / raw
    else:
        candidate = workspace / raw
    return _ensure_within_workspace(candidate, workspace)


def _normalize_input_paths(raw_paths: Any, workspace: Path) -> List[str]:
    if isinstance(raw_paths, str):
        raw_paths = [raw_paths]
    if not isinstance(raw_paths, list):
        return []
    result: List[str] = []
    for item in raw_paths:
        if not isinstance(item, str) or not item.strip():
            continue
        resolved = _resolve_workspace_path(item, workspace)
        result.append(str(resolved))
    return result


def coerce_workflow_input(raw_input: Any, workspace: Path, default_use_web: bool) -> Dict[str, Any]:
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    payload: Dict[str, Any] = {}
    if isinstance(raw_input, dict):
        payload = dict(raw_input)
    elif isinstance(raw_input, str):
        parsed = _extract_json_object(raw_input)
        if parsed is not None:
            payload = parsed
        elif raw_input.strip():
            payload = {"goal": raw_input.strip()}

    output_raw = payload.get("output_path") or payload.get("out") or "report.md"
    if not isinstance(output_raw, str) or not output_raw.strip():
        output_raw = "report.md"
    output_path = _resolve_workspace_path(output_raw, workspace)

    goal = payload.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        goal = DEFAULT_GOAL

    result = {
        "workspace": str(workspace),
        "input_paths": _normalize_input_paths(payload.get("input_paths"), workspace),
        "output_path": str(output_path),
        "goal": goal.strip(),
        "use_web": _as_bool(payload.get("use_web"), default=default_use_web),
    }
    return result
