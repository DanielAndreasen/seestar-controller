# Spec: pyside6-migration

Status: 01 in 9eb34a2, 02 in 775da35, 03 in 0b40edd, 04 in a171dbc, 05 in 6017418, 06 in e48c3d0, 07 in b9dd816, 08 in dc175c7, 09 in 46eacf9, 10 in cc09792 (all merged); 11 in 9d59a89 (local only, not merged) removes GTK; 12 in 77c90f5 (local only, not merged) ports the Projects view + project/offline/recent chrome to qt/

## Problem Statement

The GUI is GTK4/libadwaita via PyGObject. PyGObject has no cp314 wheel on PyPI, so GUI mode needs a source build (`uv sync --extra gui` with system build deps) and starts slowly — a bad install/startup experience. The user wants an easier-to-install framework.

## Solution

Migrate the widget layer to **PySide6 (Qt for Python)** — official cp314 wheels on PyPI, so the `gui` extra becomes a pure pip install (`uv sync --extra gui` just works) and startup is fast. Phased: ticket 01 ports the app shell, launch path, and the **Observe view** (an MVP to validate the choice); follow-up tickets port the remaining views one by one. The GTK code stays until the last view is ported. The CLI/headless path and all pure modules (link, store, observing queue, visibility, …) are untouched — pure modules never import the GUI toolkit, and the widget layer is the only thing that changes.

## User Stories

1. As a user, I want `uv sync --extra gui` to install the GUI with pip wheels only — no system packages, no source build.
2. As a user, I want the app to start quickly in GUI mode.
3. As a developer, I want the MVP (shell + Observe view on PySide6) to validate the framework choice before porting everything.

## Implementation Decisions

- `gui` extra in pyproject.toml: replace `pygobject`/`pycairo` with `pyside6`.
- Widget tests run with `QT_QPA_PLATFORM=offscreen` (no display needed); keep the `importorskip`-style guard pattern so headless CI skips widget tests.
- Keep the pure/widget split: pure modules must never import PySide6 either (extend the no-GUI-toolkit boundary test).
- Ticket 01 scope: `ui` shell (window, navigation, toasts, settings dialog hook points) + Observe view + queue editor, all six earlier tickets' Observe-tab features land here. Remaining views (`*_view.py` in enhance/photometry/astrometry/...) are follow-up tickets.
- README install section updated.

## Testing Decisions

- Offscreen widget tests for shell + Observe view (replacing the gi ones for those modules).
- Boundary test: pure modules import no PySide6/gi; CLI entry works without the gui extra.
- Full suite green; ty/ruff clean.
