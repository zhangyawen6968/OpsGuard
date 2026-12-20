# OpsGuard 架构与安全设计文档

## 1. 设计目标

OpsGuard 针对微服务线上 AIOps 落地中的四个具体工程问题进行建模：
1. **级联雪崩与重复告警**：单个下游核心服务故障常导致上游多服务同时告警，直接触发 Agent 会造成重复诊断与 Token 消耗。
2. **工具调用越权风险**：仅依赖 Prompt 约束 LLM “不要执行高危命令”在对抗输入或模型幻觉下无法保证边界，必须下沉到工具执行前拦截。
3. **止血与根治割裂**：面对发版引入的内存泄漏等混合根因，既需要及时线上止血，又需要代码层修复与回归测试。
4. **未复核结论直接写入经验库**：未经人工确认的诊断结果直接向量化入库会降低后续 RAG 检索精度。

## 2. 核心链路详解

### 2.1 前置时间窗口聚合与调用链拓扑收敛 (`opsguard/core/convergence.py`)
- **指纹幂等与窗口聚合**：计算 `sha256(alertname | service | severity)[:16]` 指纹，在 `CONVERGENCE_WINDOW_SECONDS` 内合并重复告警并累计 `aggregated_occurrences` 与 `affected_instances`；在 `DEDUP_TTL_SECONDS` 内抑制重复触发。
- **调用链拓扑收敛**：通过 `TopologyGraph.from_jaeger()` 拉取 Jaeger `/api/dependencies` 构建有向调用图（`caller -> callee`），Jaeger 不可达时回退到 `DEFAULT_TOPOLOGY`。对同窗口内所有告警服务先找出无下游故障的根因集合 `root_services`，再对每个上游告警服务执行 BFS 路径检索，将其折叠进对应根因告警的 `converged_context`。

### 2.2 工具层硬安全管控 (`opsguard/core/remediation.py`, `opsguard/core/hooks.py`)
- 诊断 Agent 的 `PreToolUse` Hook（`guard_diagnose_ops`）采用**四段式判定**：
  1. 命中整行锚定正则（`^...$`）低风险白名单且目标在无状态服务清单 `ALLOWED_TARGETS` 内 → 显式 `allow` 并写入代码层 `ExecutionLedger`。
  2. 命中白名单形态但目标为有状态组件（如 `kafka`/`valkey`/`milvus`）→ 硬 `deny`。
  3. 命中 `_DIAGNOSE_DENY_PATTERNS`（含 `kubectl`/`helm`/`docker` 写操作、SQL/Redis 破坏命令、`rm -rf`、文件重定向、`curl -X POST`、以及 `&&`/`;`/`|`/`$()`/反引号/换行符/flag 注入）→ 硬 `deny`。
  4. 其余纯只读观测命令 → 放行。
- 修复 Agent 的 `PreToolUse` Hook（`deny_online_ops`）允许本地改码、测试与推送特性分支，但硬拦截所有 `kubectl`/`helm`/`docker` 线上变更、`rm -rf`、`git push --force`/`-f` 与直推 `main`/`master`。

### 2.3 结构化校验与失败降级 (`opsguard/core/schema.py`, `opsguard/agents/diagnose.py`)
- `run_sdk()` 对 `asyncio.TimeoutError`、`max_turns`、`max_budget_usd` 及 SDK 异常做统一捕获，返回带 `degraded` 标记的结构化字典而不向上抛未处理异常。
- 诊断结果同时经过 SDK `output_format`（`DIAGNOSIS_JSON_SCHEMA`）与 Pydantic v2 `Diagnosis.model_validate()` 校验；失败时携带错误信息重试 `SCHEMA_RETRY_MAX` 次（默认 2 次），仍失败则构造 `Diagnosis.fallback(reason)`（`confidence=0.0`），由编排层低置信度门禁（`< 0.6`）路由至 `feishu_low_confidence` 转人工。

### 2.4 双阶段 HITL 管控与 Agentic RAG (`opsguard/server.py`, `opsguard/integrations/`)
- **事前人工决策/执行**：高风险线上操作（未命中低风险白名单或涉及有状态组件）、低置信度降级工单以及代码修复测试未通过（`verified=false`）的工单，系统不执行线上变更也不提 PR，推送飞书卡片交由值班工程师评估执行。
- **事后经验入库审批**：当 `HITL_APPROVAL_REQUIRED=1` 时，所有诊断工单均先以 `status="pending_approval"` 持久化到 SQLite，并附带飞书交互卡片「确认沉淀 / 驳回」按钮。仅当值班工程师点击确认触发 FastAPI `POST /webhook/feishu/callback` 后，才调用 `memory.store_ticket()` 以 `BAAI/bge-small-zh-v1.5` 归一化向量化写入 Milvus（HNSW + IP），并将状态更新为 `indexed`（Milvus 不可用时降级标记为 `approved`）；点击驳回则标记 `rejected` 并跳过写入。
- **Agentic RAG**：诊断 Agent 挂载只读 in-process MCP 工具 `mcp__aiops_rag__search_past_incidents`，由模型在排查过程中自主决定检索时机与查询语句。
