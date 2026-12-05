"""The planning-mode schedule core — the PURE layer of planning mode (ticket
``.scratch/planning-mode/issues/01-timed-schedule.md``).

This module turns a :class:`~.queue.PlanQueue` into a **timed job schedule**
(GLOSSARY.md: **Planning mode**): every :class:`~.queue.QueueEntry` carries a
per-entry ``duration_s``, and from an editable plan start time each job gets an
**estimated start → end clock time** — the start time, plus each job's fixed
slew overhead (:data:`SLEW_OVERHEAD_S`) and the cumulative durations of the
jobs before it. A **sunrise limit** (the morning sunrise at the default
location for the night date, computed via :mod:`seestar_controller.visibility`
— astropy, see :func:`sunrise_for`) clamps the schedule at planning time:
jobs ending after sunrise are **shortened**, jobs starting after sunrise are
**dropped**, each with a warning in the returned :class:`SchedulePlan`.

This module is PURE like :mod:`.queue`: **no ``gi``, no PySide6, no link** —
stdlib + :mod:`.queue` only, so it is fully unit-testable headless (a
subprocess test enforces the boundary). The astropy visibility import is
**lazy** (inside :func:`sunrise_for`), so importing this module never pulls
astropy into ``sys.modules``.

What lives here:

- :data:`SLEW_OVERHEAD_S` — the fixed per-job slew overhead (seconds) included
  in every job's estimated start;
- :func:`plan_schedule` — the estimated schedule: :class:`PlannedJob` per
  queue entry (start/end datetimes, effective duration, status ``ok`` /
  ``shortened`` / ``dropped``, warning) collected in a :class:`SchedulePlan`;
- :func:`sunrise_for` — the sunrise limit for a site + night date as an aware
  local :class:`datetime.datetime` (lazy astropy via
  :func:`seestar_controller.visibility.planner.sun_rise_set`); ``None`` on a
  polar night (no limit then);
- :func:`format_clock` — the ``HH:MM`` row rendering of an estimated time.

Execution of the schedule is app-orchestrated by
:class:`~.plan_runner.PlanRunner` (executor layer — NOT the firmware's
ViewPlan, which has no per-item exposure/gain): per job goto → apply the
entry's exposure/gain → stack for the duration → next; hard-stopped at
sunrise; the plan ends with ``scope_park`` → wait ``ScopeHome`` →
``pi_shutdown``.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .queue import QueueEntry, format_duration

#: The fixed per-job slew overhead (seconds) included in every job's
#: estimated start: each job is preceded by a goto, so its observing window
#: starts one overhead after the previous job ended (and after the plan
#: start for the first job).
SLEW_OVERHEAD_S = 60.0

#: Job status: the job runs as planned.
JOB_OK = "ok"
#: Job status: the job would end after sunrise — shortened to end at sunrise.
JOB_SHORTENED = "shortened"
#: Job status: the job would start after sunrise — dropped from the schedule.
JOB_DROPPED = "dropped"

#: All job statuses.
JOB_STATUSES: tuple[str, str, str] = (JOB_OK, JOB_SHORTENED, JOB_DROPPED)


def _as_local_aware(value: datetime.datetime, name: str) -> datetime.datetime:
    """Normalize a datetime to an aware one: a naive datetime is read as
    local wall-clock time (:meth:`datetime.datetime.astimezone`)."""
    if not isinstance(value, datetime.datetime):
        raise TypeError(f"{name} must be a datetime.datetime, got {value!r}")
    if value.tzinfo is None:
        return value.astimezone()
    return value


def _label(entry: QueueEntry) -> str:
    """The short job label: the entry name, else its RA-Dec string."""
    if entry.name is not None:
        return entry.name
    coord = entry.coord
    if coord is not None:
        return f"RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°"
    return "?"


@dataclass(frozen=True)
class PlannedJob:
    """One job of the estimated schedule (planning mode).

    - ``index`` — the queue index of the entry;
    - ``entry`` — the :class:`~.queue.QueueEntry` (target + exposure/gain +
      duration);
    - ``duration_s`` — the EFFECTIVE duration in seconds (after sunrise
      clamping; a dropped job has 0);
    - ``start`` / ``end`` — the estimated start/end clock times (aware
      datetimes; equal for a dropped job);
    - ``status`` — one of :data:`JOB_STATUSES`;
    - ``warning`` — the clamping warning (shortened/dropped), else ``None``.
    """

    index: int
    entry: QueueEntry
    duration_s: float
    start: datetime.datetime
    end: datetime.datetime
    status: str
    warning: str | None

    @property
    def label(self) -> str:
        """The short job label (entry name, else its position)."""
        return _label(self.entry)

    def describe(self) -> str:
        """The one-line planning row: ``label | duration | HH:MM–HH:MM``
        plus a warning marker for clamped jobs."""
        text = (
            f"{self.label} | {format_duration(self.duration_s)} | "
            f"{format_clock(self.start)}–{format_clock(self.end)}"
        )
        if self.status == JOB_SHORTENED:
            text += " ⚠ shortened at sunrise"
        elif self.status == JOB_DROPPED:
            text += " ✕ dropped (after sunrise)"
        return text


@dataclass(frozen=True)
class SchedulePlan:
    """The estimated schedule of a whole queue from a plan start time.

    - ``start`` — the (aware) plan start time the estimates are computed
      from;
    - ``slew_overhead_s`` — the per-job slew overhead used;
    - ``sunrise`` — the sunrise limit (aware datetime) the plan was clamped
      against, or ``None`` when no limit applied;
    - ``jobs`` — one :class:`PlannedJob` per queue entry, in queue order
      (dropped jobs included, so the UI can show them greyed).
    """

    start: datetime.datetime
    slew_overhead_s: float
    sunrise: datetime.datetime | None
    jobs: tuple[PlannedJob, ...]

    @property
    def warnings(self) -> tuple[str, ...]:
        """All clamping warnings (one per shortened/dropped job), in order."""
        return tuple(job.warning for job in self.jobs if job.warning is not None)

    @property
    def clamped(self) -> bool:
        """Whether the sunrise limit shortened or dropped any job."""
        return any(job.status != JOB_OK for job in self.jobs)

    @property
    def runnable_jobs(self) -> tuple[PlannedJob, ...]:
        """The jobs that will actually run (status != ``dropped``), in order."""
        return tuple(job for job in self.jobs if job.status != JOB_DROPPED)

    @property
    def end(self) -> datetime.datetime:
        """The estimated end of the last runnable job (the plan start when
        every job was dropped)."""
        runnable = self.runnable_jobs
        return runnable[-1].end if runnable else self.start

    @property
    def total_duration_s(self) -> float:
        """The sum of the effective job durations (without slew overheads)."""
        return sum(job.duration_s for job in self.runnable_jobs)


def plan_schedule(
    entries: Iterable[QueueEntry],
    start: datetime.datetime,
    *,
    slew_overhead_s: float = SLEW_OVERHEAD_S,
    sunrise: datetime.datetime | None = None,
) -> SchedulePlan:
    """Compute the estimated schedule of ``entries`` from ``start``.

    Each job's estimated window starts one ``slew_overhead_s`` after the
    previous job ended (the first job one overhead after ``start`` — the
    goto to it): ``job.start = cursor + slew_overhead_s``,
    ``job.end = job.start + entry.duration_s`` (an entry without a duration
    contributes 0 s), then ``cursor = job.end``.

    When ``sunrise`` is given (an aware datetime — a naive one is read as
    local), the schedule is clamped: a job whose end falls after sunrise is
    **shortened** to end exactly at sunrise (warning), a job whose start
    falls at/after sunrise is **dropped** (warning, 0 s duration, consumes no
    overhead — every later job starts after sunrise too and is dropped as
    well). Without ``sunrise`` nothing is clamped.

    ``start`` may be naive (read as local wall-clock). Returns the
    :class:`SchedulePlan`.
    """
    start = _as_local_aware(start, "start")
    if isinstance(slew_overhead_s, bool) or not isinstance(slew_overhead_s, (int, float)):
        raise TypeError(f"slew_overhead_s must be a number, got {slew_overhead_s!r}")
    overhead = float(slew_overhead_s)
    if not overhead >= 0.0:
        raise ValueError(f"slew_overhead_s must be >= 0, got {slew_overhead_s!r}")
    if sunrise is not None:
        sunrise = _as_local_aware(sunrise, "sunrise")
    jobs: list[PlannedJob] = []
    cursor = start
    for index, entry in enumerate(entries):
        if not isinstance(entry, QueueEntry):
            raise TypeError(f"entries must be QueueEntry objects, got {entry!r}")
        cursor = cursor + datetime.timedelta(seconds=overhead)
        job_start = cursor
        duration = float(entry.duration_s) if entry.duration_s is not None else 0.0
        job_end = job_start + datetime.timedelta(seconds=duration)
        status = JOB_OK
        warning: str | None = None
        if sunrise is not None:
            if job_start >= sunrise:
                status = JOB_DROPPED
                warning = (
                    f"{_label(entry)} starts {format_clock(job_start)} at/after sunrise "
                    f"{format_clock(sunrise)} — dropped"
                )
                job_end = job_start
                duration = 0.0
                cursor = job_start  # a dropped job consumes no further time
            elif job_end > sunrise:
                status = JOB_SHORTENED
                duration = (sunrise - job_start).total_seconds()
                warning = (
                    f"{_label(entry)} would end {format_clock(job_end)} after sunrise "
                    f"{format_clock(sunrise)} — shortened to {format_duration(duration)}"
                )
                job_end = sunrise
                cursor = job_end
            else:
                cursor = job_end
        else:
            cursor = job_end
        jobs.append(
            PlannedJob(
                index=index,
                entry=entry,
                duration_s=duration,
                start=job_start,
                end=job_end,
                status=status,
                warning=warning,
            )
        )
    return SchedulePlan(
        start=start, slew_overhead_s=overhead, sunrise=sunrise, jobs=tuple(jobs)
    )


def format_clock(value: datetime.datetime) -> str:
    """The ``HH:MM`` rendering of an estimated clock time (local)."""
    return value.strftime("%H:%M")


def sunrise_for(
    site: Any,
    night: Any = None,
    *,
    now: datetime.datetime | None = None,
) -> datetime.datetime | None:
    """The sunrise limit of the night at ``site`` as an aware LOCAL
    :class:`datetime.datetime`, or ``None`` on a polar night (no sunrise that
    night — no limit).

    ``site`` is a :class:`~seestar_controller.visibility.site.Site` (or a
    settings mapping, see :meth:`~seestar_controller.visibility.site.Site.from_settings`).
    ``night`` defaults to the local date of ``now`` (default: the current
    local time) at the site — the night the plan runs in; the sunrise is the
    morning crossing of the night window that follows. The astropy
    computation is imported lazily, so importing this module stays light.
    """
    from seestar_controller.visibility.planner import sun_rise_set
    from seestar_controller.visibility.site import Site

    if not isinstance(site, Site):
        site = Site.from_settings(site)
    if now is None:
        now = datetime.datetime.now().astimezone()
    now = _as_local_aware(now, "now")
    if night is None:
        night = now.astimezone(site.tzinfo()).date()
    rise_set = sun_rise_set(site, night)
    if rise_set.sunrise is None:
        return None
    return site.local_time(rise_set.sunrise)
