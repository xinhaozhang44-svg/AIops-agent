from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.io_utils import read_json
from core.planner_param_gate import collect_planner_param_refs, missing_planner_params, resolve_planner_params


class PlannerParamGateTest(unittest.TestCase):
    def test_collects_param_refs_from_artifacts_and_batches(self) -> None:
        steps = {
            "artifacts": [
                {"path": "a", "param_refs": ["namespace", "cpu_limit"]},
            ],
            "batches": [
                {"batch_id": "b1", "param_refs": ["cpu_limit", "memory_limit"]},
            ],
        }

        self.assertEqual(
            collect_planner_param_refs(steps),
            ["namespace", "cpu_limit", "memory_limit"],
        )

    def test_missing_planner_params_compares_against_runtime_params(self) -> None:
        steps = {
            "artifacts": [
                {"path": "a", "param_refs": ["namespace", "cpu_limit", "memory_limit"]},
            ],
        }
        runtime_context = {"params": {"namespace": "default", "cpu_limit": "500m"}}

        self.assertEqual(missing_planner_params(steps, runtime_context), ["memory_limit"])

    def test_planner_param_writeback_goes_to_candidate_pool_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            candidate_dir = Path(temp) / "candidates"
            checkpoint_dir = Path(temp) / "checkpoints" / "task-1"
            steps = {
                "domain_id": "k8s/lifecycle_ops",
                "artifacts": [
                    {"path": "k8s/deployment.yaml", "param_refs": ["cpu_limit"]},
                ],
            }
            runtime_context = {"params": {}, "project_id": "xzs"}
            route_decision = {"route": "k8s_lifecycle_ops", "domain": "k8s/lifecycle_ops"}
            user_params: dict[str, object] = {}

            with patch("core.planner_param_gate.PENDING_PARAM_CANDIDATE_DIR", candidate_dir):
                with patch("core.planner_param_gate.read_line", side_effect=["500m", "3"]):
                    report = resolve_planner_params(
                        executable_steps=steps,
                        runtime_context=runtime_context,
                        route_decision=route_decision,
                        user_params=user_params,
                        interactive=True,
                        checkpoint_dir=checkpoint_dir,
                        user_request="部署 xzs，限制 CPU 500m",
                    )

            self.assertEqual(report["answered_params"], {"cpu_limit": "500m"})
            self.assertEqual(report["candidate_params"], ["cpu_limit"])
            self.assertEqual(report["written_params"], [])
            self.assertEqual(runtime_context["params"]["cpu_limit"], "500m")
            pool = read_json(candidate_dir / "task-1.json", default={})
            self.assertEqual(pool["task_id"], "task-1")
            self.assertEqual(pool["allowed_params"][0]["name"], "cpu_limit")
            self.assertEqual(pool["allowed_params"][0]["scope"], "route_project")
            self.assertEqual(pool["allowed_params"][0]["project_id"], "xzs")
            self.assertTrue(pool["allowed_params"][0]["param_value_write_allowed"])
            self.assertEqual(pool["runtime_params"]["cpu_limit"], "500m")

    def test_runtime_only_planner_param_still_goes_to_candidate_pool(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            candidate_dir = Path(temp) / "candidates"
            checkpoint_dir = Path(temp) / "checkpoints" / "task-runtime"
            state_path = Path(temp) / "planner_param_gate_state.json"
            steps = {
                "domain_id": "k8s/lifecycle_ops",
                "artifacts": [
                    {"path": "k8s/deployment.yaml", "param_refs": ["k8s_cpu_request"]},
                ],
            }
            runtime_context = {"params": {}, "project_id": "xzs"}
            route_decision = {"route": "k8s_lifecycle_ops", "domain": "k8s/lifecycle_ops"}
            user_params: dict[str, object] = {}

            with patch("core.planner_param_gate.PENDING_PARAM_CANDIDATE_DIR", candidate_dir):
                with patch("core.planner_param_gate.PLANNER_PARAM_GATE_STATE_PATH", state_path):
                    with patch("core.planner_param_gate.read_line", side_effect=["512m", "0"]):
                        report = resolve_planner_params(
                            executable_steps=steps,
                            runtime_context=runtime_context,
                            route_decision=route_decision,
                            user_params=user_params,
                            interactive=True,
                            checkpoint_dir=checkpoint_dir,
                            user_request="部署 xzs，CPU request 512m",
                        )

            self.assertEqual(report["candidate_params"], ["k8s_cpu_request"])
            self.assertEqual(report["target_paths"], [])
            pool = read_json(candidate_dir / "task-runtime.json", default={})
            candidate = pool["allowed_params"][0]
            self.assertEqual(candidate["name"], "k8s_cpu_request")
            self.assertEqual(candidate["scope"], "runtime_only")
            self.assertEqual(candidate["target_path"], "")
            self.assertFalse(candidate["param_value_write_allowed"])
            self.assertEqual(pool["runtime_params"]["k8s_cpu_request"], "512m")

    def test_hash_prefixed_input_is_runtime_instruction_not_param_value(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            candidate_dir = Path(temp) / "candidates"
            checkpoint_dir = Path(temp) / "checkpoints" / "task-instruction"
            state_path = Path(temp) / "planner_param_gate_state.json"
            steps = {
                "domain_id": "k8s/lifecycle_ops",
                "artifacts": [
                    {"path": "k8s/deployment.yaml", "param_refs": ["k8s_image_pull_secret"]},
                ],
            }
            runtime_context = {"params": {}, "project_id": "xzs"}
            route_decision = {"route": "k8s_lifecycle_ops", "domain": "k8s/lifecycle_ops"}
            user_params: dict[str, object] = {}

            with patch("core.planner_param_gate.PENDING_PARAM_CANDIDATE_DIR", candidate_dir):
                with patch("core.planner_param_gate.PLANNER_PARAM_GATE_STATE_PATH", state_path):
                    with patch("core.planner_param_gate.read_line", side_effect=["###我已经配置免密登录了"]):
                        report = resolve_planner_params(
                            executable_steps=steps,
                            runtime_context=runtime_context,
                            route_decision=route_decision,
                            user_params=user_params,
                            interactive=True,
                            checkpoint_dir=checkpoint_dir,
                            user_request="部署 xzs 到 K8s",
                        )

            self.assertEqual(report["answered_params"], {})
            self.assertNotIn("k8s_image_pull_secret", runtime_context["params"])
            self.assertEqual(
                runtime_context["planner_param_instructions"][0],
                {
                    "param": "k8s_image_pull_secret",
                    "instruction": "我已经配置免密登录了",
                    "source": "planner_param_gate",
                },
            )
            pool = read_json(candidate_dir / "task-instruction.json", default={})
            candidate = pool["allowed_params"][0]
            self.assertEqual(candidate["candidate_kind"], "instruction")
            self.assertEqual(candidate["instruction"], "我已经配置免密登录了")
            self.assertFalse(candidate["param_value_write_allowed"])
            self.assertEqual(pool["runtime_instructions"][0]["param"], "k8s_image_pull_secret")

    def test_existing_user_params_satisfy_planner_refs_without_reasking(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            state_path = Path(temp) / "planner_param_gate_state.json"
            steps = {
                "artifacts": [
                    {"path": "k8s/deployment.yaml", "param_refs": ["k8s_liveness_probe_path"]},
                ],
            }
            runtime_context = {"params": {}}
            user_params: dict[str, object] = {"k8s_liveness_probe_path": "/actuator/health/liveness"}

            with patch("core.planner_param_gate.PLANNER_PARAM_GATE_STATE_PATH", state_path):
                with patch("core.planner_param_gate.read_line") as read_line_mock:
                    report = resolve_planner_params(
                        executable_steps=steps,
                        runtime_context=runtime_context,
                        route_decision={"route": "cicd_pipeline_config"},
                        user_params=user_params,
                        interactive=True,
                    )

            read_line_mock.assert_not_called()
            self.assertEqual(report["missing_params"], [])
            self.assertEqual(report["answered_params"], {})
            self.assertEqual(runtime_context["params"]["k8s_liveness_probe_path"], "/actuator/health/liveness")


if __name__ == "__main__":
    unittest.main()
