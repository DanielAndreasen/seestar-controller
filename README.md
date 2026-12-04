[![CI](https://github.com/DanielAndreasen/seestar-controller/actions/workflows/ci.yml/badge.svg)](https://github.com/DanielAndreasen/seestar-controller/actions/workflows/ci.yml)

# seestar-controller

Desktop controller for the Seestar S50 ("the Scope") over the home LAN —
capture, photometry, astrometry, and analysis in one app, with a headless
CLI and an optional PySide6 (Qt) GUI (the legacy GTK4 shell is being phased
out — see `.scratch/pyside6-migration/`).

Vocabulary lives in `GLOSSARY.md`; decisions and assumptions in `docs/wiki/`;
work is organised as specs + tickets under `.scratch/`.

Related project: [`seestar-mcp`](https://github.com/DanielAndreasen/seestar-mcp) —
an MCP server that exposes this project's `link` / `astrometry` /
`photometry` / `analysis` modules as tools for LLM agents.

## Quickstart

Requires Python 3.14, managed with [uv](https://docs.astral.sh/uv/):

```sh
uv sync                                  # venv + dependencies (headless-safe)
uv run seestar-controller extract-key ~/Seestar.apk   # once: PEM key from the official app
uv sync --extra gui                      # once: install the GUI (pure pip wheels, see below)
uv run seestar-controller gui            # desktop app (PySide6/Qt)
uv run pytest -q -n auto                 # full test suite, headless
```

Also runnable as `uv run python -m seestar_controller ...`.

## What's inside

| Area | Module | Highlights |
|---|---|---|
| Scope link | `link` | JSON-RPC on TCP :4700 + image sockets :4800/:4804, firmware >= 7.18 PEM-signed handshake, `mock_scope` for testing without hardware |
| Observing | `observing` | capture executor, target queue / nightly plan |
| Projects | `store` | on-disk project DB: frames, stacks, measurements, presets, CSV export |
| Photometry | `photometry` | aperture photometry on sub-frames vs comp ensemble, star picking, run sessions |
| Astrometry | `astrometry` | WCS solving, drift, annotation, session batch |
| Analysis | `analysis` | lightcurves, periodograms, phase folding, export |
| Modeling | `transit`, `variable_scan` | transit fits, variable-star scans |
| Imaging | `stacking`, `mosaic`, `enhance` | stack/mosaic combination, non-destructive enhance pipeline |
| Quality | `frame_quality` | per-frame metrics, session trends |
| Sky data | `catalog`, `gaia`, `moving_objects` | SIMBAD/catalog cache, Gaia crossmatch, moving-object detection + MPC |
| Diagrams | `hr_diagram` | HR diagram with isochrone fitting |
| Planning | `visibility` | target visibility timelines, site config |
| Reports | `report` | HTML/PDF session reports with plots |
| GUI | `qt` (+ legacy `ui`) | PySide6 desktop app (see below); GTK4 shell until the migration completes |

## GUI

The desktop app is **PySide6 (Qt for Python)** — the `qt` package
(`.scratch/pyside6-migration/`). PySide6 ships official manylinux wheels
(`cp310-abi3`) on PyPI that cover CPython 3.14, so installing the GUI is
**pure pip** — no system packages, no source build:

```sh
uv sync --extra gui        # installs pyside6 from wheels only
uv run seestar-controller gui
```

PySide6 is never a hard dependency: a plain `uv sync` (headless) never
installs it, and the CLI works without it. Installing needs no system
packages, but on desktop Linux the Qt *runtime* may ask for system libs at
launch — the known one is `libxcb-cursor0` (Qt >= 6.5 refuses to load the
xcb platform plugin without it; Debian/Ubuntu: `sudo apt install
libxcb-cursor0`, Fedora: `xcb-util-cursor`), plus `libGL`/`libxkbcommon` if
Qt complains. On Wayland, `QT_QPA_PLATFORM=wayland uv run seestar-controller
gui` skips xcb entirely.

The legacy GTK4/libadwaita shell (`ui` package, PyGObject) is still in the
tree while the remaining views are ported one by one; launch it with
`uv run seestar-controller gui-gtk`. PyGObject has no cp314 wheel on PyPI,
so that path needs a system gi (see `docs/wiki/dependency-upgrade.md`,
issue-06 entry) and is removed once the migration completes.

The package keeps a strict two-layer split: pure-Python modules (`ui.state`,
`ui.settings`, `ui.connection`, `ui.notifications`, `link`, `store`, the
pure parts of `observing`, `visibility`, …) never import a GUI toolkit —
neither `gi` nor `PySide6` — and are fully unit-testable headless; widget
modules (`qt/`, the GTK `ui.app` / `ui.views` / `*_view.py` files) import
the toolkit at module top and are re-exported lazily from their package
`__init__` (PEP 562), so importing the package never pulls in the toolkit
and the CLI works without the `gui` extra. A subprocess test enforces the
boundary (`tests/test_pyside6_boundary.py`).

## Testing

```sh
uv run pytest -q -n auto                  # full suite, parallel, headless
uv run pytest -q -n auto -m "not slow"    # fast loop (skips slow integration tests)
```

Widget tests need no display: the PySide6 widget tests
(`tests/test_qt_*_widgets.py`) run on the offscreen QPA platform —
`QT_QPA_PLATFORM=offscreen` is set in `tests/conftest.py` — and the legacy
GTK ones under `xvfb-run -a uv run pytest` on a desktop. All of them guard
with `pytest.importorskip(...)` (`"PySide6"` / `"gi"`) and skip when the
toolkit or a display is unavailable, so headless CI without the `gui` extra
skips them cleanly. Rule for future ui code: pure modules never import
`gi` **or** `PySide6`; widget modules do, lazily exported from the package.
Controller tests build app-level controllers headless via the `ui_harness`
fixture in `tests/conftest.py` (fakes only — no network, no toolkit).

## Development

- Lint/typecheck before committing: `uv tool run ruff check` and `uv tool run ty check`.
- Each ticket gets its own commit on its own branch off `main`, developed in a
  git worktree under `~/.vibe/worktrees/`; see `AGENTS.md`.
