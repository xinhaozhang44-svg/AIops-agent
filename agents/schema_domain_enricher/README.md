# schema_domain_enricher

独立的参数 schema 与 domain 补全 agent。

职责：

1. 基于一次任务的用户需求、route、planner 输出、runtime 参数、planner gate 候选参数观测，生成 registry schema 并写回 `config/registry/<namespace>.yaml`。
2. 在提供 `domain_id/domain` 时，为对应 domain 生成追加型 patch 并写回 `config/domains/*.yaml`。

安全边界：

- registry 按参数 namespace 写回，例如 `k8s.cpu_limit` 写入 `config/registry/k8s.yaml`。
- domain 默认只允许追加 `params.required/optional`、`llm_domain.flow/artifacts/generation_rules/acceptance_rules`。
- domain 删除、覆盖、改名、替换会进入 `requires_confirmation`，不会自动落盘，除非显式传 `--allow-domain-delete`。
- 写回前会使用现有 registry/domain 校验逻辑验证结构。
- 候选池 `allowed_params` 包含所有 planner gate 回答，包括 `scope=runtime_only` 的一次性观测。
- 只有 `param_value_write_allowed=true` 的候选会写入 param_values，并且 LLM 输出的 `param_value_mappings` 必须逐项映射到 registry param_id。
- Python 会校验可写候选的 `scope`、`target_path`、`project_id`、registry `write_back_target` 一致；不一致时拒绝全部写回。

CLI 示例：

```bash
python3 -m agents.schema_domain_enricher.agent runtime/schema_domain_enricher/task.json --domain-id k8s/lifecycle_ops --dry-run
```
