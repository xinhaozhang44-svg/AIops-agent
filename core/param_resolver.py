from __future__ import annotations

from typing import Any

from core.io_utils import read_json, write_json
from core.param_schema import (
    normalize_param_names,
    normalize_params,
    normalize_required_param_details,
)
from core.security import sanitize_for_log


SECRET_MARKERS = ("token", "password", "secret", "passwd", "credential")
MERGE_SECRET_MARKERS = ("token", "password", "secret", "passwd")


def _is_missing_value(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _set_default(params: dict[str, Any], key: str, value: Any) -> None:
    if _is_missing_value(params.get(key)):
        params[key] = value


def _merge_defaults(params: dict[str, Any], defaults: dict[str, Any]) -> None:
    for key, value in _profile_param_values(defaults).items():
        if not _is_missing_value(value) and _is_missing_value(params.get(key)):
            params[key] = value


def _merge_overrides(params: dict[str, Any], overrides: dict[str, Any]) -> None:
    for key, value in _profile_param_values(overrides).items():
        if not _is_missing_value(value):
            params[key] = value


def _profile_param_values(source: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in normalize_params(source).items():
        lowered = key.lower()
        if any(marker in lowered for marker in MERGE_SECRET_MARKERS):
            continue
        if isinstance(value, dict):
            continue
        if not _is_missing_value(value):
            values[key] = value
    return values


def _merge_allowed_defaults(
    params: dict[str, Any],
    defaults: dict[str, Any],
    allowed_names: set[str],
    dropped_names: set[str] | None = None,
) -> None:
    for key, value in defaults.items():
        name = str(key)
        if name not in allowed_names:
            if dropped_names is not None:
                dropped_names.add(name)
            continue
        if not _is_missing_value(value) and _is_missing_value(params.get(name)):
            params[name] = value


def _user_list_values(
    user_profile: dict[str, Any],
    *,
    project_name: str | None = None,
    require_project_scope: bool = False,
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    raw_params = user_profile.get("params", {})
    if not isinstance(raw_params, dict):
        return values
    for name, item in raw_params.items():
        if not isinstance(item, dict) or item.get("value") is None:
            continue
        item_project = str(item.get("project_name") or item.get("project") or "").strip()
        if project_name:
            if item_project and item_project != project_name:
                continue
            if require_project_scope and not item_project:
                continue
        values[str(name)] = item["value"]
    return values


def _redact_secret_values(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, nested in value.items():
            lowered = key.lower()
            if any(marker in lowered for marker in SECRET_MARKERS):
                redacted[key] = "***"
            else:
                redacted[key] = _redact_secret_values(nested)
        return redacted
    if isinstance(value, list):
        return [_redact_secret_values(item) for item in value]
    return value


def _format_missing_param_guide(missing_details: list[dict[str, Any]]) -> str:
    if not missing_details:
        return "没有缺失参数。"
    lines = ["需要补充这些参数："]
    for item in missing_details:
        name = item.get("name", "")
        description = item.get("description", "") or "暂无说明。"
        missing_reason = item.get("missing_reason", "")
        example = item.get("example", "")
        lines.append(f"- {name}: {description}")
        if missing_reason:
            lines.append(f"  为什么需要：{missing_reason}")
        if example:
            lines.append(f"  示例：{example}")
    return "\n".join(lines)


def resolve_params(
    user_request: str,
    route_decision: dict[str, Any],
    intent: dict[str, Any],
    profiles: dict[str, Any],
    user_params: dict[str, Any] | None = None,
    domain_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {}
    route = str(route_decision.get("route") or "")
    legacy_route = str(route_decision.get("legacy_route") or route)
    env_profiles = profiles.get("environment_profiles", {})
    project_profile = profiles.get("project_profile", {})
    intent_known_params = normalize_params(intent.get("known_params", {}))
    intent_required_details = normalize_required_param_details(intent.get("required_param_details", []))
    required = normalize_param_names(intent.get("required_params", []))
    required_names = set(required)
    dropped_profile_params: set[str] = set()

    if legacy_route == "cicd":
        for profile_name in ("gitlab", "harbor", "jenkins", "k8s", "build"):
            profile = env_profiles.get(profile_name, {})
            if isinstance(profile, dict):
                _merge_defaults(params, profile)
        if isinstance(project_profile, dict):
            _merge_overrides(params, project_profile)
        _merge_allowed_defaults(
            params,
            _user_list_values(
                env_profiles.get("user", {}),
                project_name=str(params.get("project_name") or intent_known_params.get("project_name") or "").strip() or None,
                require_project_scope=True,
            ),
            required_names,
            dropped_profile_params,
        )
        _set_default(params, "build_method", "maven")
        _set_default(params, "service_type", "ClusterIP")
        _set_default(params, "replicas", 1)
        _set_default(params, "health_check_path", "/")
        domain_defaults = (domain_context or {}).get("default_params", {})
        if isinstance(domain_defaults, dict):
            _merge_allowed_defaults(
                params,
                domain_defaults,
                required_names,
                dropped_profile_params,
            )

    if legacy_route == "code_generation":
        codegen_defaults = required_names | {"script_language", "target_os", "output_path"}
        legacy_defaults = profiles.get("environment_index", {}).get("defaults", {})
        if isinstance(legacy_defaults, dict):
            _merge_allowed_defaults(params, legacy_defaults, codegen_defaults)
        _merge_allowed_defaults(params, env_profiles.get("common", {}), codegen_defaults)
        _merge_allowed_defaults(
            params,
            _user_list_values(env_profiles.get("user", {})),
            required_names,
            dropped_profile_params,
        )
        _set_default(params, "script_language", "bash")
        _set_default(params, "target_os", "linux")
        _set_default(params, "output_path", "runtime/backups")

    if legacy_route == "system_ops":
        legacy_defaults = profiles.get("environment_index", {}).get("defaults", {})
        if isinstance(legacy_defaults, dict):
            _merge_defaults(params, legacy_defaults)
        _merge_defaults(params, env_profiles.get("common", {}))
        _merge_allowed_defaults(
            params,
            _user_list_values(env_profiles.get("user", {})),
            required_names,
            dropped_profile_params,
        )
        _set_default(params, "allowed_tools", ["kubectl", "journalctl", "systemctl"])
        _set_default(params, "namespace", "default")
        _set_default(params, "pressure_requests", 30)
        _set_default(params, "pressure_concurrency", 5)

    for key, value in intent_known_params.items():
        if value is not None and value != "":
            params[key] = value

    if user_params:
        params.update(normalize_params(user_params))

    if params.get("image_tag") and not params.get("version"):
        params["version"] = params["image_tag"]
    if params.get("version") and not params.get("image_tag"):
        params["image_tag"] = params["version"]
    if legacy_route == "cicd" and params.get("service_type") != "NodePort":
        params.pop("node_port", None)

    required_details = intent_required_details
    detail_by_name = {
        item.get("name"): item
        for item in required_details
        if isinstance(item, dict) and item.get("name")
    }
    missing = [name for name in required if _is_missing_value(params.get(name))]
    missing_details = [
        detail_by_name.get(name, {"name": name, "description": "", "missing_reason": "", "example": ""})
        for name in missing
    ]
    missing_guide = _format_missing_param_guide(missing_details)

    context = {
        "route": route_decision["route"],
        "operation": intent.get("operation") or route_decision["operation"],
        "execution_mode": route_decision["execution_mode"],
        "domain_id": intent.get("domain_id", ""),
        "selected_capabilities": intent.get("selected_capabilities", []),
        "selected_flow": intent.get("selected_flow", []),
        "selected_artifact_recipe": intent.get("selected_artifact_recipe", ""),
        "assumptions": intent.get("assumptions", []),
        "user_request": user_request,
        "required_params": required,
        "required_param_details": required_details,
        "missing_params": missing,
        "missing_param_details": missing_details,
        "missing_param_guide": missing_guide,
        "params": params,
        "dropped_profile_params": sorted(dropped_profile_params),
        "profiles": _redact_secret_values(profiles),
    }
    write_json("runtime/context_state.json", sanitize_for_log(context))
    return context


def update_runtime_params(new_params: dict[str, Any]) -> dict[str, Any]:
    context = read_json("runtime/context_state.json", default={})
    params = context.setdefault("params", {})
    params.update(normalize_params(new_params))
    required = context.get("required_params", [])
    context["missing_params"] = [name for name in required if _is_missing_value(params.get(name))]
    write_json("runtime/context_state.json", sanitize_for_log(context))
    return context
