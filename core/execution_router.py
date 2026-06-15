from __future__ import annotations

from typing import Any


def route_execution(runtime_context: dict[str, Any]) -> dict[str, Any]:
    mode = runtime_context.get("execution_mode")
    route = runtime_context.get("route")
    domain_context = runtime_context.get("domain_context", {})
    default_policy = domain_context.get("default_policy", {}) if isinstance(domain_context, dict) else {}
    execution_strategy = str(default_policy.get("execution_strategy", "")).strip()

    if mode not in {"tool_call", "script_generate"}:
        mode = "script_generate"
    if route == "cicd" or str(runtime_context.get("domain_id", "")).startswith("cicd/"):
        mode = "script_generate"

    return {
        "route": route,
        "execution_mode": mode,
        "dry_run": True,
        "reason": (
            "CI/CD uses recipe-based script generation."
            if route == "cicd" or str(runtime_context.get("domain_id", "")).startswith("cicd/")
            else "MVP defaults to dry-run artifact generation before real execution."
        ),
    }
