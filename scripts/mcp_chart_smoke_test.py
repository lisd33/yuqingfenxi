#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


def _ensure_repo_root() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))


def main() -> int:
    _ensure_repo_root()
    from src.tools.chart_tool import McpChartTool

    output_dir = Path("workspace").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    tool = McpChartTool(output_dir=output_dir)
    data = [
        {"category": "Alpha", "value": 12},
        {"category": "Beta", "value": 7},
        {"category": "Gamma", "value": 19},
    ]

    result = tool.generate_bar_chart(
        title="Smoke Test Bar Chart",
        data=data,
        x_label="Category",
        y_label="Value",
    )

    print(result)
    if isinstance(result, str) and result.startswith("[mcp_chart]"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
