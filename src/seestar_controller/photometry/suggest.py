"""Catalog assist for comparison stars — the PURE layer of photometry ticket 02
(:mod:`seestar_controller.photometry.suggest`).

Given the **target pick's** sky coordinates, list the nearby standard stars
from the catalog module (:func:`seestar_controller.catalog.facade.Catalog.lookup_standards`)
and let the user add one as a **comparison star (comp)** pick: the suggestion's
sky position is converted to a pixel with
:func:`~seestar_controller.photometry.picking.sky_to_pixel` against the current
frame's WCS and added via
:meth:`~seestar_controller.photometry.picking.PickController.add_at_sky`
(ticket-01 semantics kept: comps accumulate, one target).

This is a PURE module: **no ``gi`` import** (the sandbox has no GTK, see
docs/wiki/assumptions.md; a subprocess test enforces the boundary) — stdlib +
:mod:`seestar_controller.catalog` + :mod:`seestar_controller.photometry.picking`
only. The catalog facade itself is imported **lazily** inside
:func:`default_standards_lookup` (the default ``lookup`` callable), and tests
inject a mocked callable, so no test ever touches the network or the catalog's
HTTP boundary.

What lives here:

- :class:`SuggestionError` — a :class:`~.picking.PhotometryError` (hence a
  :class:`ValueError`): a bad radius, a bad suggestion index, no pick
  controller/image to add a comp to, a duplicate comp, or a failed
  sky->pixel conversion while adding;
- :class:`CompSuggestion` — one frozen suggestion snapshot (name, J2000 coord,
  magnitude, band, distance from the target in degrees);
- :class:`SuggestionSnapshot` — the frozen controller snapshot handed to the
  listeners: the target coord, the configured radius, the suggestions tuple,
  and a clean ``error`` string (catalog failures land HERE, never as a
  traceback);
- :func:`default_standards_lookup` — the default injectable catalog callable
  (lazy :class:`~seestar_controller.catalog.facade.Catalog`);
- :class:`SuggestionController` — takes the shared
  :class:`~.picking.PickController` (it follows the target pick), an
  injectable ``lookup`` callable and the configured ``radius_deg`` (the pure
  layer is settings-agnostic: the app injects the value read from the
  settings, see :func:`seestar_controller.ui.settings.comp_search_radius_deg`).
  :meth:`~SuggestionController.refresh` runs the cone search (radius-filtered,
  sorted by the active :attr:`~SuggestionController.sort_mode` — nearest-first
  by default, optionally by magnitude or by closeness of magnitude to the
  target pick, issue 07), :meth:`~SuggestionController.add_suggestion` adds
  one as a comp pick, :meth:`~SuggestionController.set_radius` changes the
  configured radius (re-searching when a target is set), and listeners get
  frozen :class:`SuggestionSnapshot`\\ s on every change (idempotent
  registration, isolated listener exceptions — the same pattern as
  :class:`~.picking.PickController`).

Conventions (documented choices):

- **The radius is authoritative here too:** the catalog already filters its
  cone server- and client-side, but the controller re-filters every returned
  star with :func:`~seestar_controller.catalog.coords.angular_distance`
  (``distance <= radius``, RA-0 seam safe) and sorts the suggestions by the
  active sort mode (:data:`SORT_DISTANCE` — nearest-first — by default;
  :data:`SORT_MAGNITUDE` / :data:`SORT_CLOSEST_MAG`, issue 07) — so a
  mocked/foreign ``lookup`` cannot leak out-of-radius stars.
- **Issue 08 — suggestions are limited to the open frame's FOV:** the default
  radius is :data:`DEFAULT_COMP_SEARCH_RADIUS_DEG` = 0.5 deg (the S50 FOV is
  well under 1.5 deg across), and when the pick controller's current image
  has a celestial WCS, every suggestion is marked
  :attr:`CompSuggestion.in_frame` via
  :func:`~seestar_controller.photometry.picking.frame_contains_sky` (the
  ``sky_to_pixel`` pixel must lie inside the frame). Out-of-frame suggestions
  stay listed but are greyed out in the panel and
  :meth:`~SuggestionController.add_suggestion` refuses them; the snapshot
  carries :attr:`SuggestionSnapshot.frame_fov_deg` (the WCS-derived FOV
  radius of the open frame) and :attr:`SuggestionSnapshot.out_of_frame_count`.
- **Catalog failures are a snapshot error state, not an exception:**
  :meth:`~SuggestionController.refresh` catches ANY exception from the
  ``lookup`` callable (e.g. :class:`~seestar_controller.catalog.facade.CatalogUnavailableError`
  when offline with no cache) and stores a clean one-line message in
  :attr:`SuggestionSnapshot.error` with an empty suggestion list; the
  controller stays usable and the next :meth:`~SuggestionController.refresh`
  recovers. No traceback ever escapes.
- **No WCS on the frame -> a "plate-solve first" hint, not an error (ticket
  05):** raw Seestar subs have no celestial WCS, so a target picked on them
  is pixel-only (``coord=None``). Catalog assist needs the target's SKY
  position, so :meth:`~SuggestionController.refresh` then skips the catalog
  lookup entirely and surfaces :data:`NO_WCS_HINT` in
  :attr:`SuggestionSnapshot.error` — a clear hint tying into the astrometry
  spec, never an exception; picking itself is unaffected
  (:meth:`~seestar_controller.photometry.picking.PickController.pick_at`
  always works in pixel space).
- **Blocking call:** :meth:`~SuggestionController.refresh` runs the catalog
  lookup inline (network, up to the catalog timeout) — call it off the Qt
  main loop; the widget layer (:mod:`seestar_controller.qt`) runs it on a worker
  thread and marshals the listener notifications back with
  the Qt main-loop marshalling.
- **Adding a suggestion:** :meth:`~SuggestionController.add_suggestion` converts
  the suggestion's sky coord to a pixel via
  :func:`~seestar_controller.photometry.picking.sky_to_pixel` against the
  current frame WCS (through
  :meth:`~seestar_controller.photometry.picking.PickController.add_at_sky`,
  ``snap=False`` by default — a catalog position is already precise) and adds
  it as a ``"comp"`` pick with the star's name as label. A suggestion whose
  position maps outside the frame, or that is already a comp, raises
  :class:`SuggestionError`.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from seestar_controller.catalog.coords import J2000Coord, angular_distance
from seestar_controller.store.stars import ROLE_COMP

from .picking import (
    PhotometryError,
    PickController,
    PickSession,
    StarPickSpec,
    frame_contains_sky,
    frame_fov_radius_deg,
)

logger = logging.getLogger(__name__)


class SuggestionError(PhotometryError):
    """Any catalog-assist failure — a :class:`~.picking.PhotometryError` (hence
    a :class:`ValueError`) with a clear message: a bad radius, a bad
    suggestion index, no pick controller / image to add a comp to, a duplicate
    comp, or a sky->pixel conversion that failed or landed outside the frame."""


#: Default comp-search radius, in degrees (mirrors the settings default,
#: ``ui.state.DEFAULT_COMP_SEARCH_RADIUS_DEG`` — the app injects the configured
#: value; this is the fallback for standalone use). Issue 08: 0.5 deg, not
#: 1.5 — the Seestar S50 FOV is well under 1.5 deg across, so the historical
#: 1.5 deg default searched far outside the open frame; when the open frame
#: has a celestial WCS, suggestions are additionally limited to the frame
#: footprint anyway (see :attr:`CompSuggestion.in_frame`).
DEFAULT_COMP_SEARCH_RADIUS_DEG = 0.5

#: Largest comp-search radius accepted, in degrees (mirrors the catalog's cone
#: limit, ``catalog.standards.MAX_RADIUS_DEG``).
MAX_COMP_SEARCH_RADIUS_DEG = 180.0

#: Tolerance (degrees) when re-filtering the catalog result against the radius,
#: so a star exactly ON the cone edge is not lost to floating-point drift (the
#: WCS round-trip alone contributes ~1e-6 deg of noise).
_RADIUS_EPSILON_DEG = 1e-6

#: Two sky positions closer than this (degrees) are the same star — used to
#: reject adding the same suggestion twice as a comp.
_SAME_STAR_EPSILON_DEG = 1e-9

#: The hint surfaced in :attr:`SuggestionSnapshot.error` when the target pick
#: has no sky coordinates because the frame has no usable WCS (a raw Seestar
#: sub — ticket 05): catalog assist needs a plate-solved frame.
NO_WCS_HINT = (
    "the target pick has no sky coordinates — this frame has no WCS (no "
    "celestial CTYPE cards); plate-solve it first (astrometry) to use catalog "
    "assist"
)


#: The injectable catalog callable: ``lookup(coord, radius_deg) -> sequence of
#: standard-star-like objects`` (anything with ``name`` / ``coord`` /
#: ``magnitude`` / ``band`` attributes — e.g.
#: :class:`~seestar_controller.catalog.standards.StandardStar`).
LookupFn = Callable[[Any, float], Sequence[Any]]

#: The injectable search runner: ``search_runner()`` is called instead of
#: running :meth:`SuggestionController.refresh` inline when a search is
#: triggered automatically (target pick changed, radius changed with a target
#: set). Default None -> run inline (synchronous). The widget layer sets this
#: to its worker-thread search, so the blocking catalog lookup never runs on
#: the Qt main loop.
SearchRunner = Callable[[], Any]

#: Sort mode: **nearest first** — by ``distance_deg`` from the target pick.
#: This is the default (the historical behavior).
SORT_DISTANCE = "distance"

#: Sort mode: **brightest first** — by ``magnitude`` ascending; suggestions
#: with unknown magnitude sort last (the catalog's ``_sort_stars``
#: convention), the name as tie-break.
SORT_MAGNITUDE = "magnitude"

#: Sort mode: **closest in magnitude to the target pick** — by
#: ``abs(magnitude - target_magnitude)`` using the controller's
#: :attr:`~SuggestionController.target_magnitude` (unknown magnitudes last,
#: name tie-break); when no target magnitude is set it falls back to
#: nearest-first (issue 07).
SORT_CLOSEST_MAG = "closest_mag"

#: All valid sort modes, in dropdown order.
SORT_MODES = (SORT_DISTANCE, SORT_MAGNITUDE, SORT_CLOSEST_MAG)

#: A suggestion sort mode — one of :data:`SORT_MODES`.
SuggestionSortMode = Literal["distance", "magnitude", "closest_mag"]


def default_standards_lookup(coord: Any, radius_deg: float) -> Sequence[Any]:
    """The default ``lookup`` callable: the catalog facade's cached,
    offline-graceful
    :meth:`~seestar_controller.catalog.facade.Catalog.lookup_standards`.

    The facade is imported INSIDE the function, so importing this pure module
    never instantiates a :class:`~seestar_controller.catalog.facade.Catalog`
    or touches the network; failures raise the catalog taxonomy
    (:class:`~seestar_controller.catalog.facade.CatalogUnavailableError`
    etc.), which :meth:`SuggestionController.refresh` turns into a clean
    snapshot error state.
    """
    from seestar_controller.catalog.facade import Catalog

    return Catalog().lookup_standards(coord, radius_deg)


def _validate_radius(value: Any) -> float:
    """Validate a comp-search radius (degrees): a real number (not a bool, not
    a string) in ``(0, MAX_COMP_SEARCH_RADIUS_DEG]``; returns the float.
    Raises :class:`SuggestionError` otherwise."""
    if isinstance(value, (bool, str)):
        raise SuggestionError(f"radius_deg must be a number, got {value!r}")
    try:
        radius = float(value)
    except (TypeError, ValueError):
        raise SuggestionError(f"radius_deg must be a number, got {value!r}") from None
    if not math.isfinite(radius) or not 0.0 < radius <= MAX_COMP_SEARCH_RADIUS_DEG:
        raise SuggestionError(
            f"radius_deg must be in (0, {MAX_COMP_SEARCH_RADIUS_DEG:g}] degrees, got {value!r}"
        )
    return radius


def _validate_sort_mode(value: Any) -> str:
    """Validate a suggestion sort mode: one of :data:`SORT_MODES`; returns it.
    Raises :class:`SuggestionError` otherwise."""
    if not isinstance(value, str) or value not in SORT_MODES:
        raise SuggestionError(f"sort_mode must be one of {SORT_MODES}, got {value!r}")
    return value


def _validate_target_magnitude(value: Any) -> float | None:
    """Validate the reference magnitude for :data:`SORT_CLOSEST_MAG`: a
    finite real number (not a bool) or None; returns the float (None
    passed through). Raises :class:`SuggestionError` otherwise."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SuggestionError(f"target_magnitude must be a finite number or None, got {value!r}")
    return float(value)


def _suggestion_sort_key(
    suggestion: CompSuggestion, mode: str, target_magnitude: float | None
) -> tuple[Any, ...]:
    """The sort key of one suggestion under ``mode`` (one of
    :data:`SORT_MODES`), with ``target_magnitude`` as the reference for
    :data:`SORT_CLOSEST_MAG`:

    - ``SORT_DISTANCE`` — ``(distance_deg, name)``: nearest first (default);
    - ``SORT_MAGNITUDE`` — ``(mag unknown, magnitude, name)``: brightest
      first, unknown magnitudes last;
    - ``SORT_CLOSEST_MAG`` — ``(mag unknown, abs(magnitude - target_mag),
      name)`` when a target magnitude is set, else the distance key
      (graceful fallback when the target pick's magnitude is unknown).

    The name tie-break keeps the order deterministic.
    """
    if mode == SORT_MAGNITUDE:
        mag = suggestion.magnitude
        return (mag is None, mag if mag is not None else 0.0, suggestion.name)
    if mode == SORT_CLOSEST_MAG and target_magnitude is not None:
        mag = suggestion.magnitude
        delta = abs(mag - target_magnitude) if mag is not None else 0.0
        return (mag is None, delta, suggestion.name)
    return (suggestion.distance_deg, suggestion.name)


@dataclass(frozen=True)
class CompSuggestion:
    """One frozen catalog suggestion: a standard star near the target.

    - ``name`` — the catalog name (e.g. ``"APASS 12345678"``);
    - ``coord`` — the J2000 position;
    - ``magnitude`` — the star's magnitude in ``band`` (None when unknown);
    - ``band`` — the photometric band of ``magnitude`` (e.g. ``"V"``);
    - ``distance_deg`` — the great-circle distance from the target, in degrees;
    - ``in_frame`` — whether the star's sky position falls inside the open
      frame's footprint (issue 08, via
      :func:`~seestar_controller.photometry.picking.frame_contains_sky` against
      the pick controller's current image WCS). True when the footprint is
      undeterminable (no image / no WCS) — appended with a default, so
      positional construction stays compatible. Out-of-frame suggestions are
      listed (the panel greys them out) but can never be added as comps.
    """

    name: str
    coord: J2000Coord
    magnitude: float | None
    band: str
    distance_deg: float
    in_frame: bool = True

    def describe(self) -> str:
        """The one-line label: ``"APASS 12345678 — V 12.34 — 0.042° away"``
        (plus ``" — outside the frame"`` when :attr:`in_frame` is False)."""
        mag = f"{self.band} {self.magnitude:.2f}" if self.magnitude is not None else f"{self.band} ?"
        suffix = " — outside the frame" if not self.in_frame else ""
        return f"{self.name} — {mag} — {self.distance_deg:.4f}° away{suffix}"


@dataclass(frozen=True)
class SuggestionSnapshot:
    """The frozen snapshot of a :class:`SuggestionController`, handed to the
    listeners on every change.

    - ``target`` — the target pick's J2000 coord (None when no target is
      picked yet);
    - ``radius_deg`` — the configured comp-search radius;
    - ``suggestions`` — the suggestions, sorted by the active sort mode (see
      ``sort_mode``), as a tuple;
    - ``error`` — a clean one-line message when the assist cannot run: the
      last catalog lookup failed (e.g. offline with no cache), OR the target
      pick has no sky coordinates because the frame has no WCS
      (:data:`NO_WCS_HINT` — plate-solve first, ticket 05); None when
      healthy — never a traceback;
    - ``sort_mode`` — the active sort mode (one of :data:`SORT_MODES`;
      default :data:`SORT_DISTANCE`, the historical nearest-first order) —
      appended with a default, so positional construction stays compatible;
    - ``frame_fov_deg`` — the open frame's FOV radius in degrees (issue 08,
      via :func:`~seestar_controller.photometry.picking.frame_fov_radius_deg`
      on the pick controller's current image); None when the frame has no
      usable WCS / no image — appended with a default;
    - ``out_of_frame_count`` — how many of the ``suggestions`` fall outside
      the open frame's footprint (``in_frame=False``; greyed out and not
      addable in the panel); 0 when the footprint is undeterminable —
      appended with a default.
    """

    target: J2000Coord | None
    radius_deg: float
    suggestions: tuple[CompSuggestion, ...]
    error: str | None
    sort_mode: str = SORT_DISTANCE
    frame_fov_deg: float | None = None
    out_of_frame_count: int = 0


#: A suggestion listener: called with a frozen :class:`SuggestionSnapshot` on
#: any change.
SuggestListener = Callable[[SuggestionSnapshot], None]


def _star_coord(star: Any) -> J2000Coord | None:
    """Extract a :class:`J2000Coord` from a standard-star-like object (its
    ``coord`` attribute, or ``ra_deg``/``dec_deg``); None when unusable."""
    coord = getattr(star, "coord", None)
    if isinstance(coord, J2000Coord):
        return coord
    ra = getattr(star, "ra_deg", None)
    dec = getattr(star, "dec_deg", None)
    if ra is not None and dec is not None:
        try:
            return J2000Coord(ra_deg=float(ra), dec_deg=float(dec))
        except Exception:  # CoordinateError is a ValueError; be lenient with fakes  # noqa: BLE001
            return None
    if isinstance(coord, (tuple, list)) and len(coord) == 2:
        try:
            return J2000Coord(ra_deg=float(coord[0]), dec_deg=float(coord[1]))
        except (TypeError, ValueError):
            return None
    return None


class SuggestionController:
    """The catalog-assist controller: standard-star suggestions around the
    target pick, and adding them as comp picks.

    - ``picker_controller`` — the shared
      :class:`~seestar_controller.photometry.picking.PickController`; the
      suggestion controller follows it (listens to its snapshots) and
      re-searches whenever the target pick changes (its sky coord, or a
      pixel-only target appearing on a frame without WCS — ticket 05). May
      be None (standalone) and attached later with :meth:`attach_picker`.
    - ``lookup`` — the injectable catalog callable ``lookup(coord,
      radius_deg) -> sequence of standard stars`` (default:
      :func:`default_standards_lookup`, the lazy catalog facade). Tests mock
      this — no network.
    - ``radius_deg`` — the configured comp-search radius in degrees
      (default :data:`DEFAULT_COMP_SEARCH_RADIUS_DEG`); the pure layer is
      settings-agnostic — the app injects the value read from the settings.
    - ``search_runner`` — optional :data:`SearchRunner`: called instead of
      running :meth:`refresh` inline when a search is triggered automatically
      (target pick changed, radius changed with a target set). Default None
      -> inline (synchronous). The widget layer sets its worker-thread search
      here, so the blocking catalog lookup never runs on the Qt main loop.
      Settable via the :attr:`search_runner` property.
    - ``sort_mode`` — how the suggestions are sorted, one of
      :data:`SORT_MODES` (default :data:`SORT_DISTANCE` = the historical
      nearest-first order; issue 07 also offers :data:`SORT_MAGNITUDE` and
      :data:`SORT_CLOSEST_MAG`). Settable via the :attr:`sort_mode` property —
      changing it re-sorts the current suggestions client-side (no catalog
      re-lookup) and notifies.
    - ``target_magnitude`` — the reference magnitude for
      :data:`SORT_CLOSEST_MAG` ("closest in magnitude to the target pick"):
      a finite number or None (default None = unknown, in which case
      :data:`SORT_CLOSEST_MAG` falls back to nearest-first). Settable via the
      :attr:`target_magnitude` property.

    Operations: :meth:`refresh` (run the cone search for the current target —
    synchronous/blocking, call it off the main loop), :meth:`add_suggestion`
    (add suggestion ``index`` as a comp pick), :meth:`set_radius`,
    :meth:`attach_picker`. Every change notifies the listeners with a frozen
    :class:`SuggestionSnapshot`; listener exceptions are isolated (logged,
    never propagated), mirroring :class:`~.picking.PickController`.
    """

    def __init__(
        self,
        picker_controller: PickController | None = None,
        *,
        lookup: LookupFn | None = None,
        radius_deg: float = DEFAULT_COMP_SEARCH_RADIUS_DEG,
        search_runner: SearchRunner | None = None,
        sort_mode: str = SORT_DISTANCE,
        target_magnitude: float | None = None,
    ) -> None:
        self._picker: PickController | None = None
        self._lookup: LookupFn = lookup if lookup is not None else default_standards_lookup
        self._radius = _validate_radius(radius_deg)
        self._search_runner: SearchRunner | None = search_runner
        self._sort_mode = _validate_sort_mode(sort_mode)
        self._target_magnitude = _validate_target_magnitude(target_magnitude)
        self._target: J2000Coord | None = None
        self._has_target: bool = False
        self._suggestions: tuple[CompSuggestion, ...] = ()
        self._out_of_frame_count: int = 0
        self._error: str | None = None
        self._listeners: list[SuggestListener] = []
        if picker_controller is not None:
            self.attach_picker(picker_controller)

    # -- reading ---------------------------------------------------------------

    @property
    def picker_controller(self) -> PickController | None:
        """The pick controller this suggestion controller follows (if any)."""
        return self._picker

    @property
    def radius_deg(self) -> float:
        """The configured comp-search radius, in degrees."""
        return self._radius

    @property
    def search_runner(self) -> SearchRunner | None:
        """The injectable search runner used for automatic searches (None ->
        :meth:`refresh` runs inline). Settable — the widget layer sets its
        worker-thread search here."""
        return self._search_runner

    @search_runner.setter
    def search_runner(self, runner: SearchRunner | None) -> None:
        self._search_runner = runner

    @property
    def sort_mode(self) -> str:
        """The active suggestion sort mode, one of :data:`SORT_MODES`
        (default :data:`SORT_DISTANCE` — nearest-first, the historical
        behavior). Settable: changing it re-sorts the current suggestions
        client-side (no catalog re-lookup) and notifies the listeners."""
        return self._sort_mode

    @sort_mode.setter
    def sort_mode(self, mode: str) -> None:
        mode = _validate_sort_mode(mode)
        if mode == self._sort_mode:
            return
        self._sort_mode = mode
        self._resort()

    @property
    def target_magnitude(self) -> float | None:
        """The reference magnitude for :data:`SORT_CLOSEST_MAG` ("closest in
        magnitude to the target pick"): a finite number or None (default None
        = unknown — the mode then falls back to nearest-first). Settable:
        changing it re-sorts (when relevant) and notifies."""
        return self._target_magnitude

    @target_magnitude.setter
    def target_magnitude(self, magnitude: float | None) -> None:
        magnitude = _validate_target_magnitude(magnitude)
        if magnitude == self._target_magnitude:
            return
        self._target_magnitude = magnitude
        self._resort()

    def _resort(self) -> None:
        """Re-sort the current suggestions under the active
        :attr:`sort_mode` / :attr:`target_magnitude` (client-side only — no
        catalog re-lookup) and notify the listeners."""
        self._suggestions = tuple(
            sorted(
                self._suggestions,
                key=lambda s: _suggestion_sort_key(s, self._sort_mode, self._target_magnitude),
            )
        )
        self._notify()

    @property
    def target(self) -> J2000Coord | None:
        """The current target coord (None when no target is picked)."""
        return self._target

    @property
    def suggestions(self) -> tuple[CompSuggestion, ...]:
        """The suggestions, sorted by the active :attr:`sort_mode` (a tuple
        snapshot; nearest-first by default)."""
        return self._suggestions

    @property
    def error(self) -> str | None:
        """The last catalog failure as a clean message (None when healthy)."""
        return self._error

    @property
    def frame_fov_radius_deg(self) -> float | None:
        """The open frame's FOV radius in degrees (issue 08) — the
        half-diagonal of the pick controller's current image on the sky, via
        :func:`~seestar_controller.photometry.picking.frame_fov_radius_deg`;
        None when there is no image or it has no usable celestial WCS (a raw
        Seestar sub) — never raises."""
        image = self._picker.image if self._picker is not None else None
        return frame_fov_radius_deg(image)

    @property
    def out_of_frame_count(self) -> int:
        """How many of the current :attr:`suggestions` fall outside the open
        frame's footprint (issue 08; ``in_frame=False``) — 0 when the
        footprint is undeterminable."""
        return self._out_of_frame_count

    @property
    def snapshot(self) -> SuggestionSnapshot:
        """The frozen :class:`SuggestionSnapshot` of the current state."""
        return SuggestionSnapshot(
            target=self._target,
            radius_deg=self._radius,
            suggestions=self._suggestions,
            error=self._error,
            sort_mode=self._sort_mode,
            frame_fov_deg=self.frame_fov_radius_deg,
            out_of_frame_count=self._out_of_frame_count,
        )

    # -- listeners ---------------------------------------------------------------

    @property
    def listeners(self) -> tuple[SuggestListener, ...]:
        """The registered observer callbacks, in registration order."""
        return tuple(self._listeners)

    def add_listener(self, listener: SuggestListener) -> SuggestListener:
        """Register an observer callback (idempotent); returns it, so it can
        be used as a decorator. The listener receives a frozen
        :class:`SuggestionSnapshot` on any change."""
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener: SuggestListener) -> None:
        """Unregister an observer callback (no-op when not registered)."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self) -> None:
        """Hand a frozen snapshot to every listener; a failing listener is
        logged and isolated (never breaks the others or the caller)."""
        snapshot = self.snapshot
        for listener in list(self._listeners):
            try:
                listener(snapshot)
            except Exception:
                logger.exception("photometry suggestion listener failed")

    # -- picker following ----------------------------------------------------------

    def attach_picker(self, picker_controller: PickController) -> None:
        """Follow ``picker_controller``: register as its listener and
        re-search whenever the target pick changes (via the
        :attr:`search_runner` when set, else inline) — also once immediately
        (inline) when a target is already picked. Re-attaching detaches the
        previous picker first."""
        if self._picker is not None:
            self._picker.remove_listener(self._on_pick_session)
        self._picker = picker_controller
        picker_controller.add_listener(self._on_pick_session)
        if self._target_state(picker_controller) != (self._has_target, self._target):
            self.refresh()

    def detach_picker(self) -> None:
        """Stop following the pick controller (the suggestions are kept)."""
        if self._picker is not None:
            self._picker.remove_listener(self._on_pick_session)
            self._picker = None

    @staticmethod
    def _target_of(picker: PickController | None) -> J2000Coord | None:
        """The target pick's sky coord of ``picker`` (None when absent)."""
        if picker is None:
            return None
        target = picker.target
        return target.coord if target is not None else None

    @classmethod
    def _target_state(cls, picker: PickController | None) -> tuple[bool, J2000Coord | None]:
        """The ``(has_target, coord)`` state of ``picker``: a pixel-only target
        pick (no WCS on the frame, ticket 05) counts as a target with coord
        None — distinct from no target at all."""
        if picker is None:
            return (False, None)
        target = picker.target
        if target is None:
            return (False, None)
        return (True, target.coord)

    def _on_pick_session(self, session: PickSession) -> None:
        """Pick-controller listener: re-search when the target pick changed
        (coord changed, a target appeared/disappeared, or the target became
        pixel-only — no WCS on the frame)."""
        target_pick = next((p for p in session.picks if p.role == "target"), None)
        state = (True, target_pick.coord) if target_pick is not None else (False, None)
        if state != (self._has_target, self._target):
            self._request_search()

    def _request_search(self) -> None:
        """Trigger a search: via the injectable :attr:`search_runner` when set
        (the widget layer's worker thread), else inline via :meth:`refresh`."""
        if self._search_runner is not None:
            self._search_runner()
        else:
            self.refresh()

    # -- radius ----------------------------------------------------------------------

    def set_radius(self, radius_deg: float) -> float:
        """Set the configured comp-search radius (validated, see
        :func:`_validate_radius`); returns it. When a target is set the search
        is re-run with the new radius immediately (via the :attr:`search_runner`
        when set), otherwise the listeners are just notified. Notifies."""
        radius = _validate_radius(radius_deg)
        if radius == self._radius:
            return radius
        self._radius = radius
        if self._has_target:
            self._request_search()
        else:
            self._notify()
        return radius

    # -- searching ---------------------------------------------------------------------

    def refresh(self) -> SuggestionSnapshot:
        """Run the catalog cone search for the current target pick and update
        the state; returns the new frozen :class:`SuggestionSnapshot`.

        - no target picked (or no picker attached) -> empty suggestions,
          ``target=None``, no error;
        - a target picked WITHOUT sky coordinates (the frame has no usable
          WCS — a raw Seestar sub, ticket 05) -> empty suggestions and
          :data:`NO_WCS_HINT` in :attr:`SuggestionSnapshot.error` ("plate-solve
          first"); the catalog ``lookup`` is NOT called and nothing raises;
        - the ``lookup`` callable is called as ``lookup(target, radius_deg)``;
          ANY exception it raises (e.g.
          :class:`~seestar_controller.catalog.facade.CatalogUnavailableError`
          offline with no cache) is caught and surfaced as a clean one-line
          :attr:`SuggestionSnapshot.error` with an empty suggestion list —
          never a traceback, and the controller stays usable;
        - the returned stars are re-filtered against the radius
          (:func:`~seestar_controller.catalog.coords.angular_distance`) and
          sorted by the active :attr:`sort_mode` (:data:`SORT_DISTANCE`
          nearest-first by default; :data:`SORT_MAGNITUDE` /
          :data:`SORT_CLOSEST_MAG`, issue 07, sort client-side by magnitude);
          malformed entries (no usable coord) are skipped;
        - issue 08: each suggestion is marked with
          :attr:`CompSuggestion.in_frame` — whether its sky position falls
          inside the open frame's footprint
          (:func:`~seestar_controller.photometry.picking.frame_contains_sky`
          against the pick controller's current image). Out-of-frame stars
          stay listed (the panel greys them out) but are never addable, and
          :attr:`SuggestionSnapshot.out_of_frame_count` counts them; when the
          current frame has no usable WCS the footprint is undeterminable and
          every suggestion is marked in-frame (True).

        Notifies the listeners. NOTE: blocks on the catalog lookup — call off
        the main loop.
        """
        has_target, coord = self._target_state(self._picker)
        self._has_target = has_target
        self._target = coord
        if coord is None:
            self._suggestions = ()
            self._out_of_frame_count = 0
            # a pixel-only target (no WCS on the frame) gets the plate-solve
            # hint; no target at all stays a clean empty state (ticket 05)
            self._error = NO_WCS_HINT if has_target else None
            self._notify()
            return self.snapshot
        target = coord
        try:
            stars = self._lookup(target, self._radius)
        except Exception as exc:  # catalog taxonomy included; never BaseException  # noqa: BLE001
            logger.warning("catalog comp lookup failed: %s", exc)
            self._suggestions = ()
            self._out_of_frame_count = 0
            self._error = f"catalog lookup failed: {exc}"
            self._notify()
            return self.snapshot
        image = self._picker.image if self._picker is not None else None
        suggestions: list[CompSuggestion] = []
        for star in stars or ():
            coord = _star_coord(star)
            if coord is None:
                logger.warning("skipping malformed catalog star %r (no coord)", star)
                continue
            distance = angular_distance(target, coord)
            if distance > self._radius + _RADIUS_EPSILON_DEG:
                continue  # outside the configured radius
            name = getattr(star, "name", None)
            if not name:
                name = f"RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°"
            magnitude = getattr(star, "magnitude", None)
            if magnitude is not None:
                try:
                    magnitude = float(magnitude)
                except (TypeError, ValueError):
                    magnitude = None
            band = getattr(star, "band", None) or "V"
            # issue 08: mark whether the star is inside the open frame's
            # footprint (None = undeterminable, no WCS on the current frame
            # -> treated as in-frame, the radius filter still applies)
            in_frame = frame_contains_sky(image, coord)
            suggestions.append(
                CompSuggestion(
                    name=str(name),
                    coord=coord,
                    magnitude=magnitude,
                    band=str(band),
                    distance_deg=distance,
                    in_frame=in_frame if in_frame is not None else True,
                )
            )
        suggestions.sort(
            key=lambda s: _suggestion_sort_key(s, self._sort_mode, self._target_magnitude)
        )
        self._suggestions = tuple(suggestions)
        self._out_of_frame_count = sum(1 for s in suggestions if not s.in_frame)
        self._error = None
        self._notify()
        return self.snapshot

    # -- adding a suggestion as a comp ---------------------------------------------------

    def _normalize_index(self, index: Any) -> int:
        """Validate an index into the suggestions (int, in range, negatives
        allowed); raises :class:`SuggestionError`."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise SuggestionError(f"index must be an int, got {index!r}")
        n = len(self._suggestions)
        if index < 0:
            index += n
        if not 0 <= index < n:
            raise SuggestionError(f"index {index} out of range for {n} suggestions")
        return index

    def add_suggestion(self, index: int) -> StarPickSpec:
        """Add the suggestion at ``index`` as a COMP pick; returns the new
        :class:`~seestar_controller.photometry.picking.StarPickSpec`.

        The suggestion's sky coord is converted to a 0-based pixel via
        :func:`~seestar_controller.photometry.picking.sky_to_pixel` against the
        current frame's WCS (through
        :meth:`~seestar_controller.photometry.picking.PickController.add_at_sky`,
        ``snap=False`` — a catalog position is already precise) and added with
        the star's name as label; comps accumulate (ticket-01 semantics).

        Raises :class:`SuggestionError` when there is no pick controller, no
        image, the position maps outside the frame (issue 08: the suggestion
        is marked ``in_frame=False``), the index is bad, or the star is
        already a comp pick (the underlying :class:`~.picking.PickingError`
        is chained).
        """
        idx = self._normalize_index(index)
        suggestion = self._suggestions[idx]
        if self._picker is None:
            raise SuggestionError(
                "no pick controller attached — attach_picker() first (the app "
                "wires the shared PickController)"
            )
        if not suggestion.in_frame:
            raise SuggestionError(
                f"cannot add suggestion {suggestion.name!r} as a comp: its sky "
                "position maps outside the open frame's footprint (FOV) — only "
                "in-frame stars are addable"
            )
        for pick in self._picker.comps:
            if pick.coord is not None and pick.coord.separation(suggestion.coord) < _SAME_STAR_EPSILON_DEG:
                raise SuggestionError(
                    f"{suggestion.name!r} is already a comp pick — not added twice"
                )
        try:
            return self._picker.add_at_sky(
                suggestion.coord, role=ROLE_COMP, label=suggestion.name, snap=False
            )
        except PhotometryError as exc:
            raise SuggestionError(
                f"cannot add suggestion {suggestion.name!r} as a comp: {exc}"
            ) from exc
