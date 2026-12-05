"""Planning mode (ticket 01) — link facade support for park + power off.

Against the mock Scope (conftest ``transport`` / ``mock_scope`` fixtures):

- :meth:`~seestar_controller.link.device.Device.park_and_wait_home` /
  :meth:`~seestar_controller.link.device.Device.wait_scope_home` — the
  ``scope_park`` reply is acceptance only; the terminal ``ScopeHome`` event
  is what reports arrival (the mock pushes "working" immediately and
  "complete"/"fail" after ``park_duration``);
- :meth:`~seestar_controller.link.device.Device.pi_shutdown` — acceptance
  reply ``result: 0, code: 0``, then the connection closes (the mock sets
  ``powered_off`` and drops the connections); a second call is answered
  code 268 (asserted at the mock dispatch level, where it is deterministic).
"""

import time

import pytest

from seestar_controller.link.device import (
    PARK_METHOD,
    SCOPE_HOME_COMPLETE_STATE,
    SCOPE_HOME_EVENT,
    SHUTDOWN_METHOD,
    Device,
    ScopeHomeTimeoutError,
)
from seestar_controller.link.mock_scope import (
    PI_SHUTDOWN_METHOD,
    SHUTDOWN_BUSY_CODE,
    MockScope,
)


@pytest.fixture()
def device(transport, mock_scope):
    """A Device facade on the connected transport fixture, fast mock."""
    mock_scope.slew_duration = 0.05
    mock_scope.park_duration = 0.05
    d = Device.connect("127.0.0.1", transport=transport, goto_timeout=2.0)
    d.home_timeout = 2.0
    yield d
    d.disconnect()


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def collect_events(device, name: str) -> list:
    events: list = []
    device.add_event_handler(name, lambda event: events.append(dict(event.payload)))
    return events


def test_park_and_wait_home_returns_terminal_scope_home_event(device, mock_scope):
    events = collect_events(device, SCOPE_HOME_EVENT)
    payload, state = device.park_and_wait_home(timeout=2.0)
    assert payload.get("state") == SCOPE_HOME_COMPLETE_STATE
    assert state.parked
    assert mock_scope.scope_state()["mode"] == "parked"
    # the event sequence: "working" while folding, then the terminal state
    assert [e.get("state") for e in events] == ["working", "complete"]


def test_wait_scope_home_after_plain_park(device, mock_scope):
    device.park()
    payload = device.wait_scope_home(timeout=2.0)
    assert payload.get("state") == SCOPE_HOME_COMPLETE_STATE


def test_park_fail_reports_fail_terminal_event(device, mock_scope):
    mock_scope.park_fail = True
    payload, _state = device.park_and_wait_home(timeout=2.0)
    assert payload.get("state") == "fail"


def test_wait_scope_home_times_out_when_nothing_parks(device):
    # no park was sent: no ScopeHome events and the scope is not parked
    with pytest.raises(ScopeHomeTimeoutError):
        device.wait_scope_home(timeout=0.2)


def test_pi_shutdown_accepted_then_connection_closes(device, mock_scope):
    result = device.pi_shutdown()
    assert result == 0  # acceptance reply (result 0, code 0)
    assert mock_scope.shutdown_requested
    assert wait_until(lambda: mock_scope.powered_off, timeout=3.0)


def test_mock_answers_second_pi_shutdown_with_268(mock_scope):
    handled, result, code = mock_scope.handle_scope_command(PI_SHUTDOWN_METHOD, {})
    assert handled and code == 0 and result == 0
    handled, _result, code = mock_scope.handle_scope_command(PI_SHUTDOWN_METHOD, {})
    assert handled and code == SHUTDOWN_BUSY_CODE == 268


def test_scope_park_wire_method_is_served_in_every_dialect(mock_scope):
    # scope_park / pi_shutdown are control-table methods: served in every
    # firmware dialect (not gated by the dialect frozensets)
    handled, _result, code = mock_scope.handle_scope_command(PARK_METHOD, {})
    assert handled and code == 0
    assert mock_scope.scope_state()["mode"] == "parked"
    assert SHUTDOWN_METHOD == PI_SHUTDOWN_METHOD == "pi_shutdown"


def test_mock_scope_direct_shutdown_knobs(keypair):
    """A fresh mock: ``request_shutdown`` sets the flags and powers off."""
    _private, public = keypair
    scope = MockScope("127.0.0.1", 0, 0, 0, public_pem=public)
    scope.park_duration = 0.01
    scope.start()
    try:
        assert not scope.shutdown_requested and not scope.powered_off
        scope.park()
        assert scope.scope_state()["mode"] == "parked"
        scope.request_shutdown()
        assert scope.shutdown_requested
        assert wait_until(lambda: scope.powered_off, timeout=3.0)
    finally:
        scope.stop()
