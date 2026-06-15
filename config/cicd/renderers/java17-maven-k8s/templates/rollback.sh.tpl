#!/usr/bin/env bash
set -euo pipefail

NAMESPACE="${NAMESPACE:-${namespace}}"
DEPLOYMENT="${DEPLOYMENT:-${project_name}}"
KUBECONFIG="${KUBECONFIG:-${HOME}/.kube/config}"
ROLLBACK_IMAGE="${ROLLBACK_IMAGE:-}"

log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

command -v kubectl >/dev/null 2>&1 || die "kubectl is required"

KUBECTL_CMD=(kubectl)
if [[ -n "${KUBECONFIG}" ]]; then
    KUBECTL_CMD+=(--kubeconfig="$KUBECONFIG")
fi

if [[ -n "$ROLLBACK_IMAGE" ]]; then
    log "Rolling back ${DEPLOYMENT} to image ${ROLLBACK_IMAGE}"
    "${KUBECTL_CMD[@]}" set image deployment/"${DEPLOYMENT}" "${DEPLOYMENT}"="${ROLLBACK_IMAGE}" -n "${NAMESPACE}"
else
    log "Rolling back ${DEPLOYMENT} to previous revision"
    "${KUBECTL_CMD[@]}" rollout undo deployment/"${DEPLOYMENT}" -n "${NAMESPACE}"
fi

"${KUBECTL_CMD[@]}" rollout status deployment/"${DEPLOYMENT}" -n "${NAMESPACE}" --timeout=300s
"${KUBECTL_CMD[@]}" wait --for=condition=available deployment/"${DEPLOYMENT}" -n "${NAMESPACE}" --timeout=120s

CURRENT_IMAGE="$("${KUBECTL_CMD[@]}" get deployment "${DEPLOYMENT}" -n "${NAMESPACE}" -o jsonpath='{.spec.template.spec.containers[0].image}')"
log "Rollback completed. Current image: ${CURRENT_IMAGE}"
