"""Widget-layer tests for the PySide6 Photometry page — star picker +
catalog-comps panel + results panel (pyside6-migration ticket 04, porting
tests/test_photometry_widgets.py from GTK) — these SKIP when PySide6 is not
installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures
are synthetic tmp projects, the catalog lookup / name resolver / plate
solver are mocked.

What is asserted when they run: the wiring —
``build_view("photometry", picker_controller=..., viewer_controller=...,
suggest_controller=..., run_controller=...)`` hands the shared controllers to
the Photometry page (standalone construction creates its own), and the window
passes the app's shared photometry controllers down to the page; the page has
one workflow tab per ``PHOTOMETRY_TABS`` ("Pick stars" / "Run photometry" /
"Variables" — the Variables tab ported by pyside6-migration ticket 08; the
Movers tab moved to the Science ▸ Astrometry page in ui-layout ticket 07)
and ``select_tab`` switches them. The
:class:`~seestar_controller.qt.star_picker.StarPickerView` — opening a stack
shows the preview on the :class:`~seestar_controller.qt.star_picker.PickCanvas`,
a click (widget coords from ``image_to_widget``) picks a star with the
dropdown's role, ``pick_marks()`` returns one aperture mark per pick, the
radius spin updates the controller's aperture, Save picks persists the picks
into the project, the role selector offers Target / Comp / Check, the go-to
entry places a pick at sky coords or a resolved name (mocked resolver), and
the hover readout shows the RA/Dec of the hovered pixel. The
:class:`~seestar_controller.qt.suggestions_panel.SuggestionsPanel` with a
MOCKED catalog lookup — lists the suggestions after a (worker-thread) search,
Add adds the star as a comp pick at its WCS pixel, the sort combo re-sorts
client-side, a catalog failure shows as a clean error status, and
out-of-frame suggestions are greyed with a disabled Add button. The
:class:`~seestar_controller.qt.results_view.ResultsPanel` — after a run the
per-frame table lists one row per measurement and the matplotlib scatter
carries one point per lightcurve point, the Run / Solve buttons run on worker
threads (progress + listener notifications marshalled onto the Qt main
thread through ``QTimer.singleShot(0, QApplication.instance(), cb)`` — never
blocking the main loop), a failed run shows a clean error status, clicking a
table row toggles the outlier exclusion (``set_excluded``) refreshing both
the table and the plot, the WCS coverage label follows the batch solve
(including the low-confidence warning), and the check-star series +
target-minus-check toggle come from the last run's ``frame_results``.
"""

import io
import sys
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import numpy as np
import pytest
from astropy.io import fits as pyfits

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt
from PySide6.QtWidgets import QApplication

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.catalog.facade import CatalogUnavailableError
from seestar_controller.catalog.standards import StandardStar
from seestar_controller.enhance import ViewerController
from seestar_controller.photometry import (
    SORT_CLOSEST_MAG,
    SORT_DISTANCE,
    SORT_MAGNITUDE,
    SORT_MODES,
    PickController,
    PickingError,
    RunController,
    SuggestionController,
    SuggestionError,
    sky_to_pixel,
)
from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    StarPick,
    close_session,
    create_project,
    lightcurve,
    list_frames,
    list_sessions,
    list_solved_frames,
    load_star_picks,
    save_frame_quality,
    save_star_picks,
    start_session,
    store_frame,
)

T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)
DATE1 = "2026-11-20T22:00:00.000"


def frozen(dt: datetime):
    return lambda: dt


def wcs_header() -> dict:
    """A plain-dict FITS header with a simple CAR WCS (astropy.wcs.WCS)."""
    from astropy.wcs import WCS

    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---CAR", "DEC--CAR"]
    w.wcs.crval = [83.0, 22.0]
    w.wcs.crpix = [33.0, 33.0]
    w.wcs.cdelt = [-0.001, 0.001]
    return dict(w.to_header())


def synthetic_image(
    size: int = 64, seed: int = 1, *, extra_stars: tuple[tuple[int, int, float], ...] = ()
) -> np.ndarray:
    """A small synthetic stack image (background + Gaussian star peaks).
    ``extra_stars`` appends more ``(cy, cx, peak)`` stars (used for the check
    star, check-star-plot ticket 02)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size]
    data = np.full((size, size), 10.0, dtype=np.float64)
    stars = ((30, 40, 8000.0), (16, 16, 5000.0), (50, 12, 3000.0)) + tuple(extra_stars)
    for cy, cx, peak in stars:
        data = data + peak * np.exp(-(((yy - cy) ** 2 + (xx - cx) ** 2) / 8.0))
    data = data + rng.normal(0.0, 1.0, size=(size, size))
    return np.ascontiguousarray(data, dtype=np.float32)


def fits_bytes(data: np.ndarray, *, date_obs: str = DATE1, obj: str = "M 42") -> bytes:
    hdu = pyfits.PrimaryHDU(data=data)
    hdu.header["DATE-OBS"] = date_obs
    hdu.header["EXPTIME"] = 10.0
    hdu.header["GAIN"] = 50
    hdu.header["OBJECT"] = obj
    for key, value in wcs_header().items():
        hdu.header[key] = value
    buf = io.BytesIO()
    pyfits.HDUList([hdu]).writeto(buf)
    return buf.getvalue()


def pump(qapp, rounds: int = 10) -> None:
    """Drain the Qt event loop (runs the queued zero-timer ``invoke_on_main``
    callbacks — offscreen there is no real main loop running in tests). A
    zero-timer posted before the first round fires in that round; a few extra
    rounds drain chained timer -> render -> timer sequences."""
    for _ in range(rounds):
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.002)


def _drain_run(qapp, thread, timeout: float = 30.0) -> None:
    """Pump the Qt event loop while the run/solve worker thread is alive (the
    loop runs the marshalled store calls + renders), then join + final drain."""
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        pump(qapp, 2)
        time.sleep(0.005)
    thread.join(timeout=10.0)
    assert not thread.is_alive()
    pump(qapp)


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def project(tmp_path):
    """A tmp project with one session and one stored WCS stack."""
    p = create_project("M 42 night", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    store_frame(
        p,
        session,
        KIND_STACK,
        fits_bytes(synthetic_image(64), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    yield p
    p.close()


@pytest.fixture()
def viewer_controller(project):
    vc = ViewerController(project)
    vc.refresh_stacks()
    return vc


@pytest.fixture()
def picker_controller(viewer_controller):
    return PickController(viewer_controller=viewer_controller)


def _mock_lookup(stars):
    """A mocked catalog callable (no network in widget tests)."""

    def lookup(coord, radius_deg):
        return list(stars)

    return lookup


#: On-frame standard stars near the widget-test target pixel (40, 30) -> sky
#: (82.992, 21.998) on the widget wcs_header (crpix 33,33): A 0.012 deg away,
#: B ~0.0046 deg away (both inside the 64x64 frame).
WIDGET_STAR_A = StandardStar(
    name="APASS A", coord=J2000Coord(ra_deg=82.992, dec_deg=22.01), magnitude=11.2, band="V", distance_deg=0.0
)
WIDGET_STAR_B = StandardStar(
    name="APASS B", coord=J2000Coord(ra_deg=82.997, dec_deg=21.998), magnitude=13.4, band="R", distance_deg=0.0
)


@pytest.fixture()
def suggest_controller(picker_controller):
    """A catalog-assist controller with a MOCKED (empty) lookup — the default
    would hit the real catalog; tests override ``_lookup`` as needed."""
    return SuggestionController(picker_controller, lookup=_mock_lookup([]))


@pytest.fixture()
def picker(qapp, picker_controller, viewer_controller, suggest_controller):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.star_picker import StarPickerView

    w = StarPickerView(
        picker_controller=picker_controller,
        viewer_controller=viewer_controller,
        suggest_controller=suggest_controller,
        invoke_on_main=invoke_on_main,
    )
    yield w
    w.deleteLater()


def _join_search(panel) -> None:
    """Wait for the panel's worker-thread search (if any) to finish."""
    thread = panel._search_thread
    if thread is not None:
        thread.join(timeout=10.0)


# ---------------------------------------------------------------------------
# Wiring: build_view + the app window
# ---------------------------------------------------------------------------


def test_build_view_photometry_wires_controllers(qapp):
    from seestar_controller.qt.photometry_view import PhotometryPage
    from seestar_controller.qt.views import build_view

    vc = ViewerController()
    pc = PickController(viewer_controller=vc)
    sc = SuggestionController(pc, lookup=_mock_lookup([]))
    rc = RunController(picker_controller=pc)
    page = build_view(
        "photometry",
        picker_controller=pc,
        viewer_controller=vc,
        suggest_controller=sc,
        run_controller=rc,
    )
    assert isinstance(page, PhotometryPage)
    assert page.view_id == "photometry"
    assert page.picker_controller is pc
    assert page.viewer_controller is vc
    assert page.suggest_controller is sc
    assert page.run_controller is rc
    assert page.picker_widget.controller is pc
    assert page.picker_widget.viewer_controller is vc
    assert page.picker_widget.suggest_controller is sc
    assert page.picker_widget.suggestions_panel.controller is sc
    assert page.results_panel.controller is rc
    assert page.save_button is page.picker_widget.save_button
    # standalone: no controllers passed -> the page creates its own, the pick
    # controller following the page's own viewer controller
    standalone = build_view("photometry")
    assert isinstance(standalone, PhotometryPage)
    assert standalone.picker_controller is not pc
    assert standalone.picker_controller.viewer_controller is standalone.viewer_controller
    assert standalone.suggest_controller.picker_controller is standalone.picker_controller
    assert standalone.run_controller.picker_controller is standalone.picker_controller
    assert standalone.results_panel.controller is standalone.run_controller
    standalone.deleteLater()


def test_photometry_page_has_three_workflow_tabs(qapp):
    from seestar_controller.qt.photometry_view import PHOTOMETRY_TABS, PhotometryPage
    from seestar_controller.qt.views import build_view

    page = build_view("photometry")
    assert isinstance(page, PhotometryPage)
    # ui-layout ticket 07: the Movers tab moved to the Science ▸ Astrometry
    # page — the Photometry page keeps Pick stars / Run photometry / Variables
    assert PHOTOMETRY_TABS == (
        ("pick", "Pick stars"),
        ("run", "Run photometry"),
        ("variables", "Variables"),
    )
    assert not hasattr(page, "mover_overlay")
    assert not hasattr(page, "mover_controller")
    tabs = page.tab_widget
    assert tabs.count() == 3
    assert [tabs.tabText(i) for i in range(3)] == [t for _id, t in PHOTOMETRY_TABS]
    assert tabs.widget(0) is page.picker_widget
    assert tabs.widget(1) is page.results_panel
    # pyside6-migration ticket 08: the Variables tab is the real overlay
    # view, not a placeholder
    assert tabs.widget(2) is page.variable_scan_view
    # switching tabs switches the visible page
    assert tabs.currentWidget() is page.picker_widget
    page.select_tab("run")
    assert tabs.currentWidget() is page.results_panel
    page.select_tab("variables")
    assert tabs.currentWidget() is page.variable_scan_view
    page.deleteLater()


def test_window_passes_shared_photometry_controllers_down(qapp, tmp_path):
    from seestar_controller.astrometry import SolveController
    from seestar_controller.enhance import EditorController
    from seestar_controller.gaia import CrossmatchController
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.app import SeestarWindow, invoke_on_main
    from seestar_controller.qt.photometry_view import PhotometryPage
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import (
        NotificationBus,
        NotificationController,
    )
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

    # a lightweight namespace mirroring SeestarQtApplication's attributes (the
    # session-scoped qapp is the QApplication — Qt allows only one)
    state = AppState(tmp_path / "settings.json")
    settings = SettingsController(state)
    connection = ConnectionController(settings, invoke_on_main=invoke_on_main)
    bus = NotificationBus()
    notifications = NotificationController(bus, connection, invoke_on_main=invoke_on_main)
    queue_controller = PlanQueueController()
    observe_controller = ObserveController(
        connection, queue_controller, bus, invoke_on_main=invoke_on_main
    )
    viewer_controller = ViewerController()
    editor_controller = EditorController(viewer_controller, invoke_on_main=invoke_on_main)
    crossmatch_controller = CrossmatchController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    solve_controller = SolveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    picker_controller = PickController(viewer_controller=viewer_controller)
    suggest_controller = SuggestionController(picker_controller=picker_controller)
    run_controller = RunController(
        picker_controller=picker_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 06: the shared analysis-page controllers
    from seestar_controller.analysis import LightcurveController, PeriodController

    lightcurve_controller = LightcurveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    period_controller = PeriodController(
        lightcurve_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 07: the shared quality controller (the
    # Lightcurve page's session-quality section follows the viewer controller)
    from seestar_controller.frame_quality import QualityController

    quality_controller = QualityController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 08: the shared overlay controllers (the
    # Variables tab of the Photometry page and — since ui-layout ticket 07 —
    # the Movers overlay of the Science ▸ Astrometry page follow the viewer
    # controller)
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.variable_scan import ScanController

    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    scan_controller = ScanController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 09: the shared H-R diagram controller (the
    # H-R diagram page follows the viewer controller)
    from seestar_controller.hr_diagram import HrDiagramController

    hr_diagram_controller = HrDiagramController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 10: the shared drift controller (the Observe
    # page's drift plot follows the viewer controller)
    from seestar_controller.astrometry import DriftController

    drift_controller = DriftController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    app = SimpleNamespace(
        qt_app=qapp,
        state=state,
        settings_controller=settings,
        connection_controller=connection,
        notification_bus=bus,
        notification_controller=notifications,
        queue_controller=queue_controller,
        observe_controller=observe_controller,
        viewer_controller=viewer_controller,
        editor_controller=editor_controller,
        crossmatch_controller=crossmatch_controller,
        solve_controller=solve_controller,
        picker_controller=picker_controller,
        suggest_controller=suggest_controller,
        run_controller=run_controller,
        lightcurve_controller=lightcurve_controller,
        period_controller=period_controller,
        quality_controller=quality_controller,
        mover_controller=mover_controller,
        scan_controller=scan_controller,
        hr_diagram_controller=hr_diagram_controller,
        drift_controller=drift_controller,
    )
    window = SeestarWindow(app.qt_app, app.state, **{
        k: getattr(app, k)
        for k in (
            "settings_controller",
            "connection_controller",
            "notification_bus",
            "queue_controller",
            "observe_controller",
            "viewer_controller",
            "editor_controller",
            "crossmatch_controller",
            "solve_controller",
            "picker_controller",
            "suggest_controller",
            "run_controller",
            "mover_controller",
            "scan_controller",
            "lightcurve_controller",
            "period_controller",
            "quality_controller",
            "hr_diagram_controller",
            "drift_controller",
        )
    })
    try:
        assert window.picker_controller is picker_controller
        assert window.suggest_controller is suggest_controller
        assert window.run_controller is run_controller
        # pyside6-migration ticket 08: the shared overlay controllers
        assert window.mover_controller is mover_controller
        assert window.scan_controller is scan_controller
        page = window.view_page("photometry")
        assert isinstance(page, PhotometryPage)
        assert page.picker_controller is picker_controller
        assert page.viewer_controller is viewer_controller
        assert page.suggest_controller is suggest_controller
        assert page.run_controller is run_controller
        assert page.scan_controller is scan_controller
        assert page.picker_widget.controller is picker_controller
        assert page.results_panel.controller is run_controller
        assert page.variable_scan_view.controller is scan_controller
        # ui-layout ticket 07: the Movers overlay is NOT on the Photometry
        # page anymore — it lives on the Science ▸ Astrometry page, wired
        # to the same shared mover controller
        assert not hasattr(page, "mover_overlay")
        from seestar_controller.qt.movers_view import MoversPage

        movers_page = window.view_page("movers")
        assert isinstance(movers_page, MoversPage)
        assert movers_page.mover_controller is mover_controller
        assert movers_page.viewer_controller is viewer_controller
        assert movers_page.mover_overlay.controller is mover_controller
        # the app's settings observer keeps the comp-search radius in sync
        from seestar_controller.qt.app import SeestarQtApplication
        from seestar_controller.ui.settings import comp_search_radius_deg

        fake_app = SimpleNamespace(suggest_controller=suggest_controller)
        SeestarQtApplication._on_settings_changed(
            fake_app,  # ty: ignore[invalid-argument-type]
            {"photometry_comp_search_radius_deg": "0.25"},
        )
        assert suggest_controller.radius_deg == pytest.approx(0.25)
        assert comp_search_radius_deg({}) == pytest.approx(0.5)  # the default
    finally:
        window.toasts.detach()
        window.close()
        window.deleteLater()


# ---------------------------------------------------------------------------
# Star picker: stack list + preview + click-to-pick + aperture + save + roles
# ---------------------------------------------------------------------------


def test_picker_lists_stacks_and_open_stack_shows_preview(qapp, picker, viewer_controller):
    assert picker.row_count() == 1
    assert "M 42" in picker.row_label(0)
    assert picker.row_subtitle(0).startswith("<b>stack</b>")
    assert not picker.canvas.has_image()  # nothing open yet
    assert picker.preview_stack.currentWidget() is picker.placeholder
    image = viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    assert picker.controller.image is image  # followed the viewer
    assert picker.canvas.has_image()
    assert picker.preview_stack.currentWidget() is picker.canvas
    assert "64x64" in picker.info_label.text()


@pytest.fixture()
def mixed_project(tmp_path):
    """Issue 05 fixture: a project with TWO subs interleaved with a stack —
    the subs would bury the stack in an unfiltered list."""
    p = create_project("M 42 mixed", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    sub1 = store_frame(
        p, session, KIND_SUB,
        fits_bytes(synthetic_image(32, seed=21), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=22), date_obs="2026-11-20T22:00:10.000", obj="M 42"),
        meta={"target": "M 42"},
    )
    sub2 = store_frame(
        p, session, KIND_SUB,
        fits_bytes(synthetic_image(32, seed=23), date_obs="2026-11-20T22:00:20.000", obj="M 42"),
        meta={"target": "M 42"},
    )
    yield p, [sub1, sub2]
    p.close()


def test_picker_lists_stacks_only_by_default_show_all_lists_subs(qapp, mixed_project):
    from seestar_controller.qt.star_picker import StarPickerView

    p, subs = mixed_project
    vc = ViewerController(p)
    vc.refresh_stacks()
    pc = PickController(viewer_controller=vc)
    w = StarPickerView(picker_controller=pc, viewer_controller=vc)
    try:
        pump(qapp)
        assert w.row_count() == 1  # the stack only
        assert not w.show_all_button.isChecked()
        w.show_all_button.setChecked(True)
        pump(qapp)
        assert vc.show_all
        assert w.row_count() == 3  # stack + 2 subs
        # selecting the oldest row (newest-first list: sub2, stack, sub1)
        # opens that sub via the viewer controller
        w.list_widget.setCurrentRow(2)
        pump(qapp)
        assert vc.current_stack is not None and vc.current_stack.kind == KIND_SUB
        assert vc.current_stack.frame_id == subs[0].id
    finally:
        w.deleteLater()


def test_click_picks_star_with_dropdown_role(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    # role selector: 0 = Target, 1 = Comp
    picker.role_dropdown.setCurrentIndex(0)
    wx, wy = picker.image_to_widget(40, 30)  # the bright star at (x=40, y=30)
    picker._on_canvas_clicked(wx, wy)
    pump(qapp)
    assert len(picker.controller.picks) == 1
    target = picker.controller.target
    assert target is not None and target.label == "Target"
    assert target.x == pytest.approx(40.0, abs=1.0)  # snapped onto the star
    assert target.coord is not None
    # a comp click with the dropdown on "Comp"
    picker.role_dropdown.setCurrentIndex(1)
    wx, wy = picker.image_to_widget(16, 16)
    picker._on_canvas_clicked(wx, wy)
    pump(qapp)
    assert [p.label for p in picker.controller.comps] == ["Comp A"]
    # widget->image mapping round-trips through the CONTAIN transform
    x, y = picker.widget_to_image(*picker.image_to_widget(50.0, 12.0))
    assert (x, y) == pytest.approx((50.0, 12.0), abs=1e-6)


def test_aperture_marks_one_per_pick(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    assert picker.pick_marks() == ()
    for x, y, role in ((40, 30, "target"), (16, 16, "comp"), (50, 12, "comp")):
        picker.controller.pick_at(x, y, role)
    pump(qapp)
    marks = picker.pick_marks()
    assert len(marks) == 3
    roles = [m[5] for m in marks]
    assert roles == ["target", "comp", "comp"]
    # radii follow the session aperture (defaults 4 / 8 / 12 px, scaled to the
    # preview size — the 64px image is shown at <= 1024px, so scale >= 1)
    for _wx, _wy, radius, sky_in, sky_out, _role, _label in marks:
        assert radius > 0 and sky_in > radius and sky_out > sky_in
    # changing the radius spin updates the controller + the marks
    picker.radius_spin.setValue(10.0)
    pump(qapp)
    assert picker.controller.aperture.radius_px == 10.0
    assert picker.pick_marks()[0][2] > marks[0][2]


def test_save_button_persists_picks_into_project(qapp, picker, viewer_controller, project):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    picker.controller.set_project(project)
    picker.controller.pick_at(40, 30, "target", label="Target")
    picker.controller.pick_at(16, 16, "comp", label="Comp A")
    picker.controller.pick_at(50, 12, "comp", label="Comp B")
    pump(qapp)
    assert load_star_picks(project) == []
    picker.save_button.click()
    pump(qapp)
    stored = load_star_picks(project)
    assert [p.role for p in stored] == ["target", "comp", "comp"]
    assert [p.label for p in stored] == ["Target", "Comp A", "Comp B"]
    assert stored[0].ra_deg is not None
    assert "saved 3" in picker.status_label.text()


def test_role_dropdown_has_check_and_check_pick_persists(qapp, picker, viewer_controller, project):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    # the role selector offers Target / Comp / Check
    assert [picker.role_dropdown.itemText(i) for i in range(picker.role_dropdown.count())] == [
        "Target",
        "Comp",
        "Check",
    ]
    # set the project FIRST (set_project loads the stored picks, replacing
    # the session's), then pick target + comp + check via dropdown + clicks
    picker.controller.set_project(project)
    for index, (x, y) in ((0, (40, 30)), (1, (16, 16)), (2, (50, 12))):
        picker.role_dropdown.setCurrentIndex(index)
        wx, wy = picker.image_to_widget(x, y)
        picker._on_canvas_clicked(wx, wy)
        pump(qapp)
    picks = picker.controller.picks
    assert [p.role for p in picks] == ["target", "comp", "check"]
    check = picker.controller.check
    assert check is not None and check.label == "Check"
    assert check.x == pytest.approx(50.0, abs=1.0)  # snapped onto the star
    # the overlay carries one mark per pick, the check one included
    assert [m[5] for m in picker.pick_marks()] == ["target", "comp", "check"]
    assert "check set" in picker.info_label.text()
    # Save picks persists the check star via store.stars (load order:
    # target -> check -> comps)
    picker.save_button.click()
    pump(qapp)
    stored = load_star_picks(project)
    assert [p.role for p in stored] == ["target", "check", "comp"]
    assert [p.label for p in stored] == ["Target", "Check", "Comp A"]
    assert "saved 3" in picker.status_label.text()
    assert project.config["star_picks"]["check"]["role"] == "check"


# ---------------------------------------------------------------------------
# Issue 06: go-to entry + hover sky-coord readout
# ---------------------------------------------------------------------------


def test_goto_entry_places_target_pick_at_sky_coords(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    picker.role_dropdown.setCurrentIndex(0)  # Target
    # wcs_header: crval (83, 22), crpix (33, 33) 1-based, cdelt (-0.001, 0.001)
    # -> sky (83, 22) is 0-based pixel (32, 32), inside the 64x64 frame;
    # 5h32m00s == 83.0 deg RA
    spec = picker.go_to("5h32m00s, +22d00m00s")
    assert spec.role == "target"
    assert spec.coord == J2000Coord(ra_deg=83.0, dec_deg=22.0)
    assert (spec.x, spec.y) == pytest.approx((32.0, 32.0), abs=1e-6)
    assert spec.label == "Target"
    assert picker.controller.target is spec
    assert [m[5] for m in picker.pick_marks()] == ["target"]  # overlay re-rendered
    # the same flow through the entry + Go button
    picker.goto_entry.setText("5.5333333 +22.0")
    picker.goto_button.click()
    pump(qapp)
    target = picker.controller.target
    assert target is not None and target.coord is not None
    assert target.coord.ra_deg == pytest.approx(83.0, abs=1e-4)
    assert "went to" in picker.status_label.text()


def test_goto_name_resolves_via_name_resolver_and_places_target(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    calls = []

    def resolver(name):
        calls.append(name)
        return J2000Coord(ra_deg=83.0, dec_deg=22.0)

    picker._name_resolver = resolver  # mocked — no network in widget tests
    picker.role_dropdown.setCurrentIndex(0)  # Target
    spec = picker.go_to("M 42")  # the synchronous API resolves through the resolver
    assert calls == ["M 42"]
    assert spec.role == "target" and spec.label == "M 42"
    assert spec.coord == J2000Coord(ra_deg=83.0, dec_deg=22.0)
    # through the entry + Go button the resolve runs on a worker thread and is
    # marshalled back to the Qt main thread (zero-timer with the QApplication
    # as context object)
    picker.goto_entry.setText("M 42")
    picker.goto_button.click()
    thread = picker._goto_thread
    assert thread is not None and thread is not threading.current_thread()
    thread.join(timeout=10.0)
    pump(qapp)  # the marshalled result places the pick
    target = picker.controller.target
    assert target is not None and target.label == "M 42"
    assert calls == ["M 42", "M 42"]


def test_goto_failures_show_clean_error_status(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    # a sky position mapping outside the 64x64 frame
    with pytest.raises(PickingError, match="outside"):
        picker.go_to("0h00m00s, +89d00m00s")
    assert picker.controller.picks == ()
    picker.goto_entry.setText("0h00m00s, +89d00m00s")
    picker.goto_button.click()
    pump(qapp)
    assert picker.controller.picks == ()
    assert "outside" in picker.status_label.text()
    assert picker.status_label.property("error") is True
    # an unresolvable name
    def failing_resolver(name):
        raise RuntimeError("offline and no cache")

    picker._name_resolver = failing_resolver
    with pytest.raises(PickingError, match="cannot resolve"):
        picker.go_to("Foo Bar")
    picker.goto_entry.setText("Foo Bar")
    picker.goto_button.click()
    thread = picker._goto_thread
    assert thread is not None
    thread.join(timeout=10.0)
    pump(qapp)
    assert picker.controller.picks == ()
    assert "cannot resolve" in picker.status_label.text()
    assert picker.status_label.property("error") is True


def test_hover_readout_shows_sky_coords(qapp, picker, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    wx, wy = picker.image_to_widget(40, 30)
    text = picker.hover_text(wx, wy)
    assert "RA 5.53" in text and "Dec +21.998" in text and "px 40.0, 30.0" in text
    coord = picker.sky_at_widget(wx, wy)
    assert coord is not None and coord.ra_deg == pytest.approx(83.0, abs=0.01)
    picker._on_canvas_hover(wx, wy)
    assert picker.hover_label.text() == text
    picker._on_canvas_hover_leave()
    assert picker.hover_label.text() == ""


# ---------------------------------------------------------------------------
# Ticket 02: catalog assist for comps (shared SuggestionController wiring +
# the SuggestionsPanel widget, with a MOCKED catalog lookup — no network)
# ---------------------------------------------------------------------------


def test_suggestions_panel_lists_suggestions_and_add_button_adds_comp(
    qapp, picker, viewer_controller, suggest_controller
):
    panel = picker.suggestions_panel
    assert panel.controller is suggest_controller
    # the panel registered its worker-thread search as the controller's runner,
    # so automatic searches never block the Qt main loop
    assert suggest_controller.search_runner == panel.search  # bound methods: == not is
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    # mock the catalog BEFORE picking the target, so the automatic search
    # (target changed -> worker thread) already uses it
    suggest_controller._lookup = _mock_lookup([WIDGET_STAR_A, WIDGET_STAR_B])
    picker.controller.pick_at(40, 30, "target", label="Target", snap=False)
    panel.run_search()  # the synchronous search the worker thread runs
    _join_search(panel)
    pump(qapp)
    # nearest-first: B (0.0043 deg from the target) before A (0.013 deg)
    assert [s.name for s in suggest_controller.suggestions] == ["APASS B", "APASS A"]
    rows = panel.suggestion_rows()
    assert len(rows) == 2
    role_index = int(Qt.ItemDataRole.UserRole)
    assert rows[0].data(role_index) == 0 and rows[1].data(role_index) == 1
    assert panel.row_add_button(0) is not None
    assert "2 standard(s)" in panel.status_label.text()
    # clicking Add converts the star's sky position to a pixel via the frame
    # WCS and adds it as a comp pick (comps accumulate, one target)
    panel.row_add_button(0).click()
    pump(qapp)
    comps = picker.controller.comps
    assert len(comps) == 1
    comp = comps[0]
    assert comp.role == "comp"
    assert comp.label == "APASS B"
    assert comp.coord == WIDGET_STAR_B.coord
    expected_x, expected_y = sky_to_pixel(picker.controller.image.header, WIDGET_STAR_B.coord)
    assert (comp.x, comp.y) == pytest.approx((expected_x, expected_y), abs=1e-6)
    assert picker.controller.target is not None and picker.controller.target.label == "Target"
    assert "added comp" in panel.status_label.text()


def test_suggestions_panel_shows_clean_error_on_catalog_failure(
    qapp, picker, viewer_controller, suggest_controller
):
    def failing_lookup(coord, radius_deg):
        raise CatalogUnavailableError("offline and no cache")

    panel = picker.suggestions_panel
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    suggest_controller._lookup = failing_lookup
    picker.controller.pick_at(40, 30, "target", label="Target", snap=False)
    panel.run_search()
    _join_search(panel)
    pump(qapp)
    assert panel.suggestion_rows() == []
    assert "offline and no cache" in panel.status_label.text()
    assert panel.status_label.property("error") is True


def test_suggestions_panel_greys_out_and_disables_out_of_frame_rows(
    qapp, picker, viewer_controller, suggest_controller
):
    """Issue 08: suggestions whose sky position falls outside the open frame's
    footprint are listed greyed with the Add button disabled (never offered as
    addable comps); in-frame rows stay normal and addable; the status line
    reports the out-of-frame count and the radius label the frame FOV."""
    # ~2 deg from the target (82.992, 21.998) — far outside the 64x64 frame
    far = StandardStar(
        name="APASS FAR",
        coord=J2000Coord(ra_deg=82.992, dec_deg=24.0),
        magnitude=10.0,
        band="V",
        distance_deg=0.0,
    )
    panel = picker.suggestions_panel
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    suggest_controller._lookup = _mock_lookup([WIDGET_STAR_A, WIDGET_STAR_B, far])
    suggest_controller.set_radius(2.5)  # wide enough to list the far star
    picker.controller.pick_at(40, 30, "target", label="Target", snap=False)
    snapshot = panel.run_search()
    _join_search(panel)
    pump(qapp)
    # nearest-first: B, A (on-frame), then FAR (off-frame)
    assert [s.name for s in snapshot.suggestions] == ["APASS B", "APASS A", "APASS FAR"]
    assert [s.in_frame for s in snapshot.suggestions] == [True, True, False]
    assert snapshot.out_of_frame_count == 1
    assert snapshot.frame_fov_deg is not None and snapshot.frame_fov_deg < 0.1
    rows = panel.suggestion_rows()
    assert len(rows) == 3
    role_in_frame = int(Qt.ItemDataRole.UserRole) + 1
    assert [r.data(role_in_frame) for r in rows] == [True, True, False]
    # the out-of-frame row is greyed and its Add button disabled
    assert panel.row_add_button(2).isEnabled() is False
    assert "utside the open frame" in panel.row_add_button(2).toolTip()
    # the in-frame rows keep an enabled Add button
    assert panel.row_add_button(0).isEnabled() is True
    assert panel.row_add_button(1).isEnabled() is True
    # the status line reports the out-of-frame count; the radius label the FOV
    assert "(1 outside the frame)" in panel.status_label.text()
    assert "frame FOV" in panel.radius_label.text()
    # the pure layer refuses the out-of-frame suggestion too
    with pytest.raises(SuggestionError, match="outside the open frame"):
        suggest_controller.add_suggestion(2)
    assert picker.controller.comps == ()
    # an in-frame row still adds its comp
    panel.row_add_button(0).click()
    pump(qapp)
    assert [p.label for p in picker.controller.comps] == ["APASS B"]


def test_suggestions_panel_sort_dropdown_resorts_the_rows(
    qapp, picker, viewer_controller, suggest_controller
):
    """Issue 07: the sort combo next to Search re-sorts the comp list —
    nearest-first (default), brightest-first, closest mag to the target pick —
    client-side (no new catalog lookup)."""
    from seestar_controller.qt.suggestions_panel import SORT_LABELS

    panel = picker.suggestions_panel
    # the combo offers the three sort modes and mirrors the controller's
    # default (nearest-first)
    assert [panel.sort_dropdown.itemText(i) for i in range(panel.sort_dropdown.count())] == list(SORT_LABELS)
    assert len(SORT_LABELS) == len(SORT_MODES) == 3
    assert SORT_MODES[panel.sort_dropdown.currentIndex()] == suggest_controller.sort_mode == SORT_DISTANCE

    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    calls: list = []

    def counting_lookup(coord, radius_deg):
        calls.append((coord, radius_deg))
        return [WIDGET_STAR_A, WIDGET_STAR_B]

    suggest_controller._lookup = counting_lookup
    picker.controller.pick_at(40, 30, "target", label="Target", snap=False)
    panel.run_search()  # the synchronous search the worker thread runs
    _join_search(panel)
    pump(qapp)

    def row_names():
        rows = panel.suggestion_rows()
        names = []
        for row in rows:
            widget = panel.list_widget.itemWidget(row)
            label = widget.layout().itemAt(0).widget()
            names.append(label.text().split(" — ")[0])
        return names

    # default: nearest-first — B (~0.0046 deg) before A (~0.013 deg)
    assert row_names() == ["APASS B", "APASS A"]
    n_calls = len(calls)

    # brightest first: A (V 11.2) before B (R 13.4) — a client-side re-sort,
    # the catalog is NOT queried again
    panel.sort_dropdown.setCurrentIndex(SORT_MODES.index(SORT_MAGNITUDE))
    pump(qapp)
    assert suggest_controller.sort_mode == SORT_MAGNITUDE
    assert row_names() == ["APASS A", "APASS B"]
    assert len(calls) == n_calls

    # closest in magnitude to the target pick (target mag 11.0): A |0.2| first
    suggest_controller.target_magnitude = 11.0
    panel.sort_dropdown.setCurrentIndex(SORT_MODES.index(SORT_CLOSEST_MAG))
    pump(qapp)
    assert suggest_controller.sort_mode == SORT_CLOSEST_MAG
    assert row_names() == ["APASS A", "APASS B"]
    assert len(calls) == n_calls

    # and back to nearest-first
    panel.sort_dropdown.setCurrentIndex(SORT_MODES.index(SORT_DISTANCE))
    pump(qapp)
    assert suggest_controller.sort_mode == SORT_DISTANCE
    assert row_names() == ["APASS B", "APASS A"]


def test_search_button_runs_lookup_on_worker_thread(qapp, picker, viewer_controller, suggest_controller):
    panel = picker.suggestions_panel
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    picker.controller.pick_at(40, 30, "target", label="Target", snap=False)
    _join_search(panel)  # the automatic search from the target pick (empty mock)
    pump(qapp)
    assert panel.suggestion_rows() == []
    suggest_controller._lookup = _mock_lookup([WIDGET_STAR_A, WIDGET_STAR_B])
    panel.search_button.click()
    thread = panel._search_thread
    assert thread is not None and thread is not threading.current_thread()
    thread.join(timeout=10.0)
    pump(qapp)  # the worker's listener notification was marshalled via the zero-timer
    assert len(panel.suggestion_rows()) == 2
    assert "2 standard(s)" in panel.status_label.text()


# ---------------------------------------------------------------------------
# Ticket 04: run + results view
# ---------------------------------------------------------------------------


def _sub_fits(i: int) -> bytes:
    """A synthetic sub-frame FITS (constant stars) with DATE-OBS T0 + i*10s."""
    seconds = i * 10
    date_obs = f"2026-11-20T22:{seconds // 60:02d}:{seconds % 60:02d}.000"
    return fits_bytes(synthetic_image(64, seed=10 + i), date_obs=date_obs)


def _store_subs(project, n: int = 4) -> str:
    """Store ``n`` synthetic sub-frames in the project's (single) session and
    return the session id."""
    session = list_sessions(project)[0].id
    for i in range(n):
        store_frame(project, session, KIND_SUB, _sub_fits(i))
    return session


def _save_widget_picks(project) -> None:
    """Target at (40, 30) + comps at (16, 16) and (50, 12) — the synthetic
    image's star positions (x=column, y=row)."""
    save_star_picks(
        project,
        [
            StarPick(role="target", label="Target", x=40.0, y=30.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
            StarPick(role="comp", label="Comp A", x=16.0, y=16.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
            StarPick(role="comp", label="Comp B", x=12.0, y=50.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
        ],
    )


@pytest.fixture()
def panel(qapp, project):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    rc = RunController(project=project, invoke_on_main=invoke_on_main)
    w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
    yield w, rc
    w.deleteLater()


def test_results_panel_marks_empty_sessions_in_the_chooser(qapp, project, panel):
    # issue 20: a session with zero subs is listed but marked "(empty)"
    w, _rc = panel
    session = _store_subs(project, n=2)
    close_session(project, session)
    empty = start_session(project)
    close_session(project, empty)
    w.refresh_sessions()
    labels = [w.session_dropdown.itemText(i) for i in range(w.session_dropdown.count())]
    ids = [w.session_dropdown.itemData(i) for i in range(w.session_dropdown.count())]
    assert session in ids and empty in ids
    assert any(ids[i] == session and "(empty)" not in labels[i] for i in range(len(ids)))
    assert any(ids[i] == empty and labels[i].endswith("(empty)") for i in range(len(ids)))


def test_results_panel_shows_table_and_plot_after_a_run(qapp, project, panel):
    w, rc = panel
    session = _store_subs(project, n=4)
    _save_widget_picks(project)
    assert w.controller is rc
    assert w.selected_session_id() == session  # the only session, preselected
    assert w.measurement_rows() == []
    assert w.plot_points() == ()

    report = rc.run_session(session)  # main thread: rendered synchronously
    pump(qapp)
    assert len(report.measurements) == 4 and report.skipped == ()
    rows = w.measurement_rows()
    assert len(rows) == 4
    assert [w.row_measurement_id(r) for r in rows] == [m.id for m in report.measurements]
    assert all(w.row_excluded(r) is False for r in rows)
    points = w.plot_points()
    assert len(points) == 4
    assert [p[0] for p in points] == [m.jd for m in report.measurements]  # jd
    assert [p[1] for p in points] == [m.mag for m in report.measurements]  # mag
    assert all(p[2] is not None for p in points)  # mag_err
    assert all(p[3] is False for p in points)  # excluded flag
    assert w.progress_bar.value() == 100
    assert "4 measured, 0 skipped" in w.progress_label.text()
    assert "4 measured" in w.status_label.text()
    assert w.run_button.isEnabled() is True
    assert len(lightcurve(project)) == 4
    # the matplotlib canvas actually drew the series (one line per series)
    assert len(w.plot.figure.axes[0].lines) >= 1


def test_results_panel_shows_exclusion_summary_for_flagged_frames(qapp, project, panel):
    # frame-quality ticket 03: a flagged sub-frame is excluded from the run by
    # default and the panel surfaces the count + reasons
    w, rc = panel
    session = _store_subs(project, n=4)
    _save_widget_picks(project)
    flagged = list_frames(project, session_id=session, kind=KIND_SUB)[2]
    save_frame_quality(
        project,
        flagged.id,
        fwhm=9.4,
        bg_median=100.0,
        bg_std=5.0,
        star_count=8,
        flagged=True,
        flag_reasons=("fwhm",),
    )
    report = rc.run_session(session)  # main thread: rendered synchronously
    pump(qapp)
    assert [e.frame_id for e in report.excluded] == [flagged.id]
    assert report.excluded[0].reasons == ("fwhm",)
    assert len(report.measurements) == 3
    # the exclusion label carries the count + reasons, progress + status the count
    assert w.exclusion_label.text() == "1 frame excluded (fwhm×1)"
    assert "3 measured, 0 skipped, 1 excluded" in w.progress_label.text()
    assert "1 excluded" in w.status_label.text()
    assert len(w.measurement_rows()) == 3
    assert len(w.plot_points()) == 3
    assert len(lightcurve(project)) == 3


def test_results_panel_row_click_toggles_outlier_exclusion(qapp, project, panel):
    w, rc = panel
    session = _store_subs(project, n=3)
    _save_widget_picks(project)
    report = rc.run_session(session)
    pump(qapp)
    victim = report.measurements[0]
    row = w.measurement_rows()[0]
    assert w.row_measurement_id(row) == victim.id and w.row_excluded(row) is False

    w._toggle_row(row)  # click -> flag as outlier
    # the toggle's own status is set synchronously (the snapshot render that
    # follows via the zero-timer overwrites it with the report summary)
    assert "outlier" in w.status_label.text()
    pump(qapp)
    assert victim.id not in [m.id for m in lightcurve(project)]
    assert victim.id in [m.id for m in lightcurve(project, include_excluded=True)]
    rows = w.measurement_rows()  # the table was rebuilt
    assert w.row_excluded(rows[0]) is True
    assert w.row_excluded_check(rows[0]).checkState() == Qt.CheckState.Checked
    assert w.plot_points()[0][3] is True  # the plot point is flagged too

    w._toggle_row(w.measurement_rows()[0])  # click again
    pump(qapp)
    assert victim.id in [m.id for m in lightcurve(project)]
    assert w.row_excluded(w.measurement_rows()[0]) is False
    assert w.plot_points()[0][3] is False

    # the checkbox toggles the same flag
    other = report.measurements[1]
    w.row_excluded_check(w.measurement_rows()[1]).setCheckState(Qt.CheckState.Checked)
    pump(qapp)
    assert other.id not in [m.id for m in lightcurve(project)]
    assert w.plot_points()[1][3] is True


def test_results_panel_run_button_runs_on_a_worker_thread(qapp, project, panel):
    w, _rc = panel
    session = _store_subs(project, n=4)
    _save_widget_picks(project)
    # the run controller's invoke_on_main is the app's zero-timer WITH the
    # QApplication as context object (see the panel fixture)
    assert w.selected_session_id() == session

    # regression guard for the marshalling: every render must land on the Qt
    # main thread, even though the run goes on the worker thread
    render_threads: list[int] = []
    main_thread = threading.get_ident()
    original_render = w._render

    def recording_render(snapshot):
        render_threads.append(threading.get_ident())
        original_render(snapshot)

    w._render = recording_render

    thread = w.run()  # same as clicking the Run button
    assert thread is not None and thread.name == "photometry-run"
    assert not w.run_button.isEnabled()  # disabled while running
    _drain_run(qapp, thread)  # pumps the event loop — never blocks it

    assert len(w.measurement_rows()) == 4
    assert len(w.plot_points()) == 4
    assert len(lightcurve(project)) == 4
    assert "4 measured, 0 skipped" in w.progress_label.text()
    assert w.progress_bar.value() == 100
    assert w.run_button.isEnabled() is True
    assert render_threads and all(t == main_thread for t in render_threads)


def test_results_panel_run_progress_label_shows_the_frame_id(qapp, project, monkeypatch):
    """Mid-run, the progress label reads ``measuring k/N — frame <id>`` with
    the just-measured sub's numeric db id: the run progress callback receives
    a ``Frame`` (``ProgressCallback``), so the label must interpolate
    ``frame.id`` — never the ``Frame`` repr."""
    from seestar_controller.photometry import run as run_module
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    session = _store_subs(project, n=4)
    _save_widget_picks(project)
    frames = list_frames(project, session_id=session, kind=KIND_SUB)
    calls = []
    # park the worker inside the LAST frame's measure, so the run is observed
    # mid-run with the first 3 progress updates already marshalled
    gate = threading.Event()
    fake_measure = run_module.measure_frame_data

    def blocking_measure(data, header, picks, **kwargs):
        result = fake_measure(data, header, picks, **kwargs)
        calls.append(1)
        if len(calls) == 4:  # 4th frame's measure returned, its progress not yet emitted
            gate.wait(timeout=30.0)
        return result

    monkeypatch.setattr(run_module, "measure_frame_data", blocking_measure)
    rc = RunController(project=project, invoke_on_main=invoke_on_main)
    w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
    try:
        rc.remove_listener(w._on_snapshot)  # isolate the progress-callback label
        thread = w.run()  # same as clicking the Run button
        assert thread is not None and thread.name == "photometry-run"
        deadline = time.monotonic() + 10.0
        while len(calls) < 4 and time.monotonic() < deadline:
            pump(qapp, 2)  # drives the marshalled store calls of frames 1-3
            time.sleep(0.005)
        assert len(calls) == 4  # the worker is parked in the last frame's measure
        pump(qapp)  # render the marshalled "measuring 3/4" update
        label = w.progress_label.text()
        assert label == f"measuring 3/4 — frame {frames[2].id}"
        assert "Frame(" not in label  # a leaked Frame repr would contain this
        assert w.progress_bar.value() == 75
        gate.set()
        rc.add_listener(w._on_snapshot)  # let the final snapshot render again
        _drain_run(qapp, thread)
        assert "4 measured, 0 skipped" in w.progress_label.text()
    finally:
        gate.set()
        w.deleteLater()


def test_results_panel_shows_clean_error_when_run_fails(qapp, project):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    _store_subs(project, n=2)
    # NO picks stored -> the run fails with a clean status, never a crash
    rc = RunController(project=project, invoke_on_main=invoke_on_main)
    w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
    try:
        thread = w.run()
        _drain_run(qapp, thread)
        assert "no target pick" in w.status_label.text()
        assert w.run_button.isEnabled() is True
        assert w.measurement_rows() == []
        assert w.plot_points() == ()
        assert lightcurve(project) == []
        assert w.status_label.property("error") is True
    finally:
        w.deleteLater()


# --- issue 10: batch solve of the session's unsolved subs ----------------------


def _install_mock_solver(monkeypatch, fail_indices: frozenset[int] = frozenset()):
    """Mock the plate solver (``astrometry.session.solve_frame``) — no
    solve-field subprocess, no Gaia network. Records ``(index, solver,
    thread_id)`` per call; raises :class:`SolveError` for the sub whose
    DATE-OBS index is in ``fail_indices`` (a per-frame failure)."""
    from seestar_controller.astrometry import SolveError
    from seestar_controller.astrometry import session as astrometry_session
    from seestar_controller.astrometry.solve import SolveResult

    calls: list[tuple[int, str, int]] = []

    def fake_solve_frame(*, data, header, solver="auto", **kwargs):
        obs = header["DATE-OBS"]  # "2026-11-20T22:MM:SS.000"
        dt = datetime.fromisoformat(obs).replace(tzinfo=UTC)
        index = int((dt - datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)).total_seconds() // 10)
        calls.append((index, solver, threading.get_ident()))
        if index in fail_indices:
            raise SolveError(f"mock: frame {index} has only 0 sources detected")
        return SolveResult(
            wcs=None,
            cards=wcs_header(),
            solver="gaia",
            solved_at="2026-11-22T00:00:00.000+00:00",
            center_ra_deg=83.0,
            center_dec_deg=22.0,
            n_stars=10,
            rms_arcsec=0.4,
            matches=(),
            rows=(),
        )

    monkeypatch.setattr(astrometry_session, "solve_frame", fake_solve_frame)
    return calls


def test_results_panel_solve_button_runs_on_a_worker_thread(qapp, project, panel, monkeypatch):
    w, _rc = panel
    session = _store_subs(project, n=4)
    calls = _install_mock_solver(monkeypatch)
    w._on_refresh_clicked()  # re-list the sessions + render (incl. the WCS label)
    assert w.selected_session_id() == session
    # the WCS coverage of the chosen session is shown next to the Run button
    assert w.wcs_label.text() == "WCS: 0 of 4 subs solved"

    thread = w.solve_unsolved_subs()  # same as clicking the button
    assert thread is not None and thread.name == "photometry-solve"
    assert not w.solve_button.isEnabled()  # disabled while solving
    assert not w.run_button.isEnabled()
    _drain_run(qapp, thread)  # pumps the event loop — never blocks it

    # every unsolved sub got solved + persisted (on the db-owning thread)
    assert len(list_solved_frames(project, session)) == 4
    assert [c[0] for c in calls] == [0, 1, 2, 3]
    assert "4 of 4 unsolved subs solved" in w.progress_label.text()
    assert "4 of 4 unsolved subs solved" in w.status_label.text()
    assert w.wcs_label.text() == "WCS: 4 of 4 subs solved"
    assert w.wcs_label.property("warning") is False
    assert w.progress_bar.value() == 100
    assert w.solve_button.isEnabled() is True
    assert w.run_button.isEnabled() is True

    # a second batch is an empty batch — nothing unsolved left
    thread2 = w.solve_unsolved_subs()
    _drain_run(qapp, thread2)
    assert "no unsolved subs" in w.progress_label.text()
    assert w.wcs_label.text() == "WCS: 4 of 4 subs solved"


def test_results_panel_solve_tolerates_a_failing_sub(qapp, project, panel, monkeypatch):
    w, _rc = panel
    session = _store_subs(project, n=4)
    _install_mock_solver(monkeypatch, fail_indices=frozenset({2}))
    w._on_refresh_clicked()
    thread = w.solve_unsolved_subs()
    _drain_run(qapp, thread)
    # the failing sub is recorded and skipped, never kills the batch
    assert len(list_solved_frames(project, session)) == 3
    assert w.wcs_label.text() == "WCS: 3 of 4 subs solved"


def test_results_panel_wcs_label_warns_on_low_confidence_solves(qapp, project, panel, monkeypatch):
    """Issue 16: solves with too few stars (n_stars=1, rms NULL — the issue's
    repro) make the Run-tab WCS label say so — ``"WCS: 4 of 4 subs solved
    (low-confidence: 4)"`` — and carry the warning style."""
    from seestar_controller.astrometry import session as astrometry_session
    from seestar_controller.astrometry.solve import SolveResult

    w, _rc = panel
    _store_subs(project, n=4)

    def low_confidence_solve(*, data, header, solver="auto", **kwargs):
        return SolveResult(
            wcs=None,
            cards=wcs_header(),
            solver="gaia",
            solved_at="2026-11-22T00:00:00.000+00:00",
            center_ra_deg=83.0,
            center_dec_deg=22.0,
            n_stars=1,
            rms_arcsec=None,
            matches=(),
            rows=(),
        )

    monkeypatch.setattr(astrometry_session, "solve_frame", low_confidence_solve)
    w._on_refresh_clicked()
    assert w.wcs_label.text() == "WCS: 0 of 4 subs solved"
    assert w.wcs_label.property("warning") is False
    thread = w.solve_unsolved_subs()
    _drain_run(qapp, thread)
    assert w.wcs_label.text() == "WCS: 4 of 4 subs solved (low-confidence: 4)"
    assert w.wcs_label.property("warning") is True


def test_results_panel_solve_without_a_session_shows_a_clean_error(qapp, tmp_path):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    p = create_project("empty night", root=tmp_path / "projects2")  # no sessions
    try:
        rc = RunController(project=p, invoke_on_main=invoke_on_main)
        w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
        try:
            assert w.selected_session_id() is None
            assert w.wcs_label.text() == ""
            thread = w.solve_unsolved_subs()
            assert thread is None  # nothing started
            assert "no session to solve" in w.status_label.text()
            assert w.status_label.property("error") is True
            assert w.solve_button.isEnabled() is True
        finally:
            w.deleteLater()
    finally:
        p.close()


# ---------------------------------------------------------------------------
# Check-star-plot ticket 02: check series + target-minus-check toggle
# ---------------------------------------------------------------------------

#: The check star's position in the synthetic frames (cy, cx) = (48, 48) —
#: well clear of every other star's aperture + sky annulus (nearest star is
#: the target at (30, 40), ~19.7 px away; annulus outer is 12 px).
CHECK_CY, CHECK_CX = 48, 48


def _sub_fits_with_check(i: int) -> bytes:
    """A synthetic sub-frame FITS with a 4th (check) star at (48, 48)."""
    seconds = i * 10
    date_obs = f"2026-11-20T22:{seconds // 60:02d}:{seconds % 60:02d}.000"
    return fits_bytes(
        synthetic_image(64, seed=10 + i, extra_stars=((CHECK_CY, CHECK_CX, 3000.0),)),
        date_obs=date_obs,
    )


def _store_subs_with_check(project, n: int = 4) -> str:
    """Store ``n`` synthetic sub-frames (with the check star) in the project's
    session and return the session id."""
    session = list_sessions(project)[0].id
    for i in range(n):
        store_frame(project, session, KIND_SUB, _sub_fits_with_check(i))
    return session


def _save_widget_picks_with_check(project) -> None:
    """Target + 2 comps + the check star at (48, 48) — the synthetic frames'
    star positions (x=column, y=row)."""
    save_star_picks(
        project,
        [
            StarPick(role="target", label="Target", x=40.0, y=30.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
            StarPick(role="comp", label="Comp A", x=16.0, y=16.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
            StarPick(role="comp", label="Comp B", x=12.0, y=50.0, ra_deg=None,
                     dec_deg=None, aperture_radius=4.0, sky_annulus_inner=8.0,
                     sky_annulus_outer=12.0),
            StarPick(role="check", label="Check", x=float(CHECK_CX), y=float(CHECK_CY),
                     ra_deg=None, dec_deg=None, aperture_radius=4.0,
                     sky_annulus_inner=8.0, sky_annulus_outer=12.0),
        ],
    )


def test_results_panel_shows_check_series_and_tmc_toggle(qapp, project, panel):
    w, rc = panel
    session = _store_subs_with_check(project, n=4)
    _save_widget_picks_with_check(project)
    report = rc.run_session(session)  # main thread: rendered synchronously
    pump(qapp)
    assert len(report.measurements) == 4 and report.skipped == ()
    assert len(report.check_points) == 4  # the run had a check star

    # the target series is unchanged; the check series sits next to it
    assert len(w.plot_points()) == 4
    check_points = w.check_plot_points()
    assert len(check_points) == 4
    assert [p[0] for p in check_points] == [p[0] for p in report.check_points]  # jd
    assert [p[1] for p in check_points] == [p[1] for p in report.check_points]  # check_mag
    assert all(p[2] is not None and p[2] > 0.0 for p in check_points)  # check_mag_err
    assert all(p[3] is False for p in check_points)  # excluded flag
    # the target-minus-check series is available, hidden until the toggle
    tmc_points = w.tmc_plot_points()
    assert len(tmc_points) == 4
    assert [p[0] for p in tmc_points] == [p[0] for p in report.target_minus_check_points]
    assert w.show_target_minus_check() is False
    assert w.tmc_toggle.isChecked() is False
    w.set_show_target_minus_check(True)  # same as clicking the toggle
    pump(qapp)
    assert w.show_target_minus_check() is True
    assert w.tmc_toggle.isChecked() is True
    # the visible series on the canvas: target + check + target−check
    legend = w.plot.figure.axes[0].get_legend()
    assert [t.get_text() for t in legend.get_texts()] == ["target", "check", "target−check"]
    w.tmc_toggle.setChecked(False)
    pump(qapp)
    assert w.show_target_minus_check() is False
    # flagging a row as outlier flags the check/tmc points of that frame too
    w._toggle_row(w.measurement_rows()[0])
    pump(qapp)
    assert w.plot_points()[0][3] is True
    assert w.check_plot_points()[0][3] is True
    assert w.tmc_plot_points()[0][3] is True


def test_results_panel_without_check_star_has_empty_check_series(qapp, project, panel):
    w, rc = panel
    session = _store_subs(project, n=3)  # no check star in the frames/picks
    _save_widget_picks(project)
    report = rc.run_session(session)
    pump(qapp)
    assert report.check_points == ()  # no check star picked
    assert len(w.plot_points()) == 3
    assert w.check_plot_points() == ()
    assert w.tmc_plot_points() == ()
    # the toggle is harmless without a check star (nothing extra is drawn)
    w.set_show_target_minus_check(True)
    pump(qapp)
    assert w.show_target_minus_check() is True
    assert w.tmc_plot_points() == ()
    legend = w.plot.figure.axes[0].get_legend()
    assert [t.get_text() for t in legend.get_texts()] == ["target"]  # only the target series



# --- destroyed-widget / _marshal RuntimeError guard (qa-smoke issue 06) -------------------


def _destroy_widget(qapp, w) -> None:
    """Destroy ``w`` for real (process the deferred deletion), the way a
    closed window/tab is destroyed while worker callbacks are in flight."""
    w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)


def _delete_later_quietly(qapp, w) -> None:
    """Teardown helper: ``deleteLater`` is a no-op-safe call — skip it when the
    C++ object was already destroyed by the test itself."""
    try:
        w.deleteLater()
    except RuntimeError:
        pass  # already deleted
    pump(qapp)


def _assert_marshal_guard_swallows_destroyed_widget(qapp, view, listener, snapshot, render):
    """qa-smoke issue-06 shared assertion: after the widget was destroyed,
    firing the captured listener from a WORKER thread must queue a callback
    that the ``try/except RuntimeError`` guard in ``_marshal`` swallows — no
    RuntimeError may escape to ``sys.excepthook`` while pumping the event
    loop, and the direct main-thread path must not raise either. ``render``
    is the real render thunk (it raises RuntimeError on the destroyed
    widget, which is exactly what the guard must catch)."""
    errors: list[tuple] = []
    previous_hook = sys.excepthook
    sys.excepthook = lambda *exc: errors.append(exc)
    try:
        worker = threading.Thread(
            target=lambda: listener(snapshot), name="marshal-guard-worker"
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "worker thread stuck"
        pump(qapp, rounds=20)  # runs the queued zero-timer callback
        # the direct main-thread path is guarded as well — must not raise
        view._marshal(render)
    finally:
        sys.excepthook = previous_hook
    assert not errors, f"RuntimeError escaped to sys.excepthook: {errors!r}"


def test_destroyed_results_panel_marshal_guard(qapp, project):
    """qa-smoke issue 06 regression (results_view.py): a queued worker
    callback landing on a destroyed ResultsPanel is swallowed by the
    ``try/except RuntimeError`` guard in ``_marshal`` instead of raising
    ``RuntimeError: ... Internal C++ object ... already deleted``."""
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    rc = RunController(project=project, invoke_on_main=invoke_on_main)
    w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
    pump(qapp)
    try:
        listener = w._on_snapshot
        assert listener in rc.listeners
        _destroy_widget(qapp, w)
        _assert_marshal_guard_swallows_destroyed_widget(
            qapp, w, listener, rc.snapshot, lambda: w._render(rc.snapshot)
        )
    finally:
        _delete_later_quietly(qapp, w)


def test_destroyed_star_picker_marshal_guard(
    qapp, picker_controller, viewer_controller, suggest_controller
):
    """qa-smoke issue 06 regression (star_picker.py): a queued worker
    callback (e.g. the name-resolve worker's) landing on a destroyed
    StarPickerView is swallowed by the ``try/except RuntimeError`` guard in
    ``_marshal`` instead of crashing the main loop."""
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.star_picker import StarPickerView

    w = StarPickerView(
        picker_controller=picker_controller,
        viewer_controller=viewer_controller,
        suggest_controller=suggest_controller,
        invoke_on_main=invoke_on_main,
    )
    pump(qapp)
    try:
        listener = w._on_pick_session
        assert listener in picker_controller.listeners
        _destroy_widget(qapp, w)
        _assert_marshal_guard_swallows_destroyed_widget(
            qapp,
            w,
            listener,
            picker_controller.snapshot,
            lambda: w._render_pick_session(picker_controller.snapshot),
        )
    finally:
        _delete_later_quietly(qapp, w)


def test_destroyed_suggestions_panel_marshal_guard(qapp, suggest_controller):
    """qa-smoke issue 06 regression (suggestions_panel.py): a queued worker
    callback (the search worker's notification) landing on a destroyed
    SuggestionsPanel is swallowed by the ``try/except RuntimeError`` guard in
    ``_marshal`` instead of crashing the main loop."""
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.suggestions_panel import SuggestionsPanel

    panel = SuggestionsPanel(suggest_controller, invoke_on_main=invoke_on_main)
    pump(qapp)
    try:
        listener = panel._on_snapshot
        assert listener in suggest_controller.listeners
        _destroy_widget(qapp, panel)
        _assert_marshal_guard_swallows_destroyed_widget(
            qapp,
            panel,
            listener,
            suggest_controller.snapshot,
            lambda: panel._render(suggest_controller.snapshot),
        )
    finally:
        _delete_later_quietly(qapp, panel)


# ---------------------------------------------------------------------------
# qa-smoke issue 03: Run-tab table layout + stale status text at 1280x800
# ---------------------------------------------------------------------------


def test_run_tab_table_columns_and_plot_fully_visible_at_1280x800(qapp, project):
    """qa-smoke issue 03 regression: at a normal 1280x800 window the Run
    tab's measurements table shows ALL columns — the "excluded" checkbox
    column used to be cut off at the default ~320 px table pane (h-scrollbar)
    — and has no dead gap above it (the old ``setMaximumHeight(220)`` capped
    it), while the MagPlotCanvas stays fully visible
    (``visibleRegion`` covers the geometry)."""
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    QWIDGETSIZE_MAX = 16777215  # Qt's QWIDGETSIZE_MAX (not exposed by PySide6)

    from seestar_controller.qt.views import build_view

    vc = ViewerController(project)
    pc = PickController(viewer_controller=vc)
    rc = RunController(project=project, picker_controller=pc)
    page = build_view(
        "photometry",
        picker_controller=pc,
        viewer_controller=vc,
        suggest_controller=SuggestionController(pc, lookup=_mock_lookup([])),
        run_controller=rc,
    )
    host = QWidget()
    host_layout = QVBoxLayout(host)
    host_layout.setContentsMargins(0, 0, 0, 0)
    host_layout.addWidget(page)
    host.resize(1280, 800)
    host.show()
    pump(qapp)
    assert (host.width(), host.height()) == (1280, 800)
    page.select_tab("run")
    pump(qapp)

    session = _store_subs(project, n=4)
    _save_widget_picks(project)
    report = rc.run_session(session)  # main thread: rendered synchronously
    pump(qapp)
    assert len(report.measurements) == 4

    panel = page.results_panel
    table = panel.table
    plot = panel.plot
    assert table.isVisible() and plot.isVisible()
    # pin the table pane to the reported ~320 px splitter size
    splitter = panel._splitter
    splitter.setSizes([320, max(1, splitter.width() - 320)])
    pump(qapp)
    table_pane_width = splitter.sizes()[0]
    assert table_pane_width == 320

    # no dead gap: the maximum-height cap is gone and the table is really tall
    assert table.maximumHeight() == QWIDGETSIZE_MAX  # no cap (was 220)
    assert table.height() > 220

    # all columns visible, no h-scrollbar needed: every header section (incl.
    # the last "excluded" column) fits inside the table viewport
    header = table.horizontalHeader()
    viewport_width = table.viewport().width()
    assert not table.horizontalScrollBar().isVisible()
    assert header.length() <= viewport_width
    for col in range(table.columnCount()):
        pos = header.sectionViewportPosition(col)
        size = header.sectionSize(col)
        assert size > 0, f"column {col} has zero width"
        assert 0 <= pos and pos + size <= viewport_width, (
            f"column {col} spans [{pos}, {pos + size}] but the viewport is "
            f"{viewport_width} wide"
        )

    # even at the table's minimum pane width (260 px) the columns still all fit
    splitter.setSizes([260, max(1, splitter.width() - 260)])
    pump(qapp)
    for col in range(table.columnCount()):
        pos = header.sectionViewportPosition(col)
        size = header.sectionSize(col)
        assert size > 0 and 0 <= pos and pos + size <= table.viewport().width()

    # the Run-tab plot is fully visible: visibleRegion covers the geometry
    assert not plot.visibleRegion().isEmpty()
    assert plot.visibleRegion().boundingRect().size() == plot.size()
    assert plot.width() > 0 and plot.height() > 0
    host.hide()
    pump(qapp)
    host.deleteLater()


def test_run_tab_status_text_is_neutral_and_cleared_when_a_project_opens(qapp, project):
    """qa-smoke issue 03 regression: the Run tab's status (and the pure-layer
    "no project" errors behind it) carries no dev-era "later ticket" wording,
    and the status no longer keeps showing the no-project error once a
    project is open (it used to stay stale after ``set_project``)."""
    from seestar_controller.enhance import EnhanceError, ViewerController
    from seestar_controller.photometry import PickingError, RunError
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.results_view import ResultsPanel

    rc = RunController(invoke_on_main=invoke_on_main)
    w = ResultsPanel(run_controller=rc, invoke_on_main=invoke_on_main)
    pump(qapp)
    # no project yet: a clean, neutral, actionable status — no "later ticket"
    assert "no project" in w.status_label.text()
    assert "later ticket" not in w.status_label.text()
    assert "Projects view" in w.status_label.text()
    with pytest.raises(RunError, match="no project") as run_exc:
        rc.run_session("whatever")
    assert "later ticket" not in str(run_exc.value)
    vc = ViewerController()
    with pytest.raises(EnhanceError, match="no project") as vc_exc:
        vc.refresh_stacks()
    assert "later ticket" not in str(vc_exc.value)
    pc = PickController()
    with pytest.raises(PickingError, match="no project") as pc_exc:
        pc.save()
    assert "later ticket" not in str(pc_exc.value)

    # a project opens: the stale error is cleared (controller + status label)
    rc.set_project(project)
    pump(qapp)
    assert rc.snapshot.error is None
    assert w.status_label.property("error") is not True
    assert "later ticket" not in w.status_label.text()
    w.deleteLater()
