from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AgentOSDockerPackagingTests(unittest.TestCase):
    def test_dockerfile_installs_runtime_dependencies_and_exposes_6006(self) -> None:
        dockerfile = ROOT / "Dockerfile"
        self.assertTrue(dockerfile.exists(), "Dockerfile should exist at repo root")
        text = dockerfile.read_text(encoding="utf-8")

        self.assertIn("python:3.12-slim", text)
        self.assertIn("nodejs", text)
        self.assertIn("npm", text)
        self.assertIn("uvicorn agent_os_app:app", text)
        self.assertIn("--port 6006", text)
        self.assertIn("EXPOSE 6006", text)

    def test_compose_maps_public_port_and_mcp_server_port(self) -> None:
        compose = ROOT / "docker-compose.yml"
        self.assertTrue(compose.exists(), "docker-compose.yml should exist at repo root")
        text = compose.read_text(encoding="utf-8")

        self.assertIn("agentos:", text)
        self.assertIn("6006:6006", text)
        self.assertIn("agent_os_app:app", text)
        self.assertIn("0.0.0.0", text)
        self.assertIn(".env", text)

    def test_dockerignore_reduces_context_size(self) -> None:
        dockerignore = ROOT / ".dockerignore"
        self.assertTrue(dockerignore.exists(), ".dockerignore should exist")
        text = dockerignore.read_text(encoding="utf-8")

        self.assertIn(".git", text)
        self.assertIn(".venv", text)
        self.assertIn("workspace", text)

    def test_agentos_supports_legacy_and_current_workflow_ids(self) -> None:
        app_file = ROOT / "agent_os_app.py"
        self.assertTrue(app_file.exists(), "agent_os_app.py should exist at repo root")
        text = app_file.read_text(encoding="utf-8")

        self.assertIn("report_q4_financial", text)
        self.assertIn("generate_financial_report", text)
        self.assertIn("report_generation_workflow", text)

    def test_local_one_click_launcher_script_exists(self) -> None:
        script = ROOT / "scripts" / "start_local_openai.sh"
        self.assertTrue(script.exists(), "scripts/start_local_openai.sh should exist")
        text = script.read_text(encoding="utf-8")

        self.assertIn("uvicorn agent_os_app:app", text)
        self.assertIn("uvicorn openai_compat_app:app", text)
        self.assertIn("trap cleanup", text)

    def test_openai_only_launcher_script_exists(self) -> None:
        script = ROOT / "scripts" / "start_openai_only.sh"
        self.assertTrue(script.exists(), "scripts/start_openai_only.sh should exist")
        text = script.read_text(encoding="utf-8")

        self.assertIn("uvicorn openai_compat_app:app", text)
        self.assertNotIn("uvicorn agent_os_app:app", text)

    def test_write_report_step_has_output_path_fallback(self) -> None:
        workflow_file = ROOT / "src" / "workflow_report.py"
        self.assertTrue(workflow_file.exists(), "src/workflow_report.py should exist")
        text = workflow_file.read_text(encoding="utf-8")

        self.assertIn("coerce_workflow_input(", text)
        self.assertIn("ctx.setdefault(\"output_path\"", text)


if __name__ == "__main__":
    unittest.main()
