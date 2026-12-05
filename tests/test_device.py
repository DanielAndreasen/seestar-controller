"""Device facade against the mock Scope: connect -> state -> goto -> park."""

import threading
import time

import pytest

from seestar_controller.link.device import (
    GOTO_EVENT,
    PARK_EVENT,
    Device,
    DeviceState,
    GotoTimeoutError,
    HeaterState,
    StackingProgress,
    connect,
)
from seestar_controller.link.transport import RpcError


@pytest.fixture()
def device(transport, mock_scope):
    """A Device facade on the connected transport fixture, fast mock slew."""
    mock_scope.slew_duration = 0.05
    d = Device.connect("127.0.0.1", transport=transport, goto_timeout=2.0)
    yield d
    d.disconnect()


def test_connect_returns_facade_with_live_state(device):
    assert device.connected
    assert device.transport.verified
    state = device.state()
    assert isinstance(state, DeviceState)
    assert state.mode == "idle"
    assert state.target is None
    assert state.ra is None and state.dec is None
    assert state.stacking == StackingProgress(state="idle", lapse_ms=0, frames=0)
    assert not state.slewing and not state.parked
    # connect() primed the live state
    assert device.last_state == state


def test_connect_creates_own_transport(mock_scope, keypair):
    """connect(ip) builds and connects its own LinkTransport (signed handshake)."""
    private_pem, _public_pem = keypair
    d = connect(
        "127.0.0.1",
        mock_scope.command_port,
        pem=private_pem,
        heartbeat_interval=0.1,
        request_timeout=2.0,
    )
    try:
        assert d.connected
        assert d.transport.verified
        assert d.state().mode == "idle"
        assert mock_scope.client_count == 1
    finally:
        d.disconnect()
    assert not d.connected


def test_connect_rejects_transport_plus_kwargs(transport):
    with pytest.raises(ValueError):
        Device.connect("127.0.0.1", transport=transport, pem=b"nope")


def test_state_reflects_mode_target_and_stacking_progress(device, mock_scope):
    mock_scope.set_stacking_progress("working", lapse_ms=42000, frames=4)
    device.goto(3.25, -15.5)
    state = device.state()
    assert state.mode == "idle"
    assert state.target == (3.25, -15.5)
    assert state.ra == 3.25
    assert state.dec == -15.5
    assert state.stacking.state == "working"
    assert state.stacking.lapse_ms == 42000
    assert state.stacking.frames == 4
    # the slew really went over the wire with these params
    assert mock_scope.last_goto == {"ra": 3.25, "dec": -15.5}


def test_goto_reports_arrival_via_event(device, mock_scope):
    events: list = []
    arrived = threading.Event()

    def on_goto(event):
        events.append(event)
        if event.payload.get("state") == "complete":
            arrived.set()

    device.add_event_handler(GOTO_EVENT, on_goto)
    result = device.goto(10.0, 20.0)
    assert arrived.wait(timeout=3), "no ScopeGoto complete event"
    states = [e.payload.get("state") for e in events]
    assert "slewing" in states and "complete" in states
    complete = next(e for e in events if e.payload.get("state") == "complete")
    assert complete.payload["ra"] == 10.0
    assert complete.payload["dec"] == 20.0
    # goto returns the state after arrival
    assert result.mode == "idle"
    assert result.target == (10.0, 20.0)
    assert device.state().target == (10.0, 20.0)


def test_goto_arrival_also_visible_by_state_polling(device, mock_scope):
    """While the slew runs, state() polling shows mode "slewing"."""
    mock_scope.slew_duration = 0.4
    holder: dict = {}
    slew_thread = threading.Thread(
        target=lambda: holder.setdefault("result", device.goto(1.0, 2.0))
    )
    slew_thread.start()
    try:
        saw_slewing = False
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if device.state().slewing:
                saw_slewing = True
                break
            time.sleep(0.01)
        assert saw_slewing, "state polling never saw mode=slewing"
    finally:
        slew_thread.join(timeout=5)
    assert not slew_thread.is_alive()
    assert holder["result"].mode == "idle"
    assert holder["result"].target == (1.0, 2.0)


def test_goto_invalid_coordinates_rejected_client_side(device, mock_scope):
    for ra, dec in [(-0.1, 0.0), (24.0, 0.0), (0.0, -90.1), (0.0, 90.1)]:
        with pytest.raises(ValueError):
            device.goto(ra, dec)
    # nothing was sent to the scope
    assert mock_scope.last_goto is None


def test_goto_timeout_raises_and_link_stays_up(device, mock_scope):
    mock_scope.slew_duration = 1.0
    with pytest.raises(GotoTimeoutError) as excinfo:
        device.goto(7.0, 8.0, timeout=0.2)
    assert isinstance(excinfo.value, TimeoutError)
    assert device.connected  # a goto timeout is not a connection loss
    # the slew still completes afterwards and state polling sees the arrival
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = device.state()
        if not state.slewing:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("slew never completed")
    assert state.target == (7.0, 8.0)


def test_park_sets_mode_parked(device, mock_scope):
    park_events: list = []
    parked = threading.Event()

    def on_park(event):
        park_events.append(event)
        parked.set()

    device.add_event_handler(PARK_EVENT, on_park)
    result = device.park()
    assert result.mode == "parked"
    assert result.parked
    assert parked.wait(timeout=3), "no ScopePark event pushed"
    assert park_events[0].payload["state"] == "parked"
    # live state and the mock's own state agree
    assert device.state().mode == "parked"
    assert mock_scope.scope_state()["mode"] == "parked"


def test_facade_surfaces_pushed_events_through_callbacks(device, mock_scope):
    received: list = []
    done = threading.Event()

    device.add_event_handler("Stack", lambda e: (received.append(e), done.set()))
    mock_scope.push_event({"Event": "Stack", "state": "working", "lapse_ms": 10})
    assert done.wait(timeout=3)
    assert received[0].name == "Stack"
    assert received[0].payload["lapse_ms"] == 10


def test_wildcard_handler_sees_goto_events(device):
    names: list[str] = []
    device.add_event_handler("*", lambda e: names.append(e.name))
    device.goto(2.0, 3.0)
    assert "ScopeGoto" in names


def test_remove_event_handler_stops_delivery(device, mock_scope):
    received: list = []
    handler = lambda e: received.append(e)
    device.add_event_handler("Stack", handler)
    device.remove_event_handler("Stack", handler)
    mock_scope.push_event({"Event": "Stack"})
    time.sleep(0.3)
    assert received == []


def test_on_event_alias_registers_handler(device, mock_scope):
    received: list = []
    done = threading.Event()

    @device.on_event("Test")
    def handler(event):
        received.append(event)
        done.set()

    mock_scope.push_event({"Event": "Test", "value": 42})
    assert done.wait(timeout=3)
    assert received[0].payload["value"] == 42


def test_context_manager_disconnects(mock_scope, keypair):
    private_pem, _public_pem = keypair
    with connect(
        "127.0.0.1",
        mock_scope.command_port,
        pem=private_pem,
        heartbeat_interval=0.1,
        request_timeout=2.0,
    ) as d:
        assert d.connected
        assert d.state().mode == "idle"
    assert not d.connected


def test_mock_rejects_out_of_range_goto_at_protocol_level(transport):
    """The mock itself also validates ra/dec (non-zero reply code -> RpcError)."""
    with pytest.raises(RpcError):
        transport.request("scope_goto_target", {"ra": 99.0, "dec": 0.0})
    with pytest.raises(RpcError):
        transport.request("scope_goto_target", {"ra": "abc", "dec": 0.0})


# --- dew heater (dew-heater-control ticket 01) ---------------------------------


def test_dew_heater_round_trip_on_off(device, mock_scope):
    """set_dew_heater issues pi_output_set2 + the set_setting mirror and reads
    the state back via pi_output_get2; the read-back lands on DeviceState."""
    # initial read-back: off, with the full output shape
    heater = device.heater_state()
    assert heater == HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)
    assert heater.on is False
    assert mock_scope.last_wire_params["pi_output_get2"] == "heater"
    assert device.last_state is not None and device.last_state.heater == heater

    heater = device.set_dew_heater(True)
    assert heater.state is True and heater.on is True
    # the wire commands: pi_output_set2 heater.state, set_setting mirror,
    # pi_output_get2 "heater" read-back
    assert mock_scope.last_wire_params["pi_output_set2"] == {"heater": {"state": True}}
    assert mock_scope.last_wire_params["set_setting"] == {"heater_enable": True}
    assert mock_scope.last_wire_params["pi_output_get2"] == "heater"
    # the read-back is remembered on the state snapshot (and survives polls)
    assert device.last_state.heater == heater
    assert device.state().heater == heater

    heater = device.set_dew_heater(False)
    assert heater.state is False
    assert mock_scope.last_wire_params["pi_output_set2"] == {"heater": {"state": False}}
    assert mock_scope.last_wire_params["set_setting"] == {"heater_enable": False}
    assert device.state().heater == heater


def test_dew_heater_set_rejected_raises_rpc_error(device, mock_scope):
    """A non-zero reply to pi_output_set2 propagates as RpcError and the
    heater stays off on the scope."""
    mock_scope.rpc_fail_codes["pi_output_set2"] = 204
    with pytest.raises(RpcError) as excinfo:
        device.set_dew_heater(True)
    assert excinfo.value.reply.code == 204
    assert device.heater_state().state is False


def test_dew_heater_set_setting_mirror_failure_is_non_fatal(device, mock_scope):
    """The set_setting mirror is best-effort: pi_output_set2 already applied,
    so a failing mirror is logged, not raised."""
    mock_scope.rpc_fail_codes["set_setting"] = 500
    heater = device.set_dew_heater(True)
    assert heater.state is True
    assert mock_scope.last_wire_params["pi_output_set2"] == {"heater": {"state": True}}


def test_heater_state_falls_back_to_get_setting(device, mock_scope):
    """When pi_output_get2 is unusable, the on/off bit comes from
    get_setting.heater_enable (value/is_pwm/freq unknown -> None)."""
    mock_scope.rpc_fail_codes["pi_output_get2"] = 103
    heater = device.heater_state()
    assert heater == HeaterState(state=False)
    # and the fallback sees the heater after a set
    assert device.set_dew_heater(True).state is True
    assert device.heater_state() == HeaterState(state=True)


def test_heater_state_both_reads_fail_raises_original_error(device, mock_scope):
    """pi_output_get2 AND get_setting both failing re-raises the pi_output_get2
    RpcError."""
    mock_scope.rpc_fail_codes["pi_output_get2"] = 103
    mock_scope.rpc_fail_codes["get_setting"] = 500
    with pytest.raises(RpcError) as excinfo:
        device.heater_state()
    assert excinfo.value.reply.code == 103


def test_dew_heater_works_on_the_975_dialect(keypair):
    """The output/settings RPCs are unchanged on fw 9.75 — served there too."""
    from seestar_controller.link.mock_scope import MockScope

    private_pem, public_pem = keypair
    scope = MockScope("127.0.0.1", 0, 0, 0, public_pem=public_pem, firmware="9.75")
    scope.start()
    try:
        d = Device.connect(
            "127.0.0.1",
            scope.command_port,
            pem=private_pem,
            heartbeat_interval=0.1,
            request_timeout=2.0,
        )
        try:
            assert d.set_dew_heater(True).state is True
            assert scope.last_wire_params["pi_output_set2"] == {"heater": {"state": True}}
            assert d.heater_state().state is True
        finally:
            d.disconnect()
    finally:
        scope.stop()
