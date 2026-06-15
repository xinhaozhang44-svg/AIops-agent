#!/usr/bin/env bash
set -euo pipefail

KUBECONFIG="${KUBECONFIG:-${HOME}/.kube/config}"
NAMESPACE="${NAMESPACE:-${namespace}}"
APPLY_CHANGES="${APPLY_CHANGES:-false}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOYMENT_FILE="${DEPLOYMENT_FILE:-$SCRIPT_DIR/deployment.yaml}"
SERVICE_FILE="${SERVICE_FILE:-$SCRIPT_DIR/service.yaml}"

: "${IMAGE_REGISTRY:?IMAGE_REGISTRY is required, e.g. harbor.example.com/agent}"
: "${IMAGE_NAME:?IMAGE_NAME is required}"
: "${IMAGE_TAG:?IMAGE_TAG is required}"

log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

command -v kubectl >/dev/null 2>&1 || { log "kubectl is required"; exit 1; }
command -v envsubst >/dev/null 2>&1 || { log "envsubst is required"; exit 1; }

TMPDIR="$(mktemp -d /tmp/k8s-deploy-XXXXXX)"
trap 'rm -rf "$TMPDIR"' EXIT

export IMAGE_REGISTRY IMAGE_NAME IMAGE_TAG
envsubst < "$DEPLOYMENT_FILE" > "$TMPDIR/deployment.yaml"
envsubst < "$SERVICE_FILE" > "$TMPDIR/service.yaml"

KUBECTL_CMD=(kubectl)
if [[ -n "${KUBECONFIG}" ]]; then
    KUBECTL_CMD+=(--kubeconfig="$KUBECONFIG")
fi

log "Prepared manifests for image ${IMAGE_REGISTRY}/${IMAGE_NAME}:${IMAGE_TAG}"

if [[ "$APPLY_CHANGES" != "true" ]]; then
    log "Running server-side dry-run"
    "${KUBECTL_CMD[@]}" apply -f "$TMPDIR/deployment.yaml" -f "$TMPDIR/service.yaml" --dry-run=server -n "$NAMESPACE"
    log "Running diff"
    "${KUBECTL_CMD[@]}" diff -f "$TMPDIR/deployment.yaml" -f "$TMPDIR/service.yaml" -n "$NAMESPACE" || true
    log "Dry-run completed; no cluster changes were applied"
else
    log "Applying manifests to namespace=${NAMESPACE}"
    "${KUBECTL_CMD[@]}" apply -f "$TMPDIR/deployment.yaml" -f "$TMPDIR/service.yaml" -n "$NAMESPACE"
fi
