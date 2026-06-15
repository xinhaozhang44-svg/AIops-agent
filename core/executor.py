from __future__ import annotations

import json
import re
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.io_utils import read_json, write_json, write_text
from core.prompt_compactor import (
    build_artifact_manifest,
    compact_artifact_plan,
    compact_domain_context,
    compact_planned_steps,
    compact_previous_artifacts,
    preview_text,
)


def _registry_host(url: str | None) -> str:
    if not url:
        return "{{ harbor_registry }}"
    parsed = urlparse(url if "://" in url else f"//{url}")
    return parsed.netloc or parsed.path


def _harbor_registry(params: dict[str, Any]) -> str:
    registry = params.get("harbor_registry")
    if registry:
        return _registry_host(str(registry))
    return _registry_host(params.get("harbor_url"))


def _git_http_url(params: dict[str, Any]) -> str:
    if params.get("git_url"):
        return str(params["git_url"])
    gitlab_url = str(params.get("gitlab_url", "")).rstrip("/")
    project_path = str(params.get("git_project_path", "")).strip("/")
    if not gitlab_url or not project_path:
        return "{{ git_url }}"
    return f"{gitlab_url}/{project_path}.git"


def _render_template(raw: str, params: dict[str, Any]) -> str:
    rendered = raw
    for key, value in params.items():
        rendered = rendered.replace("{{ " + key + " }}", str(value))
    return rendered


def _render_steps(steps: dict[str, Any], params: dict[str, Any]) -> list[str]:
    return [
        _render_template(str(step), params)
        for step in steps.get("steps", [])
    ]


def _planner_snapshot(steps: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in steps.items()
        if key not in {"previous_artifacts"}
    }


def _load_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    without_line_comments = "\n".join(
        line for line in cleaned.splitlines()
        if not line.lstrip().startswith("//")
    )
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            try:
                from llm import last_raw_output_path

                raw_path = last_raw_output_path()
            except Exception:
                raw_path = ""
            raise ValueError(f"LLM JSON parse failed; raw_output={raw_path or '<unavailable>'}")
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            try:
                repaired_start = without_line_comments.find("{")
                repaired_end = without_line_comments.rfind("}")
                if repaired_start < 0 or repaired_end <= repaired_start:
                    raise
                data = json.loads(without_line_comments[repaired_start : repaired_end + 1])
            except json.JSONDecodeError:
                try:
                    from llm import last_raw_output_path

                    raw_path = last_raw_output_path()
                except Exception:
                    raw_path = ""
                raise ValueError(f"LLM JSON parse failed; raw_output={raw_path or '<unavailable>'}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("LLM response is not a JSON object")
    return data


def _safe_artifact_name(name: str) -> str | None:
    path = Path(name.strip())
    if path.is_absolute() or ".." in path.parts or not path.name:
        return None
    return str(path)


def _image_ref(params: dict[str, Any]) -> str:
    registry = _harbor_registry(params)
    project = params.get("harbor_project")
    image_name = params.get("image_name", "{{ image_name }}")
    image_tag = params.get("image_tag", "{{ image_tag }}")
    if project:
        return f"{registry}/{project}/{image_name}:{image_tag}"
    return f"{registry}/{image_name}:{image_tag}"


def _indent(raw: str, spaces: int = 12) -> str:
    prefix = " " * spaces
    return "\n".join(f"{prefix}{line}" if line else "" for line in raw.splitlines())


def _build_command(params: dict[str, Any]) -> str:
    build_method = params.get("build_method", "maven")
    if build_method == "maven":
        pom_path = params.get("pom_path")
        if pom_path:
            return f"mvn -B -DskipTests -f {pom_path} package"
        return "mvn -B -DskipTests package"
    if build_method == "docker":
        return "docker build -t ${IMAGE_REF} ."
    if build_method == "fastapi":
        return "python -m compileall ."
    return f"echo 'unsupported build method: {build_method}' && exit 1"


def _render_jenkinsfile(params: dict[str, Any]) -> str:
    image_ref = _image_ref(params)
    git_url = _git_http_url(params)
    branch = params.get("branch", "main")
    gitlab_credentials_id = params.get("gitlab_credentials_id", "")
    harbor_credentials_id = params.get("harbor_credentials_id", "")
    build_command = _build_command(params)

    checkout = (
        "checkout([$class: 'GitSCM', "
        f"branches: [[name: '*/{branch}']], "
        f"userRemoteConfigs: [[url: '{git_url}', credentialsId: '{gitlab_credentials_id}']]])"
    )

    return "\n".join([
        "pipeline {",
        "  agent any",
        "  options {",
        "    timestamps()",
        "    disableConcurrentBuilds()",
        "  }",
        "  parameters {",
        "    booleanParam(name: 'APPLY_CHANGES', defaultValue: false, description: 'false runs dry-run only; true enables the manual approval and real apply stages')",
        "  }",
        "  environment {",
        f"    IMAGE_REF = '{image_ref}'",
        f"    KUBE_NAMESPACE = '{params.get('namespace', 'default')}'",
        "  }",
        "  stages {",
        "    stage('Checkout') {",
        "      steps {",
        f"        script {{ {checkout} }}",
        "      }",
        "    }",
        "    stage('Build') {",
        "      steps {",
        f"        sh '''\n{_indent(build_command)}\n        '''",
        "      }",
        "    }",
        "    stage('Image') {",
        "      steps {",
        f"        withCredentials([usernamePassword(credentialsId: '{harbor_credentials_id}', usernameVariable: 'HARBOR_USER', passwordVariable: 'HARBOR_PASS')]) {{",
        "          sh '''",
        f"            docker login {_harbor_registry(params)} -u \"$HARBOR_USER\" -p \"$HARBOR_PASS\"",
        "            docker build -t \"$IMAGE_REF\" .",
        "            docker push \"$IMAGE_REF\"",
        "          '''",
        "        }",
        "      }",
        "    }",
        "    stage('Deploy Dry Run') {",
        "      steps {",
        "        sh '''",
        "          kubectl apply --dry-run=server -n \"$KUBE_NAMESPACE\" -f deployment.yaml",
        "          kubectl apply --dry-run=server -n \"$KUBE_NAMESPACE\" -f service.yaml",
        "        '''",
        "      }",
        "    }",
        "    stage('Manual Approval') {",
        "      when {",
        "        expression { return params.APPLY_CHANGES }",
        "      }",
        "      steps {",
        "        input message: 'Confirm real Kubernetes deployment?', ok: 'Apply'",
        "      }",
        "    }",
        "    stage('Deploy Apply') {",
        "      when {",
        "        expression { return params.APPLY_CHANGES }",
        "      }",
        "      steps {",
        "        sh '''",
        "          kubectl apply -n \"$KUBE_NAMESPACE\" -f deployment.yaml",
        "          kubectl apply -n \"$KUBE_NAMESPACE\" -f service.yaml",
        f"          kubectl rollout status deployment/{params.get('project_name', '{{ project_name }}')} -n \"$KUBE_NAMESPACE\" --timeout=180s",
        "        '''",
        "      }",
        "    }",
        "  }",
        "}",
    ])


def _render_deployment(params: dict[str, Any]) -> str:
    name = params.get("project_name", "{{ project_name }}")
    port = params.get("container_port", "{{ container_port }}")
    replicas = params.get("replicas", 1)
    image_ref = _image_ref(params)

    return "\n".join([
        "apiVersion: apps/v1",
        "kind: Deployment",
        "metadata:",
        f"  name: {name}",
        "spec:",
        f"  replicas: {replicas}",
        "  selector:",
        "    matchLabels:",
        f"      app: {name}",
        "  template:",
        "    metadata:",
        "      labels:",
        f"        app: {name}",
        "    spec:",
        "      containers:",
        f"        - name: {name}",
        f"          image: {image_ref}",
        "          imagePullPolicy: IfNotPresent",
        "          ports:",
        f"            - containerPort: {port}",
    ])


def _render_service(params: dict[str, Any]) -> str:
    service_type = params.get("service_type", "ClusterIP")
    service_lines = [
        "apiVersion: v1",
        "kind: Service",
        "metadata:",
        f"  name: {params.get('project_name', '{{ project_name }}')}",
        "spec:",
        f"  type: {service_type}",
        "  selector:",
        f"    app: {params.get('project_name', '{{ project_name }}')}",
        "  ports:",
        "    - name: http",
        "      port: 80",
        f"      targetPort: {params.get('container_port', '{{ container_port }}')}",
    ]
    if service_type == "NodePort" and params.get("node_port"):
        service_lines.append(f"      nodePort: {params['node_port']}")
    return "\n".join(service_lines)


def _code_generation_output_dir() -> Path:
    return Path("output") / f"code_generation-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _write_generated_files(generated_files: dict[str, str], base: Path | None = None) -> list[str]:
    written: list[str] = []
    target_base = base or Path("runtime/artifacts")
    for name, content in generated_files.items():
        path = target_base / name
        write_text(path, content + "\n")
        written.append(str(path))
    return written


def _cicd_artifacts(params: dict[str, Any], steps: dict[str, Any]) -> dict[str, Any]:
    generated_files = {
        "Jenkinsfile": _render_jenkinsfile(params),
        "deployment.yaml": _render_deployment(params),
        "service.yaml": _render_service(params),
    }
    written_files = _write_generated_files(generated_files)
    artifact_manifest = build_artifact_manifest(generated_files)

    return {
        "kind": "cicd_preview",
        "image_ref": _image_ref(params),
        "generated_files": generated_files,
        "artifact_manifest": artifact_manifest,
        "written_files": written_files,
        "steps": _render_steps(steps, params),
        "planner_output": _planner_snapshot(steps),
    }


def _script_artifacts(params: dict[str, Any], steps: dict[str, Any]) -> dict[str, Any]:
    if not _should_use_builtin_script_renderer(params):
        artifact_plan = steps.get("artifact_plan")
        if isinstance(artifact_plan, dict):
            generated = _llm_code_generation_artifacts(
                params,
                steps,
                artifact_plan,
                steps.get("repair_feedback", []),
                steps.get("previous_artifacts", []),
            )
        else:
            generated = _llm_code_generation_bundle_artifacts(
                params,
                steps,
                steps.get("repair_feedback", []),
                steps.get("previous_artifacts", []),
            )
        if generated:
            output_dir = _code_generation_output_dir()
            generated_files = generated["generated_files"]
            written_files = _write_generated_files(generated_files, output_dir)
            return {
                "kind": "code_generation_preview",
                "generation_status": generated.get("generation_status", "generated"),
                "generation_error": generated.get("generation_error", ""),
                "image_ref": _image_ref(params) if steps.get("route") == "cicd" or steps.get("domain_id", "").startswith("cicd/") else None,
                "script_language": params.get("script_language", "bash"),
                "source_path": params.get("source_path"),
                "output_path": params.get("output_path"),
                "output_dir": str(output_dir),
                "generated_files": generated_files,
                "artifact_manifest": generated.get("artifact_manifest") or build_artifact_manifest(
                    generated_files,
                    artifact_plan,
                    generated.get("param_bindings", []),
                    generated.get("compliance", []),
                    generated.get("notes", []),
                ),
                "written_files": written_files,
                "notes": generated.get("notes", []),
                "param_bindings": generated.get("param_bindings", []),
                "compliance": generated.get("compliance", []),
                "artifact_plan": artifact_plan,
                "steps": _render_steps(steps, params),
                "planner_output": _planner_snapshot(steps),
            }

    language = params.get("script_language", "bash")
    source_path = params.get("source_path", "/var/log/syslog")
    output_path = params.get("output_path", "runtime/backups/syslog")
    retention_days = params.get("retention_days", 7)
    if language == "python":
        script = "\n".join([
            "#!/usr/bin/env python3",
            "from __future__ import annotations",
            "",
            "import gzip",
            "import hashlib",
            "import shutil",
            "from datetime import datetime",
            "from pathlib import Path",
            "",
            f"SOURCE = Path({source_path!r})",
            f"OUTPUT_DIR = Path({output_path!r})",
            "",
            "OUTPUT_DIR.mkdir(parents=True, exist_ok=True)",
            "stamp = datetime.now().strftime('%Y%m%d%H%M%S')",
            "target = OUTPUT_DIR / f'{SOURCE.name}.{stamp}.gz'",
            "with SOURCE.open('rb') as src, gzip.open(target, 'wb') as dst:",
            "    shutil.copyfileobj(src, dst)",
            "digest = hashlib.sha256(target.read_bytes()).hexdigest()",
            "print(f'backup={target}')",
            "print(f'sha256={digest}')",
        ])
        filename = "backup_syslog.py"
    else:
        script = "\n".join([
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"SOURCE={source_path!r}",
            f"OUTPUT_DIR={output_path!r}",
            f"RETENTION_DAYS={retention_days!r}",
            "mkdir -p \"$OUTPUT_DIR\"",
            "test -r \"$SOURCE\"",
            "STAMP=\"$(date +%Y%m%d%H%M%S)\"",
            "TARGET=\"$OUTPUT_DIR/$(basename \"$SOURCE\").$STAMP.gz\"",
            "gzip -c \"$SOURCE\" > \"$TARGET\"",
            "sha256sum \"$TARGET\" > \"$TARGET.sha256\"",
            "find \"$OUTPUT_DIR\" -name \"$(basename \"$SOURCE\").*.gz\" -mtime +\"$RETENTION_DAYS\" -print -delete",
            "echo \"backup=$TARGET\"",
            "echo \"sha256_file=$TARGET.sha256\"",
        ])
        filename = "backup_syslog.sh"
    generated_files = {filename: script}
    output_dir = _code_generation_output_dir()
    written_files = _write_generated_files(generated_files, output_dir)
    artifact_manifest = build_artifact_manifest(generated_files)
    return {
        "kind": "script_preview",
        "generation_status": "generated",
        "generation_error": "",
        "script_language": language,
        "source_path": source_path,
        "output_path": output_path,
        "output_dir": str(output_dir),
        "generated_files": generated_files,
        "artifact_manifest": artifact_manifest,
        "written_files": written_files,
        "steps": _render_steps(steps, params),
        "planner_output": _planner_snapshot(steps),
    }


def _generic_code_generation_artifacts(
    params: dict[str, Any],
    steps: dict[str, Any],
    error: Exception,
) -> dict[str, Any]:
    error_message = f"{type(error).__name__}: {error}"
    generated_files = {
        "README.md": "\n".join([
            "# Generated Code Plan",
            "",
            "LLM code generation was unavailable, so this fallback records the task inputs for review.",
            "",
            "## Generation Error",
            "",
            error_message,
            "",
            "## User Goal",
            "",
            str(params.get("script_goal", "")),
            "",
            "## Planned Steps",
            "",
            *[f"- {step}" for step in _render_steps(steps, params)],
            "",
            "## Parameters",
            "",
            "```json",
            json.dumps(params, ensure_ascii=False, indent=2),
            "```",
        ]),
        "params.json": json.dumps(params, ensure_ascii=False, indent=2),
    }
    return {
        "generation_status": "fallback",
        "generation_error": error_message,
        "generated_files": generated_files,
        "artifact_manifest": build_artifact_manifest(generated_files),
        "notes": ["LLM 生成不可用，本次仅生成诊断性参数和计划快照，不能视为有效代码产物。"],
    }


def _should_use_builtin_script_renderer(params: dict[str, Any]) -> bool:
    goal = str(params.get("script_goal", "")).lower()
    return "syslog" in goal


def _normalize_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [
        item for item in value
        if isinstance(item, dict)
    ]


def _cicd_generation_contract(steps: dict[str, Any]) -> dict[str, Any]:
    domain_context = steps.get("domain_context", {})
    if not isinstance(domain_context, dict):
        return {}
    if steps.get("route") != "cicd" and not str(steps.get("domain_id", "")).startswith("cicd/"):
        return {}

    recipe_name = str(steps.get("selected_artifact_recipe", ""))
    recipes = domain_context.get("artifact_recipes", {})
    selected_recipe = recipes.get(recipe_name, {}) if isinstance(recipes, dict) and recipe_name else {}
    return {
        "enterprise_flow": domain_context.get("enterprise_flow", {}),
        "artifact_contract": domain_context.get("artifact_contract", {}),
        "acceptance_rules": domain_context.get("acceptance_rules", {}),
        "selected_recipe": selected_recipe if isinstance(selected_recipe, dict) else {},
        "generation_rules": [
            "Generate auditable files, not prose-only compliance.",
            "For CICD large workloads, honor the artifact plan and keep Jenkinsfile, Dockerfile, k8s manifests, validation scripts, deploy scripts, rollback script, and README as separate artifacts when planned.",
            "Dry-run scripts must use non-mutating validation commands such as kubectl apply --dry-run=server and kubectl diff.",
            "For Jenkins pipelines, default APPLY_CHANGES=false must stop after dry-run/diff. A real apply stage must require both params.APPLY_CHANGES == true and Jenkins input approval before mutating commands.",
            "Do not put Jenkins input approval under !params.APPLY_CHANGES; APPLY_CHANGES is an apply-mode gate, not the approval itself.",
            "Real deploy commands in non-Jenkins scripts must be behind an explicit apply-only/manual boundary and must not run during dry-run.",
            "Deployment and Service manifests must not set metadata.namespace; deploy scripts or Jenkins must supply namespace with kubectl -n from the converged namespace parameter.",
            "Use harbor_url only as the Harbor HTTP service URL for UI/API/probes. Use harbor_registry for docker login, image tags, docker build/push/pull, and Kubernetes image fields; Docker image references must never include http:// or https://.",
            "Jenkinsfile must call executable validation/deploy/rollback scripts when those scripts are generated.",
            "Image tag validation must be an executable script or Jenkins stage called before docker build and docker push.",
            "Rollback must include verification after rollback, not only kubectl rollout undo.",
            "README must describe the files and manual confirmations, but README text alone does not satisfy executable CICD stages.",
        ],
    }


def _artifact_context_preview(generated_files: dict[str, str]) -> list[dict[str, str]]:
    return [
        {
            "path": path,
            "preview": content[:1200],
        }
        for path, content in generated_files.items()
    ]


def _latest_previous_generated_files(previous_artifacts: list[dict[str, Any]]) -> dict[str, str]:
    for item in reversed(previous_artifacts):
        raw = item.get("generated_files")
        if isinstance(raw, dict):
            return {
                str(path): str(content)
                for path, content in raw.items()
                if str(path).strip() and isinstance(content, str)
            }
    return {}


def _select_params(params: dict[str, Any], names: list[str]) -> dict[str, Any]:
    if not names:
        return dict(params)
    return {name: params[name] for name in names if name in params}


def _dependency_artifacts(generated_files: dict[str, str], dependency_paths: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for path in dependency_paths:
        content = generated_files.get(path)
        if not isinstance(content, str):
            continue
        result[path] = {
            "chars": len(content),
            "lines": len(content.splitlines()),
            "preview": preview_text(content, 1200),
        }
    return result


def _llm_execute_batch(
    *,
    user_request: str,
    batch: dict[str, Any],
    artifact_specs: list[dict[str, Any]],
    params: dict[str, Any],
    dependency_artifacts: dict[str, dict[str, Any]],
    feedback: list[dict[str, Any]],
    previous_outputs: dict[str, str],
) -> dict[str, Any]:
    from llm import chat

    prompt = f"""你是一个 DevOps executor。你只负责根据 planner 已经确定的 batch spec 生成本批真实可审核产物，不重新规划。

用户需求：
{user_request}

当前 batch(JSON)：
{json.dumps(batch, ensure_ascii=False, indent=2)}

当前 batch artifact specs(JSON)：
{json.dumps(artifact_specs, ensure_ascii=False, indent=2)}

本批可用真实参数(JSON)：
{json.dumps(params, ensure_ascii=False, indent=2)}

依赖产物摘要(JSON)：
{json.dumps(dependency_artifacts, ensure_ascii=False, indent=2)}

本批上一版输出(JSON，仅修复轮可能存在)：
{json.dumps({path: preview_text(content, 2000) for path, content in previous_outputs.items()}, ensure_ascii=False, indent=2)}

修复反馈(JSON)：
{json.dumps(feedback, ensure_ascii=False, indent=2)}

要求：
1. 只生成当前 artifact specs 中列出的文件，不要额外生成其它文件
2. 文件路径必须与 artifact specs.path 完全一致
3. params 中的非空值都是已收敛事实；当前文件需要某个参数时，必须写入该参数的真实字面值或确定配置
4. 已知参数不能降级成模板变量或环境变量默认值，禁止留下 {{{{ param }}}}、${{PARAM}}、${{PARAM:-value}}、${{PARAM-value}} 这类占位或 fallback
5. 只有不在 params 中、且确实只能运行时决定的值才可以保留变量；必须显式 require_var/报错退出，不能提供自造默认值
6. Jenkins 运行时控制参数可以保留，例如 APPLY_CHANGES；如果 IMAGE_TAG 已在 params 中有值，也必须实体化
7. 不能硬编码密码、token、kubeconfig 明文；只能引用 credentialsId
8. Kubernetes manifest 不要写 metadata.namespace；namespace 由 Jenkins/kubectl -n 传入
9. shell 脚本必须包含 set -euo pipefail
10. 返回严格 JSON，不要有任何其它内容；JSON 中禁止 // 注释、尾随逗号、Markdown 代码块
11. 如果 current batch JSON 中存在 domain_template_contract，必须按 artifact_templates 填参数生成文件，不得自由重写发布架构；缺失 deployment_name 时用 project_name，缺失 service_name 时用 project_name + "-svc"
12. 如果 current batch JSON 中存在 planner_param_instructions，它是用户用 ### 输入的自然语言约束，不是参数值；必须按其语义调整产物，例如用户说明某个参数不需要时，不要伪造该参数值

返回格式：
{{
  "files": [
    {{"path": "artifact specs 中的路径", "content": "完整文件内容"}}
  ],
  "notes": ["本批生成说明"],
  "param_bindings": [
    {{"param": "参数名", "value": "实际写入值", "files": ["文件路径"], "reason": "用途"}}
  ],
  "compliance": [
    {{"requirement": "满足的要求", "satisfied_by": ["文件路径"], "evidence": "证据", "status": "satisfied/partial/missing"}}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise ValueError("executor batch response files must be a list")
    expected_paths = {str(item.get("path")) for item in artifact_specs if item.get("path")}
    generated_files: dict[str, str] = {}
    for item in raw_files:
        if not isinstance(item, dict):
            continue
        path = _safe_artifact_name(str(item.get("path", "")))
        content = item.get("content")
        if path in expected_paths and isinstance(content, str) and content.strip():
            generated_files[path] = content.rstrip()
    missing = sorted(expected_paths - set(generated_files))
    if missing:
        raise ValueError(f"executor batch missing files: {missing}")
    notes = data.get("notes", [])
    return {
        "generated_files": generated_files,
        "notes": [str(item) for item in notes] if isinstance(notes, list) else [],
        "param_bindings": _normalize_dict_list(data.get("param_bindings")),
        "compliance": _normalize_dict_list(data.get("compliance")),
    }


def execute_batch(
    *,
    user_request: str,
    batch: dict[str, Any],
    artifact_specs: list[dict[str, Any]],
    params: dict[str, Any],
    generated_files: dict[str, str],
    feedback: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    feedback = feedback or []
    dependency_paths: list[str] = []
    for spec in artifact_specs:
        dependency_paths.extend(str(item) for item in spec.get("depends_on", []) if str(item).strip())
    param_refs = list(batch.get("param_refs", []))
    for spec in artifact_specs:
        param_refs.extend(str(item) for item in spec.get("param_refs", []) if str(item).strip())
    selected_params = _select_params(params, sorted(set(param_refs)))
    if not selected_params:
        selected_params = dict(params)
    previous_outputs = {
        str(spec["path"]): generated_files[str(spec["path"])]
        for spec in artifact_specs
        if spec.get("path") in generated_files
    }
    return _llm_execute_batch(
        user_request=user_request,
        batch=batch,
        artifact_specs=artifact_specs,
        params=selected_params,
        dependency_artifacts=_dependency_artifacts(generated_files, sorted(set(dependency_paths))),
        feedback=feedback,
        previous_outputs=previous_outputs,
    )


def _artifact_cache_dir() -> Path:
    return Path("runtime/artifact_cache")


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _artifact_cache_key(
    generation_input: dict[str, Any],
    artifact_spec: dict[str, Any],
    existing_files: dict[str, str],
    repair_feedback: list[dict[str, Any]],
    previous_artifacts: list[dict[str, Any]],
) -> str:
    payload = {
        "generation_input": generation_input,
        "artifact_spec": artifact_spec,
        "existing_files_digest": hashlib.sha256(_stable_json(existing_files).encode("utf-8")).hexdigest(),
        "repair_feedback": repair_feedback,
        "previous_artifacts": compact_previous_artifacts(previous_artifacts),
    }
    return hashlib.sha256(_stable_json(payload).encode("utf-8")).hexdigest()


def _artifact_cache_path(key: str) -> Path:
    return _artifact_cache_dir() / f"{key}.json"


def _read_cached_artifact(key: str, expected_path: str) -> dict[str, Any] | None:
    cached = read_json(_artifact_cache_path(key), default={})
    if not isinstance(cached, dict):
        return None
    if cached.get("path") != expected_path:
        return None
    content = cached.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    cached["cache_hit"] = True
    return cached


def _write_cached_artifact(key: str, artifact: dict[str, Any]) -> None:
    _artifact_cache_dir().mkdir(parents=True, exist_ok=True)
    write_json(_artifact_cache_path(key), artifact)


def _llm_generate_artifact(
    generation_input: dict[str, Any],
    artifact_spec: dict[str, Any],
    existing_files: dict[str, str],
    repair_feedback: list[dict[str, Any]],
    previous_artifacts: list[dict[str, Any]],
) -> dict[str, Any]:
    from llm import chat

    prompt = f"""你是一个资深 DevOps 自动化工程师。请只生成 step planner 指定的单个产物，不要生成其它文件。

全局生成输入(JSON)：
{json.dumps(generation_input, ensure_ascii=False, indent=2)}

当前 artifact spec(JSON)：
{json.dumps(artifact_spec, ensure_ascii=False, indent=2)}

已生成产物摘要(JSON)：
{json.dumps(_artifact_context_preview(existing_files), ensure_ascii=False, indent=2)}

上一轮整体修复反馈(JSON)：
{json.dumps({
    "repair_feedback": repair_feedback,
    "previous_artifacts": compact_previous_artifacts(previous_artifacts),
}, ensure_ascii=False, indent=2)}

要求：
1. 只生成当前 artifact_spec.path 对应的完整文件内容
2. 文件路径必须等于 artifact_spec.path，不能额外生成其它文件
3. 文件内容必须满足 artifact_spec.purpose、acceptance_refs，以及全局 planned_steps/acceptance_criteria/risk_controls
4. params 是事实源，文件中的版本、路径、命名、端口、部署模式等关键值必须和 params 一致
5. params 中的非空值必须实体化到需要它的文件内容里，禁止写成 {{{{ param }}}}、${{PARAM}}、${{PARAM:-value}}、${{PARAM-value}}
6. 只有不在 params 中、且确实只能运行时决定的值才可以保留变量；必须显式 require_var/报错退出，不能提供自造默认值
7. 如果当前文件依赖已生成产物，必须与已生成产物的路径、命名和用法保持一致
8. 返回 JSON，不要有任何其它内容
9. 如果全局生成输入中存在 planner_param_instructions，它是用户用 ### 输入的自然语言约束，不是参数值；必须按其语义调整产物，例如用户说明某个参数不需要时，不要伪造该参数值

返回格式：
{{
  "path": "{artifact_spec.get('path', '')}",
  "content": "完整文件内容",
  "notes": ["与当前文件相关的审核说明"],
  "param_bindings": [
    {{
      "param": "参数名",
      "value": "实际写入当前文件的值",
      "files": ["{artifact_spec.get('path', '')}"],
      "reason": "该参数如何影响当前文件"
    }}
  ],
  "compliance": [
    {{
      "requirement": "当前文件满足的需求或验收项",
      "satisfied_by": ["{artifact_spec.get('path', '')}"],
      "evidence": "当前文件中的具体证据",
      "status": "satisfied/partial/missing"
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    name = _safe_artifact_name(str(data.get("path", "")))
    expected = _safe_artifact_name(str(artifact_spec.get("path", "")))
    content = data.get("content")
    if not name or not expected or name != expected:
        raise ValueError(f"artifact path mismatch: expected {expected}, got {name or '<invalid>'}")
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"artifact {expected} content is empty")
    notes = data.get("notes", [])
    if not isinstance(notes, list):
        notes = []
    return {
        "path": expected,
        "content": content.rstrip(),
        "notes": [str(item) for item in notes],
        "param_bindings": _normalize_dict_list(data.get("param_bindings")),
        "compliance": _normalize_dict_list(data.get("compliance")),
    }


def _generate_artifact(
    generation_input: dict[str, Any],
    artifact_spec: dict[str, Any],
    existing_files: dict[str, str],
    repair_feedback: list[dict[str, Any]],
    previous_artifacts: list[dict[str, Any]],
) -> dict[str, Any]:
    expected = _safe_artifact_name(str(artifact_spec.get("path", "")))
    if not expected:
        raise ValueError(f"invalid artifact path: {artifact_spec.get('path')}")
    cache_key = _artifact_cache_key(
        generation_input,
        artifact_spec,
        existing_files,
        repair_feedback,
        previous_artifacts,
    )
    cached = _read_cached_artifact(cache_key, expected)
    if cached:
        return cached

    artifact = _llm_generate_artifact(
        generation_input,
        artifact_spec,
        existing_files,
        repair_feedback,
        previous_artifacts,
    )
    artifact["cache_key"] = cache_key
    artifact["cache_hit"] = False
    _write_cached_artifact(cache_key, artifact)
    return artifact


def _llm_code_generation_bundle_artifacts(
    params: dict[str, Any],
    steps: dict[str, Any],
    repair_feedback: list[dict[str, Any]] | None = None,
    previous_artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    from llm import chat

    repair_feedback = repair_feedback or []
    previous_artifacts = previous_artifacts or []
    generation_input = {
        "user_request": steps.get("user_request") or params.get("script_goal", ""),
        "planned_steps": compact_planned_steps(steps),
        "params": params,
        "planner_param_instructions": steps.get("planner_param_instructions", []),
        "domain_context": compact_domain_context(
            steps.get("domain_context", {}),
            str(steps.get("selected_artifact_recipe", "")),
        ),
        "domain_id": steps.get("domain_id", ""),
        "selected_capabilities": steps.get("selected_capabilities", []),
        "selected_flow": steps.get("selected_flow", []),
        "selected_artifact_recipe": steps.get("selected_artifact_recipe", ""),
        "cicd_contract": _cicd_generation_contract(steps),
    }
    repair_context = ""
    if repair_feedback or previous_artifacts:
        repair_context = f"""
上一轮产物修复上下文(JSON)：
{json.dumps({
    "repair_feedback": repair_feedback,
    "previous_artifacts": compact_previous_artifacts(previous_artifacts),
}, ensure_ascii=False, indent=2)}

修复要求：
1. 必须针对 repair_feedback 中的明确问题进行修复
2. 必须重新输出完整可审核产物，不要只输出差异片段
3. 允许复用上一轮产物中正确的部分，但要替换或补齐有问题的文件
4. 如果上一轮产物方向错误，应重新生成满足用户目标的完整文件集合
"""

    prompt = f"""你是一个资深DevOps自动化工程师。请根据用户需求、step planner 输出和已收敛参数生成代码产物。

生成输入(JSON)：
{json.dumps(generation_input, ensure_ascii=False, indent=2)}

{repair_context}

要求：
1. 只生成代码、配置、README、验证脚本等文件内容，不要执行任何真实环境变更
2. 产物应当可由用户审核后手动执行
3. 文件路径必须是相对路径，不能包含 ..，不能是绝对路径
4. 返回JSON格式，不要有任何其他内容
5. params 是事实源。产物中的端口、路径、版本、保留时间、namespace、镜像、依赖、工具选择等关键值必须和 params 一致，不能自行替换成默认值
6. params 中的非空值必须实体化到需要它的产物中，禁止写成 {{{{ param }}}}、${{PARAM}}、${{PARAM:-value}}、${{PARAM-value}}
7. 只有不在 params 中、且确实只能运行时决定的值才可以保留变量；必须显式 require_var/报错退出，不能提供自造默认值
8. 如果某个 params 值没有落入产物且不是无关参数，必须在 notes 中说明原因
9. Kubernetes Deployment/Service manifest 不要写 metadata.namespace；namespace 必须由部署脚本或 Jenkins 使用 kubectl -n 和已收敛 namespace 参数传入，避免 manifest 内 namespace 与运行时参数冲突
10. harbor_url 是 Harbor HTTP 服务 URL，可用于 UI/API/探活；harbor_registry 是 Docker registry host，必须用于 docker login、镜像 tag、docker build/push/pull 和 Kubernetes image 字段，镜像引用不能包含 http:// 或 https://
11. Jenkins 中 APPLY_CHANGES=false 表示只执行 dry-run/diff；真实 apply 阶段必须同时满足 params.APPLY_CHANGES == true 和 Jenkins input 人工审批，不能把 input 放到 !params.APPLY_CHANGES 分支里
12. 必须填写 param_bindings，说明关键参数被写入了哪些文件、以什么值写入；这不是最终验收，只是供 judge 审计的证据
13. 必须填写 compliance，说明产物如何满足用户需求和 step planner 输出中的关键步骤；如果不能满足，必须明确写出缺口
14. planner_param_instructions 是用户用 ### 输入的自然语言约束，不是参数值；必须按其语义调整产物，例如用户说明某个参数不需要时，不要伪造该参数值

返回格式：
{{
  "files": [
    {{
      "path": "文件名或相对路径",
      "content": "完整文件内容"
    }}
  ],
  "notes": ["给用户审核产物时需要注意的事项"],
  "param_bindings": [
    {{
      "param": "参数名",
      "value": "实际写入产物的值",
      "files": ["相关文件路径"],
      "reason": "该参数如何影响产物"
    }}
  ],
  "compliance": [
    {{
      "requirement": "用户需求或 planner 步骤",
      "satisfied_by": ["相关文件路径"],
      "evidence": "产物中的具体证据或实现逻辑",
      "status": "satisfied/partial/missing"
    }}
  ]
}}
"""
    data = _load_json_object(chat(prompt))
    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise ValueError("files must be a list")

    generated_files: dict[str, str] = _latest_previous_generated_files(previous_artifacts)
    for item in raw_files:
        if not isinstance(item, dict):
            continue
        name = _safe_artifact_name(str(item.get("path", "")))
        content = item.get("content")
        if not name or not isinstance(content, str) or not content.strip():
            continue
        generated_files[name] = content.rstrip()

    if not generated_files:
        raise ValueError("no valid generated files")

    notes = data.get("notes", [])
    if not isinstance(notes, list):
        notes = []
    return {
        "generated_files": generated_files,
        "artifact_manifest": build_artifact_manifest(
            generated_files,
            None,
            _normalize_dict_list(data.get("param_bindings")),
            _normalize_dict_list(data.get("compliance")),
            notes,
        ),
        "notes": [str(item) for item in notes],
        "param_bindings": _normalize_dict_list(data.get("param_bindings")),
        "compliance": _normalize_dict_list(data.get("compliance")),
    }


def _llm_code_generation_artifacts(
    params: dict[str, Any],
    steps: dict[str, Any],
    artifact_plan: dict[str, Any],
    repair_feedback: list[dict[str, Any]] | None = None,
    previous_artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    repair_feedback = repair_feedback or []
    previous_artifacts = previous_artifacts or []
    generation_input = {
        "user_request": steps.get("user_request") or params.get("script_goal", ""),
        "planned_steps": compact_planned_steps(steps),
        "params": params,
        "planner_param_instructions": steps.get("planner_param_instructions", []),
        "artifact_plan": compact_artifact_plan(artifact_plan),
        "domain_context": compact_domain_context(
            steps.get("domain_context", {}),
            str(steps.get("selected_artifact_recipe", "")),
        ),
        "domain_id": steps.get("domain_id", ""),
        "selected_capabilities": steps.get("selected_capabilities", []),
        "selected_flow": steps.get("selected_flow", []),
        "selected_artifact_recipe": steps.get("selected_artifact_recipe", ""),
        "cicd_contract": _cicd_generation_contract(steps),
    }
    generated_files: dict[str, str] = _latest_previous_generated_files(previous_artifacts)
    notes: list[str] = []
    param_bindings: list[dict[str, Any]] = []
    compliance: list[dict[str, Any]] = []

    raw_artifacts = artifact_plan.get("artifacts")
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        raise ValueError("artifact_plan.artifacts must be a non-empty list")

    for artifact_spec in raw_artifacts:
        if not isinstance(artifact_spec, dict):
            continue
        expected = _safe_artifact_name(str(artifact_spec.get("path", "")))
        if artifact_spec.get("inherit_from_previous") and expected and expected in generated_files:
            continue
        generated = _generate_artifact(
            generation_input,
            artifact_spec,
            generated_files,
            repair_feedback,
            previous_artifacts,
        )
        name = generated["path"]
        generated_files[name] = generated["content"]
        notes.extend(generated.get("notes", []))
        param_bindings.extend(generated.get("param_bindings", []))
        compliance.extend(generated.get("compliance", []))

    if not generated_files:
        raise ValueError("no valid generated files")
    return {
        "generated_files": generated_files,
        "artifact_manifest": build_artifact_manifest(
            generated_files,
            artifact_plan,
            param_bindings,
            compliance,
            notes,
        ),
        "notes": [str(item) for item in notes if str(item).strip()],
        "param_bindings": param_bindings,
        "compliance": compliance,
    }


def _diagnosis_artifacts(params: dict[str, Any], steps: dict[str, Any]) -> dict[str, Any]:
    target_name = params.get("target_name", "system")
    pressure_url = params.get("pressure_url", "")
    planned_tool_calls = [
        {
            "tool": "http_probe",
            "command": f"HEAD {pressure_url}",
            "requires_confirmation": False,
        },
        {
            "tool": "system",
            "command": "read /proc/loadavg and /proc/meminfo",
            "requires_confirmation": False,
        },
    ]
    if target_name == "harbor":
        planned_tool_calls.append({
            "tool": "docker",
            "command": "docker ps --filter name=harbor --filter name=registry --filter name=nginx",
            "requires_confirmation": False,
        })
    generated_files = {
        "diagnosis_plan.json": json.dumps({
            "target_name": target_name,
            "namespace": params.get("namespace", "default"),
            "pressure_url": pressure_url,
            "pressure_requests": params.get("pressure_requests", 30),
            "pressure_concurrency": params.get("pressure_concurrency", 5),
            "allowed_tools": params.get("allowed_tools", []),
            "planned_tool_calls": planned_tool_calls,
        }, ensure_ascii=False, indent=2),
    }
    written_files = _write_generated_files(generated_files)
    return {
        "kind": "diagnosis_plan",
        "target_name": target_name,
        "pressure_url": pressure_url,
        "planned_tool_calls": planned_tool_calls,
        "generated_files": generated_files,
        "written_files": written_files,
        "steps": _render_steps(steps, params),
        "planner_output": _planner_snapshot(steps),
    }


def execute(
    runtime_context: dict[str, Any],
    executable_steps: dict[str, Any],
    execution_plan: dict[str, Any],
    artifact_plan: dict[str, Any] | None = None,
    repair_feedback: list[dict[str, Any]] | None = None,
    previous_artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    params = runtime_context.get("params", {})
    mode = execution_plan.get("execution_mode")
    execution_steps = dict(executable_steps)
    execution_steps["repair_feedback"] = repair_feedback or []
    execution_steps["previous_artifacts"] = previous_artifacts or []
    execution_steps["domain_context"] = runtime_context.get("domain_context", {})
    execution_steps["domain_id"] = runtime_context.get("domain_id", "")
    execution_steps["selected_capabilities"] = runtime_context.get("selected_capabilities", [])
    execution_steps["selected_flow"] = runtime_context.get("selected_flow", [])
    execution_steps["selected_artifact_recipe"] = runtime_context.get("selected_artifact_recipe", "")
    execution_steps["planner_param_instructions"] = runtime_context.get("planner_param_instructions", [])
    if artifact_plan is not None:
        execution_steps["artifact_plan"] = artifact_plan

    if mode == "renderer":
        artifact = _cicd_artifacts(params, execution_steps)
    elif mode == "tool_call":
        artifact = _diagnosis_artifacts(params, execution_steps)
    else:
        artifact = _script_artifacts(params, execution_steps)

    result = {
        "dry_run": execution_plan.get("dry_run", True),
        "route": runtime_context.get("route"),
        "execution_mode": mode,
        "domain_id": runtime_context.get("domain_id", ""),
        "selected_capabilities": runtime_context.get("selected_capabilities", []),
        "selected_flow": runtime_context.get("selected_flow", []),
        "selected_artifact_recipe": runtime_context.get("selected_artifact_recipe", ""),
        "artifact": artifact,
    }
    write_json("runtime/artifact_state.json", result)
    return result
