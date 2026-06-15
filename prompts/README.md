# prompts 文件职责说明

本目录可作为全局 prompt 占位目录。

当前配置已经按 route 拆到 `config/cicd`、`config/code_generation`、`config/system_ops` 下。后续可以决定：

- 继续把 prompt 放在全局 `prompts/`；
- 或按 route 放到各自 config 目录中。

建议最终保持一种方式，避免 route_planner 同时从多个位置找 prompt。
