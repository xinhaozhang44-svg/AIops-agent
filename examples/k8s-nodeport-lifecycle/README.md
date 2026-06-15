# K8s NodePort Lifecycle Example

This directory is a generated example artifact for a Kubernetes NodePort release workflow.

It demonstrates:

- Deployment and Service manifests for a NodePort workload
- Server-side `kubectl apply --dry-run=server`
- `kubectl diff` before real changes
- An explicit `APPLY_CHANGES=true` gate
- Manual confirmation before `kubectl apply`
- `kubectl rollout status`
- Optional rollback with `kubectl rollout undo`
- NodePort endpoint verification with `curl`

The example uses `nodePort: 30080`, which is inside the default Kubernetes NodePort range.

`run-summary.json` records the high-level generation context without committing raw runtime checkpoints.

Run the script from this directory:

```bash
bash scripts/k8s-lifecycle.sh
```

By default the script stops after dry-run validation. To apply real changes:

```bash
APPLY_CHANGES=true bash scripts/k8s-lifecycle.sh
```
