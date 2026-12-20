## Summary
Briefly describe the changes introduced by this pull request.

## Type of Change
- [ ] Bug fix
- [ ] New feature / Agent Skill / Scenario
- [ ] Security guardrail / Hook enhancement
- [ ] Documentation / CI improvement

## Verification Checklist
- [ ] `pytest -v tests demo_service` passes locally
- [ ] `python -m eval.run --dry-run` passes locally
- [ ] No secrets, tokens, or `.env` files committed
- [ ] Safety boundaries (`PreToolUse` hooks & anchored whitelist) remain intact
