"""CLI entry point for OpsGuard single-alert or cascade-batch diagnosis & remediation.

Usage:
    python -m opsguard.run --alert alerts/s2_cpu_throttle.json
    python -m opsguard.run --alerts-batch alerts/s13_cascade_storm.json --json-out reports/cascade.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from opsguard.core.convergence import load_alert
from opsguard.orchestrator import run_alert, run_alert_batch


def print_report(report: dict[str, Any]) -> None:
    print("\n" + "=" * 64)
    print(f"工单编号 TICKET: {report.get('ticket_id') or '-'}  "
          f"(审批状态: {report.get('approval_status') or '-'})")
    print(f"处置路由 ROUTE:  {report.get('route')}")
    if report.get("routing_note"):
        print(f"路由说明:        {report['routing_note']}")
    diag = report.get("diagnosis")
    if diag:
        print(f"诊断摘要:        {diag['summary']}")
        print(f"疑似服务:        {diag['suspect_service']}  |  根因类型: {diag['kind']}")
        print(f"置信度:          {diag['confidence']}")
        print(f"处置建议:        {diag['remediation_type']} — {diag['remediation_detail']}")
        acts = diag.get("executed_actions") or []
        if acts:
            print("已自动止血（执行台账）:")
            for act in acts:
                print(f"  - {act['action']} -> {act['target']}  ({act['command']})")
    fix = report.get("fix")
    if fix:
        print(f"代码修复结果:    verified={fix['verified']} pr_url={fix.get('pr_url')} "
              f"degraded={fix.get('degraded')}")
    meta = report.get("meta") or {}
    print(f"运行开销:        attempts={meta.get('attempts')} cost_usd={meta.get('cost_usd')} "
          f"degraded={meta.get('degraded')}")
    print("=" * 64 + "\n")


async def _run_cli(args: argparse.Namespace) -> None:
    if args.alerts_batch:
        payload = load_alert(args.alerts_batch)
        alerts = payload if isinstance(payload, list) else payload.get("alerts", [])
        result = await run_alert_batch(alerts)
        print(
            f"[收敛摘要] 输入告警={result['input_count']} -> 触发诊断={result['diagnosed_count']} "
            f"(去重抑制={len(result['suppressed_duplicates'])}, "
            f"级联拓扑收敛={len(result['suppressed_cascades'])})"
        )
        for rep in result["reports"]:
            print_report(rep)
        out_data: Any = result
    else:
        alert = load_alert(args.alert)
        out_data = await run_alert(alert)
        print_report(out_data)

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out_data, f, ensure_ascii=False, indent=2)
        print(f"[报告已保存至 {out_path}]")


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsGuard — 双 Agent 微服务自动诊断修复系统")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--alert", help="单条告警 JSON 文件路径")
    group.add_argument("--alerts-batch", help="批量/级联告警 JSON 文件路径（走时间窗口聚合+调用链拓扑收敛）")
    parser.add_argument("--json-out", help="可选：保存结构化 JSON 报告的输出路径")
    args = parser.parse_args()
    asyncio.run(_run_cli(args))


if __name__ == "__main__":
    main()
