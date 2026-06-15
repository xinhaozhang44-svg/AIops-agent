# config/cicd/build_methods 文件职责说明

本目录放不同构建方式的 profile。

- `maven_build.yaml`
  - Java/Maven 项目的构建方式配置。
  - 预计保存 Maven 命令、JDK 要求、产物路径、Docker 构建上下文等。

- `fastapi_build.yaml`
  - Python/FastAPI 项目的构建方式配置。
  - 预计保存依赖安装、启动命令、镜像构建方式、健康检查端口等。

- `docker_build.yaml`
  - 通用 Docker 构建方式配置。
  - 预计保存 Dockerfile 路径、build args、镜像 tag 规则等。
