from __future__ import annotations

from pathlib import Path
from typing import Any
import re

from core.io_utils import read_yaml


DOMAIN_SKILL_PATHS = {
    "cicd/pipeline": Path("config/domain_skills/cicd/pipeline.yaml"),
}


def _fallback_cicd_pipeline_domain() -> dict[str, Any]:
    return {
        "id": "cicd/pipeline",
        "route": "cicd",
        "aliases": ["ci", "cd", "cicd", "jenkins", "gitlab", "pipeline", "流水线", "自动发布", "自动部署"],
        "default_policy": {
            "execution_strategy": "script_generate_recipe_first",
            "execution_safety": "dry_run_artifacts_only",
            "credential_policy": "never_inline_secrets",
            "deployment_policy": "require_explicit_apply",
            "image_tag_policy": "prefer_user_version_or_git_sha",
            "rollback_policy": "include_when_deploying_to_k8s",
            "observability_policy": "include_basic_metrics_and_rollout_checks",
        },
        "enterprise_flow": {
            "stages": [
                "prepare_context",
                "checkout_source",
                "validate_inputs",
                "restore_dependencies",
                "run_unit_tests",
                "build_application",
                "code_quality_scan",
                "quality_gate",
                "package_artifact",
                "publish_artifact_to_nexus",
                "validate_image_tag",
                "build_image",
                "image_scan",
                "push_image_to_harbor",
                "render_deploy_manifests",
                "deploy_dry_run",
                "show_deploy_diff",
                "manual_apply_gate",
                "apply_deployment",
                "pull_image_from_registry",
                "verify_rollout",
                "health_check",
                "observability_check",
                "rollback_on_failure",
                "release_audit",
                "notify_result",
            ],
            "required_for_k8s_release": [
                "prepare_context",
                "checkout_source",
                "validate_inputs",
                "run_unit_tests",
                "build_application",
                "validate_image_tag",
                "build_image",
                "push_image_to_harbor",
                "render_deploy_manifests",
                "deploy_dry_run",
                "show_deploy_diff",
                "manual_apply_gate",
                "apply_deployment",
                "verify_rollout",
                "health_check",
                "observability_check",
                "rollback_on_failure",
                "release_audit",
            ],
            "optional_enterprise_gates": [
                "code_quality_scan",
                "quality_gate",
                "package_artifact",
                "publish_artifact_to_nexus",
                "image_scan",
                "notify_result",
            ],
        },
        "artifact_contract": {
            "k8s_release_recommended_files": [
                "Jenkinsfile",
                "Dockerfile",
                "k8s/deployment.yaml",
                "k8s/service.yaml",
                "scripts/validate-image-tag.sh",
                "scripts/deploy-dry-run.sh",
                "scripts/deploy-apply.sh",
                "scripts/verify-rollout.sh",
                "scripts/rollback.sh",
                "README.md",
            ],
            "responsibilities": {
                "Jenkinsfile": [
                    "orchestrate checkout, tests, build, image push, dry-run, approval, apply, verify, rollback",
                    "keep deploy actions gated by explicit apply controls",
                ],
                "Dockerfile": ["define repeatable runtime image build"],
                "k8s/deployment.yaml": [
                    "define deployment, probes, resources, rolling update strategy, image, metrics annotations",
                ],
                "k8s/service.yaml": ["define stable service exposure"],
                "scripts/validate-image-tag.sh": ["enforce image tag policy before image build or push"],
                "scripts/deploy-dry-run.sh": ["run non-mutating manifest validation and diff"],
                "scripts/deploy-apply.sh": ["apply manifests only after explicit approval"],
                "scripts/verify-rollout.sh": ["verify rollout, pods, service, health, and metrics"],
                "scripts/rollback.sh": ["rollback and verify recovered rollout status"],
                "README.md": ["explain artifacts, manual confirmations, dry-run/apply difference, rollback"],
            },
        },
        "acceptance_rules": {
            "dry_run_boundary": {
                "severity": "high",
                "rule": "Dry-run artifacts must not perform unconditional mutating deploy commands.",
                "required_evidence": [
                    "dry-run commands use kubectl apply --dry-run=server, kubectl diff, helm template, helm lint, or equivalent",
                    "Jenkins real apply stages require both APPLY_CHANGES=true and Jenkins input approval; non-Jenkins apply-only scripts must be explicitly manual and absent from dry-run paths",
                    "README and executable files describe the same dry-run/apply boundary",
                ],
            },
            "image_tag_validation": {
                "severity": "high",
                "rule": "Image tags must be validated before build or push.",
                "required_evidence": [
                    "validate-image-tag script or Jenkins stage",
                    "Jenkinsfile calls validation before docker build and docker push",
                ],
            },
            "rollback": {
                "severity": "high",
                "rule": "Kubernetes releases must include rollback commands and post-rollback verification.",
                "required_evidence": [
                    "rollback script or Jenkins failure path",
                    "rollout status check after rollback",
                ],
            },
            "observability": {
                "severity": "medium",
                "rule": "Kubernetes artifacts should include probes, resources, metrics path, and rollout verification.",
                "required_evidence": [
                    "readiness/liveness probes",
                    "resource requests and limits",
                    "Prometheus scrape annotations or documented metrics path",
                    "rollout verification command",
                ],
            },
        },
        "param_contract": {
            "canonical_names": {
                "git_credentials_id": "gitlab_credentials_id",
                "registry_url": "harbor_url",
                "registry_project": "harbor_project",
                "registry_credentials_id": "harbor_credentials_id",
                "ci_tool": "ci_platform",
            },
            "persistable_allowlist": [
                "git_url",
                "git_project_path",
                "branch",
                "build_method",
                "jdk_version",
                "maven_version",
                "pom_path",
                "dockerfile",
                "harbor_url",
                "harbor_registry",
                "harbor_project",
                "image_tag",
                "image_name",
                "namespace",
                "deployment_name",
                "service_type",
                "container_port",
                "replicas",
                "health_check_path",
                "metrics_path",
                "gitlab_credentials_id",
                "harbor_credentials_id",
                "sonarqube_url",
                "sonarqube_project_key",
                "nexus_url",
                "nexus_repository",
                "nexus_credentials_id",
            ],
        },
        "operations": {
            "pipeline_generate": {"label": "Generate CI/CD pipeline artifacts."},
            "pipeline_fix": {"label": "Diagnose or repair pipeline errors."},
            "credentials_setup": {"label": "Configure credential usage."},
            "webhook_config": {"label": "Configure source control webhooks."},
        },
        "capability_map": {
            "gitlab": {
                "capabilities": {
                    "project_config": {"params": ["project_name", "git_url", "git_project_path"]},
                    "branch_management": {"params": ["branch"]},
                    "git_credentials": {"params": ["gitlab_credentials_id"]},
                }
            },
            "jenkins": {
                "capabilities": {
                    "jenkinsfile_generation": {"params": ["jenkins_agent", "gitlab_credentials_id"], "artifacts": ["Jenkinsfile"]},
                    "pipeline_parameters": {"params": ["pipeline_params", "apply_changes"]},
                    "manual_approval": {"params": ["apply_changes", "approval_message"]},
                    "credentials_management": {"params": ["gitlab_credentials_id", "harbor_credentials_id"]},
                    "build_environment_check": {"params": ["jdk_version", "maven_version"]},
                }
            },
            "build_tools": {
                "capabilities": {
                    "maven_build": {"params": ["build_method", "pom_path", "maven_goal", "jdk_version", "maven_version"]},
                    "gradle_build": {"params": ["build_method", "gradle_task", "jdk_version"]},
                    "npm_yarn_build": {"params": ["build_method", "node_version", "package_manager", "build_script"]},
                    "python_package": {"params": ["build_method", "python_version", "package_command"]},
                    "go_build": {"params": ["build_method", "go_version", "go_build_command"]},
                    "dockerfile_generation": {"params": ["base_image", "dockerfile", "container_port"], "artifacts": ["Dockerfile"]},
                }
            },
            "quality": {
                "capabilities": {
                    "unit_test": {"params": ["test_command"]},
                    "sonarqube_scan": {"params": ["sonarqube_url", "sonarqube_project_key"]},
                    "quality_gate": {"params": ["quality_gate_policy"]},
                    "security_scan": {"params": ["security_scan_tool"]},
                }
            },
            "artifact_management": {
                "capabilities": {
                    "harbor_push": {"params": ["harbor_url", "harbor_registry", "harbor_project", "image_name", "image_tag", "harbor_credentials_id"]},
                    "image_tag_policy": {"params": ["image_tag"], "artifacts": ["scripts/validate-image-tag.sh"]},
                    "nexus_upload": {"params": ["nexus_url", "nexus_repository", "nexus_credentials_id"]},
                    "image_vulnerability_scan": {"params": ["image_scan_tool"]},
                }
            },
            "deploy": {
                "capabilities": {
                    "kubernetes_deploy": {"params": ["namespace", "deployment_name", "service_type", "container_port", "replicas"], "artifacts": ["k8s/deployment.yaml", "k8s/service.yaml"]},
                    "k8s_dry_run": {"params": ["namespace"], "artifacts": ["scripts/deploy-dry-run.sh"]},
                    "manual_apply_gate": {"params": ["apply_changes"]},
                    "rollout_status": {"params": ["namespace", "deployment_name"], "artifacts": ["scripts/verify-rollout.sh"]},
                    "rollback": {"params": ["namespace", "deployment_name"], "artifacts": ["scripts/rollback.sh"]},
                    "observability_probe": {"params": ["health_check_path", "metrics_path"]},
                }
            },
        },
        "artifact_recipes": {
            "jenkins_maven_harbor": {
                "capabilities": [
                    "gitlab.project_config",
                    "jenkins.jenkinsfile_generation",
                    "build_tools.maven_build",
                    "build_tools.dockerfile_generation",
                    "quality.unit_test",
                    "artifact_management.image_tag_policy",
                    "artifact_management.harbor_push",
                ],
                "flow": [
                    "prepare_context",
                    "checkout_source",
                    "validate_inputs",
                    "run_unit_tests",
                    "build_application",
                    "validate_image_tag",
                    "build_image",
                    "push_image_to_harbor",
                    "release_audit",
                ],
                "files": [
                    "Jenkinsfile",
                    "Dockerfile",
                    "scripts/validate-image-tag.sh",
                    "README.md",
                ],
            },
            "jenkins_maven_harbor_k8s": {
                "capabilities": [
                    "gitlab.project_config",
                    "jenkins.jenkinsfile_generation",
                    "jenkins.pipeline_parameters",
                    "jenkins.manual_approval",
                    "build_tools.maven_build",
                    "build_tools.dockerfile_generation",
                    "quality.unit_test",
                    "artifact_management.image_tag_policy",
                    "artifact_management.harbor_push",
                    "deploy.kubernetes_deploy",
                    "deploy.k8s_dry_run",
                    "deploy.manual_apply_gate",
                    "deploy.rollout_status",
                    "deploy.rollback",
                    "deploy.observability_probe",
                ],
                "flow": [
                    "prepare_context",
                    "checkout_source",
                    "validate_inputs",
                    "run_unit_tests",
                    "build_application",
                    "validate_image_tag",
                    "build_image",
                    "push_image_to_harbor",
                    "render_deploy_manifests",
                    "deploy_dry_run",
                    "show_deploy_diff",
                    "manual_apply_gate",
                    "apply_deployment",
                    "pull_image_from_registry",
                    "verify_rollout",
                    "health_check",
                    "observability_check",
                    "rollback_on_failure",
                    "release_audit",
                ],
                "files": [
                    "Jenkinsfile",
                    "Dockerfile",
                    "k8s/deployment.yaml",
                    "k8s/service.yaml",
                    "scripts/validate-image-tag.sh",
                    "scripts/deploy-dry-run.sh",
                    "scripts/deploy-apply.sh",
                    "scripts/verify-rollout.sh",
                    "scripts/rollback.sh",
                    "README.md",
                ],
            },
            "jenkins_maven_sonarqube_nexus_harbor_k8s": {
                "capabilities": [
                    "gitlab.project_config",
                    "jenkins.jenkinsfile_generation",
                    "jenkins.pipeline_parameters",
                    "jenkins.manual_approval",
                    "build_tools.maven_build",
                    "build_tools.dockerfile_generation",
                    "quality.unit_test",
                    "quality.sonarqube_scan",
                    "quality.quality_gate",
                    "artifact_management.nexus_upload",
                    "artifact_management.image_tag_policy",
                    "artifact_management.harbor_push",
                    "artifact_management.image_vulnerability_scan",
                    "deploy.kubernetes_deploy",
                    "deploy.k8s_dry_run",
                    "deploy.manual_apply_gate",
                    "deploy.rollout_status",
                    "deploy.rollback",
                    "deploy.observability_probe",
                ],
                "flow": [
                    "prepare_context",
                    "checkout_source",
                    "validate_inputs",
                    "restore_dependencies",
                    "run_unit_tests",
                    "build_application",
                    "code_quality_scan",
                    "quality_gate",
                    "package_artifact",
                    "publish_artifact_to_nexus",
                    "validate_image_tag",
                    "build_image",
                    "image_scan",
                    "push_image_to_harbor",
                    "render_deploy_manifests",
                    "deploy_dry_run",
                    "show_deploy_diff",
                    "manual_apply_gate",
                    "apply_deployment",
                    "pull_image_from_registry",
                    "verify_rollout",
                    "health_check",
                    "observability_check",
                    "rollback_on_failure",
                    "release_audit",
                    "notify_result",
                ],
                "files": [
                    "Jenkinsfile",
                    "Dockerfile",
                    "k8s/deployment.yaml",
                    "k8s/service.yaml",
                    "scripts/validate-image-tag.sh",
                    "scripts/deploy-dry-run.sh",
                    "scripts/deploy-apply.sh",
                    "scripts/verify-rollout.sh",
                    "scripts/rollback.sh",
                    "README.md",
                ],
            },
        },
    }


def _domain_shape_is_valid(data: dict[str, Any]) -> bool:
    return (
        isinstance(data.get("aliases"), list)
        and isinstance(data.get("artifact_recipes"), dict)
        and isinstance(data.get("capability_map"), dict)
    )


def _normalize_text(value: str) -> str:
    return value.strip().lower()


def _route_domain_paths(route: str | None) -> dict[str, Path]:
    paths = dict(DOMAIN_SKILL_PATHS)
    if route:
        domain_dir = Path("config/domain_skills") / route
        if domain_dir.exists():
            for path in domain_dir.glob("*.yaml"):
                paths[f"{route}/{path.stem}"] = path
    return paths


def _matches_alias(user_request: str, aliases: list[Any]) -> list[str]:
    lowered = _normalize_text(user_request)
    matches: list[str] = []
    for alias in aliases:
        text = str(alias).strip()
        if text and _normalize_text(text) in lowered:
            matches.append(text)
    return matches


def _iter_match_terms(data: dict[str, Any]) -> list[tuple[str, str]]:
    terms: list[tuple[str, str]] = []
    for alias in data.get("aliases", []):
        if str(alias).strip():
            terms.append(("alias", str(alias).strip()))
    if str(data.get("description", "")).strip():
        terms.append(("description", str(data["description"]).strip()))

    operations = data.get("operations", {})
    if isinstance(operations, dict):
        for name, spec in operations.items():
            terms.append(("operation", str(name)))
            if isinstance(spec, dict) and str(spec.get("label", "")).strip():
                terms.append(("operation_label", str(spec["label"]).strip()))

    capability_map = data.get("capability_map", {})
    if isinstance(capability_map, dict):
        for group_name, group in capability_map.items():
            terms.append(("capability_group", str(group_name)))
            if isinstance(group, dict) and str(group.get("label", "")).strip():
                terms.append(("capability_group_label", str(group["label"]).strip()))
            capabilities = group.get("capabilities", {}) if isinstance(group, dict) else {}
            if isinstance(capabilities, dict):
                for cap_name, cap in capabilities.items():
                    terms.append(("capability", f"{group_name}.{cap_name}"))
                    terms.append(("capability", str(cap_name)))
                    if isinstance(cap, dict) and str(cap.get("label", "")).strip():
                        terms.append(("capability_label", str(cap["label"]).strip()))

    recipes = data.get("artifact_recipes", {})
    if isinstance(recipes, dict):
        for recipe_name, recipe in recipes.items():
            terms.append(("recipe", str(recipe_name)))
            files = recipe.get("files", []) if isinstance(recipe, dict) else []
            if isinstance(files, list):
                for file_name in files:
                    terms.append(("artifact_file", str(file_name)))
    return terms


def _term_matches_request(term: str, request: str) -> bool:
    normalized_term = _normalize_text(term)
    normalized_request = _normalize_text(request)
    if not normalized_term:
        return False
    if re.fullmatch(r"[a-z0-9_.\-/ ]+", normalized_term):
        request_tokens = set(re_split_terms(re.sub(r"[^a-z0-9_.\-/]+", " ", normalized_request)))
        term_tokens = re_split_terms(normalized_term)
        return bool(term_tokens) and all(token in request_tokens for token in term_tokens)
    if normalized_term in normalized_request:
        return True
    for token in re_split_terms(normalized_term):
        if len(token) >= 3 and token in normalized_request:
            return True
    return False


def re_split_terms(value: str) -> list[str]:
    raw_terms = value.replace("_", " ").replace("-", " ").replace("/", " ").replace(".", " ")
    return [term for term in raw_terms.split() if term]


def _score_domain(user_request: str, data: dict[str, Any]) -> tuple[int, list[str]]:
    weights = {
        "alias": 10,
        "operation": 5,
        "operation_label": 5,
        "capability": 4,
        "capability_label": 4,
        "capability_group": 3,
        "capability_group_label": 3,
        "description": 2,
        "recipe": 3,
        "artifact_file": 2,
    }
    score = 0
    evidence: list[str] = []
    for kind, term in _iter_match_terms(data):
        if _term_matches_request(term, user_request):
            score += weights.get(kind, 1)
            evidence.append(f"{kind}:{term}")
    return score, evidence


def _load_domain_file(domain_id: str, path: Path) -> dict[str, Any]:
    data = read_yaml(path, default={})
    if domain_id == "cicd/pipeline" and (not isinstance(data, dict) or not _domain_shape_is_valid(data)):
        data = _fallback_cicd_pipeline_domain()
    return data if isinstance(data, dict) else {}


def _select_domain(
    user_request: str,
    route: str | None,
    explicit_domain: str | None,
    legacy_route: str | None = None,
) -> tuple[str | None, Path | None, int, list[str], list[dict[str, Any]]]:
    effective_route = legacy_route or route
    paths = _route_domain_paths(effective_route)
    if explicit_domain:
        return explicit_domain, paths.get(explicit_domain), 0, [], []

    accepted_routes = {item for item in [route, legacy_route] if item}
    candidates: list[dict[str, Any]] = []
    for domain_id, path in paths.items():
        data = _load_domain_file(domain_id, path)
        if not data:
            continue
        if accepted_routes and data.get("route") not in {*accepted_routes, None, ""}:
            continue
        score, evidence = _score_domain(user_request, data)
        candidates.append({
            "domain_id": domain_id,
            "path": path,
            "score": score,
            "evidence": evidence,
        })

    candidates.sort(key=lambda item: (-int(item["score"]), str(item["domain_id"])))
    if candidates and candidates[0]["score"] > 0:
        selected = candidates[0]
        return (
            str(selected["domain_id"]),
            selected["path"],
            int(selected["score"]),
            list(selected["evidence"]),
            [
                {
                    "domain_id": str(item["domain_id"]),
                    "score": int(item["score"]),
                    "evidence": list(item["evidence"])[:8],
                }
                for item in candidates
            ],
        )

    if effective_route == "cicd":
        return "cicd/pipeline", paths.get("cicd/pipeline"), 0, [], [
            {
                "domain_id": str(item["domain_id"]),
                "score": int(item["score"]),
                "evidence": list(item["evidence"])[:8],
            }
            for item in candidates
        ]
    return None, None, 0, [], []


def load_domain_context(
    user_request: str,
    route_decision: dict[str, Any],
    explicit_domain: str | None = None,
) -> dict[str, Any]:
    """Load the best matching domain skill for the current route.

    The first implementation is intentionally conservative: CI/CD gets a
    dedicated skill map, and all other routes continue without domain guidance.
    """
    route = route_decision.get("route")
    legacy_route = route_decision.get("legacy_route")
    domain_id, path, score, evidence, candidates = _select_domain(user_request, route, explicit_domain, legacy_route)
    if not domain_id:
        return {
            "matched": False,
            "domain_id": "",
            "matched_aliases": [],
            "reason": "no domain configured for route",
        }

    if not path:
        return {
            "matched": False,
            "domain_id": domain_id,
            "matched_aliases": [],
            "reason": "domain path not configured",
        }

    data = _load_domain_file(domain_id, path)
    if not isinstance(data, dict) or not data:
        return {
            "matched": False,
            "domain_id": domain_id,
            "matched_aliases": [],
            "reason": f"domain file not found or empty: {path}",
        }

    matched_aliases = _matches_alias(user_request, data.get("aliases", []))
    # Route-level CI/CD matching is enough to load this domain even if the
    # request uses Chinese deployment wording that is not in aliases yet.
    matched = bool(matched_aliases or data.get("route") in {route, legacy_route})
    data.update({
        "matched": matched,
        "domain_id": str(data.get("id") or domain_id),
        "matched_aliases": matched_aliases,
        "match_score": score,
        "match_evidence": evidence,
        "candidate_domains": candidates,
        "source_path": str(path),
        "reason": "route matched domain" if matched else "domain loaded without alias match",
    })
    return data
