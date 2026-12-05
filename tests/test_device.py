"""Device facade against the mock Scope: connect -> state -> goto -> park."""

import threading
import time

import pytest

from seestar_controller.link.device import (
    GOTO_EVENT,
    PARK_EVENT,
    PI_STATUS_EVENT,
    WHEEL_MOVE_EVENT,
    Device,
    DeviceState,
    GotoTimeoutError,
    HeaterState,
    LpFilterState,
    NotIdleError,
    ScopeTelemetry,
    StackingProgress,
    WheelMoveError,
    WheelMoveTimeoutError,
    connect,
    plain_wheel_rpc_message,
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


# --- LP (dual-band) filter (lp-filter-toggle ticket 01) -----------------------


@pytest.fixture()
def lp_device(transport, mock_scope):
    """A Device facade with a fast mock wheel move."""
    mock_scope.slew_duration = 0.05
    mock_scope.wheel_move_duration = 0.05
    d = Device.connect("127.0.0.1", transport=transport, goto_timeout=2.0)
    yield d
    d.disconnect()


def test_lp_filter_round_trip_on_off(lp_device, mock_scope):
    """set_lp_filter issues set_setting {"stack_lenhance": …} and waits for
    the WheelMove "complete" event; the read-back lands on DeviceState."""
    # initial read-back: off, wheel at slot 1 (IRCUT)
    lp = lp_device.lp_filter_state()
    assert lp == LpFilterState(on=False, wheel_position=1)
    assert lp.in_use is False
    assert mock_scope.last_wire_params["get_wheel_position"] in (None, {})  # no params
    assert lp_device.last_state.lp_filter is False
    assert lp_device.last_state.wheel_position == 1

    wheel_events: list = []
    done = threading.Event()

    def on_wheel(event):
        wheel_events.append(event)
        if event.payload.get("state") == "complete":
            done.set()

    lp_device.add_event_handler(WHEEL_MOVE_EVENT, on_wheel)
    lp = lp_device.set_lp_filter(True)
    assert done.wait(timeout=3), "no WheelMove complete event"
    assert lp.on is True and lp.in_use is True
    assert lp.wheel_position == 2
    # the wire command: set_setting stack_lenhance (wheel slot 2)
    assert mock_scope.last_wire_params["set_setting"] == {"stack_lenhance": True}
    assert [e.payload.get("state") for e in wheel_events] == ["start", "complete"]
    assert wheel_events[-1].payload["position"] == 2
    # the read-back is remembered on the state snapshot (and survives polls)
    assert lp_device.last_state.lp_filter is True
    assert lp_device.last_state.wheel_position == 2
    assert lp_device.state().lp_filter is True

    lp = lp_device.set_lp_filter(False)
    assert lp == LpFilterState(on=False, wheel_position=1)
    assert mock_scope.last_wire_params["set_setting"] == {"stack_lenhance": False}
    assert lp_device.state().lp_filter is False
    assert lp_device.state().wheel_position == 1


def test_lp_filter_falls_back_to_set_wheel_position_on_103(lp_device, mock_scope):
    """When the scope answers 103 to set_setting (older firmware without the
    stack_lenhance key), the facade sends set_wheel_position [2|1] instead."""
    mock_scope.rpc_fail_codes["set_setting"] = 103
    lp = lp_device.set_lp_filter(True)
    assert lp.on is True and lp.wheel_position == 2
    assert mock_scope.last_wire_params["set_wheel_position"] == [2]  # positional list
    lp = lp_device.set_lp_filter(False)
    assert lp.on is False and lp.wheel_position == 1
    assert mock_scope.last_wire_params["set_wheel_position"] == [1]


def test_lp_filter_gated_while_not_idle(lp_device, mock_scope):
    """Spec rule R22f: the wheel may only be moved while idle — set_lp_filter
    raises NotIdleError while stacking or slewing, and sends nothing."""
    lp_device.start_stack(10.0, 80)
    try:
        with pytest.raises(NotIdleError) as excinfo:
            lp_device.set_lp_filter(True)
        assert "idle" in str(excinfo.value) and "stacking" in str(excinfo.value)
        # nothing was sent to the scope (client-side gate)
        assert "set_setting" not in mock_scope.last_wire_params
    finally:
        lp_device.stop_stack()
    # while slewing
    mock_scope.slew_duration = 0.6
    slew = threading.Thread(target=lambda: lp_device.goto(1.0, 2.0))
    slew.start()
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not lp_device.state().slewing:
            time.sleep(0.01)
        assert lp_device.state().slewing
        with pytest.raises(NotIdleError):
            lp_device.set_lp_filter(True)
    finally:
        slew.join(timeout=5)
    assert not slew.is_alive()
    # idle again: the toggle works
    assert lp_device.set_lp_filter(True).on is True


def test_lp_filter_firmware_error_codes_raise_rpc_error(lp_device, mock_scope):
    """The wheel handler error codes 203/318/204/107 propagate as RpcError
    and get a plain-language message via plain_wheel_rpc_message."""
    for code, needle in (
        (203, "already moving"),
        (318, "no filter wheel"),
        (204, "out of range"),
        (107, "malformed"),
    ):
        mock_scope.rpc_fail_codes["set_setting"] = code
        with pytest.raises(RpcError) as excinfo:
            lp_device.set_lp_filter(True)
        assert excinfo.value.reply.code == code
        message = plain_wheel_rpc_message(excinfo.value)
        assert message is not None and needle in message and f"code {code}" in message
        # the wheel did not move
        assert lp_device.lp_filter_state().wheel_position == 1
    del mock_scope.rpc_fail_codes["set_setting"]
    # unknown codes get no wheel-specific message
    mock_scope.rpc_fail_codes["set_setting"] = 500
    with pytest.raises(RpcError) as excinfo:
        lp_device.set_lp_filter(True)
    assert plain_wheel_rpc_message(excinfo.value) is None
    assert plain_wheel_rpc_message(RuntimeError("boom")) is None
    del mock_scope.rpc_fail_codes["set_setting"]


def test_lp_filter_wheel_move_fail_event_raises(lp_device, mock_scope):
    """A pushed WheelMove "fail" event raises WheelMoveError (and the wheel
    keeps its old slot)."""
    mock_scope.wheel_move_fail = True
    with pytest.raises(WheelMoveError) as excinfo:
        lp_device.set_lp_filter(True)
    assert excinfo.value.payload["state"] == "fail"
    assert lp_device.lp_filter_state().wheel_position == 1


def test_lp_filter_wait_timeout(lp_device, mock_scope):
    """When the move does not complete within the wheel timeout (event AND
    get_wheel_position polling both still "moving"), WheelMoveTimeoutError."""
    mock_scope.wheel_move_duration = 1.0
    lp_device.wheel_timeout = 0.2
    with pytest.raises(WheelMoveTimeoutError) as excinfo:
        lp_device.set_lp_filter(True)
    assert isinstance(excinfo.value, TimeoutError)
    assert lp_device.connected  # a wheel timeout is not a connection loss


def test_lp_filter_no_wait_returns_immediately(lp_device, mock_scope):
    """wait=False sends the command and reads back without waiting for the
    move (the wheel may still report -1 / moving -> wheel_position None)."""
    mock_scope.wheel_move_duration = 0.8
    lp = lp_device.set_lp_filter(True, wait=False)
    # the move is still running: position unknown (-1 -> None), the View
    # flag is not on the legacy state RPC, so on is None
    assert lp.wheel_position is None
    assert mock_scope.last_wire_params["set_setting"] == {"stack_lenhance": True}
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if lp_device.lp_filter_state().wheel_position == 2:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("wheel never reached slot 2")
    assert lp_device.lp_filter_state().on is True


def test_start_view_passes_lp_filter(lp_device, mock_scope):
    """iscope_start_view carries "lp_filter" in its params (and the mock
    moves the wheel at view start, like the firmware)."""
    lp_device.start_view(
        "star", target_ra_dec=(5.5, 12.25), target_name="M 31", lp_filter=True
    )
    assert mock_scope.last_wire_params["iscope_start_view"] == {
        "mode": "star",
        "lp_filter": True,
        "target_ra_dec": [5.5, 12.25],
        "target_name": "M 31",
    }
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if lp_device.lp_filter_state().on is True:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("view start did not engage the LP filter")
    assert lp_device.lp_filter_state().wheel_position == 2
    # default: lp_filter False
    lp_device.start_view("star")
    assert mock_scope.last_wire_params["iscope_start_view"] == {
        "mode": "star",
        "lp_filter": False,
    }


def test_set_view_plan_passes_per_target_lp_filter(lp_device, mock_scope):
    """set_view_plan carries lp_filter per target in params.list[]; a target
    that already has the key keeps its own value."""
    lp_device.set_view_plan(
        [
            {"target_name": "M 31", "target_ra_dec": [0.7, 41.2]},
            {"target_name": "M 42", "target_ra_dec": [1.4, -5.4], "lp_filter": False},
        ],
        plan_name="night-1",
        lp_filter=True,
    )
    wire = mock_scope.last_wire_params["set_view_plan"]
    assert wire["plan_name"] == "night-1"
    assert wire["list"][0]["lp_filter"] is True  # default applied
    assert wire["list"][1]["lp_filter"] is False  # per-target override kept
    assert mock_scope.last_view_plan == wire
    # invalid target entries are rejected client-side
    with pytest.raises(TypeError):
        lp_device.set_view_plan(["M 31"], lp_filter=True)


def test_lp_filter_works_on_the_975_dialect(keypair):
    """The wheel RPCs are unchanged on fw 9.75 — and there View.lp_filter is
    parsed from the app-state tree itself."""
    from seestar_controller.link.mock_scope import MockScope

    private_pem, public_pem = keypair
    scope = MockScope("127.0.0.1", 0, 0, 0, public_pem=public_pem, firmware="9.75")
    scope.wheel_move_duration = 0.05
    scope.slew_duration = 0.05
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
            assert d.set_lp_filter(True).on is True
            assert scope.last_wire_params["set_setting"] == {"stack_lenhance": True}
            # a goto makes the mock's View node appear -> View.lp_filter parsed
            d.goto(5.5, 12.25)
            state = d.state()
            assert state.lp_filter is True
            assert state.wheel_position == 2
            assert d.lp_filter_state() == LpFilterState(on=True, wheel_position=2)
            assert d.set_lp_filter(False).on is False
            assert d.state().lp_filter is False
            # start_view on 9.75 carries lp_filter too
            d.start_view("star", lp_filter=True)
            assert scope.last_wire_params["iscope_start_view"]["lp_filter"] is True
        finally:
            d.disconnect()
    finally:
        scope.stop()


# --- scope telemetry + dew-heater power (scope-telemetry ticket 01) ---------------


def _wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_pi_status_poll_merges_into_state(device, mock_scope):
    """pi_status() polls get_device_state keys:["pi_status"] and merges the
    result into the cached telemetry (folded into state().telemetry and kept
    across plain state polls)."""
    tel = device.pi_status()
    assert mock_scope.last_wire_params["get_device_state"] == {"keys": ["pi_status"]}
    assert tel.soc_temp == 42.5
    assert tel.battery_capacity == 88.0
    assert tel.battery_temp == 23.0
    assert tel.charger_status == "Discharging"
    assert tel.charge_online is False and tel.is_overtemp is False
    # not part of the pi_status block -> still unknown
    assert tel.sensor_temp is None and tel.balance_angle is None
    assert device.last_state is not None and device.last_state.telemetry == tel
    assert device.state().telemetry == tel  # kept across polls
    # a re-poll merges: changed members update, the rest keep their value
    mock_scope.set_pi_status(temp=51.0, battery_capacity=80)
    tel = device.pi_status()
    assert tel.soc_temp == 51.0 and tel.battery_capacity == 80.0
    assert tel.battery_temp == 23.0 and tel.charger_status == "Discharging"
    assert device.state().telemetry == tel


def test_telemetry_poll_combines_all_sources(device, mock_scope):
    """telemetry() polls get_device_state keys:["pi_status","balance_sensor"]
    plus get_control_value {"name":"temperature"} and merges all of them."""
    tel = device.telemetry()
    assert mock_scope.last_wire_params["get_device_state"] == {
        "keys": ["pi_status", "balance_sensor"]
    }
    assert mock_scope.last_wire_params["get_control_value"] == {"name": "temperature"}
    assert tel.soc_temp == 42.5
    assert tel.sensor_temp == 31.5
    assert tel.balance_angle == 1.5
    assert tel.battery_capacity == 88.0 and tel.charger_status == "Discharging"
    assert device.state().telemetry == tel


def test_sensor_temperature_and_balance_angle_accessors(device, mock_scope):
    assert device.sensor_temperature() == 31.5
    assert mock_scope.last_wire_params["get_control_value"] == {"name": "temperature"}
    assert device.last_state.telemetry.sensor_temp == 31.5
    assert device.balance_angle() == 1.5
    assert mock_scope.last_wire_params["get_device_state"] == {"keys": ["balance_sensor"]}
    assert device.last_state.telemetry.balance_angle == 1.5


def test_telemetry_poll_tolerates_missing_sensor_control(device, mock_scope):
    """A firmware build without the temperature control answers an error
    reply to get_control_value — telemetry() still returns the rest."""
    mock_scope.rpc_fail_codes["get_control_value"] = 103
    tel = device.telemetry()
    assert tel.soc_temp == 42.5 and tel.balance_angle == 1.5
    assert tel.sensor_temp is None


def test_telemetry_events_merge_via_on_telemetry(device, mock_scope):
    """The pushed PiStatus / Temperature / BalanceSensor events are merged
    (sparse deltas) into the cached telemetry, dispatched to the
    on_telemetry handlers, and folded into state().telemetry; the raw events
    still flow through on_event."""
    device.telemetry()  # prime the cache
    received: list[ScopeTelemetry] = []
    device.on_telemetry(received.append)
    raw: list = []
    device.on_event(PI_STATUS_EVENT, raw.append)

    mock_scope.set_pi_status(temp=55.0)  # sparse delta: only temp changed
    mock_scope.set_sensor_temperature(40.0)
    mock_scope.set_balance_angle(3.5)
    assert _wait_for(lambda: len(received) >= 3), "no telemetry events dispatched"
    last = received[-1]
    assert last.soc_temp == 55.0
    assert last.sensor_temp == 40.0
    assert last.balance_angle == 3.5
    # merged with the polled cache — unchanged members keep their value
    assert last.battery_capacity == 88.0 and last.charger_status == "Discharging"
    assert device.last_state.telemetry == last
    assert device.state().telemetry == last
    # the raw PiStatus event is still available via on_event
    assert raw and raw[-1].name == PI_STATUS_EVENT and raw[-1].payload["temp"] == 55.0


def test_telemetry_handler_removal_and_decorator(device, mock_scope):
    got: list[ScopeTelemetry] = []

    @device.on_telemetry
    def handler(tel: ScopeTelemetry) -> None:
        got.append(tel)

    mock_scope.set_balance_angle(2.0)
    assert _wait_for(lambda: got and got[-1].balance_angle == 2.0)
    device.remove_telemetry_handler(handler)
    count = len(got)
    mock_scope.set_balance_angle(5.0)
    time.sleep(0.3)
    assert len(got) == count  # no delivery after removal


def test_set_dew_heater_power_round_trip(device, mock_scope):
    """set_dew_heater_power issues pi_output_set2 {"heater": {"state": …,
    "value": <0-100>}} (state = value > 0, the seestar_alp convention) plus
    the set_setting mirror, and reads the duty back via pi_output_get2."""
    heater = device.set_dew_heater_power(60)
    assert heater == HeaterState(state=True, value=60.0, is_pwm=True, freq=1000)
    assert mock_scope.last_wire_params["pi_output_set2"] == {
        "heater": {"state": True, "value": 60}
    }
    assert mock_scope.last_wire_params["set_setting"] == {"heater_enable": True}
    assert mock_scope.last_wire_params["pi_output_get2"] == "heater"
    assert device.last_state.heater == heater
    assert device.state().heater == heater  # kept across polls
    # a fractional input is rounded to an int duty on the wire
    heater = device.set_dew_heater_power(55.4)
    assert mock_scope.last_wire_params["pi_output_set2"] == {
        "heater": {"state": True, "value": 55}
    }
    assert heater.value == 55.0
    # 0 % = off
    heater = device.set_dew_heater_power(0)
    assert heater == HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)
    assert mock_scope.last_wire_params["pi_output_set2"] == {
        "heater": {"state": False, "value": 0}
    }
    assert mock_scope.last_wire_params["set_setting"] == {"heater_enable": False}


def test_set_dew_heater_power_out_of_range_rejected_client_side(device, mock_scope):
    for bad in (-1, 101, "hot"):
        with pytest.raises(ValueError):
            device.set_dew_heater_power(bad)
    # nothing was sent to the scope
    assert "pi_output_set2" not in mock_scope.last_wire_params


def test_set_dew_heater_power_scope_error_propagates(device, mock_scope):
    """A non-zero reply to pi_output_set2 propagates as RpcError; the heater
    is unchanged on the scope."""
    mock_scope.rpc_fail_codes["pi_output_set2"] = 204
    with pytest.raises(RpcError) as excinfo:
        device.set_dew_heater_power(60)
    assert excinfo.value.reply.code == 204
    assert device.heater_state().state is False


def test_telemetry_and_heater_power_on_the_975_dialect(keypair):
    """The telemetry + output RPCs are unchanged on fw 9.75 — served there too."""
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
            tel = d.telemetry()
            assert tel.soc_temp == 42.5
            assert tel.sensor_temp == 31.5
            assert tel.balance_angle == 1.5
            got: list[ScopeTelemetry] = []
            d.on_telemetry(got.append)
            scope.set_pi_status(battery_capacity=66)
            assert _wait_for(lambda: got and got[-1].battery_capacity == 66.0)
            # the sparse delta merged with the polled cache
            assert got[-1].soc_temp == 42.5
            assert d.set_dew_heater_power(90).value == 90.0
            assert scope.last_wire_params["pi_output_set2"] == {
                "heater": {"state": True, "value": 90}
            }
            polled = d.state()
            assert polled.heater is not None and polled.heater.value == 90.0
        finally:
            d.disconnect()
    finally:
        scope.stop()
