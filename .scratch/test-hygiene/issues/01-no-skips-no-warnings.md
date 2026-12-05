# 01: Eliminate the 1 skipped test and the 244 test warnings

**What to build:** `uv run pytest -q -n auto` currently reports `3339 passed, 1 skipped, 244 warnings`.

- Skipped: `tests/test_mosaic_stitch.py:638` — `pytest.importorskip('reproject')`. Fix by adding `reproject` to the dev dependency group (re-lock uv.lock) so the test runs, unless reading the test shows it can be rewritten without reproject.
- Warnings (244): categorize first (`pytest -q -n auto -W default` / warnings summary). Known buckets: astropy `FITSFixedWarning` (datfix MJD-OBS from DATE-OBS, celfix unmatched celestial axes) on synthetic test FITS headers; photutils `RuntimeWarning: invalid value encountered` in DAOStarFinder; `NoDetectionsWarning`; Qt warnings in qt widget tests. Fix root causes where cheap (e.g. add MJD-OBS to synthetic headers, guard NaN inputs); otherwise add narrowly-scoped `filterwarnings` entries in `[tool.pytest.ini_options]` with a comment saying why each is expected. Never blanket-ignore, never weaken a test.

**Blocked by:** None.

**Status:** implemented in 63bec21 (merged to master)

- [ ] 0 skipped in the default suite (both no-extra and --extra gui modes)
- [ ] 0 warnings (or only explicitly-documented expected ones)
- [ ] Full suite green both modes; ty==1.0 + ruff==0.17.6 clean
