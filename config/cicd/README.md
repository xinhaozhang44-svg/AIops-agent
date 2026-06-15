# config/cicd 文件职责说明

本目录放 CICD 路由的全部配置。

## 子目录职责

- `project/`
  - 项目级 profile，例如项目名、仓库地址、分支、构建路径、部署命名等。

- `env/`
  - 环境级 profile，例如 Jenkins、GitLab、Harbor、Kubernetes、构建环境参数。
  - `environment_list.yaml` 应作为环境索引入口。
  - `operation_list.yaml` 应作为 CICD 可支持操作索引。

- `build_methods/`
  - 构建方式 profile，例如 Maven、FastAPI、Docker 构建。
  - 用于告诉 planner/executor 不同项目如何构建。

- `tools/`
  - CICD 路由允许使用的工具清单和工具封装。
  - `tools.yaml` 应作为工具索引入口。

- `renderers/`
  - 模板渲染器。
  - 负责把 runtime 参数清单渲染成 Jenkinsfile、Kubernetes YAML 等产物。

- `templates/`
  - Jinja2 模板文件。
  - 只描述最终产物格式，不负责参数查找。
