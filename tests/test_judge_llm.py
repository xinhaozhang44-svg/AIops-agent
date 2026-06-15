from __future__ import annotations

import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from core.executor import _image_ref, _llm_code_generation_artifacts, _render_deployment, _render_jenkinsfile, _render_service
from core.judge import _review_params, judge


class JudgeLlmTest(unittest.TestCase):
    def test_review_params_keep_required_and_explicit_only(self) -> None:
        params = _review_params({
            "user_request": "生成发布方案 kubeconfig_credentials_id=kubeconfig-finance-prod",
            "required_params": ["git_url"],
            "params": {
                "git_url": "git@example.com:app.git",
                "kubeconfig_credentials_id": "kubeconfig-finance-prod",
                "k8s_master_ip": "192.168.10.102",
            },
        })

        self.assertIn("git_url", params)
        self.assertIn("kubeconfig_credentials_id", params)
        self.assertNotIn("k8s_master_ip", params)

    def test_llm_judge_controls_status_for_param_mismatch(self) -> None:
        runtime_context = {
            "route": "code_generation",
            "user_request": "生成 Prometheus values.yaml，保留 7 天",
            "params": {
                "script_goal": "生成 Prometheus values.yaml，保留 7 天",
                "retention_days": 7,
            },
            "missing_params": [],
        }
        artifact_result = {
            "artifact": {
                "kind": "code_generation_preview",
                "generation_status": "generated",
                "generated_files": {
                    "values.yaml": "prometheus:\n  prometheusSpec:\n    retention: 15d\n",
                },
                "planner_output": {
                    "steps": ["生成 values.yaml，保留 {{ retention_days }} 天"],
                },
                "param_bindings": [
                    {
                        "param": "retention_days",
                        "value": "15d",
                        "files": ["values.yaml"],
                    }
                ],
                "compliance": [
                    {
                        "requirement": "保留 7 天",
                        "status": "satisfied",
                        "evidence": "retention: 15d",
                    }
                ],
                "steps": ["生成 values.yaml，保留 7 天"],
            },
        }
        llm_response = {
            "verdict": "failed",
            "issues": [
                {
                    "type": "param_value_mismatch",
                    "severity": "high",
                    "param": "retention_days",
                    "expected": "7",
                    "actual": "15d",
                    "file": "values.yaml",
                    "reason": "运行参数 retention_days=7，但产物写成 15d",
                    "suggestion": "将 retention 改为 7d",
                    "need_user_input": False,
                }
            ],
        }

        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat", return_value=json.dumps(llm_response, ensure_ascii=False)) as chat_mock:
                report = judge(runtime_context, artifact_result)

        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["semantic_verdict"], "failed")
        self.assertEqual(report["issues"][0]["type"], "param_value_mismatch")
        prompt = chat_mock.call_args.args[0]
        self.assertIn("params 是事实源", prompt)
        self.assertNotIn("planned_steps", prompt)
        self.assertIn('"retention_days": 7', prompt)
        self.assertIn("retention: 15d", prompt)

    def test_local_blocking_precheck_skips_llm_judge(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "code_generation",
                        "params": {},
                        "missing_params": ["target"],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {"script.sh": "echo ok"},
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("missing_param", issue_types)
        chat_mock.assert_not_called()

    def test_cicd_deployment_service_namespace_is_blocked_locally(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "cicd",
                        "params": {"namespace": "payment-gateway"},
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "deployment.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: payment-gateway\n  namespace: default\n",
                                "service.yaml": "apiVersion: v1\nkind: Service\nmetadata:\n  name: payment-gateway\n",
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("manifest_embedded_namespace", issue_types)
        chat_mock.assert_not_called()

    def test_cicd_docker_registry_scheme_is_blocked_locally(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "cicd",
                        "params": {"harbor_url": "http://harbor.example.com", "harbor_registry": "harbor.example.com"},
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "Jenkinsfile": "sh 'docker push http://harbor.example.com/agent/payment-gateway:git-a1b2c3d'",
                                "README.md": "Harbor UI: http://harbor.example.com",
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("docker_registry_has_scheme", issue_types)
        chat_mock.assert_not_called()

    def test_cicd_jenkins_apply_requires_apply_changes_and_input(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "cicd",
                        "params": {},
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "Jenkinsfile": "pipeline { stages { stage('Deploy') { steps { sh 'kubectl apply -f deployment.yaml' } } } }",
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("jenkins_apply_missing_dual_gate", issue_types)
        chat_mock.assert_not_called()

    def test_cicd_jenkins_input_must_not_be_guarded_by_false_apply_changes(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "cicd",
                        "params": {},
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "Jenkinsfile": "\n".join([
                                    "pipeline {",
                                    "  stages {",
                                    "    stage('Manual Approval') {",
                                    "      steps { script { if (!params.APPLY_CHANGES) { input message: 'Apply?' } } }",
                                    "    }",
                                    "    stage('Deploy') {",
                                    "      steps { sh 'kubectl apply -f deployment.yaml' }",
                                    "    }",
                                    "  }",
                                    "}",
                                ]),
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("jenkins_apply_gate_inverted", issue_types)
        chat_mock.assert_not_called()

    def test_cicd_readme_harbor_url_does_not_trigger_registry_scheme_check(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat", return_value=json.dumps({"verdict": "passed", "issues": []})) as chat_mock:
                report = judge(
                    {
                        "route": "cicd",
                        "params": {"harbor_url": "http://harbor.example.com", "harbor_registry": "harbor.example.com"},
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "README.md": "Harbor UI: http://harbor.example.com",
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "passed")
        chat_mock.assert_called_once()

    def test_fallback_k8s_manifests_do_not_embed_namespace(self) -> None:
        params = {
            "project_name": "payment-gateway",
            "namespace": "payment-gateway",
            "container_port": 8080,
            "image_name": "payment-gateway",
            "image_tag": "git-a1b2c3d",
            "harbor_url": "harbor.example.com",
            "harbor_project": "agent",
        }

        deployment = _render_deployment(params)
        service = _render_service(params)

        self.assertNotIn("namespace:", deployment)
        self.assertNotIn("namespace:", service)

    def test_fallback_image_uses_harbor_registry_over_harbor_url(self) -> None:
        params = {
            "project_name": "payment-gateway",
            "harbor_url": "http://harbor-ui.example.com",
            "harbor_registry": "registry.example.com:8443",
            "harbor_project": "agent",
            "image_name": "payment-gateway",
            "image_tag": "git-a1b2c3d",
        }

        image_ref = _image_ref(params)
        jenkinsfile = _render_jenkinsfile(params)

        self.assertEqual(image_ref, "registry.example.com:8443/agent/payment-gateway:git-a1b2c3d")
        self.assertIn("docker login registry.example.com:8443", jenkinsfile)
        self.assertNotIn("docker login http://", jenkinsfile)

    def test_fallback_jenkinsfile_uses_dry_run_and_dual_apply_gate(self) -> None:
        params = {
            "project_name": "payment-gateway",
            "namespace": "payment-gateway",
            "harbor_registry": "registry.example.com:8443",
            "harbor_project": "agent",
            "image_name": "payment-gateway",
            "image_tag": "git-a1b2c3d",
        }

        jenkinsfile = _render_jenkinsfile(params)

        self.assertIn("booleanParam(name: 'APPLY_CHANGES'", jenkinsfile)
        self.assertIn("kubectl apply --dry-run=server", jenkinsfile)
        self.assertIn("expression { return params.APPLY_CHANGES }", jenkinsfile)
        self.assertIn("input message:", jenkinsfile)
        self.assertNotIn("!params.APPLY_CHANGES", jenkinsfile)

    def test_executor_llm_result_carries_param_bindings_and_compliance(self) -> None:
        response = {
            "path": "values.yaml",
            "content": "prometheus:\n  prometheusSpec:\n    retention: 7d\n",
            "notes": ["审核 values.yaml"],
            "param_bindings": [
                {
                    "param": "retention_days",
                    "value": "7d",
                    "files": ["values.yaml"],
                    "reason": "设置 Prometheus 保留时间",
                }
            ],
            "compliance": [
                {
                    "requirement": "保留 7 天",
                    "satisfied_by": ["values.yaml"],
                    "evidence": "retention: 7d",
                    "status": "satisfied",
                }
            ],
        }
        checker_response = {
            "verdict": "passed",
            "issues": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("core.executor._artifact_cache_dir", return_value=Path(tmpdir)):
                with patch("llm.chat", side_effect=[
                    json.dumps(response, ensure_ascii=False),
                    json.dumps(checker_response, ensure_ascii=False),
                ]) as chat_mock:
                    result = _llm_code_generation_artifacts(
                        {"script_goal": "生成 Prometheus values.yaml", "retention_days": 7},
                        {
                            "user_request": "生成 Prometheus values.yaml",
                            "steps": ["生成 values.yaml"],
                            "planner_param_instructions": [
                                {
                                    "param": "k8s_image_pull_secret",
                                    "instruction": "我已经配置免密登录了",
                                    "source": "planner_param_gate",
                                }
                            ],
                        },
                        {
                            "generation_strategy": "single_file",
                            "artifacts": [
                                {
                                    "path": "values.yaml",
                                    "type": "yaml",
                                    "purpose": "Prometheus values",
                                    "depends_on": [],
                                    "acceptance_refs": [],
                                }
                            ],
                        },
                    )

        self.assertEqual(result["generated_files"]["values.yaml"], response["content"].rstrip())
        self.assertEqual(result["param_bindings"][0]["param"], "retention_days")
        self.assertEqual(result["compliance"][0]["status"], "satisfied")
        prompt = chat_mock.call_args_list[0].args[0]
        self.assertIn("全局生成输入(JSON)", prompt)
        self.assertIn("planner_param_instructions", prompt)
        self.assertIn("我已经配置免密登录了", prompt)
        self.assertIn("param_bindings", prompt)
        self.assertIn("compliance", prompt)


    def test_local_precheck_blocks_known_param_fallbacks(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat") as chat_mock:
                report = judge(
                    {
                        "route": "k8s_lifecycle_ops",
                        "domain_id": "k8s/lifecycle_ops",
                        "params": {
                            "namespace": "hanshuaishuai",
                            "k8s_workload_name": "hanshuaishuai-dp",
                            "service_type": "NodePort",
                        },
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "k8s/service.yaml": "kind: Service\nspec:\n  type: ${SERVICE_TYPE:-NodePort}\n",
                                "scripts/k8s-lifecycle.sh": "#!/usr/bin/env bash\nNAMESPACE=${NAMESPACE:-hanshuaishuai}\nkubectl -n $NAMESPACE get svc\n",
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "failed")
        issue_types = {issue["type"] for issue in report["issues"]}
        self.assertIn("known_param_not_materialized", issue_types)
        chat_mock.assert_not_called()

    def test_local_precheck_accepts_shell_assignments_for_known_params(self) -> None:
        with patch.dict("os.environ", {"AIOPS_JUDGE_MODE": "required"}, clear=False):
            with patch("llm.chat", return_value='{"verdict":"passed","issues":[]}') as chat_mock:
                report = judge(
                    {
                        "route": "k8s_lifecycle_ops",
                        "domain_id": "k8s/lifecycle_ops",
                        "params": {
                            "node_ip": "192.168.10.103",
                            "node_port": 9993,
                        },
                        "missing_params": [],
                    },
                    {
                        "artifact": {
                            "kind": "code_generation_preview",
                            "generated_files": {
                                "scripts/k8s-lifecycle.sh": "\n".join([
                                    'NODE_IP="192.168.10.103"  # value from param node_ip',
                                    'NODE_PORT=$(kubectl get svc app -o jsonpath="{.spec.ports[0].nodePort}")',
                                    'curl "http://${NODE_IP}:${NODE_PORT}/metric"',
                                ]),
                            },
                        },
                    },
                )

        self.assertEqual(report["status"], "passed")
        chat_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
