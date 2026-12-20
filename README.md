# OpsGuard — 基于 Claude Agent SDK 与 MCP 的微服务双 Agent 自动诊断修复系统

[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![Claude Agent SDK](https://img.shields.io/badge/Claude%20Agent%20SDK-MCP%20%2B%20Skills-purple.svg)](https://github.com/anthropics/claude-agent-sdk-python)
[![FastAPI](https://img.shields.io/badge/FastAPI-HITL%20Callback-009688.svg)](https://fastapi.tiangolo.com/)
[![Milvus](https://img.shields.io/badge/Milvus-Agentic%20RAG-00a1ea.svg)](https://milvus.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

针对微服务线上故障排查依赖人工、恢复慢、级联雪崩告警轰炸以及自动化易越权误操作等痛点，**OpsGuard** 基于 **Claude Agent SDK、in-process MCP、Agent Skills、FastAPI、Milvus 与 BGE Embedding**，联动可观测性栈（`kubectl` / Prometheus / Jaeger / Git），构建 **「前置告警收敛 → 自动诊断止血 → 代码修复提 PR → 飞书人工审批（HITL）经验沉淀」** 的安全自愈闭环。

---

## 系统架构

```mermaid
flowchart TD
    A["监控/Alertmanager 告警流"] --> B["前置告警收敛引擎<br/>时间窗口聚合 + Jaeger 调用链拓扑收敛"]
    B -->|抑制重复与上游级联衍生告警| C["诊断 Agent (Diagnosis Agent)<br/>kubectl / Prometheus / Jaeger / Git"]
    S["Agent Skills (.claude/skills)<br/>按需加载 4 类排查手册"] -.-> C
    M["in-process MCP Tool<br/>search_past_incidents (Agentic RAG)"] <--> C
    H1["PreToolUse Hook + 锚定正则白名单 + 执行台账"] -.->|硬控线上权限| C

    C --> G{"JSON Schema + Pydantic 校验<br/>& 置信度 >= 阈值?"}
    G -->|否: 低置信度逃生口| F["飞书交互卡片 + FastAPI HITL 回调"]
    G -->|online_op 低风险| R1["白名单自动止血 (记录执行台账)"]
    G -->|online_op 高风险| F
    G -->|code_fix / 混合根因 also_code_fix| D["修复 Agent (Code-Fix Agent)<br/>clone -> 改码 -> build+test -> 提 PR"]
    H2["PreToolUse Hook (禁线上变更/禁强推主干)"] -.-> D
    R1 -->|混合根因: 先止血再根治| D
    R1 --> F
    D -->|verified=true: 自动提 PR| F
    D -->|verified=false: 拦截 PR 降级| F

    F -->|"人工点击「确认沉淀」(FastAPI Callback)"| V["BGE Embedding (bge-small-zh-v1.5)"]
    V --> DB[("Milvus 跨服务故障经验库")]
    DB -.-> M
```

---

## 核心特性

### 1. 双 Agent 协同与混合根因「先止血再根治」
- **诊断 Agent (`opsguard/agents/diagnose.py`)**：联动 `kubectl`（或本地 `docker` 等价后端）、Prometheus、Jaeger 与 Git 提交历史定位根因；按需加载 `.claude/skills/` 下 4 类排查手册（内存 OOM、依赖故障、CPU 打满、队列积压）；在白名单内自主执行低风险止血（滚动重启 / 删除重建 Pod / 临时抬高资源上限）并路由处置。
- **修复 Agent (`opsguard/agents/code_fix.py`)**：面对代码缺陷时在隔离工作区 clone 仓库、修改源码、强制执行本地 `build + test` 验证，通过后自动推特性分支并创建 PR；验证失败则绝不提 PR，降级飞书通知人工。
- **混合根因双走**：当故障既需立即线上止血（如 OOM 临近阈值）又需改码根治时（`remediation_type="online_op"` 且 `also_code_fix=true`），先完成白名单止血再唤起修复 Agent 提 PR（路由 `auto_remediated_and_code_fix_pr`）。

### 2. 飞书 HITL 审批闭环与真正的 Agentic RAG
- **飞书交互卡片 + FastAPI 回调审批 (`opsguard/server.py`, `opsguard/integrations/feishu.py`, `opsguard/integrations/hitl_store.py`)**：
  - 每次诊断结果持久化到 SQLite 工单表（状态 `pending_approval`）并推送带「✅ 确认沉淀经验库 / ❌ 驳回」按钮的飞书交互卡片。
  - 仅当值班工程师点击确认、触发 FastAPI `/webhook/feishu/callback` 回调后，系统才通过本地 **BGE Embedding (`BAAI/bge-small-zh-v1.5`)** 向量化并写入 **Milvus** 经验库（HNSW + IP 余弦相似度），杜绝脏数据污染知识库。
- **in-process MCP 检索工具 (`opsguard/integrations/rag_tool.py`)**：将 Milvus 检索封装为只读 in-process MCP 工具 `mcp__aiops_rag__search_past_incidents` 挂载给诊断 Agent，由模型自主决策检索时机与查询语句，实现真正的 **Agentic RAG**；Milvus 或模型不可用时自动优雅降级为 no-op。

### 3. 前置告警收敛与工具层硬安全管控
- **时间窗口告警聚合 + 调用链拓扑收敛 (`opsguard/core/convergence.py`)**：
  - 在滑动时间窗口内按 `(alertname, service, severity)` 指纹聚合去重；
  - 自动拉取 Jaeger `/api/dependencies` 服务调用有向图（不可达时优雅降级至默认拓扑），识别级联雪崩中的上游衍生告警（如 `product-catalog` 故障引发 `frontend`/`checkout`/`recommendation` 同时告警），将其收敛挂靠到下游根因告警的 `converged_context` 中，只触发 1 次诊断，避免告警轰炸与重复诊断。
- **工具层硬安全管控（不靠 Prompt 软约束） (`opsguard/core/remediation.py`, `opsguard/core/hooks.py`)**：
  - **PreToolUse Hook**：在 Bash 命令执行前强制拦截所有高危操作（`kubectl apply/scale/exec/drain/rollout undo`、`helm`、`docker rm/exec`、`redis-cli`、`mysql/psql/mongo`、`rm -rf`、文件重定向、`git push --force` / 直推 `main/master`）以及命令注入（`&&`、`;`、`|`、`$()`、反引号、换行符、flag 注入）。
  - **锚定正则白名单 (`^...$`) + 无状态目标清单**：仅放行严格匹配整行锚定正则且目标在无状态白名单（`ALLOWED_TARGETS`）内的低风险止血命令，有状态组件（Kafka/Valkey/Milvus/DB）一律拦截转人工。
  - **执行台账 (`ExecutionLedger`)**：在 Hook 放行瞬间记录实际执行命令并由编排层回填 `Diagnosis.executed_actions`，绝不信任模型自述。
  - **JSON Schema + Pydantic 校验 + 低置信度逃生口**：强制结构化输出校验与有限次重试，失败或 `confidence < CONFIDENCE_THRESHOLD` 自动降级飞书人工审批，保障流程永不崩溃。

---

## 目录结构

```text
OpsGuard/
├── .claude/skills/                  # 按需加载的 4 类 Agent Skills 排查手册
│   ├── memory-oom/SKILL.md
│   ├── dependency-error/SKILL.md
│   ├── resource-cpu/SKILL.md
│   └── queue-backlog/SKILL.md
├── opsguard/
│   ├── config.py                    # 集中式环境配置 (.env)
│   ├── orchestrator.py              # 双 Agent 路由编排与 HITL 门控
│   ├── server.py                    # FastAPI 告警接入 & 飞书 HITL 回调审批服务
│   ├── run.py                       # CLI 入口（支持单告警与级联批量告警）
│   ├── agents/
│   │   ├── diagnose.py              # 诊断 Agent（只读 + 低风险白名单 + Agentic RAG）
│   │   ├── code_fix.py              # 修复 Agent（clone -> 改码 -> build+test -> 提 PR）
│   │   └── prompts.py               # 双 Agent 提示词模板
│   ├── core/
│   │   ├── convergence.py           # 前置时间窗口聚合 + Jaeger 调用链拓扑收敛
│   │   ├── hooks.py                 # PreToolUse 安全 Hook（诊断/修复双隔离）
│   │   ├── remediation.py           # 锚定正则低风险白名单（k8s/docker 双后端）+ 执行台账
│   │   ├── schema.py                # Pydantic v2 模型 + 严格 JSON Schema
│   │   └── sdk_runner.py            # Claude Agent SDK 异步封装 + 超时/轮次/预算硬限
│   └── integrations/
│       ├── feishu.py                # 飞书交互卡片构建与推送（含审批按钮）
│       ├── hitl_store.py            # SQLite 工单审批状态持久化
│       ├── memory.py                # BGE Embedding + Milvus 跨服务故障经验库
│       └── rag_tool.py              # in-process MCP Agentic RAG 工具
├── alerts/                          # 13 类真实与边界故障场景告警（含级联雪崩与对抗注入）
├── eval/                            # 评测套件（expected.json / metrics.py / run.py）
├── demo_service/                    # 本地微服务代码修复验证示例与单元测试
├── k8s/                             # Kubernetes Deployment 示例清单
├── tests/                           # 完整单元测试套件（安全拦截/拓扑收敛/HITL/编排）
├── docker-compose.yml               # Milvus Standalone (etcd + minio + milvus)
└── docs/architecture.md             # 详细架构与安全设计文档
```

---

## 快速开始

### 1. 环境准备

```bash
git clone <your-repo-url> OpsGuard
cd OpsGuard
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
cp .env.example .env
```

> 鉴权支持本机已登录的 `claude` CLI 或配置 `.env` 中的 `ANTHROPIC_API_KEY`。未配置飞书 Webhook 时，交互卡片会自动输出到终端，方便零依赖本地演示。

### 2. 运行单元测试与评测校验（无需外部依赖）

```bash
# 运行全部单元测试（安全 Hook 100% 拦截、级联拓扑收敛、HITL 审批回调、混合根因编排）
pytest -v

# 校验 13 类真实与边界故障场景（23 轮评测）fixture 完整性
python -m eval.run --dry-run
```

### 3. 启动 FastAPI HITL 回调与告警接入服务

```bash
# 可选：启动本地 Milvus 向量库用于经验沉淀与 Agentic RAG
docker compose up -d

# 启动 FastAPI 服务（默认监听 :8088）
python -m opsguard.server
```

常用接口：
- `POST /webhook/alert`：接收单条告警并执行诊断闭环
- `POST /webhook/alerts/batch`：接收时间窗口内批量告警，执行聚合与调用链拓扑收敛后仅对根因服务触发诊断
- `POST /webhook/feishu/callback`：飞书交互卡片审批回调（支持 `url_verification` 与 Approve/Reject 按钮，确认后自动 BGE 向量化入库 Milvus）
- `GET /tickets` / `POST /tickets/{ticket_id}/approve` / `POST /tickets/{ticket_id}/reject`：工单查询与本地审批接口

### 4. CLI 运行单条告警或级联雪崩批量告警

```bash
# 单条告警诊断
python -m opsguard.run --alert alerts/s2_cpu_throttle.json --json-out reports/s2.json

# 级联雪崩批量告警（5 条告警 -> 时间窗口聚合 + 调用链拓扑收敛 -> 仅触发 1 次根因诊断）
python -m opsguard.run --alerts-batch alerts/s13_cascade_storm.json
```

---

## 安全边界总览

| 防护层 | 机制 | 效果 |
|---|---|---|
| **工具层硬拦截** | `PreToolUse` Hook (`guard_diagnose_ops` / `deny_online_ops`) | 高危运维命令、数据库/Redis 破坏命令、Shell 注入、强推主干拦截率 **100%** |
| **可枚举低风险白名单** | 整行锚定正则 `^...$` + 无状态服务白名单 `ALLOWED_TARGETS` | 仅放行 k8s/docker 3 类可逆低风险止血；杜绝 `&&`/`;`/`|`/`$()`/flag 注入 |
| **可信执行台账** | `ExecutionLedger` 在 Hook 放行瞬间记录 | 编排层以台账而非模型自述判断止血状态 |
| **代码修复门禁** | 隔离 workspace + `build + test` 验证通过 (`verified=true`) | 测试未通过绝不提 PR，自动降级飞书人工 |
| **结构化与兜底** | JSON Schema + Pydantic v2 重试 + 低置信度逃生口 | 任何异常/超时/低置信度均平稳降级 HITL，流程永不崩溃 |
| **经验库准入门禁** | 飞书交互卡片 + FastAPI HITL 回调审批 | 工单仅在人工确认后才经 BGE 向量化存入 Milvus |

---

## License

[MIT](LICENSE)
