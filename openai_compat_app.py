import inspect
import json
import os
import re
import shutil
import time
import uuid
import zipfile
import base64
import binascii
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, unquote, unquote_to_bytes, urlparse
from urllib.request import urlopen

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: str
    content: Any


class ChatCompletionRequest(BaseModel):
    model: str
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = False


_WORKSPACE_PATH_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(workspace/[^\s\"'`]+)")
_MD_IMAGE_PATTERN = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_MD_LINK_TARGET_PATTERN = re.compile(r'^\s*(<[^>]+>|[^ \t]+)(?:\s+["\'][^"\']*["\'])?\s*$')
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".bmp"}


def _error_response(status_code: int, message: str, code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "code": code,
            }
        },
    )


def _resolve_workspace_root(workspace_dir: Optional[str | Path]) -> Path:
    raw = Path(workspace_dir) if workspace_dir is not None else Path("./workspace")
    resolved = raw.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _ensure_within_workspace(path: Path, workspace_root: Path) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise ValueError(f"Path must be inside workspace: {path}") from exc
    return resolved


def _resolve_workspace_path(path_value: str, workspace_root: Path) -> Path:
    raw = Path(path_value.strip())
    if raw.is_absolute():
        candidate = raw
    elif raw.parts and raw.parts[0] == workspace_root.name:
        candidate = workspace_root.parent / raw
    else:
        candidate = workspace_root / raw
    return _ensure_within_workspace(candidate, workspace_root)


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                item_type = str(item.get("type") or "").strip().lower()
                if item_type in ("text", "input_text"):
                    text_value = item.get("text")
                    if isinstance(text_value, str) and text_value.strip():
                        parts.append(text_value.strip())
                elif isinstance(item.get("text"), str) and item["text"].strip():
                    parts.append(item["text"].strip())
                elif isinstance(item.get("content"), str) and item["content"].strip():
                    parts.append(item["content"].strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts).strip()
    return str(content).strip()


def _latest_user_message(messages: list[ChatMessage]) -> str:
    for msg in reversed(messages):
        if msg.role == "user":
            text = _content_to_text(msg.content)
            if text:
                return text
    if messages:
        return _content_to_text(messages[-1].content)
    return ""


def _strip_trailing_punctuation(value: str) -> str:
    return value.rstrip(".,;:!?)]}>'\"`，。；：！？）】》")


def _extract_workspace_paths_from_text(text: str) -> list[str]:
    if not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for match in _WORKSPACE_PATH_PATTERN.findall(text):
        normalized = _strip_trailing_punctuation(match.strip())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _extract_workspace_paths_from_content(content: Any) -> list[str]:
    if isinstance(content, str):
        return _extract_workspace_paths_from_text(content)

    result: list[str] = []
    seen: set[str] = set()

    def _add(paths: list[str]) -> None:
        for path in paths:
            if path not in seen:
                seen.add(path)
                result.append(path)

    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                for key in ("path", "file_path", "filepath", "url"):
                    value = item.get(key)
                    if isinstance(value, str):
                        _add(_extract_workspace_paths_from_text(value))
                for key in ("text", "content"):
                    value = item.get(key)
                    if isinstance(value, str):
                        _add(_extract_workspace_paths_from_text(value))
                nested = item.get("file")
                if isinstance(nested, dict):
                    for key in ("path", "file_path", "filepath", "url"):
                        value = nested.get(key)
                        if isinstance(value, str):
                            _add(_extract_workspace_paths_from_text(value))
            elif isinstance(item, str):
                _add(_extract_workspace_paths_from_text(item))
    return result


def _collect_user_input(messages: list[ChatMessage]) -> tuple[str, list[str]]:
    latest_user_text = _latest_user_message(messages)
    all_paths: list[str] = []
    seen: set[str] = set()
    for msg in messages:
        if msg.role != "user":
            continue
        for path in _extract_workspace_paths_from_content(msg.content):
            if path not in seen:
                seen.add(path)
                all_paths.append(path)
    return latest_user_text, all_paths


def _try_parse_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _resolve_auto_use_web(mode: str, input_paths: list[str]) -> bool:
    normalized = mode.strip().lower()
    if normalized == "always":
        return True
    if normalized == "never":
        return False
    return len(input_paths) == 0


def _normalize_input_paths(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            continue
        path = item.strip()
        if not path or path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result


def _merge_input_paths(*chunks: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        for path in _normalize_input_paths(chunk):
            if path in seen:
                continue
            seen.add(path)
            result.append(path)
    return result


def _safe_filename(value: str, fallback: str = "upload.txt") -> str:
    text = value.strip() if value else ""
    if not text:
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._")
    if not cleaned:
        return fallback
    return cleaned[:120]


def _decode_data_url(value: str) -> tuple[bytes, str] | None:
    if not value.startswith("data:"):
        return None
    try:
        header, payload = value.split(",", 1)
    except ValueError:
        return None

    mime = "application/octet-stream"
    if ";" in header:
        mime = header[5:].split(";")[0] or mime
    elif len(header) > 5:
        mime = header[5:]

    if ";base64" in header:
        try:
            return base64.b64decode(payload, validate=False), mime
        except binascii.Error:
            return None
    try:
        return unquote_to_bytes(payload), mime
    except Exception:
        return None


def _guess_file_ext(mime: str) -> str:
    lowered = (mime or "").lower()
    if "json" in lowered:
        return ".json"
    if "markdown" in lowered:
        return ".md"
    if "plain" in lowered:
        return ".txt"
    if "csv" in lowered:
        return ".csv"
    if "pdf" in lowered:
        return ".pdf"
    if "png" in lowered:
        return ".png"
    if "jpeg" in lowered or "jpg" in lowered:
        return ".jpg"
    if "xlsx" in lowered:
        return ".xlsx"
    if "docx" in lowered:
        return ".docx"
    return ".bin"


def _download_bytes(url: str, timeout_seconds: int = 10) -> tuple[bytes, str] | None:
    try:
        with urlopen(url, timeout=timeout_seconds) as resp:
            content_type = str(resp.headers.get("Content-Type", "application/octet-stream"))
            content = resp.read()
            return content, content_type
    except Exception:
        return None


def _collect_attachment_objects(raw_payload: dict[str, Any], messages: list[ChatMessage]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    indexed_by_id: dict[str, dict[str, Any]] = {}

    def _index_attachment(value: dict[str, Any]) -> None:
        for key in ("id", "file_id"):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                indexed_by_id[raw.strip()] = dict(value)

    def _add_from_value(value: Any) -> None:
        if isinstance(value, dict):
            obj = dict(value)
            result.append(obj)
            _index_attachment(obj)
            nested = obj.get("file")
            if isinstance(nested, dict):
                nested_obj = dict(nested)
                if "name" not in nested_obj and isinstance(obj.get("name"), str):
                    nested_obj["name"] = obj["name"]
                result.append(nested_obj)
                _index_attachment(nested_obj)
            return
        if isinstance(value, str):
            result.append({"path": value})
            return
        if isinstance(value, list):
            for item in value:
                _add_from_value(item)

    for key in ("files", "attachments"):
        _add_from_value(raw_payload.get(key))

    metadata = raw_payload.get("metadata")
    if isinstance(metadata, dict):
        for key in ("files", "attachments"):
            _add_from_value(metadata.get(key))

    for msg in messages:
        if msg.role != "user":
            continue
        content = msg.content
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").strip().lower()
            file_ref = item.get("file_id")
            if isinstance(file_ref, str):
                ref_obj = indexed_by_id.get(file_ref.strip())
                if ref_obj is not None:
                    merged = dict(ref_obj)
                    for key in ("name", "filename", "file_name", "title"):
                        if key not in merged and isinstance(item.get(key), str):
                            merged[key] = item[key]
                    result.append(merged)
            if isinstance(item.get("file"), dict):
                obj = dict(item["file"])
                if "name" not in obj and isinstance(item.get("name"), str):
                    obj["name"] = item["name"]
                result.append(obj)
            elif isinstance(item.get("file"), str):
                ref_obj = indexed_by_id.get(item["file"].strip())
                if ref_obj is not None:
                    result.append(dict(ref_obj))
            if item_type in ("file", "input_file"):
                result.append(dict(item))
            if any(key in item for key in ("path", "file_path", "filepath", "url", "content", "content_base64", "base64")):
                result.append(dict(item))
    return result


def _resolve_existing_workspace_path(value: str, workspace_root: Path) -> str | None:
    try:
        resolved = _resolve_workspace_path(value, workspace_root)
    except Exception:
        return None
    if not resolved.exists():
        return None
    rel = resolved.relative_to(workspace_root).as_posix()
    return rel


def _materialize_attachment_to_file(
    attachment: dict[str, Any],
    upload_dir: Path,
    workspace_root: Path,
    max_bytes: int,
) -> str | None:
    for key in ("path", "file_path", "filepath"):
        value = attachment.get(key)
        if isinstance(value, str):
            existing = _resolve_existing_workspace_path(value, workspace_root)
            if existing is not None:
                return existing

    raw_bytes: bytes | None = None
    mime = ""
    filename_hint = ""

    for key in ("name", "filename", "file_name", "title"):
        value = attachment.get(key)
        if isinstance(value, str) and value.strip():
            filename_hint = value.strip()
            break

    for key in ("data", "url", "file_data"):
        value = attachment.get(key)
        if isinstance(value, str) and value.startswith("data:"):
            decoded = _decode_data_url(value)
            if decoded is not None:
                raw_bytes, mime = decoded
                break

    if raw_bytes is None:
        for key in ("content_base64", "base64", "data_base64", "file_data"):
            value = attachment.get(key)
            if isinstance(value, str) and value.strip():
                try:
                    raw_bytes = base64.b64decode(value.strip(), validate=False)
                    mime = "application/octet-stream"
                    break
                except binascii.Error:
                    continue

    if raw_bytes is None:
        content = attachment.get("content")
        if isinstance(content, str):
            raw_bytes = content.encode("utf-8")
            mime = "text/plain"
        elif isinstance(content, list):
            joined = "\n".join([_content_to_text(item) for item in content if _content_to_text(item)])
            if joined:
                raw_bytes = joined.encode("utf-8")
                mime = "text/plain"

    if raw_bytes is None:
        text = attachment.get("text")
        if isinstance(text, str) and text:
            raw_bytes = text.encode("utf-8")
            mime = "text/plain"

    if raw_bytes is None:
        url = attachment.get("url")
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            downloaded = _download_bytes(url)
            if downloaded is not None:
                raw_bytes, mime = downloaded

    if raw_bytes is None:
        return None
    if len(raw_bytes) > max_bytes:
        return None

    ext = _guess_file_ext(mime)
    if filename_hint:
        filename = _safe_filename(filename_hint, fallback=f"upload{ext}")
    else:
        filename = f"upload_{uuid.uuid4().hex[:8]}{ext}"
    if "." not in filename:
        filename = f"{filename}{ext}"

    path = upload_dir / filename
    suffix = 1
    while path.exists():
        stem = path.stem
        ext_value = path.suffix
        path = upload_dir / f"{stem}_{suffix}{ext_value}"
        suffix += 1
    path.write_bytes(raw_bytes)
    return path.relative_to(workspace_root).as_posix()


def _materialize_attachments(
    raw_payload: dict[str, Any],
    messages: list[ChatMessage],
    run_id: str,
    workspace_root: Path,
) -> list[str]:
    upload_dir = workspace_root / "runs" / run_id / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = int(os.getenv("OPENAI_COMPAT_MAX_UPLOAD_BYTES", str(20 * 1024 * 1024)))

    result: list[str] = []
    seen: set[str] = set()
    for attachment in _collect_attachment_objects(raw_payload, messages):
        path = _materialize_attachment_to_file(
            attachment=attachment,
            upload_dir=upload_dir,
            workspace_root=workspace_root,
            max_bytes=max_bytes,
        )
        if path and path not in seen:
            seen.add(path)
            result.append(path)
    return result


def _build_workflow_message(
    messages: list[ChatMessage],
    web_mode: str,
    run_id: str,
    extra_input_paths: Optional[list[str]] = None,
) -> tuple[str, str]:
    goal_text, detected_paths = _collect_user_input(messages)
    if not goal_text:
        return "", ""
    merged_paths = _merge_input_paths(detected_paths, extra_input_paths or [])

    explicit_payload = _try_parse_json_object(goal_text)
    if explicit_payload is not None:
        payload = dict(explicit_payload)
        if "goal" not in payload:
            payload["goal"] = goal_text
        payload["input_paths"] = _merge_input_paths(payload.get("input_paths") or [], merged_paths)
        if "out" not in payload and "output_path" not in payload:
            payload["out"] = f"runs/{run_id}/report.md"
        if "use_web" not in payload:
            payload["use_web"] = _resolve_auto_use_web(web_mode, payload.get("input_paths") or [])
        return str(payload.get("goal") or goal_text), json.dumps(payload, ensure_ascii=False)

    payload = {
        "goal": goal_text,
        "input_paths": merged_paths,
        "use_web": _resolve_auto_use_web(web_mode, merged_paths),
        "out": f"runs/{run_id}/report.md",
    }
    return goal_text, json.dumps(payload, ensure_ascii=False)


def _has_top_level_file_attachments(raw_payload: dict[str, Any]) -> bool:
    for key in ("files", "attachments"):
        value = raw_payload.get(key)
        if isinstance(value, list) and len(value) > 0:
            return True
        if isinstance(value, dict) and len(value) > 0:
            return True
    return False


def _contains_non_text_user_item(content: Any) -> bool:
    if not isinstance(content, list):
        return False
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or "").strip().lower()
        if item_type and item_type not in ("text", "input_text"):
            return True
        for key in ("file", "files", "attachments", "image_url", "audio", "video", "document"):
            value = item.get(key)
            if isinstance(value, (dict, list)) and len(value) > 0:
                return True
    return False


def _has_user_message_attachments(messages: list[ChatMessage]) -> bool:
    for msg in messages:
        if msg.role != "user":
            continue
        if _contains_non_text_user_item(msg.content):
            return True
    return False


def _decide_use_web(
    *,
    mode: str,
    input_paths: list[str],
    has_attachments: bool,
) -> bool:
    normalized = mode.strip().lower()
    if normalized == "always":
        return True
    if normalized == "never":
        return False
    if has_attachments:
        return False
    return len(input_paths) == 0


def _default_workflow_runner_factory(
    workflow_id: str,
    default_use_web: bool,
    workspace_root: Path,
) -> Callable[[str, str], Any]:
    runtime_runner: dict[str, Optional[Callable[[str, str], Any]]] = {"fn": None}

    async def _run(_: str, message: str) -> Any:
        if runtime_runner["fn"] is None:
            load_dotenv()
            from src.workflow_report import build_workflow

            workflow = build_workflow(
                workspace=workspace_root,
                use_web=default_use_web,
                workflow_id=workflow_id,
            )

            async def _real_runner(_: str, msg: str) -> Any:
                return await workflow.arun(msg)

            runtime_runner["fn"] = _real_runner

        result = runtime_runner["fn"](_, message)
        if inspect.isawaitable(result):
            result = await result
        return result

    return _run


def _extract_context_dict(run_result: Any) -> dict[str, Any]:
    if isinstance(run_result, dict):
        return run_result

    if hasattr(run_result, "content"):
        content = getattr(run_result, "content")
        if isinstance(content, dict):
            return content

    if hasattr(run_result, "model_dump"):
        try:
            dumped = run_result.model_dump()
        except Exception:
            dumped = None
        if isinstance(dumped, dict):
            if isinstance(dumped.get("content"), dict):
                return dumped["content"]
            return dumped

    if hasattr(run_result, "to_dict"):
        try:
            dumped = run_result.to_dict()
        except Exception:
            dumped = None
        if isinstance(dumped, dict):
            if isinstance(dumped.get("content"), dict):
                return dumped["content"]
            return dumped

    return {}


def _extract_markdown_report_text(run_result: Any, context: dict[str, Any], report_path: Optional[Path]) -> str:
    if report_path is not None and report_path.exists():
        try:
            return report_path.read_text(encoding="utf-8")
        except Exception:
            pass

    report_response = context.get("report_response")
    if isinstance(report_response, str) and report_response.strip():
        return report_response

    return str(run_result)


def _normalize_link_target(raw_target: str) -> str:
    target = raw_target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    return target


def _extract_link_path_target(raw_target: str) -> str:
    normalized = _normalize_link_target(raw_target)
    if not normalized:
        return ""
    match = _MD_LINK_TARGET_PATTERN.match(normalized)
    if match:
        normalized = match.group(1).strip()
    if normalized.startswith("<") and normalized.endswith(">"):
        normalized = normalized[1:-1].strip()
    return normalized


def _resolve_local_asset_path(
    target: str,
    report_path: Optional[Path],
    workspace_root: Path,
) -> Optional[Path]:
    normalized = _extract_link_path_target(target)
    if not normalized:
        return None
    lower = normalized.lower()
    if lower.startswith(("http://", "https://", "data:", "mailto:")):
        return None

    try:
        candidates: list[Path] = []
        if lower.startswith("file://"):
            parsed = urlparse(normalized)
            if parsed.scheme != "file":
                return None
            candidates.append(Path(unquote(parsed.path)).resolve())
        elif normalized.startswith("workspace/"):
            candidates.append((workspace_root.parent / normalized).resolve())
        else:
            raw = Path(normalized)
            if raw.is_absolute():
                candidates.append(raw.resolve())
            else:
                if report_path is not None:
                    candidates.append((report_path.parent / raw).resolve())
                # Some reports use paths relative to workspace root.
                candidates.append((workspace_root / raw).resolve())

        for candidate in candidates:
            try:
                in_workspace = _ensure_within_workspace(candidate, workspace_root)
            except Exception:
                continue
            if in_workspace.exists():
                return in_workspace
    except Exception:
        pass
    return None


def _rewrite_markdown_image_links(
    markdown_text: str,
    report_path: Optional[Path],
    workspace_root: Path,
    replacement_for_path: Callable[[Path], str],
    asset_token_map: Optional[dict[str, Path]] = None,
) -> tuple[str, list[Path]]:
    collected: list[Path] = []
    seen: set[Path] = set()

    def _replace(match: re.Match[str]) -> str:
        alt = match.group(1)
        target = match.group(2)
        resolved: Optional[Path] = None
        if asset_token_map:
            key = _extract_link_path_target(target)
            resolved = asset_token_map.get(key)
        if resolved is None:
            resolved = _resolve_local_asset_path(target, report_path, workspace_root)
        if resolved is None:
            return match.group(0)
        if resolved not in seen:
            seen.add(resolved)
            collected.append(resolved)
        replaced = replacement_for_path(resolved)
        return f"![{alt}]({replaced})"

    rewritten = _MD_IMAGE_PATTERN.sub(_replace, markdown_text)
    return rewritten, collected


def _extract_json_array_from_text(raw_text: str) -> list[Any] | None:
    cleaned = raw_text.strip()
    if not cleaned:
        return None
    candidates = [cleaned]
    if cleaned.startswith("```"):
        stripped = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
        stripped = re.sub(r"```$", "", stripped).strip()
        candidates.append(stripped)
    for item in list(candidates):
        start = item.find("[")
        end = item.rfind("]")
        if start != -1 and end != -1 and end > start:
            candidates.append(item[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except Exception:
            continue
        if isinstance(parsed, list):
            return parsed
    return None


def _extract_chart_artifact_entries(raw_chart_artifacts: Any) -> list[dict[str, Any]]:
    parsed: Any = None
    if isinstance(raw_chart_artifacts, str):
        parsed = _extract_json_array_from_text(raw_chart_artifacts)
    elif isinstance(raw_chart_artifacts, (list, dict)):
        parsed = raw_chart_artifacts

    if isinstance(parsed, dict):
        for key in ("artifacts", "charts", "items", "data"):
            value = parsed.get(key)
            if isinstance(value, list):
                parsed = value
                break

    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _extract_chart_artifact_paths(raw_chart_artifacts: Any, workspace_root: Path) -> list[Path]:
    result: list[Path] = []
    seen: set[Path] = set()
    for item in _extract_chart_artifact_entries(raw_chart_artifacts):
        for key in ("file_path", "path", "filepath", "url"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            resolved = _resolve_local_asset_path(value, report_path=None, workspace_root=workspace_root)
            if resolved is not None and resolved not in seen:
                seen.add(resolved)
                result.append(resolved)
            break
    return result


def _build_chart_artifact_token_map(raw_chart_artifacts: Any, workspace_root: Path) -> dict[str, Path]:
    token_map: dict[str, Path] = {}
    placeholder_index = 1
    for item in _extract_chart_artifact_entries(raw_chart_artifacts):
        resolved: Optional[Path] = None
        for key in ("file_path", "path", "filepath", "url"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                resolved = _resolve_local_asset_path(value, report_path=None, workspace_root=workspace_root)
                if resolved is not None:
                    token_map.setdefault(_extract_link_path_target(value), resolved)
                break
        if resolved is None:
            continue
        token_map.setdefault(f"file_path_placeholder_{placeholder_index}", resolved)
        placeholder_index += 1

        chart_id = item.get("chart_id")
        if isinstance(chart_id, str):
            match = re.search(r"(\d+)$", chart_id.strip())
            if match:
                index = match.group(1)
                token_map.setdefault(f"file_path_chart_{index}", resolved)
                token_map.setdefault(f"file_path_for_chart_{index}", resolved)
    return token_map


def _workspace_url_for_path(path: Path, workspace_root: Path, base_url: str) -> str:
    rel = path.resolve().relative_to(workspace_root).as_posix()
    return f"{base_url}/workspace/{quote(rel, safe='/')}"


def _collect_workspace_image_files(workspace_root: Path) -> set[Path]:
    result: set[Path] = set()
    runs_dir = (workspace_root / "runs").resolve()
    for path in workspace_root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _IMAGE_EXTENSIONS:
            continue
        resolved = path.resolve()
        # Skip previously packaged run assets to avoid reusing stale files.
        try:
            resolved.relative_to(runs_dir)
            continue
        except ValueError:
            pass
        result.add(resolved)
    return result


def _build_placeholder_token_fallback(paths: list[Path]) -> dict[str, Path]:
    token_map: dict[str, Path] = {}
    for index, path in enumerate(paths, 1):
        token_map[f"file_path_placeholder_{index}"] = path
        token_map[f"file_path_chart_{index}"] = path
        token_map[f"file_path_for_chart_{index}"] = path
    return token_map


def _stage_assets_for_run(
    *,
    run_id: str,
    workspace_root: Path,
    asset_paths: list[Path],
) -> dict[Path, Path]:
    staged_dir = workspace_root / "runs" / run_id / "assets"
    staged_dir.mkdir(parents=True, exist_ok=True)

    unique_sources: list[Path] = []
    seen: set[Path] = set()
    for path in asset_paths:
        resolved = path.resolve()
        if not resolved.exists() or resolved in seen:
            continue
        seen.add(resolved)
        unique_sources.append(resolved)

    source_to_staged: dict[Path, Path] = {}
    index = 1
    for source in unique_sources:
        suffix = source.suffix.lower() or ".bin"
        target = staged_dir / f"image_{index:03d}{suffix}"
        while target.exists() and target.resolve() != source:
            index += 1
            target = staged_dir / f"image_{index:03d}{suffix}"
        if target.resolve() != source:
            try:
                shutil.copy2(source, target)
            except Exception:
                continue
        source_to_staged[source] = target.resolve()
        index += 1
    return source_to_staged


def _create_report_package(
    *,
    run_id: str,
    report_text: str,
    report_path: Optional[Path],
    workspace_root: Path,
    asset_paths: list[Path],
    asset_token_map: Optional[dict[str, Path]] = None,
    source_to_asset_path: Optional[dict[Path, Path]] = None,
) -> Optional[Path]:
    run_dir = workspace_root / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    package_path = run_dir / "report_bundle.zip"

    existing_assets: list[Path] = []
    seen: set[Path] = set()
    for path in asset_paths:
        resolved = path.resolve()
        if not resolved.exists() or resolved in seen:
            continue
        seen.add(resolved)
        existing_assets.append(resolved)

    name_map: dict[Path, str] = {}
    used_names: set[str] = set()
    for path in existing_assets:
        candidate = path.name
        index = 1
        while candidate in used_names:
            stem = path.stem or "asset"
            suffix = path.suffix or ""
            candidate = f"{stem}_{index}{suffix}"
            index += 1
        used_names.add(candidate)
        name_map[path] = candidate

    def _asset_link_for_path(path: Path) -> str:
        mapped = path
        if source_to_asset_path and path in source_to_asset_path:
            mapped = source_to_asset_path[path]
        if mapped in name_map:
            return f"assets/{name_map[mapped]}"
        return mapped.name

    packaged_md, _ = _rewrite_markdown_image_links(
        markdown_text=report_text,
        report_path=report_path,
        workspace_root=workspace_root,
        replacement_for_path=_asset_link_for_path,
        asset_token_map=asset_token_map,
    )

    with zipfile.ZipFile(package_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.md", packaged_md)
        for asset in existing_assets:
            zf.write(asset, arcname=f"assets/{name_map[asset]}")
    return package_path


def create_app(
    *,
    api_key: Optional[str] = None,
    default_model: Optional[str] = None,
    workflow_id: Optional[str] = None,
    run_workflow: Optional[Callable[[str, str], Any]] = None,
    workspace_dir: Optional[str | Path] = None,
) -> FastAPI:
    load_dotenv()

    workspace_root = _resolve_workspace_root(workspace_dir)
    configured_api_key = api_key or os.getenv("OPENAI_COMPAT_API_KEY", "")
    configured_model = default_model or os.getenv("OPENAI_COMPAT_MODEL", "舆情分析-报告")
    configured_workflow_id = workflow_id or os.getenv("OPENAI_COMPAT_WORKFLOW_ID", "yuqing_public_opinion_report")
    web_mode = os.getenv("OPENAI_COMPAT_WEB_MODE", "auto")
    default_use_web = os.getenv("KNOWDEEP_AGENTOS_DEFAULT_USE_WEB", "false").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    workflow_runner = run_workflow or _default_workflow_runner_factory(
        workflow_id=configured_workflow_id,
        default_use_web=default_use_web,
        workspace_root=workspace_root,
    )

    app = FastAPI(title="YuqingFenxi OpenAI-Compatible API", version="0.1.0")
    app.mount("/workspace", StaticFiles(directory=str(workspace_root)), name="workspace_static")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        now = int(time.time())
        return {
            "object": "list",
            "data": [
                {
                    "id": configured_model,
                    "object": "model",
                    "created": now,
                    "owned_by": "yuqingfenxi",
                }
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(payload: ChatCompletionRequest, request: Request) -> JSONResponse:
        if configured_api_key:
            auth = request.headers.get("Authorization", "")
            expected = f"Bearer {configured_api_key}"
            if auth != expected:
                return _error_response(401, "Invalid API key", "invalid_api_key")

        if not payload.messages:
            return _error_response(400, "messages is required", "invalid_messages")

        run_id = uuid.uuid4().hex[:12]
        raw_payload = await request.json()
        materialized_input_paths = _materialize_attachments(
            raw_payload=raw_payload,
            messages=payload.messages,
            run_id=run_id,
            workspace_root=workspace_root,
        )
        has_attachments = (
            _has_top_level_file_attachments(raw_payload)
            or _has_user_message_attachments(payload.messages)
            or bool(materialized_input_paths)
        )
        user_message, workflow_message = _build_workflow_message(
            payload.messages,
            web_mode=web_mode,
            run_id=run_id,
            extra_input_paths=materialized_input_paths,
        )
        if not user_message or not workflow_message:
            return _error_response(400, "No usable user message content found", "invalid_messages")

        wf_payload = _try_parse_json_object(workflow_message)
        if wf_payload is not None and "use_web" in wf_payload:
            input_paths = wf_payload.get("input_paths")
            if not isinstance(input_paths, list):
                input_paths = []
                wf_payload["input_paths"] = input_paths
            wf_payload["use_web"] = _decide_use_web(
                mode=web_mode,
                input_paths=input_paths,
                has_attachments=has_attachments,
            )
            workflow_message = json.dumps(wf_payload, ensure_ascii=False)

        pre_run_images = _collect_workspace_image_files(workspace_root)
        run_result = workflow_runner(configured_workflow_id, workflow_message)
        if inspect.isawaitable(run_result):
            run_result = await run_result
        post_run_images = _collect_workspace_image_files(workspace_root)
        newly_generated_images = sorted(
            post_run_images - pre_run_images,
            key=lambda p: p.stat().st_mtime if p.exists() else 0,
        )

        context = _extract_context_dict(run_result)
        report_path: Optional[Path] = None
        if wf_payload is not None:
            output_raw = wf_payload.get("output_path") or wf_payload.get("out")
            if isinstance(output_raw, str) and output_raw.strip():
                try:
                    report_path = _resolve_workspace_path(output_raw, workspace_root)
                except Exception:
                    report_path = None

        report_text = _extract_markdown_report_text(run_result, context, report_path)
        base_url = str(request.base_url).rstrip("/")

        chart_artifacts = context.get("chart_artifacts")
        chart_token_map = _build_chart_artifact_token_map(chart_artifacts, workspace_root)
        _, md_image_paths = _rewrite_markdown_image_links(
            markdown_text=report_text,
            report_path=report_path,
            workspace_root=workspace_root,
            replacement_for_path=lambda p: str(p),
            asset_token_map=chart_token_map,
        )

        chart_paths = _extract_chart_artifact_paths(chart_artifacts, workspace_root)
        all_asset_paths = [*md_image_paths, *chart_paths, *newly_generated_images]
        source_to_staged = _stage_assets_for_run(
            run_id=run_id,
            workspace_root=workspace_root,
            asset_paths=all_asset_paths,
        )
        staged_token_map = {
            key: source_to_staged[value]
            for key, value in chart_token_map.items()
            if value in source_to_staged
        }
        fallback_token_map = _build_placeholder_token_fallback(
            sorted(source_to_staged.values(), key=lambda p: p.name)
        )
        for key, value in fallback_token_map.items():
            staged_token_map.setdefault(key, value)

        rewritten_report_text, _ = _rewrite_markdown_image_links(
            markdown_text=report_text,
            report_path=report_path,
            workspace_root=workspace_root,
            replacement_for_path=lambda p: _workspace_url_for_path(
                source_to_staged.get(p, p),
                workspace_root,
                base_url,
            ),
            asset_token_map=staged_token_map,
        )
        if report_path is not None:
            try:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(rewritten_report_text, encoding="utf-8")
            except Exception:
                pass

        report_url: Optional[str] = None
        if report_path is not None and report_path.exists():
            report_url = _workspace_url_for_path(report_path, workspace_root, base_url)

        package_path = _create_report_package(
            run_id=run_id,
            report_text=report_text,
            report_path=report_path,
            workspace_root=workspace_root,
            asset_paths=list(source_to_staged.values()),
            asset_token_map=staged_token_map,
            source_to_asset_path=source_to_staged,
        )
        package_url = _workspace_url_for_path(package_path, workspace_root, base_url) if package_path else None

        if report_url or package_url:
            tail_lines = ["", "---", "### 报告文件"]
            if report_url:
                tail_lines.append(f"- [在线查看 Markdown 报告]({report_url})")
            if package_url:
                tail_lines.append(f"- [下载完整报告包（Markdown+图片）]({package_url})")
            answer = rewritten_report_text + "\n" + "\n".join(tail_lines)
        else:
            answer = rewritten_report_text

        prompt_tokens = max(1, len(user_message) // 4)
        completion_tokens = max(1, len(answer) // 4)
        response_body = {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.model or configured_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        return JSONResponse(status_code=200, content=response_body)

    return app


app = create_app()
