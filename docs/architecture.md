# OpsGuard 架构与安全设计文档

## 1. 设计目标

OpsGuard 旨在解决微服务线上 AIOps 落地中的四个核心痛点：
1. **级联雪崩与告警轰炸**：单个下游核心服务故障常导致上游多服务同时告警，直接触发 Agent 会造成大量重复诊断与 Token 浪费。
2. **自动化越权风险**：仅依赖 Prompt 约束 LLM “不要执行高危命令”在对抗输入或模型幻觉下极易失效。
3. **止血与根治割裂**：面对发版引入的内存泄漏等混合根因，既需要秒级线上止血，又需要代码层修复与回归测试。
4. **经验库冷启动与脏数据污染**：未经人工复核的诊断结论直接写入向量库会导致 RAG 检索到错误先验。

## 2. 核心链路详解

### 2.1 前置时间窗口聚合与调用链拓扑收敛 (`opsguard/core/convergence.py`)
- **指纹幂等与窗口聚合**：计算 `sha256(alertname | service | severity)[:16]` 指纹，在 `CONVERGENCE_WINDOW_SECONDS` 内合并重复告警并累计 `aggregated_occurrences` 与 `affected_instances`；在 `DEDUP_TTL_SECONDS` 内拦截重复触发。
- **调用链拓扑收敛**：通过 `TopologyGraph.from_jaeger()` 拉取 Jaeger `/api/dependencies` 构建有向调用图（`caller -> callee`），Jaeger 不可达时自动降级到静态服务拓扑。对同窗口内所有告警服务执行 BFS 路径检索：若服务 A 可达服务 B 且 B 同时告警，则 A 判定为 B 的级联衍生告警，被抑制并折叠进 B 的 `converged_context`。

### 2.2 工具层硬安全管控 (`opsguard/core/remediation.py`, `opsguard/core/hooks.py`)
- 诊断 Agent 的 `PreToolUse` Hook 采用**五段式判定**：
  1. 命中锚定正则低风险白名单且目标在无状态服务清单 → 显式 `allow` 并写入代码层 `ExecutionLedger`。
  2. 命中白名单形态但目标为有状态组件（如 `kafka`/`valkey`/`milvus`）→ 硬 `deny`。
  3. 命中高危/写变更/注入规则（含 `&&`/`;`/`|`/`$()`/反引号/换行符/SQL 与 Redis 破坏命令）→ 硬 `deny`。
  4. 其余纯只读观测命令 → 放行。
- 修复 Agent 的 `PreToolUse` Hook 允许本地改码、测试与推送特性分支，但硬拦截所有 `kubectl`/`helm`/`docker` 线上变更、`rm -rf`、`git push --force` 与直推 `main`/`master`。

### 2.3 HITL 审批闭环与 Agentic RAG (`opsguard/server.py`, `opsguard/integrations/`)
- 编排层产出诊断/修复报告后，先持久化至 SQLite（`status="pending_approval"`），并推送带审批按钮的飞书交互卡片。
- 值班工程师在飞书点击「确认沉淀」后，飞书 POST 回调至 FastAPI `/webhook/feishu/callback`：
  - 验证挑战/Token；
  - 调用 `memory.store_ticket()` 使用本地 `BAAI/bge-small-zh-v1.5` 归一化向量化并写入 Milvus（HNSW + IP）；
  - 将工单状态更新为 `indexed`，返回更新后的飞书卡片。
- 诊断 Agent 挂载 in-process MCP 工具 `mcp__aiops_rag__search_past_incidents`，由模型在排查过程中自主决定是否检索历史跨服务经验。
