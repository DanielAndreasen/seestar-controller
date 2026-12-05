"""Device facade: high-level Scope operations on top of the Link transport.

:class:`Device` is the object the rest of the app talks to. It wraps a
connected :class:`~seestar_controller.link.transport.LinkTransport` (the
Link's command channel, TCP :4700) and exposes the Scope's device-level
operations in GLOSSARY vocabulary:

- :meth:`Device.connect` — ``connect(ip)`` opens the Link (PEM-signed
  handshake, firmware >= 7.18 incl. 9.75), reads the Scope's live state,
  and returns the facade;
- :meth:`Device.state` — the Scope's current **mode**, current **target**
  (ra, dec) and **stacking** progress, via the ``get_scope_state`` RPC
  (fw 9.75: ``iscope_get_app_state`` — see :mod:`.compat`);
- :meth:`Device.goto` — slew to a target's RA/Dec (``scope_goto_target``
  with dict params on fw < 9.75; fw 9.75: ``scope_goto`` with POSITIONAL
  params ``[ra_hours, dec_deg]`` — a dict is silently ignored by the
  firmware, so the desktop goto never slewed); arrival is reported by the
  pushed ``ScopeGoto`` "complete" event, with a state-polling fallback if
  the event is missed;
- :meth:`Device.start_stack` / :meth:`Device.stop_stack` — stack sub-frames
  into a Stack on the current target (``iscope_start_stacking`` /
  ``iscope_stop_stacking``, fw 9.75: ``iscope_start_stack`` /
  ``iscope_stop_view``) with per-target exposure / gain / mosaic
  framing; progress arrives as pushed ``Stack`` events;
- :meth:`Device.park` — park the Scope (``scope_park``, unchanged on
  fw 9.75, mode -> parked); :meth:`Device.wait_scope_home` /
  :meth:`Device.park_and_wait_home` wait for the terminal ``ScopeHome``
  event (the park reply is acceptance only), and :meth:`Device.pi_shutdown`
  powers the Scope off (``pi_shutdown`` — acceptance reply, then the
  connection closes; it does NOT park first, so park + wait first);
- :meth:`Device.set_dew_heater` / :meth:`Device.heater_state` — the
  dew-heater ("Anti-Dew") output on/off: ``pi_output_set2`` with
  ``{"heater": {"state": bool}}`` (mirrored by the persistent
  ``set_setting {"heater_enable": bool}``) and read back via
  ``pi_output_get2`` with the ``"heater"`` selector into a
  :class:`HeaterState`, reflected on :attr:`DeviceState.heater`;
- :meth:`Device.set_dew_heater_power` — the dew-heater power level (duty %,
  0-100): ``pi_output_set2 {"heater": {"state": …, "value": <0-100>}}``
  with ``state = value > 0`` (the seestar_alp ``dew_heater_power``
  convention: 0 % = off), read back through :meth:`Device.heater_state`;
- :meth:`Device.telemetry` / :meth:`Device.pi_status` /
  :meth:`Device.sensor_temperature` / :meth:`Device.balance_angle` — the
  Scope's physical telemetry (scope-telemetry ticket 01): ``get_device_state``
  with ``{"keys": ["pi_status", "balance_sensor"]}`` (SoC temp, battery %,
  battery temp, charging state, tilt angle) and ``get_control_value`` with
  ``{"name": "temperature"}`` (camera sensor temp), merged with the pushed
  ``PiStatus`` / ``Temperature`` / ``BalanceSensor`` delta events — the merge
  is dispatched to :meth:`Device.add_telemetry_handler` /
  :meth:`Device.on_telemetry` callbacks and reflected on
  :attr:`DeviceState.telemetry`;
- :meth:`Device.set_lp_filter` / :meth:`Device.lp_filter_state` — the
  internal LP (dual-band) filter: ``set_setting {"stack_lenhance":
  bool}`` (wheel slot 2 "LP" / slot 1 "IRCUT"; falls back to
  ``set_wheel_position [2|1]`` when the setting is unknown), allowed
  only while the Scope is idle (spec rule R22f), waiting for the
  asynchronous move (``WheelMove`` "complete" / ``get_wheel_position``
  != -1); status read back from ``View.lp_filter`` +
  ``get_wheel_position`` into an :class:`LpFilterState`, reflected on
  :attr:`DeviceState.lp_filter` / :attr:`DeviceState.wheel_position`;
- :meth:`Device.start_view` / :meth:`Device.set_view_plan` — the
  view/plan start paths, both carrying the per-target ``lp_filter`` flag
  (``iscope_start_view`` params / ``set_view_plan`` ``list[]``);
- :meth:`Device.download_frames` — download **sub-frames** or **Stacks**
  (GLOSSARY) into a caller-given directory as ``.fits`` + ``.json`` metadata
  sidecar, written atomically (``list_frames`` / ``get_frame`` RPCs on
  fw < 9.75, ``get_albums`` + paged listing + HTTP GET on fw 9.75, see
  :mod:`seestar_controller.link.frames` and :mod:`.compat`).

Pushed events from the Scope are surfaced through registered callbacks
(:meth:`Device.add_event_handler` / :meth:`Device.on_event`), reusing the
transport's event dispatch. Stack progress events (``Stack``) can also be
received pre-parsed as :class:`StackingProgress` via
:meth:`Device.add_stacking_progress_handler` / :meth:`Device.on_stacking_progress`,
and are reflected in :meth:`Device.state` (``state().stacking``).

**Resilience** (ticket 07): :meth:`Device.connect` enables automatic
reconnect with exponential backoff by default (pass ``reconnect=None`` to
disable, or a :class:`~seestar_controller.link.resilience.ReconnectPolicy`
to tune ``max_attempts`` / ``base_delay`` / ``cap``). When the Link drops,
the transport reconnects, re-runs the signed handshake, and re-arms the
event subscriptions; :attr:`Device.connection_state` surfaces
``connected`` / ``reconnecting`` / ``disconnected``. Link lifecycle and
error events — ``connection_lost``, ``reconnecting``, ``reconnected``,
``scope_error``, ``stack_finished`` — are dispatched through the same
:meth:`Device.add_event_handler` registry as wire events, exactly once per
occurrence::

    device.add_event_handler("connection_lost", lambda e: print("link lost:", e.payload))
    device.add_event_handler("reconnected", lambda e: print("back after", e.payload["attempts"], "attempts"))
    device.add_event_handler("stack_finished", lambda e: print("stack done:", e.payload["frames"], "sub-frames"))

All JSON-RPC traffic is written to a rotating protocol log under the config
dir (toggleable via ``protocol_log=`` / ``protocol_log_path=`` or the
``SEESTAR_PROTOCOL_LOG`` env var; signatures/PEM are redacted — see
:mod:`seestar_controller.link.protocol_log`).

NOTE: the wire contract was live-verified against a real Seestar S50
(station mode, firmware 9.75, 2026-11-20); fw 9.75 renamed several RPC
methods, and :mod:`seestar_controller.link.compat` shims the differences
(103 fallback, per-transport cached). The facade is additionally exercised
against the mock Scope (:mod:`seestar_controller.link.mock_scope`), which
can emulate either firmware family via its ``firmware=`` knob.

Demo against a local mock Scope: ``uv run python -m seestar_controller.link.device``
"""

from __future__ import annotations

import argparse
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Self

from . import compat, frames, stacking
from .protocol import Event
from .resilience import (
    STACK_FINISHED_EVENT,
    ConnectionState,
    ReconnectPolicy,
)
from .stacking import (
    STACK_EVENT,
    STACK_STATE_IDLE,
    START_STACK_METHOD,  # noqa: F401 - re-exported (tests import it from here)
    STOP_STACK_METHOD,  # noqa: F401 - re-exported (tests import it from here)
)
from .transport import COMMAND_PORT, EventHandler, LinkTransport, RpcError

logger = logging.getLogger(__name__)

# -- wire names ---------------------------------------------------------------

#: RPC the facade uses to read the Scope's device state on fw < 9.75
#: (fw 9.75 answers code 103 to this name — see :mod:`.compat`).
GET_SCOPE_STATE_METHOD = "get_scope_state"
#: fw 9.75 state RPC — full app function tree (``View``/``Stack``/``AutoGoto``).
GET_APP_STATE_METHOD = compat.GET_APP_STATE_METHOD
#: RPC the facade uses to slew to a target on fw < 9.75 (dict params).
GOTO_METHOD = "scope_goto_target"
#: fw 9.75 goto RPC — POSITIONAL params ``[ra_hours, dec_deg]`` (a dict
#: ``{"ra", "dec"}`` is answered code 0 but silently ignored: no slew).
GOTO_METHOD_975 = compat.GOTO_METHOD_975
#: RPC the facade uses to park the Scope.
PARK_METHOD = "scope_park"

#: RPC switching a Scope output port; the dew-heater ("Anti-Dew") is
#: ``pi_output_set2 {"params": {"heater": {"state": <bool>}}}`` (unchanged
#: across firmware dialects).
OUTPUT_SET2_METHOD = "pi_output_set2"
#: RPC reading a Scope output port back; ``pi_output_get2`` with the string
#: selector ``"heater"`` -> ``result.{state, value, is_pwm, freq}`` (no
#: params returns all ports as an array).
OUTPUT_GET2_METHOD = "pi_output_get2"
#: Persistent-setting RPCs; the phone app's heater toggle shows the
#: ``heater_enable`` key (which of the two the firmware treats as canonical
#: is undocumented — the app writes both, so the facade does too).
SET_SETTING_METHOD = "set_setting"
GET_SETTING_METHOD = "get_setting"
#: The dew-heater ("Anti-Dew") output port selector for pi_output_set2/get2.
HEATER_OUTPUT = "heater"
#: The persistent ``set_setting`` key mirroring the heater on/off state.
HEATER_ENABLE_SETTING = "heater_enable"

#: RPC reading the Scope's device-state blocks: ``get_device_state`` with
#: ``{"params": {"keys": [...]}}`` — ``["pi_status"]`` -> the SoC temp /
#: battery % / battery temp / charging state block, ``["balance_sensor"]``
#: -> the IMU data block (``data.angle`` = tilt). Unchanged across firmware
#: dialects.
GET_DEVICE_STATE_METHOD = "get_device_state"
#: RPC reading one camera control value: ``get_control_value`` with
#: ``{"params": {"name": "temperature"}}`` -> ``result.{name, type,
#: "number", value}`` = the camera (imager) sensor temperature.
GET_CONTROL_VALUE_METHOD = "get_control_value"
#: The camera control carrying the imager sensor temperature.
SENSOR_TEMPERATURE_CONTROL = "temperature"
#: Pushed sparse-delta event with the ``pi_status`` members that changed
#: (``temp`` / ``battery_capacity`` / ``battery_temp`` / ``charger_status`` /
#: ``charge_online`` / ``is_typec_connected`` / ``is_overtemp`` — only the
#: changed ones are present).
PI_STATUS_EVENT = "PiStatus"
#: Pushed event with the camera sensor temperature: ``{"Event":
#: "Temperature", "value": <float °C>}`` (re-broadcast from the guider
#: :4400 to every :4700 client).
TEMPERATURE_EVENT = "Temperature"
#: Pushed event with the balance/IMU data block (``data.angle`` = tilt):
#: ``{"Event": "BalanceSensor", "data": {"x", "y", "z", "direction",
#: "angle"}}``.
BALANCE_SENSOR_EVENT = "BalanceSensor"

#: RPC moving the internal filter wheel to a slot; POSITIONAL params
#: ``[slot]`` (0 = dark, 1 = IRCUT, 2 = LP). The reply only means the move
#: STARTED — completion arrives as a pushed ``WheelMove`` event.
SET_WHEEL_POSITION_METHOD = "set_wheel_position"
#: RPC reading the wheel's current slot; ``-1`` while the wheel is moving.
GET_WHEEL_POSITION_METHOD = "get_wheel_position"
#: fw 9.75 live-view start (goto + view in one RPC); carries ``lp_filter``.
START_VIEW_METHOD = "iscope_start_view"
#: Plan submission; each ``params.list[]`` target carries ``lp_filter``.
SET_VIEW_PLAN_METHOD = "set_view_plan"
#: Persistent ``set_setting`` key that moves the wheel: true -> slot 2
#: (LP, dual-band), false -> slot 1 (IRCUT, broadband) — what seestar_alp
#: sends per target.
STACK_LENHANCE_SETTING = "stack_lenhance"
#: Pushed event while the wheel moves: ``state`` "start"/"complete"/"fail".
WHEEL_MOVE_EVENT = "WheelMove"
#: ``WheelMove`` payload states.
WHEEL_STATE_COMPLETE = "complete"
WHEEL_STATE_FAIL = "fail"
#: The internal 3-slot filter wheel's slots (spec R22a).
WHEEL_SLOT_DARK = 0
WHEEL_SLOT_IRCUT = 1
WHEEL_SLOT_LP = 2
#: ``get_wheel_position`` result while the wheel is moving.
WHEEL_POSITION_MOVING = -1

#: Pushed event carrying slew progress; ``state`` is "slewing"/"complete".
GOTO_EVENT = "ScopeGoto"
#: Pushed event when the Scope parks.
PARK_EVENT = "ScopePark"
#: ``ScopeGoto`` payload state meaning the slew has arrived.
GOTO_ARRIVED_STATE = "complete"

#: RPC powering the Scope off (``{"method": "pi_shutdown"}``, no params —
#: planning mode's end-of-plan power-off). The reply ``result: 0, code: 0``
#: means ACCEPTED, not completed: the connection closes right after. It does
#: NOT park the arm first — always ``scope_park`` + wait :data:`SCOPE_HOME_EVENT`
#: before :meth:`Device.pi_shutdown`.
SHUTDOWN_METHOD = "pi_shutdown"
#: Pushed event reporting the park/home movement after ``scope_park``:
#: ``state`` "working" while the arm folds, then a terminal state
#: (``"complete"`` on arrival, ``"fail"`` on error). The ``scope_park`` reply
#: itself is acceptance only — arrival is awaited via this event.
SCOPE_HOME_EVENT = "ScopeHome"
#: ``ScopeHome`` payload state while the arm is still folding.
SCOPE_HOME_WORKING_STATE = "working"
#: ``ScopeHome`` payload state meaning the arm reached home.
SCOPE_HOME_COMPLETE_STATE = "complete"

# -- Scope modes ----------------------------------------------------------------

MODE_IDLE = "idle"
MODE_SLEWING = "slewing"
MODE_STACKING = "stacking"
MODE_PARKED = "parked"

#: RPC code 203 — the Scope is busy (e.g. ``scope_park`` while a Stack runs).
BUSY_CODE = 203

#: Known RPC state-conflict codes mapped to plain-language messages (issue
#: 11): 259 — a Stack is already running (``iscope_start_stack`` with
#: ``restart`` while stacking), 203 — the Scope is busy (e.g. ``scope_park``
#: while a Stack runs). These are surfaced wherever link errors reach the
#: user, instead of a bare ``code=259`` / ``code=203``.
RPC_CODE_MESSAGES: dict[int, str] = {
    compat.ALREADY_RUNNING_CODE: (
        "scope is busy (code 259): a stack is already running — "
        "stop stacking on the scope first"
    ),
    BUSY_CODE: (
        "scope is busy (code 203): a stack is already running — "
        "stop stacking on the scope first"
    ),
}

#: Firmware error codes of the filter-wheel handlers (``set_setting
#: {"stack_lenhance"}`` / ``set_wheel_position``): 203 the wheel is already
#: moving, 318 no wheel on this unit, 204 slot out of range, 107 malformed
#: params. Mapped separately from :data:`RPC_CODE_MESSAGES` because 203/204
#: mean something different for the wheel than for stacking/paging.
WHEEL_RPC_CODE_MESSAGES: dict[int, str] = {
    BUSY_CODE: (
        "the filter wheel is already moving (code 203) — "
        "wait for the current move to finish"
    ),
    318: "no filter wheel available on this scope (code 318)",
    compat.OUT_OF_LIMIT_CODE: (
        "filter wheel slot out of range (code 204) — "
        "valid slots: 0 (dark), 1 (IRCUT), 2 (LP)"
    ),
    107: "malformed filter wheel request (code 107)",
}


def plain_wheel_rpc_message(error: BaseException) -> str | None:
    """The plain-language message for a known filter-wheel
    :class:`~seestar_controller.link.transport.RpcError` (codes 203 / 318 /
    204 / 107 — see :data:`WHEEL_RPC_CODE_MESSAGES`), or ``None`` for any
    other error."""
    if isinstance(error, RpcError):
        return WHEEL_RPC_CODE_MESSAGES.get(error.reply.code)
    return None


def plain_rpc_message(error: BaseException) -> str | None:
    """The plain-language message for a known state-conflict
    :class:`~seestar_controller.link.transport.RpcError` (codes 259 / 203 —
    see :data:`RPC_CODE_MESSAGES`), or ``None`` for any other error."""
    if isinstance(error, RpcError):
        return RPC_CODE_MESSAGES.get(error.reply.code)
    return None


class GotoTimeoutError(TimeoutError):
    """The slew to a target did not report arrival within the goto timeout."""


class ScopeHomeTimeoutError(TimeoutError):
    """The park/home movement did not report a terminal ``ScopeHome`` event
    within the home timeout (the ``scope_park`` reply is acceptance only)."""


class NotIdleError(RuntimeError):
    """The Scope is not idle — the operation is only allowed while idle.

    Spec rule R22f: the filter wheel slot is set only after any goto, view
    start, stack start or calibration has finished (the firmware auto-moves
    the wheel at those moments, so a mid-operation move would be overridden
    anyway).
    """


class WheelMoveTimeoutError(TimeoutError):
    """The filter wheel did not report completion within the wheel timeout."""


class WheelMoveError(RuntimeError):
    """The Scope pushed a ``WheelMove`` "fail" event for the requested move."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = dict(payload)
        super().__init__(f"filter wheel move failed: {self.payload!r}")


@dataclass(frozen=True)
class StackingProgress:
    """Stacking progress of the Scope's current stack.

    ``frames`` is the number of sub-frames stacked so far, ``lapse_ms`` the
    elapsed stacking time in milliseconds, ``state`` "working" while the
    Stack is being collected and "idle" once it stopped.
    """

    state: str
    lapse_ms: int
    frames: int


def _stacking_progress_from(payload: Mapping[str, Any]) -> StackingProgress:
    """Parse a ``Stack`` event payload / ``get_scope_state`` stacking dict."""
    return StackingProgress(
        state=str(payload.get("state", "idle")),
        lapse_ms=int(payload.get("lapse_ms", 0) or 0),
        frames=int(payload.get("frames", 0) or 0),
    )


@dataclass(frozen=True)
class HeaterState:
    """The dew-heater ("Anti-Dew") output state, read back from the Scope.

    ``state`` is the on/off bit — ``pi_output_get2 "heater"`` ->
    ``result.state``, or the ``get_setting`` fallback's
    ``heater_enable``. ``value`` is the duty percent (0-100,
    ``result.value``), ``is_pwm`` / ``freq`` the PWM flags
    (``result.is_pwm`` / ``result.freq``) — the last three are None when the
    read-back did not carry them (the ``get_setting`` fallback only knows
    the on/off bit). The power *level* is set via
    :meth:`Device.set_dew_heater_power` and carried here for read-back.
    """

    state: bool
    value: float | None = None
    is_pwm: bool | None = None
    freq: int | None = None

    @property
    def on(self) -> bool:
        return self.state


def _opt_float(raw: Any) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _opt_bool(raw: Any) -> bool | None:
    return bool(raw) if raw is not None else None


def _opt_int(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _heater_from_output(result: Mapping[str, Any]) -> HeaterState:
    """Parse a ``pi_output_get2 "heater"`` result (or a state result's
    ``"heater"`` mapping) into a :class:`HeaterState`.

    Raises :class:`ValueError` when the mapping carries no ``state``.
    """
    if result.get("state") is None:
        raise ValueError(f"heater output result carries no state: {dict(result)!r}")
    return HeaterState(
        state=bool(result.get("state")),
        value=_opt_float(result.get("value")),
        is_pwm=_opt_bool(result.get("is_pwm")),
        freq=_opt_int(result.get("freq")),
    )


@dataclass(frozen=True)
class LpFilterState:
    """The internal LP (dual-band light-pollution) filter state.

    ``on`` is True when the LP filter is in use — wheel slot 2 ("LP",
    OIII 30 nm / Hα 20 nm, ``View.lp_filter`` true) — and False for the
    UV/IR-cut broadband slot 1 ("IRCUT"); None when neither read-back
    carried the flag. ``wheel_position`` is the last
    ``get_wheel_position`` slot (None when unknown, e.g. the wheel was
    still moving — ``get_wheel_position`` reports -1 then).
    """

    on: bool | None
    wheel_position: int | None = None

    @property
    def in_use(self) -> bool:
        """Whether the LP filter is engaged (False when unknown)."""
        return self.on is True


@dataclass(frozen=True)
class ScopeTelemetry:
    """The Scope's physical telemetry, as the firmware reports it
    (scope-telemetry ticket 01; research:
    ``.scratch/telemetry-research/findings.md``).

    Every field is optional — ``None`` means "not reported yet": the pushed
    ``PiStatus`` event carries only the members that changed (a sparse
    delta), so a delta is merged into the cached telemetry with
    :meth:`merged` instead of replacing it.

    - ``soc_temp`` — the SoC (main CPU) temperature in °C (``pi_status.temp``);
    - ``battery_capacity`` — the battery charge in % (``pi_status.battery_capacity``);
    - ``battery_temp`` — the battery temperature in °C (``pi_status.battery_temp``);
    - ``charger_status`` — the charger state string (``pi_status.charger_status``,
      e.g. "Charging" / "Discharging" / "Full");
    - ``charge_online`` / ``is_typec_connected`` — bool flags of the same block;
    - ``is_overtemp`` — the SoC over-temperature flag;
    - ``sensor_temp`` — the camera (imager) sensor temperature in °C
      (``get_control_value {"name": "temperature"}`` / the ``Temperature``
      event's ``value``);
    - ``balance_angle`` — the balance/IMU tilt angle in degrees
      (``balance_sensor.data.angle`` / the ``BalanceSensor`` event).

    The firmware exposes NO ambient temperature, humidity, dew point or fan
    speed (grep-verified against the fw 9.31/9.75 spec and the APK dump) —
    those would be external weather sensors, not scope telemetry.
    """

    soc_temp: float | None = None
    battery_capacity: float | None = None
    battery_temp: float | None = None
    charger_status: str | None = None
    charge_online: bool | None = None
    is_typec_connected: bool | None = None
    is_overtemp: bool | None = None
    sensor_temp: float | None = None
    balance_angle: float | None = None

    def merged(self, delta: ScopeTelemetry) -> ScopeTelemetry:
        """A new :class:`ScopeTelemetry` with every known (non-None) field
        of ``delta`` overriding this one — push events carry only the
        changed members, so unknown fields keep their last value."""
        return ScopeTelemetry(
            **{
                field.name: (
                    getattr(delta, field.name)
                    if getattr(delta, field.name) is not None
                    else getattr(self, field.name)
                )
                for field in fields(self)
            }
        )


def _telemetry_from_pi_status(payload: Mapping[str, Any]) -> ScopeTelemetry:
    """Parse a ``pi_status`` block (``get_device_state`` result) or a sparse
    ``PiStatus`` event delta into a telemetry delta."""
    charger_status = payload.get("charger_status")
    return ScopeTelemetry(
        soc_temp=_opt_float(payload.get("temp")),
        battery_capacity=_opt_float(payload.get("battery_capacity")),
        battery_temp=_opt_float(payload.get("battery_temp")),
        charger_status=(
            str(charger_status) if charger_status is not None else None
        ),
        charge_online=_opt_bool(payload.get("charge_online")),
        is_typec_connected=_opt_bool(payload.get("is_typec_connected")),
        is_overtemp=_opt_bool(payload.get("is_overtemp")),
    )


def _telemetry_from_temperature_event(payload: Mapping[str, Any]) -> ScopeTelemetry:
    """Parse a ``Temperature`` event (``{"Event": "Temperature", "value":
    <float °C>}``) into a telemetry delta."""
    return ScopeTelemetry(sensor_temp=_opt_float(payload.get("value")))


def _telemetry_from_balance(payload: Mapping[str, Any]) -> ScopeTelemetry:
    """Parse a ``BalanceSensor`` event / ``balance_sensor`` block (the IMU
    ``data`` mapping with ``angle`` = tilt in degrees) into a delta."""
    data = payload.get("data")
    if not isinstance(data, Mapping):
        data = payload  # some builds carry the members at the top level
    return ScopeTelemetry(balance_angle=_opt_float(data.get("angle")))


def _telemetry_from_device_state(result: Mapping[str, Any]) -> ScopeTelemetry:
    """Parse a ``get_device_state`` result carrying ``pi_status`` and/or
    ``balance_sensor`` blocks into a telemetry delta."""
    delta = ScopeTelemetry()
    pi = result.get("pi_status")
    if isinstance(pi, Mapping):
        delta = delta.merged(_telemetry_from_pi_status(pi))
    balance = result.get("balance_sensor")
    if isinstance(balance, Mapping):
        delta = delta.merged(_telemetry_from_balance(balance))
    return delta


@dataclass(frozen=True)
class DeviceState:
    """A snapshot of the Scope's device state.

    ``target`` is the current target's ``(ra, dec)`` in hours/degrees, or
    None when no target is set. ``target_name`` is the target's display name
    (``View.target_name`` on fw 9.75, with the last-goto name as fallback —
    see :func:`_parse_app_state`), or None when unknown. ``heater`` is the
    last known dew-heater state (:class:`HeaterState`), or None until it was
    read back via :meth:`Device.heater_state` / :meth:`Device.set_dew_heater`
    (plain :meth:`Device.state` polls do not issue the extra
    ``pi_output_get2`` RPC; a state result that carries a ``"heater"``
    mapping is parsed into it). ``lp_filter`` is the LP (dual-band) filter
    flag (``View.lp_filter`` on fw 9.75), or None when the state RPC carries
    none; ``wheel_position`` is the last ``get_wheel_position`` slot read
    back via :meth:`Device.lp_filter_state` / :meth:`Device.set_lp_filter`
    (None while unknown/moving — plain :meth:`Device.state` polls do not
    issue the extra wheel RPC; the last known values are kept across polls).
    ``telemetry`` is the last known physical telemetry
    (:class:`ScopeTelemetry` — SoC temp, battery, sensor temp, tilt angle),
    or None until it was polled via :meth:`Device.telemetry` /
    :meth:`Device.pi_status` or received as a pushed ``PiStatus`` /
    ``Temperature`` / ``BalanceSensor`` event (plain :meth:`Device.state`
    polls do not issue the extra telemetry RPCs; the last known values are
    kept across polls).
    """

    mode: str
    target: tuple[float, float] | None
    stacking: StackingProgress
    target_name: str | None = None
    heater: HeaterState | None = None
    lp_filter: bool | None = None
    wheel_position: int | None = None
    telemetry: ScopeTelemetry | None = None

    @property
    def ra(self) -> float | None:
        return self.target[0] if self.target is not None else None

    @property
    def dec(self) -> float | None:
        return self.target[1] if self.target is not None else None

    @property
    def slewing(self) -> bool:
        return self.mode == MODE_SLEWING

    @property
    def stacking_active(self) -> bool:
        return self.mode == MODE_STACKING

    @property
    def parked(self) -> bool:
        return self.mode == MODE_PARKED


#: Tolerance (hours / degrees) when matching ``View.target_ra_dec`` against
#: the coordinates of the last goto, for the stale-``target_name`` fallback.
_GOTO_COORD_TOLERANCE = 1e-4

#: ``View.stage`` values (fw 9.75) meaning the Scope is slewing.
_STAGES_SLEWING = ("AutoGoto", "ScopeGoto")
#: ``View.stage`` value meaning the Scope is stacking.
_STAGE_STACKING = "Stack"
#: ``View.stage`` value meaning the Scope is parked.
_STAGE_PARKED = "Park"


def _resolve_target_name(
    target_name: str | None,
    target: tuple[float, float] | None,
    goto_hint: tuple[float, float, str | None] | None,
) -> str | None:
    """Apply the last-goto fallback to a parsed target name.

    On fw 9.75 a coordinate ``scope_goto`` does NOT update
    ``View.target_name`` (live-observed: after ``scope_goto(23.9556,
    56.7261)`` — NGC 7789 — the scope kept writing sub-frames to
    ``M 31_sub/Light_M 31_...``; see
    ``~/SeestarProjects/ngc7789/subs/*/session_log.jsonl``). When
    ``goto_hint`` ``(ra, dec, name)`` is the last goto issued through the
    facade and the reported ``target`` matches its coordinates, the hint's
    name wins over a stale ``View.target_name`` (and fills in when the View
    carries none).
    """
    if goto_hint is None:
        return target_name
    hint_ra, hint_dec, hint_name = goto_hint
    if not hint_name or target is None:
        return target_name
    if (
        abs(target[0] - hint_ra) <= _GOTO_COORD_TOLERANCE
        and abs(target[1] - hint_dec) <= _GOTO_COORD_TOLERANCE
    ):
        return hint_name
    return target_name


def _parse_state(
    result: Mapping[str, Any],
    *,
    goto_hint: tuple[float, float, str | None] | None = None,
) -> DeviceState:
    """Parse a ``get_scope_state`` result into a :class:`DeviceState`."""
    mode = str(result.get("mode", "unknown"))
    target_raw = result.get("target")
    target: tuple[float, float] | None = None
    if target_raw:
        target = (float(target_raw["ra"]), float(target_raw["dec"]))
    stacking = _stacking_progress_from(result.get("stacking") or {})
    target_name = result.get("target_name")
    if target_name is None and isinstance(target_raw, Mapping):
        target_name = target_raw.get("name")
    target_name = (
        str(target_name) if target_name is not None else None
    )
    heater_raw = result.get("heater")
    heater: HeaterState | None = None
    if isinstance(heater_raw, Mapping) and heater_raw.get("state") is not None:
        heater = _heater_from_output(heater_raw)
    return DeviceState(
        mode=mode,
        target=target,
        stacking=stacking,
        target_name=_resolve_target_name(target_name, target, goto_hint),
        heater=heater,
    )


def _node_state(node: Any) -> str:
    """The ``state`` field of an app-state child node ("" when absent)."""
    return str(node.get("state", "")) if isinstance(node, Mapping) else ""


def _child_node(
    result: Mapping[str, Any], view: Mapping[str, Any], name: str
) -> Mapping[str, Any]:
    """The ``name`` child of ``View``, falling back to the app-state root
    (some firmware builds hang the node off the root instead of ``View``)."""
    node = view.get(name)
    if isinstance(node, Mapping):
        return node
    root_node = result.get(name) if isinstance(result, Mapping) else None
    return root_node if isinstance(root_node, Mapping) else {}


def _parse_app_state(
    result: Mapping[str, Any],
    *,
    goto_hint: tuple[float, float, str | None] | None = None,
) -> DeviceState:
    """Parse a fw 9.75 ``iscope_get_app_state`` function tree into a
    :class:`DeviceState`.

    Live-probed shape (Seestar S50, station mode, fw 9.75, polled read-only
    on 192.168.87.185:4700, 2026-11-20)::

        {"FocuserMove": {"state": "complete", "position": 1571, ...},
         "View": {"state": "working", "mode": "star",
                  "stage": "ContinuousExposure",
                  "target_name": "M 31",
                  "target_ra_dec": [0.736843, 41.415901],
                  "cam_id": 0, "gain": 80, "lapse_ms": 1077651,
                  "lp_filter": false,
                  "ContinuousExposure": {"state": "working", "fps": 2.02, ...}},
         "ViewPlan": {...}}

    ``View.stage`` is the authoritative activity field: ``"Stack"`` while
    stacking, ``"AutoGoto"``/``"ScopeGoto"`` while slewing, ``"Park"`` when
    parked, ``"ContinuousExposure"`` for a plain live view. The child node
    named after the stage carries the details — ``View.Stack`` with
    ``state`` / ``lapse_ms`` / ``stacked_frame`` / ``dropped_frame``,
    ``View.AutoGoto`` with ``state`` — and may also hang off the app-state
    root on some builds (both locations are accepted). Mapping to the
    facade vocabulary: Stack node working (or stage ``"Stack"``) ->
    "stacking", AutoGoto node working (or stage ``"AutoGoto"`` /
    ``"ScopeGoto"``) -> "slewing", stage ``"Park"`` -> "parked", else
    "idle" (including a live view in ``"ContinuousExposure"``).

    ``View.target_name`` is NOT updated by a coordinate ``scope_goto`` on
    fw 9.75 (live-observed — see :func:`_resolve_target_name`), so
    ``goto_hint`` ``(ra, dec, name)`` — the last goto issued through the
    facade — overrides a stale ``View.target_name`` when the reported
    ``target_ra_dec`` matches its coordinates. ``View.lp_filter`` (bool) is
    parsed into :attr:`DeviceState.lp_filter` — the LP (dual-band) filter
    flag of the current view.
    """
    view = result.get("View") if isinstance(result, Mapping) else None
    view = view if isinstance(view, Mapping) else {}
    stack_node = _child_node(result, view, "Stack")
    goto_node = _child_node(result, view, "AutoGoto")
    stage = str(view.get("stage", ""))

    target: tuple[float, float] | None = None
    ra_dec = view.get("target_ra_dec")
    if isinstance(ra_dec, (list, tuple)) and len(ra_dec) == 2:
        try:
            target = (float(ra_dec[0]), float(ra_dec[1]))
        except (TypeError, ValueError):
            target = None

    target_name = view.get("target_name")
    target_name = str(target_name) if target_name is not None else None

    stacking = StackingProgress(
        state=_node_state(stack_node) or "idle",
        lapse_ms=int(stack_node.get("lapse_ms", 0) or 0),
        frames=int(stack_node.get("stacked_frame", 0) or 0),
    )

    if _node_state(stack_node) == "working" or stage == _STAGE_STACKING:
        mode = MODE_STACKING
    elif _node_state(goto_node) == "working" or stage in _STAGES_SLEWING:
        mode = MODE_SLEWING
    elif stage == _STAGE_PARKED:
        mode = MODE_PARKED
    else:
        mode = MODE_IDLE
    lp_raw = view.get("lp_filter")
    lp_filter = bool(lp_raw) if lp_raw is not None else None
    return DeviceState(
        mode=mode,
        target=target,
        stacking=stacking,
        target_name=_resolve_target_name(target_name, target, goto_hint),
        lp_filter=lp_filter,
    )


class Device:
    """High-level facade over a connected Link to the Scope."""

    def __init__(
        self,
        transport: LinkTransport,
        *,
        goto_timeout: float = 30.0,
        wheel_timeout: float = 10.0,
        home_timeout: float = 120.0,
    ) -> None:
        self._transport = transport
        #: how long :meth:`goto` waits for the arrival event before giving up
        self.goto_timeout = goto_timeout
        #: how long :meth:`set_lp_filter` waits for the filter-wheel move to
        #: complete (``WheelMove`` "complete" / ``get_wheel_position`` != -1)
        self.wheel_timeout = wheel_timeout
        #: how long :meth:`wait_scope_home` waits for the terminal
        #: ``ScopeHome`` event after :meth:`park` before giving up
        self.home_timeout = home_timeout
        self._state_lock = threading.Lock()
        self._last_state: DeviceState | None = None
        #: last goto issued through :meth:`goto` as ``(ra, dec, name)`` —
        #: the stale-``View.target_name`` fallback hint for :meth:`state`
        #: (fw 9.75 coordinate gotos do not update ``View.target_name``)
        self._last_goto: tuple[float, float, str | None] | None = None
        #: StackingProgress handler -> registered raw Stack event wrapper
        self._progress_handlers: dict[Callable[[StackingProgress], None], EventHandler] = {}
        #: merged telemetry cache (polls + pushed delta events), guarded by
        #: _state_lock together with _last_state
        self._telemetry: ScopeTelemetry | None = None
        #: telemetry handler -> itself (keyed, dispatched from _merge_telemetry)
        self._telemetry_handlers: dict[Callable[[ScopeTelemetry], None], None] = {}
        # Translate the final Stack event (state "idle") into the unified
        # "stack_finished" lifecycle event, dispatched through the transport.
        transport.add_event_handler(STACK_EVENT, self._on_stack_event)
        # Telemetry push events (scope-telemetry ticket 01): merge the sparse
        # deltas into the cached telemetry (and _last_state) and dispatch the
        # merged snapshot to the registered telemetry handlers. Registered on
        # the transport, so the subscriptions survive a reconnect.
        transport.add_event_handler(PI_STATUS_EVENT, self._on_pi_status_event)
        transport.add_event_handler(TEMPERATURE_EVENT, self._on_temperature_event)
        transport.add_event_handler(BALANCE_SENSOR_EVENT, self._on_balance_event)

    def _on_stack_event(self, event: Event) -> None:
        if str(event.payload.get("state", "")) == STACK_STATE_IDLE:
            self._transport.dispatch_lifecycle(
                STACK_FINISHED_EVENT,
                {
                    "state": STACK_STATE_IDLE,
                    "lapse_ms": int(event.payload.get("lapse_ms", 0) or 0),
                    "frames": int(event.payload.get("frames", 0) or 0),
                },
            )

    # -- telemetry (scope-telemetry ticket 01) -----------------------------------

    def _merge_telemetry(self, delta: ScopeTelemetry) -> ScopeTelemetry:
        """Merge a telemetry delta (a poll result or a pushed event's parsed
        members) into the cached telemetry, fold it into the last state
        snapshot (:attr:`last_state` / ``state().telemetry``), and dispatch
        the merged snapshot to the registered telemetry handlers (outside
        the lock, so a handler may call back into the facade)."""
        with self._state_lock:
            merged = (
                self._telemetry.merged(delta) if self._telemetry is not None else delta
            )
            self._telemetry = merged
            if self._last_state is not None:
                self._last_state = replace(self._last_state, telemetry=merged)
            handlers = list(self._telemetry_handlers)
        for handler in handlers:
            handler(merged)
        return merged

    def _on_pi_status_event(self, event: Event) -> None:
        self._merge_telemetry(_telemetry_from_pi_status(event.payload))

    def _on_temperature_event(self, event: Event) -> None:
        self._merge_telemetry(_telemetry_from_temperature_event(event.payload))

    def _on_balance_event(self, event: Event) -> None:
        self._merge_telemetry(_telemetry_from_balance(event.payload))

    def pi_status(self, *, timeout: float | None = None) -> ScopeTelemetry:
        """Poll the ``pi_status`` block — SoC temp, battery %, battery temp,
        charging state — via ``get_device_state {"params": {"keys":
        ["pi_status"]}}`` and merge it into the cached telemetry (also
        folded into ``state().telemetry``). Returns the merged
        :class:`ScopeTelemetry`."""
        result = self._transport.request(
            GET_DEVICE_STATE_METHOD, {"keys": ["pi_status"]}, timeout=timeout
        )
        return self._merge_telemetry(_telemetry_from_device_state(result))

    def sensor_temperature(self, *, timeout: float | None = None) -> float:
        """Poll the camera (imager) sensor temperature via
        ``get_control_value {"params": {"name": "temperature"}}`` ->
        ``result.value``, merge it into the cached telemetry, and return it.

        Note: the polled control's unit is the camera library's (tenths of
        °C on some builds); the pushed ``Temperature`` event carries a plain
        float °C — the facade passes the polled value through raw and lets
        the event merge fill in the same field.
        """
        result = self._transport.request(
            GET_CONTROL_VALUE_METHOD, {"name": SENSOR_TEMPERATURE_CONTROL}, timeout=timeout
        )
        if not isinstance(result, Mapping) or result.get("value") is None:
            raise ValueError(f"get_control_value returned no value: {result!r}")
        value = float(result["value"])
        self._merge_telemetry(ScopeTelemetry(sensor_temp=value))
        return value

    def balance_angle(self, *, timeout: float | None = None) -> float | None:
        """Poll the balance/IMU tilt angle (``balance_sensor.data.angle``,
        degrees) via ``get_device_state {"params": {"keys":
        ["balance_sensor"]}}``, merge it into the cached telemetry, and
        return the merged angle (None when not reported)."""
        result = self._transport.request(
            GET_DEVICE_STATE_METHOD, {"keys": ["balance_sensor"]}, timeout=timeout
        )
        merged = self._merge_telemetry(_telemetry_from_device_state(result))
        return merged.balance_angle

    def telemetry(self, *, timeout: float | None = None) -> ScopeTelemetry:
        """Poll all telemetry sources at once: ``get_device_state`` with
        ``{"keys": ["pi_status", "balance_sensor"]}`` plus
        ``get_control_value {"name": "temperature"}`` (best-effort — a
        firmware build without that control answers an error reply, which
        is logged and skipped). The merged result is cached (folded into
        ``state().telemetry``) and returned."""
        result = self._transport.request(
            GET_DEVICE_STATE_METHOD,
            {"keys": ["pi_status", "balance_sensor"]},
            timeout=timeout,
        )
        delta = _telemetry_from_device_state(result)
        try:
            self.sensor_temperature(timeout=timeout)
        except (RpcError, ValueError) as exc:
            logger.debug("sensor temperature poll failed: %s", exc)
        return self._merge_telemetry(delta)

    def add_telemetry_handler(self, handler: Callable[[ScopeTelemetry], None]) -> None:
        """Register ``handler`` to receive the merged :class:`ScopeTelemetry`
        whenever a telemetry push event arrives (``PiStatus`` /
        ``Temperature`` / ``BalanceSensor`` deltas, merged by the facade —
        the raw events are still available via :meth:`on_event`)."""
        self._telemetry_handlers[handler] = None

    def remove_telemetry_handler(self, handler: Callable[[ScopeTelemetry], None]) -> None:
        """Remove a handler registered with :meth:`add_telemetry_handler`."""
        self._telemetry_handlers.pop(handler, None)

    def on_telemetry(
        self, handler: Callable[[ScopeTelemetry], None] | None = None
    ) -> Any:
        """Register ``handler`` for merged telemetry updates, pushed-event
        driven. Returns ``handler``; called with only the decorator form,
        so ``@device.on_telemetry`` works too."""
        if handler is None:
            def decorator(fn: Callable[[ScopeTelemetry], None]) -> Callable[[ScopeTelemetry], None]:
                self.add_telemetry_handler(fn)
                return fn

            return decorator
        self.add_telemetry_handler(handler)
        return handler

    # -- lifecycle -----------------------------------------------------------

    @classmethod
    def connect(
        cls,
        ip: str,
        port: int = COMMAND_PORT,
        *,
        transport: LinkTransport | None = None,
        goto_timeout: float = 30.0,
        wheel_timeout: float = 10.0,
        **transport_kwargs: Any,
    ) -> Device:
        """Connect to the Scope at ``ip`` and return a facade with live state.

        Either pass an existing (connected or not) ``transport``, or the
        transport's own keyword arguments (``pem=``, ``pem_path=``,
        ``private_key=``, timeouts, ...) which are forwarded to
        :class:`LinkTransport`. The signed handshake runs on connect; the
        Scope's state is read once so the facade starts live. ``wheel_timeout``
        tunes how long :meth:`set_lp_filter` waits for the asynchronous
        wheel move.

        Unless a ``transport`` is passed, the facade enables automatic
        reconnect with a default
        :class:`~seestar_controller.link.resilience.ReconnectPolicy`
        (exponential backoff, unlimited attempts) — pass ``reconnect=None``
        to disable or a custom policy to tune it. On a dropped Link the
        transport reconnects, re-runs the handshake, and re-arms the event
        subscriptions; see :attr:`connection_state`.
        """
        if transport is not None and transport_kwargs:
            raise ValueError(
                "pass either transport= or LinkTransport keyword arguments, not both"
            )
        if transport is None:
            # Resilient by default at the facade level (spec user story 12:
            # a WiFi blip must not kill the session).
            transport_kwargs.setdefault("reconnect", ReconnectPolicy())
            transport = LinkTransport(ip, port, **transport_kwargs)
        if not transport.connected:
            transport.connect()
        device = cls(transport, goto_timeout=goto_timeout, wheel_timeout=wheel_timeout)
        device.state()  # prime the live state
        logger.info("device facade connected to scope at %s:%s", ip, port)
        return device

    def disconnect(self) -> None:
        """Close the Link to the Scope."""
        self._transport.disconnect()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.disconnect()

    @property
    def transport(self) -> LinkTransport:
        return self._transport

    @property
    def connected(self) -> bool:
        return self._transport.connected

    @property
    def connection_state(self) -> ConnectionState:
        """Link state surfaced to callers: ``connected`` / ``reconnecting`` /
        ``disconnected`` / ``connecting``."""
        return self._transport.connection_state

    @property
    def reconnect_attempts(self) -> int:
        """Reconnect attempts made in the current/last reconnect cycle."""
        return self._transport.reconnect_attempts

    @property
    def last_state(self) -> DeviceState | None:
        """The most recent state snapshot taken by the facade (None before
        the first :meth:`state` call)."""
        with self._state_lock:
            return self._last_state

    # -- state -----------------------------------------------------------------

    def state(self) -> DeviceState:
        """Read the Scope's live state: mode, current target (ra/dec and
        name), stacking progress.

        Uses ``iscope_get_app_state`` on fw 9.75 and falls back to
        ``get_scope_state`` on older firmware (:mod:`.compat` shim, the
        working method is cached per transport). On fw 9.75 the target
        name falls back to the last :meth:`goto` name when
        ``View.target_name`` is stale (a coordinate goto does not update
        it — see :func:`_parse_app_state`). The dew-heater state is not
        polled here (that would add a ``pi_output_get2`` RPC to every
        poll); ``state().heater`` keeps the last state read back via
        :meth:`heater_state` / :meth:`set_dew_heater`. Likewise
        ``state().lp_filter`` / ``state().wheel_position`` keep the last
        values read back via :meth:`lp_filter_state` / :meth:`set_lp_filter`
        (on fw 9.75 ``View.lp_filter`` is parsed from the state RPC itself
        whenever the ``View`` node is present). ``state().telemetry`` keeps
        the last known :class:`ScopeTelemetry` (polled via :meth:`telemetry`
        / :meth:`pi_status` or merged from pushed ``PiStatus`` /
        ``Temperature`` / ``BalanceSensor`` events).
        """
        method, result = compat.call(self._transport, compat.STATE_METHODS)
        with self._state_lock:
            goto_hint = self._last_goto
            previous = self._last_state
        if method == GET_APP_STATE_METHOD:
            parsed = _parse_app_state(result, goto_hint=goto_hint)
        else:
            parsed = _parse_state(result, goto_hint=goto_hint)
        with self._state_lock:
            telemetry = self._telemetry
        if telemetry is not None:
            # the state RPC carries no telemetry — keep the last known values
            # (polls via telemetry()/pi_status() and pushed delta events)
            parsed = replace(parsed, telemetry=telemetry)
        if previous is not None:
            # the state RPC does not always carry the heater port / the View
            # node — keep the last known values instead of dropping them
            if parsed.heater is None:
                parsed = replace(parsed, heater=previous.heater)
            if parsed.lp_filter is None:
                parsed = replace(parsed, lp_filter=previous.lp_filter)
            if parsed.wheel_position is None:
                parsed = replace(parsed, wheel_position=previous.wheel_position)
            if parsed.telemetry is None:
                parsed = replace(parsed, telemetry=previous.telemetry)
        with self._state_lock:
            self._last_state = parsed
        return parsed

    # -- goto / park -------------------------------------------------------------

    def goto(
        self,
        ra: float,
        dec: float,
        *,
        name: str | None = None,
        timeout: float | None = None,
    ) -> DeviceState:
        """Slew the Scope to the target at ``ra`` (hours) / ``dec`` (degrees).

        Sends ``scope_goto`` with POSITIONAL params ``[ra, dec]`` on fw 9.75
        (a dict ``{"ra", "dec"}`` is answered code 0 but silently ignored —
        no slew) or ``scope_goto_target`` with dict params on older firmware
        (:mod:`.compat` picks the one the Scope implements) and waits for
        the pushed ``ScopeGoto`` "complete" event (arrival). If the event
        does not arrive within ``timeout`` (default :attr:`goto_timeout`),
        the state is polled once as a fallback; if the Scope is no longer
        slewing the slew is treated as arrived, otherwise
        :class:`GotoTimeoutError` is raised. Returns the state after
        arrival.

        ``name`` is the target's display name. On legacy firmware it is sent
        in the ``scope_goto_target`` params (``{"ra", "dec", "name"}``), so
        the Scope names the target — and the frames stacked on it — after
        it; on fw 9.75 ``scope_goto`` takes only the positional ``[ra, dec]``
        (live-verified), so there the name is remembered as the last-goto
        hint instead, letting :meth:`state` report it even when the
        firmware's ``View.target_name`` is stale after a coordinate goto
        (fw 9.75 does not update it).
        """
        ra = float(ra)
        dec = float(dec)
        if not 0.0 <= ra < 24.0:
            raise ValueError(f"ra must be in [0, 24) hours, got {ra}")
        if not -90.0 <= dec <= 90.0:
            raise ValueError(f"dec must be in [-90, 90] degrees, got {dec}")

        arrived = threading.Event()

        def on_goto_event(event: Event) -> None:
            if event.payload.get("state") == GOTO_ARRIVED_STATE:
                arrived.set()

        def params_for(method: str) -> Mapping[str, Any] | list[float]:
            if method == compat.GOTO_METHOD_975:
                # fw 9.75 scope_goto takes POSITIONAL [ra_hours, dec_deg]
                return [ra, dec]
            params: dict[str, Any] = {"ra": ra, "dec": dec}
            if name is not None:
                # legacy scope_goto_target also takes the target's display
                # name, so the Scope names the target (and its frames) after it
                params["name"] = name
            return params

        # Register before sending the request so a fast slew cannot be missed.
        self._transport.add_event_handler(GOTO_EVENT, on_goto_event)
        try:
            compat.call(
                self._transport,
                compat.GOTO_METHODS,
                params_for,
                timeout=timeout,
            )
            with self._state_lock:
                self._last_goto = (ra, dec, name)
            wait = timeout if timeout is not None else self.goto_timeout
            if not arrived.wait(wait):
                # Fallback: state polling in case the arrival event was missed.
                polled = self.state()
                if not polled.slewing:
                    return polled
                raise GotoTimeoutError(
                    f"goto(ra={ra}, dec={dec}) did not arrive within {wait}s"
                )
        finally:
            self._transport.remove_event_handler(GOTO_EVENT, on_goto_event)
        return self.state()

    def park(self) -> DeviceState:
        """Park the Scope (mode -> parked). Returns the state after parking.

        Sends ``scope_park`` (no params); the reply is acceptance only — the
        arm's arrival is reported by the pushed :data:`SCOPE_HOME_EVENT`,
        awaitable via :meth:`wait_scope_home`."""
        self._transport.request(PARK_METHOD)
        return self.state()

    def _wait_home_event(
        self, terminal: threading.Event, result: dict[str, Any], wait: float
    ) -> None:
        """Block until the terminal ``ScopeHome`` event landed (or ``wait``
        expired); on expiry, fall back to one state poll — a Scope already
        reporting parked counts as arrived (the event may have been pushed
        before the handler was registered), else
        :class:`ScopeHomeTimeoutError`."""
        if not terminal.wait(wait):
            polled = self.state()
            if polled.parked:
                result.setdefault("state", SCOPE_HOME_COMPLETE_STATE)
                return
            raise ScopeHomeTimeoutError(
                f"no terminal {SCOPE_HOME_EVENT} event within {wait}s after park"
            )

    def wait_scope_home(self, timeout: float | None = None) -> Mapping[str, Any]:
        """Wait for the terminal :data:`SCOPE_HOME_EVENT` after :meth:`park`.

        ``scope_park``'s reply is acceptance only; the ``ScopeHome`` event
        reports "working" while the arm folds and a terminal state on
        arrival. Call this right after :meth:`park` (or use
        :meth:`park_and_wait_home`, which registers the handler before sending
        the request, so a fast park cannot be missed).

        Returns the terminal event payload (``state`` "complete" on arrival,
        "fail"/... on error; when the event was missed but the Scope already
        reports parked, a synthetic ``{"state": "complete"}``). Raises
        :class:`ScopeHomeTimeoutError` when no terminal event arrives within
        ``timeout`` (default :attr:`home_timeout`) and the Scope is not
        parked.
        """
        terminal = threading.Event()
        result: dict[str, Any] = {}

        def on_home_event(event: Event) -> None:
            payload = dict(event.payload)
            if str(payload.get("state", "")) != SCOPE_HOME_WORKING_STATE:
                result.update(payload)
                terminal.set()

        self._transport.add_event_handler(SCOPE_HOME_EVENT, on_home_event)
        try:
            wait = timeout if timeout is not None else self.home_timeout
            self._wait_home_event(terminal, result, wait)
        finally:
            self._transport.remove_event_handler(SCOPE_HOME_EVENT, on_home_event)
        return result

    def park_and_wait_home(
        self, *, equ_mode: bool | None = None, timeout: float | None = None
    ) -> tuple[Mapping[str, Any], DeviceState]:
        """Park the Scope and wait for the arm to reach home, race-free:
        the :data:`SCOPE_HOME_EVENT` handler is registered BEFORE
        ``scope_park`` is sent (same pattern as :meth:`goto`), so even an
        instantaneous park is caught.

        ``equ_mode`` is forwarded as ``scope_park {"params": {"equ_mode":
        ...}}`` when given (None sends no params). Returns
        ``(terminal ScopeHome payload, state after parking)``. Raises
        :class:`ScopeHomeTimeoutError` when no terminal event arrives within
        ``timeout`` (default :attr:`home_timeout`) and the Scope does not
        report parked.
        """
        terminal = threading.Event()
        result: dict[str, Any] = {}

        def on_home_event(event: Event) -> None:
            payload = dict(event.payload)
            if str(payload.get("state", "")) != SCOPE_HOME_WORKING_STATE:
                result.update(payload)
                terminal.set()

        self._transport.add_event_handler(SCOPE_HOME_EVENT, on_home_event)
        try:
            params = {"equ_mode": bool(equ_mode)} if equ_mode is not None else None
            self._transport.request(PARK_METHOD, params, timeout=timeout)
            wait = timeout if timeout is not None else self.home_timeout
            self._wait_home_event(terminal, result, wait)
        finally:
            self._transport.remove_event_handler(SCOPE_HOME_EVENT, on_home_event)
        return result, self.state()

    def pi_shutdown(self, *, timeout: float | None = None) -> Any:
        """Power the Scope off: ``{"method": "pi_shutdown"}`` (no params).

        The reply ``result: 0, code: 0`` means ACCEPTED — the shutdown worker
        was launched; the connection closes right after and a second call is
        answered code 268. It does NOT park the arm first (the firmware
        cleanup stops a running plan, closes the camera, zeroes the focuser —
        no mount home), so the safe sequence is :meth:`park` →
        :meth:`wait_scope_home` → :meth:`pi_shutdown`. Returns the reply
        ``result`` (0 on acceptance)."""
        return self._transport.request(SHUTDOWN_METHOD, timeout=timeout)

    # -- dew heater ------------------------------------------------------------

    def _remember_heater(self, heater: HeaterState) -> None:
        """Fold a read-back heater state into the cached last state snapshot
        (``last_state.heater`` / ``state().heater``)."""
        with self._state_lock:
            if self._last_state is not None:
                self._last_state = replace(self._last_state, heater=heater)

    def set_dew_heater(self, on: bool, *, timeout: float | None = None) -> HeaterState:
        """Switch the dew-heater ("Anti-Dew") output on/off.

        Sends ``pi_output_set2 {"params": {"heater": {"state": on}}}`` and
        mirrors the persistent setting ``set_setting {"heater_enable": on}``
        (which of the two the firmware treats as canonical is undocumented —
        the phone app writes both, so the facade does too; a failing mirror
        is logged, not raised). The duty/power level is NOT set here — that
        is :meth:`set_dew_heater_power`'s job.

        Returns the read-back :class:`HeaterState` (also remembered on
        :attr:`last_state`, i.e. ``state().heater``).
        """
        on = bool(on)
        self._transport.request(
            OUTPUT_SET2_METHOD, {HEATER_OUTPUT: {"state": on}}, timeout=timeout
        )
        try:
            self._transport.request(
                SET_SETTING_METHOD, {HEATER_ENABLE_SETTING: on}, timeout=timeout
            )
        except RpcError as exc:
            logger.warning(
                "set_setting %s mirror failed (pi_output_set2 already applied): %s",
                HEATER_ENABLE_SETTING,
                exc,
            )
        return self.heater_state(timeout=timeout)

    def set_dew_heater_power(
        self, power: float, *, timeout: float | None = None
    ) -> HeaterState:
        """Set the dew-heater ("Anti-Dew") power level — the duty percent
        0-100 (scope-telemetry ticket 01).

        Sends ``pi_output_set2 {"params": {"heater": {"state": …, "value":
        <0-100>}}}`` — the on/off bit follows the seestar_alp
        ``dew_heater_power`` convention ``state = value > 0`` (0 % = off) —
        and mirrors the persistent ``set_setting {"heater_enable": …}``
        best-effort (a failing mirror is logged, not raised), exactly like
        :meth:`set_dew_heater`. Out-of-range values raise
        :class:`ValueError` client-side and are also rejected by the Scope
        with reply code 204 while on.

        Returns the read-back :class:`HeaterState` (``state`` + ``value``
        duty %, also remembered on :attr:`last_state`, i.e.
        ``state().heater``).
        """
        try:
            value = float(power)
        except (TypeError, ValueError):
            raise ValueError(
                f"dew heater power must be a number in [0, 100] %, got {power!r}"
            ) from None
        if not 0.0 <= value <= 100.0:
            raise ValueError(f"dew heater power must be in [0, 100] %, got {power!r}")
        duty = round(value)  # round() of a float is an int
        on = duty > 0
        self._transport.request(
            OUTPUT_SET2_METHOD,
            {HEATER_OUTPUT: {"state": on, "value": duty}},
            timeout=timeout,
        )
        try:
            self._transport.request(
                SET_SETTING_METHOD, {HEATER_ENABLE_SETTING: on}, timeout=timeout
            )
        except RpcError as exc:
            logger.warning(
                "set_setting %s mirror failed (pi_output_set2 already applied): %s",
                HEATER_ENABLE_SETTING,
                exc,
            )
        return self.heater_state(timeout=timeout)

    def heater_state(self, *, timeout: float | None = None) -> HeaterState:
        """Read the dew-heater output state back from the Scope.

        Primary read: ``pi_output_get2`` with the string selector
        ``"heater"`` -> ``result.{state, value, is_pwm, freq}``. When that
        RPC is unusable (error reply or a result without ``state``), falls
        back to ``get_setting`` -> ``heater_enable`` (on/off only, and only
        when the heater GPIO read succeeds on the Scope). The result is
        remembered on :attr:`last_state` (``state().heater``).
        """
        output_error: RpcError | None = None
        result: Any = None
        try:
            result = self._transport.request(
                OUTPUT_GET2_METHOD, HEATER_OUTPUT, timeout=timeout
            )
        except RpcError as exc:
            output_error = exc
        if isinstance(result, Mapping) and result.get("state") is not None:
            heater = _heater_from_output(result)
        else:
            # pi_output_get2 unusable — the persistent setting knows at
            # least the on/off bit
            try:
                setting = self._transport.request(GET_SETTING_METHOD, timeout=timeout)
            except RpcError:
                if output_error is not None:
                    raise output_error from None
                raise
            if (
                isinstance(setting, Mapping)
                and setting.get(HEATER_ENABLE_SETTING) is not None
            ):
                heater = HeaterState(state=bool(setting[HEATER_ENABLE_SETTING]))
            elif output_error is not None:
                raise output_error
            else:
                raise ValueError(
                    f"scope returned no heater state (pi_output_get2: {result!r}, "
                    f"get_setting: {setting!r})"
                )
        self._remember_heater(heater)
        return heater

    # -- LP (dual-band) filter ---------------------------------------------------

    def _remember_lp(self, lp: LpFilterState) -> None:
        """Fold a read-back LP filter state into the cached last state
        snapshot (``last_state.lp_filter`` / ``last_state.wheel_position``)."""
        with self._state_lock:
            if self._last_state is not None:
                self._last_state = replace(
                    self._last_state,
                    lp_filter=lp.on,
                    wheel_position=lp.wheel_position,
                )

    def _get_wheel_position(self, *, timeout: float | None = None) -> int:
        """One ``get_wheel_position`` RPC -> the current wheel slot (-1 while
        moving)."""
        result = self._transport.request(GET_WHEEL_POSITION_METHOD, timeout=timeout)
        try:
            return int(result)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"get_wheel_position returned a non-integer: {result!r}"
            ) from exc

    def set_lp_filter(
        self,
        on: bool,
        *,
        timeout: float | None = None,
        wait: bool = True,
    ) -> LpFilterState:
        """Switch the internal LP (dual-band) filter on/off — wheel slot 2
        ("LP") when ``on``, slot 1 ("IRCUT", UV/IR-cut broadband) when off.

        Sends ``set_setting {"stack_lenhance": on}`` (what seestar_alp sends
        per target; true moves the wheel to slot 2, false to slot 1); when
        the Scope answers code 103 to that (older firmware), falls back to
        the explicit ``set_wheel_position [2|1]``. Both moves are
        asynchronous — the reply only means the move STARTED.

        Gating (spec rule R22f): allowed only while the Scope is **idle** —
        the firmware auto-moves the wheel on every goto / view start / stack
        start, so a mid-operation move would be overridden. Raises
        :class:`NotIdleError` when ``state().mode`` is not idle. Firmware
        errors propagate as :class:`RpcError` (203 wheel already moving,
        318 no wheel, 204 slot out of range, 107 malformed — see
        :func:`plain_wheel_rpc_message`).

        With ``wait`` (default) the call then blocks until the move
        completes — the pushed ``WheelMove`` "complete" event, with a
        ``get_wheel_position != -1`` polling fallback — up to
        :attr:`wheel_timeout` (or ``timeout``); a ``WheelMove`` "fail" event
        raises :class:`WheelMoveError`, a timeout :class:`WheelMoveTimeoutError`.

        Returns the read-back :class:`LpFilterState` (also remembered on
        :attr:`last_state`).
        """
        on = bool(on)
        state = self.state()
        if state.mode != MODE_IDLE:
            raise NotIdleError(
                "the LP filter can only be switched while the scope is idle "
                f"(spec rule R22f), current mode: {state.mode!r}"
            )
        slot = WHEEL_SLOT_LP if on else WHEEL_SLOT_IRCUT

        complete = threading.Event()
        failed: list[Mapping[str, Any]] = []

        def on_wheel_event(event: Event) -> None:
            move_state = str(event.payload.get("state", ""))
            if move_state == WHEEL_STATE_COMPLETE:
                complete.set()
            elif move_state == WHEEL_STATE_FAIL:
                failed.append(dict(event.payload))
                complete.set()

        # Register before sending the request so a fast move cannot be missed.
        self._transport.add_event_handler(WHEEL_MOVE_EVENT, on_wheel_event)
        try:
            try:
                self._transport.request(
                    SET_SETTING_METHOD, {STACK_LENHANCE_SETTING: on}, timeout=timeout
                )
            except RpcError as exc:
                if exc.reply.code != compat.METHOD_NOT_FOUND_CODE:
                    raise
                # no set_setting.stack_lenhance on this firmware — the
                # explicit wheel RPC moves the wheel instead
                self._transport.request(
                    SET_WHEEL_POSITION_METHOD, [slot], timeout=timeout
                )
            if wait:
                wait_timeout = timeout if timeout is not None else self.wheel_timeout
                complete.wait(wait_timeout)
                if failed:
                    raise WheelMoveError(failed[0])
                if not complete.is_set():
                    # Fallback: poll the wheel position in case the event
                    # was missed — -1 still means "moving".
                    polled = self._get_wheel_position(timeout=timeout)
                    if polled == WHEEL_POSITION_MOVING:
                        raise WheelMoveTimeoutError(
                            f"filter wheel move to slot {slot} did not complete "
                            f"within {wait_timeout}s"
                        )
        finally:
            self._transport.remove_event_handler(WHEEL_MOVE_EVENT, on_wheel_event)
        return self.lp_filter_state(timeout=timeout)

    def lp_filter_state(self, *, timeout: float | None = None) -> LpFilterState:
        """Read the LP filter state back from the Scope.

        Combines ``get_wheel_position`` (current slot, -1 while moving)
        with ``View.lp_filter`` (via :meth:`state`): ``on`` is derived from
        the physical wheel slot (2 = LP) when the position is known —
        ``View.lp_filter`` is derived from that slot on the firmware anyway —
        and falls back to the ``View.lp_filter`` flag while the wheel is
        moving (-1) or the wheel RPC is unusable (e.g. code 318 on units
        without a wheel). ``wheel_position`` is the slot (None while
        moving / unknown). The result is remembered on :attr:`last_state`
        (``state().lp_filter`` / ``state().wheel_position``).
        """
        position: int | None
        try:
            position = self._get_wheel_position(timeout=timeout)
        except (RpcError, ValueError):
            # e.g. 318 no wheel on this unit — the View flag still tells
            position = None
        if position == WHEEL_POSITION_MOVING:
            position = None
        state = self.state()
        if position is not None:
            on = position == WHEEL_SLOT_LP
        else:
            on = state.lp_filter
        lp = LpFilterState(on=on, wheel_position=position)
        self._remember_lp(lp)
        return lp

    # -- view / plan start paths ---------------------------------------------------

    def start_view(
        self,
        mode: str = "star",
        *,
        target_ra_dec: tuple[float, float] | None = None,
        target_name: str | None = None,
        lp_filter: bool = False,
        timeout: float | None = None,
    ) -> DeviceState:
        """Start a live view (``iscope_start_view``) — goto + view in one RPC.

        ``lp_filter`` engages the internal LP (dual-band) filter for the
        view (wheel slot 2) instead of UV/IR-cut (slot 1): it is sent in the
        request params as ``"lp_filter": bool`` (seestarpy sends the same).
        ``target_ra_dec`` (ra hours, dec degrees) and ``target_name`` are
        optional. Returns the state after the start.
        """
        params: dict[str, Any] = {"mode": mode, "lp_filter": bool(lp_filter)}
        if target_ra_dec is not None:
            ra, dec = target_ra_dec
            params["target_ra_dec"] = [float(ra), float(dec)]
        if target_name is not None:
            params["target_name"] = str(target_name)
        self._transport.request(START_VIEW_METHOD, params, timeout=timeout)
        return self.state()

    def set_view_plan(
        self,
        targets: Sequence[Mapping[str, Any]],
        *,
        plan_name: str = "",
        lp_filter: bool = False,
        timeout: float | None = None,
    ) -> Any:
        """Submit a view plan (``set_view_plan``) with per-target
        ``lp_filter``: each entry of ``params.list[]`` carries
        ``"lp_filter": bool`` — after the target's goto succeeds the
        firmware moves the wheel to slot 2 (LP) when true, and back on a
        failed goto. A target mapping that already has an ``lp_filter`` key
        keeps its own value (per-target override); the ``lp_filter``
        argument is the default for the rest.

        ``targets`` is a sequence of mappings (``target_name``,
        ``target_ra_dec``, exposure/gain, ...). Returns the raw RPC result.
        """
        entries: list[dict[str, Any]] = []
        for target in targets:
            if not isinstance(target, Mapping):
                raise TypeError(f"plan targets must be mappings, got {target!r}")
            entry = dict(target)
            entry.setdefault("lp_filter", bool(lp_filter))
            entries.append(entry)
        params = {"plan_name": str(plan_name), "list": entries}
        return self._transport.request(SET_VIEW_PLAN_METHOD, params, timeout=timeout)

    # -- stacking --------------------------------------------------------------

    def start_stack(
        self,
        exposure: float,
        gain: int,
        mosaic: bool | Mapping[str, float] | tuple[float, float] = False,
        *,
        timeout: float | None = None,
    ) -> DeviceState:
        """Begin stacking a Stack of sub-frames on the current target.

        ``exposure`` is the sub-frame exposure in seconds, ``gain`` the
        sensor gain, and ``mosaic`` the mosaic framing for the target: a
        bool (Scope default geometry) or a ``(pan, tilt)`` framing in
        degrees (mapping with ``pan``/``tilt`` keys works too). Out-of-range
        values raise :class:`ValueError` client-side and are also rejected
        by the Scope with a non-zero reply code (:class:`RpcError`).

        Returns once stacking has begun (mode ``stacking``); progress is
        delivered as pushed ``Stack`` events (see
        :meth:`add_stacking_progress_handler`) and reflected in
        :meth:`state` (``state().stacking``).

        Sends ``iscope_start_stack`` with ``{"restart": true, ...}`` on
        fw 9.75, ``iscope_start_stacking`` on older firmware.
        """
        params = stacking.stack_request_params(exposure, gain, mosaic)

        def params_for(method: str) -> Mapping[str, Any]:
            if method == compat.START_STACK_METHOD_975:
                return {"restart": True, **params}
            return params

        compat.call(
            self._transport, compat.START_STACK_METHODS, params_for, timeout=timeout
        )
        return self.state()

    def stop_stack(self, *, timeout: float | None = None) -> DeviceState:
        """Stop the current Stack cleanly (mode -> idle).

        The Scope pushes a final ``Stack`` progress event with the final
        frame count and elapsed time. Returns the state after stopping.

        Sends ``iscope_stop_view`` with ``{"stage": "Stack"}`` on fw 9.75
        (stops just the stack), ``iscope_stop_stacking`` on older firmware.
        """

        def params_for(method: str) -> Mapping[str, Any] | None:
            if method == compat.STOP_STACK_METHOD_975:
                return {"stage": compat.STOP_STACK_STAGE}
            return None

        compat.call(
            self._transport, compat.STOP_STACK_METHODS, params_for, timeout=timeout
        )
        return self.state()

    # -- frame downloads -----------------------------------------------------

    def download_frames(
        self,
        dest_dir: str | Path,
        kind: str = frames.KIND_SUB,
        *,
        since: datetime | str | float | None = None,
        timeout: float | None = None,
        fetch: Callable[[str, float], bytes] | None = None,
    ) -> list[frames.DownloadedFrame]:
        """Download sub-frames or Stacks from the Scope into ``dest_dir``.

        ``kind`` is ``"sub"`` (sub-frames, GLOSSARY) or ``"stack"`` (Stacks);
        ``since`` optionally limits the download to frames taken at/after
        that time — a :class:`~datetime.datetime`, an ISO-8601 string, or
        epoch seconds. Each frame is written as ``<id>.fits`` plus a
        ``<id>.json`` metadata sidecar (time, exposure, gain, target), both
        atomically (temp file + rename), so an interrupted download never
        leaves a partial file. Returns the downloaded frames (path, sidecar,
        metadata) in time order. See :mod:`seestar_controller.link.frames`.

        On fw 9.75 frames are fetched over plain HTTP GET; ``fetch`` allows
        injecting that HTTP GET (``fetch(url, timeout) -> bytes``) — the
        ``timeout`` argument is forwarded to it
        (:data:`~seestar_controller.link.frames.DEFAULT_FETCH_TIMEOUT` when
        not given), defaulting to
        :func:`~seestar_controller.link.frames.default_fetch`
        (:func:`urllib.request.urlopen`).
        """
        return frames.download_frames(
            self._transport,
            dest_dir,
            kind=kind,
            since=since,
            timeout=timeout,
            fetch=fetch,
        )

    def add_stacking_progress_handler(
        self, handler: Callable[[StackingProgress], None]
    ) -> None:
        """Register ``handler`` to receive a parsed :class:`StackingProgress`
        (frames stacked, elapsed) for every pushed ``Stack`` progress event."""

        def on_stack_event(event: Event) -> None:
            handler(_stacking_progress_from(event.payload))

        self._progress_handlers[handler] = on_stack_event
        self._transport.add_event_handler(STACK_EVENT, on_stack_event)

    def remove_stacking_progress_handler(
        self, handler: Callable[[StackingProgress], None]
    ) -> None:
        """Remove a handler registered with :meth:`add_stacking_progress_handler`."""
        on_stack_event = self._progress_handlers.pop(handler, None)
        if on_stack_event is not None:
            self._transport.remove_event_handler(STACK_EVENT, on_stack_event)

    def on_stacking_progress(
        self, handler: Callable[[StackingProgress], None] | None = None
    ) -> Any:
        """Register ``handler`` for stack progress, parsed as
        :class:`StackingProgress`.

        Returns ``handler``; called with only the decorator form, so
        ``@device.on_stacking_progress`` works too.
        """
        if handler is None:
            def decorator(fn: Callable[[StackingProgress], None]) -> Callable[[StackingProgress], None]:
                self.add_stacking_progress_handler(fn)
                return fn

            return decorator
        self.add_stacking_progress_handler(handler)
        return handler

    # -- events ------------------------------------------------------------------

    def add_event_handler(self, name: str, handler: EventHandler) -> None:
        """Register ``handler`` for pushed events named ``name`` ("*" = all).

        Reuses the transport's unified event dispatch, so every event the
        Scope pushes — and every link lifecycle/error event
        (``connection_lost``, ``reconnecting``, ``reconnected``,
        ``scope_error``, ``stack_finished``) — reaches the facade's
        callbacks, exactly once per occurrence.
        """
        self._transport.add_event_handler(name, handler)

    def remove_event_handler(self, name: str, handler: EventHandler) -> None:
        self._transport.remove_event_handler(name, handler)

    def on_event(self, name: str, handler: EventHandler | None = None) -> Any:
        """Register ``handler`` for pushed events named ``name`` ("*" = all).

        Returns ``handler``; called with only ``name`` it returns a
        decorator, so ``@device.on_event("Stack")`` works too.
        """
        if handler is None:
            def decorator(fn: EventHandler) -> EventHandler:
                self.add_event_handler(name, fn)
                return fn

            return decorator
        self.add_event_handler(name, handler)
        return handler


def connect(ip: str, port: int = COMMAND_PORT, **kwargs: Any) -> Device:
    """Connect to the Scope at ``ip`` and return a live :class:`Device` facade."""
    return Device.connect(ip, port, **kwargs)


def main(argv: list[str] | None = None) -> None:
    """Demo against a local mock Scope: connect -> state -> goto -> stack ->
    download frames -> drop the link (reconnect demo) -> park."""
    parser = argparse.ArgumentParser(
        description="Device facade demo against a local mock Scope"
    )
    parser.add_argument("--slew-duration", type=float, default=0.5)
    parser.add_argument("--stack-watch", type=float, default=1.2,
                        help="seconds to watch stack progress before stopping")
    parser.add_argument(
        "--protocol-log",
        type=Path,
        default=None,
        help="protocol log file (default: $SEESTAR_PROTOCOL_LOG_PATH, else "
             "~/.config/seestar-controller/protocol.log; SEESTAR_PROTOCOL_LOG=0 disables)",
    )
    parser.add_argument(
        "--no-reconnect-demo",
        action="store_true",
        help="skip the drop-connection/reconnect demo",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from . import auth
    from .mock_scope import MockScope
    from .resilience import LIFECYCLE_EVENTS

    private_pem, public_pem = auth.generate_keypair()
    scope = MockScope(
        "127.0.0.1", 0, 0, 0, public_pem=public_pem, slew_duration=args.slew_duration
    )
    scope.start()
    try:
        device = connect(
            "127.0.0.1",
            scope.command_port,
            pem=private_pem,
            heartbeat_interval=0.5,
            protocol_log_path=args.protocol_log,
        )
        device.add_event_handler(
            "*", lambda e: print(f"  event: {e.name} {dict(e.payload)}")
        )
        for name in LIFECYCLE_EVENTS:
            device.add_event_handler(
                name, lambda e: print(f"  lifecycle: {e.name} {dict(e.payload)}")
            )

        @device.on_stacking_progress
        def on_progress(p: StackingProgress) -> None:
            print(f"  stack progress: {p.frames} sub-frames, {p.lapse_ms} ms elapsed ({p.state})")

        print("state after connect:", device.state())
        print("goto(5.5, 12.25) ->", device.goto(5.5, 12.25))
        print("start_stack(exposure=10s, gain=80, mosaic=(2.0, 2.0)) ->",
              device.start_stack(10.0, 80, (2.0, 2.0)))
        time.sleep(args.stack_watch)
        print("stop_stack() ->", device.stop_stack())
        with tempfile.TemporaryDirectory(prefix="seestar-frames-") as dest:
            for kind in (frames.KIND_SUB, frames.KIND_STACK):
                downloaded = device.download_frames(dest, kind=kind)
                print(f"download_frames(kind={kind!r}) -> {len(downloaded)} frame(s)")
                for d in downloaded:
                    print(
                        f"  {d.meta.id}: {d.path.name} + {d.sidecar.name} "
                        f"(time={d.meta.time} exposure={d.meta.exposure}s "
                        f"gain={d.meta.gain} target={d.meta.target})"
                    )
        if not args.no_reconnect_demo:
            # Kill the link mid-session: the mock drops the command socket
            # without heartbeat; the client must detect the loss, reconnect
            # with backoff, re-run the signed handshake, and keep its
            # subscriptions (the gap is visible in the protocol log).
            print("dropping the link (mock scope closes the socket)...")
            reconnected = threading.Event()
            device.add_event_handler("reconnected", lambda e: reconnected.set())
            scope.drop_connections()
            if reconnected.wait(timeout=15):
                print(f"reconnected (state={device.connection_state}, "
                      f"attempts={device.reconnect_attempts}) -> state:", device.state())
            else:
                print("reconnect did not happen within 15s")
        print("park() ->", device.park())
        device.disconnect()
    finally:
        scope.stop()


if __name__ == "__main__":
    main()
