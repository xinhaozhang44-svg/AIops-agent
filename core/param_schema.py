from __future__ import annotations

from typing import Any


PARAM_ALIASES = {
    "git_credentials_id": "gitlab_credentials_id",
    "registry_url": "harbor_url",
    "registry_project": "harbor_project",
    "registry_credentials_id": "harbor_credentials_id",
    "ci_tool": "ci_platform",
}


PERSISTABLE_PARAMS_BY_ROUTE = {
    "cicd": {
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
        "image_name",
        "namespace",
        "service_type",
        "container_port",
        "replicas",
        "health_check_path",
        "gitlab_credentials_id",
        "harbor_credentials_id",
        "cluster_name",
        "prometheus_namespace",
        "scrape_interval",
        "metrics_retention_time",
        "network_plugin",
    }
}


def canonical_param_name(name: Any) -> str:
    text = str(name).strip()
    return PARAM_ALIASES.get(text, text)


def normalize_params(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in (params or {}).items():
        name = canonical_param_name(key)
        if value is not None and value != "":
            normalized[name] = value
    return normalized


def normalize_param_names(names: list[Any] | tuple[Any, ...] | set[Any] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for name in names or []:
        canonical = canonical_param_name(name)
        if canonical and canonical not in seen:
            result.append(canonical)
            seen.add(canonical)
    return result


def normalize_required_param_details(details: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in details or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        entry = dict(item)
        entry["name"] = canonical_param_name(entry["name"])
        if entry["name"] in seen:
            continue
        normalized.append(entry)
        seen.add(entry["name"])
    return normalized


def persistable_param_allowlist(route: str | None) -> set[str]:
    return set(PERSISTABLE_PARAMS_BY_ROUTE.get(str(route or ""), set()))
