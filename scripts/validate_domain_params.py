from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.domain_registry import (  # noqa: E402
    DOMAIN_DIR,
    DomainValidationError,
    load_domain,
    load_registry,
    validate_domain_against_registry,
    validate_param_values_against_registry,
)


def main() -> int:
    try:
        registry = load_registry()
        domain_reports = []
        domain_dir = ROOT / DOMAIN_DIR
        for path in sorted(domain_dir.glob("*.yaml")):
            domain = load_domain(path.stem)
            domain_reports.append(validate_domain_against_registry(domain, registry))
        values_report = validate_param_values_against_registry(registry)
    except DomainValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(json.dumps({
        "status": "passed",
        "registry_param_count": len(registry),
        "domains": domain_reports,
        "param_values": values_report,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

