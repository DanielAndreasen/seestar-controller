# Workflow

- One spec at a time, one issue at a time, in dependency order (blockers first).
- Each issue: spawn a fresh **implementor** subagent → wait for its report → commit its work (ticket's own commit) → spawn a **review** subagent → fix findings if any (same ticket commit or follow-up commit on the same ticket) → next issue.
- Subagents get self-contained instructions: repo path, ticket path, conventions (AGENTS.md, GLOSSARY.md, uv, pytest), and must run tests before reporting.
- Communication with subagents via context pointers (ticket files, commits, wiki), not duplicated prose.
- Wiki is the memory across sessions: ingest durable learnings, date every claim, cite commits.

## Testing (CI-style)

- `uv sync && uv run pytest` runs the full suite headless: pure tests pass with
  no display; the PySide6 widget tests (`tests/test_qt_*_widgets.py`) skip
  without the `gui` extra (`pytest.importorskip("PySide6")`) and run on the
  offscreen QPA platform (`QT_QPA_PLATFORM=offscreen` from
  `tests/conftest.py`) once `uv sync --extra gui` is installed. GTK is gone:
  since pyside6-migration ticket 11 no `gi` import remains anywhere in `src/`
  and the gi-gated suites were deleted.
- ui pure/widget split rule (enforced by a subprocess test in
  `tests/test_ui_harness.py` and `tests/test_pyside6_boundary.py`): pure modules
  (`ui/state`, `ui/settings`, `ui/connection`, `ui/notifications`, …) never
  import a GUI toolkit (`gi` or `PySide6`); widget modules live under `qt/`
  and import `PySide6` at module top, lazily exported from the `qt` package
  (PEP 562), so importing a pure package never pulls in a toolkit. Controller
  tests build the app-level controllers headless via the `ui_harness` fixture
  in `tests/conftest.py` (fakes only — no network, no toolkit).
