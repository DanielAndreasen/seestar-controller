# Spec: native-run-import

Status: implemented (ticket 01, branch wt/native-import)

## Problem Statement

Observations taken with the same telescope before this app existed live in the scope's native storage (`MyWorks/` on the internal eMMC, exposed via USB mass storage, SMB "EMMC Images", or HTTP on port 80). The user wants to import those old runs into the app — under an existing project or a new one — so the historical data is usable alongside new data.

## Solution

An import flow in the Projects view: point at a native capture volume (or a folder copied from it), pick one old run (target folder) at a time — bulk import of all runs is an optional stretch in the same ticket. The importer scans `MyWorks/<Target>/` (stacks) and `<Target>_sub/` / `<Target>-sub/` (subs), classifies files by name (`Light_*` -> sub, `Stacked_*`/`DSO_Stacked_*` -> stack, skip `.jpg`/`_thn.jpg`, `.avi` separate), parses filename + FITS header (DATE-OBS, EXPTIME, GAIN, OBJECT, RA, DEC, FILTER, SITELAT/LONG) for authoritative metadata, splits sessions by timestamp gaps within a target folder, and COPIES the FITS files into the destination project (`subs/<session>/`, `stacks/<session>/`) plus DB rows via `store.start_session`/`store_frame`. Destination is chosen at import time: an existing project or a newly created one; each imported run becomes one session named/dated from the original folder.

## User Stories

1. As an observer, I want to import an old run from my scope's native storage into an existing project, so history and new data live together.
2. As an observer, I want to import an old run into a brand-new project, so I can keep campaigns separate.
3. As an observer, I want the imported run to be a normal session (frames + metadata), with files copied into the project so it is self-contained.

## Implementation Decisions

- Research backing: `.scratch/native-import-research/findings.md` (layout, naming, metadata, sources).
- Source: native `MyWorks` volume (USB/SMB/HTTP copy); classify folders by `_sub`/`-sub` suffix, files by prefix; read FITS headers for authoritative metadata (filename regex already exists in `link/frames.py`).
- Copy, never reference: destination project stays self-contained.
- Pure-Python importer module (no gi, no link import) + Projects-view UI wiring.
- Optional stretch: bulk mode walking all of `MyWorks`.

## Testing Decisions

- Fixture: synthetic `MyWorks` tree with `Light_*`/`Stacked_*` FITS (minimal headers), legacy `-sub` naming; assert session split by timestamp gap, file copy, DB rows, JD from DATE-OBS.
- No network; full suite green; ty/ruff clean.
