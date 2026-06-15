from __future__ import annotations

import unittest
from unittest.mock import patch

from core.repair_loop import run_pipeline


def _steps(user_request, route_decision, runtime_context, repair_feedback=None):
    return {
        "user_request": user_request,
        "route": route_decision["route"],
        "purpose": "executable_steps",
        "params_snapshot": sorted(runtime_context.get("params", {}).keys()),
        "repair_feedback_count": len(repair_feedback or []),
        "steps": ["生成可审核 dry-run 产物"],
        "acceptance_criteria": [],
        "required_artifacts": [],
        "artifacts": [
            {"path": "Jenkinsfile", "type": "jenkinsfile", "purpose": "pipeline", "depends_on": [], "acceptance_refs": [], "param_refs": []},
            {"path": "deployment.yaml", "type": "yaml", "purpose": "deployment", "depends_on": [], "acceptance_refs": [], "param_refs": []},
            {"path": "service.yaml", "type": "yaml", "purpose": "service", "depends_on": [], "acceptance_refs": [], "param_refs": []},
        ],
        "batches": [
            {
                "batch_id": "batch-1",
                "purpose": "generate cicd artifacts",
                "artifact_paths": ["Jenkinsfile", "deployment.yaml", "service.yaml"],
                "depends_on_batches": [],
                "param_refs": [],
            }
        ],
        "risk_controls": [{"control": "dry-run", "reason": "测试不执行真实变更"}],
    }


def _execute_batch(user_request, batch, artifact_specs, params, generated_files, feedback=None):
    if params.get("project_name") == "xzs":
        assert "context_agent" in batch
    service_type = params.get("service_type", "ClusterIP")
    service_lines = [
        "apiVersion: v1",
        "kind: Service",
        f"type: {service_type}",
    ]
    if service_type == "NodePort" and params.get("node_port"):
        service_lines.append(f"nodePort: {params['node_port']}")
    return {
        "generated_files": {
            "Jenkinsfile": f"credentialsId: '{params.get('gitlab_credentials_id')}'",
            "deployment.yaml": "kind: Deployment",
            "service.yaml": "\n".join(service_lines),
        },
        "notes": [],
        "param_bindings": [],
        "compliance": [],
    }


class BlackboxScenarioTest(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            "os.environ",
            {
                "AIOPS_ALLOW_PLANNER_FALLBACK": "1",
                "AIOPS_JUDGE_MODE": "local",
                "LLM_LOG": "0",
            },
            clear=False,
        )
        self.env_patch.start()
        self.step_patch = patch("core.repair_loop.plan_executable_steps", side_effect=_steps)
        self.step_patch.start()
        self.context_patch = patch("core.orchestrator.update_context", side_effect=self._context)
        self.context_patch.start()
        self.generation_patch = patch("core.orchestrator.execute_batch", side_effect=_execute_batch)
        self.generation_patch.start()

    def tearDown(self) -> None:
        self.generation_patch.stop()
        self.context_patch.stop()
        self.step_patch.stop()
        self.env_patch.stop()

    def _context(
        self,
        *,
        user_request,
        planner_output,
        batches,
        current_batch,
        artifact_specs,
        generated_files,
        state=None,
        last_batch_result=None,
        feedback=None,
    ):
        completed = list((state or {}).get("progress", {}).get("completed_batches", []))
        if last_batch_result and last_batch_result.get("batch_id"):
            completed.append(last_batch_result["batch_id"])
        return {
            "progress": {
                "current": str((current_batch or {}).get("batch_id", "done")),
                "completed_batches": completed,
                "pending_batches": [],
            },
            "memory": [],
            "contracts": [],
            "executor_context": {
                "progress": "test context",
                "must_keep": [],
                "related_files": [],
                "warnings": [],
            },
        }

    def test_cicd_converges_saved_xzs_profile_for_nodeport_release(self) -> None:
        with patch("core.repair_loop.critic", return_value={"verdict": "passed", "status": "passed", "issues": []}):
            result = run_pipeline(
                user_request="发布 xzs version 2.3.4，使用 NodePort 暴露服务",
                domain_id="cicd_pipeline_config",
                interactive=False,
                progress_enabled=False,
            )

        self.assertEqual(result["status"], "passed")
        params = result["runtime_context"]["params"]
        self.assertEqual(params["project_name"], "xzs")
        self.assertEqual(params["image_tag"], "2.3.4")
        self.assertEqual(params["service_type"], "NodePort")
        self.assertEqual(params["node_port"], 30080)

        artifact = result["artifact_result"]["artifact"]
        self.assertEqual(artifact["image_ref"], "192.168.10.129:8888/agent/xzs:2.3.4")
        self.assertIn("nodePort: 30080", artifact["generated_files"]["service.yaml"])
        jenkinsfile = artifact["generated_files"]["Jenkinsfile"]
        self.assertIn("credentialsId: '", jenkinsfile)
        self.assertNotIn("PRIVATE-TOKEN", jenkinsfile)
        self.assertNotIn("password=", jenkinsfile.lower())

    def test_cicd_unknown_project_stops_before_generation(self) -> None:
        with patch("core.orchestrator.execute_batch") as execute_mock:
            result = run_pipeline(
                user_request="发布 newapp version 1.0",
                domain_id="cicd_pipeline_config",
                interactive=False,
                progress_enabled=False,
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "missing_params_non_interactive")
        self.assertIn("project_name", result["runtime_context"]["missing_params"])
        execute_mock.assert_not_called()

    def test_repair_loop_enters_second_attempt_on_judge_failure(self) -> None:
        """judge 失败后会进入第二轮修复，第二轮携带上一轮的反馈。"""
        judge_reports = [
            {
                "status": "failed",
                "issues": [
                    {
                        "type": "missing_requirement",
                        "severity": "high",
                        "param": None,
                        "reason": "缺少 Harbor 容器/registry 检查步骤",
                        "suggestion": "补充 docker ps 或 registry/nginx 检查",
                        "need_user_input": False,
                    }
                ],
            },
            {"status": "passed", "issues": []},
        ]
        captured_feedback: list[list[dict[str, object]]] = []

        def capture_steps(user_request, route_decision, runtime_context, repair_feedback=None):
            captured_feedback.append(repair_feedback or [])
            return _steps(user_request, route_decision, runtime_context, repair_feedback)

        with patch("core.repair_loop.plan_executable_steps", side_effect=capture_steps):
            with patch("core.repair_loop.judge", side_effect=judge_reports):
                with patch("core.repair_loop.critic", return_value={"verdict": "passed", "status": "passed", "issues": []}):
                    result = run_pipeline(
                        user_request="发布 xzs version 1.0，检查 Harbor 健康状态",
                        domain_id="cicd_pipeline_config",
                        interactive=False,
                        max_attempts=2,
                        progress_enabled=False,
                    )

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["attempt"], 2)
        # attempt 1 时 plan_executable_steps 被调用一次（第 2 轮 step_planner 被缓存复用）
        self.assertEqual(len(captured_feedback), 1)
        self.assertEqual(captured_feedback[0], [])


if __name__ == "__main__":
    unittest.main()
