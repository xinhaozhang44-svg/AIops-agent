from __future__ import annotations

from pathlib import Path
from typing import Any

from core.io_utils import read_yaml, resolve_path


def _load_first_existing(paths: list[str]) -> dict[str, Any]:
    for path in paths:
        data = read_yaml(path, default={})
        if data:
            return data
    return {}


def _collect_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            keys.add(str(key))
            keys.update(_collect_keys(nested))
    elif isinstance(value, list):
        for nested in value:
            keys.update(_collect_keys(nested))
    return keys


def _profile_path(profile_spec: Any) -> str | None:
    if isinstance(profile_spec, str):
        return profile_spec
    if isinstance(profile_spec, dict):
        path = profile_spec.get("path")
        return str(path) if path else None
    return None


def _load_indexed_environment_profiles(environment_index: dict[str, Any]) -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    raw_profiles = environment_index.get("profiles", {})
    if not isinstance(raw_profiles, dict):
        return profiles
    for name, spec in raw_profiles.items():
        path = _profile_path(spec)
        if path:
            profiles[str(name)] = read_yaml(path, default={})
    return profiles


def load_profiles(intent: dict[str, Any], route_decision: dict[str, Any]) -> dict[str, Any]:
    route = route_decision["route"]
    known = intent.get("known_params", {})
    environment_index = read_yaml(route_decision["environment_index"], default={})
    profiles: dict[str, Any] = {
        "route": route,
        "operation": route_decision["operation"],
        "operation_profile": {
            "execution_mode": route_decision["execution_mode"],
            "prompt_name": route_decision["prompt_name"],
        },
        "environment_index": environment_index,
        "tools_index": read_yaml(route_decision["tools_index"], default={}),
        "environment_profiles": _load_indexed_environment_profiles(environment_index),
    }

    if route == "cicd":
        project_name = known.get("project_name")
        if project_name and route_decision.get("project_index"):
            project_path = Path(route_decision["project_index"]) / f"{project_name}.yaml"
            profiles["project_profile"] = read_yaml(project_path, default={})
        else:
            profiles["project_profile"] = {}

        profiles["build_profiles"] = {
            "maven": read_yaml("config/cicd/build_methods/maven_build.yaml", default={}),
            "fastapi": read_yaml("config/cicd/build_methods/fastapi_build.yaml", default={}),
            "docker": read_yaml("config/cicd/build_methods/docker_build.yaml", default={}),
        }
    else:
        profiles["project_profile"] = {}
        profiles["build_profiles"] = {}

    available_keys = _collect_keys(profiles)

    still_missing = [
        name for name in intent.get("missing_params", [])
        if name not in available_keys
    ]
    profiles["profile_loader_report"] = {
        "available_top_level_keys": sorted(available_keys),
        "still_missing": still_missing,
    }
    profiles["root_dir"] = str(resolve_path("."))
    return profiles
