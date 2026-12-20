"""In-process MCP tool (`search_past_incidents`) for Agentic RAG.

Mounted exclusively on the Diagnosis Agent so the LLM autonomously decides when and what
to retrieve from the Milvus cross-service incident experience store (true Agentic RAG,
rather than forcing static context injection in the orchestrator).
"""
from __future__ import annotations

from typing import Any, Optional

from opsguard import config
from opsguard.integrations import memory

SERVER_KEY = "aiops_rag"
TOOL_NAME = f"mcp__{SERVER_KEY}__search_past_incidents"

_cached_server: Any = None


def format_hits(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return "未检索到相似的已确认历史故障经验（可能是首次出现或经验库尚未初始化）。"
    lines = ["检索到以下经人工确认的历史相似故障经验（按相似度降序）：\n"]
    for idx, hit in enumerate(hits, 1):
        lines.append(
            f"[{idx}] 相似度={hit.get('score')} | 工单={hit.get('ticket_id') or '-'} | "
            f"服务={hit.get('suspect_service')} | 根因={hit.get('kind')} | 路由={hit.get('route')}\n"
            f"    根因摘要: {hit.get('summary')}\n"
            f"    处置方案: {hit.get('remediation_detail')}"
        )
    lines.append("\n提示：历史经验仅供跨服务参考，请务必以当前实时观测证据为准。")
    return "\n".join(lines)


async def execute_search_past_incidents(args: dict[str, Any]) -> dict[str, Any]:
    """Core handler invoked by the in-process MCP tool (and directly unit-testable)."""
    query_text = str((args or {}).get("query", "")).strip()
    top_k = int((args or {}).get("top_k") or config.RAG_TOP_K)
    if not query_text:
        return {
            "content": [{"type": "text", "text": "查询文本不能为空，请提供故障现象或服务名。"}],
            "is_error": True,
        }
    hits = memory.search_tickets(query_text, top_k=top_k)
    return {"content": [{"type": "text", "text": format_hits(hits)}]}


def get_mcp_server() -> Optional[Any]:
    """Lazily build and cache the Claude Agent SDK in-process MCP server."""
    global _cached_server
    if _cached_server is not None:
        return _cached_server
    try:
        from claude_agent_sdk import create_sdk_mcp_server, tool
    except ImportError:
        return None

    @tool(
        "search_past_incidents",
        "语义检索 Milvus 中经人工审批确认的跨服务历史故障经验（根因与处置方案）。"
        "由你自主决定检索时机与查询语句，传入故障现象、指标异常或服务名即可。",
        {"query": str, "top_k": int},
    )
    async def search_past_incidents(args: dict[str, Any]) -> dict[str, Any]:
        return await execute_search_past_incidents(args)

    _cached_server = create_sdk_mcp_server(
        name=SERVER_KEY,
        version="1.0.0",
        tools=[search_past_incidents],
    )
    return _cached_server
