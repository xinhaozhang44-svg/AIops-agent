# AI 运维 Agent

这是一个面向运维场景的 Agent 原型项目。它不是普通的“让大模型写一段脚本”，而是围绕运维落地过程做了完整链路：领域选择、参数收敛、参数一致性维护、步骤规划、产物生成、质量校验和自动修复。

项目的核心目标是：把一句自然语言运维需求，收敛成一份参数完整、结构清晰、可审计、尽量接近一键部署的运维产物包。

当前项目采用 domain-first 设计：用户显式选择运维领域，例如 CI/CD 流水线、Kubernetes 生命周期、容器镜像、日志处理、Linux 服务运维等。旧版 `--route` 路由入口已经不再作为主流程使用。

## 核心亮点

### 1. 参数收敛是项目核心

这个项目最大的差异点不是“能调用 LLM”，而是先把运维任务需要的参数收敛清楚，再让 LLM 基于稳定上下文生成产物。

运维产物能不能真正部署，关键不在于 YAML 或 Shell 写得像不像，而在于这些信息是否一致：

- 项目名、镜像名、镜像 tag 是否一致
- Harbor 地址、项目名、凭据 ID 是否一致
- Kubernetes namespace、workload、service、nodePort 是否一致
- Jenkins、GitLab、kubeconfig、Harbor credentials 是否正确引用
- Deployment、Service、Ingress、脚本之间是否互相匹配
- 用户本次输入、环境默认值、项目默认值是否冲突

所以项目把“参数收敛”放在产物生成之前：先形成可信的 `runtime_context`，再生成 Jenkinsfile、K8s YAML、Shell 脚本等产物。这样生成结果不是孤立代码片段，而是一组围绕同一份参数上下文生成的文件。

### 2. 参数架构可维护

参数不是散落在 prompt 里的文本，而是分层维护：

```text
config/registry/         参数注册表：参数名、别名、类型、敏感性、写回范围
config/param_values/     参数值：环境级参数、项目级参数、路由级参数
config/domains/          领域定义：每个 domain 需要哪些参数、生成哪些产物、遵守哪些规则
runtime_context          运行时上下文：本次任务最终收敛出来的参数集合
```

参数来源也不是单一的：

```mermaid
flowchart LR
    U[用户自然语言输入] --> R[参数解析]
    PV[config/param_values<br/>环境/项目默认值] --> R
    REG[config/registry<br/>参数 schema / aliases / sensitive] --> R
    D[config/domains<br/>required / optional params] --> R

    R --> M{是否缺参}
    M -- 是 --> Q[交互式补参]
    Q --> W[可选写回 param_values]
    W --> R
    M -- 否 --> C[收敛后的 runtime_context]

    C --> P[LLM 步骤规划]
    P --> A[生成可部署产物包]
```

这套结构解决的是运维自动化里非常实际的问题：同一个参数可能有多个叫法，环境参数和项目参数容易混在一起，敏感参数容易误写入脚本，生成产物之间容易出现名字不一致。

### 3. 维护参数一致性

项目提供了专门的一致性检查脚本：

```bash
python3 scripts/validate_domain_params.py
```

它会检查：

- registry 参数定义是否规范
- domain 引用的参数是否存在于 registry
- param_values 里的参数是否存在于 registry
- 项目级参数是否误写到非项目级位置
- 参数别名、敏感字段、写回范围等 schema 是否符合约束

这意味着扩展一个新运维领域时，不是随便多写几个 YAML，而是可以通过脚本检查配置有没有漂移、引用有没有断、参数有没有写错层级。

### 4. 生成目标是可部署产物包

项目生成的不是聊天回复，而是落盘产物。以 K8s / CI/CD 场景为例，目标产物包括：

- Jenkins Pipeline
- Dockerfile
- Kubernetes Deployment / Service / Ingress YAML
- 发布、回滚、校验 Shell 脚本
- dry-run、diff、rollout status、smoke test、rollback 逻辑
- artifact manifest 和运行摘要

这些文件围绕同一份参数上下文生成，目标是让产物具备“拿到后能审查、能 dry-run、能按步骤部署”的工程形态。

### 5. 有质量门禁和修复闭环

LLM 生成产物之后不会直接结束，项目后面还有两层检查：

- `judge`：检查完整性和一致性，例如文件是否缺失、参数是否冲突、产物之间是否互相矛盾。
- `critic`：检查风险，例如是否硬编码敏感信息、是否缺少人工确认、是否缺少回滚策略。

如果问题不需要用户补充信息，流程会把问题整理成 repair feedback，重新进入产物生成阶段，形成一个 repair loop。

## 项目架构

整体架构可以理解成：配置层定义运维能力边界，参数层收敛可部署上下文，运行层负责流程编排，LLM 负责规划和产物生成，本地质量门禁负责发现问题并触发修复。

```mermaid
flowchart TD
    U[用户自然语言需求] --> CLI[main.py CLI 入口]
    CLI --> D[domain-first 领域选择]

    D --> DL[加载领域能力地图<br/>config/domains/*.yaml]
    DL --> R[加载参数注册表<br/>config/registry/*.yaml]
    R --> PV[合并环境/项目参数<br/>config/param_values/]

    PV --> PR[参数解析与缺参识别<br/>param_resolver / clarifier]
    PR --> CONV[参数收敛与可选写回<br/>param_converger]
    CONV --> CTX[稳定运行上下文<br/>runtime_context]

    CTX --> PG[planner 参数审计<br/>planner_param_gate]
    PG --> SP[LLM 步骤规划<br/>step_planner]
    SP --> EX[分批生成产物<br/>executor]

    EX --> A[运维产物包<br/>Jenkinsfile / K8s YAML / Shell / README 等]
    A --> J[judge 完整性校验]
    J --> C[critic 风险审查]
    C --> OK{是否通过}

    OK -- 通过 --> OUT[写入 output/ 和 checkpoint]
    OK -- 未通过且可修复 --> RP[repair loop<br/>带反馈重新生成]
    RP --> EX
    OK -- 需要用户信息 --> Q[交互式补参]
    Q --> PR

    DL --> V[配置一致性校验<br/>scripts/validate_domain_params.py]
```

核心链路在 `core/repair_loop.py` 中串起来：

```text
加载 domain
  -> 加载 registry
  -> 合并 param_values
  -> 解析和收敛参数
  -> 交互补参/参数写回
  -> 生成执行步骤
  -> 生成运维产物
  -> judge 校验
  -> critic 审查
  -> repair loop 修复
```

## 当前能实现什么

当前项目已经具备一个运维 Agent 的主干能力，重点是把运维需求变成参数完整、可审计、可校验、可修复的工程产物。

### 1. 按运维领域组织能力

当前 `config/domains/` 中已经整理了多类运维领域：

```text
cicd/pipeline
k8s/lifecycle_ops
k8s/workload_troubleshoot
container/image_ops
container/docker_compose_ops
release/application
linux/server_ops
linux/service_ops
log/management
monitoring/alerting
observability/stack_ops
database/mysql_ops
redis/ops
nginx/config
middleware/tomcat_ops
network/diagnosis
tls/certificate_ops
backup/restore
```

这些 domain 不是简单的文本分类，而是和参数注册表、默认流程、产物约束、校验规则关联在一起。同样一句“发布服务”，在 CI/CD、K8s 生命周期、容器镜像等场景下会进入不同的参数体系和产物约束。

### 2. 自动识别缺参并补齐上下文

运行时会根据 domain 和 registry 判断当前任务缺什么参数。交互模式下可以让用户补参，并选择参数写回范围：

- 仅本次使用
- 全局环境参数
- 全局项目参数
- 路由环境参数
- 路由项目参数

这让项目具备持续沉淀参数的能力：第一次需要人工补齐，后续同类项目可以复用配置，减少重复输入。

### 3. 生成多文件运维产物

当前可以生成的产物类型包括：

- Jenkins Pipeline
- Dockerfile
- Kubernetes Deployment / Service / Ingress 等 YAML
- Shell 运维脚本
- 发布、回滚、校验类说明文档
- 产物 manifest 和运行摘要

生成结果会写入 `output/`，checkpoint 会记录每个阶段的输入输出，方便排查 LLM 哪一步规划错了、哪个参数缺了、哪轮 repair 改了什么。

### 4. 对产物做一致性检查

项目会检查生成产物之间是否自洽，例如：

- Deployment 和 Service 名称是否一致
- Service port、targetPort、nodePort 是否符合参数
- 脚本引用的 YAML 文件是否真实存在
- 生成说明和实际文件是否矛盾
- 是否出现未声明的 IP、域名、凭据或敏感字段

这类检查能体现项目价值：它不是只会生成文件，而是会审查生成结果能不能真正落地。

### 5. 保留可展示示例

`examples/k8s-nodeport-lifecycle/` 中保留了一份 Kubernetes NodePort 发布示例，包含：

- Deployment
- Service
- 生命周期脚本
- 运行摘要

这个示例展示的是 NodePort 发布流程，包括 dry-run 校验、diff、人工确认、apply、rollout status、失败回滚和访问验证。

## 当前状态

这是一个可运行的原型项目，不是完整商业化平台。

目前已经完成：

- 基于 `--domain` 的领域入口
- YAML 领域能力地图
- 参数注册表和参数值分层管理
- 参数解析、缺参识别、交互补参、可选写回
- 基于 LLM 的步骤规划
- 分批生成运维产物
- judge / critic 质量门禁
- repair loop 自动修复
- checkpoint 阶段记录
- 本地验证脚本，覆盖语法编译、领域配置一致性和单元测试

已经清理的旧设计：

- 旧的 `--route` 入口不再作为当前主接口
- 旧 route planner 相关测试已经删除，当前项目按显式 domain 运行

## 快速开始

安装依赖：

```bash
python3 -m pip install -r requirements.txt
```

执行本地验证：

```bash
bash scripts/local_verify.sh
```

运行一个 CI/CD 领域请求：

```bash
python3 main.py --domain cicd/pipeline --workload-size small --non-interactive "发布 xzs version 1.0"
```

主流程在规划和产物生成阶段会调用 LLM。真实运行前需要配置一个模型供应商：

```bash
export DEEPSEEK_API_KEY="..."
# 或者
export GEMINI_API_KEY="..."
```

如果没有配置 LLM key，`scripts/local_verify.sh` 仍然会执行编译检查、领域配置一致性检查和单元测试，只会跳过 live smoke。

## 示例产物

仓库中保留了一份整理过的示例产物：

```text
examples/k8s-nodeport-lifecycle/
```

包含内容：

- `k8s/deployment.yaml`
- `k8s/service.yaml`
- `scripts/k8s-lifecycle.sh`
- `run-summary.json`

这个示例展示的是 Kubernetes NodePort 发布流程，包括 dry-run 校验、diff、人工确认、apply、rollout status、失败回滚和访问验证。

## 脚本说明

仓库维护脚本：

- `scripts/local_verify.sh`：本地验证脚本，用于检查这个仓库本身，不是 Agent 生成出来的 CI/CD 流水线。
- `scripts/validate_domain_params.py`：检查 `config/registry/`、`config/domains/`、`config/param_values/` 之间的参数一致性。

手工辅助脚本：

- `scripts/cicd_harbor_smoke.py`：手工 Harbor 冒烟脚本，会读取配置、构建镜像、推送 Harbor 并检查镜像 tag。它依赖 Maven、Docker、Harbor 访问权限和本地项目路径，不属于主流程。
- `scripts/run_backup_artifact.py`：运行旧版生成的备份脚本，并把执行结果写入 `runtime/`。这是旧产物辅助脚本，不属于当前 domain-first 主流程。

## 目录结构

```text
config/domains/          运维领域定义
config/registry/         参数注册表
config/param_values/     可复用的环境级、项目级参数值
core/                    参数收敛、规划、执行、校验、修复主逻辑
examples/                整理后的生成产物示例
scripts/                 本地验证脚本和手工辅助脚本
tests/                   当前仍保留的单元测试和黑盒测试
```

以下目录属于运行时输出，不提交到 Git：

```text
runtime/
output/
```

## 本地验证

Linux 下可以按下面顺序验证：

```bash
python3 -m compileall -q core scripts main.py llm.py
python3 scripts/validate_domain_params.py
python3 -m unittest discover -s tests -v
bash scripts/local_verify.sh
```

## 项目价值

这个项目主要体现的是运维 Agent 的工程化能力：

- 用 domain 定义运维场景边界，避免一个大 prompt 处理所有问题。
- 用 registry 管理参数名、别名、类型、敏感性和写回范围。
- 用 param_values 沉淀环境级、项目级参数，让同类任务可以复用上下文。
- 用参数收敛保证生成产物基于同一份上下文，减少名称、端口、凭据、镜像等信息不一致。
- 用 planner 把自然语言需求拆成执行步骤。
- 用 artifact generator 生成 Jenkinsfile、K8s YAML、Shell 脚本等可落盘产物。
- 用 judge、critic、repair loop 做本地质量检查和自动修复。

它展示的不是“会写脚本”，而是把运维经验沉淀成参数体系、领域能力地图、产物约束、质量门禁和修复闭环。

## 当前边界

当前项目仍然是原型，不是完整生产平台：

- 不是多租户 Web 平台
- 不是实时执行生产变更的自动化系统
- 不是完全脱离人工确认的发布机器人
- 不是所有 domain 都已经达到同等深度
- LLM 生成质量仍然需要 judge、critic 和人工复核兜底

这个边界是有意保留的：运维场景里真正有价值的是可控生成、可审查、可回滚，而不是无确认地直接执行生产变更。
