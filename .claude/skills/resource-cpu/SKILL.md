---
name: resource-cpu
description: CPU 使用率打满、CFS Throttling、接口 P99 延迟飙升类资源瓶颈排查手册。
---

# CPU 打满与限流（Throttling）排查手册

## 1. 实时观测取证
- **Kubernetes**: `kubectl -n $NS top pod -l app=<svc>`、`kubectl -n $NS describe deploy/<svc>` 查看当前 CPU requests/limits。
- **Prometheus**: 查询 `rate(container_cpu_cfs_throttled_seconds_total[5m])` 与 `rate(container_cpu_usage_seconds_total[5m])`，对比请求 QPS 变化。
- **排查死循环/重计算回归**：结合近期 commit 排除代码层死循环、正则回溯或全量排序缺陷。

## 2. 根因判定与处置路由
- **资源配额不足（无代码缺陷）**：目标在无状态白名单内时，执行 `scale_resources`（如 `kubectl set resources deploy/<svc> --limits=cpu=500m`）快速止血，路由 `auto_remediated`。
- **代码算法退化导致 CPU 飙升**：设置 `kind="deploy_regression"`，若需先保活则走混合根因 `also_code_fix=true`。
