"""Mock Scope: a test double speaking the real Seestar wire protocol.

Implements the Link's command channel (JSON-RPC-style messages on TCP
:4700 — requests with id/method/params, replies correlated by id, pushed
events, ``test_connection`` heartbeat) and the image sockets :4800 (tele)
and :4804 (wide) streaming binary frames. Message shapes follow the
open-source seestar_alp / seestarpy projects.

Firmware 9.75 requires the signed handshake, so the mock *verifies* the
client's PEM-signed handshake (``get_verify_str`` challenge ->
``verify_client`` with an RSA-SHA1 PKCS#1 v1.5 signature) against a public
key, and replies 9.75-style with a ``key_envelope`` result.

Beyond auth and heartbeat, the mock carries a device state (mode, current
target, stacking progress) and serves the device-level commands the facade
uses: ``get_scope_state``, ``scope_goto_target`` (simulated slew of
:attr:`MockScope.slew_duration` seconds, then a pushed ``ScopeGoto``
"complete" event and mode back to idle), ``scope_park`` (mode ->
parked, ``ScopePark`` event pushed, plus ``ScopeHome`` "working"/terminal
events after :attr:`MockScope.park_duration` — what planning mode waits on),
``pi_shutdown`` (acceptance reply ``result: 0, code: 0``, then all command
connections close and :attr:`MockScope.powered_off` is set; a second call
answers 268 — the device does NOT park itself), and stacking control:
``iscope_start_stacking`` (validates exposure/gain/mosaic ranges, mode ->
stacking, then pushes ``Stack`` progress events with frame count + elapsed
until stopped) and ``iscope_stop_stacking`` (mode -> idle, final ``Stack``
event). Invalid stacking params are rejected with a non-zero reply code.
On the fw 9.75 dialect the same operations are served under their 9.75
names: ``scope_goto`` takes POSITIONAL ``[ra, dec]`` (a dict is answered
code 0 but ignored — no slew — exactly like the real firmware), and
``iscope_get_app_state`` returns the live-probed ``View`` tree (``stage`` /
``target_name`` / ``target_ra_dec`` plus the stage child node; a coordinate
goto does not update ``target_name``).
Every stacked sub-frame and the final Stack are recorded in a frame store
(:meth:`MockScope.add_frame`, FITS bytes generated with astropy.io.fits and
a ``DATE-OBS`` header) and served over the wire — as ``list_frames`` /
``get_frame`` (FITS bytes base64-encoded) on the legacy dialect, or as
``get_albums`` + ``get_img_file_page_number`` / ``get_img_file_page_name``
with an emulated HTTP fetch (:meth:`MockScope.fetch_http`) on the fw 9.75
dialect — the frame-download RPCs the facade's
:meth:`~seestar_controller.link.device.Device.download_frames` uses.
The output ports and persistent settings are served in every dialect:
``pi_output_set2`` / ``pi_output_get2`` carry the dew-heater ("Anti-Dew")
port ``"heater"`` (``{"type", "state", "value", "is_pwm", "freq"}``; an
out-of-range duty with ``state: true`` fails 204, like the real firmware),
and ``set_setting`` / ``get_setting`` carry the ``heater_enable`` mirror —
the commands the facade's
:meth:`~seestar_controller.link.device.Device.set_dew_heater` /
:meth:`~seestar_controller.link.device.Device.heater_state` use. The
internal motorized filter wheel is served the same way in every dialect:
``set_wheel_position`` (POSITIONAL ``[slot]``; 0 dark, 1 IRCUT, 2 LP — the
reply only STARTS the asynchronous move, reported via pushed ``WheelMove``
"start"/"complete"/"fail" events), ``get_wheel_position`` (current slot,
-1 while moving, 318 when :attr:`wheel_available` is False),
``get_wheel_slot_name``, the ``set_setting {"stack_lenhance": bool}`` key
(true -> slot 2 LP, false -> slot 1 IRCUT, like the real firmware), and
``View.lp_filter`` in the fw 9.75 app-state tree follows the wheel slot.
``iscope_start_view`` / ``set_view_plan`` accept and record the per-target
``lp_filter`` flag (``iscope_start_view`` also moves the wheel, as the
firmware does at view start). A method listed in
:attr:`MockScope.rpc_fail_codes` is answered with the forced reply code
instead of being served (error-path test knob).

The physical telemetry is served the same way in every dialect
(scope-telemetry ticket 01): ``get_device_state`` with
``{"keys": ["pi_status", "balance_sensor"]}`` returns the SoC temp / battery
/ charging block and the IMU data block (``data.angle`` = tilt), and
``get_control_value {"name": "temperature"}`` returns the camera sensor
temp; the test knobs :meth:`MockScope.set_pi_status`,
:meth:`MockScope.set_sensor_temperature` and
:meth:`MockScope.set_balance_angle` update the state and push the matching
sparse-delta events (``PiStatus`` with only the changed members,
``Temperature``, ``BalanceSensor``) exactly like the firmware does.

Two firmware dialects are emulated (live-probed against the Seestar S50,
station mode, fw 9.75, 2026-11-20 — see :mod:`.compat`); the ``firmware=``
knob selects one: ``"legacy"`` (default; the fw 9.75 names answer code
103), ``"9.75"`` (the legacy names answer 103), or ``"both"`` (all served).

The image sockets stream the **Preview** (GLOSSARY): each accepted
connection gets a loop pushing synthetic frames at :attr:`frame_interval`
(:attr:`stream_fps`), capped by ``frame_count``. ``frame_format="raw"``
sends ``MOCKFRAME`` + counter payloads; ``frame_format="jpeg"`` sends a
JPEG-encoded RGB gradient with the frame counter in the blue channel (what
real hardware sends). ``chunk_size`` splits each frame into small TCP
segments (partial-frame reassembly tests), and :meth:`stop_streaming` /
:meth:`start_streaming` gate the push.

Resilience test hooks: :meth:`set_heartbeat_silent` stops answering
heartbeats (link loss via heartbeat timeout), and :meth:`drop_connections`
closes every command-channel socket without heartbeat (link loss via socket
EOF) — the client must detect the loss, reconnect with backoff, and re-run
the signed handshake.

NOTE: the wire contract was live-verified against a real Seestar S50
(station mode, firmware 9.75, 2026-11-20); this mock emulates both the
legacy and the fw 9.75 dialects of the probed contract. Only the 20-byte
frame framing and the synthetic payloads are exercised; real JPEGs from
hardware are unverified.

Run standalone: ``uv run python -m seestar_controller.link.mock_scope``
"""

from __future__ import annotations

import argparse
import base64
import copy
import io
import json
import logging
import math
import secrets
import select
import socket
import struct
import threading
import time
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
from PIL import Image

from . import auth, compat, frames, image, protocol, stacking

logger = logging.getLogger(__name__)

#: Magic prefix of the mock's synthetic image payloads (real scope: JPEG).
FRAME_MAGIC = b"MOCKFRAME"

#: Reply code used when a command arrives before the signed handshake.
NOT_VERIFIED_CODE = 401

#: RPC method names for the Scope's output ports and persistent settings.
#: These are unchanged across the firmware dialects (unlike the state /
#: goto / stacking names gated by ``firmware=``), so they are served in
#: every mode; spelled out here (mirroring
#: :mod:`seestar_controller.link.device`'s constants) so this module stays
#: import-cycle free.
OUTPUT_SET2_METHOD = "pi_output_set2"
OUTPUT_GET2_METHOD = "pi_output_get2"
SET_SETTING_METHOD = "set_setting"
GET_SETTING_METHOD = "get_setting"
#: The dew-heater ("Anti-Dew") output port name (on process type 2 firmware
#: redirects it to ``wide_heater`` — the mock serves only ``heater``).
HEATER_OUTPUT = "heater"
#: The persistent ``set_setting`` key mirroring the heater on/off state.
HEATER_ENABLE_SETTING = "heater_enable"
#: Reply code for a malformed output/setting request.
INVALID_PARAM_CODE = 102

#: RPCs of the physical telemetry (scope-telemetry ticket 01) — unchanged
#: across the firmware dialects, so served in every mode (like the
#: output/settings RPCs above); spelled out here so this module stays
#: import-cycle free.
#: ``get_device_state`` with ``{"keys": [...]}`` — ``["pi_status"]`` -> the
#: SoC temp / battery / charging block, ``["balance_sensor"]`` -> the IMU
#: data block (``data.angle`` = tilt).
GET_DEVICE_STATE_METHOD = "get_device_state"
#: ``get_control_value`` with ``{"name": "temperature"}`` -> the camera
#: (imager) sensor temperature.
GET_CONTROL_VALUE_METHOD = "get_control_value"
#: The camera control carrying the imager sensor temperature.
SENSOR_TEMPERATURE_CONTROL = "temperature"
#: Pushed sparse-delta event with the changed ``pi_status`` members.
PI_STATUS_EVENT = "PiStatus"
#: Pushed event with the camera sensor temperature (``value``).
TEMPERATURE_EVENT = "Temperature"
#: Pushed event with the balance/IMU ``data`` block.
BALANCE_SENSOR_EVENT = "BalanceSensor"

#: RPCs of the internal motorized filter wheel — unchanged across the
#: firmware dialects, so served in every mode (like the output/settings
#: RPCs above); spelled out here so this module stays import-cycle free.
SET_WHEEL_POSITION_METHOD = "set_wheel_position"
GET_WHEEL_POSITION_METHOD = "get_wheel_position"
GET_WHEEL_SLOT_NAME_METHOD = "get_wheel_slot_name"
#: View/plan start RPCs carrying the per-target ``lp_filter`` flag.
START_VIEW_METHOD = "iscope_start_view"
SET_VIEW_PLAN_METHOD = "set_view_plan"
#: The persistent ``set_setting`` key that moves the wheel (true -> LP).
STACK_LENHANCE_SETTING = "stack_lenhance"
#: Pushed event while the wheel moves (``state``: start/complete/fail).
WHEEL_MOVE_EVENT = "WheelMove"
#: The 3 wheel slots (spec R22a): 0 dark, 1 IRCUT (UV/IR-cut), 2 LP.
WHEEL_SLOTS = ("dark", "IRCUT", "LP")
#: Reply codes of the wheel handlers: 203 already moving, 318 no wheel,
#: 204 slot out of range, 107 malformed params.
WHEEL_MOVING_CODE = 203
NO_WHEEL_CODE = 318
WHEEL_OUT_OF_RANGE_CODE = compat.OUT_OF_LIMIT_CODE  # 204
WHEEL_MALFORMED_CODE = 107

#: RPC powering the mock Scope off (planning mode's end-of-plan power-off),
#: served in every dialect like ``scope_park`` (control-table method). The
#: reply ``result: 0, code: 0`` is acceptance only — right after it the mock
#: closes every command-channel connection (the device "is off"); a second
#: call is answered :data:`SHUTDOWN_BUSY_CODE` (268), like the real firmware.
PI_SHUTDOWN_METHOD = "pi_shutdown"
#: Reply code for a second ``pi_shutdown`` while the shutdown runs (268).
SHUTDOWN_BUSY_CODE = 268
#: Pushed event reporting the park/home movement after ``scope_park``
#: (``state`` "working" while folding, then "complete"/"fail" — the reply is
#: acceptance only).
SCOPE_HOME_EVENT = "ScopeHome"

#: RPC method names of the legacy (fw < 9.75) dialect.
LEGACY_METHODS = frozenset(
    {
        "get_scope_state",
        "scope_goto_target",
        "iscope_start_stacking",
        "iscope_stop_stacking",
        "list_frames",
        "get_frame",
    }
)
#: RPC method names of the fw 9.75 dialect.
METHODS_975 = frozenset(
    {
        compat.GET_APP_STATE_METHOD,
        compat.GOTO_METHOD_975,
        compat.START_STACK_METHOD_975,
        compat.STOP_STACK_METHOD_975,
        compat.GET_ALBUMS_METHOD,
        compat.PAGE_NUMBER_METHOD,
        compat.PAGE_NAME_METHOD,
    }
)
#: Valid values for the ``firmware=`` knob.
FIRMWARES = ("legacy", "9.75", "both")


def make_frame_payload(seq: int, size: int) -> bytes:
    """Deterministic synthetic payload for frame ``seq``."""
    payload = bytearray(FRAME_MAGIC + struct.pack(">I", seq))
    payload.extend(b"\x00" * max(0, size - len(payload)))
    return bytes(payload[:size])


def make_fits_bytes(
    *,
    when: datetime,
    exposure: float,
    gain: int,
    target: Mapping[str, Any] | None = None,
    seed: int = 0,
    size: tuple[int, int] = (16, 16),
) -> bytes:
    """Generate a small valid FITS file (astropy.io.fits) for one frame.

    The primary HDU carries a deterministic synthetic image (seeded by
    ``seed``) and the headers the metadata sidecar mirrors: ``DATE-OBS``
    (the observation time, ISO-8601 UTC), ``EXPTIME`` (sub-frame exposure in
    seconds), ``GAIN``, and ``OBJECT``/``RA``/``DEC`` when a target is set.
    """
    from astropy.io import fits as pyfits

    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    rng = np.random.default_rng(seed)
    data = rng.integers(100, 900, size=size).astype(np.int16)
    hdu = pyfits.PrimaryHDU(data=data)
    hdu.header["DATE-OBS"] = frames.iso_utc(when)
    hdu.header["EXPTIME"] = float(exposure)
    hdu.header["GAIN"] = int(gain)
    if target:
        if "name" in target:
            hdu.header["OBJECT"] = str(target["name"])
        if "ra" in target:
            hdu.header["RA"] = float(target["ra"])
        if "dec" in target:
            hdu.header["DEC"] = float(target["dec"])
    buf = io.BytesIO()
    pyfits.HDUList([hdu]).writeto(buf)
    return buf.getvalue()


def make_jpeg_payload(seq: int, width: int, height: int, quality: int = 95) -> bytes:
    """Synthetic JPEG Preview frame: an RGB gradient with the frame counter
    ``seq`` in the flat blue channel.

    The blue channel is a uniform field of ``seq % 256``, which survives
    lossy JPEG encoding within a couple of gray levels, so a decoder can
    recover the counter from the decoded image (see
    :func:`seestar_controller.link.preview.decode_payload`).
    """
    ramp_x = np.linspace(0, 255, width, dtype=np.uint8)
    ramp_y = np.linspace(0, 255, height, dtype=np.uint8)
    arr = np.empty((height, width, 3), dtype=np.uint8)
    arr[..., 0] = ramp_x[np.newaxis, :]
    arr[..., 1] = ramp_y[:, np.newaxis]
    arr[..., 2] = seq % 256
    buf = io.BytesIO()
    Image.fromarray(arr, "RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


class _CommandConnection:
    """One client on the command channel (:4700)."""

    def __init__(self, scope: MockScope, sock: socket.socket, address: Any) -> None:
        self.scope = scope
        self.sock = sock
        self.address = address
        self.challenge: str | None = None
        self.verified = False
        self.write_lock = threading.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        with self.write_lock:
            self.sock.sendall(protocol.encode_message(message))

    def reply(self, request_id: int, method: str, result: Any, code: int = 0) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "Timestamp": f"{time.time():.9f}",
                "method": method,
                "result": result,
                "code": code,
                "id": request_id,
            }
        )

    def handle(self, request: protocol.Request) -> None:
        method = request.method
        # Positional params (a JSON list, e.g. scope_goto [ra, dec]) are
        # wrapped so the mapping-based handlers keep working.
        raw_params = request.params
        self.scope.last_wire_params[method] = raw_params
        if isinstance(raw_params, Mapping):
            params = dict(raw_params)
        elif isinstance(raw_params, str):
            # a string selector (pi_output_get2 takes the port name as a
            # plain string param) — wrap it so mapping-based handlers work
            params = {"selector": raw_params}
        else:
            # positional params (a JSON list, e.g. scope_goto [ra, dec] or
            # set_wheel_position [2]) are wrapped so the mapping-based
            # handlers keep working; a bare scalar (set_wheel_position 2,
            # accepted by the firmware) wraps as a single arg
            if isinstance(raw_params, (list, tuple)):
                args = list(raw_params)
            elif raw_params is None:
                args = []
            else:
                args = [raw_params]
            params = {"args": args}

        delay = self.scope.reply_delay.get(method)
        if delay:
            time.sleep(delay)

        if method == auth.AUTH_CHALLENGE_METHOD:
            self.challenge = secrets.token_hex(24)
            self.reply(request.id, method, {"str": self.challenge})
            return

        if method == auth.AUTH_VERIFY_METHOD:
            sign = str(params.get("sign", ""))
            data = str(params.get("data", ""))
            ok = (
                self.scope.public_key is not None
                and data == self.challenge
                and auth.verify_challenge(self.scope.public_key, data, sign)
            )
            if ok:
                self.verified = True
                # Firmware 9.75 style: success signalled by code == 0 with a
                # key_envelope result instead of result == 0.
                self.reply(
                    request.id,
                    method,
                    {"key_envelope": {"alg": "RSA-OAEP", "wrapped": "mock"}},
                    code=0,
                )
            else:
                self.reply(request.id, method, {"error": "bad signature"}, code=-1)
            return

        if method == auth.AUTH_STATUS_METHOD:
            self.reply(request.id, method, self.verified)
            return

        if method == protocol.HEARTBEAT_METHOD:
            if self.scope.heartbeat_silent:
                # Simulate a scope that stopped answering heartbeats.
                return
            with self.scope._stats_lock:
                self.scope.heartbeat_count += 1
            self.reply(request.id, method, {"status": "ok"})
            return

        if method == "mock_push_event":
            self.scope.push_event(params)
            self.reply(request.id, method, {"pushed": True})
            return

        if method == "mock_fail":
            self.reply(request.id, method, {"error": "boom"}, code=500)
            return

        if self.scope.require_auth and not self.verified:
            self.reply(
                request.id, method, {"error": "not verified"}, code=NOT_VERIFIED_CODE
            )
            return

        handled, result, code = self.scope.handle_scope_command(method, params)
        if handled:
            self.reply(request.id, method, result, code=code)
            return

        self.reply(request.id, method, self.scope.canned_result(method, params))


class MockScope:
    """A stand-in Scope serving the wire protocol on :4700/:4800/:4804."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        command_port: int = 4700,
        tele_port: int = image.TELE_PORT,
        wide_port: int = image.WIDE_PORT,
        *,
        public_pem: bytes | None = None,
        require_auth: bool = True,
        frame_interval: float = 0.05,
        frame_count: int | None = None,
        frame_size: int = 1024,
        frame_format: str = "raw",
        chunk_size: int | None = None,
        tele_resolution: tuple[int, int] = (1920, 1080),
        wide_resolution: tuple[int, int] = (1280, 720),
        slew_duration: float = 0.5,
        firmware: str = "legacy",
    ) -> None:
        self.host = host
        if firmware not in FIRMWARES:
            raise ValueError(f"firmware must be one of {FIRMWARES}, got {firmware!r}")
        #: wire dialect served: "legacy" (fw < 9.75 names only), "9.75"
        #: (fw 9.75 names only), or "both" (all names served)
        self.firmware = firmware
        self._command_port = command_port
        self._tele_port = tele_port
        self._wide_port = wide_port
        self.public_key = auth.load_public_key(public_pem) if public_pem else None
        self.require_auth = require_auth
        self.frame_interval = frame_interval
        self.frame_count = frame_count
        self.frame_size = frame_size
        if frame_format not in ("raw", "jpeg"):
            raise ValueError(
                f"frame_format must be 'raw' or 'jpeg', got {frame_format!r}"
            )
        #: payload flavour of the streamed Preview frames: "raw" (MOCKFRAME
        #: + counter) or "jpeg" (JPEG gradient with counter, like real hw)
        self.frame_format = frame_format
        if chunk_size is not None and chunk_size <= 0:
            raise ValueError(f"chunk_size must be > 0 or None, got {chunk_size}")
        #: when set, each frame is sent in TCP segments of this many bytes
        #: (partial-frame reassembly test knob)
        self.chunk_size = chunk_size
        self.tele_resolution = tele_resolution
        self.wide_resolution = wide_resolution
        #: gate on the image-socket streaming loops (start/stop_streaming)
        self._stream_gate = threading.Event()
        self._stream_gate.set()
        #: simulated slew time in seconds for scope_goto_target (test knob)
        self.slew_duration = slew_duration
        #: simulated park/home time in seconds: ``scope_park`` pushes a
        #: ``ScopeHome`` "working" event immediately and the terminal event
        #: ("complete", or "fail" when :attr:`park_fail`) after this long
        #: (test knob)
        self.park_duration = 0.2
        #: when True the park's terminal ``ScopeHome`` event is "fail"
        #: (error-path test knob)
        self.park_fail = False
        #: set once ``pi_shutdown`` was accepted (a second call answers 268)
        self.shutdown_requested = False
        #: set once the "powered off" mock has closed all connections
        self.powered_off = False
        #: real seconds between pushed Stack progress events while stacking
        self.stack_event_interval = 0.2
        #: simulated elapsed time per stacked sub-frame (GLOSSARY: 10 s sub-frame)
        self.subframe_ms = 10000

        self.heartbeat_silent = False
        #: method -> seconds to sleep before replying (forces out-of-order replies)
        self.reply_delay: dict[str, float] = {}
        self.heartbeat_count = 0
        self._stats_lock = threading.Lock()
        self._listeners: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._clients: set[_CommandConnection] = set()
        self._clients_lock = threading.Lock()
        self._image_socks: set[socket.socket] = set()
        self._stopping = threading.Event()

        # -- device state (what get_scope_state reports) ----------------------
        self._scope_state_lock = threading.Lock()
        self._scope_state: dict[str, Any] = {
            "mode": "idle",
            "target": None,
            "target_name": None,
            "stacking": {"state": "idle", "lapse_ms": 0, "frames": 0},
        }
        #: fw 9.75 ``View.target_name`` — NOT updated by a coordinate
        #: ``scope_goto`` (live-observed on fw 9.75); set via
        #: :meth:`set_view_target_name`
        self.view_target_name: str | None = None
        #: last accepted goto target {"ra": ..., "dec": ...} (test hook)
        self.last_goto: dict[str, float] | None = None
        #: method -> the raw wire ``params`` of the last request (test hook:
        #: a list stays a list, e.g. ``scope_goto`` -> ``[ra, dec]``)
        self.last_wire_params: dict[str, Any] = {}
        #: last accepted stacking params (wire shape, test hook)
        self.last_stack_params: dict[str, Any] | None = None
        self._stack_stop = threading.Event()
        self._stack_thread: threading.Thread | None = None

        # -- outputs (pi_output_set2/get2) + persistent settings --------------
        self._heater_lock = threading.Lock()
        #: the dew-heater ("Anti-Dew") output port served by
        #: pi_output_set2 / pi_output_get2 — the live-probed read-back shape
        #: ``{"type": "other", "state": bool, "value": float,
        #:   "is_pwm": true, "freq": int}``; ``state`` is also the
        #: ``heater_enable`` persistent setting (single on/off source)
        self._heater: dict[str, Any] = {
            "type": "other",
            "state": False,
            "value": 0.0,
            "is_pwm": True,
            "freq": 1000,
        }
        #: persistent settings served by get_setting / written by set_setting
        self._settings: dict[str, Any] = {
            HEATER_ENABLE_SETTING: False,
            STACK_LENHANCE_SETTING: False,
        }
        #: method -> reply code to force instead of serving it (test knob
        #: for error paths, checked first in handle_scope_command)
        self.rpc_fail_codes: dict[str, int] = {}

        # -- physical telemetry (get_device_state / get_control_value / events)
        self._telemetry_lock = threading.Lock()
        #: the ``pi_status`` block served by ``get_device_state
        #: keys:["pi_status"]`` — SoC temp, battery %, battery temp,
        #: charging state (live-probed field set)
        self._pi_status: dict[str, Any] = {
            "temp": 42.5,
            "battery_capacity": 88,
            "battery_temp": 23,
            "charger_status": "Discharging",
            "charge_online": False,
            "is_typec_connected": False,
            "is_overtemp": False,
            "battery_overtemp": False,
            "battery_temp_type": "normal",
        }
        #: the balance/IMU sensor block served by ``get_device_state
        #: keys:["balance_sensor"]`` (``data.angle`` = tilt in degrees)
        self._balance_sensor: dict[str, Any] = {
            "data": {"x": 0.02, "y": -0.01, "z": 9.81, "direction": "level", "angle": 1.5}
        }
        #: the camera (imager) sensor temperature served by
        #: ``get_control_value {"name": "temperature"}``
        self._sensor_temp = 31.5

        # -- internal filter wheel ---------------------------------------------
        self._wheel_lock = threading.Lock()
        #: current wheel slot (0 dark, 1 IRCUT, 2 LP); while a move runs,
        #: get_wheel_position reports -1 (tracked via _wheel_moving)
        self._wheel_position = 1
        self._wheel_moving = False
        #: simulated wheel move time in seconds (test knob)
        self.wheel_move_duration = 0.2
        #: when False the wheel is absent/closed — get_wheel_position and
        #: the move RPCs answer 318 (test knob)
        self.wheel_available = True
        #: when True the next move ends with a WheelMove "fail" event and
        #: keeps the old slot (test knob)
        self.wheel_move_fail = False
        #: wheel slot names served by get_wheel_slot_name (spec R22a)
        self.wheel_slots: list[str] = list(WHEEL_SLOTS)
        #: last accepted set_view_plan params (wire shape, test hook)
        self.last_view_plan: dict[str, Any] | None = None

        # -- frame store (what list_frames / get_frame serve) -----------------
        self._frames_lock = threading.Lock()
        #: frame records in insertion order; each holds the FITS bytes under
        #: "fits" plus the public metadata fields (id/kind/time/epoch/...)
        self._frames: list[dict[str, Any]] = []
        self._frame_seq = 0
        #: fw 9.75 page-listing cursor: folder set by get_img_file_page_number
        self._page_dir: str | None = None
        #: whether the page-listing cursor was ever set (distinguishes "no
        #: cursor yet -> list the album root" from "cursor on an unknown
        #: dir -> 0 pages -> 204")
        self._page_cursor_set = False

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Bind the command and image sockets and start serving."""
        for port, handler in (
            (self._command_port, self._accept_command),
            (self._tele_port, lambda s, a: self._accept_image(s, a, self.tele_resolution)),
            (self._wide_port, lambda s, a: self._accept_image(s, a, self.wide_resolution)),
        ):
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((self.host, port))
            listener.listen(8)
            listener.settimeout(0.5)
            self._listeners.append(listener)
            thread = threading.Thread(
                target=self._accept_loop, args=(listener, handler), daemon=True
            )
            thread.start()
            self._threads.append(thread)
        logger.info(
            "mock scope listening on %s command=%s tele=%s wide=%s",
            self.host,
            self.command_port,
            self.tele_port,
            self.wide_port,
        )

    def stop(self) -> None:
        """Stop serving and close all sockets."""
        self._stopping.set()
        self._stack_stop.set()  # wake the stacking loop so it exits promptly
        for listener in self._listeners:
            try:
                listener.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.sock.close()
            except OSError:
                pass
        for sock in list(self._image_socks):
            try:
                sock.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=2.0)
        self._listeners.clear()
        self._threads.clear()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- bound ports ---------------------------------------------------------

    @property
    def command_port(self) -> int:
        return self._listeners[0].getsockname()[1] if self._listeners else self._command_port

    @property
    def tele_port(self) -> int:
        return self._listeners[1].getsockname()[1] if len(self._listeners) > 1 else self._tele_port

    @property
    def wide_port(self) -> int:
        return self._listeners[2].getsockname()[1] if len(self._listeners) > 2 else self._wide_port

    @property
    def client_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    # -- behaviour knobs -----------------------------------------------------

    def set_heartbeat_silent(self, silent: bool) -> None:
        """When silent, stop replying to ``test_connection`` (dropped heartbeat)."""
        self.heartbeat_silent = silent

    def drop_connections(self) -> None:
        """Test hook simulating link loss: close every connected command-channel
        socket abruptly — no heartbeat, no goodbye — so the client's reader
        sees a plain socket EOF (the immediate connection-loss signal).

        The handler threads clean up and forget the clients; a client that
        reconnects gets a fresh, unverified connection and must re-run the
        signed handshake.
        """
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.sock.close()
            except OSError:
                pass

    # -- preview streaming knobs -------------------------------------------------

    @property
    def streaming(self) -> bool:
        """True while the image sockets push Preview frames."""
        return self._stream_gate.is_set()

    def start_streaming(self) -> None:
        """Resume pushing Preview frames on the image sockets."""
        self._stream_gate.set()

    def stop_streaming(self) -> None:
        """Pause pushing Preview frames; connected image clients stay
        connected and simply receive nothing until :meth:`start_streaming`."""
        self._stream_gate.clear()

    @property
    def stream_fps(self) -> float:
        """The image sockets' streaming rate in frames per second."""
        return 1.0 / self.frame_interval if self.frame_interval > 0 else float("inf")

    @stream_fps.setter
    def stream_fps(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError(f"stream_fps must be > 0, got {fps}")
        self.frame_interval = 1.0 / fps

    def push_event(self, event: Mapping[str, Any]) -> None:
        """Push an event to every connected command-channel client."""
        message = {"Event": str(event.get("Event", "Mock")), "Timestamp": f"{time.time():.9f}"}
        message.update(event)
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.send(message)
            except OSError:
                pass

    def send_raw(self, data: bytes) -> None:
        """Write raw bytes to every connected command-channel client (test hook,
        e.g. to inject a malformed JSON line)."""
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            try:
                with client.write_lock:
                    client.sock.sendall(data)
            except OSError:
                pass

    def canned_result(self, method: str, params: Mapping[str, Any]) -> Any:
        """Canned results for well-known methods; echo otherwise."""
        canned = {
            "scope_get_equ_coord": {"ra": 17.093056, "dec": 34.349722},
            "get_view_state": {"state": "Idle", "mode": "star"},
        }
        if method in canned:
            return canned[method]
        return {"echo_method": method, "echo_params": dict(params)}

    # -- device state: get_scope_state / goto / park / stacking ---------------

    def scope_state(self) -> dict[str, Any]:
        """A deep copy of the mock Scope's current state (mode/target/stacking)."""
        with self._scope_state_lock:
            return copy.deepcopy(self._scope_state)

    def set_stacking_progress(
        self, state: str, *, lapse_ms: int = 0, frames: int = 0
    ) -> None:
        """Test knob: set the stacking progress reported by ``get_scope_state``."""
        with self._scope_state_lock:
            self._scope_state["stacking"] = {
                "state": state,
                "lapse_ms": lapse_ms,
                "frames": frames,
            }

    def set_view_target_name(self, name: str | None) -> None:
        """Test knob: set the fw 9.75 ``View.target_name`` (and the legacy
        ``get_scope_state`` ``target_name``).

        A coordinate ``scope_goto`` / ``scope_goto_target`` does NOT change
        it on fw 9.75 (live-observed: after a coordinate goto the scope kept
        naming sub-frames after the previous target), which is exactly the
        stale-name situation the facade's last-goto fallback handles.
        """
        self.view_target_name = name
        with self._scope_state_lock:
            self._scope_state["target_name"] = name

    # -- physical telemetry knobs (scope-telemetry ticket 01) -------------------

    @property
    def pi_status(self) -> dict[str, Any]:
        """A copy of the ``pi_status`` block served by ``get_device_state``."""
        with self._telemetry_lock:
            return dict(self._pi_status)

    @property
    def sensor_temperature(self) -> float:
        """The camera sensor temperature served by ``get_control_value``."""
        with self._telemetry_lock:
            return self._sensor_temp

    @property
    def balance_angle(self) -> float:
        """The tilt angle served in ``balance_sensor.data.angle``."""
        with self._telemetry_lock:
            return float(self._balance_sensor["data"]["angle"])

    def set_pi_status(self, **changes: Any) -> None:
        """Test knob: update the ``pi_status`` block and push a sparse
        ``PiStatus`` delta event carrying only the changed members (the
        firmware emits ``temp`` when it moves > 1 °C, etc.)."""
        with self._telemetry_lock:
            self._pi_status.update(changes)
            delta = dict(changes)
        if delta:
            self.push_event({"Event": PI_STATUS_EVENT, **delta})

    def set_sensor_temperature(self, value: float) -> None:
        """Test knob: set the camera sensor temperature and push the
        ``Temperature`` event (``{"Event": "Temperature", "value": …}``,
        re-broadcast from the guider like the real firmware)."""
        with self._telemetry_lock:
            self._sensor_temp = float(value)
        self.push_event({"Event": TEMPERATURE_EVENT, "value": float(value)})

    def set_balance_angle(self, angle: float) -> None:
        """Test knob: set the tilt angle and push the ``BalanceSensor``
        event with the full IMU ``data`` block."""
        with self._telemetry_lock:
            self._balance_sensor["data"]["angle"] = float(angle)
            data = dict(self._balance_sensor["data"])
        self.push_event({"Event": BALANCE_SENSOR_EVENT, "data": data})

    def _handle_get_device_state(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """``get_device_state``: with ``{"keys": [...]}`` (or positional
        ``["pi_status", …]``) the result carries exactly the requested
        blocks — ``"pi_status"`` (SoC temp / battery / charging),
        ``"balance_sensor"`` (IMU data incl. ``data.angle``),
        ``"compass_sensor"``; unknown keys are ignored. Without keys the
        legacy info dict (``mode`` / ``fw_version`` / ``battery_capacity`` /
        ``is_verified``) plus the telemetry blocks is served."""
        keys = params.get("keys") if isinstance(params, Mapping) else None
        if keys is None and isinstance(params.get("args"), (list, tuple)):
            keys = params["args"]  # positional keys list also accepted
        if not keys:
            with self._telemetry_lock:
                return (
                    True,
                    {
                        "mode": "idle",
                        "fw_version": "9.75",
                        "battery_capacity": self._pi_status["battery_capacity"],
                        "is_verified": True,
                        "pi_status": dict(self._pi_status),
                        "balance_sensor": copy.deepcopy(self._balance_sensor),
                    },
                    0,
                )
        result: dict[str, Any] = {}
        with self._telemetry_lock:
            for key in keys:
                if key == "pi_status":
                    result["pi_status"] = dict(self._pi_status)
                elif key == "balance_sensor":
                    result["balance_sensor"] = copy.deepcopy(self._balance_sensor)
                elif key == "compass_sensor":
                    result["compass_sensor"] = {
                        "data": {"direction": "N", "angle": 0.0}
                    }
                # unknown keys are ignored (like the firmware)
        return True, result, 0

    def _handle_get_control_value(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """``get_control_value``: ``{"name": "temperature"}`` (or positional
        ``["temperature"]``) -> ``{"name": "temperature", "type": "number",
        "value": <camera sensor temp>}``; an unknown control name -> 102."""
        name = params.get("name") if isinstance(params, Mapping) else None
        if name is None:
            args = params.get("args")
            if isinstance(args, (list, tuple)) and args:
                name = args[0]
        if name is None:
            return True, {"error": "expected a control name"}, INVALID_PARAM_CODE
        if name != SENSOR_TEMPERATURE_CONTROL:
            return True, {"error": f"unknown control {name!r}"}, INVALID_PARAM_CODE
        with self._telemetry_lock:
            value = self._sensor_temp
        return True, {"name": name, "type": "number", "value": value}, 0

    def begin_goto(self, ra: float, dec: float, name: str | None = None) -> None:
        """Start a simulated slew to (ra, dec).

        Mode goes to ``slewing`` immediately and a ``ScopeGoto`` "slewing"
        event is pushed; after :attr:`slew_duration` seconds the mode goes
        back to ``idle`` and a ``ScopeGoto`` "complete" event is pushed.

        ``name`` is the target's display name when the goto carried one
        (``scope_goto_target {"ra", "dec", "name"}``): the target — and the
        frames stacked on it — is then named after it. A coordinate goto
        without a name leaves ``target_name`` untouched (live-observed on
        fw 9.75).
        """
        with self._scope_state_lock:
            self._scope_state["mode"] = "slewing"
            target: dict[str, Any] = {"ra": ra, "dec": dec}
            if name is not None:
                target["name"] = name
                self._scope_state["target_name"] = name
            self._scope_state["target"] = target
            self.last_goto = {"ra": ra, "dec": dec}
        self.push_event({"Event": "ScopeGoto", "state": "slewing", "ra": ra, "dec": dec})
        thread = threading.Thread(
            target=self._slew, args=(ra, dec), name="mock-slew", daemon=True
        )
        self._threads.append(thread)
        thread.start()

    def _slew(self, ra: float, dec: float) -> None:
        time.sleep(self.slew_duration)
        if self._stopping.is_set():
            return
        with self._scope_state_lock:
            if self._scope_state["mode"] == "slewing":
                self._scope_state["mode"] = "idle"
        self.push_event(
            {"Event": "ScopeGoto", "state": "complete", "ra": ra, "dec": dec}
        )

    def park(self) -> None:
        """Park the mock Scope: mode -> ``parked``, ``ScopePark`` event pushed,
        plus the ``ScopeHome`` movement events (planning mode waits on them):
        "working" immediately, the terminal event ("complete", or "fail" when
        :attr:`park_fail`) after :attr:`park_duration` seconds."""
        with self._scope_state_lock:
            self._scope_state["mode"] = "parked"
        self.push_event({"Event": "ScopePark", "state": "parked"})
        self.push_event({"Event": SCOPE_HOME_EVENT, "state": "working"})
        thread = threading.Thread(target=self._home, name="mock-home", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _home(self) -> None:
        """Push the terminal ``ScopeHome`` event after :attr:`park_duration`."""
        time.sleep(self.park_duration)
        if self._stopping.is_set():
            return
        state = "fail" if self.park_fail else "complete"
        self.push_event({"Event": SCOPE_HOME_EVENT, "state": state})

    def request_shutdown(self) -> None:
        """Accept a ``pi_shutdown``: schedule the "power off" — after a short
        grace (so the acceptance reply lands first) close every command
        connection and mark :attr:`powered_off`."""
        self.shutdown_requested = True

        def power_off() -> None:
            time.sleep(0.05)
            if self._stopping.is_set():
                return
            self.powered_off = True
            self.drop_connections()

        thread = threading.Thread(target=power_off, name="mock-power-off", daemon=True)
        self._threads.append(thread)
        thread.start()

    def start_stacking(
        self, exposure: float, gain: int, mosaic: Any = False
    ) -> dict[str, Any]:
        """Begin stacking a Stack: validate params, mode -> ``stacking``, and
        start pushing ``Stack`` progress events (frame count + elapsed).

        ``exposure`` is the sub-frame exposure in seconds; ``mosaic`` is a
        bool or a ``(pan, tilt)`` framing in degrees (see
        :func:`seestar_controller.link.stacking.stack_request_params`).
        Raises ``ValueError`` on out-of-range params or when already
        stacking. Returns the accepted wire params.
        """
        params = stacking.stack_request_params(exposure, gain, mosaic)
        with self._scope_state_lock:
            if self._scope_state["mode"] == "stacking":
                raise ValueError("already stacking")
            self._scope_state["mode"] = "stacking"
            self._scope_state["stacking"] = {
                "state": "working",
                "lapse_ms": 0,
                "frames": 0,
            }
            self.last_stack_params = dict(params)
        self._stack_stop.clear()
        thread = threading.Thread(
            target=self._stack_loop, name="mock-stack", daemon=True
        )
        self._stack_thread = thread
        self._threads.append(thread)
        thread.start()
        # initial progress event: stacking has begun, no sub-frame yet
        self.push_event(
            {"Event": stacking.STACK_EVENT, "state": "working", "lapse_ms": 0, "frames": 0}
        )
        return dict(params)

    def _stack_loop(self) -> None:
        """Push a ``Stack`` progress event per simulated stacked sub-frame."""
        while True:
            self._stack_stop.wait(self.stack_event_interval)
            with self._scope_state_lock:
                if self._stack_stop.is_set() or self._stopping.is_set():
                    return
                progress = self._scope_state["stacking"]
                progress["frames"] += 1
                progress["lapse_ms"] += self.subframe_ms
                frames = progress["frames"]
                lapse_ms = progress["lapse_ms"]
            # every stacked sub-frame lands in the frame store (downloadable)
            self._record_stacked_subframe()
            self.push_event(
                {
                    "Event": stacking.STACK_EVENT,
                    "state": "working",
                    "lapse_ms": lapse_ms,
                    "frames": frames,
                }
            )

    def stop_stacking(self) -> dict[str, Any]:
        """Stop the current Stack: mode -> ``idle``, final ``Stack`` event.

        Raises ``ValueError`` when not stacking. Returns the final progress
        (mode, state, frames, lapse_ms).
        """
        self._stack_stop.set()
        thread = self._stack_thread
        if (
            thread is not None
            and thread is not threading.current_thread()
            and thread.is_alive()
        ):
            thread.join(timeout=2.0)
        with self._scope_state_lock:
            if self._scope_state["mode"] != "stacking":
                raise ValueError("not stacking")
            self._scope_state["mode"] = "idle"
            self._scope_state["stacking"]["state"] = "idle"
            final = dict(self._scope_state["stacking"])
        # stopping the Stack produces the downloadable Stack FITS
        stack_params = self.last_stack_params or {}
        self.add_frame(
            frames.KIND_STACK,
            exposure=final["lapse_ms"] / 1000.0,
            gain=int(stack_params.get("gain", 0) or 0),
        )
        self.push_event(
            {
                "Event": stacking.STACK_EVENT,
                "state": "idle",
                "lapse_ms": final["lapse_ms"],
                "frames": final["frames"],
            }
        )
        return {
            "mode": "idle",
            "state": final["state"],
            "lapse_ms": final["lapse_ms"],
            "frames": final["frames"],
        }

    # -- outputs (pi_output_set2/get2) + persistent settings ------------------

    def _handle_output_set2(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``pi_output_set2 {"heater": {"state": bool, "value"?, "freq"?}}`` —
        switch the dew-heater ("Anti-Dew") output port.

        ``state`` (bool) is required; ``value`` is the duty percent (0-100)
        and ``freq`` the PWM Hz — both optional, a state-only set keeps the
        current duty. An out-of-range ``value`` with ``state: true`` fails
        204 (live-observed on fw 9.75); malformed params -> 102, unknown
        output port -> 102. The on/off is also stored as the
        ``heater_enable`` persistent setting (the phone app writes both
        ``pi_output_set2`` and ``set_setting``; the mock keeps one source).
        """
        if not isinstance(params, Mapping) or HEATER_OUTPUT not in params:
            return (
                True,
                {"error": f"expected a single {HEATER_OUTPUT!r} output, got {dict(params)!r}"},
                INVALID_PARAM_CODE,
            )
        spec = params[HEATER_OUTPUT]
        if not isinstance(spec, Mapping):
            return True, {"error": f"{HEATER_OUTPUT} spec must be an object"}, INVALID_PARAM_CODE
        state = spec.get("state")
        if not isinstance(state, bool):
            return (
                True,
                {"error": f"{HEATER_OUTPUT}.state must be a bool, got {state!r}"},
                INVALID_PARAM_CODE,
            )
        value = spec.get("value")
        if value is not None:
            try:
                value_f = float(value)
            except (TypeError, ValueError):
                return True, {"error": f"{HEATER_OUTPUT}.value must be a number"}, INVALID_PARAM_CODE
            if state and not 0.0 <= value_f <= 100.0:
                # live-observed: out-of-range duty with state:true fails 204
                return True, {"error": f"{HEATER_OUTPUT}.value out of range: {value_f}"}, compat.OUT_OF_LIMIT_CODE
        freq = spec.get("freq")
        if freq is not None:
            try:
                freq = int(freq)
            except (TypeError, ValueError):
                return True, {"error": f"{HEATER_OUTPUT}.freq must be an int"}, INVALID_PARAM_CODE
        with self._heater_lock:
            if value is not None:
                self._heater["value"] = value_f
            if freq is not None:
                self._heater["freq"] = freq
            self._heater["state"] = state
            self._heater["is_pwm"] = True  # forced true for the heater
            self._settings[HEATER_ENABLE_SETTING] = state
            result = dict(self._heater)
        return True, result, 0

    def _handle_output_get2(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``pi_output_get2``: with the string selector ``"heater"`` the
        result is that port's dict ``{"type", "state", "value", "is_pwm",
        "freq"}``; with no selector the result is ALL ports as an array.
        An unknown selector -> 102."""
        selector = params.get("selector") if isinstance(params, Mapping) else None
        if selector is None:
            with self._heater_lock:
                return True, [dict(self._heater)], 0
        if selector != HEATER_OUTPUT:
            return True, {"error": f"unknown output {selector!r}"}, INVALID_PARAM_CODE
        with self._heater_lock:
            return True, dict(self._heater), 0

    def _handle_set_setting(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``set_setting``: persistent settings; ``{"heater_enable": bool}``
        mirrors the dew-heater on/off (what the phone app's toggle shows)
        and ``{"stack_lenhance": bool}`` moves the filter wheel (true ->
        slot 2 "LP", false -> slot 1 "IRCUT", like the real firmware: the
        move is asynchronous, reported via ``WheelMove`` events; 203 while
        already moving, 318 without a wheel, 107 on a non-bool value).
        Other keys are stored and echoed by ``get_setting``."""
        if not isinstance(params, Mapping):
            return True, {"error": "expected object params"}, INVALID_PARAM_CODE
        if HEATER_ENABLE_SETTING in params and not isinstance(params[HEATER_ENABLE_SETTING], bool):
            return (
                True,
                {"error": f"{HEATER_ENABLE_SETTING} must be a bool"},
                INVALID_PARAM_CODE,
            )
        if STACK_LENHANCE_SETTING in params:
            raw = params[STACK_LENHANCE_SETTING]
            if isinstance(raw, bool):
                lp = raw
            elif isinstance(raw, int):
                lp = bool(raw)
            else:
                return (
                    True,
                    {"error": f"{STACK_LENHANCE_SETTING} must be a bool, got {raw!r}"},
                    WHEEL_MALFORMED_CODE,
                )
            handled, result, code = self._wheel_move_to(2 if lp else 1)
            if code != 0:
                return handled, result, code
            with self._heater_lock:
                self._settings[STACK_LENHANCE_SETTING] = lp
            return True, 0, 0
        with self._heater_lock:
            self._settings.update(dict(params))
            if HEATER_ENABLE_SETTING in params:
                self._heater["state"] = bool(params[HEATER_ENABLE_SETTING])
        return True, 0, 0

    def _handle_get_setting(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``get_setting``: the persistent settings, incl. ``heater_enable``
        (the real scope returns it only when the heater GPIO read succeeds;
        the mock always does) and ``stack_lenhance`` — derived from the
        wheel position on the real firmware, so the mock derives it too."""
        with self._wheel_lock:
            lp_on = self._wheel_position == 2
        with self._heater_lock:
            settings = dict(self._settings)
            settings[STACK_LENHANCE_SETTING] = lp_on
            return True, settings, 0

    # -- internal filter wheel ---------------------------------------------------

    def _wheel_move_to(self, slot: int) -> tuple[bool, Any, int]:
        """Start an asynchronous wheel move to ``slot``.

        203 when a move is already running, 318 when the wheel is
        unavailable (:attr:`wheel_available` False). The reply (code 0)
        only means the move STARTED — completion is pushed as ``WheelMove``
        events ("start", then "complete"/"fail" with the position), and
        ``get_wheel_position`` reports -1 while moving."""
        with self._wheel_lock:
            if not self.wheel_available:
                return True, {"error": "no filter wheel"}, NO_WHEEL_CODE
            if self._wheel_moving:
                return True, {"error": "wheel is already moving"}, WHEEL_MOVING_CODE
            self._wheel_moving = True
        self.push_event({"Event": WHEEL_MOVE_EVENT, "state": "start", "position": slot})
        thread = threading.Thread(
            target=self._wheel_move_worker, args=(slot,), name="mock-wheel", daemon=True
        )
        self._threads.append(thread)
        thread.start()
        return True, 0, 0

    def _wheel_move_worker(self, slot: int) -> None:
        """Finish a wheel move after :attr:`wheel_move_duration` seconds:
        land on ``slot`` and push ``WheelMove`` "complete" (or "fail" when
        the :attr:`wheel_move_fail` knob is set, keeping the old slot)."""
        time.sleep(self.wheel_move_duration)
        if self._stopping.is_set():
            return
        fail = self.wheel_move_fail
        self.wheel_move_fail = False
        with self._wheel_lock:
            self._wheel_moving = False
            if not fail:
                self._wheel_position = slot
            position = self._wheel_position
            lp_on = position == 2
        with self._heater_lock:
            self._settings[STACK_LENHANCE_SETTING] = lp_on
        if fail:
            self.push_event(
                {"Event": WHEEL_MOVE_EVENT, "state": "fail", "position": slot}
            )
        else:
            self.push_event(
                {"Event": WHEEL_MOVE_EVENT, "state": "complete", "position": position}
            )

    def _handle_set_wheel_position(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """``set_wheel_position``: POSITIONAL ``[slot]`` (a bare int is also
        accepted by the firmware; on fw >= 2706 a trailing ``"verify"`` is
        allowed). Slot outside 0..2 -> 204, malformed -> 107, already
        moving -> 203, no wheel -> 318. The reply only starts the move."""
        args = params.get("args", [])
        if (
            not isinstance(args, (list, tuple))
            or not args
            or len(args) > 2
            or (len(args) == 2 and args[1] != "verify")
        ):
            return (
                True,
                {"error": f"expected [slot] or [slot, 'verify'], got {args!r}"},
                WHEEL_MALFORMED_CODE,
            )
        raw = args[0]
        if isinstance(raw, bool) or not isinstance(raw, int):
            return True, {"error": f"slot must be an int, got {raw!r}"}, WHEEL_MALFORMED_CODE
        if not 0 <= raw < len(self.wheel_slots):
            return True, {"error": f"slot out of range: {raw}"}, WHEEL_OUT_OF_RANGE_CODE
        return self._wheel_move_to(raw)

    def _handle_get_wheel_position(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """``get_wheel_position`` -> the current slot; -1 while moving;
        318 when the wheel is unavailable."""
        with self._wheel_lock:
            if not self.wheel_available:
                return True, {"error": "no filter wheel"}, NO_WHEEL_CODE
            return True, (-1 if self._wheel_moving else self._wheel_position), 0

    def _handle_get_wheel_slot_name(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """``get_wheel_slot_name`` -> the slot names (``["dark","IRCUT","LP"]``)."""
        with self._wheel_lock:
            return True, list(self.wheel_slots), 0

    def _handle_start_view(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``iscope_start_view``: ``{"mode": ..., "lp_filter": bool, ...}``.

        When ``lp_filter`` is present the firmware moves the wheel at view
        start (true -> slot 2 "LP", false -> slot 1 "IRCUT"), so the mock
        does too (asynchronous, via ``WheelMove`` events). A non-bool
        ``lp_filter`` -> 107."""
        if not isinstance(params, Mapping):
            return True, {"error": "expected object params"}, INVALID_PARAM_CODE
        if "lp_filter" in params:
            raw = params["lp_filter"]
            if isinstance(raw, bool):
                lp = raw
            elif isinstance(raw, int):
                lp = bool(raw)
            else:
                return (
                    True,
                    {"error": f"lp_filter must be a bool, got {raw!r}"},
                    WHEEL_MALFORMED_CODE,
                )
            handled, result, code = self._wheel_move_to(2 if lp else 1)
            if code != 0:
                return handled, result, code
        return True, 0, 0

    def _handle_set_view_plan(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """``set_view_plan``: ``{"plan_name": str, "list": [{...target...}]}``
        — each target may carry ``lp_filter`` (after the target's goto the
        firmware moves the wheel to slot 2 when true; the mock records the
        plan in :attr:`last_view_plan`). Malformed -> 107."""
        if not isinstance(params, Mapping) or not isinstance(params.get("list"), list):
            return (
                True,
                {"error": "expected {'plan_name': str, 'list': [...]}, got "
                 f"{dict(params) if isinstance(params, Mapping) else params!r}"},
                WHEEL_MALFORMED_CODE,
            )
        for entry in params["list"]:
            if not isinstance(entry, Mapping):
                return (
                    True,
                    {"error": f"plan target must be an object, got {entry!r}"},
                    WHEEL_MALFORMED_CODE,
                )
        self.last_view_plan = copy.deepcopy(dict(params))
        return True, 0, 0

    # -- frame store: add_frame / list_frames / get_frame ---------------------

    @staticmethod
    def _public_frame_record(record: Mapping[str, Any]) -> dict[str, Any]:
        """A frame record without the raw FITS bytes or the fw 9.75 album
        placement fields (for list_frames / get_albums)."""
        return {
            key: value
            for key, value in record.items()
            if key not in ("fits", "folder", "filename", "remote_path")
        }

    def add_frame(
        self,
        kind: str,
        *,
        exposure: float = 10.0,
        gain: int = 80,
        target: Mapping[str, Any] | None = None,
        when: datetime | None = None,
    ) -> dict[str, Any]:
        """Record one frame (sub-frame or Stack) in the frame store and
        return its public record (no FITS bytes).

        ``kind`` is "sub" or "stack"; ``exposure`` is the sub-frame exposure
        in seconds, ``gain`` the sensor gain. ``target`` defaults to the
        Scope's current target; ``when`` defaults to now (UTC). The FITS
        bytes are generated with astropy (:func:`make_fits_bytes`) with a
        ``DATE-OBS`` header. Test knob — also called automatically for every
        stacked sub-frame and for the final Stack when stacking stops.

        The record also carries the fw 9.75 album placement: ``folder``
        (``<target>_sub`` for sub-frames, the plain target name for stacks),
        ``filename`` (``Light_<target>_<exp>s_<yyyymmdd>-<hhmmss>.fit`` /
        ``Stacked_<n>_...``) and ``remote_path`` (``MyWorks/<folder>/<file>``).
        """
        kind = frames.normalize_kind(kind)
        if when is None:
            when = datetime.now(UTC)
        elif when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        if target is None:
            with self._scope_state_lock:
                target = copy.deepcopy(self._scope_state["target"])
        with self._frames_lock:
            self._frame_seq += 1
            seq = self._frame_seq
            frame_id = f"{kind}-{seq:04d}"
            fits_bytes = make_fits_bytes(
                when=when, exposure=exposure, gain=gain, target=target, seed=seq
            )
            base = str(target.get("name")) if target and target.get("name") else "Unknown"
            folder = base + frames.SUB_FOLDER_SUFFIX if kind == frames.KIND_SUB else base
            stamp = when.strftime("%Y%m%d-%H%M%S")
            if kind == frames.KIND_SUB:
                filename = f"Light_{base}_{exposure:g}s_{stamp}.fit"
            else:
                filename = f"Stacked_{seq}_{base}_{exposure:g}s_{stamp}.fit"
            record = {
                "id": frame_id,
                "kind": kind,
                "time": frames.iso_utc(when),
                "epoch": when.timestamp(),
                "exposure": float(exposure),
                "gain": int(gain),
                "target": copy.deepcopy(target) if target is not None else None,
                "size": len(fits_bytes),
                "fits": fits_bytes,
                "folder": folder,
                "filename": filename,
                "remote_path": f"{frames.ROOT_DIR}/{folder}/{filename}",
            }
            self._frames.append(record)
            return self._public_frame_record(record)

    def list_frames(
        self, kind: str | None = None, since: Any = None
    ) -> list[dict[str, Any]]:
        """Public frame records (no FITS bytes), sorted by time.

        ``kind`` filters to "sub"/"stack" (None = all kinds); ``since``
        (epoch seconds) keeps only frames taken at/after that time.
        Raises ``ValueError`` on a bad kind or since.
        """
        if kind is not None:
            kind = frames.normalize_kind(kind)
        if since is not None:
            try:
                since = float(since)
            except (TypeError, ValueError):
                raise ValueError(f"since must be epoch seconds, got {since!r}") from None
        with self._frames_lock:
            records = [self._public_frame_record(r) for r in self._frames]
        records.sort(key=lambda r: (r["epoch"], r["id"]))
        if kind is not None:
            records = [r for r in records if r["kind"] == kind]
        if since is not None:
            records = [r for r in records if r["epoch"] >= since]
        return records

    def get_frame(self, frame_id: Any) -> dict[str, Any]:
        """One frame record *with* the FITS bytes under ``"fits"``.

        Raises ``KeyError`` for an unknown id.
        """
        with self._frames_lock:
            for record in self._frames:
                if record["id"] == str(frame_id):
                    return dict(record)
        raise KeyError(f"unknown frame id {frame_id!r}")

    def fetch_http(
        self, url: str, timeout: float = frames.DEFAULT_FETCH_TIMEOUT
    ) -> bytes:
        """Emulated fw 9.75 HTTP frame download: ``GET http://<host>/<path>``.

        ``url`` is the URL :func:`seestar_controller.link.frames.http_frame_url`
        built and ``timeout`` the per-request timeout the client forwarded
        (accepted and ignored — the frame store is in memory); the path after
        the host must be a stored frame's ``remote_path``
        (``MyWorks/<folder>/<filename>``). Returns the FITS bytes; raises
        ``FileNotFoundError`` for anything else (the real scope answers 404).
        """
        path = urllib.parse.urlsplit(url).path.lstrip("/")
        path = urllib.parse.unquote(path)
        with self._frames_lock:
            for record in self._frames:
                if record.get("remote_path") == path:
                    return record["fits"]
        raise FileNotFoundError(f"no such remote file: {path!r}")

    # -- fw 9.75 dialect: app state / goto / stack / albums -------------------

    def app_state_tree(self) -> dict[str, Any]:
        """The fw 9.75 ``iscope_get_app_state`` function tree, derived from
        the mock's device state.

        Live-probed shape (Seestar S50, station mode, fw 9.75, polled
        read-only on 192.168.87.185:4700, 2026-11-20): the ``View`` node
        carries ``state``/``mode``/``stage``/``target_name``/
        ``target_ra_dec: [ra_hours, dec_deg]`` plus a child node named after
        the stage — ``ContinuousExposure`` for a plain live view,
        ``AutoGoto`` while slewing, ``Stack`` (``state``, ``lapse_ms``,
        ``stacked_frame``, ``dropped_frame``) while stacking; ``stage`` is
        ``"Park"`` when parked. A coordinate ``scope_goto`` does NOT update
        ``target_name`` on fw 9.75 (live-observed), so the name comes from
        the :meth:`set_view_target_name` knob and survives gotos.
        """
        state = self.scope_state()
        tree: dict[str, Any] = {
            "FocuserMove": {"state": "complete", "lapse_ms": 0, "position": 1571},
            "ViewPlan": {
                "Event": "ViewPlan",
                "state": "cancel",
                "lapse_ms": 0,
                "plan": {"plan_name": "", "list": []},
            },
        }
        mode = state["mode"]
        target = state["target"]
        if mode in ("slewing", "stacking", "parked") or target:
            with self._wheel_lock:
                lp_on = self._wheel_position == 2
            view: dict[str, Any] = {
                "state": "working" if mode in ("slewing", "stacking") else "idle",
                "mode": "star",
                "cam_id": 0,
                "lp_filter": lp_on,
                "gain": 0,
                "lapse_ms": 0,
                "route": [],
            }
            if mode == "parked":
                view["stage"] = "Park"
            elif mode == "slewing":
                view["stage"] = "AutoGoto"
                view["AutoGoto"] = {"state": "working", "lapse_ms": 0, "route": []}
            elif mode == "stacking":
                view["stage"] = "Stack"
            else:
                view["stage"] = "ContinuousExposure"
                view["ContinuousExposure"] = {
                    "state": "working",
                    "lapse_ms": 0,
                    "fps": 2.0,
                }
            if target:
                view["target_ra_dec"] = [float(target["ra"]), float(target["dec"])]
            if self.view_target_name:
                view["target_name"] = self.view_target_name
            if mode == "stacking":
                stacking = state["stacking"]
                view["Stack"] = {
                    "state": stacking["state"],
                    "lapse_ms": stacking["lapse_ms"],
                    "stacked_frame": stacking["frames"],
                    "dropped_frame": 0,
                }
            tree["View"] = view
        return tree

    def _handle_scope_goto_975(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """fw 9.75 ``scope_goto``: POSITIONAL params ``[ra, dec]`` (seestarpy
        ``raw.scope_goto`` sends ``'params': [ra, dec]``; the transport passes
        the list through as a JSON array, which the mock unwraps into
        ``{"args": [ra, dec]}``). A dict ``{"ra", "dec"}`` is *silently
        ignored* by fw 9.75 — code 0, but NO slew (live-observed on the S50:
        the desktop goto "succeeded" while the scope never moved). Wrong
        types in the list -> 108, out of range -> 207 (no motion either way).
        """
        if "args" in params and isinstance(params["args"], (list, tuple)):
            args = list(params["args"])
            if len(args) != 2:
                return True, {"error": "expected [ra, dec]"}, 108
            ra_raw, dec_raw = args
        else:
            # dict params: fw 9.75 answers code 0 but ignores them (no slew)
            return True, 0, 0
        try:
            ra, dec = float(ra_raw), float(dec_raw)
        except (TypeError, ValueError):
            return True, {"error": "expected float param"}, 108
        if not (0.0 <= ra < 24.0 and -90.0 <= dec <= 90.0):
            return True, {"error": "fail to operate"}, 207
        self.begin_goto(ra, dec)
        return True, 0, 0

    def _handle_start_stack_975(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """fw 9.75 ``iscope_start_stack``: ``{"restart": bool, ...legacy
        params}``; 259 when already running and restart is true."""
        restart = bool(params.get("restart", False))
        with self._scope_state_lock:
            already = self._scope_state["mode"] == "stacking"
        if already and restart:
            return True, {"error": "already running"}, compat.ALREADY_RUNNING_CODE
        if not already:
            try:
                exposure, gain, mosaic = stacking.wire_params_to_stack_args(params)
                result = self.start_stacking(exposure, gain, mosaic)
            except (TypeError, ValueError) as exc:
                return True, {"error": f"invalid stacking params: {exc}"}, 207
            return True, result, 0
        return True, 0, 0

    def _handle_stop_view_975(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """fw 9.75 ``iscope_stop_view``: ``{"stage": "Stack"}`` stops just
        the stack; no params = full stop. Stopping while idle is a no-op."""
        stage = params.get("stage")
        if stage not in (None, compat.STOP_STACK_STAGE):
            return True, {"error": f"unknown stage {stage!r}"}, 102
        try:
            result = self.stop_stacking()
        except ValueError:
            return True, 0, 0  # not stacking: no-op on fw 9.75
        return True, result, 0

    def albums(self) -> dict[str, Any]:
        """The fw 9.75 ``get_albums`` result: folders directly under
        ``MyWorks`` (sub-frame folders end in ``_sub``)."""
        with self._frames_lock:
            folders: dict[str, list[dict[str, Any]]] = {}
            for record in self._frames:
                folders.setdefault(str(record["folder"]), []).append(record)
        files = []
        for folder, records in sorted(folders.items()):
            first = records[0]
            thn = str(first["filename"])
            if thn.lower().endswith(frames.FITS_FILE_SUFFIXES):
                thn = thn[: -len(frames.FITS_FILE_SUFFIXES[-1])] + "_thn.jpg"
            files.append(
                {
                    "name": folder,
                    "thn": f"{folder}/{thn}",
                    "count": len(records),
                    "type": 0,
                }
            )
        return {
            "path": frames.ROOT_DIR,
            "list": [{"group_name": "DeepSky", "files": files}],
        }

    def _folder_records(self, folder: str) -> list[dict[str, Any]]:
        with self._frames_lock:
            return [r for r in self._frames if r.get("folder") == folder]

    def _handle_page_number(
        self, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """fw 9.75 ``get_img_file_page_number``: ``{"dir": "MyWorks/<folder>",
        "skip_avi": bool}`` -> int page count (20/page; unknown dir -> 0).
        Sets the stateful listing cursor used by ``get_img_file_page_name``."""
        if "dir" in params and not isinstance(params["dir"], str):
            return True, {"error": "expected string param"}, 102
        dir_path = params.get("dir")
        if not isinstance(dir_path, str):
            # e.g. {"path": ...}: accepted but ignored (live-probed) -> 0 pages
            with self._frames_lock:
                self._page_dir = None
                self._page_cursor_set = True
            return True, 0, 0
        folder = (
            dir_path[len(frames.ROOT_DIR) + 1 :]
            if dir_path.startswith(frames.ROOT_DIR + "/")
            else dir_path
        )
        records = self._folder_records(folder)
        with self._frames_lock:
            self._page_dir = folder
            self._page_cursor_set = True
        pages = math.ceil(len(records) / frames.PAGE_SIZE) if records else 0
        return True, pages, 0

    def _handle_page_name(self, params: Mapping[str, Any]) -> tuple[bool, Any, int]:
        """fw 9.75 ``get_img_file_page_name``: ``{"page": int}`` -> the page's
        entries (stateful cursor from the page-number call); out of range ->
        204. Without a cursor, lists the album root (one dir entry)."""
        try:
            page = int(params.get("page"))  # ty: ignore[invalid-argument-type]
        except (TypeError, ValueError):
            return True, {"error": "expected int param"}, 104
        with self._frames_lock:
            folder = self._page_dir
            cursor_set = self._page_cursor_set
        if not cursor_set:
            with self._frames_lock:
                total = len(self._frames)
                size_k = sum(int(r["size"]) for r in self._frames) // 1024
            return (
                True,
                [
                    {
                        "name": frames.ROOT_DIR,
                        "is_dir": True,
                        "date": "1970-01-01 00:00:00",
                        "file_cnt": total,
                        "size_k": size_k,
                    }
                ],
                0,
            )
        records = self._folder_records(folder)  # ty: ignore[invalid-argument-type]
        pages = math.ceil(len(records) / frames.PAGE_SIZE) if records else 0
        if page < 0 or page >= max(pages, 1) or pages == 0:
            return True, {"error": "out of limit"}, compat.OUT_OF_LIMIT_CODE
        entries = []
        for record in records[page * frames.PAGE_SIZE : (page + 1) * frames.PAGE_SIZE]:
            entries.append(
                {
                    "name": record["filename"],
                    "is_dir": False,
                    "date": str(record["time"]).replace("T", " ").split(".")[0],
                    "size_k": int(record["size"]) // 1024,
                    "header_date": record["time"],
                }
            )
        return True, entries, 0


    def _record_stacked_subframe(self) -> None:
        """Record one sub-frame per stacked sub-frame (stack loop hook)."""
        params = self.last_stack_params or {}
        exposure_s = float(params.get("exp_ms", self.subframe_ms)) / 1000.0
        gain = int(params.get("gain", 0) or 0)
        self.add_frame(frames.KIND_SUB, exposure=exposure_s, gain=gain)

    def handle_scope_command(
        self, method: str, params: Mapping[str, Any]
    ) -> tuple[bool, Any, int]:
        """Device-level commands used by the facade.

        Returns ``(handled, result, code)``; ``handled`` is False for methods
        this dispatcher does not know (fall through to canned results).

        The ``firmware=`` knob gates the two dialects: on ``"9.75"`` the
        legacy names answer code 103 (method not found), on ``"legacy"`` the
        fw 9.75 names do; ``"both"`` serves every name. The output-port and
        setting RPCs (``pi_output_set2`` / ``pi_output_get2`` /
        ``set_setting`` / ``get_setting``) and the filter-wheel / view /
        plan RPCs (``set_wheel_position`` / ``get_wheel_position`` /
        ``get_wheel_slot_name`` / ``iscope_start_view`` / ``set_view_plan``)
        are unchanged across dialects and served in every mode; so are the
        telemetry RPCs (``get_device_state`` / ``get_control_value``,
        scope-telemetry ticket 01); a method listed in
        :attr:`rpc_fail_codes` is answered with the forced code
        instead of being served (error-path test knob).
        """
        if method in self.rpc_fail_codes:
            return (
                True,
                {"error": f"forced failure for {method}"},
                self.rpc_fail_codes[method],
            )
        if self.firmware == "9.75" and method in LEGACY_METHODS:
            return True, {"error": "method not found"}, compat.METHOD_NOT_FOUND_CODE
        if self.firmware == "legacy" and method in METHODS_975:
            return True, {"error": "method not found"}, compat.METHOD_NOT_FOUND_CODE

        # -- fw 9.75 dialect --------------------------------------------------
        if method == compat.GET_APP_STATE_METHOD:
            return True, self.app_state_tree(), 0
        if method == compat.GOTO_METHOD_975:
            return self._handle_scope_goto_975(params)
        if method == compat.START_STACK_METHOD_975:
            return self._handle_start_stack_975(params)
        if method == compat.STOP_STACK_METHOD_975:
            return self._handle_stop_view_975(params)
        if method == compat.GET_ALBUMS_METHOD:
            return True, self.albums(), 0
        if method == compat.PAGE_NUMBER_METHOD:
            return self._handle_page_number(params)
        if method == compat.PAGE_NAME_METHOD:
            return self._handle_page_name(params)

        # -- outputs + persistent settings (all dialects) ----------------------
        if method == OUTPUT_SET2_METHOD:
            return self._handle_output_set2(params)
        if method == OUTPUT_GET2_METHOD:
            return self._handle_output_get2(params)
        if method == SET_SETTING_METHOD:
            return self._handle_set_setting(params)
        if method == GET_SETTING_METHOD:
            return self._handle_get_setting(params)

        # -- physical telemetry (all dialects) ---------------------------------
        if method == GET_DEVICE_STATE_METHOD:
            return self._handle_get_device_state(params)
        if method == GET_CONTROL_VALUE_METHOD:
            return self._handle_get_control_value(params)

        # -- internal filter wheel + view/plan start (all dialects) ------------
        if method == SET_WHEEL_POSITION_METHOD:
            return self._handle_set_wheel_position(params)
        if method == GET_WHEEL_POSITION_METHOD:
            return self._handle_get_wheel_position(params)
        if method == GET_WHEEL_SLOT_NAME_METHOD:
            return self._handle_get_wheel_slot_name(params)
        if method == START_VIEW_METHOD:
            return self._handle_start_view(params)
        if method == SET_VIEW_PLAN_METHOD:
            return self._handle_set_view_plan(params)

        # -- legacy dialect (fw < 9.75) ---------------------------------------
        if method == "get_scope_state":
            return True, self.scope_state(), 0
        if method == "scope_goto_target":
            try:
                ra = float(params.get("ra"))  # ty: ignore[invalid-argument-type]
                dec = float(params.get("dec"))  # ty: ignore[invalid-argument-type]
            except (TypeError, ValueError):
                return True, {"error": f"ra/dec must be numbers, got {dict(params)!r}"}, -1
            if not (0.0 <= ra < 24.0 and -90.0 <= dec <= 90.0):
                return True, {"error": f"ra/dec out of range: ra={ra} dec={dec}"}, -1
            name = params.get("name")
            if name is not None and not isinstance(name, str):
                return True, {"error": f"name must be a string, got {name!r}"}, -1
            self.begin_goto(ra, dec, name=name)
            return True, {"ra": ra, "dec": dec}, 0
        if method == "scope_park":
            self.park()
            return True, {"mode": self.scope_state()["mode"]}, 0
        if method == PI_SHUTDOWN_METHOD:
            # acceptance only (result 0, code 0); the connection closes
            # right after; a second call while the shutdown runs -> 268
            if self.shutdown_requested:
                return True, {"error": "shutdown already in progress"}, SHUTDOWN_BUSY_CODE
            self.request_shutdown()
            return True, 0, 0
        if method == stacking.START_STACK_METHOD:
            try:
                exposure, gain, mosaic = stacking.wire_params_to_stack_args(params)
                result = self.start_stacking(exposure, gain, mosaic)
            except (TypeError, ValueError) as exc:
                return True, {"error": f"invalid stacking params: {exc}"}, -1
            return True, result, 0
        if method == stacking.STOP_STACK_METHOD:
            try:
                return True, self.stop_stacking(), 0
            except ValueError as exc:
                return True, {"error": str(exc)}, -1
        if method == frames.LIST_FRAMES_METHOD:
            try:
                result = {
                    "frames": self.list_frames(
                        kind=params.get("kind"), since=params.get("since")
                    )
                }
            except (TypeError, ValueError) as exc:
                return True, {"error": f"invalid list_frames params: {exc}"}, -1
            return True, result, 0
        if method == frames.GET_FRAME_METHOD:
            try:
                record = self.get_frame(params.get("id"))
            except (KeyError, TypeError, ValueError) as exc:
                return True, {"error": f"cannot get frame: {exc}"}, -1
            public = self._public_frame_record(record)
            public["fits_b64"] = base64.b64encode(record["fits"]).decode("ascii")
            return True, public, 0
        return False, None, 0

    # -- internals -----------------------------------------------------------

    def _accept_loop(self, listener: socket.socket, handler: Any) -> None:
        while not self._stopping.is_set():
            try:
                sock, address = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            thread = threading.Thread(
                target=handler, args=(sock, address), daemon=True
            )
            thread.start()
            self._threads.append(thread)

    def _accept_command(self, sock: socket.socket, address: Any) -> None:
        client = _CommandConnection(self, sock, address)
        with self._clients_lock:
            self._clients.add(client)
        decoder = protocol.MessageDecoder()
        try:
            while not self._stopping.is_set():
                data = sock.recv(65536)
                if not data:
                    break
                # A malformed JSON line must not kill this handler thread:
                # feed() consumes the bad line before raising, so re-scan the
                # remaining buffer and keep serving the good lines.
                while True:
                    try:
                        messages = decoder.feed(data)
                    except json.JSONDecodeError:
                        logger.warning(
                            "skipping malformed JSON line from client %s", address
                        )
                        data = b""  # re-scan whatever is still buffered
                        continue
                    break
                for message in messages:
                    decoded = protocol.classify(message)
                    if isinstance(decoded, protocol.Request):
                        client.handle(decoded)
        except OSError:
            pass
        finally:
            with self._clients_lock:
                self._clients.discard(client)
            try:
                sock.close()
            except OSError:
                pass

    def _accept_image(
        self, sock: socket.socket, address: Any, resolution: tuple[int, int]
    ) -> None:
        """Serve binary Preview frames on an image socket (:4800 tele / :4804 wide).

        A streaming loop pushes one synthetic frame every
        :attr:`frame_interval` (see :attr:`stream_fps`) while streaming is
        enabled (:meth:`start_streaming` / :meth:`stop_streaming`), until
        ``frame_count`` frames were sent (then the socket is closed) or the
        client disconnects. ``chunk_size`` splits each frame into small TCP
        segments (partial-frame reassembly test knob).
        """
        with self._clients_lock:
            self._image_socks.add(sock)
        width, height = resolution
        seq = 0
        try:
            while not self._stopping.is_set():
                # Drain (and ignore) any JSON commands the client sends first,
                # e.g. {"id": 21, "method": "begin_streaming"}, and detect a
                # closed client. Non-blocking: the drain must not pace (and
                # slow down) the streaming rate.
                readable, _, _ = select.select([sock], [], [], 0)
                if readable:
                    try:
                        if not sock.recv(65536):
                            break  # client closed the image socket
                    except OSError:
                        break
                if not self._stream_gate.wait(0.05):
                    continue  # streaming paused via stop_streaming()
                if self.frame_count is not None and seq >= self.frame_count:
                    break
                if self.frame_format == "jpeg":
                    payload = make_jpeg_payload(seq, width, height)
                else:
                    payload = make_frame_payload(seq, self.frame_size)
                blob = image.encode_frame(
                    # the header's id field is a uint8: wrap the counter
                    # instead of letting struct.pack fail at seq > 255
                    payload, code=0, id=seq % 256, width=width, height=height
                )
                self._send_blob(sock, blob)
                seq += 1
                time.sleep(self.frame_interval)
        except OSError:
            pass
        finally:
            with self._clients_lock:
                self._image_socks.discard(sock)
            try:
                sock.close()
            except OSError:
                pass

    def _send_blob(self, sock: socket.socket, blob: bytes) -> None:
        """Send one frame blob, optionally split into ``chunk_size`` segments."""
        if self.chunk_size:
            for i in range(0, len(blob), self.chunk_size):
                sock.sendall(blob[i : i + self.chunk_size])
        else:
            sock.sendall(blob)


def main(argv: list[str] | None = None) -> None:
    """Run a standalone mock Scope on the default ports."""
    parser = argparse.ArgumentParser(description="Mock Seestar scope (wire protocol test double)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--command-port", type=int, default=4700)
    parser.add_argument("--tele-port", type=int, default=image.TELE_PORT)
    parser.add_argument("--wide-port", type=int, default=image.WIDE_PORT)
    parser.add_argument(
        "--public-key",
        type=Path,
        default=None,
        help="PEM public key used to verify client handshakes",
    )
    parser.add_argument(
        "--save-private-key",
        type=Path,
        default=None,
        help="write a freshly generated test private key here (for clients)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    public_pem = args.public_key.read_bytes() if args.public_key else None
    if public_pem is None:
        private_pem, public_pem = auth.generate_keypair()
        if args.save_private_key:
            args.save_private_key.write_bytes(private_pem)
            logger.info("wrote test private key to %s", args.save_private_key)
        else:
            logger.warning("no --public-key given; generated an ephemeral keypair")

    scope = MockScope(
        args.host,
        args.command_port,
        args.tele_port,
        args.wide_port,
        public_pem=public_pem,
    )
    scope.start()
    logger.info(
        "mock scope on %s:%s (images %s/%s) — Ctrl+C to stop",
        args.host,
        scope.command_port,
        scope.tele_port,
        scope.wide_port,
    )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        scope.stop()


if __name__ == "__main__":
    main()
