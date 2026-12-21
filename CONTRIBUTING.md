# Contributing to AutoSage

Thank you for contributing to AutoSage!

## Core Principles
1. **Strictly Read-Only Safety:** Never add OBD-II write/clear commands (Modes `04`, `05`, `06`, `08`, `0A`, actuator controls, arbitrary `AT` commands) or CAN transmit paths.
2. **Code Computes, Model Narrates:** Numerical values, trends, and hypotheses must come from deterministic Python/SQL code (`FactsPayload`). Any change to `src/ai/agent.py` must preserve numeric consistency checks and fixed non-model safety warnings.
3. **Preserve Data Honesty & Licences:** Never commit raw archives, precise GPS logs, `database/research/*.db`, model weights, or unconfirmed-licence derived datasets. Never impute absent physical sensors globally.
4. **Keep Runtime Lean:** Add EDA/ML research libraries to `requirements-dev.txt`, not `requirements.txt`.

## Development Setup & Tests
```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python -m src.ingestion.signal_validation
pytest -v
```

## Pull Request Checklist
- All tests pass on Linux and Windows.
- New data sources or licence changes are documented in `DATA_SOURCES.md`.
- Safety-critical edits include explicit unit tests in `tests/test_safety_and_rules.py`.
- No fabricated metrics or mock benchmark results reported as real scores.
