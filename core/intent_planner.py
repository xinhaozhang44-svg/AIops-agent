from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from core.param_schema import (
    canonical_param_name,
    normalize_params,
    normalize_required_param_details,
)
from core.prompt_compactor import compact_domain_context


PARAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
EXPLICIT_PARAM_RE = re.compile(
    r"(?P<key>[A-Za-z][A-Za-z0-9_]*)\s*(?:=|:|：)\s*(?P<value>[^,，。;\s]+)"
)
SECRET_PARAM_MARKERS = ("password", "passwd", "token", "secret", "credential")


def _find_project_name(user_request: str, project_index: str | None) -> str | None:
    if not project_index:
        return None
    project_dir = Path(project_index)
    if not project_dir.exists():
        project_dir = Path.cwd() / project_index
    if not project_dir.exists():
        return None

    lowered = user_request.lower()
    for path in project_dir.glob("*.yaml"):
        name = path.stem.lower()
        if name in lowered:
            return path.stem
    return None


def _extract_version(user_request: str) -> str | None:
    patterns = [
        r"(?:版本|version|tag)\s*[:：]?\s*([A-Za-z0-9._-]+)",
        r"\bv?(\d+\.\d+(?:\.\d+)?)\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _extract_service_type(user_request: str) -> str | None:
    lowered = user_request.lower()
    if "nodeport" in lowered:
        return "NodePort"
    if "clusterip" in lowered:
        return "ClusterIP"
    if "loadbalancer" in lowered:
        return "LoadBalancer"
    return None


def _extract_path_after_keywords(user_request: str, keywords: list[str]) -> str | None:
    for keyword in keywords:
        pattern = rf"{keyword}\s*[:：]?\s*([/\w.\-]+)"
        match = re.search(pattern, user_request, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _extract_explicit_params(user_request: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for match in EXPLICIT_PARAM_RE.finditer(user_request):
        key = canonical_param_name(match.group("key"))
        value = match.group("value").strip().strip("'\"")
        if PARAM_NAME_RE.match(key) and value:
            params[key] = value
    return params


def _load_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("LLM response is not a JSON object")
    return data


def _normalize_required_param(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    name = canonical_param_name(item.get("name", ""))
    description = str(item.get("description", "")).strip()
    example = str(item.get("example", "")).strip()
    missing_reason = str(item.get("missing_reason", "")).strip()
    source = str(item.get("source", "")).strip() or "new"
    availability_hint = str(item.get("availability_hint", "")).strip() or "missing_user_input"
    if not PARAM_NAME_RE.match(name):
        return None
    if not description:
        description = name
    return {
        "name": name,
        "description": description,
        "example": example,
        "missing_reason": missing_reason,
        "source": source,
        "availability_hint": availability_hint,
    }


def _validate_required_params(payload: dict[str, Any]) -> list[dict[str, str]]:
    raw_params = payload.get("required_params")
    if not isinstance(raw_params, list):
        raise ValueError("required_params must be a list")

    params: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_params:
        normalized = _normalize_required_param(item)
        if not normalized or normalized["name"] in seen:
            continue
        params.append(normalized)
        seen.add(normalized["name"])

    return normalize_required_param_details(params)


def _validate_extracted_params(payload: dict[str, Any]) -> dict[str, Any]:
    raw_params = payload.get("extracted_params", {})
    if raw_params is None:
        return {}
    if not isinstance(raw_params, dict):
        raise ValueError("extracted_params must be an object")

    params: dict[str, Any] = {}
    for raw_name, value in raw_params.items():
        name = canonical_param_name(raw_name)
        if not PARAM_NAME_RE.match(name):
            continue
        if value is None or value == "":
            continue
        params[name] = value
    return normalize_params(params)


def _filter_policy_blocked_required_params(
    required_param_details: list[dict[str, Any]],
    domain_context: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    default_policy = (domain_context or {}).get("default_policy", {})
    credential_policy = ""
    if isinstance(default_policy, dict):
        credential_policy = str(default_policy.get("credential_policy", "")).strip()
    if credential_policy != "never_inline_secrets":
        return required_param_details
    return [
        item
        for item in required_param_details
        if not any(marker in str(item.get("name", "")).lower() for marker in SECRET_PARAM_MARKERS)
    ]


def _load_available_params(route_decision: dict[str, Any]) -> dict[str, Any]:
    """Load the parameter indexes shown to intent_planner.

    environment_list is an index document. user_list stores user-converged
    parameters. Actual values are still resolved later by param_resolver.
    """
    from core.io_utils import read_yaml

    result: dict[str, Any] = {}

    env_index_path = route_decision.get("environment_index", "")
    if env_index_path:
        env_index = read_yaml(env_index_path, default={})
        result["environment_list"] = env_index
        raw_profiles = env_index.get("profiles", {}) if isinstance(env_index, dict) else {}
        if isinstance(raw_profiles, dict):
            for name, spec in raw_profiles.items():
                path = spec.get("path") if isinstance(spec, dict) else spec
                if name == "user" and path:
                    result["user_list"] = read_yaml(path, default={})
                    break

    if route_decision.get("route") == "cicd":
        project_index = route_decision.get("project_index")
        if project_index:
            project_dir = Path(project_index)
            if not project_dir.exists():
                project_dir = Path.cwd() / project_index
            if project_dir.exists():
                projects: dict[str, Any] = {}
                for p in project_dir.glob("*.yaml"):
                    projects[p.stem] = read_yaml(p, default={})
                result["project_profiles"] = projects

    return result


def _llm_plan_required_params(
    user_request: str,
    route: str,
    route_decision: dict[str, Any],
    domain_context: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    return _llm_interpret_requirement(
        user_request=user_request,
        route=route,
        route_decision=route_decision,
        domain_context=domain_context,
    )["required_param_details"]


def _default_requirement_directives(
    route: str,
    domain_context: dict[str, Any] | None,
    user_request: str = "",
) -> dict[str, Any]:
    if route != "cicd" or not domain_context:
        return {
            "domain_id": (domain_context or {}).get("domain_id", ""),
            "operation": "",
            "selected_capabilities": [],
            "selected_flow": [],
            "selected_artifact_recipe": "",
            "assumptions": [],
        }

    recipes = domain_context.get("artifact_recipes", {})
    domain_id = str(domain_context.get("domain_id") or domain_context.get("id") or "cicd/pipeline")
    if domain_id == "cicd/pipeline":
        lowered = user_request.lower()
        wants_k8s = any(marker in lowered for marker in ["k8s", "kubernetes", "部署", "发布", "deploy"])
        recipe_name = "jenkins_maven_harbor_k8s" if wants_k8s else "jenkins_maven_harbor"
    elif isinstance(recipes, dict) and len(recipes) == 1:
        recipe_name = next(iter(recipes))
    else:
        recipe_name = ""
    recipe = recipes.get(recipe_name, {}) if isinstance(recipes, dict) and recipe_name else {}
    operations = domain_context.get("operations", {})
    operation_name = "pipeline_generate"
    if domain_id != "cicd/pipeline" and isinstance(operations, dict) and operations:
        operation_name = str(next(iter(operations)))
    return {
        "domain_id": domain_id,
        "operation": operation_name,
        "selected_capabilities": [
            str(item)
            for item in recipe.get("capabilities", [])
            if str(item).strip()
        ] if isinstance(recipe, dict) else [],
        "selected_flow": [
            str(item)
            for item in recipe.get("flow", [])
            if str(item).strip()
        ] if isinstance(recipe, dict) else [],
        "selected_artifact_recipe": recipe_name,
        "assumptions": [
            "CI/CD artifacts are generated as dry-run preview output unless execution is explicitly requested.",
            "Credentials must be referenced by credentialsId and must not be inlined as plaintext secrets.",
        ],
    }


def _normalize_requirement_directives(
    data: dict[str, Any],
    route: str,
    domain_context: dict[str, Any] | None,
    user_request: str,
) -> dict[str, Any]:
    defaults = _default_requirement_directives(route, domain_context, user_request)

    def string_list(name: str) -> list[str]:
        value = data.get(name)
        if not isinstance(value, list):
            return defaults[name]
        result = [str(item).strip() for item in value if str(item).strip()]
        return result or defaults[name]

    selected_recipe = str(data.get("selected_artifact_recipe", "")).strip()
    return {
        "domain_id": str(data.get("domain_id") or defaults["domain_id"]),
        "operation": str(data.get("operation") or defaults["operation"]),
        "selected_capabilities": string_list("selected_capabilities"),
        "selected_flow": string_list("selected_flow"),
        "selected_artifact_recipe": selected_recipe or defaults["selected_artifact_recipe"],
        "assumptions": string_list("assumptions"),
    }


def _llm_interpret_requirement(
    user_request: str,
    route: str,
    route_decision: dict[str, Any],
    domain_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from llm import chat

    available_params = _load_available_params(route_decision)
    available_params_str = json.dumps(available_params, ensure_ascii=False, indent=2)
    domain_context_str = json.dumps(compact_domain_context(domain_context or {}), ensure_ascii=False, indent=2)

    prompt = f"""你是一个DevOps运维专家。用户想完成以下任务：

{user_request}

任务路由是：{route}

以下是系统中已有的参数索引信息：
{available_params_str}

以下是可选的领域能力地图(domain/skill map)。它用于约束你选择本次任务需要的流程、能力节点、产物配方和参数，不代表每次都要全部使用：
{domain_context_str}

请规划完成这个任务需要收集哪些参数。

要求：
1. 只列出真正必要的参数，不要冗余
2. environment_list.profiles.*.params 和 user_list.params 只是候选参数来源，不是必须使用的事实
3. 必须先判断 user_list.params 中每个历史参数是否与当前用户需求语义相关；不相关的历史参数必须忽略，不能列入 required_params
4. user_list 可能来自旧任务，会包含 MySQL、日志、备份、路径等历史配置；只有当当前任务明确需要同一类对象、同一类路径、同一类账号或同一类版本时才能复用
5. 不要因为 user_list 中存在某个参数就把它加入当前任务；不要为了复用 user_list 而把任务规划偏向旧场景
6. 对通用参数（如 source_path、output_path、retention_days），必须结合当前任务语义判断：如果当前任务不是文件/日志/备份/输入输出路径类任务，不要把 source_path 作为必需参数
7. 对 code_generation 任务，script_goal 通常已经由用户原始需求提供，不要再把 script_goal 规划为缺失参数
8. 如果已有且相关的参数名能表达需求，优先使用已有参数名；如果任务确实需要索引中没有的新参数，可以创建新参数，但 source 必须标记为 "new"
9. 每个参数必须包含：name、source、description、missing_reason、example、availability_hint
10. description 必须用中文解释这个参数是什么
11. missing_reason 必须用中文解释为什么完成该任务需要这个参数
12. availability_hint 只能作为规划提示，不能假装已经完成真实取值；可选值为 available_from_environment、available_from_user_list、missing_user_input、new_param
13. 如果选择 source="user_list"，missing_reason 必须说明为什么该历史参数与当前用户需求相关
14. 如果不选择 user_list 中的历史参数，不需要在返回 JSON 中解释；直接忽略即可
15. 如果提供了领域能力地图，你还要根据用户需求选择 operation、selected_capabilities、selected_flow、selected_artifact_recipe；不要把 skill_map 中的能力全量照抄，只选择本次需要的
16. 如果领域能力地图中没有覆盖当前新需求，允许创建 source="new" 的新参数，并在 missing_reason 中说明原因
17. extracted_params 只提取用户原始需求中明确给出的参数值，不要从环境画像、默认值或你的假设中填值
18. extracted_params 的 key 必须使用 required_params 中的参数名或已有参数索引中的参数名；如果用户没有明确给出某个值，不要写入 extracted_params
19. 返回JSON格式，不要有任何其他内容

返回格式：
{{
  "domain_id": "领域ID或空",
  "operation": "本次任务类型，例如 pipeline_generate",
  "selected_capabilities": ["命中的能力节点，例如 jenkins.jenkinsfile_generation"],
  "selected_flow": ["本次需要的流程节点，例如 checkout/build/test"],
  "selected_artifact_recipe": "选中的产物配方或空",
  "assumptions": ["重要默认假设"],
  "extracted_params": {{
    "参数名": "从用户原始需求中明确抽取到的参数值"
  }},
  "required_params": [
    {{
      "name": "参数名",
      "source": "environment.gitlab / user_list / new",
      "description": "这个参数是什么，用于什么",
      "missing_reason": "为什么完成任务需要这个参数",
      "example": "示例值",
      "availability_hint": "missing_user_input"
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    required_param_details = _validate_required_params(data)
    extracted_params = _validate_extracted_params(data)
    directives = _normalize_requirement_directives(data, route, domain_context, user_request)
    return {
        **directives,
        "required_param_details": required_param_details,
        "extracted_params": extracted_params,
    }


def _hardcoded_required_param_details(route: str) -> list[dict[str, str]]:
    if route == "cicd":
        return [
            {"name": "action_type", "description": "流水线动作类型", "example": "cicd_deploy"},
            {"name": "project_name", "description": "项目名", "example": "xzs"},
            {"name": "branch", "description": "Git 分支", "example": "main"},
            {"name": "build_method", "description": "构建方式", "example": "maven"},
            {"name": "image_name", "description": "镜像名", "example": "xzs"},
            {"name": "image_tag", "description": "镜像 tag 或版本号", "example": "1.0"},
            {"name": "namespace", "description": "Kubernetes namespace", "example": "default"},
            {"name": "service_type", "description": "Service 类型", "example": "ClusterIP"},
            {"name": "container_port", "description": "容器服务端口", "example": "8080"},
        ]
    if route == "code_generation":
        return [
            {"name": "action_type", "description": "脚本生成动作类型", "example": "script_generate"},
            {"name": "script_goal", "description": "脚本目标", "example": "清理 nginx 日志"},
            {"name": "script_language", "description": "脚本语言", "example": "bash"},
            {"name": "target_os", "description": "目标操作系统", "example": "linux"},
            {"name": "output_path", "description": "输出或备份路径", "example": "runtime/backups"},
        ]
    return [
        {"name": "action_type", "description": "系统运维动作类型", "example": "diagnosis"},
        {"name": "target_name", "description": "运维目标名称", "example": "mysql"},
        {"name": "namespace", "description": "Kubernetes namespace", "example": "default"},
        {"name": "allowed_tools", "description": "允许使用的工具列表", "example": "kubectl,journalctl,systemctl"},
    ]


def _hardcoded_required_params(route: str) -> list[str]:
    return [item["name"] for item in _hardcoded_required_param_details(route)]


def plan_intent(
    user_request: str,
    route_decision: dict[str, Any],
    coarse_plan: dict[str, Any],
    domain_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    route = route_decision["route"]
    known: dict[str, Any] = {
        "action_type": route_decision["operation"],
    }
    known.update(_extract_explicit_params(user_request))
    if os.getenv("AIOPS_ALLOW_PLANNER_FALLBACK", "").lower() in {"1", "true", "yes"}:
        try:
            requirement = _llm_interpret_requirement(user_request, route, route_decision, domain_context)
        except Exception:
            requirement = {
                **_default_requirement_directives(route, domain_context, user_request),
                "required_param_details": _hardcoded_required_param_details(route),
                "extracted_params": {},
            }
    else:
        requirement = _llm_interpret_requirement(user_request, route, route_decision, domain_context)
    required_param_details = normalize_required_param_details(requirement["required_param_details"])
    required_param_details = _filter_policy_blocked_required_params(required_param_details, domain_context)
    required = [item["name"] for item in required_param_details]
    known.update(normalize_params(requirement.get("extracted_params", {})))

    if route == "cicd":
        project_name = _find_project_name(user_request, route_decision.get("project_index"))
        if project_name:
            known["project_name"] = project_name
        version = _extract_version(user_request)
        if version:
            known["image_tag"] = version
            known["version"] = version
        service_type = _extract_service_type(user_request)
        if service_type:
            known["service_type"] = service_type
    elif route == "code_generation":
        known["script_goal"] = user_request
        lowered = user_request.lower()
        if "python" in lowered:
            known["script_language"] = "python"
        elif "shell" in lowered or "bash" in lowered or "备份" in user_request:
            known["script_language"] = "bash"
        if "syslog" in lowered:
            known["source_path"] = "/var/log/syslog"
            known["output_path"] = "runtime/backups/syslog"
        source_path = _extract_path_after_keywords(user_request, ["source", "src", "源路径", "来源"])
        output_path = _extract_path_after_keywords(user_request, ["output", "dest", "dst", "输出", "备份到"])
        if source_path:
            known["source_path"] = source_path
        if output_path:
            known["output_path"] = output_path
    else:
        project_name = _find_project_name(user_request, "config/cicd/project")
        lowered = user_request.lower()
        if "harbor" in lowered:
            known["target_name"] = "harbor"
        elif project_name:
            known["target_name"] = project_name
        else:
            known["target_name"] = user_request
        if "pod" in lowered:
            known["target_kind"] = "pod"

    known = normalize_params(known)
    missing = [name for name in required if not known.get(name)]
    return {
        "route": route,
        "operation": requirement.get("operation") or route_decision["operation"],
        "domain_id": requirement.get("domain_id", ""),
        "selected_capabilities": requirement.get("selected_capabilities", []),
        "selected_flow": requirement.get("selected_flow", []),
        "selected_artifact_recipe": requirement.get("selected_artifact_recipe", ""),
        "assumptions": requirement.get("assumptions", []),
        "coarse_plan": coarse_plan,
        "required_params": required,
        "required_param_details": required_param_details,
        "known_params": known,
        "missing_params": missing,
    }
