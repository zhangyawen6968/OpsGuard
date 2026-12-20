"""Code-Fix Agent: clones service repo into an isolated workspace, fixes bug, runs build+test, opens PR."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from opsguard import config
from opsguard.agents import prompts
from opsguard.core.hooks import deny_online_ops
from opsguard.core.schema import FIX_JSON_SCHEMA, FixResult
from opsguard.core.sdk_runner import run_sdk


def clone_service_repo(service: str, branch: Optional[str] = None) -> Path:
    """Clone the target service repository into an isolated local workspace directory."""
    config.WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    repo_name = config.GITHUB_REPO or service
    dest = config.WORKSPACE_DIR / repo_name
    if dest.exists():
        shutil.rmtree(dest)

    owner = config.GITHUB_FORK_OWNER or config.GITHUB_UPSTREAM_OWNER
    if not owner:
        raise RuntimeError(
            "GITHUB_FORK_OWNER / GITHUB_UPSTREAM_OWNER 未配置，无法 clone 目标服务仓库。"
        )
    auth = f"{config.GITHUB_TOKEN}@github.com" if config.GITHUB_TOKEN else "github.com"
    clone_url = f"https://{auth}/{owner}/{repo_name}.git"

    cmd = ["git", "clone", "--depth", "50"]
    if branch:
        cmd.extend(["--branch", branch])
    cmd.extend([clone_url, str(dest)])
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return dest


def parse_fix_result(out: dict[str, Any]) -> FixResult:
    """Validate Code-Fix Agent output into FixResult; never treat unparseable output as verified."""
    candidate = out.get("structured")
    if candidate is None and out.get("raw"):
        text = out["raw"].strip()
        if text.startswith("```"):
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                text = text[start : end + 1]
        try:
            candidate = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            candidate = None

    if candidate is not None:
        try:
            fr = FixResult.model_validate(candidate)
            if out.get("degraded") and not fr.degraded:
                fr.degraded = out["degraded"]
            return fr
        except ValidationError:
            pass

    return FixResult(
        verified=False,
        degraded=out.get("degraded") or "unparseable_fix_result",
        verify_log=(out.get("raw") or "")[:500],
    )


async def code_fix(
    diagnosis: dict[str, Any],
    *,
    cwd: Optional[str] = None,
    branch: Optional[str] = None,
) -> dict[str, Any]:
    """Run Code-Fix Agent in an isolated repository checkout and return `{fix: FixResult, meta: dict}`."""
    if cwd is None:
        try:
            repo_path = clone_service_repo(
                diagnosis.get("suspect_service", config.GITHUB_REPO),
                branch=branch,
            )
            cwd = str(repo_path)
        except Exception as exc:  # noqa: BLE001
            return {
                "fix": FixResult(
                    verified=False,
                    degraded=f"clone_failed: {exc}",
                    verify_log=str(exc),
                ),
                "meta": {
                    "usage": {},
                    "cost_usd": None,
                    "num_turns": 0,
                    "degraded": "clone_failed",
                    "latency_s": 0.0,
                },
            }

    out = await run_sdk(
        prompts.fix_prompt(diagnosis, branch=branch),
        cwd=cwd,
        allowed_tools=["Bash", "Read", "Write", "Edit", "Grep", "Glob"],
        append_prompt=prompts.fix_append(),
        hook=deny_online_ops,
        max_turns=config.FIX_MAX_TURNS,
        timeout_s=config.FIX_TIMEOUT_S,
        json_schema=FIX_JSON_SCHEMA,
    )
    fix = parse_fix_result(out)
    meta = {
        "usage": out.get("usage", {}),
        "cost_usd": out.get("cost_usd"),
        "num_turns": out.get("num_turns"),
        "degraded": out.get("degraded"),
        "latency_s": out.get("latency_s", 0.0),
    }
    return {"fix": fix, "meta": meta}
