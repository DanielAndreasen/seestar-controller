"""Settings dialog widget — the PySide6 WIDGET layer of ui-shell ticket 02
(pyside6-migration ticket 01: the settings-dialog hook point of the Qt
shell).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state` / :mod:`.settings`) or eagerly by the
package ``__init__`` — the pure layer stays toolkit-free and headless-testable
(see ``tests/test_pyside6_boundary.py``).

Layout: a :class:`QDialog` titled "Settings" with a form of one
:class:`QLineEdit` per :data:`~seestar_controller.ui.state.EDITABLE_SETTINGS_KEYS`
(``scope_ip``, ``key_path``, ``project_root``,
``photometry_comp_search_radius_deg``, plus the observing-site rows
``site_latitude`` / ``site_longitude`` / ``site_elevation_m`` /
``site_timezone``), each with a validation label next to it, and a button
row with **Cancel** and **Save** (Save disabled while invalid). The
app-managed ``last_project`` setting is persisted with the rest of the
settings but not shown as an editable row.

Validation UX (same documented choices as the GTK dialog):

- **Live validation** — every edit re-runs the pure-layer
  :meth:`~seestar_controller.ui.settings.SettingsController.validate` /
  :meth:`~...SettingsController.flags` over all the entries; each row's
  label shows the hard error (red) or the soft flag (amber), or hides when
  clean.
- **Save semantics: the Save button is DISABLED while any hard validation
  error exists**; soft flags (e.g. a missing PEM key file) never block
  saving. Clicking Save with valid values runs
  :meth:`~seestar_controller.ui.settings.SettingsController.update` (which
  persists atomically and notifies listeners) and closes the dialog;
  :meth:`SettingsDialog.save` returns whether it persisted (also usable
  programmatically / from tests).
- The dialog registers itself as a controller listener, so external settings
  changes refresh the entries while it is open.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.ui.settings import SettingsController, SettingsFieldError
from seestar_controller.ui.state import EDITABLE_SETTINGS_KEYS, SITE_SETTINGS_KEYS

#: field key -> entry row label. One entry per key of
#: :data:`~seestar_controller.ui.state.EDITABLE_SETTINGS_KEYS` (a
#: :class:`KeyError` at dialog build time means the two lists drifted apart).
FIELD_TITLES: dict[str, str] = {
    "scope_ip": "Scope IP",
    "key_path": "PEM key path",
    "project_root": "Project root",
    "photometry_comp_search_radius_deg": "Comp search radius (deg)",
    "site_latitude": "Site latitude (deg, -90..90)",
    "site_longitude": "Site longitude (deg, -180..180, east positive)",
    "site_elevation_m": "Site elevation (m)",
    "site_timezone": "Site timezone (IANA name, e.g. Europe/Berlin)",
}

_ERROR_STYLE = "color: #c01c28;"
_FLAG_STYLE = "color: #b8860b;"


class SettingsDialog(QDialog):
    """The settings dialog: one entry per settings key + Save/Cancel.

    Constructed with a :class:`~seestar_controller.ui.settings.SettingsController`
    (the pure layer does the validating/persisting; this widget stays thin).
    Present it with ``dialog.exec()`` (modal) or ``dialog.show()``.
    """

    def __init__(self, controller: SettingsController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        self._controller = controller
        self._updating = False  # guards the listener -> entry refresh loop

        layout = QVBoxLayout(self)

        def make_group(title: str, keys: tuple[str, ...] | list[str]) -> QGroupBox:
            group = QGroupBox(title)
            form = QFormLayout(group)
            for key in keys:
                row_widget = QWidget()
                row_layout = QVBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                entry = QLineEdit(controller.values.get(key, ""))
                entry.setObjectName(f"entry_{key}")
                error_label = QLabel("")
                error_label.setObjectName(f"error_{key}")
                error_label.setWordWrap(True)
                error_label.hide()
                entry.textChanged.connect(lambda _text, k=key: self._on_entry_changed(k))
                row_layout.addWidget(entry)
                row_layout.addWidget(error_label)
                form.addRow(FIELD_TITLES[key], row_widget)
                self._rows[key] = entry
                self._error_labels[key] = error_label
            return group

        self._rows: dict[str, QLineEdit] = {}
        self._error_labels: dict[str, QLabel] = {}
        editable = list(EDITABLE_SETTINGS_KEYS)
        connection_keys = [k for k in editable if k not in SITE_SETTINGS_KEYS]
        site_keys = [k for k in editable if k in SITE_SETTINGS_KEYS]
        layout.addWidget(
            make_group("Connection, storage & photometry", connection_keys)
        )
        layout.addWidget(make_group("Observing site", site_keys))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save
        )
        self._save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self._save_button.setObjectName("saveButton")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._on_save_clicked)
        layout.addWidget(buttons)

        # External settings changes refresh the entries while the dialog is open.
        controller.add_listener(self._on_settings_changed)
        self.refresh_validation()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def controller(self) -> SettingsController:
        """The pure-layer settings controller backing this dialog."""
        return self._controller

    @property
    def save_button(self):
        """The Save button (disabled while invalid — documented choice)."""
        return self._save_button

    def entry_for(self, key: str) -> QLineEdit:
        """The entry for a settings ``key``."""
        return self._rows[key]

    def error_label_for(self, key: str) -> QLabel:
        """The validation label for a settings ``key``."""
        return self._error_labels[key]

    def values(self) -> dict[str, str]:
        """The current entry texts as a settings dict."""
        return {key: self._rows[key].text() for key in EDITABLE_SETTINGS_KEYS}

    def set_field(self, key: str, value: str) -> None:
        """Set one entry's text (triggers live re-validation via textChanged)."""
        self._rows[key].setText(value)

    def save_sensitive(self) -> bool:
        """Whether Save is currently enabled (no hard validation errors)."""
        return self._save_button.isEnabled()

    def refresh_validation(self) -> None:
        """Re-run live validation: update the error labels + Save enabled state."""
        values = self.values()
        errors = self._controller.validate(values)
        flags = self._controller.flags(values)
        for key in EDITABLE_SETTINGS_KEYS:
            label = self._error_labels[key]
            if key in errors:
                label.setText(errors[key])
                label.setStyleSheet(_ERROR_STYLE)
                label.show()
            elif key in flags:
                label.setText(flags[key])
                label.setStyleSheet(_FLAG_STYLE)
                label.show()
            else:
                label.setText("")
                label.hide()
        self._save_button.setEnabled(not errors)

    def save(self) -> bool:
        """Attempt to save; returns True when the values were persisted.

        Blocked (returns False, nothing persisted) while any hard validation
        error exists — the Save button is also disabled then (documented
        choice). On success the controller persists + notifies and the dialog
        closes.
        """
        values = self.values()
        if self._controller.validate(values):
            self.refresh_validation()
            return False
        try:
            self._controller.update(**values)
        except SettingsFieldError:
            self.refresh_validation()
            return False
        self.accept()
        return True

    # -- internals ---------------------------------------------------------------

    def _on_entry_changed(self, _key: str) -> None:
        self.refresh_validation()

    def _on_save_clicked(self) -> None:
        self.save()

    def _on_settings_changed(self, values: dict[str, str]) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            for key in EDITABLE_SETTINGS_KEYS:
                text = values.get(key, "")
                if self._rows[key].text() != text:
                    self._rows[key].setText(text)  # fires textChanged -> refresh
            self.refresh_validation()
        finally:
            self._updating = False
