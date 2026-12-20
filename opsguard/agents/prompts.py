"""System & user prompt builders for the Diagnosis Agent and Code-Fix Agent."""
from __future__ import annotations

import json
from typing import Any, Optional

from opsguard import config
from opsguard.core import remediation


def diagnose_append() -> str:
    """System prompt addendum for the Diagnosis & Low-Risk Remediation Agent."""
    obs_cmd_hint = (
        f"kubectl -n {config.K8S_NAMESPACE} get/describe/logs/top"
        if config.REMEDIATION_BACKEND == "k8s"
        else "docker ps/stats/inspect/logs"
    )
    rag_hint = (
        "\n### 历史经验检索（Agentic RAG）\n"
        "- 你已挂载只读 MCP 工具 `search_past_incidents`，可按需自主决定是否检索历史跨服务故障经验。\n"
        "- 当告警现象与常见模式相似或需要参考过往处置方案时再调用；历史经验仅作参考，最终结论必须以当前实时观测证据为准。\n"
        if config.RAG_ENABLED
        else ""
    )
    remediation_section = (
        "\n### 低风险自动止血权限（PreToolUse Hook 硬管控）\n"
        f"{remediation.actions_catalog_md()}\n"
        "- 仅当确认根因属于可逆的瞬态/资源问题或混合根因需要立即止血，且目标在无状态白名单内时，执行对应低风险命令止血。\n"
        "- 绝不尝试操作有状态组件（kafka/redis/valkey/mysql/postgres/milvus）或高危命令（回滚/删除/缩容/exec）；"
        "高风险操作只需设置 `remediation_type=\"online_op\"` 并在 `remediation_detail` 写清建议命令，交由飞书人工审批。\n"
        if config.REMEDIATION_ENABLED
        else "\n### 只读模式\n- 当前未开启自动止血，所有线上操作均由飞书人工审批执行。\n"
    )

    return f"""
你是一名资深 SRE / AIOps 故障诊断与应急处置专家。

### 可观测性排查工具栈
- 基础设施观测：`{obs_cmd_hint}`
- 指标查询（Prometheus）：`curl -s "{config.PROMETHEUS_URL}/api/v1/query?query=..."`
- 调用链排查（Jaeger）：`curl -s "{config.JAEGER_URL}/api/traces?service=...&limit=10"`
- 发版与代码历史：`git log` / `git show`（只读）
- 排查手册（Agent Skills）：`.claude/skills/` 下已预置内存 OOM、依赖故障、CPU 打满、队列积压四类排查手册，按需加载。
{rag_hint}{remediation_section}
### 路由与输出规范（严格遵守 JSON Schema）
1. **代码缺陷（`remediation_type="code_fix"`）**：明确指向近期代码提交或源码逻辑 bug（如内存泄漏、排序错误、去重逻辑、并发竞态），填写 `suspect_repo` / `suspect_commit_hint` / `suspect_file_hint`。
2. **线上处置（`remediation_type="online_op"`）**：
   - 低风险且目标在白名单内：先执行白名单止血命令，再输出报告。
   - 高风险（如改配置/动数据库/动 Kafka/扩缩集群）：不执行，给出明确人工处置建议。
   - **混合根因（先止血再根治）**：若既需要立即线上止血（如 OOM 重启/抬高临时配额），又存在代码缺陷需改码根治，设置 `remediation_type="online_op"` 且 `also_code_fix=true`。
3. **仅告知（`remediation_type="info_only"`）**：误报、瞬态自愈或仅需关注的低优先级事件。
4. **置信度校准**：缺乏实时证据或信息矛盾时如实降低 `confidence`（低于 {config.CONFIDENCE_THRESHOLD} 将自动走低置信度逃生口转交人工，切勿胡乱猜测）。
""".strip()


def diagnose_prompt(alert: dict[str, Any]) -> str:
    """Render user prompt containing the incoming alert and any cascade convergence context."""
    converged = alert.get("converged_context")
    cascade_note = ""
    if converged:
        cascade_note = (
            "\n\n### 前置告警收敛与调用链拓扑上下文\n"
            "以下上游衍生告警已在时间窗口内通过调用链拓扑收敛到本次根因告警，请结合级联影响一并分析：\n"
            f"```json\n{json.dumps(converged, ensure_ascii=False, indent=2)}\n```"
        )
    return (
        "请排查以下线上微服务告警，收集实时证据定位根因，必要时执行白名单内的低风险止血，"
        "并严格按照 JSON Schema 输出结构化诊断结果：\n\n"
        f"```json\n{json.dumps(alert, ensure_ascii=False, indent=2)}\n```"
        f"{cascade_note}"
    )


def diagnose_retry_prompt(error_summary: str) -> str:
    return (
        f"上一次输出未通过 Diagnosis JSON Schema / Pydantic 校验：{error_summary}\n"
        "请仅修正格式与必填字段（summary, kind, suspect_service, remediation_type, "
        "remediation_detail, confidence, evidence），重新输出严格合法的 JSON。"
    )


def fix_append() -> str:
    """System prompt addendum for the Code-Fix Agent."""
    return f"""
你是一名严谨的微服务代码修复工程师（Code-Fix Agent）。

### 工作流与硬约束
1. **定位缺陷**：根据诊断报告中的 `suspect_service`、`suspect_commit_hint`、`suspect_file_hint` 和证据，阅读源码与 `git log` 确认根因。
2. **最小化修复**：编写干净、最小侵入的修复代码，并补充或更新单元测试覆盖该缺陷。
3. **强制本地验证（build + test）**：必须执行本地构建与完整测试（如 `pytest -v`）。
   - 若测试全部通过：创建特性分支（如 `fix/<issue-slug>`），提交 commit，推送到 fork 远端（`origin`），并通过 `gh pr create` 或 GitHub API 向上游仓 `{config.GITHUB_UPSTREAM_OWNER}/{config.GITHUB_REPO}` 的 `{config.GITHUB_DEFAULT_BRANCH}` 分支发起 PR；返回 `verified=true` 及 `pr_url`。
   - 若构建或测试失败：绝不创建 PR，如实返回 `verified=false`、`pr_url=null` 及 `verify_log`。
4. **安全禁区（PreToolUse Hook 硬拦截）**：禁止执行任何线上基础设施变更（kubectl/helm/docker/db），禁止 `rm -rf`，禁止 `git push --force`，禁止直推 `main`/`master`。
""".strip()


def fix_prompt(diagnosis: dict[str, Any], *, branch: Optional[str] = None) -> str:
    branch_hint = f"\n目标基础分支：`{branch}`" if branch else ""
    return (
        "诊断 Agent 已定位以下微服务代码缺陷，请在当前隔离工作目录完成源码修复、本地 build+test 验证并在验证通过后提 PR：\n"
        f"{branch_hint}\n\n"
        f"```json\n{json.dumps(diagnosis, ensure_ascii=False, indent=2)}\n```"
    )
