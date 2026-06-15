from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from core.io_utils import read_yaml
from core.repair_loop import run_pipeline
from core.terminal_input import read_line


DOMAINS_DIR = Path("config/domains")


def _load_domains() -> list[dict[str, Any]]:
    domains: list[dict[str, Any]] = []
    if not DOMAINS_DIR.exists():
        return domains
    for path in sorted(DOMAINS_DIR.glob("*.yaml")):
        data = read_yaml(path, default={})
        if not isinstance(data, dict) or not data.get("id"):
            continue
        if data.get("visible", True):
            domains.append(data)
    return domains


def _read_required(prompt: str) -> str:
    while True:
        value = read_line(prompt).strip()
        if value:
            return value
        print("该项必填，请重新输入。")


def _prompt_domain() -> str:
    domains = _load_domains()
    if not domains:
        raise SystemExit("未找到任何 domain，请检查 config/domains/ 目录。")
    print("请选择运维场景：")
    for idx, d in enumerate(domains, start=1):
        print(f"  {idx}. {d.get('title') or d.get('id')}  ({d.get('id')})")
    while True:
        raw = _read_required("场景编号或 domain id：").strip()
        if raw.isdigit():
            index = int(raw)
            if 1 <= index <= len(domains):
                return str(domains[index - 1]["id"])
        needle = raw.lower()
        for d in domains:
            if needle == str(d.get("id", "")).lower():
                return str(d["id"])
            for alias in d.get("aliases", []) or []:
                if needle == str(alias).lower():
                    return str(d["id"])
        print("无法识别场景，请重新输入。")


def _prompt_workload_size() -> str:
    print("请选择工作量大小：")
    print("  1. small  简单产物，单次生成")
    print("  2. large  复杂产物，分文件逐步生成")
    while True:
        raw = _read_required("工作量大小 [1/small, 2/large]：").strip().lower()
        if raw in {"1", "s", "small", "小", "简单"}:
            return "small"
        if raw in {"2", "l", "large", "大", "复杂"}:
            return "large"
        print("无法识别，请输入 1/2 或 small/large。")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI Ops Agent")
    parser.add_argument("request", nargs="*", help="自然语言运维需求")
    parser.add_argument("--domain", default=None, help="domain id，例如 cicd/pipeline")
    parser.add_argument("--workload-size", choices=["small", "large"], default=None)
    parser.add_argument("--non-interactive", action="store_true", help="不向用户追问缺失参数")
    parser.add_argument("--quiet", action="store_true", help="关闭流程阶段提示")
    parser.add_argument("--resume", default=None, help="从 runtime/checkpoints/<run_id> 继续执行")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.quiet and "LLM_LOG" not in os.environ:
        os.environ["LLM_LOG"] = "0"
    user_request = " ".join(args.request).strip()

    if args.non_interactive and not args.resume:
        if not args.domain:
            raise SystemExit("--non-interactive requires --domain")
        if not args.workload_size:
            raise SystemExit("--non-interactive requires --workload-size")
        if not user_request:
            raise SystemExit("--non-interactive requires request")

    domain_id = args.domain
    if not domain_id and not args.resume:
        domain_id = _prompt_domain()

    workload_size = args.workload_size or (None if args.resume else _prompt_workload_size())
    if not user_request and not args.resume:
        user_request = _read_required("用户需求：")

    result = run_pipeline(
        user_request=user_request,
        domain_id=domain_id or "",
        workload_size=workload_size or "",
        interactive=not args.non_interactive,
        progress_enabled=(not args.quiet and not args.non_interactive),
        checkpoint_dir=args.resume,
    )
    print(json.dumps({
        "status": result.get("status"),
        "reason": result.get("reason"),
        "failed_stage": result.get("failed_stage"),
        "stage_error": result.get("stage_error"),
        "domain": result.get("route_decision", {}).get("domain"),
        "workload_size": result.get("workload_size"),
        "attempt": result.get("attempt"),
        "missing_params": result.get("runtime_context", {}).get("missing_params"),
        "image_ref": result.get("artifact_result", {}).get("artifact", {}).get("image_ref"),
        "written_files": result.get("artifact_result", {}).get("artifact", {}).get("written_files", []),
        "checkpoint_dir": result.get("checkpoint_dir"),
        "artifact_state": "runtime/artifact_state.json",
        "error_state": "runtime/error_state.json",
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
