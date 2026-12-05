# ZWO Seestar S50 — native on-device storage layout (research findings)

Scope of this note: the files the scope itself produces **before any third-party app touches
them** — i.e. what you see when the scope is mounted over USB, browsed over the network, or
downloaded via the official Seestar app / the scope's own HTTP + JSON-RPC services.

Primary sources used: the `seestarpy` and `seestar_alp` GitHub repos (both parse this layout
against real hardware), the Seestar app's decompiled command list shipped in seestarpy,
ZWO's official blog/forum, and this repo's own live probes of a real S50 on fw 9.75
(`docs/wiki/progress.md`, 2026-11-20 entry). Every claim carries a URL in §6.

---

## 1. Summary

- All captures live on the scope's **internal eMMC** under a root folder **`MyWorks/`**.
  Over USB the scope enumerates as a mass-storage drive whose root contains `MyWorks`
  (plus `DarLibrary/` / `darklibrary/` for master darks). Over the network the same eMMC
  is exposed as an **unauthenticated SMB share named `EMMC Images`** (port 445), and as
  **plain HTTP on port 80** (`http://<scope-ip>/MyWorks/...`). The **JSON-RPC command
  socket is TCP port 4700** (not a web UI) and is used for *listing*; downloads are HTTP GET.
- Per imaging target the scope creates **two folders**: `<Target>/` for the on-device
  stacked result and `<Target>_sub/` for the individual sub-frames (older firmware used
  the hyphen form `<Target>-sub/`). Folder names are the target name as typed in the app.
- File names encode the metadata in the name itself:
  `Light_<target>_<exp>s_<FILTER>_<yyyymmdd>-<hhmmss>.fit` for subs,
  `Stacked_<n>_<target>_<exp>s_<FILTER>_<ts>.fit` / `DSO_Stacked_<n>_...fit` for stacks,
  plus `.jpg` previews and `_thn.jpg` thumbnails, and `.avi` videos.
- **No JSON/TXT sidecar is written next to the FITS files** by the firmware; the metadata
  lives (a) in the filename, (b) in the FITS header cards (DATE-OBS, EXPTIME, GAIN, OBJECT,
  RA, DEC, TELESCOP, FILTER, …), and (c) in the RPC listing entries
  (`{name, date, size_k, is_dir, file_cnt, avi_duration_sec}`) and events (`SaveImage`
  carries `filename` + `fullname` = `MyWorks/<folder>/<file>`).

---

## 2. Where the storage lives and how it is reached

| Surface | What it exposes | Source |
|---|---|---|
| Internal storage | eMMC; the app-visible root of the user partition is `MyWorks/` | seestarpy `data.py` (`ROOT_DIR = "MyWorks"`) |
| USB cable | Scope shows up as a USB drive ("Seestar"); root contains `MyWorks/`, `DarLibrary/` | ZWO blog; ZWO forum; astrobackyard review |
| SMB (port 445) | Share **`EMMC Images`**, no authentication (`username=''`, `password=''`); paths like `MyWorks/M 81/...`; used for listing-with-sizes, upload, delete | seestarpy `data.py` (`SHARE_NAME = "EMMC Images"`) |
| HTTP (port 80) | Built-in file server; `GET http://<ip>/MyWorks/<folder>/<file>` (URL-quoted, `/` safe) returns `application/octet-stream`; this is how downloads are done | seestarpy `data.py::_build_http_url`, `download_file`; this repo `link/frames.py` |
| JSON-RPC (TCP 4700) | Command socket (signed handshake). Listing RPCs: `get_albums`, `get_img_file_page_number {"dir": "MyWorks/<folder>", "skip_avi": bool}`, `get_img_file_page_name {"page": int}` (stateful cursor, 20 files/page). **This is not a web UI** — the user-facing "web" download path is HTTP port 80 + the app | seestarpy `connection.py` (`DEFAULT_PORT = 4700`), `raw.py` |

Note on the "web UI at port 4700" phrasing in the ticket: 4700 is the JSON-RPC *command*
socket; file *serving* is HTTP on port 80 under `/MyWorks/...`, and the official app's
"download to phone" goes through the same scope-side services (ZWO blog tutorial).

ZWO's own words (official forum staff): "JPEG and MP4 files are stored in the phone's photo
album. FITS files are stored in the Seestar S50 machine. AVI files are also stored inside
the Seestar S50 machine." and "When saving a single frame is enabled, a subdirectory will
be created" (stargazing mode) — https://bbs.zwoastro.com/d/17503-subdirectory-creation-and-file-storage-on-s50

---

## 3. Directory structure (as seen on USB mount / SMB share / HTTP root)

```
<eMMC root>  (SMB share "EMMC Images"; USB drive root; HTTP root)
├── MyWorks/                          # ROOT_DIR — all observation output
│   ├── M 81/                         # one folder per target (stacked results)
│   │   ├── Stacked_37_M 81_10.0s_IRCUT_20250607-221810.fit
│   │   ├── Stacked_37_M 81_10.0s_IRCUT_20250607-221810.jpg
│   │   ├── Stacked_37_M 81_10.0s_IRCUT_20250607-221810_thn.jpg   # thumbnail
│   │   └── DSO_Stacked_33_M 81_20.0s_20260311_213509.fit        # batch-stack output
│   ├── M 81_sub/                     # sub-frames for the same target ("_sub" suffix, fw ≥ ~7.x)
│   │   ├── Light_M 81_10.0s_IRCUT_20250607-221746.fit
│   │   ├── Light_M 81_10.0s_IRCUT_20250607-221758.fit
│   │   ├── ... (one .fit + .jpg + _thn.jpg per saved frame; count can be 2000+)
│   │   └── Light_M 81_10.0s_IRCUT_20250607-221746_thn.jpg
│   ├── Lunar/  / Lunar_sub/
│   ├── Solar/                        # solar-system targets are grouped under group_name "SolarSystem" in get_albums
│   ├── <mosaic/plan target name>/    # each plan/mosaic target gets its own folder the same way
│   └── ...                           # older firmware (e.g. 2024): "M 81-sub", "Algol-sub" (hyphen)
├── DarLibrary/  (older fw)  /  darklibrary/  (newer fw)   # sibling of MyWorks, NOT inside it
│   └── MasterDark_xxxxx.fit          # master dark (dark+bias already subtracted from subs)
└── ...                               # AVI videos also stored inside the machine (listed with avi_duration_sec)
```

Evidence:
- `MyWorks/<target>/` + `MyWorks/<target>_sub/`, `get_albums` → `{"path": "MyWorks", "list": [{group_name: "DeepSky"|"SolarSystem", files: [{name, thn, count, type}]}]}` with `thn` like `M 81/Stacked_37_M 81_10.0s_IRCUT_20250607-221810_thn.jpg` and `M 81_sub/Light_M 81_10.0s_IRCUT_20250607-221746_thn.jpg` — seestarpy `raw.py::get_albums` docstring: https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py
- Transports table (listing=4700 JSON-RPC, download=port 80 HTTP, upload/delete=SMB 445) and `M 81` / `M 81_sub` / `Lunar` example, filetype filters `fit`, `jpg`, `thn.jpg` (`_thn.jpg`), `*jpg`; stack example `DSO_Stacked_33_M 81_20.0s_20260311_213509.fit` — https://github.com/astronomyk/seestarpy/blob/main/docs/examples/data_management.rst
- `SHARE_NAME = "EMMC Images"`, `ROOT_DIR = "MyWorks"`, HTTP URL `http://<ip>/MyWorks/...` — https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/data.py
- Older hyphen form: `http://192.168.110.30/MyWorks/Algol-sub/Light_Algol_90.0s_LP_20240319-225247.jpg` — seestar_alp bruno collection: https://github.com/smart-underworld/seestar_alp/blob/main/bruno/Seestar%20Alpaca%20API/Files/http%20get%20image%20file.bru
- ZWO forum user report over USB: `DarLibrary/MasterDark_xxxxx.fit`, `MyWorks/M 31/` (stacked FIT+JPG), `MyWorks/M 31-sub/` (all single photos FIT+JPG); "Stored FIT images already have the dark frame subtracted" — https://bbs.zwoastro.com/d/17144-dark-bias-and-flat-images
- USB drive shows `MyWorks` with a `Solar` folder etc. — https://bbs.zwoastro.com/d/17037-how-do-you-retrieve-a-photo-from-the-seestar ; https://astrobackyard.com/seestar-s50-review/ ("recognize the Seestar as a new drive… look for the 'MyWorks folder'")
- Newer firmware lower-case `darklibrary/` sits **beside** `MyWorks` (sibling, not child) — https://github.com/mjm1138/m110/pull/180
- Tree with `.fit` + `.jpg` + `_thn.jpg` in both folder kinds — https://github.com/brethil/seestar-sub-files-helpers (README)
- Example tree `MyWorks/ M 42/ Stacked_60_M 42_10.0s_IRCUT_20260304-213512.fit`, `M 42_sub/ Light_M 42_...fit` — https://akastroid.com/blog/seestar-fits-guide/
- ZWO official: captures are saved to "the telescope's internal onboard storage", browsable in the app's **My Album**, exportable to phone (batch or single) or copyable to PC over USB — https://www.seestar.com/blogs/tutorial/seestar-file-storage-download-guide

### Listing RPC details (fw 9.75 dialect, live-verified in this repo)

- `get_albums` (no params) → folders directly under `MyWorks`; sub-frame folders end in `_sub`.
- `get_img_file_page_number {"dir": "MyWorks/<folder>", "skip_avi": false}` → page count (20 files/page; unknown dir → 0). **Stateful**: one directory cursor per device.
- `get_img_file_page_name {"page": n}` → `[{name, date, size_k, is_dir, file_cnt, avi_duration_sec}]`; sizes in **KB** (rounded); `skip_avi=true` excludes AVI videos.
- Download = `GET http://<ip>/` + URL-quoted `MyWorks/<folder>/<file>` → 200 `application/octet-stream`.
  Sources: seestarpy `raw.py`/`data.py` (URLs above); this repo `src/seestar_controller/link/frames.py` (ROOT_DIR, SUB_FOLDER_SUFFIX="_sub", PAGE_SIZE=20) and `docs/wiki/progress.md` 2026-11-20 fw-9.75 entry (live probe: 4451 records via `get_albums`, one 4,152,960-byte FITS over HTTP, header EXPTIME 10.0 / GAIN 80 / OBJECT "NGC 2244 Satellite Cluster" / RA 98.36667 / DEC 4.880833).
- Older firmware dialect: `list_frames {"kind": "sub"|"stack", "since": epoch}` → records `{id, kind, time, epoch, exposure, gain, target, size}` and `get_frame {"id"}` → record + `fits_b64`. On fw 9.75 these answer error 103. Source: `src/seestar_controller/link/frames.py` module docstring + `docs/wiki/progress.md` 2026-11-20.
- Firmware method names (decompiled Seestar app v3.0.2, shipped in seestarpy): `get_albums`, `get_img_file_page_number`, `get_img_file_page_name`, `get_img_file`, `get_img_file_info`, `set_img_file_info`, `get_img_file_in_jpg`, `file_rename`, `delete_image`, `delete_all_image` — https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt

---

## 4. File naming conventions

| Kind | Pattern | Example |
|---|---|---|
| Sub-frame (FITS) | `Light_<target>_<exp>s_<FILTER>_<yyyymmdd>-<hhmmss>.fit` | `Light_M 81_10.0s_IRCUT_20250607-221746.fit`, `Light_Algol_90.0s_LP_20240319-225247.jpg` |
| Sub-frame preview/thumbnail | same name with `.jpg` / `_thn.jpg` suffix | `Light_M 81_10.0s_IRCUT_20250607-221746_thn.jpg` |
| On-device stack (FITS) | `Stacked_<n>_<target>_<exp>s_<FILTER>_<ts>.fit` (n = stacked frame count) | `Stacked_1_Mizar_10.0s_IRCUT_20250717-203726.fit` (real `SaveImage` event, seestarpy `testing/event_output.txt`) |
| Batch/plan stack output | `DSO_Stacked_<n>_...` | `DSO_Stacked_33_M 81_20.0s_20260311_213509.fit` (seestarpy `data.py`) |
| Stack preview | `Stacked_..._.jpg` (event field `jpg_name` = `MyWorks/Mizar/Stacked_..._20250717-203726.jpg`) | seestarpy `testing/event_output.txt` |
| Master dark | `MasterDark_xxxxx.fit` inside `DarLibrary/`/`darklibrary/` | ZWO forum d/17144 |
| Video | `.avi` inside the machine (listed with `avi_duration_sec`, excludable via `skip_avi`); `.mp4` goes to the phone album | ZWO forum d/17503; seestarpy `raw.py` |

- The filename regex already implemented in this repo (`link/frames.py::_FILENAME_RE`):
  `^(?:Light|Stacked_\d+|DSO_Stacked)_(?P<target>.+?)_(?P<exp>\d+(?:\.\d+)?)s(?:_(?P<filter>[A-Za-z0-9]+))?_(?P<date>\d{8})-(?P<tod>\d{6})\.fits?$`
  — source: `src/seestar_controller/link/frames.py` (`parse_filename_meta`).
- Filter tokens seen in the wild: `IRCUT` (built-in IR-cut), `LP` (light-pollution filter). Exposure is seconds with one decimal (`10.0s`, `20.0s`, `90.0s`). Timestamp is local? — treated as UTC by this repo (`parse_filename_meta` assumes UTC; FITS `DATE-OBS` is the authoritative UTC time).
- Note: the ticket's hypothesized names `Sub_*.fit` / `Stack_*.fit` / `*_enhanced.fit` do **not** match what current firmware writes — actual prefixes are `Light_` and `Stacked_<n>_` / `DSO_Stacked_<n>_`; "enhanced" results are app-side JPGs (the stacked FITS on the scope is the pre-stretch calibrated data). The `-sub` vs `_sub` folder suffix is a firmware-generation difference (hyphen on ~2024 firmware, underscore on fw ≥ ~7.x / 9.75). Sources: seestarpy `stack.py` naming docs (https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/stack.py), seestar_alp bruno file (URL above), ZWO forum d/17144, this repo `link/frames.py`.
- Batch stacking writes its output back into a `_sub` folder and the RPC returns `output_file: {path, files: [{name...}]}` — seestarpy `stack.py` (https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/stack.py).

---

## 5. Metadata: what is stored alongside / inside the captures

The scope writes **no `.json`/`.txt` sidecar per image** (a community cleanup script still
deletes `*.lst`, `*.seq`, `*.txt`, `*_thn.jpg` when copying — auxiliary text files can
appear in folders, but they are not per-frame metadata: https://github.com/brethil/seestar-sub-files-helpers `params.py`).
Metadata is available from three places:

1. **Filename** (see §4): target, exposure seconds, filter, `yyyymmdd-hhmmss` timestamp.
2. **FITS primary header** of every `.fit` (live-verified on S50 fw 9.75 and parsed by
   this repo's `read_fits_header_meta`): `DATE-OBS` (UTC ISO, exposure start), `EXPTIME`
   (s), `GAIN`, `OBJECT` (target name), `RA`, `DEC` (degrees). Community header dumps add
   `TELESCOP='S50_xxxxxxxx'` (unit id), `FILTER='IRCUT'`, `CCD-TEMP`, `FOCUSPOS`,
   `SITELAT`/`SITELONG`.
   Sources: `src/seestar_controller/link/frames.py::read_fits_header_meta`;
   `docs/wiki/progress.md` 2026-11-20 live probe;
   https://skycruncher.io/learn/notes/what-your-seestar-saves/
3. **RPC listing / events**: listing entries `{name, date, size_k, is_dir, file_cnt,
   avi_duration_sec}` (seestarpy `raw.py::get_img_file_page_name`); `get_albums` gives per
   folder `{name, thn, count, type}` and group names (`DeepSky`, `SolarSystem`); the
   `SaveImage` event carries `filename` + `fullname` (`MyWorks/Mizar/Stacked_...fit`), the
   `Stack` event carries `jpg_name`, `stacked_frame`, `dropped_frame`, `lapse_ms`,
   `frame_errcode` (seestarpy `testing/event_output.txt`); `get_img_file_info` /
   `set_img_file_info` exist for per-file info in the app protocol (seestarpy
   `decompiled_api_commands.txt`).

Caveats worth knowing for an importer:
- Listing sizes are **KB-rounded** (`size_k * 1024`); a marginal Wi-Fi link can truncate
  an HTTP download **without error** — verify downloaded size against the listing (allow
  ≥1 KB slack) — seestarpy `data.py`/`docs/examples/data_management.rst`.
- `get_albums` **under-reports** folders vs. a real SMB walk of `MyWorks` (measured 0–8
  missing, worst 33 reported vs 41 real) — for a complete scan, walk the SMB share or the
  mounted USB volume, not just `get_albums` — seestarpy `data.py::list_folders` warning.
- The listing cursor is **stateful per device** — never run two listing sequences against
  one scope concurrently — seestarpy `data.py::list_folder_contents` warning.
- Stored FITs already have the master dark (dark+bias) subtracted — don't re-subtract —
  ZWO forum d/17144.

---

## 6. Citations

1. seestarpy `data.py` — `SHARE_NAME="EMMC Images"`, `ROOT_DIR="MyWorks"`, SMB 445 upload/delete, HTTP port-80 download, KB sizes, truncation & album-under-reporting warnings:
   https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/data.py
2. seestarpy `raw.py` — `get_albums` response shape (`path: "MyWorks"`, groups `DeepSky`/`SolarSystem`, `thn` paths), `get_img_file_page_number {dir, skip_avi}` / `get_img_file_page_name {page}` (20/page, entry fields incl. `avi_duration_sec`):
   https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py
3. seestarpy `connection.py` — `DEFAULT_PORT = 4700` (JSON-RPC command socket):
   https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/connection.py
4. seestarpy docs "Managing Files on the Seestar" — transports table (list 4700 / download 80 / SMB 445), `M 81` + `M 81_sub`, `Light_M 81_10.0s_IRCUT_...fit`, `DSO_Stacked_33_M 81_...fit`, filetype filters `fit|jpg|thn.jpg|*jpg`:
   https://github.com/astronomyk/seestarpy/blob/main/docs/examples/data_management.rst
5. seestarpy `stack.py` — sub path `MyWorks/M 101_sub/Light_M 101_10.0s_LP_....fit`, naming grammar, batch-stack `output_file`:
   https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/stack.py
6. seestarpy `testing/event_output.txt` — real `SaveImage` event `fullname: MyWorks/Mizar/Stacked_1_Mizar_10.0s_IRCUT_20250717-203726.fit`, `Stack` event `jpg_name`:
   https://github.com/astronomyk/seestarpy/blob/main/testing/event_output.txt
7. seestarpy `decompiled_api_commands.txt` — firmware RPC names incl. `get_albums`, `get_img_file_page_number/name`, `get_img_file_info`, `set_img_file_info`, `file_rename`, `delete_image`:
   https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt
8. seestarpy repo (project): https://github.com/astronomyk/seestarpy
9. seestar_alp `device/seestar_device.py::get_last_image` — album `path` + `thn` → `.jpg` URL construction:
   https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py
10. seestar_alp bruno "http get image file" — `http://192.168.110.30/MyWorks/Algol-sub/Light_Algol_90.0s_LP_20240319-225247.jpg` (older hyphen `-sub`, LP filter):
    https://github.com/smart-underworld/seestar_alp/blob/main/bruno/Seestar%20Alpaca%20API/Files/http%20get%20image%20file.bru
11. seestar_alp repo: https://github.com/smart-underworld/seestar_alp
12. ZWO official blog "How to Find Seestar File Storage" — onboard storage, My Album, app download, USB-cable copy to PC:
    https://www.seestar.com/blogs/tutorial/seestar-file-storage-download-guide
13. ZWO user forum d/17503 — "JPEG and MP4 → phone album; FITS and AVI → inside the Seestar machine"; `_sub`-style subdirectory only in stargazing mode with save-single-frame enabled:
    https://bbs.zwoastro.com/d/17503-subdirectory-creation-and-file-storage-on-s50
14. ZWO user forum d/17144 — USB view: `DarLibrary/MasterDark_xxxxx.fit`, `MyWorks/M 31/` stacked FIT+JPG, `MyWorks/M 31-sub/` single frames FIT+JPG; darks already subtracted from stored FITs:
    https://bbs.zwoastro.com/d/17144-dark-bias-and-flat-images
15. ZWO user forum d/17037 — MyWorks folder visible over USB ("Solar" folder example):
    https://bbs.zwoastro.com/d/17037-how-do-you-retrieve-a-photo-from-the-seestar
16. ZWO Seestar S50 User Manual (PDF): https://i.zwoastro.com/wp-content/uploads/2025/06/4a9ec16c2b004b518b414facc5eab5e5.pdf ; guides page: https://www.zwoastro.com/guides-and-manuals/
17. brethil/seestar-sub-files-helpers — real tree `MyWorks/{IC 1318, IC 1318_sub, ...}` with `.fit`+`.jpg`+`_thn.jpg`; cleanup deletes `*.lst *.seq *.txt *_thn.jpg`:
    https://github.com/brethil/seestar-sub-files-helpers
18. skycruncher — example sub FITS header (`TELESCOP='S50_…'`, `EXPTIME`, `GAIN`, `FILTER='IRCUT'`, `CCD-TEMP`, `FOCUSPOS`, `DATE-OBS` UTC, `RA`, `DEC`, `SITELAT`):
    https://skycruncher.io/learn/notes/what-your-seestar-saves/
19. m110 PR #180 — newer firmware `darklibrary/` beside (not inside) `MyWorks`, master darks importable:
    https://github.com/mjm1138/m110/pull/180
20. astrobackyard S50 review — USB: scope appears as a drive, images in `MyWorks`:
    https://astrobackyard.com/seestar-s50-review/
21. HOYS — over the network the share is `EMMC Images` containing `MyWorks`; USB drive named after unit (`S50_XXXXXXXX`):
    https://hoys.space/lightcurve-of-the-week-262/
22. stelora guide — USB drive "Seestar" → `MyWorks/<target>/Stacked_….fit`; network share `EMMC Images` mirrors it; subs in `<target>_sub/Light_…`:
    https://stelora.app/guides/seestar-fits-files
23. akastroid guide — example tree `MyWorks/ M 42/ Stacked_60_M 42_10.0s_IRCUT_….fit`, `M 42_sub/ Light_M 42_….fit`:
    https://akastroid.com/blog/seestar-fits-guide/
24. This repo, live-probed wire contract (fw 9.75, real S50, 2026-11-20): `docs/wiki/progress.md` (2026-11-20 fw-9.75 entry) and `src/seestar_controller/link/frames.py` (ROOT_DIR/SUB_FOLDER_SUFFIX/PAGE_SIZE/filename regex/FITS-header parser, legacy `list_frames`/`get_frame` dialect).

---

## 7. Implications for the import ticket

What an importer of **native scope output** (a mounted USB volume, an `EMMC Images` SMB
copy, or a folder downloaded via the app/HTTP) must do:

1. **Scan roots**: the volume/share root, not just `MyWorks/` — include the sibling
   `DarLibrary/`/`darklibrary/` (master darks → calibration, not frames). Inside
   `MyWorks/`, enumerate target folders; classify by suffix: `*_sub` (or legacy `*-sub`) =
   sub-frames, plain name = stacked results. Don't rely solely on the `get_albums` RPC —
   it under-reports; a filesystem/SMB walk is authoritative.
2. **Classify files by name/extension**: `.fit`/`.fits` are the data;
   `Light_*` → sub-frame (`kind="sub"`), `Stacked_<n>_*` / `DSO_Stacked_*` → stack
   (`kind="stack"`); `.jpg` are previews, `*_thn.jpg` thumbnails — skip or use as preview
   only; `.avi` videos — skip (or separate asset class); aux `*.lst/*.seq/*.txt` — ignore.
3. **Parse the filename** with the existing regex (`link/frames.py::parse_filename_meta`)
   to get target, exposure, filter, timestamp without opening the file — but treat the
   timestamp as provisional and the FITS `DATE-OBS` as authoritative UTC.
4. **Read the FITS header** (`read_fits_header_meta`) for DATE-OBS/EXPTIME/GAIN/OBJECT/RA/DEC
   (plus TELESCOP/FILTER/SITELAT/… when present) — this is where ra/dec, gain, filter state
   and site location actually live; the filename carries no ra/dec and no location.
5. **Map to sessions/frames**: one target folder can accumulate **multiple nights**
   (e.g. `M 81_sub` with 2053 files) — do not treat a folder as one session. Group frames
   into sessions by timestamp (e.g. gap > a few minutes between consecutive subs starts a
   new session), matching `store.start_session`/`store_frame(project, session_id, kind,
   fits_bytes, meta)` in `project-store` tickets 02/03: sub → `subs/<session>/`, stack →
   `stacks/<session>/`, metadata row from header (JD from DATE-OBS) with filename fields as
   fallback. Target folder name → project/target name (OBJECT header overrides when present).
6. **Dedupe & verify**: filenames are unique per capture (timestamp to the second); when
   re-importing a growing folder, key on `MyWorks/<folder>/<file>` path or filename+size.
   If the source was HTTP-downloaded, verify byte size against the KB-rounded listing
   (truncation is silent); on USB/SMB copies, trust the filesystem size.
7. **Darks**: `MasterDark_*.fit` in `DarLibrary`/`darklibrary` are calibration masters —
   route to a calibration area, not to sessions; subs are already dark-subtracted, so the
   importer must not apply them again.
8. **Legacy variants to tolerate**: hyphen `-sub` folder suffix and older RPC dialects
   (`list_frames`/`get_frame` with `fits_b64`) on old firmware; if importing from a live
   scope rather than a copied folder, use `link/compat.py` which already speaks both
   dialects (fw < 9.75 and 9.75) and handles the stateful page cursor.
