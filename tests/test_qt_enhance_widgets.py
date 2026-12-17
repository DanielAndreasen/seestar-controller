"""Widget-layer tests for the PySide6 Enhance view + FITS image viewer
(pyside6-migration ticket 03, porting tests/test_enhance_widgets.py from
GTK) — these SKIP when PySide6 is not installed (headless CI without the
``gui`` extra) via ``pytest.importorskip("PySide6")``, mirroring the gi guard
pattern. When PySide6 IS installed they run headless on the offscreen QPA
platform (``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget
test requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures are
synthetic tmp projects, the catalog/Gaia paths are never touched.

What is asserted when they run (image-enhance tickets 01 + 03 + 04 ported):
the :class:`~seestar_controller.qt.viewer.ImageViewer` renders one row per
project stack (``row_count`` / ``row_label`` matching
:meth:`~seestar_controller.enhance.fits_io.StackInfo.label`), selecting a row
opens that stack through the pure
:class:`~seestar_controller.enhance.viewer_controller.ViewerController` (the
:class:`~seestar_controller.qt.viewer.ImageCanvas` gets a pixmap, the
placeholder page hides, the info label shows the target), with no project the
view shows the "no project" placeholder; the canvas zooms on the mouse wheel
and re-fits; and the ticket-03
:class:`~seestar_controller.qt.enhance_view.EnhanceEditor` builds one slider
per numeric op param + a combo box per choice param of the default pipeline,
moving a slider calls
:meth:`~seestar_controller.enhance.editor_controller.EditorController.set_param`
(the pipeline changes, undo becomes available), the Before/After toggle
switches the preview stack, and the Undo/Redo/Reset buttons drive the editor
controller (sliders re-sync, sensitivity follows can_undo/can_redo). Ticket
04 adds the persistence buttons: Save enhanced / Save preset store into the
project (enhanced frame / preset row, reflected in the info label), and the
Export PNG / JPEG path (``_do_export`` — what the ``QFileDialog`` callback
marshals into via the controller's ``invoke_on_main``) writes the files.
ui-layout ticket 05: the Enhance page is the viewer + editor ONLY — the
astrometry solve panel and the cross-match overlay moved to the Image ▸
"Solve & cross-match" page (see tests/test_qt_astrometry_widgets.py /
tests/test_qt_gaia_overlay_widgets.py); the :class:`SolvePanel` widget
itself still lives in :mod:`seestar_controller.qt.enhance_view` (reused, not
re-ported, by that page), and its wiring is asserted below: the panel follows
the shared viewer controller's open stack (Solve/Export sensitivity + stack
label), and a solve runs on a worker thread with the completion marshalled
onto the Qt main thread through
``QTimer.singleShot(0, QApplication.instance(), cb)`` — the worker-thread
regression test asserts the callback lands on the main thread.
The wiring: ``build_view("enhance", viewer_controller=..., ...)`` hands the
shared viewer / editor controllers to the Enhance page, and the app owns one
shared ViewerController / EditorController / CrossmatchController /
SolveController which the window passes down (the latter two to the
Solve & cross-match page).
"""

import io
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from astropy.io import fits as pyfits

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QPoint, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from seestar_controller.enhance import (
    STRETCH_KINDS,
    EditorController,
    ViewerController,
    default_pipeline,
)
from seestar_controller.enhance.fits_io import StackInfo
from seestar_controller.mosaic import mosaic_path
from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    create_project,
    get_open_session,
    start_session,
    store_frame,
)

T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)
DATE1 = "2026-11-20T22:00:00.000"
DATE2 = "2026-11-20T22:00:10.000"


def frozen(dt: datetime):
    return lambda: dt


def synthetic_image(size: int = 64, seed: int = 1) -> np.ndarray:
    """A small synthetic stack image (gradient + star peaks + noise)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size]
    data = ((xx + yy) * 10.0).astype(np.float32)
    data = data + (8000.0 * np.exp(-(((yy - 32) ** 2 + (xx - 32) ** 2) / 8.0))).astype(
        np.float32
    )
    return (data + rng.normal(0.0, 5.0, size=(size, size))).astype(np.float32)


def fits_bytes(data: np.ndarray, *, date_obs: str, obj: str) -> bytes:
    hdu = pyfits.PrimaryHDU(data=data)
    hdu.header["DATE-OBS"] = date_obs
    hdu.header["EXPTIME"] = 10.0
    hdu.header["GAIN"] = 50
    hdu.header["OBJECT"] = obj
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


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def project(tmp_path):
    """A tmp project with one session and two stored stacks."""
    p = create_project("M 42 night", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=1), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=2), date_obs=DATE2, obj="M 31"),
        meta={"target": "M 31"},
    )
    yield p
    p.close()


@pytest.fixture()
def viewer_controller(project):
    return ViewerController(project)


@pytest.fixture()
def mixed_project(tmp_path):
    """Issue 05 fixture: a project with TWO subs interleaved with TWO stacks
    (jd order: sub1, stack1, sub2, stack2) — the subs would bury the stacks
    in an unfiltered list."""
    p = create_project("M 42 mixed", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    sub1 = store_frame(
        p, session, KIND_SUB,
        fits_bytes(synthetic_image(32, seed=21), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    stack1 = store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=22), date_obs=DATE2, obj="M 42"),
        meta={"target": "M 42"},
    )
    sub2 = store_frame(
        p, session, KIND_SUB,
        fits_bytes(synthetic_image(32, seed=23), date_obs="2026-11-20T22:00:20.000", obj="M 42"),
        meta={"target": "M 42"},
    )
    stack2 = store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=24), date_obs="2026-11-20T22:00:30.000", obj="M 31"),
        meta={"target": "M 31"},
    )
    yield p, [sub1, stack1, sub2, stack2]
    p.close()


@pytest.fixture()
def viewer(qapp, viewer_controller):
    from seestar_controller.qt.viewer import ImageViewer

    w = ImageViewer(viewer_controller)
    yield w
    w.deleteLater()


def test_build_view_enhance_wires_controllers(qapp):
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.qt.views import build_view

    vc = ViewerController()
    ec = EditorController(vc)
    page = build_view(
        "enhance",
        viewer_controller=vc,
        editor_controller=ec,
    )
    assert isinstance(page, EnhancePage)
    assert page.view_id == "enhance"
    assert page.viewer_controller is vc
    assert page.editor_controller is ec
    assert page.editor_widget.controller is ec
    assert page.editor_widget.viewer_controller is vc
    # ui-layout ticket 05: the Enhance page is the viewer + editor only —
    # the solve panel and the cross-match overlay live on the Image ▸
    # "Solve & cross-match" page now
    assert not hasattr(page, "solve_panel")
    assert not hasattr(page, "crossmatch_overlay")
    assert not hasattr(page, "solve_controller")
    assert not hasattr(page, "crossmatch_controller")
    # standalone: no controllers passed -> the page creates its own
    standalone = build_view("enhance")
    assert isinstance(standalone, EnhancePage)
    assert standalone.viewer_controller is not vc
    assert standalone.editor_controller is not ec
    assert (
        standalone.editor_controller.viewer_controller is standalone.viewer_controller
    )


# --- ImageViewer: list + preview -------------------------------------------------


def test_viewer_lists_stacks(viewer, viewer_controller):
    assert viewer.controller is viewer_controller
    assert viewer.row_count() == 2
    assert viewer.row_label(0) == viewer_controller.stacks[0].label()
    assert viewer.row_label(1) == viewer_controller.stacks[1].label()
    # issue 05: newest-first — the DATE2 stack (M 31) is on top
    assert "M 31" in viewer.row_label(0)
    assert "M 42" in viewer.row_label(1)
    assert viewer_controller.stacks[0].utc.startswith("2026-11-20T22:00:10")
    assert viewer_controller.stacks[1].utc.startswith("2026-11-20T22:00:00")
    # the row subtitle starts with the kind label (bolded via rich text)
    assert viewer.row_subtitle(0).startswith("<b>stack</b>")
    assert viewer.row_subtitle(1).startswith("<b>stack</b>")
    # default: stacks only, show-all toggle off
    assert not viewer.show_all_button.isChecked()
    assert not viewer_controller.show_all
    # nothing open yet: placeholder page visible, no image on the canvas
    assert not viewer.canvas.has_image()
    assert viewer.preview_stack.currentWidget() is viewer.placeholder
    assert "no frame open" in viewer.placeholder.text()


def test_viewer_open_stack_shows_image(viewer, viewer_controller):
    image = viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    assert image.shape == (64, 64)
    assert viewer.canvas.has_image()
    assert viewer.preview_stack.currentWidget() is viewer.canvas
    assert "M 31" in viewer.info_label.text()  # stacks[0] is the newest (DATE2)
    assert "64×64px" in viewer.info_label.text()
    # the current stack's row is selected
    current = viewer.list_widget.currentItem()
    assert current is not None
    assert current.data(int(Qt.ItemDataRole.UserRole) + 1) == viewer_controller.stacks[0].frame_id


def test_viewer_row_selection_opens_stack(qapp, viewer, viewer_controller):
    row = viewer.list_widget.item(1)
    assert row is not None
    viewer.list_widget.setCurrentItem(row)
    pump(qapp)
    assert viewer_controller.current_stack is not None
    assert viewer_controller.current_stack.frame_id == viewer_controller.stacks[1].frame_id
    assert viewer.canvas.has_image()
    assert "M 42" in viewer.info_label.text()  # row 1 = the older DATE1 stack


def test_viewer_refresh_button_relists(qapp, viewer, viewer_controller, project):
    session = get_open_session(project).id  # ty: ignore[missing-union-attribute]
    store_frame(
        project, session, KIND_STACK,
        fits_bytes(synthetic_image(32, seed=9), date_obs="2026-11-20T23:00:00.000", obj="M 33"),
        meta={"target": "M 33"},
    )
    assert viewer.row_count() == 2
    viewer.refresh_button.click()
    pump(qapp)
    assert viewer.row_count() == 3


def test_viewer_no_project_placeholder(qapp):
    from seestar_controller.qt.viewer import ImageViewer

    w = ImageViewer(ViewerController())
    try:
        assert w.row_count() == 0
        assert not w.canvas.has_image()
        assert w.preview_stack.currentWidget() is w.placeholder
        assert "no project" in w.placeholder.text()
    finally:
        w.deleteLater()


def test_viewer_row_subtitle_rich_text_bolds_the_kind(viewer, viewer_controller):
    """The row subtitle carries the entry kind BOLD at the front (the Qt
    counterpart of the Pango markup), with markup-special characters in the
    rest escaped."""
    from seestar_controller.qt.viewer import subtitle_rich

    stack = viewer_controller.stacks[0]  # newest stack is row 0
    assert stack.kind == "stack"
    assert subtitle_rich(stack).startswith("<b>stack</b>")
    assert viewer.row_subtitle(0) == subtitle_rich(stack)
    # escaping: markup-special characters in the rest are escaped
    esc = StackInfo(
        frame_id=1, session_id="A&B <x>", session_started_at=None,
        path=Path("/tmp/x.fits"), jd=2461365.5, utc="2026-11-20T22:00:00.000+00:00",
        target=None, exposure=None, gain=None, kind="sub",
    )
    assert esc.subtitle() == "sub · session A&B <x> · jd 2461365.500000"
    assert subtitle_rich(esc) == "<b>sub</b> · session A&amp;B &lt;x&gt; · jd 2461365.500000"


def test_viewer_default_lists_stacks_only_newest_first(qapp, mixed_project):
    from seestar_controller.qt.viewer import ImageViewer

    _p, (_sub1, stack1, _sub2, stack2) = mixed_project
    vc = ViewerController(_p)
    w = ImageViewer(vc)
    try:
        # default: ONLY the stacks, newest first -> [stack2 (M 31), stack1 (M 42)]
        assert w.row_count() == 2
        assert not w.show_all_button.isChecked()
        assert not vc.show_all
        assert w.row_label(0) == vc.stacks[0].label()
        assert "M 31" in w.row_label(0)
        assert w.row_subtitle(0).startswith("<b>stack</b>")
        assert "M 42" in w.row_label(1)
        assert [s.frame_id for s in vc.stacks] == [stack2.id, stack1.id]
    finally:
        w.deleteLater()


def test_viewer_show_all_button_lists_subs_and_sub_row_opens(qapp, mixed_project):
    from seestar_controller.qt.viewer import ImageViewer

    _p, (sub1, stack1, sub2, stack2) = mixed_project
    vc = ViewerController(_p)
    w = ImageViewer(vc)
    try:
        assert w.row_count() == 2
        # flip the "Show all frames" check box next to Refresh
        w.show_all_button.setChecked(True)
        pump(qapp)
        assert vc.show_all
        assert w.row_count() == 4
        # everything listed, still newest first: stack2, sub2, stack1, sub1
        kinds = [w.row_subtitle(i).split(" ")[0] for i in range(4)]
        assert kinds == ["<b>stack</b>", "<b>sub</b>", "<b>stack</b>", "<b>sub</b>"]
        assert [s.frame_id for s in vc.stacks] == [stack2.id, sub2.id, stack1.id, sub1.id]
        # selecting a sub row opens the sub (any kind openable with show-all on)
        row = w.list_widget.item(1)
        assert row is not None
        assert row.data(int(Qt.ItemDataRole.UserRole) + 1) == sub2.id
        w.list_widget.setCurrentItem(row)
        pump(qapp)
        assert vc.current_stack is not None and vc.current_stack.frame_id == sub2.id
        assert vc.current_stack.kind == "sub"
        assert w.canvas.has_image()
        # toggling back hides the subs again; the sub stays openable by id
        w.show_all_button.setChecked(False)
        pump(qapp)
        assert not vc.show_all
        assert w.row_count() == 2
        image = vc.open_stack(sub1.id)
        assert image.shape == (32, 32)
        assert vc.current_stack is not None and vc.current_stack.frame_id == sub1.id
    finally:
        w.deleteLater()


def test_viewer_lists_and_opens_stitched_mosaic(qapp, viewer, viewer_controller, project):
    """App-improvement ticket 08: a stitched mosaic is FILE-based
    (``mosaics/<session>.fits``, NOT a ``frames`` row) — listed as an extra
    row (``frame_id=None``, ``kind="mosaic"``) and opened by path."""
    session = get_open_session(project)
    assert session is not None
    path = mosaic_path(project, session.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    hdu = pyfits.PrimaryHDU(data=synthetic_image(96, seed=5))
    hdu.header["DATE-OBS"] = "2026-11-20T23:30:00.000"
    pyfits.HDUList([hdu]).writeto(path)
    viewer_controller.refresh_stacks()
    pump(qapp)
    assert viewer.row_count() == 3
    mosaic_row = next(
        viewer.list_widget.item(i)
        for i in range(viewer.row_count())
        if viewer.list_widget.item(i).data(int(Qt.ItemDataRole.UserRole) + 1) is None
    )
    assert "<b>mosaic</b>" in viewer.row_subtitle(viewer.list_widget.row(mosaic_row))
    viewer.list_widget.setCurrentItem(mosaic_row)
    pump(qapp)
    assert viewer_controller.current_stack is not None
    assert viewer_controller.current_stack.kind == "mosaic"
    assert viewer_controller.current_stack.frame_id is None
    assert viewer.canvas.has_image()


# --- ImageCanvas: zoom / pan -----------------------------------------------------


def _wheel_event(canvas, delta_y: int) -> QWheelEvent:
    return QWheelEvent(
        QPoint(10, 10),  # position
        QPoint(10, 10),  # global position
        QPoint(0, 0),  # pixel delta
        QPoint(0, delta_y),  # angle delta
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,  # inverted
        Qt.MouseEventSource.MouseEventSynthesizedByApplication,
    )


def test_canvas_zoom_and_pan(qapp, viewer, viewer_controller):
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    pump(qapp)
    canvas = viewer.canvas
    assert canvas.has_image()
    fitted = canvas.zoom  # fitInView scale (CONTAIN), not necessarily 1.0
    assert fitted > 0
    # wheel up zooms in around the cursor
    canvas.wheelEvent(_wheel_event(canvas, 120))
    assert canvas.zoom == pytest.approx(fitted * 1.25)
    canvas.wheelEvent(_wheel_event(canvas, 120))
    assert canvas.zoom == pytest.approx(fitted * 1.25 * 1.25)
    # wheel down zooms back out
    canvas.wheelEvent(_wheel_event(canvas, -120))
    canvas.wheelEvent(_wheel_event(canvas, -120))
    assert canvas.zoom == pytest.approx(fitted)
    # reset_zoom re-fits
    canvas.wheelEvent(_wheel_event(canvas, 240))
    assert canvas.zoom != pytest.approx(fitted)
    canvas.reset_zoom()
    assert canvas.zoom == pytest.approx(fitted)
    # dragging pans (ScrollHandDrag)
    from PySide6.QtWidgets import QGraphicsView

    assert canvas.dragMode() == QGraphicsView.DragMode.ScrollHandDrag


# --- EnhanceEditor: sliders, before/after, undo/redo/reset ------------------------


@pytest.fixture()
def editor(qapp, viewer_controller):
    """An EnhanceEditor over the shared viewer controller, with the editor
    controller's render results marshalled through the Qt main-thread
    ``invoke_on_main`` (like the app binds it)."""
    from seestar_controller.qt.enhance_view import EnhanceEditor
    from seestar_controller.qt.viewer import invoke_on_main

    ec = EditorController(
        viewer_controller,
        invoke_on_main=invoke_on_main,
        render_max_size=32,
        debounce_s=0.0,
    )
    w = EnhanceEditor(viewer_controller, ec, invoke_on_main=invoke_on_main)
    yield w
    w.deleteLater()


def _open_first_stack(qapp, editor, viewer_controller) -> None:
    viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
    assert editor.controller.wait(5.0)
    pump(qapp)


def test_editor_no_project_placeholder(qapp):
    from seestar_controller.qt.enhance_view import EnhanceEditor

    w = EnhanceEditor(ViewerController())
    try:
        assert w.row_count() == 0
        assert w.slider_count() == 0
        assert w.preview_stack.currentWidget() is w.placeholder
        assert "no project" in w.placeholder.text()
    finally:
        w.deleteLater()


def test_editor_builds_sliders_per_op_param(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    assert editor.row_count() == 2
    assert editor.op_group_titles() == ["stretch", "denoise", "sharpen"]
    # 6 numeric sliders + 1 combo box for the default pipeline
    assert editor.slider_count() == 6
    for key in (
        ("stretch", "sigma"),
        ("stretch", "bins"),
        ("denoise", "strength"),
        ("denoise", "radius"),
        ("sharpen", "amount"),
        ("sharpen", "radius"),
    ):
        assert editor.slider(*key) is not None, key
    assert editor.dropdown("stretch", "kind") is not None
    # the slider values match the default pipeline params
    scale = editor._slider_meta[("denoise", "strength")]
    assert editor.slider("denoise", "strength").value() == round(0.25 * scale)
    scale = editor._slider_meta[("sharpen", "amount")]
    assert editor.slider("sharpen", "amount").value() == round(0.5 * scale)
    scale = editor._slider_meta[("stretch", "sigma")]
    assert editor.slider("stretch", "sigma").value() == round(10.0 * scale)
    # both before/after previews rendered, placeholder hidden, busy off
    assert editor.before_canvas.has_image()
    assert editor.after_canvas.has_image()
    assert editor.preview_stack.currentWidget() is editor.view_stack
    assert not editor.spinner.isVisible()
    assert "M 31" in editor.info_label.text()  # stacks[0] = newest (DATE2)


def test_editor_slider_move_calls_set_param(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    ec = editor.controller
    assert not ec.can_undo
    assert not editor.undo_button.isEnabled()
    scale = editor._slider_meta[("denoise", "strength")]
    editor.slider("denoise", "strength").setValue(round(0.8 * scale))
    pump(qapp)
    assert ec.pipeline.ops[1].params.strength == pytest.approx(0.8)
    assert ec.can_undo
    assert editor.undo_button.isEnabled()
    assert ec.wait(5.0)
    pump(qapp)
    assert editor.after_canvas.has_image()
    assert not editor.spinner.isVisible()


def test_editor_dropdown_calls_set_param(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    editor.dropdown("stretch", "kind").setCurrentIndex(STRETCH_KINDS.index("linear"))
    pump(qapp)
    assert editor.controller.pipeline.ops[0].params.kind == "linear"
    assert editor.controller.can_undo


def test_editor_before_after_toggle_switches_preview(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    assert editor.view_stack.currentIndex() == 1  # "after"
    editor.before_after_toggle.setChecked(True)
    assert editor.view_stack.currentIndex() == 0  # "before"
    editor.before_after_toggle.setChecked(False)
    assert editor.view_stack.currentIndex() == 1
    # the two canvases carry images (before != after pipeline)
    assert editor.before_canvas.has_image()
    assert editor.after_canvas.has_image()


def test_editor_undo_redo_reset_buttons(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    ec = editor.controller
    assert not editor.undo_button.isEnabled()
    assert not editor.redo_button.isEnabled()
    scale = editor._slider_meta[("sharpen", "amount")]
    editor.slider("sharpen", "amount").setValue(round(2.0 * scale))
    pump(qapp)
    assert editor.undo_button.isEnabled()
    assert not editor.redo_button.isEnabled()
    editor.undo_button.click()
    pump(qapp)
    assert ec.pipeline.ops[2].params.amount == pytest.approx(0.5)
    assert editor.redo_button.isEnabled()
    # the slider re-synced to the undone value
    assert editor.slider("sharpen", "amount").value() == round(0.5 * scale)
    editor.redo_button.click()
    pump(qapp)
    assert ec.pipeline.ops[2].params.amount == pytest.approx(2.0)
    assert editor.slider("sharpen", "amount").value() == round(2.0 * scale)
    editor.reset_button.click()
    pump(qapp)
    assert ec.pipeline == default_pipeline()
    assert editor.slider("sharpen", "amount").value() == round(0.5 * scale)
    assert ec.wait(5.0)
    pump(qapp)


def test_editor_row_selection_opens_stack(qapp, editor, viewer_controller):
    row = editor.list_widget.item(1)
    assert row is not None
    editor.list_widget.setCurrentItem(row)
    assert editor.controller.wait(5.0)
    pump(qapp)
    assert viewer_controller.current_stack is not None
    assert viewer_controller.current_stack.frame_id == viewer_controller.stacks[1].frame_id
    assert editor.after_canvas.has_image()
    assert "M 42" in editor.info_label.text()  # row 1 = the older DATE1 stack


# --- ticket 04: persistence buttons (Save enhanced / Save preset / Export) --------


def test_editor_persistence_buttons_exist_and_follow_stack_state(qapp):
    from seestar_controller.qt.enhance_view import EnhanceEditor

    w = EnhanceEditor(ViewerController())
    try:
        for button in (
            w.save_enhanced_button,
            w.save_preset_button,
            w.export_png_button,
            w.export_jpeg_button,
        ):
            assert button is not None
            assert not button.isEnabled()  # no stack open yet
    finally:
        w.deleteLater()


def test_editor_persistence_buttons_sensitive_with_open_stack(qapp, editor, viewer_controller):
    _open_first_stack(qapp, editor, viewer_controller)
    for button in (
        editor.save_enhanced_button,
        editor.save_preset_button,
        editor.export_png_button,
        editor.export_jpeg_button,
    ):
        assert button.isEnabled()


def test_editor_save_preset_button_stores_preset(qapp, editor, viewer_controller, project):
    from seestar_controller.store import load_preset

    _open_first_stack(qapp, editor, viewer_controller)
    ec = editor.controller
    scale = editor._slider_meta[("denoise", "strength")]
    editor.slider("denoise", "strength").setValue(round(0.8 * scale))
    pump(qapp)
    assert not ec.snapshot.preset_saved
    editor.save_preset_button.click()
    pump(qapp)
    assert ec.snapshot.preset_saved
    assert "preset saved" in editor.info_label.text()
    stack = viewer_controller.current_stack
    preset = load_preset(project, stack.frame_id)  # ty: ignore[missing-union-attribute]
    assert preset is not None
    assert preset.pipeline["ops"][1]["params"]["strength"] == pytest.approx(0.8)


def test_editor_save_enhanced_button_stores_enhanced_frame(qapp, editor, viewer_controller, project):
    from seestar_controller.store import get_frame_path, list_frames

    _open_first_stack(qapp, editor, viewer_controller)
    ec = editor.controller
    stack_ids_before = {f.id for f in list_frames(project)}
    editor.save_enhanced_button.click()
    pump(qapp)
    frame = ec.snapshot.saved_frame
    assert frame is not None and frame.kind == "enhanced"
    assert frame.id not in stack_ids_before
    assert get_frame_path(project, frame).is_file()
    assert [f.id for f in list_frames(project, kind="enhanced")] == [frame.id]
    assert "saved" in editor.info_label.text()


def test_editor_export_buttons_write_files(qapp, editor, viewer_controller, tmp_path):
    _open_first_stack(qapp, editor, viewer_controller)
    # the QFileDialog itself needs a display interaction; drive the export
    # path the dialog callback marshals into (invoke_on_main -> _do_export)
    editor._do_export(str(tmp_path / "enhanced.png"), "PNG")
    editor._do_export(str(tmp_path / "enhanced.jpg"), "JPEG")
    pump(qapp)
    assert (tmp_path / "enhanced.png").is_file()
    assert (tmp_path / "enhanced.jpg").is_file()
    assert "exported" in editor.status_label.text()


def test_enhance_page_exposes_persistence_buttons(qapp):
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.qt.views import build_view

    page = build_view("enhance")
    assert isinstance(page, EnhancePage)
    assert page.save_enhanced_button is page.editor_widget.save_enhanced_button
    assert page.save_preset_button is page.editor_widget.save_preset_button
    assert page.export_png_button is page.editor_widget.export_png_button
    assert page.export_jpeg_button is page.editor_widget.export_jpeg_button


# --- solve panel wiring (astrometry ticket 03) --------------------------------------


def test_solve_panel_follows_open_stack(qapp, viewer_controller):
    from seestar_controller.astrometry import SolveController
    from seestar_controller.qt.enhance_view import SolvePanel

    sc = SolveController(viewer_controller=viewer_controller)  # direct invoke
    panel = SolvePanel(sc)
    try:
        assert panel.controller is sc
        assert not panel.solve_button.isEnabled()
        assert not panel.export_button.isEnabled()
        assert panel.stack_label.text() == "no stack open"
        # opening a stack in the viewer enables the panel (solve target)
        viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
        pump(qapp)
        assert panel.solve_button.isEnabled()
        assert panel.export_button.isEnabled()
        assert "M 31" in panel.stack_label.text()
    finally:
        panel.deleteLater()


class FakeSolveController:
    """Duck-typed SolveController for the worker-thread test — records the
    calls, serves a fixed snapshot, and simulates slow work."""

    def __init__(self) -> None:
        self._listeners: list = []
        self.snapshot = SimpleNamespace(
            project_name="M 42 night",
            stack_frame_id=7,
            stack_label="2026-11-20 — M 42",
            solving=False,
            solved=None,
            last_solver=None,
            last_center=None,
            last_rms_arcsec=None,
            last_n_stars=None,
            status="solved: 12 stars, RMS 0.42″ (astrometry.net)",
            error=None,
        )
        self.solve_calls = 0
        self.solve_thread_ident: int | None = None

    def add_listener(self, listener):
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener):
        if listener in self._listeners:
            self._listeners.remove(listener)

    def solve_open_stack(self, **kwargs):
        self.solve_calls += 1
        self.solve_thread_ident = threading.get_ident()
        time.sleep(0.05)  # simulate the plate-solve subprocess
        return self.snapshot

    def export_annotated_png(self, path, **kwargs):
        return self.snapshot

    def default_export_path(self, directory):
        return Path(directory) / "annotated-stack.png"


def test_solve_panel_solve_runs_on_worker_and_lands_on_main(qapp):
    """Worker-thread regression: the Solve button runs the controller op on
    a daemon worker thread and the completion (busy clear + toast) is
    marshalled onto the Qt main thread through
    ``QTimer.singleShot(0, QApplication.instance(), cb)`` — the callback
    must land on the main thread once the event loop runs (offscreen)."""
    from seestar_controller.qt.enhance_view import SolvePanel

    fake = FakeSolveController()
    toasts: list[str] = []
    toast_idents: list[int] = []
    main_ident = threading.main_thread().ident

    def show_toast(title: str) -> None:
        toasts.append(title)
        toast_idents.append(threading.get_ident())

    panel = SolvePanel(fake, show_toast=show_toast)  # ty: ignore[invalid-argument-type]
    # (fake is a duck-typed SolveController; the default qt invoke_on_main)
    try:
        assert panel.solve_button.isEnabled()
        panel.solve_button.click()
        assert panel.busy
        # wait for the worker to finish and pump the queued zero-timer
        deadline = time.monotonic() + 5.0
        while panel.busy and time.monotonic() < deadline:
            pump(qapp, rounds=5)
        pump(qapp)
        assert not panel.busy
        assert fake.solve_calls == 1
        # the op ran on the worker thread, the completion (toast) on main
        assert fake.solve_thread_ident is not None
        assert fake.solve_thread_ident != main_ident
        assert toasts == [f"Solved: {fake.snapshot.status}"]
        assert toast_idents == [main_ident]
        assert panel.solve_button.isEnabled()
        assert panel.export_button.isEnabled()  # re-enabled after the work
    finally:
        panel.deleteLater()


def test_invoke_on_main_from_worker_thread_lands_on_main_thread(qapp):
    """Review blocker regression (extended to the ticket-03 modules): the
    module-level ``invoke_on_main`` of ``qt.viewer`` / ``qt.enhance_view``
    must pass a context object to ``QTimer.singleShot`` — a context-less
    zero-timer created in a worker thread (which has no event loop) never
    fires. Call it from a real thread and assert the callback lands on the
    main thread once the event loop runs (offscreen)."""
    from seestar_controller.qt.enhance_view import invoke_on_main as enhance_invoke
    from seestar_controller.qt.viewer import invoke_on_main as viewer_invoke

    main_ident = threading.main_thread().ident
    for fn in (viewer_invoke, enhance_invoke):
        landed: list[int] = []

        def callback(landed=landed) -> None:
            landed.append(threading.get_ident())

        worker = threading.Thread(target=lambda fn=fn, callback=callback: fn(callback))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"
        deadline = time.monotonic() + 5.0
        while not landed and time.monotonic() < deadline:
            qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        assert landed == [main_ident], (
            f"{fn.__module__}.invoke_on_main did not deliver the callback on "
            f"the main thread (got {landed!r})"
        )


def test_editor_render_worker_lands_on_main_thread(qapp, viewer_controller):
    """End-to-end marshalling: the editor controller's render worker calls
    ``invoke_on_main`` (the Qt zero-timer) and the editor widget re-renders
    on the main thread — after ``wait()`` + pump the after-canvas has the
    enhanced preview."""
    from seestar_controller.qt.enhance_view import EnhanceEditor
    from seestar_controller.qt.viewer import invoke_on_main

    ec = EditorController(
        viewer_controller,
        invoke_on_main=invoke_on_main,
        render_max_size=32,
        debounce_s=0.0,
    )
    w = EnhanceEditor(viewer_controller, ec, invoke_on_main=invoke_on_main)
    try:
        viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
        assert ec.wait(5.0)
        pump(qapp)
        assert w.after_canvas.has_image()
        assert w.before_canvas.has_image()
        assert w.preview_stack.currentWidget() is w.view_stack
        # a slider move re-renders through the same marshalling
        scale = w._slider_meta[("denoise", "strength")]
        w.slider("denoise", "strength").setValue(round(0.9 * scale))
        assert ec.wait(5.0)
        pump(qapp)
        pipeline = ec.pipeline
        assert pipeline is not None
        assert pipeline.ops[1].params.strength == pytest.approx(0.9)
        assert w.undo_button.isEnabled()
    finally:
        w.deleteLater()


# --- the app shell owns the shared controllers and passes them down ----------------


def test_window_passes_shared_controllers_to_the_enhance_page(qapp, tmp_path):
    """The app/window wiring (mirroring SeestarQtApplication's shared
    controllers — Qt allows a single QApplication per process, so the test
    uses the session ``qapp`` plus a namespace mirroring the app's
    attributes, the same pattern as tests/test_qt_shell_widgets.py)."""
    from types import SimpleNamespace

    from seestar_controller.astrometry import SolveController
    from seestar_controller.gaia import CrossmatchController
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.app import SeestarWindow, invoke_on_main
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import (
        NotificationBus,
        NotificationController,
    )
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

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
    # pyside6-migration ticket 04: the shared photometry-page controllers
    from seestar_controller.photometry import (
        PickController,
        RunController,
        SuggestionController,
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
    # Photometry page's Movers / Variables tabs follow the viewer controller)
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
    window = SeestarWindow(app)  # ty: ignore[invalid-argument-type]
    # (app is a namespace mirroring SeestarQtApplication — one QApplication
    # per process, the same pattern as tests/test_qt_shell_widgets.py)
    try:
        assert window.viewer_controller is viewer_controller
        assert window.editor_controller is editor_controller
        assert window.crossmatch_controller is crossmatch_controller
        assert window.solve_controller is solve_controller
        page = window.view_page("enhance")
        assert isinstance(page, EnhancePage)
        assert page.viewer_controller is viewer_controller
        assert page.editor_controller is editor_controller
        assert page.editor_widget.controller is editor_controller
        assert page.editor_widget.viewer_controller is viewer_controller
        # ui-layout ticket 05: the Enhance page is the viewer + editor only;
        # the shared solve + cross-match controllers are wired to the Image ▸
        # "Solve & cross-match" page instead
        from seestar_controller.qt.astrometry_view import AstrometryPage

        solve_page = window.view_page("astrometry")
        assert isinstance(solve_page, AstrometryPage)
        assert solve_page.solve_controller is solve_controller
        assert solve_page.crossmatch_controller is crossmatch_controller
        assert solve_page.viewer_controller is viewer_controller
        assert solve_page.solve_panel.controller is solve_controller
        assert solve_page.crossmatch_overlay.controller is crossmatch_controller
        assert window.mover_controller is mover_controller
        assert window.scan_controller is scan_controller
    finally:
        window.deleteLater()



# --- destroyed-widget / marshal RuntimeError guard (qa-smoke issue 06) ---------------------


def _destroy_widget(qapp, w) -> None:
    """Destroy ``w`` for real (process the deferred deletion), the way a
    closed window/tab is destroyed while worker callbacks are in flight."""
    w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)


def _delete_later_quietly(qapp, w) -> None:
    """Teardown helper: ``deleteLater`` raises RuntimeError when the C++ object
    was already destroyed by the test itself — skip it then."""
    try:
        w.deleteLater()
    except RuntimeError:
        pass  # already deleted
    pump(qapp)


def _assert_marshal_guard_swallows_destroyed_widget(qapp, view, listener, snapshot, render):
    """qa-smoke issue-06 shared assertion: after the widget was destroyed,
    firing the captured listener from a WORKER thread must queue a callback
    that the ``try/except RuntimeError`` guard at the marshal call site
    swallows — no RuntimeError may escape to ``sys.excepthook`` while pumping
    the event loop, and the direct main-thread path must not raise either.
    ``render`` is the real render thunk (it raises RuntimeError on the
    destroyed widget, which is exactly what the guard must catch)."""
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


def test_destroyed_enhance_editor_marshal_guard(qapp, viewer_controller):
    """qa-smoke issue 06 regression (enhance_view.py EnhanceEditor): a queued
    worker callback landing on a destroyed editor is swallowed by the
    ``try/except RuntimeError`` guard in ``_marshal`` instead of raising
    ``RuntimeError: ... Internal C++ object ... already deleted``."""
    from seestar_controller.qt.enhance_view import EnhanceEditor
    from seestar_controller.qt.viewer import invoke_on_main

    ec = EditorController(
        viewer_controller,
        invoke_on_main=invoke_on_main,
        render_max_size=32,
        debounce_s=0.0,
    )
    w = EnhanceEditor(viewer_controller, ec, invoke_on_main=invoke_on_main)
    pump(qapp)
    try:
        listener = w._on_viewer_snapshot
        assert listener in viewer_controller.listeners
        _destroy_widget(qapp, w)
        _assert_marshal_guard_swallows_destroyed_widget(
            qapp,
            w,
            listener,
            viewer_controller.snapshot,
            lambda: w._render_viewer(viewer_controller.snapshot),
        )
    finally:
        _delete_later_quietly(qapp, w)


def test_destroyed_solve_panel_marshal_guard(qapp, viewer_controller):
    """qa-smoke issue 06 regression (enhance_view.py SolvePanel): destroying
    the panel removes its listener from the solve controller, and a queued
    worker callback (the solve worker's completion) landing on the destroyed
    panel is swallowed by the ``try/except RuntimeError`` guard in
    ``_marshal``."""
    from seestar_controller.astrometry import SolveController
    from seestar_controller.qt.enhance_view import SolvePanel
    from seestar_controller.qt.viewer import invoke_on_main

    sc = SolveController(viewer_controller=viewer_controller, invoke_on_main=invoke_on_main)
    panel = SolvePanel(sc, invoke_on_main=invoke_on_main)
    pump(qapp)
    try:
        listener = panel._on_snapshot
        assert listener in sc.listeners
        _destroy_widget(qapp, panel)
        assert listener not in sc.listeners  # teardown removed the listener
        _assert_marshal_guard_swallows_destroyed_widget(
            qapp, panel, listener, sc.snapshot, lambda: panel._render(sc.snapshot)
        )
    finally:
        _delete_later_quietly(qapp, panel)


def test_destroyed_image_viewer_marshal_guard(qapp, viewer_controller):
    """qa-smoke issue 06 regression (viewer.py ImageViewer): a queued worker
    callback landing on a destroyed viewer is swallowed by the
    ``try/except RuntimeError`` guard around the marshalled
    ``_on_snapshot`` recursion instead of crashing the main loop."""
    from seestar_controller.qt.viewer import ImageViewer, invoke_on_main

    w = ImageViewer(viewer_controller, invoke_on_main=invoke_on_main)
    pump(qapp)
    try:
        listener = w._on_snapshot
        assert listener in viewer_controller.listeners
        _destroy_widget(qapp, w)
        snapshot = viewer_controller.snapshot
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
            # the queued recursion re-enters _on_snapshot on the main thread
            # and calls the real _render on the destroyed widget; the guard
            # wraps it, so pumping must not raise through excepthook
        finally:
            sys.excepthook = previous_hook
        assert not errors, f"RuntimeError escaped to sys.excepthook: {errors!r}"
    finally:
        _delete_later_quietly(qapp, w)
