from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from core.domain_registry import PARAM_ID_RE, _validate_registry, validate_domain_against_registry
from core.io_utils import read_json, read_yaml, resolve_path, write_json, write_yaml
from core.security import sanitize_for_log


REGISTRY_DIR = Path("config/registry")
DOMAIN_DIR = Path("config/domains")
RUNTIME_REPORT_DIR = Path("runtime/schema_domain_enricher")
PARAM_VALUES_DIR = Path("config/param_values")
ALLOWED_WRITE_BACK_TARGETS = {"none", "env", "project", "route_env", "route_project"}
ALLOWED_TYPES = {"string", "int", "integer", "float", "bool", "boolean", "path", "url", "list", "dict"}


class SchemaDomainEnrichmentError(RuntimeError):
    pass


def _load_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise SchemaDomainEnrichmentError("LLM response is not a JSON object") from exc
        data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise SchemaDomainEnrichmentError("LLM response is not a JSON object")
    return data


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item).strip()
        if text and text not in seen:
            result.append(text)
            seen.add(text)
    return result


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _registry_patches(patch: dict[str, Any]) -> list[dict[str, Any]]:
    value = patch.get("registry_patches") or patch.get("registry_schema") or []
    return _dict_list(value)


def _domain_patch(patch: dict[str, Any]) -> dict[str, Any]:
    value = patch.get("domain_patch") or {}
    return value if isinstance(value, dict) else {}


def _param_value_mappings(patch: dict[str, Any]) -> list[dict[str, Any]]:
    return _dict_list(patch.get("param_value_mappings", []))


def _target_registry_path(param_id: str, registry_dir: Path = REGISTRY_DIR) -> Path:
    namespace = param_id.split(".", 1)[0]
    return registry_dir / f"{namespace}.yaml"


def _load_registry_files(registry_dir: Path = REGISTRY_DIR) -> tuple[dict[Path, dict[str, Any]], dict[str, dict[str, Any]]]:
    root = resolve_path(registry_dir)
    files: dict[Path, dict[str, Any]] = {}
    registry: dict[str, dict[str, Any]] = {}
    if not root.exists():
        return files, registry
    for path in sorted(root.rglob("*.yaml")):
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            data = {}
        files[path] = data
        for param_id, spec in data.items():
            if isinstance(spec, dict):
                registry[str(param_id)] = dict(spec)
    return files, registry


def _registry_for_validation(files: dict[Path, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    registry: dict[str, dict[str, Any]] = {}
    for path, data in files.items():
        for param_id, spec in data.items():
            if not isinstance(spec, dict):
                spec = {}
            entry = dict(spec)
            entry["id"] = str(param_id)
            entry.setdefault("short_name", str(param_id).split(".")[-1])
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
            registry[str(param_id)] = entry
    _validate_registry(registry)
    return registry


def _normalize_registry_spec(param_id: str, raw_spec: dict[str, Any]) -> dict[str, Any]:
    short_name = str(raw_spec.get("short_name") or param_id.split(".")[-1]).strip()
    write_back_target = str(raw_spec.get("write_back_target") or "none").strip()
    param_type = str(raw_spec.get("type") or "string").strip()
    if write_back_target not in ALLOWED_WRITE_BACK_TARGETS:
        raise SchemaDomainEnrichmentError(f"{param_id}: invalid write_back_target={write_back_target}")
    if param_type not in ALLOWED_TYPES:
        raise SchemaDomainEnrichmentError(f"{param_id}: invalid type={param_type}")

    spec = {
        "short_name": short_name,
        "description": str(raw_spec.get("description") or short_name).strip(),
        "question": str(raw_spec.get("question") or f"请提供 {short_name}").strip(),
        "example": str(raw_spec.get("example") or "").strip(),
        "type": param_type,
        "project_level": bool(raw_spec.get("project_level", write_back_target in {"project", "route_project"})),
        "writable": bool(raw_spec.get("writable", write_back_target != "none")),
        "write_back_target": write_back_target,
        "sensitive": bool(raw_spec.get("sensitive", False)),
        "aliases": _string_list(raw_spec.get("aliases", [])),
    }
    if raw_spec.get("unique_key") is not None:
        spec["unique_key"] = bool(raw_spec.get("unique_key"))
    if spec["sensitive"]:
        secret_mode = str(raw_spec.get("secret_mode") or "").strip()
        if spec["writable"] and not secret_mode:
            raise SchemaDomainEnrichmentError(f"{param_id}: sensitive writable param must declare secret_mode")
        if secret_mode:
            spec["secret_mode"] = secret_mode
    return spec


def _merge_registry_spec(current: dict[str, Any], proposed: dict[str, Any], overwrite: bool) -> dict[str, Any]:
    merged = dict(current)
    for key, value in proposed.items():
        if overwrite or key not in merged or merged[key] in (None, "", [], {}):
            merged[key] = value
    return merged


def _apply_registry_patches(
    patch: dict[str, Any],
    *,
    registry_dir: Path = REGISTRY_DIR,
    overwrite_existing: bool = False,
    dry_run: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str], list[dict[str, str]]]:
    files, _ = _load_registry_files(registry_dir)
    written_paths: set[str] = set()
    applied: list[dict[str, str]] = []

    for item in _registry_patches(patch):
        param_id = str(item.get("param_id") or item.get("id") or "").strip()
        if not PARAM_ID_RE.match(param_id):
            raise SchemaDomainEnrichmentError(f"invalid registry param_id: {param_id}")
        raw_spec = item.get("schema") or item.get("spec") or {
            key: value for key, value in item.items() if key not in {"param_id", "id"}
        }
        if not isinstance(raw_spec, dict):
            raise SchemaDomainEnrichmentError(f"{param_id}: schema must be an object")
        proposed = _normalize_registry_spec(param_id, raw_spec)
        target = resolve_path(_target_registry_path(param_id, registry_dir))
        data = files.setdefault(target, {})
        existing = data.get(param_id)
        if isinstance(existing, dict):
            data[param_id] = _merge_registry_spec(existing, proposed, overwrite_existing)
            action = "updated" if overwrite_existing else "filled_missing"
        else:
            data[param_id] = proposed
            action = "created"
        written_paths.add(str(target))
        applied.append({"param_id": param_id, "action": action, "path": str(target)})

    registry = _registry_for_validation(files)
    if not dry_run:
        for raw_path in sorted(written_paths):
            path = Path(raw_path)
            write_yaml(path, files[path])
    return registry, sorted(written_paths), applied


def _find_domain_path(domain_id: str, domain_dir: Path = DOMAIN_DIR) -> Path:
    root = resolve_path(domain_dir)
    direct = root / f"{domain_id}.yaml"
    if direct.exists():
        return direct
    for path in sorted(root.rglob("*.yaml")):
        data = read_yaml(path, default={})
        if not isinstance(data, dict):
            continue
        aliases = {str(alias).strip() for alias in data.get("aliases", []) or [] if str(alias).strip()}
        if domain_id in {path.stem, str(data.get("id", "")).strip(), str(data.get("route", "")).strip(), *aliases}:
            return path
    raise SchemaDomainEnrichmentError(f"domain not found: {domain_id}")


def _has_destructive_domain_request(domain_patch: dict[str, Any]) -> list[str]:
    destructive: list[str] = []
    explicit = domain_patch.get("destructive_changes")
    if isinstance(explicit, list):
        destructive.extend(str(item) for item in explicit if str(item).strip())
    blocked_keys = {"delete", "remove", "replace", "rename", "overwrite", "core_updates", "set"}

    def scan(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key).lower()
                child_path = f"{path}.{key}" if path else str(key)
                if key_text in blocked_keys or key_text.endswith("_remove") or key_text.endswith("_delete"):
                    destructive.append(child_path)
                scan(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                scan(child, f"{path}[{index}]")

    scan(domain_patch, "")
    return sorted(set(destructive))


def _append_unique(target: list[Any], values: list[Any], key: str | None = None) -> list[Any]:
    result = list(target)
    seen: set[str] = set()
    for item in result:
        if key and isinstance(item, dict):
            seen.add(str(item.get(key, "")))
        else:
            seen.add(str(item))
    for value in values:
        marker = str(value.get(key, "")) if key and isinstance(value, dict) else str(value)
        if marker and marker not in seen:
            result.append(value)
            seen.add(marker)
    return result




def _target_param_values_path(candidate: dict[str, Any], param_values_dir: Path = PARAM_VALUES_DIR) -> Path | None:
    scope = str(candidate.get("scope", "")).strip()
    route = str(candidate.get("route", "")).strip()
    project_id = str(candidate.get("project_id", "")).strip()
    if scope == "env":
        return param_values_dir / "env" / "planner.yaml"
    if scope == "project":
        if not project_id:
            return None
        return param_values_dir / "projects" / f"{project_id}.yaml"
    if scope == "route_project":
        if not route or not project_id:
            return None
        return param_values_dir / "routes" / route / "projects" / f"{project_id}.yaml"
    if scope == "route_env":
        if not route:
            return None
        return param_values_dir / "routes" / route / "env.yaml"
    return None


def _paths_match(left: str | Path, right: str | Path) -> bool:
    return resolve_path(left) == resolve_path(right)


def _candidate_name(candidate: dict[str, Any]) -> str:
    return str(candidate.get("name") or candidate.get("candidate_name") or "").strip()


def _validate_candidate_mappings(
    patch: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    allowed_params: list[dict[str, Any]],
    *,
    param_values_dir: Path = PARAM_VALUES_DIR,
) -> list[dict[str, Any]]:
    active_candidates = [
        item for item in allowed_params
        if (
            isinstance(item, dict)
            and bool(item.get("param_value_write_allowed", str(item.get("scope", "")).strip() != "runtime_only"))
        )
    ]
    if not active_candidates:
        return []

    candidates_by_name: dict[str, dict[str, Any]] = {}
    for candidate in active_candidates:
        name = _candidate_name(candidate)
        if not name:
            raise SchemaDomainEnrichmentError("candidate param is missing name")
        if name in candidates_by_name:
            raise SchemaDomainEnrichmentError(f"duplicate candidate param: {name}")
        candidates_by_name[name] = candidate

    mappings_by_name: dict[str, str] = {}
    for item in _param_value_mappings(patch):
        candidate_name = str(item.get("candidate_name") or item.get("name") or "").strip()
        param_id = str(item.get("param_id") or "").strip()
        if not candidate_name or not param_id:
            raise SchemaDomainEnrichmentError("param_value_mappings item must include candidate_name and param_id")
        if candidate_name in mappings_by_name:
            raise SchemaDomainEnrichmentError(f"duplicate param_value mapping: {candidate_name}")
        mappings_by_name[candidate_name] = param_id

    missing = sorted(set(candidates_by_name) - set(mappings_by_name))
    extra = sorted(set(mappings_by_name) - set(candidates_by_name))
    if missing:
        raise SchemaDomainEnrichmentError(f"missing param_value_mappings for candidates: {missing}")
    if extra:
        raise SchemaDomainEnrichmentError(f"param_value_mappings reference non-candidate params: {extra}")

    planned: list[dict[str, Any]] = []
    for name, candidate in candidates_by_name.items():
        param_id = mappings_by_name[name]
        spec = registry.get(param_id)
        if not spec:
            raise SchemaDomainEnrichmentError(f"candidate {name} maps to unknown registry param: {param_id}")
        scope = str(candidate.get("scope", "")).strip()
        expected_scope = str(spec.get("write_back_target", "none")).strip()
        if expected_scope != scope:
            raise SchemaDomainEnrichmentError(
                f"candidate {name} scope mismatch: candidate={scope}, registry[{param_id}].write_back_target={expected_scope}"
            )
        expected_path = _target_param_values_path(candidate, param_values_dir)
        if expected_path is None:
            raise SchemaDomainEnrichmentError(f"candidate {name} has no valid target path for scope={scope}")
        candidate_path = str(candidate.get("target_path") or "").strip()
        if not candidate_path:
            raise SchemaDomainEnrichmentError(f"candidate {name} missing target_path")
        if not _paths_match(candidate_path, expected_path):
            raise SchemaDomainEnrichmentError(
                f"candidate {name} target_path mismatch: candidate={candidate_path}, expected={expected_path}"
            )
        if scope in {"project", "route_project"} and not str(candidate.get("project_id", "")).strip():
            raise SchemaDomainEnrichmentError(f"candidate {name} scope={scope} requires project_id")
        if scope in {"project", "route_project"} and not bool(spec.get("project_level", False)):
            raise SchemaDomainEnrichmentError(f"candidate {name} maps to non-project registry param: {param_id}")
        planned.append({
            "candidate_name": name,
            "param_id": param_id,
            "value": candidate.get("value"),
            "scope": scope,
            "target_path": str(expected_path),
            "project_id": str(candidate.get("project_id", "")).strip(),
        })
    return planned


def _write_param_values_from_candidates(
    planned_values: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> list[dict[str, str]]:
    if not planned_values:
        return []
    files: dict[Path, dict[str, Any]] = {}
    written: list[dict[str, str]] = []
    for item in planned_values:
        path = resolve_path(item["target_path"])
        data = files.get(path)
        if data is None:
            loaded = read_yaml(path, default={})
            data = loaded if isinstance(loaded, dict) else {}
            files[path] = data
        project_id = str(item.get("project_id", "")).strip()
        if project_id and "projects" in path.parts:
            data.setdefault("project_id", project_id)
        params = data.setdefault("params", {})
        if not isinstance(params, dict):
            params = {}
            data["params"] = params
        params[str(item["param_id"])] = item.get("value")
        written.append({
            "candidate_name": str(item["candidate_name"]),
            "param_id": str(item["param_id"]),
            "path": str(path),
        })
    if not dry_run:
        for path, data in files.items():
            write_yaml(path, data)
    return written

def _apply_domain_patch(
    patch: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    *,
    domain_id: str | None,
    domain_dir: Path = DOMAIN_DIR,
    allow_destructive: bool = False,
    dry_run: bool = False,
) -> tuple[str, list[str], list[str]]:
    domain_patch = _domain_patch(patch)
    if not domain_patch or not domain_id:
        return "", [], []

    destructive = _has_destructive_domain_request(domain_patch)
    if destructive and not allow_destructive:
        return "", [], destructive

    path = _find_domain_path(domain_id, domain_dir)
    domain = read_yaml(path, default={})
    if not isinstance(domain, dict):
        raise SchemaDomainEnrichmentError(f"domain file is not an object: {path}")

    params_patch = domain_patch.get("params") if isinstance(domain_patch.get("params"), dict) else {}
    params = domain.setdefault("params", {})
    if not isinstance(params, dict):
        params = {}
        domain["params"] = params
    changed: list[str] = []
    for section in ("required", "optional"):
        append_values = _string_list(params_patch.get(f"{section}_append", []))
        for param_id in append_values:
            if param_id not in registry:
                raise SchemaDomainEnrichmentError(f"domain patch references unknown param: {param_id}")
        before = list(params.get(section, [])) if isinstance(params.get(section), list) else []
        after = _append_unique(before, append_values)
        if after != before:
            params[section] = after
            changed.append(f"params.{section}")

    llm_patch = domain_patch.get("llm_domain") if isinstance(domain_patch.get("llm_domain"), dict) else {}
    llm_domain = domain.setdefault("llm_domain", {})
    if not isinstance(llm_domain, dict):
        llm_domain = {}
        domain["llm_domain"] = llm_domain

    list_fields = {
        "flow": "flow_append",
        "generation_rules": "generation_rules_append",
    }
    for field, patch_key in list_fields.items():
        before = list(llm_domain.get(field, [])) if isinstance(llm_domain.get(field), list) else []
        after = _append_unique(before, _string_list(llm_patch.get(patch_key, [])))
        if after != before:
            llm_domain[field] = after
            changed.append(f"llm_domain.{field}")

    before_artifacts = list(llm_domain.get("artifacts", [])) if isinstance(llm_domain.get("artifacts"), list) else []
    artifact_append = _dict_list(llm_patch.get("artifacts_append", []))
    after_artifacts = _append_unique(before_artifacts, artifact_append, key="path")
    if after_artifacts != before_artifacts:
        llm_domain["artifacts"] = after_artifacts
        changed.append("llm_domain.artifacts")

    acceptance_append = llm_patch.get("acceptance_rules_append")
    if isinstance(acceptance_append, dict):
        acceptance_rules = llm_domain.setdefault("acceptance_rules", {})
        if not isinstance(acceptance_rules, dict):
            acceptance_rules = {}
            llm_domain["acceptance_rules"] = acceptance_rules
        for key, value in acceptance_append.items():
            rule_id = str(key).strip()
            if rule_id and rule_id not in acceptance_rules:
                acceptance_rules[rule_id] = value
                changed.append(f"llm_domain.acceptance_rules.{rule_id}")

    validate_domain_against_registry(domain, registry)
    if changed and not dry_run:
        write_yaml(path, domain)
    return str(path), sorted(set(changed)), destructive


def build_enrichment_prompt(
    *,
    user_request: str,
    route: str,
    domain_id: str | None,
    planner_output: dict[str, Any],
    runtime_params: dict[str, Any],
    allowed_params: list[dict[str, Any]],
    registry: dict[str, Any],
    domain: dict[str, Any] | None = None,
) -> str:
    return f"""你是一个独立的 DevOps 参数 schema 与 domain 补全 agent。你的任务是一次性分析本次任务，不要按单个参数分别处理。\n\n输入信息：\n- 用户需求、route、domain_id\n- planner 输出，包含本次任务的全局计划、产物、param_refs\n- runtime_params，包含已知参数值\n- allowed_params，包含 planner gate 收集到的候选参数观测；它不等同于必须写入 param_values\n- registry，当前全局参数 schema\n- domain，可选；如果提供，允许为该 domain 生成追加型补丁\n\n硬性规则：\n1. 只返回 JSON，不要 markdown，不要解释。\n2. registry_patches 负责生成或补全 config/registry/<namespace>.yaml 中的 schema。param_id 必须是 namespace.name 格式，例如 k8s.cpu_limit、app.health_check_path。\n3. 每个 registry schema 必须包含 short_name、description、question、example、type、project_level、writable、write_back_target、sensitive、aliases。\n4. write_back_target 只能是 none/env/project/route_env/route_project。\n5. sensitive=true 且 writable=true 时必须提供 secret_mode。\n6. domain_patch 只能追加：params.required_append、params.optional_append、llm_domain.flow_append、llm_domain.artifacts_append、llm_domain.generation_rules_append、llm_domain.acceptance_rules_append。\n7. domain_patch 默认禁止删除、覆盖、改名、替换、重排 existing 内容。如果你认为必须删除或替换，把原因写入 destructive_changes，不要把删除动作写进追加字段。\n8. domain_patch 中引用的参数必须也存在于现有 registry 或 registry_patches 中。\n9. 不要把一次性运行值当成 schema 描述；schema 描述参数含义、问题、例子和写回范围。\n10. allowed_params 是事实输入，但你可以基于 user_request/planner_output 推断更合适的 param_id。\n11. 对 allowed_params 中 param_value_write_allowed=true 的项，必须各生成且只生成一个 param_value_mappings 映射，把 candidate_name 映射到最终 registry param_id，后续 Python 会用这个映射写 param_values。\n12. 对 param_value_write_allowed=false 或 scope=runtime_only 的项，可以用于 registry/domain 归并分析，但不要为它生成 param_value_mappings。\n13. param_value_mappings 里的 param_id 必须存在于现有 registry 或 registry_patches。\n\n用户需求：\n{user_request}\n\nroute: {route}\ndomain_id: {domain_id or ""}\n\nplanner_output(JSON)：\n{json.dumps(planner_output, ensure_ascii=False, indent=2)}\n\nruntime_params(JSON)：\n{json.dumps(runtime_params, ensure_ascii=False, indent=2)}\n\nallowed_params(JSON)：\n{json.dumps(allowed_params, ensure_ascii=False, indent=2)}\n\nregistry(JSON)：\n{json.dumps(registry, ensure_ascii=False, indent=2)}\n\ndomain(JSON，可为空)：\n{json.dumps(domain or {}, ensure_ascii=False, indent=2)}\n\n返回格式：\n{{\n  "registry_patches": [\n    {{\n      "param_id": "namespace.param_name",\n      "schema": {{\n        "short_name": "param_name",\n        "description": "参数说明",\n        "question": "向用户询问该参数的问题",\n        "example": "示例值",\n        "type": "string/int/integer/float/bool/boolean/path/url/list/dict",\n        "project_level": true,\n        "writable": true,\n        "write_back_target": "project",\n        "sensitive": false,\n        "aliases": ["别名"]\n      }}\n    }}\n  ],\n  "domain_patch": {{\n    "params": {{\n      "required_append": [],\n      "optional_append": []\n    }},\n    "llm_domain": {{\n      "flow_append": [],\n      "artifacts_append": [{{"path": "relative/path", "purpose": "用途"}}],\n      "generation_rules_append": [],\n      "acceptance_rules_append": {{}}\n    }},\n    "destructive_changes": []\n  }},\n  "param_value_mappings": [\n    {{"candidate_name": "allowed_params 里 param_value_write_allowed=true 的 name", "param_id": "namespace.param_name"}}\n  ]\n}}\n"""


def generate_enrichment_patch(
    *,
    user_request: str,
    route: str,
    domain_id: str | None,
    planner_output: dict[str, Any],
    runtime_params: dict[str, Any],
    allowed_params: list[dict[str, Any]],
    registry: dict[str, Any],
    domain: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from llm import chat

    prompt = build_enrichment_prompt(
        user_request=user_request,
        route=route,
        domain_id=domain_id,
        planner_output=planner_output,
        runtime_params=runtime_params,
        allowed_params=allowed_params,
        registry=registry,
        domain=domain,
    )
    return _load_json_object(chat(prompt))


def apply_enrichment_patch(
    patch: dict[str, Any],
    *,
    domain_id: str | None = None,
    registry_dir: Path = REGISTRY_DIR,
    domain_dir: Path = DOMAIN_DIR,
    param_values_dir: Path = PARAM_VALUES_DIR,
    allowed_params: list[dict[str, Any]] | None = None,
    allow_domain_delete: bool = False,
    overwrite_registry: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    allowed_params = allowed_params or []

    registry, registry_paths, registry_applied = _apply_registry_patches(
        patch,
        registry_dir=registry_dir,
        overwrite_existing=overwrite_registry,
        dry_run=True,
    )
    domain_path, domain_changed, destructive = _apply_domain_patch(
        patch,
        registry,
        domain_id=domain_id,
        domain_dir=domain_dir,
        allow_destructive=allow_domain_delete,
        dry_run=True,
    )
    planned_param_values = _validate_candidate_mappings(
        patch,
        registry,
        allowed_params,
        param_values_dir=param_values_dir,
    )
    param_value_writes = _write_param_values_from_candidates(planned_param_values, dry_run=True)

    status = "requires_confirmation" if destructive and not allow_domain_delete else "applied"
    if status == "applied" and not dry_run:
        registry, registry_paths, registry_applied = _apply_registry_patches(
            patch,
            registry_dir=registry_dir,
            overwrite_existing=overwrite_registry,
            dry_run=False,
        )
        domain_path, domain_changed, destructive = _apply_domain_patch(
            patch,
            registry,
            domain_id=domain_id,
            domain_dir=domain_dir,
            allow_destructive=allow_domain_delete,
            dry_run=False,
        )
        param_value_writes = _write_param_values_from_candidates(planned_param_values, dry_run=False)

    report = {
        "status": status,
        "dry_run": dry_run,
        "registry_paths": registry_paths,
        "registry_applied": registry_applied,
        "domain_path": domain_path,
        "domain_changed": domain_changed,
        "domain_destructive_requests": destructive,
        "param_value_writes": param_value_writes,
    }
    return sanitize_for_log(report)


def run_enrichment(
    *,
    user_request: str,
    route: str,
    domain_id: str | None,
    planner_output: dict[str, Any],
    runtime_params: dict[str, Any],
    allowed_params: list[dict[str, Any]],
    registry: dict[str, Any],
    domain: dict[str, Any] | None = None,
    dry_run: bool = False,
    allow_domain_delete: bool = False,
    overwrite_registry: bool = False,
) -> dict[str, Any]:
    patch = generate_enrichment_patch(
        user_request=user_request,
        route=route,
        domain_id=domain_id,
        planner_output=planner_output,
        runtime_params=runtime_params,
        allowed_params=allowed_params,
        registry=registry,
        domain=domain,
    )
    report = apply_enrichment_patch(
        patch,
        domain_id=domain_id,
        allowed_params=allowed_params,
        allow_domain_delete=allow_domain_delete,
        overwrite_registry=overwrite_registry,
        dry_run=dry_run,
    )
    report["patch"] = sanitize_for_log(patch)
    return report


def _main() -> None:
    parser = argparse.ArgumentParser(description="Generate and apply registry/domain enrichment patches.")
    parser.add_argument("input_json", help="Task JSON containing user_request, route, planner_output, runtime_params, allowed_params, registry, optional domain.")
    parser.add_argument("--domain-id", default="", help="Domain id/route/stem to patch when domain_patch is present.")
    parser.add_argument("--dry-run", action="store_true", help="Generate and validate patch without writing files.")
    parser.add_argument("--allow-domain-delete", action="store_true", help="Allow destructive domain changes requested by the LLM patch.")
    parser.add_argument("--overwrite-registry", action="store_true", help="Allow overwriting non-empty fields in existing registry params.")
    parser.add_argument("--report", default="", help="Optional report path. Defaults to runtime/schema_domain_enricher/latest.json")
    args = parser.parse_args()

    task = read_json(args.input_json, default={})
    if not isinstance(task, dict):
        raise SchemaDomainEnrichmentError("input_json must be an object")
    report = run_enrichment(
        user_request=str(task.get("user_request", "")),
        route=str(task.get("route", "")),
        domain_id=args.domain_id or str(task.get("domain_id", "") or "") or None,
        planner_output=task.get("planner_output", {}) if isinstance(task.get("planner_output", {}), dict) else {},
        runtime_params=task.get("runtime_params", {}) if isinstance(task.get("runtime_params", {}), dict) else {},
        allowed_params=_dict_list(task.get("allowed_params", [])),
        registry=task.get("registry", {}) if isinstance(task.get("registry", {}), dict) else {},
        domain=task.get("domain") if isinstance(task.get("domain"), dict) else None,
        dry_run=args.dry_run,
        allow_domain_delete=args.allow_domain_delete,
        overwrite_registry=args.overwrite_registry,
    )
    report_path = args.report or str(RUNTIME_REPORT_DIR / "latest.json")
    write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
