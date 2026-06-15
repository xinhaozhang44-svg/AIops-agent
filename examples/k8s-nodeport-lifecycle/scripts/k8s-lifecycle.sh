#!/bin/bash
set -euo pipefail

# Constants derived from converged parameters
NAMESPACE="hanshuaishuai"
DEPLOYMENT="hanshuaishuai-dp"
SERVICE="hanshuaishuai-dp-svc"
NODE_PORT=30080
CONTAINER_PORT=30080
LIVENESS_PATH="/metric"
READINESS_PATH="/metric2"
MANIFEST_DIR="k8s"
ROLLOUT_TIMEOUT="300s"

echo "===== Pre-flight checks ====="

# Check kubectl connectivity
if ! kubectl cluster-info >/dev/null 2>&1; then
    echo "ERROR: Cannot connect to Kubernetes cluster. Check kubeconfig."
    exit 1
fi

# Check that manifest files exist
if [ ! -f "${MANIFEST_DIR}/deployment.yaml" ] || [ ! -f "${MANIFEST_DIR}/service.yaml" ]; then
    echo "ERROR: Missing manifests in ${MANIFEST_DIR}/"
    exit 1
fi

echo "===== Dry-run validation ====="

# Server-side dry-run
kubectl apply --dry-run=server -n "${NAMESPACE}" -f "${MANIFEST_DIR}/deployment.yaml" -f "${MANIFEST_DIR}/service.yaml"

# Diff against live state (errors are non-fatal for missing resources)
set +e
kubectl diff -n "${NAMESPACE}" -f "${MANIFEST_DIR}/deployment.yaml" -f "${MANIFEST_DIR}/service.yaml"
DIFF_EXIT=$?
set -e
if [ $DIFF_EXIT -ne 0 ]; then
    echo "INFO: diff returned non-zero (changes detected or resource missing)"
else
    echo "INFO: No differences detected."
fi

# Check apply gate
APPLY_CHANGES_VAR="${APPLY_CHANGES:-false}"
if [ "$APPLY_CHANGES_VAR" != "true" ]; then
    echo "APPLY_CHANGES is not 'true'. Stopping after dry-run. No real changes applied."
    exit 0
fi

echo "===== Apply gate: APPLY_CHANGES=true ====="
echo "WARNING: You are about to apply real changes to namespace '${NAMESPACE}'."
read -p "Type 'yes' to confirm: " CONFIRM
if [ "$CONFIRM" != "yes" ]; then
    echo "Apply cancelled by user."
    exit 0
fi

echo "===== Applying manifests ====="
kubectl apply -n "${NAMESPACE}" -f "${MANIFEST_DIR}/deployment.yaml" -f "${MANIFEST_DIR}/service.yaml"

echo "===== Monitoring rollout status ====="
if kubectl rollout status deployment/"${DEPLOYMENT}" -n "${NAMESPACE}" --timeout="${ROLLOUT_TIMEOUT}"; then
    echo "Rollout completed successfully."
else
    echo "ERROR: Rollout failed or timed out."
    read -p "Rollout failed. Do you want to rollback? (yes/no): " ROLLBACK_CONFIRM
    if [ "$ROLLBACK_CONFIRM" == "yes" ]; then
        echo "Executing rollback..."
        kubectl rollout undo deployment/"${DEPLOYMENT}" -n "${NAMESPACE}"
        echo "Rollback initiated. Monitoring rollback status..."
        kubectl rollout status deployment/"${DEPLOYMENT}" -n "${NAMESPACE}" --timeout="${ROLLOUT_TIMEOUT}"
    fi
    exit 1
fi

echo "===== Verifying NodePort service ====="

# Obtain a worker node IP (ExternalIP preferred, otherwise InternalIP)
NODE_IP=""
# Try ExternalIP first
EXTERNAL_IPS=$(kubectl get nodes -o jsonpath='{.items[*].status.addresses[?(@.type=="ExternalIP")].address}' 2>/dev/null || true)
if [ -n "$EXTERNAL_IPS" ]; then
    # Take the first external IP
    NODE_IP=$(echo "$EXTERNAL_IPS" | awk '{print $1}')
else
    # Fallback to InternalIP
    INTERNAL_IPS=$(kubectl get nodes -o jsonpath='{.items[*].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null || true)
    if [ -n "$INTERNAL_IPS" ]; then
        NODE_IP=$(echo "$INTERNAL_IPS" | awk '{print $1}')
    fi
fi

if [ -z "$NODE_IP" ]; then
    echo "ERROR: Unable to obtain any node IP (ExternalIP or InternalIP). Please set NODE_IP manually or check cluster configuration."
    exit 1
fi

echo "Using node IP: ${NODE_IP}, NodePort: ${NODE_PORT}"

# Verify liveness endpoint
LIVENESS_URL="http://${NODE_IP}:${NODE_PORT}${LIVENESS_PATH}"
echo "Checking liveness at ${LIVENESS_URL}"
if curl -sf --max-time 10 "${LIVENESS_URL}" > /dev/null; then
    echo "Liveness probe OK."
else
    echo "WARNING: Liveness probe failed at ${LIVENESS_URL}"
fi

# Verify readiness endpoint
READINESS_URL="http://${NODE_IP}:${NODE_PORT}${READINESS_PATH}"
echo "Checking readiness at ${READINESS_URL}"
if curl -sf --max-time 10 "${READINESS_URL}" > /dev/null; then
    echo "Readiness probe OK."
else
    echo "WARNING: Readiness probe failed at ${READINESS_URL}"
fi

echo "===== Lifecycle completed ====="
