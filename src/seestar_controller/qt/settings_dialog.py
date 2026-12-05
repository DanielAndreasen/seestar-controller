"""Settings dialog widget — the PySide6 WIDGET layer of ui-shell ticket 02
(pyside6-migration ticket 01: the settings-dialog hook point of the Qt
shell), extended with the Locations section of multi-location ticket 01.

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state` / :mod:`.settings`) or eagerly by the
package ``__init__`` — the pure layer stays toolkit-free and headless-testable
(see ``tests/test_pyside6_boundary.py``).

Layout: a :class:`QDialog` titled "Settings" with

- a form of one :class:`QLineEdit` per
  :data:`~seestar_controller.ui.state.EDITABLE_SETTINGS_KEYS` (``scope_ip``,
  ``key_path``, ``project_root``, ``photometry_comp_search_radius_deg``), each
  with a validation label next to it;
- a **Locations** group (multi-location ticket 01): a :class:`QListWidget`
  of the named locations, **Add** / **Edit** / **Remove** buttons (the editor
  is :class:`LocationEditorDialog` — name, latitude, longitude, elevation,
  timezone, live-validated with the pure :mod:`.state` validators), and a
  **default picker** (:class:`QComboBox` of the location names) — changeable
  at any time, e.g. when travelling;
- a button row with **Cancel** and **Save** (Save disabled while invalid).
  The app-managed ``last_project`` setting is persisted with the rest of the
  settings but not shown as an editable row.

Validation UX (same documented choices as the GTK dialog):

- **Live validation** — every edit re-runs the pure-layer
  :meth:`~seestar_controller.ui.settings.SettingsController.validate` /
  :meth:`~...SettingsController.flags` over all the entries AND the working
  locations list; each row's label shows the hard error (red) or the soft
  flag (amber), or hides when clean; locations errors show in the section's
  own label.
- **Save semantics: the Save button is DISABLED while any hard validation
  error exists**; soft flags (e.g. a missing PEM key file) never block
  saving. Clicking Save with valid values runs
  :meth:`~seestar_controller.ui.settings.SettingsController.update` (which
  persists atomically and notifies listeners) and closes the dialog;
  :meth:`SettingsDialog.save` returns whether it persisted (also usable
  programmatically / from tests).
- The dialog registers itself as a controller listener, so external settings
  changes refresh the entries AND the locations list while it is open.

The locations list + default are held as working copies while the dialog is
open and are only committed through ``update(locations=..., default_location=...)``
on Save (Cancel leaves the persisted settings untouched).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.ui.settings import SettingsController, SettingsFieldError
from seestar_controller.ui.state import (
    DEFAULT_LOCATION_KEY,
    EDITABLE_SETTINGS_KEYS,
    LOCATION_FIELDS,
    LOCATIONS_KEY,
    SettingsValidationError,
    validate_location,
    validate_location_field,
)

#: field key -> entry row label. One entry per key of
#: :data:`~seestar_controller.ui.state.EDITABLE_SETTINGS_KEYS` (a
#: :class:`KeyError` at dialog build time means the two lists drifted apart).
FIELD_TITLES: dict[str, str] = {
    "scope_ip": "Scope IP",
    "key_path": "PEM key path",
    "project_root": "Project root",
    "photometry_comp_search_radius_deg": "Comp search radius (deg)",
}

#: The location editor's field labels, in form order.
LOCATION_FIELD_TITLES: dict[str, str] = {
    "name": "Name",
    "latitude": "Latitude (deg, -90..90)",
    "longitude": "Longitude (deg, -180..180, east positive)",
    "elevation_m": "Elevation (m)",
    "timezone": "Timezone (IANA name, e.g. Europe/Berlin)",
}

#: The per-field validator of one location field — the pure
#: :func:`~seestar_controller.ui.state.validate_location_field`, which reuses
#: the site validators' logic with field-named error messages.
_LOCATION_FIELD_VALIDATORS = {
    field: (lambda value, f=field: validate_location_field(f, value))
    for field in LOCATION_FIELDS
}

_ERROR_STYLE = "color: #c01c28;"
_FLAG_STYLE = "color: #b8860b;"


def _location_row_text(entry: Mapping[str, Any], default_name: str) -> str:
    """The list row text of one location: name + coordinates + a default
    marker."""
    text = (
        f"{entry.get('name', '')} — lat {entry.get('latitude', '') or '?'}, "
        f"lon {entry.get('longitude', '') or '?'}"
    )
    if entry.get("name", "") == default_name:
        text += "  (default)"
    return text


class LocationEditorDialog(QDialog):
    """The add/edit sub-dialog for ONE named location.

    One :class:`QLineEdit` per :data:`LOCATION_FIELDS` field with a validation
    label under it; every edit re-runs the pure validators
    (:func:`~seestar_controller.ui.state.validate_location_name` and the
    :func:`~seestar_controller.ui.state.validate_site_*` validators) live, and
    the OK button is disabled while any field is invalid or the name is
    already taken by another location. ``location_dict()`` returns the
    normalized entry (also usable programmatically / from tests).
    """

    def __init__(
        self,
        location: Mapping[str, Any] | None = None,
        *,
        existing_names: tuple[str, ...] | list[str] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit location" if location is not None else "Add location")
        self.setMinimumWidth(420)
        self._existing_names = {name for name in existing_names if name != (location or {}).get("name")}
        self._rows: dict[str, QLineEdit] = {}
        self._error_labels: dict[str, QLabel] = {}

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        for field in LOCATION_FIELDS:
            row_widget = QWidget()
            row_layout = QVBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            initial = "" if location is None else str(location.get(field, ""))
            entry = QLineEdit(initial)
            entry.setObjectName(f"entry_{field}")
            error_label = QLabel("")
            error_label.setObjectName(f"error_{field}")
            error_label.setWordWrap(True)
            error_label.hide()
            entry.textChanged.connect(lambda _text: self.refresh_validation())
            row_layout.addWidget(entry)
            row_layout.addWidget(error_label)
            form.addRow(LOCATION_FIELD_TITLES[field], row_widget)
            self._rows[field] = entry
            self._error_labels[field] = error_label

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_button.setObjectName("okButton")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._on_ok_clicked)
        layout.addWidget(buttons)
        self.refresh_validation()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def ok_button(self):
        """The OK button (disabled while invalid — documented choice)."""
        return self._ok_button

    def field_for(self, field: str) -> QLineEdit:
        """The entry for a location ``field``."""
        return self._rows[field]

    def error_label_for(self, field: str) -> QLabel:
        """The validation label for a location ``field``."""
        return self._error_labels[field]

    def set_field(self, field: str, value: str) -> None:
        """Set one entry's text (triggers live re-validation via textChanged)."""
        self._rows[field].setText(value)

    def values(self) -> dict[str, str]:
        """The current entry texts as a location-fields dict."""
        return {field: self._rows[field].text() for field in LOCATION_FIELDS}

    def location_dict(self) -> dict[str, str]:
        """The normalized location entry; raises :class:`ValueError` (a
        :class:`~seestar_controller.ui.state.SettingsValidationError`) when
        the current values are invalid — callers should check
        :meth:`is_valid` first."""
        return validate_location(self.values())

    def is_valid(self) -> bool:
        """Whether all fields currently validate (and the name is free)."""
        return not self._field_errors()

    def refresh_validation(self) -> None:
        """Re-run live validation: update the error labels + OK enabled state."""
        errors = self._field_errors()
        for field in LOCATION_FIELDS:
            label = self._error_labels[field]
            if field in errors:
                label.setText(errors[field])
                label.setStyleSheet(_ERROR_STYLE)
                label.show()
            else:
                label.setText("")
                label.hide()
        self._ok_button.setEnabled(not errors)

    # -- internals ---------------------------------------------------------------

    def _field_errors(self) -> dict[str, str]:
        """Per-field hard errors of the current entry texts (empty = valid)."""
        errors: dict[str, str] = {}
        values = self.values()
        for field in LOCATION_FIELDS:
            try:
                _LOCATION_FIELD_VALIDATORS[field](values[field])
            except SettingsValidationError as exc:
                errors[field] = str(exc)
        name = values["name"].strip()
        if not errors.get("name") and name in self._existing_names:
            errors["name"] = f"a location named {name!r} already exists"
        return errors

    def _on_ok_clicked(self) -> None:
        if self.is_valid():
            self.accept()


class SettingsDialog(QDialog):
    """The settings dialog: one entry per settings key + the Locations
    section + Save/Cancel.

    Constructed with a :class:`~seestar_controller.ui.settings.SettingsController`
    (the pure layer does the validating/persisting; this widget stays thin).
    Present it with ``dialog.exec()`` (modal) or ``dialog.show()``.
    """

    def __init__(self, controller: SettingsController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self._controller = controller
        self._updating = False  # guards the listener -> entry refresh loop

        # working copies of the locations list + default (committed on Save)
        values = controller.values
        self._locations: list[dict[str, str]] = [
            dict(entry) for entry in values.get(LOCATIONS_KEY, [])
        ]
        self._default_location: str = str(values.get(DEFAULT_LOCATION_KEY, ""))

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
        layout.addWidget(make_group("Connection, storage & photometry", list(EDITABLE_SETTINGS_KEYS)))
        layout.addWidget(self._make_locations_group())

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save
        )
        self._save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self._save_button.setObjectName("saveButton")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._on_save_clicked)
        layout.addWidget(buttons)

        # External settings changes refresh the entries + locations while open.
        controller.add_listener(self._on_settings_changed)
        self.refresh_validation()

    # -- the locations section ---------------------------------------------------

    def _make_locations_group(self) -> QGroupBox:
        """Build the "Locations" group: list + add/edit/remove + default picker."""
        group = QGroupBox("Locations")
        group_layout = QVBoxLayout(group)

        self._locations_list = QListWidget()
        self._locations_list.setObjectName("locationsList")
        self._locations_list.currentRowChanged.connect(lambda _row: self._refresh_location_buttons())
        group_layout.addWidget(self._locations_list)

        button_row = QHBoxLayout()
        self._add_button = QPushButton("Add…")
        self._add_button.setObjectName("addLocationButton")
        self._edit_button = QPushButton("Edit…")
        self._edit_button.setObjectName("editLocationButton")
        self._remove_button = QPushButton("Remove")
        self._remove_button.setObjectName("deleteLocationButton")
        self._add_button.clicked.connect(self._on_add_location)
        self._edit_button.clicked.connect(self._on_edit_location)
        self._remove_button.clicked.connect(self._on_delete_location)
        button_row.addWidget(self._add_button)
        button_row.addWidget(self._edit_button)
        button_row.addWidget(self._remove_button)
        button_row.addStretch(1)
        group_layout.addLayout(button_row)

        default_row = QHBoxLayout()
        default_row.addWidget(QLabel("Default location:"))
        self._default_combo = QComboBox()
        self._default_combo.setObjectName("defaultLocationCombo")
        self._default_combo.currentTextChanged.connect(self._on_default_changed)
        default_row.addWidget(self._default_combo, stretch=1)
        group_layout.addLayout(default_row)

        self._locations_error = QLabel("")
        self._locations_error.setObjectName("locationsError")
        self._locations_error.setWordWrap(True)
        self._locations_error.hide()
        group_layout.addWidget(self._locations_error)

        self._reload_locations_widgets()
        return group

    def _reload_locations_widgets(self) -> None:
        """Rebuild the list rows + default combo from the working copies."""
        self._locations_list.blockSignals(True)
        self._locations_list.clear()
        for entry in self._locations:
            item = QListWidgetItem(_location_row_text(entry, self._default_location))
            item.setData(Qt.ItemDataRole.UserRole, entry["name"])
            self._locations_list.addItem(item)
        self._locations_list.blockSignals(False)

        self._default_combo.blockSignals(True)
        self._default_combo.clear()
        for entry in self._locations:
            self._default_combo.addItem(entry["name"])
        if self._default_location in {entry["name"] for entry in self._locations}:
            self._default_combo.setCurrentText(self._default_location)
        self._default_combo.setEnabled(bool(self._locations))
        self._default_combo.blockSignals(False)
        self._refresh_location_buttons()

    def _refresh_location_buttons(self) -> None:
        has_selection = self._locations_list.currentRow() >= 0
        self._edit_button.setEnabled(has_selection)
        self._remove_button.setEnabled(has_selection)

    def _selected_name(self) -> str | None:
        item = self._locations_list.currentItem()
        if item is None:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole))

    def _on_add_location(self) -> None:
        editor = LocationEditorDialog(
            None, existing_names=[entry["name"] for entry in self._locations], parent=self
        )
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        entry = editor.location_dict()
        self._locations.append(entry)
        if len(self._locations) == 1:
            self._default_location = entry["name"]  # first location becomes the default
        self._reload_locations_widgets()
        self._locations_list.setCurrentRow(len(self._locations) - 1)
        self.refresh_validation()

    def _on_edit_location(self) -> None:
        name = self._selected_name()
        if name is None:
            return
        current = next((e for e in self._locations if e["name"] == name), None)
        if current is None:
            return
        editor = LocationEditorDialog(
            current, existing_names=[entry["name"] for entry in self._locations], parent=self
        )
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        entry = editor.location_dict()
        index = next(i for i, e in enumerate(self._locations) if e["name"] == name)
        self._locations[index] = entry
        if self._default_location == name:
            self._default_location = entry["name"]  # renamed default follows
        self._reload_locations_widgets()
        self._locations_list.setCurrentRow(index)
        self.refresh_validation()

    def _on_delete_location(self) -> None:
        name = self._selected_name()
        if name is None:
            return
        self._locations = [e for e in self._locations if e["name"] != name]
        if self._default_location == name:
            self._default_location = self._locations[0]["name"] if self._locations else ""
        self._reload_locations_widgets()
        self.refresh_validation()

    def _on_default_changed(self, name: str) -> None:
        if name:
            self._default_location = name
            self._reload_locations_widgets()  # refresh the "(default)" markers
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

    def locations_list_widget(self) -> QListWidget:
        """The locations list widget."""
        return self._locations_list

    def locations_error_label(self) -> QLabel:
        """The locations section's validation label."""
        return self._locations_error

    def default_location_combo(self) -> QComboBox:
        """The default-location picker."""
        return self._default_combo

    def locations(self) -> list[dict[str, str]]:
        """A copy of the working locations list."""
        return [dict(entry) for entry in self._locations]

    def default_location(self) -> str:
        """The working default location name."""
        return self._default_location

    def location_names(self) -> list[str]:
        """The working location names, in list order."""
        return [entry["name"] for entry in self._locations]

    def add_location(self, entry: Mapping[str, Any]) -> None:
        """Add a location to the working list (validated, like the editor)."""
        normalized = validate_location(entry)
        self._locations.append(normalized)
        if len(self._locations) == 1:
            self._default_location = normalized["name"]
        self._reload_locations_widgets()
        self.refresh_validation()

    def edit_location(self, name: str, entry: Mapping[str, Any]) -> None:
        """Replace the location named ``name`` in the working list."""
        normalized = validate_location(entry)
        index = next(i for i, e in enumerate(self._locations) if e["name"] == name)
        self._locations[index] = normalized
        if self._default_location == name:
            self._default_location = normalized["name"]
        self._reload_locations_widgets()
        self.refresh_validation()

    def delete_location(self, name: str) -> None:
        """Remove the location named ``name`` from the working list."""
        self._locations = [e for e in self._locations if e["name"] != name]
        if self._default_location == name:
            self._default_location = self._locations[0]["name"] if self._locations else ""
        self._reload_locations_widgets()
        self.refresh_validation()

    def set_default_location(self, name: str) -> None:
        """Set the working default location to ``name`` (a listed location)."""
        if any(entry["name"] == name for entry in self._locations):
            self._default_location = name
            self._reload_locations_widgets()
            self.refresh_validation()

    def values(self) -> dict[str, str]:
        """The current entry texts as a settings dict (the plain rows)."""
        return {key: self._rows[key].text() for key in EDITABLE_SETTINGS_KEYS}

    def all_values(self) -> dict[str, Any]:
        """The full candidate settings dict: plain rows + the working
        ``locations`` list + ``default_location``."""
        return {
            **self.values(),
            LOCATIONS_KEY: [dict(entry) for entry in self._locations],
            DEFAULT_LOCATION_KEY: self._default_location,
        }

    def set_field(self, key: str, value: str) -> None:
        """Set one entry's text (triggers live re-validation via textChanged)."""
        self._rows[key].setText(value)

    def save_sensitive(self) -> bool:
        """Whether Save is currently enabled (no hard validation errors)."""
        return self._save_button.isEnabled()

    def refresh_validation(self) -> None:
        """Re-run live validation: update the error labels + Save enabled state."""
        values = self.all_values()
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
        # locations-section errors (locations / default_location)
        location_errors = [
            f"{key}: {message}"
            for key, message in errors.items()
            if key in (LOCATIONS_KEY, DEFAULT_LOCATION_KEY)
        ]
        if location_errors:
            self._locations_error.setText("\n".join(location_errors))
            self._locations_error.setStyleSheet(_ERROR_STYLE)
            self._locations_error.show()
        else:
            self._locations_error.setText("")
            self._locations_error.hide()
        self._save_button.setEnabled(not errors)

    def save(self) -> bool:
        """Attempt to save; returns True when the values were persisted.

        Blocked (returns False, nothing persisted) while any hard validation
        error exists — the Save button is also disabled then (documented
        choice). On success the controller persists + notifies and the dialog
        closes.
        """
        values = self.all_values()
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

    def _on_settings_changed(self, values: dict[str, Any]) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            for key in EDITABLE_SETTINGS_KEYS:
                text = str(values.get(key, ""))
                if self._rows[key].text() != text:
                    self._rows[key].setText(text)  # fires textChanged -> refresh
            locations = values.get(LOCATIONS_KEY, [])
            if isinstance(locations, list) and [
                dict(e) for e in locations if isinstance(e, Mapping)
            ] != self._locations:
                self._locations = [dict(e) for e in locations if isinstance(e, Mapping)]
                default = str(values.get(DEFAULT_LOCATION_KEY, ""))
                if default in {e["name"] for e in self._locations} or not self._locations:
                    self._default_location = default
                self._reload_locations_widgets()
            self.refresh_validation()
        finally:
            self._updating = False
