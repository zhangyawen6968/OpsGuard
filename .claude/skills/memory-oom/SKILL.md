---
name: memory-oom
description: 内存持续增长、OOMKilled、容器频繁重启类故障的标准排查与分级处置手册。
---

# 内存泄漏与 OOMKilled 排查手册

## 1. 实时观测取证
- **Kubernetes**:
  - `kubectl -n $NS describe pod -l app=<svc>`：确认 `Last State: Terminated (Reason: OOMKilled)` 与 `Restart Count`。
  - `kubectl -n $NS top pod -l app=<svc>`：观察内存使用是否逼近 limits。
- **Prometheus**:
  - 查询 `container_memory_working_set_bytes` 与 `kube_pod_container_status_restarts_total` 趋势，区分突发流量尖刺与单调线性泄漏。
- **Git 提交历史**:
  - 检查近期发版 commit（`git log -n 10 --oneline` / `git show <sha>`），重点关注无界缓存（全局 list/dict）、未释放连接或大对象累积。

## 2. 根因判定与处置路由
- **明确代码泄漏**：`kind="deploy_regression"`，`remediation_type="code_fix"`，填写 `suspect_file_hint` / `suspect_commit_hint`。
- **混合根因（线上内存已告急且确认代码泄漏）**：先在白名单内执行低风险止血（如 `kubectl rollout restart deploy/<svc>` 或 `set resources` 临时抬高 memory limit），并设置 `remediation_type="online_op"` 且 `also_code_fix=true`，触发「先止血再根治」。
- **纯配额不足（无泄漏）**：若目标在无状态白名单内，可执行 `scale_resources` 临时扩容并知会人工。
