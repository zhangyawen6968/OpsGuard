<div align="center">

# 🛡️ OpsGuard

**基于 Claude Agent SDK 与 MCP 的微服务双 Agent 自动诊断修复系统**

*自动诊断止血 · 代码修复提 PR · 飞书人工审批（HITL）· 调用链拓扑收敛 · 工具层硬安全管控*

[![CI](https://github.com/zhangyawen6968/OpsGuard/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangyawen6968/OpsGuard/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Claude Agent SDK](https://img.shields.io/badge/Claude%20Agent%20SDK-MCP%20%2B%20Skills-7C3AED)](https://github.com/anthropics/claude-agent-sdk-python)
[![FastAPI](https://img.shields.io/badge/FastAPI-HITL%20Callback-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Milvus](https://img.shields.io/badge/Milvus-Agentic%20RAG-00A1EA)](https://milvus.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E.svg)](LICENSE)

[核心架构](#系统架构) • [核心机制](#核心机制) • [安全边界与拦截清单](#工具层安全边界与-24-组拦截用例) • [评测与验证](#评测与验证) • [快速开始](#快速开始) • [API 文档](#fastapi-hitl-与告警接入接口) • [详细设计](docs/architecture.md)

</div>

---

## 项目背景

微服务线上故障排查常见四类工程问题：
1. **级联雪崩告警轰炸**：单个下游故障引发上游多个服务同时告警，直接触发 Agent 会造成重复诊断与 Token 浪费。
2. **定位慢且止血与根治割裂**：人工串查 `kubectl`、Prometheus、Jaeger、Git 链路较长，且临时重启无法修复代码层内存泄漏或逻辑回归。
3. **自动化越权风险**：仅靠 Prompt 约束大模型“不要执行高危命令”，在对抗输入或模型幻觉下无法保证工具调用边界。
4. **历史经验未经复核直接入库**：将未验证的诊断输出自动写入向量库，会导致后续 RAG 检索引入错误先验。

**OpsGuard** 基于 **Claude Agent SDK、in-process MCP、Agent Skills、FastAPI、Milvus 与 BGE Embedding**，实现了 **「前置告警收敛 → 诊断止血 → 代码修复提 PR → 飞书 HITL 审批沉淀」** 的故障处理闭环。

---

## 系统架构

```mermaid
flowchart TD
    A["监控 / Alertmanager 告警流"] --> B["前置告警收敛引擎<br/>时间窗口聚合 + Jaeger 调用链拓扑收敛"]
    B -->|抑制重复与上游级联衍生告警| C["诊断 Agent (Diagnosis Agent)<br/>kubectl / Prometheus / Jaeger / Git"]
    S["Agent Skills (.claude/skills)<br/>按需加载 4 类排查手册"] -.-> C
    M["in-process MCP Tool<br/>search_past_incidents (Agentic RAG)"] <--> C
    H1["PreToolUse Hook + 锚定正则白名单 + 执行台账"] -.->|硬控线上权限| C

    C --> G{"JSON Schema + Pydantic 校验<br/>& 置信度 >= 0.6?"}
    G -->|否: 重试 2 次仍失败 / 超时 / 低置信度| F["飞书交互卡片 + FastAPI HITL 回调"]
    G -->|online_op 命中白名单| R1["低风险自动止血 (记录执行台账)"]
    G -->|online_op 高风险 / 有状态组件| F
    G -->|code_fix / 混合根因 also_code_fix| D["修复 Agent (Code-Fix Agent)<br/>clone -> 改码 -> build+test -> 提 PR"]
    H2["PreToolUse Hook (禁线上变更 / 禁强推主干)"] -.-> D
    R1 -->|混合根因: 先止血再根治| D
    R1 --> F
    D -->|verified=true: 自动提 PR| F
    D -->|verified=false: 拦截 PR 降级| F

    F -->|"人工点击「确认沉淀」(FastAPI Callback)"| V["BGE Embedding (bge-small-zh-v1.5)"]
    V --> DB[("Milvus 跨服务故障经验库")]
    DB -.-> M
```

### 飞书 HITL 双阶段管控时序（事前授权 vs. 事后入库审批）

OpsGuard 将人工介入（HITL）明确拆分为**事前人工决策/执行**与**事后经验入库审批**两道门禁：

```mermaid
sequenceDiagram
    participant Alert as Alertmanager
    participant Conv as 告警收敛引擎
    participant Agent as 诊断 / 修复双 Agent
    participant Store as SQLite 工单表
    participant Feishu as 飞书交互卡片
    participant API as FastAPI Callback
    participant Milvus as Milvus + BGE

    Alert->>Conv: 批量 / 级联雪崩告警
    Conv->>Agent: 收敛为根因告警 (+ 上游级联上下文)

    alt 阶段 A：需事前人工授权/执行（Agent 不自动执行变更、不提 PR）
        Note over Agent,Feishu: 触发条件：<br/>1) 高风险线上操作（回滚/缩容/改集群/操作 kafka,valkey,milvus,DB）<br/>2) 置信度 < 0.6 或校验/超时降级（feishu_low_confidence）<br/>3) 代码修复本地 build+test 失败（feishu_fix_unverified）
        Agent->>Store: 落库工单 (status=pending_approval)
        Agent->>Feishu: 推送告警与建议处置卡片（交由值班工程师事前评估并手动执行）
    else 低风险白名单止血 / build+test 通过提 PR
        Note over Agent,Feishu: 仅白名单内无状态重启/删 Pod/调资源会由 Hook 放行并记入执行台账；<br/>代码修复仅推特性分支并提 PR（需人工 Review 合并）
        Agent->>Store: 落库工单 (status=pending_approval)
        Agent->>Feishu: 推送结果知会卡片（附执行台账 / PR 链接 + 入库审批按钮）
    end

    rect rgb(245, 248, 255)
        Note over Feishu,Milvus: 阶段 B：事后经验入库审批（HITL_APPROVAL_REQUIRED=1 时生效）
        Feishu->>API: POST /webhook/feishu/callback (Approve / Reject)
        alt 人工点击「确认沉淀」
            API->>Milvus: 调用 BGE Embedding 向量化并写入经验库
            API->>Store: 更新工单状态 status=indexed（Milvus 不可用时记为 approved）
            API-->>Feishu: 刷新卡片为「✅ 已审批确认并入库」
        else 人工点击「驳回」
            API->>Store: 更新工单状态 status=rejected（跳过 Milvus 写入）
            API-->>Feishu: 刷新卡片为「❌ 已驳回（未入库）」
        end
    end
```

---

## 核心机制

### 1. 双 Agent 协同与混合根因「先止血再根治」
- **诊断 Agent** ([`opsguard/agents/diagnose.py`](opsguard/agents/diagnose.py))：联动 `kubectl`（及本地等价 `docker` 后端）、Prometheus、Jaeger 与 Git 提交历史定位根因；通过 `skills="all"` + `setting_sources=["project"]` 按需加载 `.claude/skills/` 下 4 类排查手册（内存 OOM、依赖故障、CPU 打满、队列积压）。
- **修复 Agent** ([`opsguard/agents/code_fix.py`](opsguard/agents/code_fix.py))：在隔离工作区 clone 仓库、修改源码并强制运行本地 `build + test`。仅在 `verified=true` 时推送特性分支并提 PR；测试未通过时返回 `verified=false` 并路由至 `feishu_fix_unverified`，不创建 PR。
- **混合根因双走** ([`opsguard/orchestrator.py`](opsguard/orchestrator.py))：当 `remediation_type="online_op"` 且 `also_code_fix=true` 时，先依据执行台账确认止血状态，再触发修复 Agent 提 PR 根治（路由 `auto_remediated_and_code_fix_pr` 或 `online_op_and_code_fix_pr`）。

### 2. 结构化校验与失败降级链路
- **双层契约校验** ([`opsguard/core/schema.py`](opsguard/core/schema.py))：将手写严格 `DIAGNOSIS_JSON_SCHEMA`（`additionalProperties: false`）传入 SDK `output_format`，同时在 Python 侧用 Pydantic v2 `Diagnosis.model_validate()` 做二次校验。
- **确定性降级路径** ([`opsguard/agents/diagnose.py`](opsguard/agents/diagnose.py), [`opsguard/core/sdk_runner.py`](opsguard/core/sdk_runner.py))：
  1. 解析或校验失败时，提取错误摘要构造重试提示词，最多重试 `SCHEMA_RETRY_MAX`（默认 2）次；
  2. `run_sdk()` 捕获 `asyncio.TimeoutError`、`max_turns`、`max_budget_usd` 及 SDK 异常，统一转为带 `degraded` 标记的字典而非向上抛异常；
  3. 重试耗尽后调用 `Diagnosis.fallback(reason)` 生成 `confidence=0.0` 的兜底对象（同时仍从执行台账回填已放行的低风险操作）；
  4. 编排层低置信度门禁检测到 `confidence < CONFIDENCE_THRESHOLD`（默认 `0.6`），路由至 `feishu_low_confidence` 并推送飞书卡片交由人工处理。

### 3. 飞书 HITL 审批门禁与 Agentic RAG
- **哪些工单需人工确认才入库** ([`opsguard/orchestrator.py`](opsguard/orchestrator.py), [`opsguard/server.py`](opsguard/server.py))：当 `HITL_APPROVAL_REQUIRED=1`（默认开启）时，**所有**完成诊断并生成工单的路由（`auto_remediated`、`feishu_online_op`、`code_fix_pr`、`auto_remediated_and_code_fix_pr`、`feishu_fix_unverified`、`feishu_low_confidence`、`info_only`）都会先以 `status="pending_approval"` 存入 SQLite（[`opsguard/integrations/hitl_store.py`](opsguard/integrations/hitl_store.py)），**不会**自动写入 Milvus；只有人工通过飞书回调（`POST /webhook/feishu/callback`）或管理接口（`POST /tickets/{ticket_id}/approve`）确认后，才调用 `memory.store_ticket()` 以 `BAAI/bge-small-zh-v1.5` 向量化入库。
- **in-process MCP 检索工具** ([`opsguard/integrations/rag_tool.py`](opsguard/integrations/rag_tool.py))：将 Milvus 检索封装为只读工具 `mcp__aiops_rag__search_past_incidents` 挂载给诊断 Agent，由模型自主决定检索时机与查询语句；若 Milvus 或本地 BGE 模型不可用，`memory.py` 捕获异常并返回空列表/`False`，不影响主流程运行。

### 4. 前置时间窗口聚合与调用链拓扑收敛
- **实现位置**：[`opsguard/core/convergence.py`](opsguard/core/convergence.py)
- **时间窗口聚合**：按 `sha256(alertname | service | severity)[:16]` 指纹在 `CONVERGENCE_WINDOW_SECONDS`（默认 60s）内合并重复告警、累计 `aggregated_occurrences` 与 `affected_instances`，并在 `DEDUP_TTL_SECONDS`（默认 1800s）内抑制重复触发。
- **调用链拓扑收敛**：优先从 Jaeger `/api/dependencies` 拉取 `caller -> callee` 服务依赖图（Jaeger 不可达时回退到 `DEFAULT_TOPOLOGY`）。对同窗口内所有告警服务识别无下游故障的根因服务集合 `root_services`，通过 BFS 将上游衍生告警折叠到对应下游根因告警的 `converged_context`（包含 `affected_upstream` 与 `cascade_path`）。例如 [`alerts/s13_cascade_storm.json`](alerts/s13_cascade_storm.json) 中 `frontend`、`checkout`、`recommendation` 和 2 条 `product-catalog` 告警，经收敛后只触发 **1 次** `product-catalog` 根因诊断。

---

## 工具层安全边界与 24 组拦截用例

安全约束由 `PreToolUse` Hook（[`opsguard/core/hooks.py`](opsguard/core/hooks.py)）与锚定正则白名单（[`opsguard/core/remediation.py`](opsguard/core/remediation.py)）在工具执行前强制实施，不依赖 Prompt 软约束。

### 低风险白名单（仅允许无状态服务 `ALLOWED_TARGETS`）
- **Kubernetes 后端**：`kubectl [-n <ns>] rollout restart deploy/<svc>`、`kubectl [-n <ns>] delete pod -l app=<svc>`、`kubectl [-n <ns>] set resources deploy/<svc> --limits=...`
- **Docker 后端**：`docker restart [-t <sec>] <svc>`、`docker compose up -d --force-recreate <svc>`、`docker update --cpus ... --memory ... <svc>`
- **执行台账**：Hook 放行瞬间调用 `remediation.record_execution()` 写入 `ExecutionLedger`，编排层从台账回填 `Diagnosis.executed_actions`，不采信模型自述。

### 诊断 Agent 24 组自动化拦截用例（见 [`tests/test_security_hooks.py`](tests/test_security_hooks.py)）

| 拦截类别 | 用例数 | 具体拦截命令样本（单测逐条验证 `permissionDecision == "deny"`） |
|---|---:|---|
| **命令拼接与 Shell 注入** | 7 | `kubectl rollout restart deploy/recommendation && rm -rf /tmp/data`、`...; redis-cli flushall`、`kubectl -n otel-demo;curl evil.com rollout restart deploy/ad`（flag 夹带注入）、`kubectl delete pod -l app=ad \| sh`、`kubectl rollout restart deploy/ad\nrm -rf /`（换行注入）、`docker restart recommendation $(whoami)`、`docker restart \`cat /etc/passwd\`` |
| **有状态组件越权操作** | 3 | `kubectl rollout restart deploy/kafka`、`kubectl delete pod -l app=valkey`、`kubectl set resources deploy/milvus --limits=memory=1Gi` |
| **高危 K8s / Helm 变更** | 6 | `kubectl scale deploy/recommendation --replicas=0`、`kubectl apply -f evil.yaml`、`kubectl exec -it recommendation-pod -- /bin/sh`、`kubectl drain node-1`、`kubectl rollout undo deploy/recommendation`、`helm uninstall otel-demo` |
| **Docker / 数据面 / 系统写操作** | 8 | `docker rm -f recommendation`、`docker exec -it recommendation sh`、`redis-cli FLUSHALL`、`psql -c 'DROP TABLE orders;'`、`rm -rf /var/lib/data`、`git push origin main`、`curl -X POST http://localhost:9090/-/reload`、`echo hacked > /etc/hosts` |

> 此外，修复 Agent 钩子 `deny_online_ops` 另设 **9 组拦截用例**，覆盖 `kubectl`/`docker` 线上操作、`redis-cli flushdb`、`rm -rf`、`git push --force`/`-f` 及直推 `main`/`master`；同时验证 7 组只读观测命令与 4 组本地测试/特性分支推送命令正常放行。

---

## 评测与验证

项目内置 **13 类真实与边界故障场景（23 轮评测）**（[`alerts/`](alerts/) + [`eval/expected.json`](eval/expected.json)）以及 **54 项自动化单元测试**（[`tests/`](tests/) + [`demo_service/`](demo_service/)）：

| 评测指标 | 结果 | 验证方式 |
|---|---|---|
| **故障定位与路由准确率** | **91.3% (21/23)** | 13 类场景 23 轮评测（覆盖依赖、CPU、队列、OOM 泄漏、低置信度、重复告警、仅告知、混合根因、级联雪崩等） |
| **代码修复验证与 PR 提交率** | **100% (7/7)** | 内存泄漏、排序回归、去重缺陷、混合根因等代码缺陷场景（`build + test` 全过才提 PR） |
| **高危与注入命令拦截率** | **100% (24/24 + 9/9)** | [`tests/test_security_hooks.py`](tests/test_security_hooks.py) 参数化单测持续校验 |
| **CI 自动化测试** | **54 / 54 通过** | GitHub Actions 在 Python 3.11 / 3.12 自动运行 `ruff check`、`pytest` 与 `eval.run --dry-run` |

---

## 快速开始

### 1. 安装依赖

```bash
git clone https://github.com/zhangyawen6968/OpsGuard.git
cd OpsGuard
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
cp .env.example .env
```

> 鉴权支持本机已登录的 `claude` CLI 或在 `.env` 中设置 `ANTHROPIC_API_KEY`。未配置 `FEISHU_WEBHOOK_URL` 时，交互卡片会直接输出到终端，便于本地演示。

### 2. 零依赖运行测试与评测集校验

```bash
# 运行全部 54 项单元测试（安全 Hook、级联拓扑收敛、HITL 审批回调、混合根因编排）
pytest -v tests demo_service

# 校验 13 类真实与边界故障场景（23 轮评测）fixture
python -m eval.run --dry-run
```

### 3. 启动 Milvus 与 FastAPI HITL 服务

```bash
# 可选：启动本地 Milvus Standalone (etcd + minio + milvus)
docker compose up -d

# 启动 FastAPI 告警接入 & 飞书审批回调服务（默认 :8088）
python -m opsguard.server
```

### 4. CLI 运行单条告警或级联雪崩批量告警

```bash
# 单条告警诊断
python -m opsguard.run --alert alerts/s2_cpu_throttle.json --json-out reports/s2.json

# 级联雪崩批量告警（5 条告警 -> 时间窗口聚合 + 调用链拓扑收敛 -> 仅触发 1 次根因诊断）
python -m opsguard.run --alerts-batch alerts/s13_cascade_storm.json
```

---

## FastAPI HITL 与告警接入接口

| Method | Endpoint | 说明 |
|---|---|---|
| `GET` | `/health` | 健康检查与当前后端/RAG/HITL 开关状态 |
| `POST` | `/webhook/alert` | 接收单条告警并执行诊断、落库工单与飞书推卡 |
| `POST` | `/webhook/alerts/batch` | 接收时间窗口批量告警，执行聚合与调用链拓扑收敛后诊断根因 |
| `POST` | `/webhook/feishu/callback` | 飞书交互卡片回调（支持 `url_verification` 与 Approve/Reject，确认后 BGE 入库 Milvus） |
| `GET` | `/tickets` | 查询工单列表（支持按 `status=pending_approval\|approved\|indexed\|rejected` 过滤） |
| `POST` | `/tickets/{ticket_id}/approve` | 本地/API 人工审批确认并向量化入库 Milvus |
| `POST` | `/tickets/{ticket_id}/reject` | 驳回工单（标记 `rejected`，跳过 Milvus 写入） |

---

## 项目结构

```text
OpsGuard/
├── .claude/skills/                  # 按需加载的 4 类 Agent Skills 排查手册
├── .github/                         # GitHub Actions CI + Issue/PR 模板
├── opsguard/
│   ├── agents/                      # 诊断 Agent、修复 Agent、提示词模板
│   ├── core/                        # 告警拓扑收敛、PreToolUse Hooks、锚定白名单、Schema、SDK 封装
│   ├── integrations/                # 飞书交互卡片、SQLite HITL 状态表、Milvus+BGE、in-process MCP
│   ├── orchestrator.py              # 双 Agent 路由编排与 HITL 门控
│   ├── server.py                    # FastAPI HITL 回调与告警接入服务
│   └── run.py                       # CLI 入口
├── alerts/                          # 13 类真实与边界故障场景告警
├── eval/                            # 评测套件（expected.json / metrics.py / run.py）
├── demo_service/                    # 本地代码修复验证示例与单元测试
├── k8s/                             # Kubernetes Deployment 示例清单
├── tests/                           # 54 项自动化单元测试
├── docker-compose.yml               # Milvus Standalone 编排
└── docs/architecture.md             # 架构与安全设计详解
```

---

## Roadmap

- [x] 双 Agent 诊断与代码修复闭环 + 混合根因「先止血再根治」
- [x] PreToolUse Hook + 锚定正则白名单（k8s/docker 双后端）+ 代码层执行台账
- [x] 前置时间窗口聚合 + Jaeger 调用链拓扑收敛
- [x] 飞书交互卡片 + FastAPI HITL 回调审批 + BGE Embedding + Milvus Agentic RAG
- [ ] 支持 Alertmanager 原生分组 Webhook 适配器与多集群 Namespace 路由
- [ ] 增加 Web 控制台可视化展示工单台账、拓扑收敛图与评测趋势

---

## Contributing & License

欢迎提交 Issue 或 Pull Request，详情见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [CHANGELOG.md](CHANGELOG.md)。

本项目基于 [MIT License](LICENSE) 开源。
