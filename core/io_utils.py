from __future__ import annotations

import json
from pathlib import Path
from typing import Any


ROOT_DIR = Path(__file__).resolve().parents[1]


def resolve_path(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    return ROOT_DIR / candidate


def read_text(path: str | Path, default: str = "") -> str:
    target = resolve_path(path)
    if not target.exists():
        return default
    return target.read_text(encoding="utf-8")


def write_text(path: str | Path, data: str) -> None:
    target = resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")


def write_json(path: str | Path, data: Any) -> None:
    target = resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _format_yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text or text.strip() != text or any(marker in text for marker in (": ", "#", "\n", "{", "}", "[", "]")):
        return json.dumps(text, ensure_ascii=False)
    return text


def _dump_simple_yaml(data: Any, indent: int = 0) -> list[str]:
    prefix = " " * indent
    if isinstance(data, dict):
        lines: list[str] = []
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{prefix}{key}:")
                lines.extend(_dump_simple_yaml(value, indent + 2))
            else:
                lines.append(f"{prefix}{key}: {_format_yaml_scalar(value)}")
        return lines
    if isinstance(data, list):
        lines = []
        for item in data:
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}-")
                lines.extend(_dump_simple_yaml(item, indent + 2))
            else:
                lines.append(f"{prefix}- {_format_yaml_scalar(item)}")
        return lines
    return [f"{prefix}{_format_yaml_scalar(data)}"]


def write_yaml(path: str | Path, data: Any) -> None:
    target = resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import yaml

        raw = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    except Exception:
        raw = "\n".join(_dump_simple_yaml(data)) + "\n"
    target.write_text(raw, encoding="utf-8")


def read_json(path: str | Path, default: Any | None = None) -> Any:
    target = resolve_path(path)
    if not target.exists():
        return {} if default is None else default
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return {} if default is None else default
    return json.loads(raw)


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if value in {"", "null", "None", "~"}:
        return None
    if value in {"true", "True"}:
        return True
    if value in {"false", "False"}:
        return False
    if value.isdigit():
        return int(value)
    try:
        return float(value)
    except ValueError:
        return value.strip("\"'")


def parse_simple_yaml(raw: str) -> dict[str, Any]:
    """A small fallback parser for the project's YAML-shaped config files."""
    rows: list[tuple[int, str]] = []
    for original_line in raw.splitlines():
        line = original_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        rows.append((len(line) - len(line.lstrip(" ")), stripped))

    def parse_inline(value: str) -> Any:
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            if not inner:
                return []
            return [parse_scalar(item.strip()) for item in inner.split(",")]
        return parse_scalar(value)

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(rows):
            return {}, index
        if rows[index][1].startswith("- "):
            result_list: list[Any] = []
            while index < len(rows):
                row_indent, stripped = rows[index]
                if row_indent < indent or not stripped.startswith("- "):
                    break
                if row_indent > indent:
                    break
                rest = stripped[2:].strip()
                index += 1
                if not rest:
                    child, index = parse_block(index, indent + 2)
                    result_list.append(child)
                elif ":" in rest and not rest.startswith(("http://", "https://")):
                    key, value = rest.split(":", 1)
                    item: dict[str, Any] = {key.strip(): parse_inline(value.strip()) if value.strip() else {}}
                    if index < len(rows) and rows[index][0] > indent:
                        child, index = parse_block(index, indent + 2)
                        if isinstance(child, dict):
                            item.update(child)
                    result_list.append(item)
                else:
                    result_list.append(parse_inline(rest))
            return result_list, index

        result: dict[str, Any] = {}
        while index < len(rows):
            row_indent, stripped = rows[index]
            if row_indent < indent:
                break
            if row_indent > indent:
                break
            if stripped.startswith("- "):
                break
            if ":" not in stripped:
                index += 1
                continue
            key, value = stripped.split(":", 1)
            key = key.strip()
            value = value.strip()
            index += 1
            if value:
                result[key] = parse_inline(value)
            elif index < len(rows) and rows[index][0] > row_indent:
                result[key], index = parse_block(index, rows[index][0])
            else:
                result[key] = {}
        return result, index

    parsed, _ = parse_block(0, rows[0][0] if rows else 0)
    return parsed if isinstance(parsed, dict) else {}


def read_yaml(path: str | Path, default: Any | None = None) -> Any:
    target = resolve_path(path)
    if not target.exists():
        return {} if default is None else default
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return {} if default is None else default

    try:
        import yaml

        loaded = yaml.safe_load(raw)
        return loaded if loaded is not None else ({} if default is None else default)
    except Exception:
        return parse_simple_yaml(raw)
