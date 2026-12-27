# Contributing

Contributions are welcome! This project aims to stay simple, zero-dependency (Python 3 stdlib + Bash), and safe for enterprise macOS environments.

## Local Checks
Before opening a PR, run:

```bash
python3 tests/validate_repo.py
python3 -m unittest discover -s tests -v
bash -n install.sh docs/install.sh scripts/*.sh
```

## Guidelines
- Keep `sidecars/pr-watcher/*.py` **stdlib-only** so users never need `pip` or virtualenvs.
- Never weaken the core guardrails in `rules/AGENTS.md` (no auto-approve, no auto-merge, no arbitrary writes outside the cache root, untrusted PR input fencing).
- Update `docs/index.html` and `README.md` if you add configuration keys or CLI flags.
