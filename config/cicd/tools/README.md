# config/cicd/tools 文件职责说明

本目录放 CICD 路由可调用工具的索引和 Python 封装。

- `tools.yaml`
  - 工具索引入口。
  - 应声明可用工具名、输入参数、输出字段、权限边界和适用 route。

- `k8s_tools.py`
  - Kubernetes 工具封装。
  - 预计提供获取 Pod、Deployment、Service 状态，以及应用 YAML 等能力。

- `docker_tools.py`
  - Docker 或镜像构建工具封装。
  - 预计提供 build、tag、push 等能力。

- `mysql_tools.py`
  - MySQL 工具封装。
  - 预计用于数据库连接检查、备份、初始化等场景。

- `log_tools.py`
  - 日志工具封装。
  - 预计用于日志查找、备份、清理和归档。
