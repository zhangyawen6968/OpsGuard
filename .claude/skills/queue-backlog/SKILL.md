---
name: queue-backlog
description: Kafka/消息队列消费积压、Consumer Lag 持续增长类故障的排查手册。
---

# 消息队列积压（Consumer Lag）排查手册

## 1. 实时观测取证
- 区分**生产端流量突增**、**Broker/Kafka 集群异常**还是**消费端（如 fraud-detection）处理变慢/卡死**。
- 查询 Prometheus 中 consumer lag 指标与消费端 Pod CPU/内存/错误日志。

## 2. 安全边界（严格遵守）
- **Kafka / ZooKeeper / Redis / 数据库均属于有状态核心组件**，严禁自动重启、删除或修改配置（PreToolUse Hook 会硬拦截）。
- 涉及 Kafka 或消息队列集群层面的处置，必须路由为 `remediation_type="online_op"` 且不执行任何线上变更命令，通过飞书交互卡片交由人工审批处理。
