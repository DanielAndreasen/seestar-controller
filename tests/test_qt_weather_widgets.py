"""Widget-layer tests for the weather readout + logging on the Qt STATUS
page (weather-logging ticket 01; ui-layout ticket 02 moved the Weather
group off the Observe tab onto the Status page) — these SKIP when PySide6
is not installed
(headless CI without the `gui` extra) via ``pytest.importorskip("PySide6")``.
When PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py).

What is asserted when they run: the "Weather" group renders on the Status
page's weather panel (all rows "—" and both buttons gated while no session
is open); opening a
session (``ObserveViewState.session`` set) starts the poll timer and fetches
the FIRST sample immediately — the fetch runs on a WORKER thread through the
injected fake fetcher (NO network), the outcome is marshalled onto the main
thread via the zero-timer ``invoke_on_main`` (``QTimer.singleShot(0,
QApplication.instance(), cb)``), the readout rows show the values, and a
``weather_log`` row with ``source='open-meteo'`` lands in the project db at
the DEFAULT location's coordinates (``locations`` + ``default_location``, and
the legacy ``site_*`` fallback); a poll-timer tick respects the 5-minute
cadence (no refetch while the last row is younger than the interval) while
the timer itself re-fires when the cadence is due; "Log now" forces a poll;
"Manual entry…" logs hand-entered values with ``source='manual'`` (the
offline fallback — a failing fetcher shows the error in the status line and
logs nothing, and the manual entry still works); closing the session stops
the timer and gates the buttons; and the worker-thread / destroyed-widget /
listener-teardown / timer-stop regressions hold (the weather timer stops on
destroy, the controller listener is removed, and a callback that outlives
the widget is swallowed by the ``try/except RuntimeError`` guard).
"""

import json
import threading
from datetime import UTC, datetime

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog
from test_qt_enhance_widgets import pump
from test_qt_observe_widgets import StubObserveController, wait_until

from seestar_controller.observing import PlanQueueController
from seestar_controller.qt.scope_panels import (
    WEATHER_POLL_INTERVAL_MS,
    _ManualWeatherDialog,
)
from seestar_controller.qt.status_view import StatusView
from seestar_controller.qt.viewer import invoke_on_main
from seestar_controller.store import (
    create_project,
    start_session,
    weather_for_session,
)

T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)

#: A realistic Open-Meteo payload for the fake fetcher (time = T0).
SAMPLE_PAYLOAD = {
    "current": {
        "time": "2026-11-20T22:00",
        "interval": 900,
        "temperature_2m": 3.5,
        "relative_humidity_2m": 81,
        "apparent_temperature": 0.9,
        "precipitation": 0.0,
        "weather_code": 3,
        "cloud_cover": 100,
        "pressure_msl": 1002.4,
        "wind_speed_10m": 12.1,
        "wind_direction_10m": 240,
        "wind_gusts_10m": 25.3,
        "is_day": 0,
    }
}

#: Settings with a multi-location list (the default location wins).
SETTINGS_LOCATIONS = {
    "locations": [
        {"name": "Home", "latitude": "52.0", "longitude": "13.4", "elevation_m": "50", "timezone": "UTC"},
        {"name": "Dark site", "latitude": "48.1", "longitude": "11.6", "elevation_m": "550", "timezone": "UTC"},
    ],
    "default_location": "Dark site",
}

#: Legacy schema-v1 flat site keys (the migration fallback).
SETTINGS_LEGACY = {
    "site_latitude": "52.0",
    "site_longitude": "13.4",
    "site_elevation_m": "50",
    "site_timezone": "UTC",
}


def fake_fetcher(payload, calls: list, threads: list | None = None):
    """A fetcher standing in for the network: records (url, timeout, thread)
    and returns the payload JSON-encoded."""

    def fetch(url: str, timeout_s: float) -> bytes:
        calls.append((url, timeout_s))
        if threads is not None:
            threads.append(threading.get_ident())
        return json.dumps(payload).encode("utf-8")

    return fetch


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def queue_controller():
    return PlanQueueController(resolver=lambda name: None)


@pytest.fixture()
def weather_project(tmp_path):
    """A real store project with one open session (the weather rows land in
    its db)."""
    project = create_project("M 42", root=tmp_path / "projects")
    session_id = start_session(project, clock=lambda: T0)
    yield project, session_id
    project.close()


@pytest.fixture()
def fetch_calls():
    return []


@pytest.fixture()
def weather_view(qapp, queue_controller, weather_project, fetch_calls):
    """A StatusView wired like the app wires it: real project, a settings
    callable (multi-location list), the fake fetcher, the zero-timer
    ``invoke_on_main``, and a small poll-timer interval for the tick tests.
    The tests below exercise the page's WEATHER PANEL (the widget the
    Observe tab used to carry — ui-layout ticket 02 moved it to Status)."""
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)
    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=lambda: SETTINGS_LOCATIONS,
        weather_fetcher=fake_fetcher(SAMPLE_PAYLOAD, fetch_calls),
        weather_poll_interval_ms=50,
        # a huge cadence: after the first sample the 50 ms timer ticks are
        # all cadence-skipped (the default 300 s would also work, but the
        # payload's observation time is fixed, so pin the cadence instead)
        weather_interval_s=1e9,
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    yield view, stub, project, session_id, page
    page.deleteLater()
    pump(qapp)


def _stub_connection(stub):
    """A minimal ConnectionController-like for the StatusView's connection
    panel (the stub's connection namespace carries status/device)."""
    from types import SimpleNamespace

    return SimpleNamespace(
        add_listener=lambda listener: None,
        remove_listener=lambda listener: None,
        snapshot=SimpleNamespace(
            status=stub.connection.status,
            scope_ip="192.168.1.50",
            scope_state=None,
            error=None,
        ),
        status=stub.connection.status,
        connect=lambda: None,
        disconnect=lambda: None,
    )


# --- rendering + session-open driving ---------------------------------------------------------


def test_weather_group_renders_placeholders_and_gated_buttons(qapp, weather_view):
    view, _stub, project, session_id, _page = weather_view
    pump(qapp)
    assert view.weather_group().title() == "Weather"
    assert set(view.weather_rows()) == {
        "temperature",
        "feels_like",
        "humidity",
        "wind",
        "gusts",
        "pressure",
        "cloud_cover",
        "precipitation",
        "conditions",
    }
    assert all(text == "—" for text in view.weather_rows().values())
    # no session open yet: timer stopped, buttons gated
    assert not view.weather_timer().isActive()
    assert not view.log_weather_button().isEnabled()
    assert not view.manual_weather_button().isEnabled()
    assert view.weather_record() is None
    assert weather_for_session(project, session_id) == ()  # nothing logged yet


def test_session_open_starts_timer_fetches_first_sample_and_logs(qapp, weather_view, fetch_calls):
    """Opening a session starts the 5-min poll timer and takes the FIRST
    sample immediately: the fetch runs on a worker thread through the fake
    fetcher, lands on the main thread, updates the readout and writes an
    'open-meteo' row into weather_log at the DEFAULT location's coordinates."""
    view, stub, project, session_id, _page = weather_view
    pump(qapp)
    assert WEATHER_POLL_INTERVAL_MS == 5 * 60 * 1000
    stub.set_snapshot(session=session_id)
    pump(qapp)
    assert view.weather_timer().isActive()
    assert view.log_weather_button().isEnabled()
    assert view.manual_weather_button().isEnabled()
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    rows = view.weather_rows()
    assert rows["humidity"] == "81 %"
    assert rows["wind"] == "12.1 km/h from 240°"
    assert rows["gusts"] == "25.3 km/h"
    assert rows["pressure"] == "1002.4 hPa"
    assert rows["cloud_cover"] == "100 %"
    assert rows["precipitation"] == "0 mm"
    assert rows["conditions"] == "Overcast"
    assert view.weather() is not None and view.weather().temperature_2m == 3.5
    # the row landed in the project db, source 'open-meteo', at the DEFAULT
    # location (Dark site 48.1/11.6 — not Home)
    (record,) = weather_for_session(project, session_id)
    assert record.source == "open-meteo"
    assert record.utc == "2026-11-20T22:00:00+00:00"
    assert record.fields["wind_speed_10m"] == 12.1
    assert view.weather_record() == record
    assert "logged 2026-11-20T22:00:00+00:00" in view.weather_status_label().text()
    # the fetcher was called ONCE, with the default location's coordinates
    assert len(fetch_calls) == 1
    assert "latitude=48.100000" in fetch_calls[0][0]
    assert "longitude=11.600000" in fetch_calls[0][0]
    assert "elevation=550.000" in fetch_calls[0][0]


def test_legacy_site_keys_are_the_fallback(qapp, queue_controller, weather_project, fetch_calls):
    """No ``locations`` list -> the legacy flat ``site_*`` keys supply the
    coordinates (multi-location ticket 01 migration path)."""
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)
    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=lambda: SETTINGS_LEGACY,
        weather_fetcher=fake_fetcher(SAMPLE_PAYLOAD, fetch_calls),
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    try:
        stub.set_snapshot(session=session_id)
        assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
        assert "latitude=52.000000" in fetch_calls[0][0]
    finally:
        page.deleteLater()
        pump(qapp)


def test_no_location_in_settings_shows_a_status_and_fetches_nothing(
    qapp, queue_controller, weather_project, fetch_calls
):
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)
    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=dict,  # no locations, no legacy site_* keys
        weather_fetcher=fake_fetcher(SAMPLE_PAYLOAD, fetch_calls),
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    try:
        stub.set_snapshot(session=session_id)
        pump(qapp)
        assert view.weather_status_label().text() == "set a location in Settings to log weather"
        assert fetch_calls == []
        assert weather_for_session(project, session_id) == ()
    finally:
        page.deleteLater()
        pump(qapp)


# --- cadence, timer ticks, log-now -------------------------------------------------------------


def test_poll_tick_respects_the_cadence(qapp, weather_view, fetch_calls):
    """A timer tick while the session's latest row is younger than the
    interval fetches NOTHING (the 5-minute cadence)."""
    view, stub, project, session_id, _page = weather_view
    stub.set_snapshot(session=session_id)
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    assert len(fetch_calls) == 1
    view._on_weather_poll_tick()  # 50 ms timer tick — but the row is fresh
    pump(qapp)
    import time

    time.sleep(0.05)
    pump(qapp)
    assert len(fetch_calls) == 1  # cadence-skipped, nothing logged
    assert len(weather_for_session(project, session_id)) == 1


def test_timer_tick_fetches_when_the_cadence_is_due(
    qapp, queue_controller, weather_project, fetch_calls
):
    """With the cadence interval at 0 the poll timer itself drives the next
    sample (worker thread -> marshalled main thread)."""
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)
    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=lambda: SETTINGS_LOCATIONS,
        weather_fetcher=fake_fetcher(SAMPLE_PAYLOAD, fetch_calls),
        weather_poll_interval_ms=40,
        weather_interval_s=0.0,  # every tick is due
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    try:
        stub.set_snapshot(session=session_id)
        assert wait_until(qapp, lambda: len(fetch_calls) >= 3, timeout=10.0)
        assert wait_until(
            qapp, lambda: len(weather_for_session(project, session_id)) >= 3
        )
        assert view.weather_timer().isActive()  # the panel under test is wired
    finally:
        page.deleteLater()
        pump(qapp)


def test_log_now_button_forces_a_poll_bypassing_the_cadence(qapp, weather_view, fetch_calls):
    view, stub, project, session_id, _page = weather_view
    stub.set_snapshot(session=session_id)
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    assert len(fetch_calls) == 1
    view.log_weather_button().click()  # force: cadence is 300 s, this is not due
    assert wait_until(qapp, lambda: len(fetch_calls) == 2)
    assert wait_until(qapp, lambda: len(weather_for_session(project, session_id)) == 2)


# --- manual entry (the offline fallback) ---------------------------------------------------------


def test_manual_entry_dialog_logs_a_manual_row(qapp, weather_view, monkeypatch):
    view, stub, project, session_id, _page = weather_view
    stub.set_snapshot(session=session_id)
    pump(qapp)
    assert view.manual_weather_button().isEnabled()

    def fake_exec(self):
        self._edits["temperature_2m"].setText("-1.5")
        self._edits["relative_humidity_2m"].setText("90")
        self._edits["wind_speed_10m"].setText("8")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_ManualWeatherDialog, "exec", fake_exec)
    view.manual_weather_button().click()
    pump(qapp)
    rows = weather_for_session(project, session_id)
    assert [r.source for r in rows] == ["open-meteo", "manual"]
    assert rows[-1].fields == {
        "temperature_2m": -1.5,
        "relative_humidity_2m": 90.0,
        "wind_speed_10m": 8.0,
    }
    assert view.weather_rows()["temperature"] == "-1.5 °C"
    assert view.weather_rows()["humidity"] == "90 %"
    assert view.weather_rows()["wind"] == "8 km/h"
    assert view.weather() is None  # manual entry: no API weather object
    assert view.weather_record() == rows[-1]
    assert "(manual)" in view.weather_status_label().text()


def test_manual_entry_dialog_rejects_non_numeric_input(qapp):
    dialog = _ManualWeatherDialog()
    try:
        dialog._edits["temperature_2m"].setText("cold")
        with pytest.raises(ValueError, match="not a number"):
            dialog.values()
        # empty fields are omitted; weather_code parses as an int
        dialog._edits["temperature_2m"].setText("")
        dialog._edits["weather_code"].setText("95")
        assert dialog.values() == {"weather_code": 95}
    finally:
        dialog.deleteLater()


def test_offline_fetch_shows_the_error_and_manual_entry_still_works(
    qapp, queue_controller, weather_project, monkeypatch
):
    """The offline path: a failing fetcher surfaces the error in the weather
    status line and logs NOTHING — the manual-entry fallback covers it."""
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)

    def offline(url, timeout_s):
        raise OSError("no route to host")

    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=lambda: SETTINGS_LOCATIONS,
        weather_fetcher=offline,
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    try:
        stub.set_snapshot(session=session_id)
        assert wait_until(
            qapp, lambda: "weather poll failed" in view.weather_status_label().text()
        )
        assert weather_for_session(project, session_id) == ()
        assert view.weather_rows()["temperature"] == "—"  # last known values kept

        def fake_exec(self):
            self._edits["temperature_2m"].setText("2.0")
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(_ManualWeatherDialog, "exec", fake_exec)
        view.manual_weather_button().click()
        pump(qapp)
        (record,) = weather_for_session(project, session_id)
        assert record.source == "manual"
        assert record.fields == {"temperature_2m": 2.0}
        assert view.weather_rows()["temperature"] == "2.0 °C"
    finally:
        page.deleteLater()
        pump(qapp)


# --- session close + teardown regressions --------------------------------------------------------


def test_session_close_stops_the_timer_and_gates_the_buttons(qapp, weather_view):
    view, stub, _project, session_id, _page = weather_view
    stub.set_snapshot(session=session_id)
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    assert view.weather_timer().isActive()
    stub.set_snapshot(session=None)  # the session closed
    pump(qapp)
    assert not view.weather_timer().isActive()
    assert not view.log_weather_button().isEnabled()
    assert not view.manual_weather_button().isEnabled()


def test_worker_thread_fetch_is_marshalled_to_the_main_thread(qapp, weather_view):
    """The fetch ran on a worker thread; the read landed on the main thread
    through the zero-timer invoke_on_main."""
    view, stub, _project, session_id, _page = weather_view
    landed: list[int] = []
    fetch_threads: list[int] = []
    original_read = view._on_weather_read

    def spy_read(*args):
        landed.append(threading.get_ident())
        original_read(*args)

    view._on_weather_read = spy_read  # looked up at call time in the worker lambda
    fetcher = fake_fetcher(SAMPLE_PAYLOAD, [], threads=fetch_threads)
    view._weather_fetcher = fetcher
    stub.set_snapshot(session=session_id)
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    assert fetch_threads and fetch_threads[0] != threading.main_thread().ident
    assert landed == [threading.main_thread().ident]


def test_destroyed_widget_stops_timer_removes_listener_and_guards_callbacks(
    qapp, queue_controller, weather_project
):
    """Regression: destroying the view stops the weather timer, removes the
    controller listener, and a marshalled callback that outlives the widget
    (RuntimeError on the deleted C++ object) is swallowed by the
    try/except RuntimeError guard in _marshal."""
    project, session_id = weather_project
    stub = StubObserveController(queue_controller, project=project)
    page = StatusView(
        _stub_connection(stub),
        stub,  # ty: ignore[invalid-argument-type]
        project=project,
        settings=lambda: SETTINGS_LOCATIONS,
        weather_fetcher=fake_fetcher(SAMPLE_PAYLOAD, []),
        invoke_on_main=invoke_on_main,
    )
    view = page.weather_panel  # the weather panel under test
    stub.set_snapshot(session=session_id)
    assert wait_until(qapp, lambda: view.weather_rows()["temperature"] == "3.5 °C")
    assert view.weather_timer().isActive()
    assert view._on_state in stub.listeners

    # the destroyed-signal handler: stops the weather timer + removes the
    # controller listener (called directly here so the C++ objects are still
    # alive to assert on; the real destroy below re-runs it harmlessly)
    view._on_destroyed()
    assert not view.weather_timer().isActive()  # timer stopped on destroy
    assert view._on_state not in stub.listeners  # listener torn down

    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)

    def boom() -> None:
        raise RuntimeError("wrapped C++ object already deleted")

    view._marshal(boom)  # main-thread path: runs directly, guard catches
    captured: list = []
    view._invoke_on_main = captured.append
    worker = threading.Thread(target=lambda: view._marshal(boom))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert len(captured) == 1  # queued through the injected invoke_on_main
    captured[0]()  # the guard swallows the RuntimeError — must not raise
    # the real render path on the destroyed widget is guarded as well
    view._marshal(lambda: view.weather_status_label().setText("boom"))
    pump(qapp)
