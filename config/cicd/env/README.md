# config/cicd/env 文件职责说明

本目录放 CICD 路由需要的环境和平台参数。

- `environment_list.yaml`
  - 环境索引入口。
  - 应列出可用环境 profile 文件，以及各 profile 暴露哪些参数。

- `operation_list.yaml`
  - CICD 或运维操作索引入口。
  - 应列出支持的操作、操作 profile 路径、示例意图和基础必填信息。

- `jenkins.yaml`
  - Jenkins 连接和凭证引用配置。
  - 建议后续只保存凭证 ID 或变量名，避免直接保存明文敏感值。

- `gitlab.yaml`
  - GitLab 仓库、分支、项目路径等配置。
  - 建议后续只保存凭证引用，避免直接保存访问 token。

- `harbor.yaml`
  - Harbor 镜像仓库、项目、镜像名等配置。
  - 建议后续只保存凭证引用，避免直接保存密码。

- `k8s.yaml`
  - Kubernetes 集群、命名空间、副本数、端口、kubeconfig 路径等配置。

- `build.yaml`
  - 构建环境基础参数，例如 Maven、JDK、基础镜像版本。
