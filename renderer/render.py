from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class RendererError(RuntimeError):
    pass


def read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    try:
        import yaml

        loaded = yaml.safe_load(raw)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        from core.io_utils import parse_simple_yaml

        return parse_simple_yaml(raw)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_global_params(global_dir: Path) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if not global_dir.exists():
        return params
    for path in sorted(global_dir.glob("*.yaml")):
        params.update(read_yaml(path))
    return params


def load_renderer(renderer_id: str) -> tuple[Path, dict[str, Any]]:
    renderer_dir = ROOT / "config" / "cicd" / "renderers" / renderer_id
    spec = read_yaml(renderer_dir / "renderer.yaml")
    if not spec:
        raise RendererError(f"renderer not found or invalid: {renderer_id}")
    return renderer_dir, spec


def load_project(project_name: str) -> dict[str, Any]:
    project_path = ROOT / "config" / "cicd" / "projects" / f"{project_name}.yaml"
    params = read_yaml(project_path)
    if not params:
        raise RendererError(f"project params not found or invalid: {project_path}")
    return params


def derived_params(params: dict[str, Any]) -> dict[str, Any]:
    result = dict(params)
    harbor_registry = str(result.get("harbor_registry", "")).strip().rstrip("/")
    harbor_project = str(result.get("harbor_project", "")).strip("/")
    image_name = str(result.get("image_name") or result.get("project_name") or "").strip()
    image_tag = str(result.get("image_tag", "")).strip()
    if harbor_registry and harbor_project:
        result.setdefault("image_registry", f"{harbor_registry}/{harbor_project}")
    if result.get("image_registry") and image_name and image_tag:
        result.setdefault("image_ref", f"{result['image_registry']}/{image_name}:{image_tag}")
    result.setdefault("deployment_name", result.get("project_name", image_name))
    result.setdefault("service_name", result.get("project_name", image_name))
    result.setdefault("artifact_subdir", f"{result.get('project_name', image_name)}/cicd")
    return result


def merge_params(renderer_spec: dict[str, Any], global_params: dict[str, Any], project_params: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    defaults = renderer_spec.get("defaults", {})
    if isinstance(defaults, dict):
        params.update(defaults)
    params.update(global_params)
    params.update(project_params)
    return derived_params(params)


def validate_required_params(renderer_spec: dict[str, Any], params: dict[str, Any]) -> None:
    missing = [
        str(name)
        for name in renderer_spec.get("required_params", [])
        if params.get(str(name)) in {None, ""}
    ]
    if missing:
        raise RendererError(f"missing required params: {', '.join(missing)}")


def render_template(raw: str, params: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in params:
            return str(params[name])
        return match.group(0)

    return PLACEHOLDER_RE.sub(replace, raw)


def output_name(template_path: Path) -> str:
    name = template_path.name
    if name.endswith(".tpl"):
        name = name[:-4]
    return name


def render_files(renderer_dir: Path, renderer_spec: dict[str, Any], params: dict[str, Any], output_dir: Path) -> dict[str, str]:
    templates_dir = renderer_dir / "templates"
    if not templates_dir.exists():
        raise RendererError(f"templates directory not found: {templates_dir}")

    rendered: dict[str, str] = {}
    for template_path in sorted(templates_dir.glob("*.tpl")):
        content = render_template(template_path.read_text(encoding="utf-8"), params).rstrip() + "\n"
        name = output_name(template_path)
        rendered[name] = content
        target = output_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if name.endswith(".sh"):
            target.chmod(0o755)

    expected = set(renderer_spec.get("outputs", []))
    missing_outputs = sorted(expected - set(rendered))
    if missing_outputs:
        raise RendererError(f"renderer did not produce required outputs: {', '.join(missing_outputs)}")
    return rendered


def _manifest_has_embedded_namespace(content: str) -> bool:
    if not re.search(r"(?m)^\s*kind:\s*(Deployment|Service)\s*$", content):
        return False
    return bool(re.search(r"(?m)^\s*namespace\s*:", content))


def _docker_registry_has_scheme(content: str) -> bool:
    if re.search(r"(?m)^\s*image\s*:\s*https?://", content):
        return True
    return bool(re.search(r"\bdocker\s+(?:login|build|push|pull)\b[^\n]*https?://", content))


def _jenkins_has_dual_gate(content: str) -> bool:
    if "kubectl apply" not in content:
        return True
    has_mutating_apply = any("kubectl apply" in line and "--dry-run" not in line for line in content.splitlines())
    if not has_mutating_apply:
        return True
    if re.search(r"!\s*params\.APPLY_CHANGES[\s\S]{0,800}\binput\b", content):
        return False
    apply_gate_count = len(re.findall(r"expression\s*\{\s*return\s+params\.APPLY_CHANGES\s*\}", content))
    return (
        "stage('Manual Approval')" in content
        and "stage('Deploy Apply')" in content
        and apply_gate_count >= 2
        and re.search(r"\binput\s+(?:message:|\()", content) is not None
    )


def validate_rendered(output_dir: Path, rendered: dict[str, str]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for name, content in rendered.items():
        if _manifest_has_embedded_namespace(content):
            issues.append({"file": name, "type": "manifest_embedded_namespace", "reason": "Deployment/Service must not set metadata.namespace"})
        if _docker_registry_has_scheme(content):
            issues.append({"file": name, "type": "docker_registry_has_scheme", "reason": "Docker/K8s image references must not include http:// or https://"})
        if name == "Jenkinsfile" and not _jenkins_has_dual_gate(content):
            issues.append({"file": name, "type": "jenkins_apply_missing_dual_gate", "reason": "Mutating apply needs APPLY_CHANGES=true and Jenkins input"})
        if re.search(r"(?i)(password|token|secret)\s*[:=]\s*['\"]?[A-Za-z0-9_./+=-]{8,}", content):
            issues.append({"file": name, "type": "possible_secret_literal", "reason": "Possible credential literal found"})

    for script in output_dir.glob("*.sh"):
        completed = subprocess.run(["bash", "-n", str(script)], text=True, capture_output=True, check=False)
        if completed.returncode != 0:
            issues.append({"file": script.name, "type": "shell_syntax", "reason": completed.stderr.strip()})

    try:
        import yaml

        for name, content in rendered.items():
            if not name.endswith((".yaml", ".yml")):
                continue
            yaml.safe_load(content)
    except Exception as exc:
        issues.append({"file": "*.yaml", "type": "yaml_parse", "reason": str(exc)})

    return issues


def render_project(renderer_id: str, project_name: str, output_base: Path | None = None, validate: bool = True) -> dict[str, Any]:
    renderer_dir, renderer_spec = load_renderer(renderer_id)
    global_params = load_global_params(ROOT / "config" / "cicd" / "global")
    project_params = load_project(project_name)
    params = merge_params(renderer_spec, global_params, project_params)
    validate_required_params(renderer_spec, params)

    output_base = output_base or ROOT / "output" / f"rendered-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    output_dir = output_base / str(params["project_name"]) / "cicd"
    rendered = render_files(renderer_dir, renderer_spec, params, output_dir)
    issues = validate_rendered(output_dir, rendered) if validate else []

    manifest = {
        "status": "failed" if issues else "passed",
        "renderer_id": renderer_id,
        "renderer_version": renderer_spec.get("version"),
        "project_name": params.get("project_name"),
        "output_dir": str(output_dir),
        "files": sorted(rendered),
        "issues": issues,
    }
    write_json(output_dir / "renderer_manifest.json", manifest)
    if issues:
        raise RendererError(f"rendered output failed validation: {json.dumps(issues, ensure_ascii=False)}")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Render CICD artifacts from a standalone renderer template.")
    parser.add_argument("--renderer", required=True, help="Renderer id under config/cicd/renderers, e.g. java17-maven-k8s")
    parser.add_argument("--project", required=True, help="Project params name under config/cicd/projects, without .yaml")
    parser.add_argument("--output-base", default="", help="Optional output base directory")
    parser.add_argument("--skip-validation", action="store_true", help="Render without local validation")
    args = parser.parse_args()

    output_base = Path(args.output_base).resolve() if args.output_base else None
    try:
        manifest = render_project(args.renderer, args.project, output_base, validate=not args.skip_validation)
    except RendererError as exc:
        print(f"ERROR: {exc}")
        return 1
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
