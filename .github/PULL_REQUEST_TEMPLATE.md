## Summary

<!-- Describe what changed and why. -->

## Related issues

<!-- Link any related issues or discussions, e.g. Closes #123 -->

## Verification

<!-- List the exact commands you ran and their results. -->

## Checklist

See [CONTRIBUTING.md](../CONTRIBUTING.md#before-opening-a-pull-request) for full details.

- [ ] Behavior changes are covered by tests (files, Git history, or event fixtures).
- [ ] Ran `ruff check src tests scripts bench/measure_enforcement.py`.
- [ ] Ran `mypy src scripts bench/measure_enforcement.py`.
- [ ] Ran `python bench/measure_enforcement.py --check`.
- [ ] Ran the Python test suite (`python -m pytest -q`).
- [ ] *(If touching `vscode-extension/`)* Ran `npm --prefix vscode-extension test` and checked the VS Code integration suite.
- [ ] *(If touching `sandbox.py` / Docker)* Ran the Docker Compose smoke test (`docs/safety.md#docker-verification`).
- [ ] *(If changing enforcement or checkers)* Checked benchmark / history replay regressions.
- [ ] Updated `README.md`, `docs/`, and `docs/compatibility.md` if behavior, CLI flags, or settings changed.
