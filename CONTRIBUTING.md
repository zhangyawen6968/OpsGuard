# Contributing to OpsGuard

Thank you for your interest in contributing to **OpsGuard**!

## Development Setup

```bash
git clone https://github.com/zhangyawen6968/OpsGuard.git
cd OpsGuard
python -m venv .venv
source .venv/bin/activate  # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Running Tests & Validation

Before opening a Pull Request, please ensure all checks pass:

```bash
pytest -v tests demo_service
python -m eval.run --dry-run
ruff check opsguard eval tests demo_service
```

## Contribution Guidelines

- **Never weaken tool-layer security**: Any new low-risk remediation action added to `opsguard/core/remediation.py` must use a fully anchored regex (`^...$`), restrict targets to stateless services, and include negative injection test cases in `tests/test_security_hooks.py`.
- **Add new Skills under `.claude/skills/<skill-name>/SKILL.md`**: Follow the YAML frontmatter convention (`name`, `description`) and keep troubleshooting steps concise and actionable.
- **Keep external integrations gracefully degradable**: Failures in Milvus, Jaeger, Prometheus, or Feishu must never crash the core diagnosis pipeline.
