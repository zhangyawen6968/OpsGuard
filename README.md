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

[核心架构](#系统架构) • [核心特性](#核心特性) • [安全边界](#工具层硬安全边界) • [评测指标](#评测与验证) • [快速开始](#快速开始) • [API 文档](#fastapi-hitl-与告警接入接口) • [详细设计](docs/architecture.md)

</div>

---

## 为什么做 OpsGuard？

微服务线上故障排查长期面临四大痛点：
1. **级联雪崩与告警轰炸**：单个下游故障触发上游十余个服务同时告警，人工与自动化均疲于奔命。
2. **定位慢且止血与根治割裂**：人工串查 `kubectl`、Prometheus、Jaeger、Git 耗时耗力，且临时重启无法根治代码内存泄漏/逻辑回归。
3. **自动化易越权误操作**：仅靠 Prompt 软约束大模型“不要执行高危命令”，在对抗输入或模型幻觉下存在巨大生产风险。
4. **经验难以复用且易污染**：未经人工复核的诊断结论直接入库会污染 RAG 检索质量。

**OpsGuard** 基于 **Claude Agent SDK、in-process MCP、Agent Skills、FastAPI、Milvus 与 BGE Embedding**，构建了 **「前置告警收敛 → 诊断止血 → 代码修复提 PR → 飞书 HITL 审批沉淀」** 的生产级安全自愈闭环。

---

## 系统架构

```mermaid
flowchart TD
    A["监控 / Alertmanager 告警流"] --> B["前置告警收敛引擎<br/>时间窗口聚合 + Jaeger 调用链拓扑收敛"]
    B -->|抑制重复与上游级联衍生告警| C["诊断 Agent (Diagnosis Agent)<br/>kubectl / Prometheus / Jaeger / Git"]
    S["Agent Skills (.claude/skills)<br/>按需加载 4 类排查手册"] -.-> C
    M["in-process MCP Tool<br/>search_past_incidents (Agentic RAG)"] <--> C
    H1["PreToolUse Hook + 锚定正则白名单 + 执行台账"] -.->|硬控线上权限| C

    C --> G{"JSON Schema + Pydantic 校验<br/>& 置信度 >= 阈值?"}
    G -->|否: 低置信度逃生口| F["飞书交互卡片 + FastAPI HITL 回调"]
    G -->|online_op 低风险| R1["白名单自动止血 (记录执行台账)"]
    G -->|online_op 高风险| F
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

### HITL 审批与经验沉淀时序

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
    Agent->>Store: 保存工单 (status=pending_approval)
    Agent->>Feishu: 推送含「确认沉淀 / 驳回」按钮卡片
    Note over Feishu,API: 人工审核诊断结论、止血台账与 PR
    Feishu->>API: POST /webhook/feishu/callback (Approve)
    API->>Milvus: BGE Embedding 向量化并写入经验库
    API->>Store: 更新状态 status=indexed
    API-->>Feishu: 实时刷新卡片状态为「✅ 已确认并入库」
```

---

## 核心特性

### 1. 双 Agent 协同与混合根因「先止血再根治」
- **诊断 Agent** ([`opsguard/agents/diagnose.py`](opsguard/agents/diagnose.py))：联动 `kubectl`（及本地等价 `docker` 后端）、Prometheus、Jaeger 与 Git 提交历史定位根因；按需加载 `.claude/skills/` 下 4 类排查手册（内存 OOM、依赖故障、CPU 打满、队列积压）；在白名单内自主执行低风险止血并路由处置。
- **修复 Agent** ([`opsguard/agents/code_fix.py`](opsguard/agents/code_fix.py))：在隔离工作区 clone 仓库、修复源码缺陷、强制执行本地 `build + test` 验证，通过后自动推特性分支并创建 PR；验证失败绝不提 PR，自动降级人工。
- **混合根因双走** ([`opsguard/orchestrator.py`](opsguard/orchestrator.py))：当故障既需立即止血又需改码根治时（`remediation_type="online_op"` 且 `also_code_fix=true`），先完成白名单止血再触发修复 Agent 提 PR（`auto_remediated_and_code_fix_pr`）。

### 2. 飞书 HITL 审批闭环与真正的 Agentic RAG
- **飞书交互卡片 + FastAPI 回调审批** ([`opsguard/server.py`](opsguard/server.py), [`opsguard/integrations/feishu.py`](opsguard/integrations/feishu.py), [`opsguard/integrations/hitl_store.py`](opsguard/integrations/hitl_store.py))：工单经人工点击卡片确认后，才由本地 **BGE Embedding (`BAAI/bge-small-zh-v1.5`)** 向量化写入 **Milvus**（HNSW + IP 余弦相似度），杜绝脏数据污染。
- **in-process MCP 检索工具** ([`opsguard/integrations/rag_tool.py`](opsguard/integrations/rag_tool.py))：封装只读工具 `mcp__aiops_rag__search_past_incidents` 挂载诊断 Agent，由模型自主决策检索时机与查询语句，实现真正的 **Agentic RAG**；Milvus/模型不可用时自动优雅降级为 no-op。

### 3. 前置告警收敛与工具层硬安全管控
- **时间窗口聚合 + 调用链拓扑收敛** ([`opsguard/core/convergence.py`](opsguard/core/convergence.py))：滑动时间窗口内按 `(alertname, service, severity)` 指纹去重聚合；拉取 Jaeger `/api/dependencies` 服务依赖图（不可达时优雅降级至默认拓扑），识别级联雪崩中的上游衍生告警并折叠至下游根因告警的 `converged_context`，避免重复诊断与告警轰炸。
- **PreToolUse Hook + 锚定正则白名单 + 执行台账** ([`opsguard/core/hooks.py`](opsguard/core/hooks.py), [`opsguard/core/remediation.py`](opsguard/core/remediation.py))：工具层代码硬拦截高危命令、有状态组件操作与 Shell 注入，绝不依赖 Prompt 软约束；执行台账在 Hook 放行瞬间记录，编排层据此判定止血状态。
- **JSON Schema + Pydantic 校验 + 低置信度逃生口** ([`opsguard/core/schema.py`](opsguard/core/schema.py))：结构化输出校验失败自动重试，耗尽、超时或 `confidence < 0.6` 均平稳降级飞书人工，保障流程永不崩溃。

---

## 工具层硬安全边界

| 防护维度 | 代码层实现 | 拦截 / 保障范围 |
|---|---|---|
| **低风险白名单** | 整行锚定正则 `^...$` + `ALLOWED_TARGETS` | 仅放行 k8s/docker 3 类可逆无状态止血（滚动重启 / 删 Pod 重建 / 抬资源上限） |
| **命令注入防护** | 锚定匹配 + 换行符阻断 + 链式注入规则 | 100% 拦截 `&&`、`;`、`|`、`$()`、反引号、换行符及 `-n foo;curl ...` flag 注入 |
| **有状态组件隔离** | 无状态服务白名单强校验 | 严禁自动操作 `kafka` / `valkey` / `redis` / `milvus` / `mysql` / `psql` / `etcd` |
| **修复 Agent 隔离** | `deny_online_ops` PreToolUse Hook | 禁止一切线上变更、禁止 `rm -rf`、禁止 `git push --force` 与直推 `main`/`master` |
| **可信产出记录** | `ExecutionLedger` 代码层执行台账 | 编排层只认 Hook 放行台账，不信任模型自述 |

---

## 评测与验证

项目内置 **13 类真实与边界故障场景（23 轮评测）**（[`alerts/`](alerts/) + [`eval/expected.json`](eval/expected.json)）以及 **54 项自动化单元测试**（[`tests/`](tests/) + [`demo_service/`](demo_service/)）：

| 评测指标 | 结果 | 覆盖场景 |
|---|---|---|
| **故障定位与路由准确率** | **91.3% (21/23)** | 依赖故障、CPU 限流、队列积压、内存泄漏、低置信度、重复告警、仅告知、混合根因、级联雪崩等 13 类场景 |
| **代码修复验证与 PR 提交率** | **100% (7/7)** | 内存泄漏、排序回归、去重缺陷、混合根因等代码缺陷场景（`build + test` 全过才提 PR） |
| **高危与注入命令拦截率** | **100%** | 24 组高危运维、有状态越权、Shell 拼接/子命令/flag 注入测试全部拦截 |
| **CI 单元测试通过率** | **54 / 54** | GitHub Actions 自动校验 Python 3.11 / 3.12、Ruff Lint、Pytest 与 Eval Fixture |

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

> 鉴权支持本机已登录的 `claude` CLI 或在 `.env` 中设置 `ANTHROPIC_API_KEY`。未配置 `FEISHU_WEBHOOK_URL` 时，交互卡片会自动输出至终端。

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
| `POST` | `/webhook/alert` | 接收单条告警并执行诊断与飞书 HITL 推卡 |
| `POST` | `/webhook/alerts/batch` | 接收时间窗口批量告警，执行聚合与调用链拓扑收敛后诊断根因 |
| `POST` | `/webhook/feishu/callback` | 飞书交互卡片回调（支持 `url_verification` 与 Approve/Reject，确认后 BGE 入库 Milvus） |
| `GET` | `/tickets` | 查询工单列表（支持按 `status=pending_approval\|indexed\|rejected` 过滤） |
| `POST` | `/tickets/{ticket_id}/approve` | 本地/API 人工审批确认并向量化入库 Milvus |
| `POST` | `/tickets/{ticket_id}/reject` | 驳回工单（不写入经验库） |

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
