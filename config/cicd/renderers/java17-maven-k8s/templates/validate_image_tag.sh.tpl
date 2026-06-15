#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <image_tag>" >&2
    exit 1
fi

TAG="$1"
PATTERN='^git-[0-9a-fA-F]{7,}$'

if [[ "$TAG" =~ $PATTERN ]]; then
    echo "[PASS] image tag ${TAG} matches git-<short-sha>"
else
    echo "[FAIL] image tag ${TAG} must match git-<at-least-7-hex-chars>" >&2
    exit 1
fi
