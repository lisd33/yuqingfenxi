import unittest
from pathlib import Path

class WorkflowChartFallbackTests(unittest.TestCase):
    def test_generate_charts_contains_single_pass_fallback_logic(self) -> None:
        workflow_file = Path(__file__).resolve().parents[1] / "src" / "workflow_report.py"
        self.assertTrue(workflow_file.exists(), "src/workflow_report.py should exist")
        text = workflow_file.read_text(encoding="utf-8")

        self.assertIn("def _has_approved_chart_entries(", text)
        self.assertIn("retry_checked = ctx.get(\"chart_plan_checked_retry\")", text)
        self.assertIn("primary_checked = ctx.get(\"chart_plan_checked\")", text)
        self.assertIn("if _has_approved_chart_entries(retry_checked):", text)
        self.assertIn("elif _has_approved_chart_entries(primary_checked):", text)
        self.assertIn("retry_checked or primary_checked or \"\"", text)


if __name__ == "__main__":
    unittest.main()
