import base64
import json
import os
import re
import selectors
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from agno.tools import Toolkit


class McpChartTool(Toolkit):
    def __init__(
        self,
        output_dir: Path,
        command: Optional[List[str]] = None,
        timeout: int = 40,
        **kwargs,
    ) -> None:
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.command = command or self._command_from_env()
        env_timeout = os.getenv("MCP_CHART_TIMEOUT")
        self.timeout = int(env_timeout) if env_timeout and env_timeout.isdigit() else timeout

        tools = [
            self.generate_chart,
            self.generate_bar_chart,
            self.generate_line_chart,
            self.generate_pie_chart,
        ]
        async_tools = [
            (self.agenerate_chart, "generate_chart"),
            (self.agenerate_bar_chart, "generate_bar_chart"),
            (self.agenerate_line_chart, "generate_line_chart"),
            (self.agenerate_pie_chart, "generate_pie_chart"),
        ]
        super().__init__(
            name="mcp_chart",
            tools=tools,
            async_tools=async_tools,
            instructions=(
                "Generate charts via the AntV MCP chart server over stdio."
            ),
            **kwargs,
        )

    def _command_from_env(self) -> List[str]:
        env_cmd = os.getenv("MCP_CHART_COMMAND")
        if env_cmd:
            return shlex.split(env_cmd)
        return ["npx", "-y", "@antv/mcp-server-chart", "--transport", "stdio"]

    def _write_stderr_log(self, message: str) -> None:
        # Never write chart debug output to stdout in MCP stdio mode.
        if os.getenv("MCP_CHART_LOG_STDERR", "1") != "1":
            return
        try:
            sys.stderr.write(f"[mcp_chart] {message}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _send(self, stdin: Any, payload: Dict[str, Any]) -> None:
        message = json.dumps(payload, ensure_ascii=False)
        stdin.write(message + "\n")
        stdin.flush()

    def _read_json_line(self, stdout: Any, timeout: float) -> Optional[Dict[str, Any]]:
        selector = selectors.DefaultSelector()
        selector.register(stdout, selectors.EVENT_READ)
        events = selector.select(timeout=timeout)
        if not events:
            return None
        line = stdout.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            return None

        if line.lower().startswith("content-length:"):
            try:
                length = int(line.split(":", 1)[1].strip())
            except Exception:
                return None
            while True:
                header = stdout.readline()
                if not header:
                    return None
                if header in ("\n", "\r\n"):
                    break
            payload = stdout.read(length)
            if not payload:
                return None
            try:
                return json.loads(payload)
            except json.JSONDecodeError:
                return None

        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None

    def _wait_for_id(self, stdout: Any, request_id: int) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            remaining = max(deadline - time.monotonic(), 0.1)
            msg = self._read_json_line(stdout, remaining)
            if not msg:
                continue
            if msg.get("id") == request_id:
                return msg
        return None

    def _slugify(self, value: str) -> str:
        if not value:
            return "chart"
        clean = []
        for ch in value.strip().lower():
            if ch.isalnum():
                clean.append(ch)
            elif ch in {" ", "-", "_"}:
                clean.append("_")
        slug = "".join(clean).strip("_")
        slug = "_".join([part for part in slug.split("_") if part])
        return slug[:48] or "chart"

    def _write_image(self, data_b64: str, mime_type: str, title: str, tool_name: str) -> str:
        try:
            raw = base64.b64decode(data_b64)
        except Exception as exc:
            return f"[mcp_chart] Failed to decode image: {exc}"
        ext = "png"
        if mime_type == "image/jpeg":
            ext = "jpg"
        elif mime_type == "image/svg+xml":
            ext = "svg"
        filename = f"{self._slugify(title)}_{tool_name}_{uuid.uuid4().hex[:8]}.{ext}"
        path = self.output_dir / filename
        try:
            path.write_bytes(raw)
        except Exception as exc:
            return f"[mcp_chart] Failed to write image: {exc}"
        return str(path)

    def _extract_data_url(self, text: str) -> Optional[Dict[str, str]]:
        if not text.startswith("data:image/"):
            return None
        try:
            header, b64_data = text.split(",", 1)
            mime_type = header.split(";")[0].replace("data:", "")
            return {"mime_type": mime_type, "data": b64_data}
        except Exception:
            return None

    def _strip_ansi(self, text: str) -> str:
        return re.sub(r"\x1b\\[[0-9;]*[A-Za-z]", "", text)

    def _extract_image_url(self, text: str) -> Optional[str]:
        clean = self._strip_ansi(text)
        match = re.search(r"https?://\S+", clean)
        if not match:
            return None
        url = match.group(0).rstrip(").,")
        return url or None

    def _find_url(self, payload: Any) -> Optional[str]:
        if isinstance(payload, str):
            return self._extract_image_url(payload)
        if isinstance(payload, dict):
            for value in payload.values():
                url = self._find_url(value)
                if url:
                    return url
        if isinstance(payload, list):
            for item in payload:
                url = self._find_url(item)
                if url:
                    return url
        return None

    def _download_url(self, url: str, title: str, tool_name: str) -> Optional[str]:
        try:
            from urllib.request import urlopen
        except Exception:
            return None
        try:
            with urlopen(url, timeout=10) as resp:
                content_type = resp.headers.get("Content-Type", "")
                raw = resp.read()
        except Exception as exc:
            self._write_stderr_log(f"download failed: {exc}")
            return None
        ext = "png"
        if "jpeg" in content_type:
            ext = "jpg"
        elif "svg" in content_type:
            ext = "svg"
        filename = f"{self._slugify(title)}_{tool_name}_{uuid.uuid4().hex[:8]}.{ext}"
        path = self.output_dir / filename
        try:
            path.write_bytes(raw)
        except Exception as exc:
            return f"[mcp_chart] Failed to write image: {exc}"
        return str(path)

    def _extract_file_path(self, payload: Any) -> Optional[str]:
        if isinstance(payload, dict):
            for key in ("file_path", "path", "filepath"):
                if key in payload and payload[key]:
                    return str(payload[key])
        return None

    def _materialize_result(self, result: Dict[str, Any], title: str, tool_name: str) -> str:
        if not isinstance(result, dict):
            return f"[mcp_chart] Unexpected result: {result}"
        if result.get("isError"):
            return f"[mcp_chart] Tool error: {result}"

        file_path = self._extract_file_path(result)
        if file_path:
            return file_path

        content = result.get("content") or []
        if not isinstance(content, list):
            content = [content]

        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image":
                data = item.get("data") or item.get("text")
                mime = item.get("mimeType") or "image/png"
                if data:
                    return self._write_image(data, mime, title, tool_name)
            if item.get("type") == "text":
                text = item.get("text") or ""
                if not text:
                    continue
                data_url = self._extract_data_url(text)
                if data_url:
                    return self._write_image(data_url["data"], data_url["mime_type"], title, tool_name)
                url = self._extract_image_url(text)
                if url:
                    downloaded = self._download_url(url, title, tool_name)
                    if downloaded:
                        return downloaded
                    return url
                try:
                    parsed = json.loads(text)
                except Exception:
                    parsed = None
                if parsed:
                    file_path = self._extract_file_path(parsed)
                    if file_path:
                        return file_path
                    if isinstance(parsed, dict) and parsed.get("data"):
                        mime = parsed.get("mimeType") or "image/png"
                        return self._write_image(parsed["data"], mime, title, tool_name)
                    url = self._find_url(parsed)
                    if url:
                        downloaded = self._download_url(url, title, tool_name)
                        if downloaded:
                            return downloaded
                        return url

        url = self._find_url(result)
        if url:
            downloaded = self._download_url(url, title, tool_name)
            if downloaded:
                return downloaded
            return url

        return f"[mcp_chart] No image content returned from {tool_name}."

    def _normalize_data(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            category = item.get("category") or item.get("label")
            value = item.get("value")
            if category is None or value is None:
                normalized.append(item)
            else:
                normalized.append({"category": category, "value": value})
        return normalized

    def _call_mcp_tool(self, tool_name: str, arguments: Dict[str, Any], title: str) -> str:
        process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        if not process.stdin or not process.stdout:
            return "[mcp_chart] Failed to start MCP chart server."

        result_value: Optional[str] = None
        stderr_text = ""
        try:
            init_id = 1
            self._send(
                process.stdin,
                {
                    "jsonrpc": "2.0",
                    "id": init_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "knowdeep", "version": "0.1.0"},
                    },
                },
            )
            init_resp = self._wait_for_id(process.stdout, init_id)
            if not init_resp:
                result_value = "[mcp_chart] MCP init timeout."
            elif "error" in init_resp:
                result_value = f"[mcp_chart] MCP init error: {init_resp['error']}"
            else:
                self._send(
                    process.stdin,
                    {"jsonrpc": "2.0", "method": "initialized", "params": {}},
                )

            if result_value is None:
                call_id = 2
                self._send(
                    process.stdin,
                    {
                        "jsonrpc": "2.0",
                        "id": call_id,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": arguments},
                    },
                )

                response = self._wait_for_id(process.stdout, call_id)
                if not response:
                    result_value = "[mcp_chart] MCP tool call timeout."
                elif "error" in response:
                    result_value = f"[mcp_chart] MCP tool error: {response['error']}"
                else:
                    result = response.get("result") or {}
                    result_value = self._materialize_result(result, title, tool_name)
        finally:
            try:
                process.terminate()
                process.wait(timeout=2)
            except Exception:
                process.kill()
            if process.stderr:
                stderr_text = process.stderr.read()
                if stderr_text:
                    self._write_stderr_log(f"server stderr: {stderr_text.strip()}")
            if result_value and result_value.startswith("[mcp_chart] No image content"):
                url = self._extract_image_url(stderr_text)
                if url:
                    downloaded = self._download_url(url, title, tool_name)
                    if downloaded:
                        result_value = downloaded
                    else:
                        result_value = url
        return result_value or "[mcp_chart] Unknown error."

    def generate_bar_chart(
        self,
        title: str,
        data: List[Dict[str, Any]],
        x_label: str = "类别",
        y_label: str = "数值",
        y_axis_min: Optional[float] = None,
    ) -> str:
        args: Dict[str, Any] = {
            "title": title,
            "data": self._normalize_data(data),
            "x_label": x_label,
            "y_label": y_label,
        }
        if y_axis_min is not None:
            args["y_axis_min"] = y_axis_min
        return self._call_mcp_tool("generate_bar_chart", args, title)

    def generate_chart(
        self,
        chart_type: str,
        title: str,
        arguments: Dict[str, Any],
    ) -> str:
        tool_name = chart_type if chart_type.startswith("generate_") else f"generate_{chart_type}"
        args = dict(arguments or {})
        args.setdefault("title", title)
        if "data" in args and isinstance(args["data"], list):
            args["data"] = self._normalize_data(args["data"])
        return self._call_mcp_tool(tool_name, args, title)

    def generate_line_chart(
        self,
        title: str,
        data: List[Dict[str, Any]],
        x_label: str = "时间",
        y_label: str = "数值",
        y_axis_min: Optional[float] = None,
    ) -> str:
        args: Dict[str, Any] = {
            "title": title,
            "data": self._normalize_data(data),
            "x_label": x_label,
            "y_label": y_label,
        }
        if y_axis_min is not None:
            args["y_axis_min"] = y_axis_min
        return self._call_mcp_tool("generate_line_chart", args, title)

    def generate_pie_chart(
        self,
        title: str,
        data: List[Dict[str, Any]],
        y_axis_min: Optional[float] = None,
    ) -> str:
        args: Dict[str, Any] = {
            "title": title,
            "data": self._normalize_data(data),
        }
        if y_axis_min is not None:
            args["y_axis_min"] = y_axis_min
        return self._call_mcp_tool("generate_pie_chart", args, title)

    async def agenerate_bar_chart(self, **kwargs: Any) -> str:
        import asyncio

        return await asyncio.to_thread(self.generate_bar_chart, **kwargs)

    async def agenerate_chart(self, **kwargs: Any) -> str:
        import asyncio

        return await asyncio.to_thread(self.generate_chart, **kwargs)

    async def agenerate_line_chart(self, **kwargs: Any) -> str:
        import asyncio

        return await asyncio.to_thread(self.generate_line_chart, **kwargs)

    async def agenerate_pie_chart(self, **kwargs: Any) -> str:
        import asyncio

        return await asyncio.to_thread(self.generate_pie_chart, **kwargs)
