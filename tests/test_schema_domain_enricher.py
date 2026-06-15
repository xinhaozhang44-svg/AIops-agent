from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agents.schema_domain_enricher.agent import SchemaDomainEnrichmentError, apply_enrichment_patch
from core.io_utils import read_yaml, write_yaml


class SchemaDomainEnricherTest(unittest.TestCase):
    def _write_base_files(self, root: Path) -> tuple[Path, Path]:
        registry_dir = root / "registry"
        domain_dir = root / "domains"
        registry_dir.mkdir(parents=True)
        domain_dir.mkdir(parents=True)
        write_yaml(registry_dir / "k8s.yaml", {
            "k8s.namespace": {
                "short_name": "namespace",
                "description": "Kubernetes 部署 namespace。",
                "question": "应用部署到哪个 namespace？",
                "example": "default",
                "type": "string",
                "project_level": True,
                "writable": True,
                "write_back_target": "project",
                "sensitive": False,
                "aliases": ["k8s_namespace"],
            }
        })
        write_yaml(domain_dir / "k8s_lifecycle_ops.yaml", {
            "id": "k8s/lifecycle_ops",
            "route": "k8s_lifecycle_ops",
            "title": "Kubernetes 应用部署",
            "params": {
                "required": ["k8s.namespace"],
                "optional": [],
            },
            "llm_domain": {
                "flow": ["validate_namespace"],
                "artifacts": [],
                "generation_rules": [],
                "acceptance_rules": {},
            },
        })
        return registry_dir, domain_dir

    def test_writes_registry_schema_and_appends_domain(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            registry_dir, domain_dir = self._write_base_files(Path(temp))
            patch = {
                "registry_patches": [
                    {
                        "param_id": "k8s.cpu_limit",
                        "schema": {
                            "short_name": "cpu_limit",
                            "description": "容器 CPU limit。",
                            "question": "容器 CPU limit 是多少？",
                            "example": "500m",
                            "type": "string",
                            "project_level": True,
                            "writable": True,
                            "write_back_target": "project",
                            "sensitive": False,
                            "aliases": ["container_cpu_limit"],
                        },
                    }
                ],
                "domain_patch": {
                    "params": {"optional_append": ["k8s.cpu_limit"]},
                    "llm_domain": {
                        "flow_append": ["apply_resource_limits"],
                        "artifacts_append": [
                            {"path": "k8s/deployment.yaml", "purpose": "Deployment manifest"}
                        ],
                        "generation_rules_append": ["Deployment 必须设置 resources.limits.cpu。"],
                        "acceptance_rules_append": {
                            "cpu_limit": {"severity": "medium", "rule": "检查 CPU limit。"}
                        },
                    },
                    "destructive_changes": [],
                },
            }

            report = apply_enrichment_patch(
                patch,
                domain_id="k8s/lifecycle_ops",
                registry_dir=registry_dir,
                domain_dir=domain_dir,
            )

            self.assertEqual(report["status"], "applied")
            registry = read_yaml(registry_dir / "k8s.yaml", default={})
            self.assertIn("k8s.cpu_limit", registry)
            domain = read_yaml(domain_dir / "k8s_lifecycle_ops.yaml", default={})
            self.assertIn("k8s.cpu_limit", domain["params"]["optional"])
            self.assertIn("apply_resource_limits", domain["llm_domain"]["flow"])
            self.assertEqual(domain["llm_domain"]["artifacts"][0]["path"], "k8s/deployment.yaml")

    def test_domain_destructive_change_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            registry_dir, domain_dir = self._write_base_files(Path(temp))
            patch = {
                "registry_patches": [
                    {
                        "param_id": "k8s.memory_limit",
                        "schema": {
                            "short_name": "memory_limit",
                            "description": "容器 memory limit。",
                            "question": "容器 memory limit 是多少？",
                            "example": "512Mi",
                            "type": "string",
                            "project_level": True,
                            "writable": True,
                            "write_back_target": "project",
                            "sensitive": False,
                            "aliases": [],
                        },
                    }
                ],
                "domain_patch": {
                    "params": {"optional_append": ["k8s.memory_limit"]},
                    "destructive_changes": ["remove old rollout step"],
                },
            }

            report = apply_enrichment_patch(
                patch,
                domain_id="k8s/lifecycle_ops",
                registry_dir=registry_dir,
                domain_dir=domain_dir,
            )

            self.assertEqual(report["status"], "requires_confirmation")
            domain = read_yaml(domain_dir / "k8s_lifecycle_ops.yaml", default={})
            self.assertNotIn("k8s.memory_limit", domain["params"]["optional"])
            registry = read_yaml(registry_dir / "k8s.yaml", default={})
            self.assertNotIn("k8s.memory_limit", registry)

    def test_candidate_pool_mapping_writes_param_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry_dir, domain_dir = self._write_base_files(root)
            param_values_dir = root / "param_values"
            target_path = param_values_dir / "routes" / "k8s_lifecycle_ops" / "projects" / "xzs.yaml"
            patch = {
                "registry_patches": [
                    {
                        "param_id": "k8s.cpu_limit",
                        "schema": {
                            "short_name": "cpu_limit",
                            "description": "容器 CPU limit。",
                            "question": "容器 CPU limit 是多少？",
                            "example": "500m",
                            "type": "string",
                            "project_level": True,
                            "writable": True,
                            "write_back_target": "route_project",
                            "sensitive": False,
                            "aliases": [],
                        },
                    }
                ],
                "domain_patch": {
                    "params": {"optional_append": ["k8s.cpu_limit"]},
                    "destructive_changes": [],
                },
                "param_value_mappings": [
                    {"candidate_name": "cpu_limit", "param_id": "k8s.cpu_limit"}
                ],
            }
            allowed_params = [
                {
                    "name": "cpu_limit",
                    "value": "500m",
                    "scope": "route_project",
                    "target_path": str(target_path),
                    "project_id": "xzs",
                    "route": "k8s_lifecycle_ops",
                }
            ]

            report = apply_enrichment_patch(
                patch,
                domain_id="k8s/lifecycle_ops",
                registry_dir=registry_dir,
                domain_dir=domain_dir,
                param_values_dir=param_values_dir,
                allowed_params=allowed_params,
            )

            self.assertEqual(report["status"], "applied")
            values = read_yaml(target_path, default={})
            self.assertEqual(values["project_id"], "xzs")
            self.assertEqual(values["params"]["k8s.cpu_limit"], "500m")
            self.assertEqual(report["param_value_writes"][0]["param_id"], "k8s.cpu_limit")

    def test_candidate_pool_target_mismatch_rejects_all_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry_dir, domain_dir = self._write_base_files(root)
            param_values_dir = root / "param_values"
            bad_target_path = param_values_dir / "projects" / "xzs.yaml"
            patch = {
                "registry_patches": [
                    {
                        "param_id": "k8s.memory_limit",
                        "schema": {
                            "short_name": "memory_limit",
                            "description": "容器 memory limit。",
                            "question": "容器 memory limit 是多少？",
                            "example": "512Mi",
                            "type": "string",
                            "project_level": True,
                            "writable": True,
                            "write_back_target": "route_project",
                            "sensitive": False,
                            "aliases": [],
                        },
                    }
                ],
                "domain_patch": {
                    "params": {"optional_append": ["k8s.memory_limit"]},
                    "destructive_changes": [],
                },
                "param_value_mappings": [
                    {"candidate_name": "memory_limit", "param_id": "k8s.memory_limit"}
                ],
            }
            allowed_params = [
                {
                    "name": "memory_limit",
                    "value": "512Mi",
                    "scope": "route_project",
                    "target_path": str(bad_target_path),
                    "project_id": "xzs",
                    "route": "k8s_lifecycle_ops",
                }
            ]

            with self.assertRaises(SchemaDomainEnrichmentError):
                apply_enrichment_patch(
                    patch,
                    domain_id="k8s/lifecycle_ops",
                    registry_dir=registry_dir,
                    domain_dir=domain_dir,
                    param_values_dir=param_values_dir,
                    allowed_params=allowed_params,
                )

            registry = read_yaml(registry_dir / "k8s.yaml", default={})
            self.assertNotIn("k8s.memory_limit", registry)
            domain = read_yaml(domain_dir / "k8s_lifecycle_ops.yaml", default={})
            self.assertNotIn("k8s.memory_limit", domain["params"]["optional"])
            self.assertFalse(bad_target_path.exists())

    def test_runtime_only_candidates_do_not_require_param_value_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry_dir, domain_dir = self._write_base_files(root)
            param_values_dir = root / "param_values"
            patch = {
                "registry_patches": [
                    {
                        "param_id": "k8s.cpu_request",
                        "schema": {
                            "short_name": "k8s_cpu_request",
                            "description": "容器 CPU request。",
                            "question": "容器 CPU request 是多少？",
                            "example": "512m",
                            "type": "string",
                            "project_level": True,
                            "writable": True,
                            "write_back_target": "route_project",
                            "sensitive": False,
                            "aliases": ["cpu_request"],
                        },
                    }
                ],
                "domain_patch": {
                    "params": {"optional_append": ["k8s.cpu_request"]},
                    "destructive_changes": [],
                },
                "param_value_mappings": [],
            }
            allowed_params = [
                {
                    "name": "k8s_cpu_request",
                    "value": "512m",
                    "scope": "runtime_only",
                    "target_path": "",
                    "project_id": "xzs",
                    "route": "k8s_lifecycle_ops",
                    "param_value_write_allowed": False,
                }
            ]

            report = apply_enrichment_patch(
                patch,
                domain_id="k8s/lifecycle_ops",
                registry_dir=registry_dir,
                domain_dir=domain_dir,
                param_values_dir=param_values_dir,
                allowed_params=allowed_params,
            )

            self.assertEqual(report["status"], "applied")
            self.assertEqual(report["param_value_writes"], [])
            registry = read_yaml(registry_dir / "k8s.yaml", default={})
            self.assertIn("k8s.cpu_request", registry)
            domain = read_yaml(domain_dir / "k8s_lifecycle_ops.yaml", default={})
            self.assertIn("k8s.cpu_request", domain["params"]["optional"])


if __name__ == "__main__":
    unittest.main()
