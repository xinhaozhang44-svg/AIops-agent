from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from core.io_utils import read_json, write_json
from core.security import sanitize_for_log


class PipelineCheckpoint:
    def __init__(
        self,
        checkpoint_dir: str | None,
        user_request: str,
        explicit_route: str | None,
        workload_size: str,
    ) -> None:
        self.resume = bool(checkpoint_dir)
        self.path = Path(checkpoint_dir) if checkpoint_dir else Path("runtime/checkpoints") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.path.mkdir(parents=True, exist_ok=True)
        self.state_path = self.path / "run_state.json"
        self.state = read_json(self.state_path, default={})
        if not isinstance(self.state, dict):
            self.state = {}
        self.state.setdefault("checkpoint_dir", str(self.path))
        if user_request:
            self.state["user_request"] = user_request
        if explicit_route:
            self.state["explicit_route"] = explicit_route
        if workload_size:
            self.state["workload_size"] = workload_size
        self._write_state()

    def _write_state(self) -> None:
        write_json(self.state_path, self.state)

    def saved_user_request(self) -> str:
        return str(self.state.get("user_request", ""))

    def saved_explicit_route(self) -> str | None:
        value = self.state.get("explicit_route")
        return str(value) if value else None

    def saved_workload_size(self) -> str:
        return str(self.state.get("workload_size", ""))

    def saved_user_params(self) -> dict[str, Any]:
        value = self.state.get("user_params", {})
        return dict(value) if isinstance(value, dict) else {}

    def saved_dropped_params(self) -> list[str]:
        value = self.state.get("dropped_params", [])
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if str(item)]

    def update_metadata(
        self,
        *,
        user_request: str | None = None,
        explicit_route: str | None = None,
        workload_size: str | None = None,
    ) -> None:
        if user_request:
            self.state["user_request"] = user_request
        if explicit_route:
            self.state["explicit_route"] = explicit_route
        if workload_size:
            self.state["workload_size"] = workload_size
        self._write_state()

    def update_runtime_inputs(
        self,
        *,
        user_params: dict[str, Any] | None = None,
        dropped_params: list[str] | set[str] | None = None,
    ) -> None:
        if user_params is not None:
            existing = self.saved_user_params()
            existing.update(user_params)
            self.state["user_params"] = existing
        if dropped_params is not None:
            self.state["dropped_params"] = sorted({str(item) for item in dropped_params if str(item)})
        self._write_state()

    def _input_path(self, stage_id: str) -> Path:
        return self.path / f"{stage_id}.input.json"

    def _output_path(self, stage_id: str) -> Path:
        return self.path / f"{stage_id}.output.json"

    def failed_stage(self) -> str:
        return str(self.state.get("failed_stage", ""))

    def has_output(self, stage_id: str) -> bool:
        return self._output_path(stage_id).exists()

    def read_output(self, stage_id: str) -> Any:
        return read_json(self._output_path(stage_id), default=None)

    def run(self, stage_id: str, input_data: dict[str, Any], fn: Callable[[], Any]) -> Any:
        input_path = self._input_path(stage_id)
        output_path = self._output_path(stage_id)
        safe_input_data = sanitize_for_log(input_data)
        if self.resume and output_path.exists():
            input_sensitive_prefixes = (
                "02_load_domain_context",
                "06_resolve_params",
                "08_route_execution",
                "10_execute",
                "11_judge",
                "12_critic",
            )
            if not stage_id.startswith(input_sensitive_prefixes):
                return read_json(output_path)

        write_json(input_path, safe_input_data)
        self.state["current_stage"] = stage_id
        self.state.pop("failed_stage", None)
        self._write_state()
        output = fn()
        write_json(output_path, sanitize_for_log(output))
        self.state["last_completed_stage"] = stage_id
        self.state.pop("current_stage", None)
        self._write_state()
        return output

    def fail(self, stage_name: str, result: dict[str, Any]) -> dict[str, Any]:
        self.state["failed_stage"] = stage_name
        self.state["status"] = "failed"
        self._write_state()
        result["checkpoint_dir"] = str(self.path)
        return result

    def complete(self, result: dict[str, Any]) -> dict[str, Any]:
        self.state["status"] = "passed"
        self.state.pop("failed_stage", None)
        self._write_state()
        result["checkpoint_dir"] = str(self.path)
        return result
