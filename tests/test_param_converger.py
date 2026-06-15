from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.domain_param_loader import converge_domain_params
from core.io_utils import read_yaml, write_yaml
from core.param_converger import converge_params


class ParamConvergerTest(unittest.TestCase):
    def test_converger_only_writes_persistable_params_when_provided(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / "environment_list.yaml"
            user_path = Path(tmpdir) / "user_list.yaml"
            write_yaml(env_path, {
                "profiles": {
                    "user": {
                        "path": str(user_path),
                    },
                },
            })

            converge_params(
                route_decision={
                    "route": "generic",
                    "environment_index": str(env_path),
                },
                answered_params={
                    "runtime_only": "value-a",
                    "stable_param": "value-b",
                },
                persistable_params=["stable_param"],
            )

            data = read_yaml(user_path, default={})

        self.assertNotIn("runtime_only", data["params"])
        self.assertEqual(data["params"]["stable_param"]["value"], "value-b")

    def test_domain_converger_skips_project_params_without_project_id(self) -> None:
        registry = {
            "k8s.namespace": {
                "id": "k8s.namespace",
                "short_name": "namespace",
                "writable": True,
                "write_back_target": "project",
                "sensitive": False,
            },
            "k8s.workload_name": {
                "id": "k8s.workload_name",
                "short_name": "k8s_workload_name",
                "writable": True,
                "write_back_target": "project",
                "sensitive": False,
            },
        }
        writes: list[tuple[str, dict[str, object]]] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("core.domain_param_loader.PARAM_VALUES_DIR", Path(tmpdir)):
                with patch("core.domain_param_loader.write_yaml", side_effect=lambda path, data: writes.append((str(path), data))):
                    with patch("core.domain_param_loader.write_json"):
                        report = converge_domain_params(
                            {"route": "k8s_lifecycle_ops"},
                            {
                                "namespace": "default",
                                "k8s_workload_name": "hanshuaishuai-dp",
                            },
                            registry,
                            project_id="",
                            persistable_params=["namespace", "k8s_workload_name"],
                        )

        self.assertEqual(report["project_id"], "")
        self.assertEqual(report["written_params"], [])
        self.assertEqual(writes, [])
        self.assertEqual(
            [item["reason"] for item in report["skipped_params"]],
            ["project_id required", "project_id required"],
        )

    def test_domain_converger_writes_project_params_with_explicit_project_id(self) -> None:
        registry = {
            "k8s.namespace": {
                "id": "k8s.namespace",
                "short_name": "namespace",
                "writable": True,
                "write_back_target": "project",
                "sensitive": False,
            },
            "k8s.workload_name": {
                "id": "k8s.workload_name",
                "short_name": "k8s_workload_name",
                "writable": True,
                "write_back_target": "project",
                "sensitive": False,
            },
        }
        writes: list[tuple[str, dict[str, object]]] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("core.domain_param_loader.PARAM_VALUES_DIR", Path(tmpdir)):
                with patch("core.domain_param_loader.read_yaml", return_value={}):
                    with patch("core.domain_param_loader.write_yaml", side_effect=lambda path, data: writes.append((str(path), data))):
                        with patch("core.domain_param_loader.write_json"):
                            report = converge_domain_params(
                                {"route": "k8s_lifecycle_ops"},
                                {
                                    "namespace": "default",
                                    "k8s_workload_name": "hanshuaishuai-dp",
                                },
                                registry,
                                project_id="hanshuaishuai",
                                persistable_params=["namespace", "k8s_workload_name"],
                            )

        self.assertEqual(report["project_id"], "hanshuaishuai")
        self.assertEqual(report["written_params"], ["k8s_workload_name", "namespace"])
        self.assertEqual(writes[0][1], {
            "project_id": "hanshuaishuai",
            "params": {
                "k8s.namespace": "default",
                "k8s.workload_name": "hanshuaishuai-dp",
            },
        })


if __name__ == "__main__":
    unittest.main()
