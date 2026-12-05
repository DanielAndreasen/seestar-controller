# Spec: test-hygiene

Status: implemented in 63bec21 (merged to master)

## Problem Statement

The full suite passes but is noisy: 1 test skips (`tests/test_mosaic_stitch.py:638` — optional `reproject` not installed) and 244 warnings (mostly astropy `FITSFixedWarning` datfix/celfix on synthetic WCS headers, photutils `RuntimeWarning` NaN ops in DAOStarFinder, `NoDetectionsWarning`, Qt warnings in widget tests).

## Solution

Make `uv run pytest -q -n auto` run with 0 skips and (ideally) 0 warnings, fixing root causes where cheap (add missing MJD-OBS/celestial axes to synthetic FITS headers; guard NaN paths; add `reproject` to the dev dependency group so the mosaic test runs) and using targeted `filterwarnings` entries in pyproject only for warnings that are genuinely expected library behavior.

## User Stories

1. As a developer, I want no skipped tests in the default suite.
2. As a developer, I want a warning-free test run so new warnings stand out.

## Implementation Decisions

- `reproject` into the dev group (+ uv.lock re-lock) unless the test can be rewritten without it — decide by reading the test.
- Categorize all 244 warnings first; fix root cause where cheap, else narrowly scoped `filterwarnings` in `[tool.pytest.ini_options]` (never blanket `ignore`).
- Never weaken a test to silence a warning.

## Testing Decisions

- Full suite: 0 skipped, 0 warnings (or only documented-expected ones with a reason), both no-extra and --extra gui modes; ty/ruff clean.
