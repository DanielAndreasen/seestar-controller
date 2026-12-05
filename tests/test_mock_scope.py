"""Mock Scope serving image frames on :4800 (tele) and :4804 (wide)."""

import socket

import pytest

from seestar_controller.link import image
from seestar_controller.link.mock_scope import (
    FRAME_MAGIC,
    MockScope,
    make_frame_payload,
    make_jpeg_payload,
)


def _read_frames(port: int, count: int):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        frames = []
        for _ in range(count):
            frame = image.read_frame(sock)
            assert frame is not None
            frames.append(frame)
        return frames, sock
    except Exception:
        sock.close()
        raise


def test_tele_socket_serves_frames(keypair):
    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0,
        public_pem=public_pem,
        frame_count=5,
        frame_interval=0.01,
        frame_size=512,
        tele_resolution=(1920, 1080),
    )
    scope.start()
    try:
        frames, sock = _read_frames(scope.tele_port, 5)
        try:
            for seq, frame in enumerate(frames):
                assert frame.code == 0
                assert frame.id == seq
                assert (frame.width, frame.height) == (1920, 1080)
                assert frame.size == 512
                assert frame.payload == make_frame_payload(seq, 512)
                assert frame.payload.startswith(FRAME_MAGIC)
            # after frame_count frames the mock closes the image socket
            assert image.read_frame(sock) is None
        finally:
            sock.close()
    finally:
        scope.stop()


def test_wide_socket_serves_frames_with_wide_resolution(keypair):
    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0,
        public_pem=public_pem,
        frame_count=3,
        frame_interval=0.01,
        frame_size=256,
        wide_resolution=(1280, 720),
    )
    scope.start()
    try:
        frames, sock = _read_frames(scope.wide_port, 3)
        try:
            assert [(f.width, f.height) for f in frames] == [(1280, 720)] * 3
            assert [f.id for f in frames] == [0, 1, 2]
        finally:
            sock.close()
    finally:
        scope.stop()


def test_default_ports_are_4700_4800_4804():
    """The mock's defaults match the Scope's real ports."""
    MockScope.__new__(MockScope)  # inspect defaults without binding
    import inspect

    sig = inspect.signature(MockScope.__init__)
    assert sig.parameters["command_port"].default == 4700
    assert sig.parameters["tele_port"].default == image.TELE_PORT == 4800
    assert sig.parameters["wide_port"].default == image.WIDE_PORT == 4804


def test_mock_rejects_bad_signature(keypair):
    """A verify_client with a signature from the wrong key is rejected."""
    import time

    from seestar_controller.link import auth, protocol

    _private_pem, public_pem = keypair
    wrong_private_pem, _ = auth.generate_keypair()
    scope = MockScope("127.0.0.1", 0, 0, 0, public_pem=public_pem)
    scope.start()
    try:
        sock = socket.create_connection(("127.0.0.1", scope.command_port), timeout=2)
        try:
            decoder = protocol.MessageDecoder()

            def rpc(msg):
                sock.sendall(protocol.encode_message(msg))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    data = sock.recv(65536)
                    if not data:
                        raise AssertionError("socket closed")
                    for m in decoder.feed(data):
                        d = protocol.classify(m)
                        if isinstance(d, protocol.Reply) and d.id == msg["id"]:
                            return d
                raise AssertionError("no reply")

            challenge = rpc({"id": 1, "method": auth.AUTH_CHALLENGE_METHOD}).result["str"]
            wrong_key = auth.load_private_key(wrong_private_pem)
            sign = auth.sign_challenge(wrong_key, challenge)
            reply = rpc(
                {
                    "id": 2,
                    "method": auth.AUTH_VERIFY_METHOD,
                    "params": {"sign": sign, "data": challenge},
                }
            )
            assert reply.code != 0
            status = rpc({"id": 3, "method": auth.AUTH_STATUS_METHOD})
            assert status.result is False
        finally:
            sock.close()
    finally:
        scope.stop()


def test_get_scope_state_reports_mode_target_and_stacking(transport):
    """Wire shape of get_scope_state: mode, target, stacking progress."""
    result = transport.request("get_scope_state")
    assert result["mode"] == "idle"
    assert result["target"] is None
    assert result["stacking"] == {"state": "idle", "lapse_ms": 0, "frames": 0}


def test_goto_then_state_and_arrival_event(transport, mock_scope):
    """scope_goto_target accepts the slew, simulates its duration, then updates
    the state and pushes a ScopeGoto "complete" event."""
    import threading

    from seestar_controller.link import protocol

    mock_scope.slew_duration = 0.05
    events: list[protocol.Event] = []
    done = threading.Event()
    transport.add_event_handler(
        "ScopeGoto",
        lambda e: (events.append(e), done.set() if e.payload.get("state") == "complete" else None),
    )
    result = transport.request("scope_goto_target", {"ra": 1.5, "dec": 2.5})
    assert result == {"ra": 1.5, "dec": 2.5}
    # during the slew the state shows slewing with the target set
    mid = mock_scope.scope_state()
    assert mid["mode"] == "slewing"
    assert mid["target"] == {"ra": 1.5, "dec": 2.5}
    assert done.wait(timeout=3), "no ScopeGoto complete event"
    final = mock_scope.scope_state()
    assert final["mode"] == "idle"
    assert final["target"] == {"ra": 1.5, "dec": 2.5}
    assert mock_scope.last_goto == {"ra": 1.5, "dec": 2.5}


def test_park_sets_mode_parked_and_pushes_event(transport, mock_scope):
    import threading

    from seestar_controller.link import protocol

    events: list[protocol.Event] = []
    done = threading.Event()
    transport.add_event_handler(
        "ScopePark", lambda e: (events.append(e), done.set())
    )
    result = transport.request("scope_park")
    assert result == {"mode": "parked"}
    assert mock_scope.scope_state()["mode"] == "parked"
    assert done.wait(timeout=3)
    assert events[0].payload["state"] == "parked"


def test_mock_skips_malformed_json_line_and_keeps_serving(keypair):
    """A garbage line on the command channel must not kill the mock's client
    handler: the bad line is skipped and later valid requests still get replies."""
    import time

    from seestar_controller.link import protocol

    _private_pem, public_pem = keypair
    scope = MockScope("127.0.0.1", 0, 0, 0, public_pem=public_pem)
    scope.start()
    try:
        sock = socket.create_connection(("127.0.0.1", scope.command_port), timeout=2)
        try:
            decoder = protocol.MessageDecoder()

            def rpc(msg):
                sock.sendall(protocol.encode_message(msg))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    data = sock.recv(65536)
                    if not data:
                        raise AssertionError("socket closed")
                    for m in decoder.feed(data):
                        d = protocol.classify(m)
                        if isinstance(d, protocol.Reply) and d.id == msg["id"]:
                            return d
                raise AssertionError("no reply")

            # garbage line and a valid request in the SAME tcp chunk: the mock
            # must skip the garbage and still answer the valid request
            sock.sendall(
                b"this is not json\r\n"
                + protocol.encode_message({"id": 1, "method": "pi_is_verified"})
            )
            deadline = time.monotonic() + 3
            reply = None
            while reply is None and time.monotonic() < deadline:
                data = sock.recv(65536)
                if not data:
                    raise AssertionError("socket closed after garbage line")
                for m in decoder.feed(data):
                    d = protocol.classify(m)
                    if isinstance(d, protocol.Reply) and d.id == 1:
                        reply = d
            assert reply is not None, "mock died on malformed line"
            assert reply.code == 0
            # and it keeps serving afterwards
            assert rpc({"id": 2, "method": "pi_is_verified"}).code == 0
            assert scope.client_count == 1
        finally:
            sock.close()
    finally:
        scope.stop()


# -- preview streaming knobs ------------------------------------------------------


def test_make_jpeg_payload_is_a_jpeg_with_counter():
    from seestar_controller.link.preview import decode_payload, is_jpeg

    payload = make_jpeg_payload(9, 64, 48)
    assert is_jpeg(payload)
    assert not is_jpeg(make_frame_payload(9, 64))
    frame = image.Frame(
        code=0, id=9, width=64, height=48, size=len(payload), payload=payload
    )
    arr = decode_payload(frame)
    assert arr.shape == (48, 64, 3)
    assert abs(float(arr[..., 2].mean()) - 9) <= 2  # counter in blue channel


def test_jpeg_frames_served_on_image_socket(keypair):
    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0,
        public_pem=public_pem,
        frame_format="jpeg",
        frame_count=3,
        frame_interval=0.01,
        tele_resolution=(64, 48),
    )
    scope.start()
    try:
        sock = socket.create_connection(("127.0.0.1", scope.tele_port), timeout=5)
        try:
            for seq in range(3):
                frame = image.read_frame(sock)
                assert frame is not None
                assert frame.id == seq
                assert (frame.width, frame.height) == (64, 48)
                assert frame.payload[:2] == b"\xff\xd8"  # JPEG SOI
            # after frame_count frames the mock closes the image socket
            assert image.read_frame(sock) is None
        finally:
            sock.close()
    finally:
        scope.stop()


def test_chunked_frame_delivery_is_reassembled_by_read_frame(keypair):
    """chunk_size splits each frame into small TCP segments; read_frame must
    still reassemble header + payload."""
    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0,
        public_pem=public_pem,
        frame_count=3,
        frame_interval=0.01,
        frame_size=100,
        chunk_size=7,
    )
    scope.start()
    try:
        sock = socket.create_connection(("127.0.0.1", scope.tele_port), timeout=5)
        try:
            for seq in range(3):
                frame = image.read_frame(sock)
                assert frame is not None
                assert frame.id == seq
                assert frame.payload == make_frame_payload(seq, 100)
        finally:
            sock.close()
    finally:
        scope.stop()


def test_stop_start_streaming_gates_frame_push(keypair):
    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0,
        public_pem=public_pem,
        frame_count=None,
        frame_interval=0.01,
        frame_size=64,
    )
    scope.start()
    try:
        sock = socket.create_connection(("127.0.0.1", scope.tele_port), timeout=5)
        try:
            assert image.read_frame(sock).id == 0  # ty: ignore[missing-union-attribute]
            assert image.read_frame(sock).id == 1  # ty: ignore[missing-union-attribute]
            scope.stop_streaming()
            assert not scope.streaming
            sock.settimeout(0.4)
            with pytest.raises(socket.timeout):
                image.read_frame(sock)  # nothing pushed while paused
            scope.start_streaming()
            assert scope.streaming
            sock.settimeout(5)
            assert image.read_frame(sock).id == 2
        finally:
            sock.close()
    finally:
        scope.stop()


def test_stream_fps_property_sets_frame_interval():
    scope = MockScope.__new__(MockScope)  # property test without binding
    scope.frame_interval = 0.05
    assert scope.stream_fps == 20.0
    scope.stream_fps = 50
    assert scope.frame_interval == pytest.approx(0.02)
    assert scope.stream_fps == 50.0
    with pytest.raises(ValueError):
        scope.stream_fps = 0


def test_invalid_frame_format_and_chunk_size_rejected():
    with pytest.raises(ValueError, match="frame_format"):
        MockScope("127.0.0.1", 0, 0, 0, frame_format="png")
    with pytest.raises(ValueError, match="chunk_size"):
        MockScope("127.0.0.1", 0, 0, 0, chunk_size=0)


# --- dew-heater output port + persistent settings (dew-heater-control ticket 01)


def test_output_set2_get2_round_trip_heater(transport, mock_scope):
    """pi_output_set2 switches the heater port, pi_output_get2 reads it back
    with the live-probed shape (type/state/value/is_pwm/freq); the string
    selector goes on the wire unchanged."""
    result = transport.request("pi_output_set2", {"heater": {"state": True}})
    assert result["state"] is True
    assert mock_scope.last_wire_params["pi_output_set2"] == {"heater": {"state": True}}

    read = transport.request("pi_output_get2", "heater")
    assert mock_scope.last_wire_params["pi_output_get2"] == "heater"  # string, unwrapped
    assert read == {"type": "other", "state": True, "value": 0.0, "is_pwm": True, "freq": 1000}

    transport.request("pi_output_set2", {"heater": {"state": False}})
    assert transport.request("pi_output_get2", "heater")["state"] is False


def test_output_get2_without_selector_returns_all_ports(transport):
    all_ports = transport.request("pi_output_get2")
    assert isinstance(all_ports, list) and len(all_ports) == 1
    assert all_ports[0]["type"] == "other"


def test_output_set2_validation(transport):
    """Malformed output specs -> 102; out-of-range duty with state:true ->
    204 (live-observed on fw 9.75); a duty set updates the read-back value."""
    from seestar_controller.link.transport import RpcError

    with pytest.raises(RpcError) as e:
        transport.request("pi_output_set2", {"fan": {"state": True}})
    assert e.value.reply.code == 102
    with pytest.raises(RpcError) as e:
        transport.request("pi_output_set2", {"heater": {"state": "yes"}})
    assert e.value.reply.code == 102
    with pytest.raises(RpcError) as e:
        transport.request("pi_output_set2", {"heater": {"state": True, "value": 101}})
    assert e.value.reply.code == 204
    transport.request("pi_output_set2", {"heater": {"state": True, "value": 55}})
    assert transport.request("pi_output_get2", "heater")["value"] == 55.0
    with pytest.raises(RpcError) as e:
        transport.request("pi_output_get2", "fan")
    assert e.value.reply.code == 102


def test_settings_mirror_heater_enable(transport, mock_scope):
    """set_setting/get_setting carry heater_enable, kept in sync with the
    pi_output_set2 port state (single on/off source in the mock)."""
    assert transport.request("get_setting")["heater_enable"] is False
    transport.request("set_setting", {"heater_enable": True})
    assert mock_scope.last_wire_params["set_setting"] == {"heater_enable": True}
    assert transport.request("get_setting")["heater_enable"] is True
    assert transport.request("pi_output_get2", "heater")["state"] is True
    transport.request("pi_output_set2", {"heater": {"state": False}})
    assert transport.request("get_setting")["heater_enable"] is False
    from seestar_controller.link.transport import RpcError

    with pytest.raises(RpcError) as e:
        transport.request("set_setting", {"heater_enable": "yes"})
    assert e.value.reply.code == 102


def test_rpc_fail_codes_knob_forces_error_replies(transport, mock_scope):
    """A method in rpc_fail_codes is answered with the forced code instead of
    being served (error-path test knob)."""
    from seestar_controller.link.transport import RpcError

    mock_scope.rpc_fail_codes["pi_output_set2"] = 204
    with pytest.raises(RpcError) as e:
        transport.request("pi_output_set2", {"heater": {"state": True}})
    assert e.value.reply.code == 204
    # the heater was NOT switched
    assert transport.request("pi_output_get2", "heater")["state"] is False


# --- internal filter wheel + view/plan start (lp-filter-toggle ticket 01) -----


def test_set_wheel_position_round_trip_and_wheel_move_events(transport, mock_scope):
    """set_wheel_position [slot] starts an asynchronous move: the reply is 0
    immediately, get_wheel_position reports -1 while moving, WheelMove
    start/complete events are pushed, and the slot lands afterwards."""
    import threading
    import time

    mock_scope.wheel_move_duration = 0.3
    events: list = []
    complete = threading.Event()

    def on_wheel(event):
        events.append(dict(event.payload))
        if event.payload.get("state") == "complete":
            complete.set()

    transport.add_event_handler("WheelMove", on_wheel)
    assert transport.request("set_wheel_position", [2]) == 0
    assert mock_scope.last_wire_params["set_wheel_position"] == [2]  # positional list
    # while moving: -1
    assert transport.request("get_wheel_position") == -1
    assert complete.wait(timeout=3), "no WheelMove complete event"
    assert [e.get("state") for e in events] == ["start", "complete"]
    assert events[-1]["position"] == 2
    assert transport.request("get_wheel_position") == 2
    # back to IRCUT
    transport.request("set_wheel_position", [1])
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if transport.request("get_wheel_position") == 1:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("wheel never returned to slot 1")
    # slot names (R22a)
    assert transport.request("get_wheel_slot_name") == ["dark", "IRCUT", "LP"]
    # [slot, "verify"] (fw >= 2706 style) is accepted
    assert transport.request("set_wheel_position", [2, "verify"]) == 0
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if transport.request("get_wheel_position") == 2:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("wheel never reached slot 2 via [2, 'verify']")


def test_set_wheel_position_validation(transport, mock_scope):
    """Out-of-range slot -> 204; malformed params -> 107; already moving ->
    203; no wheel -> 318 (wheel_available=False)."""
    import time

    from seestar_controller.link.transport import RpcError

    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", [3])
    assert e.value.reply.code == 204
    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", ["LP"])
    assert e.value.reply.code == 107
    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", [])
    assert e.value.reply.code == 107
    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", [2, "bogus"])
    assert e.value.reply.code == 107
    # 203 while a move runs
    mock_scope.wheel_move_duration = 0.5
    assert transport.request("set_wheel_position", [2]) == 0
    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", [1])
    assert e.value.reply.code == 203
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if transport.request("get_wheel_position") == 2:
            break
        time.sleep(0.05)
    # 318 without a wheel
    mock_scope.wheel_available = False
    with pytest.raises(RpcError) as e:
        transport.request("get_wheel_position")
    assert e.value.reply.code == 318
    with pytest.raises(RpcError) as e:
        transport.request("set_wheel_position", [2])
    assert e.value.reply.code == 318
    mock_scope.wheel_available = True


def test_set_setting_stack_lenhance_moves_wheel_and_view_lp_filter(keypair):
    """set_setting {"stack_lenhance": bool} moves the wheel (true -> slot 2
    "LP", false -> slot 1 "IRCUT") asynchronously; get_setting derives
    stack_lenhance from the wheel position; on fw 9.75 the app-state View
    carries lp_filter accordingly."""
    import time

    from seestar_controller.link.mock_scope import MockScope
    from seestar_controller.link.transport import LinkTransport, RpcError

    _private_pem, public_pem = keypair
    scope = MockScope(
        "127.0.0.1", 0, 0, 0, public_pem=public_pem, firmware="9.75", frame_interval=0.01
    )
    scope.wheel_move_duration = 0.05
    scope.start()
    try:
        private_pem, _ = keypair
        t = LinkTransport(
            "127.0.0.1", scope.command_port, pem=private_pem,
            heartbeat_interval=0.1, request_timeout=2.0,
        )
        t.connect()
        try:
            assert t.request("get_setting")["stack_lenhance"] is False
            assert t.request("set_setting", {"stack_lenhance": True}) == 0
            assert scope.last_wire_params["set_setting"] == {"stack_lenhance": True}
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if t.request("get_wheel_position") == 2:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("wheel never reached slot 2")
            assert t.request("get_setting")["stack_lenhance"] is True
            # View.lp_filter follows the wheel slot (View appears with a target)
            scope.begin_goto(5.5, 12.25)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                tree = t.request("iscope_get_app_state")
                if tree.get("View", {}).get("lp_filter") is True:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("View.lp_filter never flipped to True")
            t.request("set_setting", {"stack_lenhance": False})
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                tree = t.request("iscope_get_app_state")
                if tree.get("View", {}).get("lp_filter") is False and t.request("get_wheel_position") == 1:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("View.lp_filter never flipped back to False")
            # malformed value -> 107
            with pytest.raises(RpcError) as e:
                t.request("set_setting", {"stack_lenhance": "yes"})
            assert e.value.reply.code == 107
        finally:
            t.disconnect()
    finally:
        scope.stop()


def test_start_view_and_set_view_plan_accept_lp_filter(transport, mock_scope):
    """iscope_start_view moves the wheel when lp_filter is present (like the
    firmware at view start); set_view_plan records the per-target lp_filter."""
    import time

    from seestar_controller.link.transport import RpcError

    mock_scope.wheel_move_duration = 0.05
    assert transport.request(
        "iscope_start_view",
        {"mode": "star", "lp_filter": True, "target_ra_dec": [5.5, 12.25], "target_name": "M 31"},
    ) == 0
    assert mock_scope.last_wire_params["iscope_start_view"] == {
        "mode": "star",
        "lp_filter": True,
        "target_ra_dec": [5.5, 12.25],
        "target_name": "M 31",
    }
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if transport.request("get_wheel_position") == 2:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("view start did not move the wheel to slot 2")
    with pytest.raises(RpcError) as e:
        transport.request("iscope_start_view", {"mode": "star", "lp_filter": "yes"})
    assert e.value.reply.code == 107

    plan = {
        "plan_name": "night-1",
        "list": [
            {"target_name": "M 31", "target_ra_dec": [0.7, 41.2], "lp_filter": True},
            {"target_name": "M 42", "lp_filter": False},
        ],
    }
    assert transport.request("set_view_plan", plan) == 0
    assert mock_scope.last_wire_params["set_view_plan"] == plan
    assert mock_scope.last_view_plan == plan
    with pytest.raises(RpcError) as e:
        transport.request("set_view_plan", {"plan_name": "x", "list": ["M 31"]})
    assert e.value.reply.code == 107
    with pytest.raises(RpcError) as e:
        transport.request("set_view_plan", {"plan_name": "x"})
    assert e.value.reply.code == 107


# --- physical telemetry: get_device_state / get_control_value / delta events ------
# (scope-telemetry ticket 01)


def test_get_device_state_keys_select_blocks(transport, mock_scope):
    """get_device_state {"keys": [...]}: exactly the requested blocks come
    back — "pi_status" (SoC temp / battery / charging) and "balance_sensor"
    (IMU data incl. data.angle); unknown keys are ignored; no keys -> the
    legacy info dict (plus the telemetry blocks)."""
    result = transport.request(
        "get_device_state", {"keys": ["pi_status", "balance_sensor"]}
    )
    assert mock_scope.last_wire_params["get_device_state"] == {
        "keys": ["pi_status", "balance_sensor"]
    }
    assert result["pi_status"]["temp"] == 42.5
    assert result["pi_status"]["battery_capacity"] == 88
    assert result["pi_status"]["battery_temp"] == 23
    assert result["pi_status"]["charger_status"] == "Discharging"
    assert result["balance_sensor"]["data"]["angle"] == 1.5
    assert "fw_version" not in result
    # a positional keys list is accepted too
    assert set(transport.request("get_device_state", ["pi_status"])) == {"pi_status"}
    # unknown keys are ignored
    assert transport.request("get_device_state", {"keys": ["storage"]}) == {}
    # no keys: the legacy info dict is still served (now with telemetry blocks)
    result = transport.request("get_device_state")
    assert result["fw_version"] == "9.75" and result["mode"] == "idle"
    assert result["battery_capacity"] == 88 and result["is_verified"] is True
    assert result["pi_status"]["temp"] == 42.5


def test_get_control_value_temperature(transport, mock_scope):
    """get_control_value {"name": "temperature"} -> the camera sensor temp as
    {name, type: "number", value}; positional ["temperature"] also accepted;
    an unknown control name -> 102."""
    from seestar_controller.link.transport import RpcError

    result = transport.request("get_control_value", {"name": "temperature"})
    assert mock_scope.last_wire_params["get_control_value"] == {"name": "temperature"}
    assert result == {"name": "temperature", "type": "number", "value": 31.5}
    assert transport.request("get_control_value", ["temperature"])["value"] == 31.5
    with pytest.raises(RpcError) as e:
        transport.request("get_control_value", {"name": "gain"})
    assert e.value.reply.code == 102
    with pytest.raises(RpcError) as e:
        transport.request("get_control_value", {})
    assert e.value.reply.code == 102


def test_telemetry_setters_push_delta_events(transport, mock_scope):
    """set_pi_status / set_sensor_temperature / set_balance_angle update the
    served state and push the matching events — PiStatus carries only the
    changed members (sparse delta, like the firmware)."""
    import time

    events: dict[str, list] = {}
    for name in ("PiStatus", "Temperature", "BalanceSensor"):
        transport.add_event_handler(
            name, lambda e, n=name: events.setdefault(n, []).append(dict(e.payload))
        )
    mock_scope.set_pi_status(temp=50.0, battery_capacity=70)
    mock_scope.set_sensor_temperature(35.0)
    mock_scope.set_balance_angle(4.0)
    names = ("PiStatus", "Temperature", "BalanceSensor")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not all(events.get(n) for n in names):
        time.sleep(0.02)
    assert all(events.get(n) for n in names), f"missing events: {sorted(events)}"
    assert events["PiStatus"][-1]["temp"] == 50.0
    assert events["PiStatus"][-1]["battery_capacity"] == 70
    assert set(events["PiStatus"][-1]) == {"Event", "Timestamp", "temp", "battery_capacity"}
    assert events["Temperature"][-1]["value"] == 35.0
    assert events["BalanceSensor"][-1]["data"]["angle"] == 4.0
    # the served state reflects the updates
    assert (
        transport.request("get_device_state", {"keys": ["pi_status"]})["pi_status"]["temp"]
        == 50.0
    )
    assert transport.request("get_control_value", {"name": "temperature"})["value"] == 35.0
    balance = transport.request("get_device_state", {"keys": ["balance_sensor"]})
    assert balance["balance_sensor"]["data"]["angle"] == 4.0
    assert mock_scope.pi_status["battery_capacity"] == 70
    assert mock_scope.sensor_temperature == 35.0
    assert mock_scope.balance_angle == 4.0


def test_heater_power_value_round_trip(transport, mock_scope):
    """pi_output_set2 with a duty value round-trips through pi_output_get2
    (scope-telemetry ticket 01); a state-only set keeps the duty."""
    transport.request("pi_output_set2", {"heater": {"state": True, "value": 60}})
    assert mock_scope.last_wire_params["pi_output_set2"] == {
        "heater": {"state": True, "value": 60}
    }
    read = transport.request("pi_output_get2", "heater")
    assert read["state"] is True and read["value"] == 60.0 and read["is_pwm"] is True
    assert read["freq"] == 1000
    # a state-only set keeps the current duty
    transport.request("pi_output_set2", {"heater": {"state": False}})
    read = transport.request("pi_output_get2", "heater")
    assert read["state"] is False and read["value"] == 60.0
    # 0 duty with state off is accepted
    transport.request("pi_output_set2", {"heater": {"state": False, "value": 0}})
    assert transport.request("pi_output_get2", "heater")["value"] == 0.0
    # out-of-range duty while ON -> 204 (live-observed on fw 9.75)
    from seestar_controller.link.transport import RpcError

    with pytest.raises(RpcError) as e:
        transport.request("pi_output_set2", {"heater": {"state": True, "value": 101}})
    assert e.value.reply.code == 204
