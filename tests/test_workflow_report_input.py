import json
import tempfile
import unittest
from pathlib import Path

from src.workflow_input import coerce_workflow_input


class WorkflowReportInputTests(unittest.TestCase):
    def test_json_message_supports_cli_style_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                {
                    "input_paths": ["workspace/source_1.md", "workspace/source_2.md"],
                    "out": "workspace/final.md",
                    "goal": "测试目标",
                    "use_web": True,
                },
                ensure_ascii=False,
            )

            result = coerce_workflow_input(payload, workspace=workspace, default_use_web=False)

            self.assertEqual(result["goal"], "测试目标")
            self.assertTrue(result["use_web"])
            self.assertEqual(
                result["output_path"],
                str((workspace / "final.md").resolve()),
            )
            self.assertEqual(
                result["input_paths"],
                [
                    str((workspace / "source_1.md").resolve()),
                    str((workspace / "source_2.md").resolve()),
                ],
            )

    def test_non_json_message_is_treated_as_goal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)

            result = coerce_workflow_input("只是一句目标", workspace=workspace, default_use_web=False)

            self.assertEqual(result["goal"], "只是一句目标")
            self.assertFalse(result["use_web"])
            self.assertEqual(result["output_path"], str((workspace / "report.md").resolve()))


if __name__ == "__main__":
    unittest.main()
