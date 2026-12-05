"""Planning mode (ticket 01) — the PURE schedule core (headless).

Covers ``seestar_controller.observing.planning`` (``plan_schedule`` —
estimated start/end per job incl. the fixed slew overhead, sunrise clamping
with warnings) and the per-entry ``duration_s`` on
:class:`~seestar_controller.observing.queue.QueueEntry` (validation,
propagation through ``resolved`` / ``duplicate`` / ``resolve_names`` / the
controller), plus ``sunrise_for`` (the visibility/astropy sunrise limit for
the default location + night date) and the package boundary (the planning
module stays pure and light: no gi / PySide6 / link / astropy at import).
"""

import datetime
import subprocess
import sys

import pytest

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.observing import (
    JOB_DROPPED,
    JOB_OK,
    JOB_SHORTENED,
    JOB_STATUSES,
    SLEW_OVERHEAD_S,
    PlanQueue,
    PlanQueueController,
    QueueEntry,
    QueueError,
    SchedulePlan,
    format_clock,
    format_duration,
    plan_schedule,
    resolve_names,
    sunrise_for,
)
from seestar_controller.visibility import Site, sun_rise_set

UTC = datetime.UTC
COORD_A = J2000Coord.from_hours(5.5, -5.0)
COORD_B = J2000Coord.from_hours(10.0, 20.0)

START = datetime.datetime(2026, 1, 15, 22, 0, tzinfo=UTC)


def entry_a(**kwargs) -> QueueEntry:
    return QueueEntry(coord=COORD_A, **kwargs)


def entry_b(**kwargs) -> QueueEntry:
    return QueueEntry(coord=COORD_B, **kwargs)


# --- QueueEntry.duration_s validation + propagation ---------------------------------


def test_duration_s_defaults_to_none_and_validates():
    e = entry_a()
    assert e.duration_s is None
    assert entry_a(duration_s=90).duration_s == 90.0
    assert entry_a(duration_s=0.5).duration_s == 0.5
    for bad in (0, -5, float("inf"), float("nan"), True, "60"):
        with pytest.raises(QueueError):
            entry_a(duration_s=bad)


def test_format_duration():
    assert format_duration(None) == "—"
    assert format_duration(45) == "45 s"
    assert format_duration(900) == "15 min"
    assert format_duration(5400) == "1.5 h"


def test_resolved_and_duplicate_carry_duration():
    resolved = QueueEntry.resolved("M 42", COORD_A, duration_s=3600, exposure_s=30, gain=80)
    assert resolved.duration_s == 3600.0
    q = PlanQueue([resolved])
    assert q.duplicate(0).duration_s == 3600.0


def test_resolve_names_propagates_duration():
    q = PlanQueue([QueueEntry(name="M 42", duration_s=1800)])
    report = resolve_names(q, lambda name: COORD_A)
    assert report.ok
    assert q[0].duration_s == 1800.0 and q[0].coord == COORD_A


def test_controller_add_passes_duration():
    c = PlanQueueController(resolver=lambda name: COORD_A)
    assert c.add_by_name("M 42", duration_s=600).duration_s == 600.0
    assert c.add_by_coords("5.5", "-5.0", duration_s=120).duration_s == 120.0
    assert c.add_resolved("M 42", COORD_A, duration_s=60).duration_s == 60.0


# --- plan_schedule: estimated start/end incl. slew overhead ---------------------------


def test_plan_schedule_estimated_times_with_slew_overhead():
    entries = (entry_a(duration_s=5400), entry_b(duration_s=900))  # 1.5 h, 15 min
    plan = plan_schedule(entries, START)
    assert isinstance(plan, SchedulePlan)
    assert plan.start == START and plan.sunrise is None and not plan.clamped
    assert plan.warnings == ()
    assert len(plan.jobs) == 2
    # each job pays the fixed slew overhead BEFORE it starts
    job0, job1 = plan.jobs
    assert job0.status == JOB_OK and job0.duration_s == 5400.0
    assert job0.start == START + datetime.timedelta(seconds=SLEW_OVERHEAD_S)
    assert job0.end == job0.start + datetime.timedelta(seconds=5400)
    assert job1.start == job0.end + datetime.timedelta(seconds=SLEW_OVERHEAD_S)
    assert job1.end == job1.start + datetime.timedelta(seconds=900)
    assert plan.end == job1.end
    assert plan.total_duration_s == 6300.0
    assert plan.runnable_jobs == plan.jobs
    # row rendering: duration + HH:MM–HH:MM
    assert format_clock(job0.start) == "22:01"
    assert "1.5 h" in job0.describe() and "22:01–23:31" in job0.describe()
    assert "15 min" in job1.describe() and "23:32–23:47" in job1.describe()


def test_plan_schedule_zero_overhead_and_entry_without_duration():
    entries = (entry_a(), entry_b(duration_s=60))
    plan = plan_schedule(entries, START, slew_overhead_s=0)
    assert plan.jobs[0].start == START  # no overhead: first job starts at start
    assert plan.jobs[0].duration_s == 0.0  # no duration -> 0 s job
    assert plan.jobs[1].start == START
    assert plan.jobs[1].end == START + datetime.timedelta(seconds=60)


def test_plan_schedule_naive_start_is_read_as_local():
    naive = datetime.datetime(2026, 1, 15, 22, 0)
    plan = plan_schedule((entry_a(duration_s=60),), naive)
    aware = plan_schedule((entry_a(duration_s=60),), naive.astimezone())
    assert plan.jobs[0].start == aware.jobs[0].start
    assert plan.jobs[0].start.tzinfo is not None


def test_plan_schedule_rejects_bad_input():
    with pytest.raises(TypeError):
        plan_schedule(("not an entry",), START)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        plan_schedule((entry_a(),), "22:00")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError):
        plan_schedule((entry_a(),), START, slew_overhead_s=-1)


# --- plan_schedule: sunrise clamping ----------------------------------------------------


def test_plan_schedule_sunrise_shortens_and_drops_with_warnings():
    sunrise = datetime.datetime(2026, 1, 16, 0, 30, tzinfo=UTC)
    entries = (
        entry_a(duration_s=3600),  # 22:01–23:01 ok
        entry_b(duration_s=3600),  # 23:02–00:02 ok
        entry_a(duration_s=3600),  # 00:03–01:03 -> shortened to end 00:30
        entry_b(duration_s=600),  # starts 00:31 >= sunrise -> dropped
    )
    plan = plan_schedule(entries, START, sunrise=sunrise)
    assert plan.sunrise == sunrise and plan.clamped
    statuses = [job.status for job in plan.jobs]
    assert statuses == [JOB_OK, JOB_OK, JOB_SHORTENED, JOB_DROPPED]
    assert JOB_STATUSES == (JOB_OK, JOB_SHORTENED, JOB_DROPPED)
    shortened = plan.jobs[2]
    assert shortened.end == sunrise
    assert shortened.duration_s == pytest.approx(27 * 60.0)
    assert shortened.warning is not None and "shortened" in shortened.warning
    dropped = plan.jobs[3]
    assert dropped.duration_s == 0.0 and dropped.start == dropped.end
    assert dropped.warning is not None and "dropped" in dropped.warning
    assert len(plan.warnings) == 2
    assert plan.end == sunrise
    assert plan.runnable_jobs == plan.jobs[:3]
    assert "⚠" in shortened.describe() and "✕" in dropped.describe()


def test_plan_schedule_sunrise_boundary_exact_end_is_not_clamped():
    # a job ending exactly AT sunrise is fine; starting exactly at sunrise drops
    sunrise = START + datetime.timedelta(seconds=SLEW_OVERHEAD_S + 600)
    entries = (entry_a(duration_s=600), entry_b(duration_s=60))
    plan = plan_schedule(entries, START, sunrise=sunrise)
    assert plan.jobs[0].status == JOB_OK  # ends exactly at sunrise
    assert plan.jobs[1].status == JOB_DROPPED  # starts at/after sunrise


def test_plan_schedule_all_jobs_dropped_past_sunrise():
    sunrise = START  # sunrise already at the plan start
    plan = plan_schedule((entry_a(duration_s=60), entry_b(duration_s=60)), START, sunrise=sunrise)
    assert all(job.status == JOB_DROPPED for job in plan.jobs)
    assert plan.runnable_jobs == ()
    assert plan.end == START and plan.total_duration_s == 0.0
    assert len(plan.warnings) == 2


def test_plan_schedule_naive_sunrise_is_read_as_local():
    naive = datetime.datetime(2026, 1, 16, 0, 30)
    plan = plan_schedule((entry_a(duration_s=10**9),), START, sunrise=naive)
    assert plan.jobs[0].status == JOB_SHORTENED
    assert plan.jobs[0].end == naive.astimezone()


# --- sunrise_for (visibility/astropy) ----------------------------------------------------

MUNICH = Site(48.137, 11.575, 520.0, "Europe/Berlin")
NIGHT = datetime.date(2026, 1, 15)


def test_sunrise_for_matches_visibility_sun_rise_set():
    sr = sunrise_for(MUNICH, NIGHT)
    assert sr is not None and sr.tzinfo is not None
    reference = sun_rise_set(MUNICH, NIGHT)
    assert reference.sunrise is not None
    assert abs((sr - MUNICH.local_time(reference.sunrise)).total_seconds()) < 1e-6
    # Munich mid-January: sunrise around 08:00 local
    assert sr.astimezone(MUNICH.tzinfo()).hour == 8


def test_sunrise_for_defaults_to_todays_night_and_polar_night_is_none():
    now = datetime.datetime(2026, 1, 15, 22, 0, tzinfo=datetime.UTC)
    sr = sunrise_for(MUNICH, now=now)
    assert sr is not None
    # polar night (Tromsø in December): the sun never rises -> no limit
    tromso = Site(69.6492, 18.9553, 0.0, "Europe/Oslo")
    assert sunrise_for(tromso, datetime.date(2025, 12, 15)) is None


# --- package boundary (subprocess) --------------------------------------------------------


def test_planning_module_stays_pure_and_light():
    """Importing the observing package + the planning module must not pull
    gi / PySide6 / the link / the ui / astropy (the visibility import in
    ``sunrise_for`` is lazy)."""
    code = (
        "import sys;"
        "import seestar_controller.observing;"
        "import seestar_controller.observing.planning;"
        "assert 'gi' not in sys.modules, 'gi imported';"
        "assert 'PySide6' not in sys.modules, 'PySide6 imported';"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.ui' not in sys.modules, 'ui imported eagerly';"
        "assert 'seestar_controller.visibility' not in sys.modules, 'visibility imported eagerly';"
        "assert 'astropy' not in sys.modules, 'astropy imported eagerly';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout
