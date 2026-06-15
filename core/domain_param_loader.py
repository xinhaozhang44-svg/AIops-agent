from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.domain_registry import domain_param_ids, required_param_ids, short_name_to_param_id
from core.io_utils import read_yaml, write_json, write_yaml
from core.security import registry_sensitive_names, sanitize_for_log


PARAM_VALUES_DIR = Path("config/param_values")


def _is_missing(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _load_params_file(path: Path) -> dict[str, Any]:
    data = read_yaml(path, default={})
    if isinstance(data, dict) and isinstance(data.get("params"), dict):
        return dict(data["params"])
    return {}


def _load_env_values() -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    base = PARAM_VALUES_DIR / "env"
    for path in sorted(base.glob("*.yaml")) if base.exists() else []:
        for key, value in _load_params_file(path).items():
            if key not in values:
                values[str(key)] = value
                sources[str(key)] = str(path)
    return values, sources


def _load_route_env_values(route_id: str) -> tuple[dict[str, Any], dict[str, str]]:
    path = PARAM_VALUES_DIR / "routes" / route_id / "env.yaml"
    values = _load_params_file(path)
    return values, {str(key): str(path) for key in values}


def _project_candidates() -> list[tuple[str, Path, dict[str, Any]]]:
    base = PARAM_VALUES_DIR / "projects"
    candidates: list[tuple[str, Path, dict[str, Any]]] = []
    for path in sorted(base.glob("*.yaml")) if base.exists() else []:
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            continue
        project_id = str(data.get("project_id") or path.stem)
        candidates.append((project_id, path, data))
    return candidates


def infer_project_id(user_request: str, explicit_project: str | None = None) -> str:
    if explicit_project:
        return explicit_project
    lowered = user_request.lower()
    for project_id, _path, data in _project_candidates():
        aliases = [project_id, str(data.get("display_name", "")), *(data.get("aliases", []) or [])]
        for alias in aliases:
            alias_text = str(alias).strip().lower()
            if alias_text and alias_text in lowered:
                return project_id
    return ""


def _load_project_values(project_id: str) -> tuple[dict[str, Any], dict[str, str]]:
    if not project_id:
        return {}, {}
    path = PARAM_VALUES_DIR / "projects" / f"{project_id}.yaml"
    values = _load_params_file(path)
    return values, {str(key): str(path) for key in values}


def _load_route_project_values(route_id: str, project_id: str) -> tuple[dict[str, Any], dict[str, str]]:
    if not project_id:
        return {}, {}
    path = PARAM_VALUES_DIR / "routes" / route_id / "projects" / f"{project_id}.yaml"
    values = _load_params_file(path)
    return values, {str(key): str(path) for key in values}


def _extract_version(user_request: str) -> str:
    for pattern in (
        r"(?<![A-Za-z0-9_])(?:version|tag)(?![A-Za-z0-9_])\s*(?:=|:|：)?\s*([A-Za-z0-9._-]+)",
        r"版本\s*(?:=|:|：)?\s*([A-Za-z0-9._-]+)",
        r"\bv?(\d+\.\d+(?:\.\d+)?)\b",
    ):
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return match.group(1)
    return ""



def _extract_replicas(user_request: str) -> int | None:
    patterns = (
        r"(?P<value>\d+)\s*副本",
        r"replicas?\s*(?:=|:|：)?\s*(?P<value>\d+)",
    )
    for pattern in patterns:
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return int(match.group("value"))
    return None


def _extract_node_port(user_request: str) -> int | None:
    patterns = (
        r"node\s*port\s*(?:端口)?\s*(?:=|:|：)?\s*(?P<value>3\d{4})",
        r"NodePort\s*(?:端口)?\s*(?:=|:|：)?\s*(?P<value>3\d{4})",
    )
    for pattern in patterns:
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return int(match.group("value"))
    return None


def _extract_cpu_limit(user_request: str) -> str:
    patterns = (
        r"CPU\s*(?:limit|限制|上限)?\s*(?:=|:|：)?\s*(?P<value>\d+(?:\.\d+)?m?)",
        r"(?:限制|limit)\s*CPU\s*(?:=|:|：)?\s*(?P<value>\d+(?:\.\d+)?m?)",
    )
    for pattern in patterns:
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            value = match.group("value")
            return value if value.endswith("m") else value
    return ""


def _extract_memory_limit(user_request: str) -> str:
    patterns = (
        r"(?:memory|内存)\s*(?:limit|限制|上限)?\s*(?:=|:|：)?\s*(?P<value>\d+(?:\.\d+)?(?:Mi|Gi|M|G|m|g)?)",
        r"(?:限制|limit)\s*(?:memory|内存)\s*(?:=|:|：)?\s*(?P<value>\d+(?:\.\d+)?(?:Mi|Gi|M|G|m|g)?)",
    )
    for pattern in patterns:
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return match.group("value")
    return ""


def _extract_service_type(user_request: str) -> str:
    lowered = user_request.lower()
    if "nodeport" in lowered:
        return "NodePort"
    if "clusterip" in lowered:
        return "ClusterIP"
    if "loadbalancer" in lowered:
        return "LoadBalancer"
    return ""


def _explicit_param_values(user_request: str, registry: dict[str, dict[str, Any]]) -> dict[str, Any]:
    mapping = short_name_to_param_id(registry)
    values: dict[str, Any] = {}
    for match in re.finditer(r"(?P<key>[A-Za-z][A-Za-z0-9_.]*)\s*(?:=|:)\s*(?P<value>[^,，;；。\s]+)", user_request):
        key = match.group("key")
        param_id = mapping.get(key) or key
        if param_id in registry:
            values[param_id] = match.group("value").strip().strip("'\"")
    version = _extract_version(user_request)
    if version and "app.image_tag" in registry and "app.image_tag" not in values:
        values["app.image_tag"] = version
    service_type = _extract_service_type(user_request)
    if service_type and "app.service_type" in registry:
        values["app.service_type"] = service_type
    replicas = _extract_replicas(user_request)
    if replicas is not None and "app.replicas" in registry:
        values["app.replicas"] = replicas
    node_port = _extract_node_port(user_request)
    if node_port is not None and "app.node_port" in registry:
        values["app.node_port"] = node_port
    cpu_limit = _extract_cpu_limit(user_request)
    if cpu_limit and "k8s.cpu_limit" in registry:
        values["k8s.cpu_limit"] = cpu_limit
    memory_limit = _extract_memory_limit(user_request)
    if memory_limit and "k8s.memory_limit" in registry:
        values["k8s.memory_limit"] = memory_limit
    return values


def _merge_first_wins(layers: list[tuple[dict[str, Any], dict[str, str]]]) -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for layer_values, layer_sources in layers:
        for key, value in layer_values.items():
            if key not in values and not _is_missing(value):
                values[str(key)] = value
                sources[str(key)] = layer_sources.get(str(key), "")
    return values, sources


def _is_llm_exposable_param(param_id: str, spec: dict[str, Any], domain_param_set: set[str]) -> bool:
    if param_id not in domain_param_set:
        return False
    if spec.get("sensitive") and spec.get("secret_mode") != "ref_only":
        return False
    return True


def _required_details(domain: dict[str, Any], registry: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for param_id in required_param_ids(domain):
        spec = registry[param_id]
        details.append({
            "name": spec["short_name"],
            "param_id": param_id,
            "description": spec.get("description", ""),
            "example": spec.get("example", ""),
            "missing_reason": f"{domain.get('title') or domain.get('id')} 需要该参数。",
            "question": spec.get("question", ""),
            "source": "domain",
            "availability_hint": "domain_required",
        })
    return details


def _legacy_profiles(params_by_short_name: dict[str, Any]) -> dict[str, Any]:
    return {
        "environment_profiles": {
            "gitlab": {
                "gitlab_url": params_by_short_name.get("gitlab_url"),
                "token": "***" if params_by_short_name.get("token") else "",
                "branch": params_by_short_name.get("branch"),
            },
            "harbor": {
                "harbor_url": params_by_short_name.get("harbor_url"),
                "harbor_registry": params_by_short_name.get("harbor_registry"),
                "harbor_project": params_by_short_name.get("harbor_project"),
                "username": params_by_short_name.get("username"),
                "password": "***" if params_by_short_name.get("password") else "",
            },
            "jenkins": {
                "jenkins_url": params_by_short_name.get("jenkins_url"),
                "user": params_by_short_name.get("user"),
                "token": "***" if params_by_short_name.get("token") else "",
                "gitlab_credentials_id": params_by_short_name.get("gitlab_credentials_id"),
                "harbor_credentials_id": params_by_short_name.get("harbor_credentials_id"),
            },
        },
        "project_profile": {},
        "build_profiles": {},
    }


def build_llm_domain_view(domain: dict[str, Any], registry: dict[str, dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
    llm_domain = domain.get("llm_domain", {}) if isinstance(domain.get("llm_domain"), dict) else {}
    inputs = []
    for param_id in domain.get("params", {}).get("required", []):
        spec = registry.get(str(param_id), {})
        short_name = spec.get("short_name", str(param_id).split(".")[-1])
        inputs.append({
            "name": short_name,
            "available": short_name in params,
        })
    return {
        "domain_id": domain.get("id", ""),
        "description": llm_domain.get("description", ""),
        "inputs": inputs,
        "flow": llm_domain.get("flow", []),
        "artifacts": llm_domain.get("artifacts", []),
        "generation_rules": llm_domain.get("generation_rules", []),
        "acceptance_rules": llm_domain.get("acceptance_rules", {}),
        "selected_recipe": {
            "flow": llm_domain.get("flow", []),
            "files": [
                item.get("path")
                for item in llm_domain.get("artifacts", [])
                if isinstance(item, dict) and item.get("path")
            ],
        },
    }


def resolve_domain_params(
    user_request: str,
    route_decision: dict[str, Any],
    domain: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    user_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    route_id = route_decision["route"]
    user_params = user_params or {}
    explicit_project = str(user_params.get("project_name") or user_params.get("project_id") or "")
    project_id = infer_project_id(user_request, explicit_project)

    env_values, env_sources = _load_env_values()
    project_values, project_sources = _load_project_values(project_id)
    route_env_values, route_env_sources = _load_route_env_values(route_id)
    route_project_values, route_project_sources = _load_route_project_values(route_id, project_id)
    explicit_values = _explicit_param_values(user_request, registry)

    user_values: dict[str, Any] = {}
    short_to_id = short_name_to_param_id(registry)
    for key, value in user_params.items():
        param_id = short_to_id.get(str(key)) or str(key)
        if param_id in registry:
            user_values[param_id] = value

    resolved_by_id, sources = _merge_first_wins([
        (user_values, {key: "user_input" for key in user_values}),
        (explicit_values, {key: "user_request" for key in explicit_values}),
        (route_project_values, route_project_sources),
        (route_env_values, route_env_sources),
        (project_values, project_sources),
        (env_values, env_sources),
    ])

    params: dict[str, Any] = {}
    domain_param_set = set(domain_param_ids(domain))
    exposed_param_ids: set[str] = set()
    for param_id, value in resolved_by_id.items():
        spec = registry.get(param_id)
        if spec and _is_llm_exposable_param(param_id, spec, domain_param_set):
            params[str(spec["short_name"])] = value
            exposed_param_ids.add(param_id)
    if project_id and not params.get("project_name"):
        params["project_name"] = project_id
    if params.get("image_tag") and not params.get("version"):
        params["version"] = params["image_tag"]
    if params.get("version") and not params.get("image_tag"):
        params["image_tag"] = params["version"]
    if params.get("service_type") != "NodePort":
        params.pop("node_port", None)

    required_details = _required_details(domain, registry)
    missing_param_ids = [
        param_id
        for param_id in required_param_ids(domain)
        if _is_missing(resolved_by_id.get(param_id))
    ]
    missing = [registry[param_id]["short_name"] for param_id in missing_param_ids]
    missing_details = [
        item for item in required_details if item.get("param_id") in set(missing_param_ids)
    ]
    profile_params = dict(params)
    for param_id, value in resolved_by_id.items():
        spec = registry.get(param_id)
        if not spec or _is_missing(value):
            continue
        if spec.get("sensitive") and spec.get("secret_mode") == "plaintext_legacy":
            profile_params[str(spec["short_name"])] = "***"
    llm_view = build_llm_domain_view(domain, registry, params)
    context = {
        "route": route_id,
        "legacy_route": route_decision.get("legacy_route", route_id),
        "operation": route_decision.get("operation", route_id),
        "execution_mode": route_decision.get("execution_mode", "script_generate"),
        "domain_id": domain.get("id", ""),
        "selected_capabilities": [],
        "selected_flow": llm_view.get("flow", []),
        "selected_artifact_recipe": domain.get("llm_domain", {}).get("default_recipe", ""),
        "assumptions": [],
        "user_request": user_request,
        "project_id": project_id,
        "required_params": [item["name"] for item in required_details],
        "required_param_ids": required_param_ids(domain),
        "required_param_details": required_details,
        "missing_params": missing,
        "missing_param_ids": missing_param_ids,
        "missing_param_details": missing_details,
        "missing_param_guide": "没有缺失参数。" if not missing else "需要补充这些参数：" + ", ".join(missing),
        "params": params,
        "param_sources": {
            param_id: source
            for param_id, source in sources.items()
            if param_id in exposed_param_ids
        },
        "registry": registry,
        "llm_domain_view": llm_view,
        "profiles": _legacy_profiles(profile_params),
    }
    write_json("runtime/context_state.json", sanitize_for_log(context))
    return context


def writeback_needs_project_id(
    registry: dict[str, dict[str, Any]],
    persistable_params: list[str] | set[str] | None,
) -> bool:
    if not persistable_params:
        return False
    short_to_id = short_name_to_param_id(registry)
    for name in persistable_params:
        param_id = short_to_id.get(str(name)) or str(name)
        spec = registry.get(param_id, {})
        if spec.get("write_back_target") in {"project", "route_project"}:
            return True
    return False


def converge_domain_params(
    route_decision: dict[str, Any],
    answered_params: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    project_id: str = "",
    persistable_params: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    short_to_id = short_name_to_param_id(registry)
    allowed_param_ids: set[str] | None = None
    if persistable_params is not None:
        allowed_param_ids = {
            short_to_id.get(str(name)) or str(name)
            for name in persistable_params
            if str(name).strip()
        }
    written: list[str] = []
    skipped: list[dict[str, str]] = []
    targets: dict[Path, dict[str, Any]] = {}

    for name, value in answered_params.items():
        param_id = short_to_id.get(str(name)) or str(name)
        if allowed_param_ids is not None and param_id not in allowed_param_ids:
            skipped.append({"name": str(name), "reason": "not selected for write-back"})
            continue
        spec = registry.get(param_id)
        if not spec:
            skipped.append({"name": str(name), "reason": "unknown param"})
            continue
        if not spec.get("writable"):
            skipped.append({"name": str(name), "reason": "not writable by registry"})
            continue
        if spec.get("sensitive") and spec.get("secret_mode") == "plaintext_legacy":
            skipped.append({"name": str(name), "reason": "plaintext secret write-back is blocked"})
            continue
        target = spec.get("write_back_target", "none")
        if target == "none":
            skipped.append({"name": str(name), "reason": "write_back_target=none"})
            continue
        if target == "project":
            if not project_id:
                skipped.append({"name": str(name), "reason": "project_id required"})
                continue
            path = PARAM_VALUES_DIR / "projects" / f"{project_id}.yaml"
        elif target == "route_project":
            if not project_id:
                skipped.append({"name": str(name), "reason": "project_id required"})
                continue
            path = PARAM_VALUES_DIR / "routes" / route_decision["route"] / "projects" / f"{project_id}.yaml"
        elif target == "route_env":
            path = PARAM_VALUES_DIR / "routes" / route_decision["route"] / "env.yaml"
        else:
            path = PARAM_VALUES_DIR / "env" / f"{param_id.split('.', 1)[0]}.yaml"
        targets.setdefault(path, {})[param_id] = value
        written.append(str(name))

    for path, values in targets.items():
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            data = {}
        if path.parts[-2] == "projects" and project_id:
            data.setdefault("project_id", project_id)
        params = data.setdefault("params", {})
        if not isinstance(params, dict):
            params = {}
            data["params"] = params
        params.update(values)
        write_yaml(path, data)

    report = {
        "status": "converged" if written else "skipped",
        "route": route_decision["route"],
        "project_id": project_id,
        "written_params": sorted(written),
        "skipped_params": skipped,
        "target_paths": sorted(str(path) for path in targets),
    }
    write_json("runtime/param_convergence_state.json", sanitize_for_log(report, registry_sensitive_names(registry)))
    return report
