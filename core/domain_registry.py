from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.io_utils import read_yaml


REGISTRY_DIR = Path("config/registry")
DOMAIN_DIR = Path("config/domains")
PARAM_VALUES_DIR = Path("config/param_values")
PARAM_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")


class DomainValidationError(ValueError):
    pass


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        if not text:
            return []
        return [
            item.strip().strip("'\"")
            for item in text.split(",")
            if item.strip().strip("'\"")
        ]
    return []


def _iter_yaml_files(base: Path) -> list[Path]:
    if not base.exists():
        base = Path.cwd() / base
    if not base.exists():
        return []
    return sorted(base.rglob("*.yaml"))


def load_registry() -> dict[str, dict[str, Any]]:
    registry: dict[str, dict[str, Any]] = {}
    duplicate_ids: list[str] = []
    for path in _iter_yaml_files(REGISTRY_DIR):
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            continue
        for param_id, spec in data.items():
            param_id = str(param_id)
            if param_id in registry:
                duplicate_ids.append(param_id)
                continue
            if not isinstance(spec, dict):
                spec = {}
            entry = dict(spec)
            entry["id"] = param_id
            entry.setdefault("short_name", param_id.split(".")[-1])
            entry.setdefault("description", entry["short_name"])
            entry.setdefault("question", f"请提供 {entry['short_name']}")
            entry.setdefault("example", "")
            entry.setdefault("type", "string")
            entry.setdefault("project_level", False)
            entry.setdefault("writable", False)
            entry.setdefault("write_back_target", "none")
            entry.setdefault("sensitive", False)
            entry.setdefault("aliases", [])
            entry["aliases"] = _string_list(entry.get("aliases", []))
            entry["source_path"] = str(path)
            registry[param_id] = entry
    if duplicate_ids:
        raise DomainValidationError(f"duplicate registry param ids: {sorted(duplicate_ids)}")
    _validate_registry(registry)
    return registry


def _validate_registry(registry: dict[str, dict[str, Any]]) -> None:
    errors: list[str] = []
    alias_owner: dict[str, str] = {}
    short_by_namespace: dict[tuple[str, str], str] = {}
    for param_id, spec in registry.items():
        if not PARAM_ID_RE.match(param_id):
            errors.append(f"invalid param id: {param_id}")
        namespace = param_id.split(".", 1)[0]
        short_name = str(spec.get("short_name", "")).strip()
        if not short_name:
            errors.append(f"{param_id}: missing short_name")
        key = (namespace, short_name)
        if key in short_by_namespace:
            errors.append(f"short_name conflict in namespace {namespace}: {short_name}")
        short_by_namespace[key] = param_id
        for field in ("description", "question", "example"):
            if spec.get("writable", False) or spec.get("project_level", False):
                if not str(spec.get(field, "")).strip():
                    errors.append(f"{param_id}: missing {field}")
        for alias in spec.get("aliases", []) or []:
            alias = str(alias).strip()
            if not alias:
                continue
            owner = alias_owner.get(alias)
            if owner and owner != param_id:
                errors.append(f"alias conflict: {alias} -> {owner}, {param_id}")
            alias_owner[alias] = param_id
        if spec.get("sensitive") and spec.get("write_back_target") not in {"none", "env", "project", "route_env", "route_project"}:
            errors.append(f"{param_id}: invalid sensitive write_back_target={spec.get('write_back_target')}")
        if spec.get("sensitive") and spec.get("writable") and not spec.get("secret_mode"):
            errors.append(f"{param_id}: sensitive writable param must declare secret_mode")
    if errors:
        raise DomainValidationError("\n".join(errors))


def load_domain(domain_name: str) -> dict[str, Any]:
    needle = str(domain_name or "").strip()
    if not needle:
        raise DomainValidationError("domain is required")

    path = DOMAIN_DIR / f"{needle}.yaml"
    data = read_yaml(path, default={})
    if isinstance(data, dict) and data:
        data["source_path"] = str(path)
        return data

    matches: list[tuple[Path, dict[str, Any]]] = []
    for candidate_path in _iter_yaml_files(DOMAIN_DIR):
        candidate = read_yaml(candidate_path, default={})
        if not isinstance(candidate, dict) or not candidate:
            continue
        aliases = {
            str(alias).strip()
            for alias in candidate.get("aliases", []) or []
            if str(alias).strip()
        }
        if needle in {
            candidate_path.stem,
            str(candidate.get("id", "")).strip(),
            str(candidate.get("route", "")).strip(),
            *aliases,
        }:
            matches.append((candidate_path, candidate))

    if len(matches) == 1:
        resolved_path, resolved = matches[0]
        resolved["source_path"] = str(resolved_path)
        return resolved
    if len(matches) > 1:
        ids = sorted(str(item.get("id") or candidate_path.stem) for candidate_path, item in matches)
        raise DomainValidationError(f"ambiguous domain {needle}: {ids}")

    raise DomainValidationError(f"domain not found or empty: {path}")


def domain_param_ids(domain: dict[str, Any]) -> list[str]:
    params = domain.get("params", {})
    if not isinstance(params, dict):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for section in ("required", "optional"):
        value = params.get(section, [])
        if not isinstance(value, list):
            continue
        for item in value:
            param_id = str(item).strip()
            if param_id and param_id not in seen:
                result.append(param_id)
                seen.add(param_id)
    return result


def required_param_ids(domain: dict[str, Any]) -> list[str]:
    params = domain.get("params", {})
    if not isinstance(params, dict):
        return []
    return [str(item).strip() for item in params.get("required", []) if str(item).strip()]


def validate_domain_against_registry(domain: dict[str, Any], registry: dict[str, dict[str, Any]]) -> dict[str, Any]:
    errors: list[str] = []
    for param_id in domain_param_ids(domain):
        if param_id not in registry:
            errors.append(f"domain {domain.get('id')} references unknown param: {param_id}")
    if errors:
        raise DomainValidationError("\n".join(errors))
    return {
        "status": "passed",
        "domain_id": domain.get("id", ""),
        "checked_params": domain_param_ids(domain),
    }


def iter_param_value_files() -> list[Path]:
    return _iter_yaml_files(PARAM_VALUES_DIR)


def validate_param_values_against_registry(registry: dict[str, dict[str, Any]]) -> dict[str, Any]:
    errors: list[str] = []
    checked_files: list[str] = []
    for path in iter_param_value_files():
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            continue
        checked_files.append(str(path))
        params = data.get("params", {})
        if not isinstance(params, dict):
            continue
        is_project_path = "projects" in path.parts
        for param_id in params:
            param_id = str(param_id)
            spec = registry.get(param_id)
            if not spec:
                errors.append(f"{path}: unknown param value {param_id}")
                continue
            if is_project_path and not spec.get("project_level"):
                errors.append(f"{path}: non-project param stored in project values: {param_id}")
    if errors:
        raise DomainValidationError("\n".join(errors))
    return {
        "status": "passed",
        "checked_files": checked_files,
    }


def short_name_to_param_id(registry: dict[str, dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for param_id, spec in registry.items():
        names = [spec.get("short_name"), *(spec.get("aliases", []) or [])]
        for name in names:
            if name:
                result[str(name)] = param_id
    return result
