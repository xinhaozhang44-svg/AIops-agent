#!/usr/bin/env bash
set -euo pipefail

python3 -m compileall -q core scripts main.py llm.py
python3 scripts/validate_domain_params.py >/tmp/aiops-domain-validate.json
env -u DEEPSEEK_API_KEY -u GEMINI_API_KEY python3 -m unittest discover -s tests -v

run_smoke() {
  local domain="$1"
  local request="$2"
  local output_file
  output_file="$(mktemp)"
  python3 main.py --domain "$domain" --workload-size small --non-interactive --quiet "$request" | tee "$output_file"
  python3 - "$output_file" <<'PY'
from __future__ import annotations

import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
if data.get("status") != "passed":
    raise SystemExit(f"smoke failed: domain={data.get('domain')} status={data.get('status')} reason={data.get('reason')}")
PY
  rm -f "$output_file"
}

if [[ -n "${DEEPSEEK_API_KEY:-}${GEMINI_API_KEY:-}" ]]; then
  run_smoke cicd/pipeline "发布 xzs version 1.0"
else
  echo "skip live smoke: DEEPSEEK_API_KEY/GEMINI_API_KEY is not set"
fi
