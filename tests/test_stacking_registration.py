"""Tests for the star-based registration of :func:`~seestar_controller.stacking.session.stack_session_subs`
(``register="stars"``, seestar-controller#1): on an alt-az mount the image
both ROTATES and DRIFTS on the sensor during a session; derotation alone
cannot fix the translation, so each sub is fitted to the reference sub with
a similarity transform from matched bright stars (WCS as the initial guess)
and warped into the reference frame before the median.

Pure tests: synthetic tmp projects only, helpers shared with
tests/test_stacking_rotation.py. The package boundary is enforced in
tests/test_stacking_boundary.py.
"""

import io
import math

import numpy as np
import pytest
from astropy.io import fits as pyfits
from astropy.wcs import WCS
from test_stack_subs import T0, date_obs_str
from test_stacking_rotation import (
    CENTER_DEC,
    CENTER_RA,
    SCALE_ARCSEC,
    SIZE,
    _bright_pixel_count,
    _peak,
    _read_stack,
    _store_sub,
    fits_bytes_wcs,
    wcs_cards,
)

from seestar_controller.stacking import (
    detect_peaks,
    estimate_shift_fft,
    fit_similarity,
    match_nearest,
    stack_session_subs,
    warp_to_reference,
)
from seestar_controller.stacking.core import REGISTER_MIN_STARS
from seestar_controller.store import (
    KIND_SUB,
    close_session,
    create_project,
    list_sessions,
    start_session,
    store_frame,
)


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "projects"
    r.mkdir()
    return r


@pytest.fixture()
def project(root):
    p = create_project("M 42 night", root=root)
    yield p
    p.close()


@pytest.fixture()
def session(project):
    sid = start_session(project, started_at=T0)
    yield sid
    for s in list_sessions(project):
        if s.id == sid and s.ended_at is None:
            close_session(project, sid)


def _star_sky_positions(n: int = 8, radius_px: float = 20.0):
    """``n`` sky positions on a ring around the field center (reference
    frame, rotation 0)."""
    w0 = WCS(pyfits.Header(dict(wcs_cards(0.0))), naxis=2)
    cx = cy = (SIZE - 1) / 2.0
    positions = []
    for k in range(n):
        ang = 2 * math.pi * k / n
        sky = w0.pixel_to_world(cx + radius_px * math.cos(ang), cy + radius_px * math.sin(ang))
        positions.append((sky.ra.deg, sky.dec.deg))
    return positions


def _render_sub(rotations_drift, sky_positions, *, peak=1000.0, background=100.0, sigma=1.5):
    """One sub per ``(rotation_deg, dx_px, dy_px)``: the stars are rendered at
    the pixel their sky position maps to under the sub's WCS PLUS the drift
    — i.e. the WCS is exact for rotation but the image drifted, like a real
    alt-az mount with tracking error."""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    datas, cards_list = [], []
    for rotation, dx, dy in rotations_drift:
        cards = wcs_cards(rotation)
        w = WCS(pyfits.Header(dict(cards)), naxis=2)
        data = np.full((SIZE, SIZE), background, dtype=np.float64)
        for ra, dec in sky_positions:
            x, y = w.all_world2pix(ra, dec, 0)
            data += peak * np.exp(-((xx - (x + dx)) ** 2 + (yy - (y + dy)) ** 2) / (2 * sigma**2))
        datas.append(data.astype(np.float32))
        cards_list.append(cards)
    return datas, cards_list


# --- core helpers ---------------------------------------------------------------------


def test_detect_peaks_finds_gaussian():
    yy, xx = np.mgrid[0:64, 0:64]
    data = np.full((64, 64), 100.0)
    data += 1000.0 * np.exp(-((xx - 30.0) ** 2 + (yy - 40.0) ** 2) / (2 * 1.5**2))
    peaks = detect_peaks(data)
    assert len(peaks) == 1
    assert peaks[0] == pytest.approx((30.0, 40.0), abs=0.2)


def test_fit_similarity_recovers_transform():
    rng = np.random.default_rng(7)
    src = rng.uniform(0, 60, size=(20, 2))
    th = math.radians(7.0)
    a, b = math.cos(th), math.sin(th)
    tx, ty = 3.5, -2.0
    dst = np.column_stack([a * src[:, 0] - b * src[:, 1] + tx, b * src[:, 0] + a * src[:, 1] + ty])
    fa, fb, ftx, fty = fit_similarity(src, dst)
    assert (fa, fb, ftx, fty) == pytest.approx((a, b, tx, ty), abs=1e-9)


def test_match_nearest_respects_max_dist():
    pred = np.array([[10.0, 10.0], [50.0, 50.0]])
    stars = np.array([[11.0, 10.0], [30.0, 30.0]])
    pi, si = match_nearest(pred, stars, max_dist=5.0)
    assert list(pi) == [0]
    assert list(si) == [0]


def test_estimate_shift_fft_recovers_large_drift():
    yy, xx = np.mgrid[0:128, 0:128]
    rng = np.random.default_rng(3)
    ref = 100.0 + rng.normal(0, 5, (128, 128))
    for k in range(10):  # stars
        sx, sy = rng.uniform(10, 118, 2)
        ref += 800.0 * np.exp(-((xx - sx) ** 2 + (yy - sy) ** 2) / (2 * 1.5**2))
    dx, dy = 30.0, -20.0  # alt-az-style drift
    from scipy import ndimage

    sub = ndimage.shift(ref, (dy, dx), order=1, mode="constant", cval=100.0)
    # ndimage.shift(ref, (dy, dx)): sub[x] = ref[x - d], so d_est = (dx, dy)
    edx, edy = estimate_shift_fft(ref, sub)
    assert edx == pytest.approx(dx, abs=1.5)
    assert edy == pytest.approx(dy, abs=1.5)


def test_estimate_shift_fft_matches_render_drift():
    # the real use case: star rendered at wcs_pixel + drift
    yy, xx = np.mgrid[0:128, 0:128]
    rng = np.random.default_rng(11)
    ref = 100.0 + rng.normal(0, 5, (128, 128))
    stars = rng.uniform(15, 113, size=(12, 2))
    for sx, sy in stars:
        ref += 800.0 * np.exp(-((xx - sx) ** 2 + (yy - sy) ** 2) / (2 * 1.5**2))
    drift = np.array([23.0, -17.0])
    sub = np.full((128, 128), 100.0) + rng.normal(0, 5, (128, 128))
    for sx, sy in stars:
        sub += 800.0 * np.exp(-((xx - (sx + drift[0])) ** 2 + (yy - (sy + drift[1])) ** 2) / (2 * 1.5**2))
    edx, edy = estimate_shift_fft(ref, sub)
    assert edx == pytest.approx(drift[0], abs=1.5)
    assert edy == pytest.approx(drift[1], abs=1.5)


def test_detect_peaks_one_peak_per_star():
    yy, xx = np.mgrid[0:64, 0:64]
    data = np.full((64, 64), 100.0)
    for sx, sy in [(15.0, 15.0), (45.0, 20.0), (30.0, 50.0)]:
        data += 800.0 * np.exp(-((xx - sx) ** 2 + (yy - sy) ** 2) / (2 * 1.5**2))
    peaks = detect_peaks(data)
    assert len(peaks) == 3


def test_warp_to_reference_undoes_shift():
    yy, xx = np.mgrid[0:64, 0:64]
    ref = np.full((64, 64), 100.0)
    ref += 1000.0 * np.exp(-((xx - 30.0) ** 2 + (yy - 30.0) ** 2) / (2 * 1.5**2))
    # sub = ref shifted by (dx, dy): sub[x] = ref[x - d]  =>  sub = M @ ref + t with M=I, t=(dx, dy)
    dx, dy = 4.0, -3.0
    sub = np.full((64, 64), 100.0)
    sub += 1000.0 * np.exp(-((xx - (30.0 + dx)) ** 2 + (yy - (30.0 + dy)) ** 2) / (2 * 1.5**2))
    warped = warp_to_reference(sub, 1.0, 0.0, dx, dy)
    assert _peak(warped) == pytest.approx(_peak(ref), rel=0.05)
    assert _bright_pixel_count(warped) <= _bright_pixel_count(ref) + 2


# --- session-level: registration fixes drift that derotation cannot -----------------


def _build_drift_session(project, sid, n=8):
    sky = _star_sky_positions(8, radius_px=20.0)
    # rotation + drift per sub — drift up to ~18 px, just beyond the
    # star-match radius (15 px), so the FFT coarse-shift fallback is exercised
    params = [(3.0 * i, 2.5 * i, -2.0 * i) for i in range(n)]
    datas, cards_list = _render_sub(params, sky)
    for i, (data, cards) in enumerate(zip(datas, cards_list)):
        _store_sub(project, sid, data, cards, i)
    return n


def test_register_stars_sharpens_drifted_session(project, session):
    n = _build_drift_session(project, session, n=4)  # drift <= 10 px: WCS matches
    res = stack_session_subs(project, session, register="stars")
    assert res.registered is True
    assert res.n_registered == n
    data, header = _read_stack(project, res.frame)
    assert "star-registered" in str(header.get("HISTORY", ""))
    # compare against the derotate-only stack of the same session: star
    # registration must keep the stars sharper (higher peak) despite the
    # drift derotation cannot fix
    res_d = stack_session_subs(project, session)  # register="derotate"
    assert res_d.registered is False
    data_d, _ = _read_stack(project, res_d.frame)
    assert _peak(data) > 1.5 * _peak(data_d)


def test_register_stars_handles_large_drift_via_fft_fallback(project, session):
    n = _build_drift_session(project, session, n=8)  # drift up to ~18 px
    res = stack_session_subs(project, session, register="stars")
    assert res.n_registered >= n - 1
    data, _ = _read_stack(project, res.frame)
    res_d = stack_session_subs(project, session)
    data_d, _ = _read_stack(project, res_d.frame)
    assert _peak(data) > 1.5 * _peak(data_d)


def test_derotate_default_stays_smeared_under_drift(project, session):
    n = _build_drift_session(project, session)
    res = stack_session_subs(project, session)  # register="derotate" default
    assert res.registered is False
    assert res.n_registered == 0
    data, _header = _read_stack(project, res.frame)
    res_s = stack_session_subs(project, session, register="stars")
    data_s, _ = _read_stack(project, res_s.frame)
    # drift smears the derotate-only stack relative to the registered one
    assert _peak(data) < _peak(data_s)


def test_register_stars_falls_back_without_wcs(project, session):
    # subs with no WCS at all: register="stars" must fall back, not crash
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    for i in range(4):
        data = np.full((SIZE, SIZE), 100.0, dtype=np.float32)
        data += 1000.0 * np.exp(-((xx - (30 + i)) ** 2 + (yy - 30) ** 2) / (2 * 1.5**2))
        raw = io.BytesIO()
        hdu = pyfits.PrimaryHDU(data=data)
        hdu.header["DATE-OBS"] = date_obs_str(i)
        pyfits.HDUList([hdu]).writeto(raw)
        store_frame(project, session, KIND_SUB, raw.getvalue())
    res = stack_session_subs(project, session, register="stars")
    assert res.registered is False
    assert res.n_registered == 0
    assert res.n_subs == 4


def test_register_rejects_unknown_mode(project, session):
    _build_drift_session(project, session, n=2)
    with pytest.raises(ValueError):
        stack_session_subs(project, session, register="bogus")
