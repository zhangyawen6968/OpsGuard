"""Diagnosis & Low-Risk Remediation Agent.

Coordinates:
- On-demand Agent Skills (`.claude/skills/`)
- Agentic RAG via in-process MCP tool (`search_past_incidents`)
- PreToolUse hard security hook (`guard_diagnose_ops`) + trusted ExecutionLedger
- Strict JSON Schema + Pydantic v2 validation with bounded retries & confidence=0 fallback
"""
from __future__ import annotations

import json
from typing import Any, Optional

from pydantic import ValidationError

from opsguard import config
from opsguard.agents import prompts
from opsguard.core import remediation
from opsguard.core.hooks import guard_diagnose_ops
from opsguard.core.schema import DIAGNOSIS_JSON_SCHEMA, Diagnosis, ExecutedAction
from opsguard.core.sdk_runner import run_sdk
from opsguard.integrations import rag_tool


def parse_diagnosis(structured: Any, raw: Optional[str]) -> Optional[Diagnosis]:
    """Validate structured output (or JSON fallback from raw text) into a Pydantic Diagnosis."""
    candidate = structured
    if candidate is None and raw:
        text = raw.strip()
        if text.startswith("```"):
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                text = text[start : end + 1]
        try:
            candidate = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return None
    if candidate is None:
        return None
    try:
        return Diagnosis.model_validate(candidate)
    except ValidationError:
        return None


def _attach_ledger(diag: Diagnosis) -> None:
    """Populate `executed_actions` strictly from the code-level ExecutionLedger."""
    diag.executed_actions = [ExecutedAction(**entry) for entry in remediation.get_ledger()]


def _describe_failure(out: dict[str, Any]) -> str:
    if out.get("degraded"):
        return f"运行降级({out['degraded']})，未产出合法 JSON。"
    raw_snippet = (out.get("raw") or "")[:400]
    return f"无法解析为合法 Diagnosis JSON，输出片段: {raw_snippet!r}"


async def diagnose(alert: dict[str, Any]) -> dict[str, Any]:
    """Run the Diagnosis Agent and return `{diagnosis: Diagnosis, meta: dict}`."""
    prompt = prompts.diagnose_prompt(alert)
    meta: dict[str, Any] = {
        "attempts": 0,
        "usage": {},
        "cost_usd": None,
        "degraded": None,
        "latency_s": 0.0,
    }

    remediation.reset_ledger()

    for attempt in range(config.SCHEMA_RETRY_MAX + 1):
        meta["attempts"] = attempt + 1

        allowed_tools = ["Bash", "Read", "Grep", "Glob"]
        mcp_servers: Optional[dict[str, Any]] = None
        if config.RAG_ENABLED:
            server = rag_tool.get_mcp_server()
            if server is not None:
                allowed_tools.append(rag_tool.TOOL_NAME)
                mcp_servers = {rag_tool.SERVER_KEY: server}

        out = await run_sdk(
            prompt,
            cwd=str(config.REPO_ROOT),
            allowed_tools=allowed_tools,
            append_prompt=prompts.diagnose_append(),
            hook=guard_diagnose_ops,
            max_turns=config.DIAGNOSE_MAX_TURNS,
            timeout_s=config.DIAGNOSE_TIMEOUT_S,
            json_schema=DIAGNOSIS_JSON_SCHEMA,
            mcp_servers=mcp_servers,
            skills="all",
        )

        for k, v in (out.get("usage") or {}).items():
            meta["usage"][k] = meta["usage"].get(k, 0) + v
        if out.get("cost_usd") is not None:
            meta["cost_usd"] = (meta["cost_usd"] or 0.0) + out["cost_usd"]
        meta["latency_s"] += float(out.get("latency_s", 0.0))
        meta["degraded"] = out.get("degraded")

        diag = parse_diagnosis(out.get("structured"), out.get("raw"))
        if diag is not None:
            _attach_ledger(diag)
            return {"diagnosis": diag, "meta": meta}

        prompt = prompts.diagnose_retry_prompt(_describe_failure(out))

    meta["degraded"] = meta["degraded"] or "schema_validation_failed"
    fallback = Diagnosis.fallback(
        f"结构化校验重试 {config.SCHEMA_RETRY_MAX} 次失败 ({meta['degraded']})"
    )
    _attach_ledger(fallback)
    return {"diagnosis": fallback, "meta": meta}
