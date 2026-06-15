from __future__ import annotations

import argparse
import base64
import glob
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))

from core.io_utils import read_yaml, write_json  # noqa: E402


def _registry_host(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"//{url}")
    return parsed.netloc or parsed.path


def _run(command: list[str], cwd: Path | None = None, input_text: str | None = None) -> None:
    subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        input=input_text,
        text=True,
        check=True,
    )


def _latest_jar(source_dir: Path) -> Path:
    candidates = [
        Path(path)
        for path in glob.glob(str(source_dir / "target" / "*.jar"))
        if not path.endswith("-sources.jar") and not path.endswith("-javadoc.jar")
    ]
    if not candidates:
        raise FileNotFoundError(f"no jar found under {source_dir / 'target'}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _build_context(project: dict[str, Any], jar_path: Path) -> Path:
    build_dir = ROOT_DIR / "runtime" / "harbor-build" / project["project_name"]
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)

    dockerfile = ROOT_DIR / project["dockerfile"]
    shutil.copy2(dockerfile, build_dir / "Dockerfile")
    shutil.copy2(jar_path, build_dir / "app.jar")
    return build_dir


def _verify_harbor_artifact(harbor: dict[str, Any], repository: str, tag: str) -> int:
    harbor_url = str(harbor["harbor_url"]).rstrip("/")
    project = quote(str(harbor["harbor_project"]), safe="")
    repo = quote(repository, safe="")
    tag_name = quote(tag, safe="")
    api_url = f"{harbor_url}/api/v2.0/projects/{project}/repositories/{repo}/artifacts/{tag_name}"
    token = base64.b64encode(f"{harbor['username']}:{harbor['password']}".encode()).decode()
    request = Request(api_url, headers={"Authorization": f"Basic {token}"})
    with urlopen(request, timeout=10) as response:
        return response.status


def run(project_name: str, image_tag: str) -> dict[str, Any]:
    project = read_yaml(f"config/cicd/project/{project_name}.yaml")
    harbor = read_yaml("config/cicd/env/harbor.yaml")
    if not project:
        raise ValueError(f"project profile not found: {project_name}")

    source_dir = Path(project["local_source_path"])
    registry = _registry_host(harbor["harbor_url"])
    image_ref = f"{registry}/{harbor['harbor_project']}/{project['image_name']}:{image_tag}"

    _run(["mvn", "-B", "-DskipTests", str(project.get("maven_goal", "package"))], cwd=source_dir)
    jar_path = _latest_jar(source_dir)
    build_dir = _build_context(project, jar_path)

    _run(["docker", "login", registry, "-u", harbor["username"], "--password-stdin"], input_text=harbor["password"])
    _run(["docker", "build", "-t", image_ref, "."], cwd=build_dir)
    _run(["docker", "push", image_ref])

    verify_status = _verify_harbor_artifact(harbor, project["image_name"], image_tag)
    result = {
        "status": "passed" if verify_status == 200 else "failed",
        "project_name": project_name,
        "source_dir": str(source_dir),
        "jar_path": str(jar_path),
        "build_dir": str(build_dir),
        "image_ref": image_ref,
        "harbor_verify_status": verify_status,
    }
    write_json("runtime/harbor_push_state.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build xzs artifact image, push it to Harbor, and verify the tag.")
    parser.add_argument("--project", default="xzs")
    parser.add_argument("--image-tag", default="ci-smoke")
    args = parser.parse_args()

    try:
        result = run(args.project, args.image_tag)
    except (subprocess.CalledProcessError, HTTPError, URLError, OSError, ValueError) as exc:
        result = {
            "status": "failed",
            "project_name": args.project,
            "image_tag": args.image_tag,
            "error": str(exc),
        }
        write_json("runtime/harbor_push_state.json", result)
        raise
    finally:
        state_path = ROOT_DIR / "runtime" / "harbor_push_state.json"
        if state_path.exists():
            print(state_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
