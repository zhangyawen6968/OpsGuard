"""Structured output models (Pydantic v2) and strict JSON Schemas for Claude Agent SDK.

Routing decisions depend entirely on the Diagnosis payload, so we enforce a two-layer contract:
1. Strict JSON Schema passed to the SDK `output_format` for constrained generation.
2. Pydantic v2 validation in Python with automatic retry and a confidence=0 fallback escape hatch.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

RootCauseKind = Literal["dependency", "resource", "deploy_regression", "config"]
RemediationType = Literal["online_op", "code_fix", "info_only"]
TicketStatus = Literal["pending_approval", "approved", "indexed", "rejected"]


class TimeWindow(BaseModel):
    """Observation time window reported by the diagnosis agent."""

    from_: str = Field(alias="from")
    to: str

    model_config = {"populate_by_name": True}


class ExecutedAction(BaseModel):
    """Trusted record of a low-risk online remediation command actually allowed by PreToolUse hook.

    Populated exclusively from the code-level ExecutionLedger — never trusted from model self-reports.
    """

    action: str
    target: str
    command: str
    ts: Optional[str] = None


class Diagnosis(BaseModel):
    """Validated output of the Diagnosis Agent."""

    summary: str = Field(min_length=1)
    kind: RootCauseKind
    suspect_service: str = Field(min_length=1)
    suspect_repo: Optional[str] = None
    suspect_commit_hint: Optional[str] = None
    suspect_file_hint: Optional[str] = None
    remediation_type: RemediationType
    remediation_detail: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(min_length=1)
    time_window: Optional[TimeWindow] = None
    also_code_fix: bool = False
    # Filled by orchestrator from ExecutionLedger (excluded from DIAGNOSIS_JSON_SCHEMA).
    executed_actions: list[ExecutedAction] = Field(default_factory=list)

    @staticmethod
    def fallback(reason: str) -> "Diagnosis":
        """Confidence=0 fallback that triggers the low-confidence HITL escape hatch."""
        return Diagnosis(
            summary=f"自动诊断降级（需人工介入）: {reason}",
            kind="config",
            suspect_service="unknown",
            remediation_type="info_only",
            remediation_detail="诊断未通过结构化校验或触发运行上限，请值班工程师人工排查。",
            confidence=0.0,
            evidence=[f"degraded: {reason}"],
        )


DIAGNOSIS_JSON_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "summary",
        "kind",
        "suspect_service",
        "remediation_type",
        "remediation_detail",
        "confidence",
        "evidence",
    ],
    "properties": {
        "summary": {"type": "string"},
        "kind": {
            "type": "string",
            "enum": ["dependency", "resource", "deploy_regression", "config"],
        },
        "suspect_service": {"type": "string"},
        "suspect_repo": {"type": ["string", "null"]},
        "suspect_commit_hint": {"type": ["string", "null"]},
        "suspect_file_hint": {"type": ["string", "null"]},
        "remediation_type": {
            "type": "string",
            "enum": ["online_op", "code_fix", "info_only"],
        },
        "remediation_detail": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "evidence": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
        },
        "time_window": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "from": {"type": "string"},
                "to": {"type": "string"},
            },
        },
        "also_code_fix": {"type": "boolean"},
    },
}


class FixResult(BaseModel):
    """Validated output of the Code-Fix Agent. `verified=True` gates PR creation."""

    verified: bool
    pr_url: Optional[str] = None
    build_cmd: Optional[str] = None
    test_cmd: Optional[str] = None
    verify_log: Optional[str] = None
    changed_files: list[str] = Field(default_factory=list)
    degraded: Optional[str] = None


FIX_JSON_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verified", "changed_files"],
    "properties": {
        "verified": {"type": "boolean"},
        "pr_url": {"type": ["string", "null"]},
        "build_cmd": {"type": ["string", "null"]},
        "test_cmd": {"type": ["string", "null"]},
        "verify_log": {"type": ["string", "null"]},
        "changed_files": {"type": "array", "items": {"type": "string"}},
        "degraded": {"type": ["string", "null"]},
    },
}
