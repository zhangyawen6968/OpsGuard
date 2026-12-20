# Changelog

All notable changes to **OpsGuard** are documented in this file.

## [1.0.0] - 2026-12-20

### Added
- **Dual-Agent Architecture**: Diagnosis Agent (`opsguard/agents/diagnose.py`) and Code-Fix Agent (`opsguard/agents/code_fix.py`) built on Claude Agent SDK with hybrid root-cause support (`auto_remediated_and_code_fix_pr`).
- **Pre-Diagnosis Alert Convergence**: Sliding time-window fingerprint aggregation and Jaeger `/api/dependencies` call-chain topology convergence (`opsguard/core/convergence.py`).
- **Tool-Layer Hard Security Guardrails**: `PreToolUse` hooks (`opsguard/core/hooks.py`), anchored `^...$` low-risk remediation whitelist for Kubernetes & Docker (`opsguard/core/remediation.py`), and code-level `ExecutionLedger`.
- **Feishu HITL Approval & Agentic RAG**: FastAPI callback server (`opsguard/server.py`), SQLite ticket store (`opsguard/integrations/hitl_store.py`), Feishu interactive approval cards (`opsguard/integrations/feishu.py`), BGE + Milvus experience store (`opsguard/integrations/memory.py`), and in-process MCP tool `search_past_incidents` (`opsguard/integrations/rag_tool.py`).
- **On-Demand Agent Skills**: 4 troubleshooting skills (`memory-oom`, `dependency-error`, `resource-cpu`, `queue-backlog`).
- **Benchmark & CI**: 13 real & boundary fault scenarios (23 evaluation rounds), 54 unit tests, and GitHub Actions CI workflow.
