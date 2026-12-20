---
name: dependency-error
description: 微服务间调用 5xx、超时、级联雪崩与下游依赖不可用故障的排查手册。
---

# 下游依赖故障与级联雪崩排查手册

## 1. 调用链与拓扑定界
- **先看收敛上下文**：检查告警是否已携带 `converged_context`（前置调用链拓扑收敛合并的上游衍生告警）。
- **Jaeger Trace 排查**：查询 `curl -s "$JAEGER_URL/api/traces?service=<svc>&limit=10"`，顺着错误 span 定位最深层的失败下游（Root Span / Leaf Error Span），避免把上游受害服务误判为根因。
- **日志与 Pod 状态**：`kubectl -n $NS logs -l app=<downstream> --tail=100` 检查错误堆栈、特性开关（feature flag）或依赖地址错误。

## 2. 根因判定与处置路由
- **瞬态卡死（无状态下游）**：可在白名单内执行 `restart_instance` / `migrate_instance` 止血。
- **配置/开关/外部依赖故障**：`remediation_type="online_op"`，若涉及高风险配置或有状态中间件（DB/Redis/Kafka），绝不自动执行，发飞书卡片交人工审批。
- **下游发版引入接口回归**：`kind="deploy_regression"`，`remediation_type="code_fix"`。
