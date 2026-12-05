"""Command-line entry point for seestar-controller.

Subcommands:

- ``seestar-controller extract-key <seestar.apk|xapk>`` — extract the interop
  PEM key from the official Seestar Android app package (the same flow as
  seestarpy's ``python -m seestarpy.extract_pem``) and write it to the
  configured key path (``~/.config/seestar-controller/key.pem`` unless
  ``SEESTAR_KEY_PATH`` or ``--key-path`` says otherwise) with mode 0600.
- ``seestar-controller key-path`` — print the resolved PEM key path.
- ``seestar-controller gui`` — launch the PySide6 (Qt) desktop app
  (``seestar_controller.qt.app``). The ``PySide6`` import happens lazily
  inside this subcommand, so the CLI works on machines without the ``gui``
  extra. The ``gui`` extra is pure pip — PySide6 ships official manylinux
  wheels covering CPython 3.14 — so ``uv sync --extra gui`` needs no system
  packages and no source build (pyside6-migration, .scratch/pyside6-migration;
  the legacy GTK4/libadwaita layer and its ``gui-gtk`` subcommand were removed
  in ticket 11).

Also runnable as ``uv run python -m seestar_controller ...``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .link import keys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seestar-controller",
        description="Desktop controller for the Seestar S50 (the Scope).",
    )
    sub = parser.add_subparsers(dest="command")

    extract = sub.add_parser(
        "extract-key",
        help="extract the PEM key from the official Seestar Android app package",
        description=(
            "Extract the interop PEM key from the official Seestar Android "
            "app package (APK, or an XAPK whose base APK is scanned) — the "
            "same extraction as `python -m seestarpy.extract_pem <apk>` — "
            "and write it to the configured key path with mode 0600."
        ),
    )
    extract.add_argument(
        "package",
        type=Path,
        help="path to the official Seestar app package (.apk or .xapk)",
    )
    extract.add_argument(
        "--key-path",
        type=Path,
        default=None,
        help=(
            "where to write the key (default: $SEESTAR_KEY_PATH if set, else "
            "~/.config/seestar-controller/key.pem)"
        ),
    )
    extract.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing key file",
    )

    sub.add_parser(
        "key-path",
        help="print the resolved PEM key path",
    )

    sub.add_parser(
        "gui",
        help="launch the PySide6 (Qt) desktop app",
        description=(
            "Launch the PySide6 (Qt) desktop app (seestar_controller.qt.app). "
            "Needs the opt-in `gui` extra: `uv sync --extra gui` — pure pip, "
            "PySide6 ships official manylinux wheels covering CPython 3.14, so "
            "no system packages and no source build are needed to install "
            "(pyside6-migration; on desktop Linux the Qt runtime may still ask "
            "for system libs like libGL/libxkbcommon at launch — install them "
            "only if Qt complains). PySide6 is never a hard dependency, so "
            "headless `uv sync` and the rest of the CLI are unaffected."
        ),
    )
    return parser


def _cmd_extract_key(args: argparse.Namespace) -> int:
    try:
        pem = keys.extract_pem_from_package(args.package)
    except keys.KeyExtractionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    key_path = keys.resolve_key_path(args.key_path)
    if key_path.exists() and not args.force:
        print(
            f"error: a key already exists at {key_path} — not overwriting "
            f"(use --force to replace it)",
            file=sys.stderr,
        )
        return 1
    try:
        written = keys.save_key(pem, args.key_path)
    except keys.InvalidKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"extracted PEM key from {args.package} and wrote it to {written} "
        f"(mode {oct(keys.KEY_FILE_MODE & 0o777)})"
    )
    return 0


def _gui_missing_pyside6_message(exc: BaseException) -> str:
    """Clean, actionable error for `gui` when PySide6 is not installed.

    The `gui` extra is pure pip (official manylinux wheels cover CPython
    3.14), so the fix is simply `uv sync --extra gui` — no system packages,
    no source build (pyside6-migration, .scratch/pyside6-migration).
    """
    return (
        "error: the GUI needs PySide6, which is not installed in this "
        f"environment ({exc}). Fix (pure pip — official wheels cover this "
        "venv's Python 3.14, no system packages, no source build):\n"
        "       uv sync --extra gui\n"
        "     (equivalently: uv pip install --python .venv/bin/python pyside6)\n"
        "PySide6 is never a hard dependency, so headless `uv sync` and the "
        "rest of the CLI are unaffected. On desktop Linux the Qt runtime may "
        "still ask for system libs (libGL, libxkbcommon) at launch — install "
        "them only if Qt complains."
    )


def _cmd_gui() -> int:
    """Launch the PySide6 (Qt) GUI.

    The ``PySide6`` import happens here (lazily), so the rest of the CLI
    works on machines without the ``gui`` extra — headless sandboxes, CI.
    Without PySide6 this fails cleanly with an actionable message instead of
    a traceback.
    """
    try:
        from .qt.app import main as gui_main
    except (ImportError, ValueError) as exc:
        print(_gui_missing_pyside6_message(exc), file=sys.stderr)
        return 1
    return gui_main()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "extract-key":
        return _cmd_extract_key(args)
    if args.command == "key-path":
        print(keys.resolve_key_path())
        return 0
    if args.command == "gui":
        return _cmd_gui()
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
