import unittest
import json
import re
import tempfile
import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from openai_compat_app import create_app


class OpenAICompatAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[tuple[str, str]] = []

        def fake_run_workflow(workflow_id: str, message: str) -> str:
            self.calls.append((workflow_id, message))
            return f"workflow={workflow_id}; message={message}"

        app = create_app(
            api_key="local-test-key",
            default_model="knowdeep-report",
            workflow_id="report_q4_financial",
            run_workflow=fake_run_workflow,
        )
        self.client = TestClient(app)

    def test_models_endpoint_returns_default_model(self) -> None:
        response = self.client.get("/v1/models")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("data", body)
        self.assertEqual(body["data"][0]["id"], "knowdeep-report")

    def test_chat_completion_requires_api_key(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            json={
                "model": "knowdeep-report",
                "messages": [{"role": "user", "content": "测试"}],
            },
        )
        self.assertEqual(response.status_code, 401)
        body = response.json()
        self.assertIn("error", body)

    def test_chat_completion_calls_workflow_and_returns_openai_shape(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [
                    {"role": "system", "content": "你是助手"},
                    {"role": "user", "content": "生成报告"},
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["object"], "chat.completion")
        self.assertEqual(body["model"], "knowdeep-report")
        self.assertIn("choices", body)
        self.assertIn("workflow=report_q4_financial", body["choices"][0]["message"]["content"])
        self.assertIn("message=", body["choices"][0]["message"]["content"])

    def test_chat_completion_accepts_input_text_items(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": "请生成报告"}],
                    }
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.calls), 1)

    def test_chat_completion_auto_disables_web_when_workspace_file_path_exists(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [{"role": "user", "content": "请分析 workspace/source_1.md 并生成报告"}],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.calls), 1)
        _, message = self.calls[0]
        payload = json.loads(message)
        self.assertEqual(payload["input_paths"], ["workspace/source_1.md"])
        self.assertFalse(payload["use_web"])

    def test_chat_completion_auto_enables_web_when_no_input_file(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [{"role": "user", "content": "请联网搜索并生成报告"}],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.calls), 1)
        _, message = self.calls[0]
        payload = json.loads(message)
        self.assertEqual(payload["input_paths"], [])
        self.assertTrue(payload["use_web"])

    def test_chat_completion_disables_web_when_top_level_files_present(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [{"role": "user", "content": "请分析并输出总结"}],
                "files": [{"name": "report.pdf", "size": 12345}],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.calls), 1)
        _, message = self.calls[0]
        payload = json.loads(message)
        self.assertFalse(payload["use_web"])

    def test_chat_completion_disables_web_when_user_content_contains_file_item(self) -> None:
        response = self.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer local-test-key"},
            json={
                "model": "knowdeep-report",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "请基于上传文件分析"},
                            {"type": "file", "file": {"name": "q4.xlsx"}},
                        ],
                    }
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.calls), 1)
        _, message = self.calls[0]
        payload = json.loads(message)
        self.assertFalse(payload["use_web"])

    def test_chat_completion_returns_report_and_package_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            chart_path = workspace / "charts" / "c1.png"
            chart_path.parent.mkdir(parents=True, exist_ok=True)
            chart_path.write_bytes(b"png")

            def fake_run_workflow(_: str, message: str) -> dict:
                payload = json.loads(message)
                out = payload.get("out", "runs/report.md")
                out_path = workspace / out
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text("![图](workspace/charts/c1.png)\n报告正文", encoding="utf-8")
                return {
                    "report_response": "![图](workspace/charts/c1.png)\n报告正文",
                    "chart_artifacts": json.dumps(
                        [{"chart_id": "c1", "file_path": str(chart_path)}],
                        ensure_ascii=False,
                    ),
                }

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [{"role": "user", "content": "生成带图报告"}],
                },
            )
            self.assertEqual(response.status_code, 200)
            content = response.json()["choices"][0]["message"]["content"]
            self.assertIn("在线查看 Markdown 报告", content)
            self.assertIn("下载完整报告包", content)
            self.assertRegex(content, r"http://testserver/workspace/runs/[a-z0-9]+/assets/image_\d{3}\.png")

            report_match = re.search(r"\((http://testserver/workspace/[^)]+/report\.md)\)", content)
            self.assertIsNotNone(report_match)
            report_url = report_match.group(1).replace("http://testserver", "")
            report_resp = client.get(report_url)
            self.assertEqual(report_resp.status_code, 200)
            self.assertRegex(
                report_resp.text,
                r"http://testserver/workspace/runs/[a-z0-9]+/assets/image_\d{3}\.png",
            )

            match = re.search(r"\((http://testserver/workspace/[^)]+report_bundle\.zip)\)", content)
            self.assertIsNotNone(match)
            package_url = match.group(1).replace("http://testserver", "")
            package_resp = client.get(package_url)
            self.assertEqual(package_resp.status_code, 200)

    def test_report_image_relative_to_workspace_root_is_rewritten_and_packaged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            chart_path = workspace / "chart_a.png"
            chart_path.write_bytes(b"png-a")

            def fake_run_workflow(_: str, message: str) -> dict:
                payload = json.loads(message)
                out = payload.get("out", "runs/report.md")
                out_path = workspace / out
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text("![A](chart_a.png)\n报告正文", encoding="utf-8")
                return {"report_response": "![A](chart_a.png)\n报告正文"}

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [{"role": "user", "content": "生成带图报告"}],
                },
            )
            self.assertEqual(response.status_code, 200)
            content = response.json()["choices"][0]["message"]["content"]
            self.assertRegex(content, r"http://testserver/workspace/runs/[a-z0-9]+/assets/image_\d{3}\.png")

            match = re.search(r"\((http://testserver/workspace/[^)]+report_bundle\.zip)\)", content)
            self.assertIsNotNone(match)
            package_url = match.group(1).replace("http://testserver", "")
            package_resp = client.get(package_url)
            self.assertEqual(package_resp.status_code, 200)

            with zipfile.ZipFile(io.BytesIO(package_resp.content)) as zf:
                names = zf.namelist()
                self.assertIn("report.md", names)
                self.assertIn("assets/image_001.png", names)
                bundled_md = zf.read("report.md").decode("utf-8")
                self.assertIn("![A](assets/image_001.png)", bundled_md)

    def test_chart_artifacts_fenced_json_maps_placeholders_and_packs_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            chart_1 = workspace / "chart_1.png"
            chart_4 = workspace / "chart_4.png"
            chart_1.write_bytes(b"png-1")
            chart_4.write_bytes(b"png-4")

            def fake_run_workflow(_: str, message: str) -> dict:
                payload = json.loads(message)
                out = payload.get("out", "runs/report.md")
                out_path = workspace / out
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    f"![P1](file_path_placeholder_1)\n![C4](file_path_chart_4)\n![F]({chart_1.as_uri()})\n",
                    encoding="utf-8",
                )
                artifacts = (
                    "图表已生成：\n"
                    "```json\n"
                    + json.dumps(
                        [
                            {"chart_id": "chart_4", "file_path": str(chart_4)},
                            {"chart_id": "chart_1", "file_path": str(chart_1)},
                        ],
                        ensure_ascii=False,
                    )
                    + "\n```"
                )
                return {"report_response": out_path.read_text(encoding="utf-8"), "chart_artifacts": artifacts}

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [{"role": "user", "content": "生成带图报告"}],
                },
            )
            self.assertEqual(response.status_code, 200)
            content = response.json()["choices"][0]["message"]["content"]
            self.assertNotIn("file_path_placeholder_1", content)
            self.assertNotIn("file_path_chart_4", content)
            self.assertNotIn("file://", content)

            match = re.search(r"\((http://testserver/workspace/[^)]+report_bundle\.zip)\)", content)
            self.assertIsNotNone(match)
            package_url = match.group(1).replace("http://testserver", "")
            package_resp = client.get(package_url)
            self.assertEqual(package_resp.status_code, 200)

            with zipfile.ZipFile(io.BytesIO(package_resp.content)) as zf:
                names = zf.namelist()
                self.assertIn("report.md", names)
                asset_names = [name for name in names if name.startswith("assets/")]
                self.assertEqual(len(asset_names), 2)
                for name in asset_names:
                    self.assertRegex(name, r"^assets/image_\d{3}\.png$")
                bundled_md = zf.read("report.md").decode("utf-8")
                self.assertRegex(bundled_md, r"assets/image_\d{3}\.png")

    def test_newly_generated_workspace_images_are_staged_when_artifacts_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)

            def fake_run_workflow(_: str, message: str) -> dict:
                payload = json.loads(message)
                out = payload.get("out", "runs/report.md")
                out_path = workspace / out
                out_path.parent.mkdir(parents=True, exist_ok=True)
                generated = workspace / "fresh_generated_chart.png"
                generated.write_bytes(b"new-png")
                report_text = "![图1](file_path_placeholder_1)\n正文"
                out_path.write_text(report_text, encoding="utf-8")
                return {"report_response": report_text}

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [{"role": "user", "content": "生成报告"}],
                },
            )
            self.assertEqual(response.status_code, 200)
            content = response.json()["choices"][0]["message"]["content"]
            self.assertRegex(content, r"http://testserver/workspace/runs/[a-z0-9]+/assets/image_\d{3}\.png")
            self.assertNotIn("file_path_placeholder_1", content)

            match = re.search(r"\((http://testserver/workspace/[^)]+report_bundle\.zip)\)", content)
            self.assertIsNotNone(match)
            package_url = match.group(1).replace("http://testserver", "")
            package_resp = client.get(package_url)
            self.assertEqual(package_resp.status_code, 200)

            with zipfile.ZipFile(io.BytesIO(package_resp.content)) as zf:
                names = zf.namelist()
                self.assertIn("report.md", names)
                self.assertIn("assets/image_001.png", names)
                bundled_md = zf.read("report.md").decode("utf-8")
                self.assertIn("assets/image_001.png", bundled_md)

    def test_top_level_file_content_is_materialized_into_input_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            calls: list[str] = []

            def fake_run_workflow(_: str, message: str) -> str:
                calls.append(message)
                return "ok"

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [{"role": "user", "content": "请根据上传文件生成报告"}],
                    "files": [{"name": "input.txt", "content": "这是上传文件内容"}],
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(calls), 1)
            payload = json.loads(calls[0])
            self.assertGreaterEqual(len(payload["input_paths"]), 1)
            self.assertFalse(payload["use_web"])

            rel_path = payload["input_paths"][0]
            file_path = workspace / rel_path
            self.assertTrue(file_path.exists())
            self.assertIn("这是上传文件内容", file_path.read_text(encoding="utf-8"))

    def test_user_file_item_data_url_is_materialized_into_input_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            calls: list[str] = []

            def fake_run_workflow(_: str, message: str) -> str:
                calls.append(message)
                return "ok"

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "请基于文件分析"},
                                {
                                    "type": "file",
                                    "file": {
                                        "name": "notes.md",
                                        "url": "data:text/markdown;base64,IyB0aXRsZQotIGRhdGEK",
                                    },
                                },
                            ],
                        }
                    ],
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(calls), 1)
            payload = json.loads(calls[0])
            self.assertGreaterEqual(len(payload["input_paths"]), 1)
            self.assertFalse(payload["use_web"])

            rel_path = payload["input_paths"][0]
            file_path = workspace / rel_path
            self.assertTrue(file_path.exists())
            self.assertIn("# title", file_path.read_text(encoding="utf-8"))

    def test_input_file_id_resolves_from_metadata_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            calls: list[str] = []

            def fake_run_workflow(_: str, message: str) -> str:
                calls.append(message)
                return "ok"

            app = create_app(
                api_key="local-test-key",
                default_model="knowdeep-report",
                workflow_id="report_q4_financial",
                run_workflow=fake_run_workflow,
                workspace_dir=workspace,
            )
            client = TestClient(app)

            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer local-test-key"},
                json={
                    "model": "knowdeep-report",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "input_text", "text": "请根据上传文件生成报告"},
                                {"type": "input_file", "file_id": "file-abc123"},
                            ],
                        }
                    ],
                    "metadata": {
                        "files": [
                            {
                                "id": "file-abc123",
                                "name": "note.txt",
                                "content": "这是 metadata 文件内容",
                            }
                        ]
                    },
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(calls), 1)
            payload = json.loads(calls[0])
            self.assertGreaterEqual(len(payload["input_paths"]), 1)
            self.assertFalse(payload["use_web"])

            rel_path = payload["input_paths"][0]
            file_path = workspace / rel_path
            self.assertTrue(file_path.exists())
            self.assertIn("metadata 文件内容", file_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
