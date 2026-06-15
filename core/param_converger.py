from __future__ import annotations

from pathlib import Path
from typing import Any

from core.io_utils import read_yaml, write_json, write_yaml
from core.param_schema import (
    normalize_param_names,
    normalize_params,
    normalize_required_param_details,
    persistable_param_allowlist,
)
from core.security import is_sensitive_name, sanitize_for_log


SKIP_CONVERGE_PARAMS = {
    "action_type",
}


def _clean_params(params: dict[str, Any]) -> dict[str, Any]:
    return normalize_params({
        key: value
        for key, value in params.items()
        if key not in SKIP_CONVERGE_PARAMS and value is not None and value != ""
    })


def _details_by_name(required_param_details: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    details: dict[str, dict[str, Any]] = {}
    for item in required_param_details or []:
        if isinstance(item, dict) and item.get("name"):
            details[str(item["name"])] = item
    return details


def _user_list_path(route_decision: dict[str, Any]) -> Path:
    env_index = read_yaml(route_decision["environment_index"], default={})
    profiles = env_index.get("profiles", {}) if isinstance(env_index, dict) else {}
    user_spec = profiles.get("user", {}) if isinstance(profiles, dict) else {}
    if isinstance(user_spec, dict) and user_spec.get("path"):
        return Path(str(user_spec["path"]))
    if isinstance(user_spec, str):
        return Path(user_spec)
    return Path("config") / route_decision["route"] / "env" / "user_list.yaml"


def converge_params(
    route_decision: dict[str, Any],
    answered_params: dict[str, Any],
    context_params: dict[str, Any] | None = None,
    required_param_details: list[dict[str, Any]] | None = None,
    persistable_params: list[str] | set[str] | None = None,
    domain_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params = _clean_params(answered_params)
    skipped_params: list[dict[str, str]] = []
    if persistable_params is not None:
        allowed = set(normalize_param_names(list(persistable_params)))
        for name in sorted(set(params) - allowed):
            skipped_params.append({
                "name": name,
                "reason": "not marked persistable by clarifier",
            })
        params = {
            key: value
            for key, value in params.items()
            if key in allowed
        }
    route_allowlist = persistable_param_allowlist(route_decision.get("route"))
    if route_allowlist:
        for name in sorted(set(params) - route_allowlist):
            skipped_params.append({
                "name": name,
                "reason": "not allowed by route persistable parameter policy",
            })
        params = {
            key: value
            for key, value in params.items()
            if key in route_allowlist
        }
    for name in sorted(list(params)):
        if is_sensitive_name(name):
            skipped_params.append({
                "name": name,
                "reason": "sensitive param write-back is blocked",
            })
            params.pop(name, None)
    target_path = _user_list_path(route_decision)
    if not params:
        report = {
            "status": "skipped",
            "reason": "no params to converge",
            "target_path": str(target_path),
            "written_params": [],
            "skipped_params": skipped_params,
        }
        write_json("runtime/param_convergence_state.json", sanitize_for_log(report))
        return report

    data = read_yaml(target_path, default={})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", "v1")
    stored_params = data.setdefault("params", {})
    if not isinstance(stored_params, dict):
        stored_params = {}
        data["params"] = stored_params

    detail_map = _details_by_name(normalize_required_param_details(required_param_details))
    for name, value in params.items():
        detail = detail_map.get(name, {})
        existing = stored_params.get(name, {})
        if not isinstance(existing, dict):
            existing = {}
        existing["description"] = detail.get("description") or existing.get("description") or name
        existing["missing_reason"] = detail.get("missing_reason") or existing.get("missing_reason") or ""
        existing["value"] = value
        if route_decision.get("route") == "cicd" and context_params and context_params.get("project_name"):
            existing["project_name"] = context_params.get("project_name")
        if domain_context and domain_context.get("domain_id"):
            existing["domain"] = domain_context.get("domain_id")
        stored_params[name] = existing

    write_yaml(target_path, data)
    report = {
        "status": "converged",
        "route": route_decision["route"],
        "target_path": str(target_path),
        "written_params": sorted(params),
        "skipped_params": skipped_params,
    }
    write_json("runtime/param_convergence_state.json", sanitize_for_log(report))
    return report
