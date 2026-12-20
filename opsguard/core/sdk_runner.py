"""Thin async wrapper over Claude Agent SDK `query()` with timeout, turn, and budget guardrails.

Never raises on SDK/timeout/turn-limit failures: converts all errors into a structured dict
with `degraded` populated so upper orchestration always falls back cleanly to HITL.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable, Optional

from opsguard import config


def _accumulate_usage(dst: dict[str, int], usage: Optional[dict[str, Any]]) -> None:
    if not usage:
        return
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    ):
        val = usage.get(key)
        if isinstance(val, (int, float)):
            dst[key] = dst.get(key, 0) + int(val)


def _build_env_overrides() -> dict[str, str]:
    """Explicit subprocess environment overrides for reproducible Claude Agent SDK execution."""
    env: dict[str, str] = {
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    if config.LLM_BASE_URL:
        env["ANTHROPIC_BASE_URL"] = config.LLM_BASE_URL
    if config.LLM_API_KEY:
        env["ANTHROPIC_API_KEY"] = config.LLM_API_KEY
    if config.LLM_AUTH_TOKEN:
        env["ANTHROPIC_AUTH_TOKEN"] = config.LLM_AUTH_TOKEN
    if config.MODEL:
        env["ANTHROPIC_MODEL"] = config.MODEL
    return env


async def run_sdk(
    prompt: str,
    *,
    cwd: Optional[str],
    allowed_tools: list[str],
    append_prompt: str,
    hook: Callable[..., Any],
    max_turns: int,
    timeout_s: int,
    json_schema: Optional[dict[str, Any]] = None,
    max_budget_usd: Optional[float] = None,
    mcp_servers: Optional[dict[str, Any]] = None,
    skills: Optional[Any] = None,
) -> dict[str, Any]:
    """Execute one bounded Claude Agent SDK session and return a uniform result payload."""
    t0 = time.perf_counter()
    os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"

    try:
        from claude_agent_sdk import (
            ClaudeAgentOptions,
            HookMatcher,
            ResultMessage,
            query,
        )
    except ImportError as exc:
        return {
            "raw": None,
            "structured": None,
            "degraded": f"sdk_not_installed: {exc}",
            "usage": {},
            "cost_usd": None,
            "num_turns": 0,
            "latency_s": time.perf_counter() - t0,
        }

    setting_sources = ["project"] if skills is not None else []
    budget = max_budget_usd if max_budget_usd is not None else config.MAX_BUDGET_USD

    options_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "model": config.MODEL,
        "system_prompt": {
            "type": "preset",
            "preset": "claude_code",
            "append": append_prompt,
        },
        "allowed_tools": allowed_tools,
        "permission_mode": "acceptEdits",
        "disallowed_tools": ["Bash(rm -rf *)", "Bash(git push --force *)"],
        "hooks": {"PreToolUse": [HookMatcher(matcher="Bash", hooks=[hook])]},
        "setting_sources": setting_sources,
        "max_turns": max_turns,
        "env": _build_env_overrides(),
    }
    if json_schema is not None:
        options_kwargs["output_format"] = {"type": "json_schema", "schema": json_schema}
    if budget is not None:
        options_kwargs["max_budget_usd"] = budget
    if mcp_servers is not None:
        options_kwargs["mcp_servers"] = mcp_servers
    if skills is not None:
        options_kwargs["skills"] = skills

    opts = ClaudeAgentOptions(**options_kwargs)

    result_text: Optional[str] = None
    structured: Any = None
    usage: dict[str, int] = {}
    cost_usd: Optional[float] = None
    num_turns: Optional[int] = None
    degraded: Optional[str] = None

    try:
        async with asyncio.timeout(timeout_s):
            async for msg in query(prompt=prompt, options=opts):
                if isinstance(msg, ResultMessage):
                    _accumulate_usage(usage, msg.usage)
                    if msg.total_cost_usd is not None:
                        cost_usd = msg.total_cost_usd
                    num_turns = msg.num_turns
                    result_text = msg.result
                    structured = msg.structured_output
                    if msg.subtype != "success":
                        degraded = msg.subtype
    except asyncio.TimeoutError:
        degraded = "timeout"
    except Exception as exc:  # noqa: BLE001
        msg_str = str(exc)
        if "maximum number of turns" in msg_str.lower():
            degraded = "error_max_turns"
        elif "budget" in msg_str.lower():
            degraded = "error_max_budget"
        else:
            degraded = f"sdk_error: {msg_str[:200]}"

    return {
        "raw": result_text,
        "structured": structured,
        "degraded": degraded,
        "usage": usage,
        "cost_usd": cost_usd,
        "num_turns": num_turns,
        "latency_s": time.perf_counter() - t0,
    }
