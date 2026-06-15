#!/usr/bin/env bash
set -euo pipefail

NAMESPACE="${NAMESPACE:-${namespace}}"
DEPLOYMENT="${DEPLOYMENT:-${project_name}}"
SERVICE="${SERVICE:-${project_name}}"
KUBECONFIG="${KUBECONFIG:-${HOME}/.kube/config}"
HEALTH_PATH="${HEALTH_PATH:-${health_check_path}}"
METRICS_PATH="${METRICS_PATH:-${metrics_path}}"
LOCAL_PORT="${LOCAL_PORT:-${local_port}}"
TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-60}"
RETRIES="${RETRIES:-5}"
KUBECTL_BIN="${KUBECTL_BIN:-kubectl}"

die() {
    echo "ERROR: $*" >&2
    exit 1
}

log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

KUBECTL_CMD=("$KUBECTL_BIN")
if [[ -n "${KUBECONFIG}" ]]; then
    KUBECTL_CMD+=(--kubeconfig="$KUBECONFIG")
fi

log "Checking rollout status for deployment/${DEPLOYMENT}"
"${KUBECTL_CMD[@]}" rollout status deployment/"${DEPLOYMENT}" -n "${NAMESPACE}" --timeout=5m

log "Waiting for pods to become Ready"
"${KUBECTL_CMD[@]}" wait --for=condition=ready pod -l app="${DEPLOYMENT}" -n "${NAMESPACE}" --timeout=300s
"${KUBECTL_CMD[@]}" get pods -l app="${DEPLOYMENT}" -n "${NAMESPACE}"

PF_PID_FILE="$(mktemp /tmp/port-forward-pid.XXXXXX)"
"${KUBECTL_CMD[@]}" port-forward "svc/${SERVICE}" "${LOCAL_PORT}:${container_port}" -n "${NAMESPACE}" >/tmp/port-forward.log 2>&1 &
PF_PID=$!
echo "$PF_PID" > "$PF_PID_FILE"

cleanup() {
    if [[ -f "$PF_PID_FILE" ]]; then
        kill "$(cat "$PF_PID_FILE")" 2>/dev/null || true
        rm -f "$PF_PID_FILE"
    fi
}
trap cleanup EXIT
sleep 2

check_endpoint() {
    local path="$1"
    local label="$2"
    local code="000"
    for i in $(seq 1 "$RETRIES"); do
        code="$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 10 --max-time "$TIMEOUT_SECONDS" "http://localhost:${LOCAL_PORT}${path}" || echo "000")"
        if [[ "$code" == "200" ]]; then
            log "${label} endpoint returned 200"
            return 0
        fi
        log "${label} endpoint returned ${code}; retry ${i}/${RETRIES}"
        sleep 5
    done
    die "${label} endpoint failed; last status=${code}"
}

check_endpoint "$HEALTH_PATH" "health"
check_endpoint "$METRICS_PATH" "metrics"
log "Rollout and smoke checks passed"
