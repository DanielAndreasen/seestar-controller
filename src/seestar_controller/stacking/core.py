"""The pure median-combine math + field-rotation helpers of the stacking
package.

Pure Python — no GTK, no link, no astropy: stdlib + :mod:`numpy` only (the
same boundary as :mod:`seestar_controller.mosaic.core`). The combine is a
plain pixel-wise **median** over the leading axis, which also rejects
cosmic-ray hits and satellite trails for free.

Field rotation (stacking issue 01 — alt-az mounts rotate the field during a
session, so a pixel-wise median of unregistered subs smears stars into
arcs):

- :func:`header_rotation_deg` — the per-frame field rotation (the position
  angle of the image's +y axis / north, in degrees east of north) from a
  header's ``CD`` matrix (or ``PC`` x ``CDELT``), pure card math;
- :func:`total_field_rotation_deg` — the total rotation over a session
  (largest pairwise difference of the per-sub rotations);
- :func:`max_rotation_displacement_px` /
  :func:`rotation_exceeds_threshold` — how far the farthest corner of an
  image moves under that rotation (in pixels), and whether that exceeds
  :data:`DEROTATE_THRESHOLD_PX` (~1 star FWHM at typical ~2 px seeing);
- :func:`derotate_array` — rotate one image about its center by a given
  pixel position angle (scipy, lazily imported) so it aligns with a
  reference rotation; :func:`median_combine` then takes the median of the
  derotated subs (``nan_safe=True`` ignores the NaN-filled corners).

Without any WCS the combine stays a plain pixel-wise median (documented
assumption, see :mod:`.session`).
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import numpy as np

from .errors import StackSubsError

#: Derotation threshold in pixels: the total session field rotation is
#: compensated when it moves the farthest image corner by at least this many
#: pixels — ~1 star FWHM at a typical ~2 px seeing (documented assumption).
DEROTATE_THRESHOLD_PX = 2.0


def median_combine(arrays: Iterable[Any], *, nan_safe: bool = False) -> np.ndarray:
    """Median-combine ``arrays`` (image arrays of EQUAL shape) pixel-wise:
    ``median(arrays, axis=0)`` over a new leading axis.

    The result keeps the input dtype for floating inputs (the median of an
    even number of frames averages the two middle values, then casts back).

    ``nan_safe=True`` takes a NaN-aware median instead (used after
    :func:`derotate_array`, whose corners are NaN-filled): pixels that are
    NaN in EVERY sub stay NaN, pixels NaN in only some subs use the median
    of the rest.

    Raises :class:`TypeError` when ``arrays`` is not an iterable of numpy
    arrays, and :class:`~.errors.StackSubsError` when the sequence is empty
    or the shapes differ.
    """
    if isinstance(arrays, (str, bytes)) or not isinstance(arrays, Iterable):
        raise TypeError(f"arrays must be an iterable of numpy arrays, got {arrays!r}")
    arrs = list(arrays)
    if not arrs:
        raise StackSubsError("median_combine of an empty sequence")
    for arr in arrs:
        if not isinstance(arr, np.ndarray):
            raise TypeError(
                f"arrays must contain only numpy arrays, got {type(arr).__name__}"
            )
    shape = arrs[0].shape
    for arr in arrs[1:]:
        if arr.shape != shape:
            raise StackSubsError(
                f"shape mismatch: {arr.shape} does not match the first array's {shape}"
            )
    stacked = np.stack(arrs)
    if nan_safe and np.issubdtype(stacked.dtype, np.floating) and np.isnan(stacked).any():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN edge slices
            combined = np.nanmedian(stacked, axis=0)
    else:
        combined = np.median(stacked, axis=0)
    if np.issubdtype(arrs[0].dtype, np.floating) and combined.dtype != arrs[0].dtype:
        combined = combined.astype(arrs[0].dtype)
    return combined


# --- field rotation (pure card math + one lazy scipy rotate) --------------------------


def _card_float(cards: Mapping[str, Any], key: str) -> float | None:
    """One FITS card as a finite float, or None when missing/non-numeric."""
    value = cards.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _card_floats(cards: Mapping[str, Any], keys: Sequence[str]) -> list[float] | None:
    """The named cards as a list of finite floats, or None when any of them
    is missing / non-numeric."""
    values: list[float] = []
    for key in keys:
        value = _card_float(cards, key)
        if value is None:
            return None
        values.append(value)
    return values


def _cd_matrix(cards: Mapping[str, Any]) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """The effective 2x2 ``CD`` matrix of a header as ((cd11, cd12),
    (cd21, cd22)), from the ``CDi_j`` cards or from ``PCi_j`` x ``CDELT``;
    None when neither is complete."""
    cd = _card_floats(cards, ("CD1_1", "CD1_2", "CD2_1", "CD2_2"))
    if cd is not None:
        cd11, cd12, cd21, cd22 = cd
        return (cd11, cd12), (cd21, cd22)
    pc = _card_floats(cards, ("PC1_1", "PC1_2", "PC2_1", "PC2_2"))
    cdelt1 = _card_float(cards, "CDELT1")
    cdelt2 = _card_float(cards, "CDELT2")
    if pc is not None and cdelt1 is not None and cdelt2 is not None:
        pc11, pc12, pc21, pc22 = pc
        return (
            (pc11 * cdelt1, pc12 * cdelt2),
            (pc21 * cdelt1, pc22 * cdelt2),
        )
    return None


def header_rotation_deg(cards: Mapping[str, Any]) -> float | None:
    """The field rotation of a frame from its FITS ``cards``: the position
    angle of the image's +y axis (north) in degrees EAST of north,
    ``atan2(CD1_2, CD2_2)`` — 0.0 for a plain north-up ``CDELT`` header.

    ``cards`` — a mapping of FITS cards (a solved WCS's cards or a FITS
    header dict, see
    :func:`seestar_controller.store.frames.header_to_dict`). Returns None
    when the cards carry no celestial WCS at all (no ``CD``/``PC`` matrix
    and no ``CTYPE`` RA/DEC) — the caller then has no rotation estimate.
    """
    if not isinstance(cards, Mapping):
        raise TypeError(f"cards must be a mapping of FITS cards, got {cards!r}")
    ctype1 = str(cards.get("CTYPE1", "")).upper()
    ctype2 = str(cards.get("CTYPE2", "")).upper()
    has_celestial = "RA" in ctype1 and "DEC" in ctype2
    cd = _cd_matrix(cards)
    if cd is None:
        # no matrix: a CDELT-only celestial header is north-up (rotation 0)
        if has_celestial and _card_float(cards, "CDELT2") is not None:
            return 0.0
        return None
    (cd11, cd12), (cd21, cd22) = cd
    if cd11 == 0.0 and cd22 == 0.0 and cd12 == 0.0 and cd21 == 0.0:
        return None
    return math.degrees(math.atan2(cd12, cd22))


def wrap_180(delta_deg: float) -> float:
    """Wrap an angle difference in degrees to ``[-180, 180)``."""
    return (delta_deg + 180.0) % 360.0 - 180.0


def total_field_rotation_deg(rotations: Sequence[Any]) -> float | None:
    """The total field rotation over a session from the per-sub rotations
    (degrees, in ``[0, 180]``): the largest pairwise difference, unwrapped
    around the first rotation so the 0/360 wrap does not split the sample
    (a 350° vs 10° session is a 20° rotation, not 340°). Differences beyond
    180° fold back (a 200° rotation blurs like 160°).

    Returns None when fewer than 2 rotations are given (nothing to compare)
    or any entry is not a finite number; 0.0 for a constant series.
    """
    if isinstance(rotations, (str, bytes)) or not isinstance(rotations, Sequence):
        raise TypeError(f"rotations must be a sequence of numbers, got {rotations!r}")
    values: list[float] = []
    for rot in rotations:
        if isinstance(rot, bool) or not isinstance(rot, (int, float)):
            return None
        value = float(rot)
        if not math.isfinite(value):
            return None
        values.append(value)
    if len(values) < 2:
        return None
    base = values[0]
    unwrapped = [wrap_180(v - base) for v in values]
    span = max(unwrapped) - min(unwrapped)
    if span > 180.0:
        span = 360.0 - span
    return span


def max_rotation_displacement_px(rotation_deg: float, shape: Sequence[int]) -> float:
    """How far (in pixels) the farthest corner of an image of the given
    ``shape`` (``(ny, nx)`` — extra axes are ignored) moves under a rotation
    of ``rotation_deg`` about the image center: ``corner_radius * rad``.

    Raises :class:`TypeError` for a non-numeric ``rotation_deg`` and
    :class:`~.errors.StackSubsError` for a shape without at least 2 axes.
    """
    if isinstance(rotation_deg, bool) or not isinstance(rotation_deg, (int, float)):
        raise TypeError(f"rotation_deg must be a number, got {rotation_deg!r}")
    if (
        isinstance(shape, (str, bytes))
        or not isinstance(shape, Sequence)
        or len(shape) < 2
    ):
        raise StackSubsError(f"shape must be a (ny, nx, ...) sequence, got {shape!r}")
    ny, nx = int(shape[0]), int(shape[1])
    if ny < 1 or nx < 1:
        raise StackSubsError(f"shape axes must be positive, got {shape!r}")
    corner_radius = math.hypot(ny, nx) / 2.0
    return corner_radius * math.radians(abs(float(rotation_deg)))


def rotation_exceeds_threshold(
    rotation_deg: float,
    shape: Sequence[int],
    *,
    threshold_px: float = DEROTATE_THRESHOLD_PX,
) -> bool:
    """True when a total field rotation of ``rotation_deg`` moves the
    farthest corner of an image of ``shape`` by at least ``threshold_px``
    pixels (:data:`DEROTATE_THRESHOLD_PX` by default, ~1 star FWHM at a
    typical ~2 px seeing) — i.e. the pixel-wise median would visibly smear.
    """
    return max_rotation_displacement_px(rotation_deg, shape) >= threshold_px


def derotate_array(array: Any, angle_deg: float) -> np.ndarray:
    """Rotate the image ``array`` about its center by ``angle_deg`` in PIXEL
    position angle (positive = from the +y axis toward +x, i.e. eastward on
    the sky for the usual ``CDELT1 < 0`` convention — the scipy
    :func:`scipy.ndimage.rotate` convention, verified against
    :class:`astropy.wcs.WCS`). ``derotate_array(sub, ref_rotation -
    sub_rotation)`` therefore aligns a sub with field rotation
    ``sub_rotation`` to the reference rotation ``ref_rotation``.

    The shape is kept (``reshape=False``); the rotated-in corners are filled
    with NaN (combine them with :func:`median_combine` ``nan_safe=True``).
    2-D ``(ny, nx)`` and channel-last 3-D ``(ny, nx, c)`` arrays both work.
    Linear (order 1) interpolation, so a sharp star stays sharp.

    Raises :class:`TypeError` for a non-array / non-numeric angle and
    :class:`~.errors.StackSubsError` for arrays with fewer than 2 axes.
    """
    if not isinstance(array, np.ndarray):
        raise TypeError(f"array must be a numpy array, got {type(array).__name__}")
    if array.ndim < 2:
        raise StackSubsError(f"array must have at least 2 axes, got {array.shape!r}")
    if isinstance(angle_deg, bool) or not isinstance(angle_deg, (int, float)):
        raise TypeError(f"angle_deg must be a number, got {angle_deg!r}")
    if not math.isfinite(float(angle_deg)):
        raise StackSubsError(f"angle_deg must be finite, got {angle_deg!r}")
    if float(angle_deg) == 0.0:
        return array.copy()
    if not np.issubdtype(array.dtype, np.floating):
        array = array.astype(np.float32)  # NaN corner fill needs a float dtype
    from scipy import ndimage  # lazy: heavy third-party import

    rotated = ndimage.rotate(
        array,
        float(angle_deg),
        axes=(0, 1),
        reshape=False,
        order=1,
        mode="constant",
        cval=np.nan,
    )
    return rotated


# --- star-based registration (seestar-controller#1: alt-az drift + WCS noise) -----------

#: A sub is registered by stars when at least this many reference stars match.
REGISTER_MIN_STARS = 5
#: Reference stars are matched to detected peaks within this many pixels
#: (the WCS prediction is only the initial guess).
REGISTER_MATCH_PX = 15.0
#: How many of the brightest reference stars are used for the fit.
REGISTER_MAX_STARS = 100


def detect_peaks(
    array: Any,
    *,
    threshold_sigma: float = 5.0,
    max_peaks: int = REGISTER_MAX_STARS,
) -> np.ndarray:
    """Detect bright point sources in ``array`` — pure numpy local-maxima
    finder: pixels that are the maximum of their 3x3 neighbourhood and
    above ``median + threshold_sigma * MAD``, centroid-refined over a 5x5
    box, sorted by flux, capped at ``max_peaks``.

    Returns an ``(N, 2)`` float array of ``(x, y)`` pixel positions
    (column, row). Empty ``(0, 2)`` when nothing is found.
    """
    if not isinstance(array, np.ndarray):
        raise TypeError(f"array must be a numpy array, got {type(array).__name__}")
    if array.ndim != 2:
        raise StackSubsError(f"array must be 2-D, got shape {array.shape!r}")
    a = np.asarray(array, dtype=np.float64)
    if not np.isfinite(a).all():
        a = np.where(np.isfinite(a), a, np.nanmedian(a[np.isfinite(a)]) if np.isfinite(a).any() else 0.0)
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med))) * 1.4826
    if mad <= 0:
        mad = float(np.std(a)) or 1.0
    threshold = med + threshold_sigma * mad
    if a.shape[0] < 3 or a.shape[1] < 3:
        return np.empty((0, 2))
    # local maxima in a 3x3 window (shift-and-compare, no scipy); strict ">"
    # on the "after" neighbours breaks ties on flat-topped peaks so one
    # star yields exactly one maximum
    padded = np.pad(a, 1, mode="constant", constant_values=-np.inf)
    is_max = np.ones(a.shape, dtype=bool)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            shifted = padded[1 + dy : 1 + dy + a.shape[0], 1 + dx : 1 + dx + a.shape[1]]
            if (dy, dx) in ((-1, -1), (-1, 0), (-1, 1), (0, -1)):
                is_max &= a >= shifted
            else:
                is_max &= a > shifted
    is_max &= a >= threshold
    ys, xs = np.nonzero(is_max)
    if len(xs) == 0:
        return np.empty((0, 2))
    flux = a[ys, xs]
    order = np.argsort(flux)[::-1][:max_peaks]
    peaks = []
    for j in order:
        y0, x0 = int(ys[j]), int(xs[j])
        y_lo, y_hi = max(0, y0 - 2), min(a.shape[0], y0 + 3)
        x_lo, x_hi = max(0, x0 - 2), min(a.shape[1], x0 + 3)
        patch = np.clip(a[y_lo:y_hi, x_lo:x_hi] - med, 0.0, None)
        total = float(patch.sum())
        if total <= 0:
            peaks.append((float(x0), float(y0)))
            continue
        yy, xx = np.mgrid[y_lo:y_hi, x_lo:x_hi]
        cx = float((patch * xx).sum() / total)
        cy = float((patch * yy).sum() / total)
        peaks.append((cx, cy))
    return np.array(peaks, dtype=np.float64)


def estimate_shift_fft(ref: Any, sub: Any) -> tuple[float, float]:
    """Coarse translation ``(dx, dy)`` (pixels, x/y order) between two
    same-shaped images via FFT cross-correlation with a Hann window:
    ``sub[x] ~= ref[x - (dx, dy)]``. Pure numpy. Returns ``(0.0, 0.0)``
    when the images are flat (no correlation peak).
    """
    a = np.asarray(ref, dtype=np.float64)
    b = np.asarray(sub, dtype=np.float64)
    if a.shape != b.shape or a.ndim != 2:
        raise StackSubsError(f"need two same-shaped 2-D arrays, got {a.shape} vs {b.shape}")
    a = a - np.median(a)
    b = b - np.median(b)
    if not np.isfinite(a).all():
        a = np.nan_to_num(a)
    if not np.isfinite(b).all():
        b = np.nan_to_num(b)
    ny, nx = a.shape
    wy = np.hanning(ny)[:, None]
    wx = np.hanning(nx)[None, :]
    win = wy * wx
    fa = np.fft.fft2(a * win)
    fb = np.fft.fft2(b * win)
    # peak at d with sub[x] ~= ref[x - d], i.e. d = p_sub - p_ref (content drift)
    corr = np.fft.ifft2(np.conj(fa) * fb).real
    peak = np.unravel_index(int(np.argmax(corr)), corr.shape)
    dy, dx = float(peak[0]), float(peak[1])
    if dx > nx // 2:
        dx -= nx
    if dy > ny // 2:
        dy -= ny
    return dx, dy


def match_nearest(
    predicted_xy: np.ndarray,
    stars_xy: np.ndarray,
    *,
    max_dist: float = REGISTER_MATCH_PX,
) -> tuple[np.ndarray, np.ndarray]:
    """Greedy nearest matching: each predicted point to the closest star within
    ``max_dist`` pixels. Returns ``(pred_idx, star_idx)`` index arrays."""
    predicted_xy = np.asarray(predicted_xy, dtype=np.float64)
    stars_xy = np.asarray(stars_xy, dtype=np.float64)
    if len(predicted_xy) == 0 or len(stars_xy) == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    used_stars: set[int] = set()
    pred_idx: list[int] = []
    star_idx: list[int] = []
    for i, (px, py) in enumerate(predicted_xy):
        d2 = (stars_xy[:, 0] - px) ** 2 + (stars_xy[:, 1] - py) ** 2
        j = int(np.argmin(d2))
        if math.sqrt(float(d2[j])) <= max_dist and j not in used_stars:
            used_stars.add(j)
            pred_idx.append(i)
            star_idx.append(j)
    return np.array(pred_idx, dtype=np.int64), np.array(star_idx, dtype=np.int64)


def fit_similarity(
    src_xy: np.ndarray, dst_xy: np.ndarray
) -> tuple[float, float, float, float]:
    """Least-squares similarity transform ``dst = M @ src + t`` with
    ``M = [[a, -b], [b, a]]`` (rotation + uniform scale, no shear) mapping
    ``src_xy`` onto ``dst_xy`` — both ``(N, 2)`` ``(x, y)`` arrays with the
    same length >= 2.

    Returns ``(a, b, tx, ty)``. Raises :class:`StackSubsError` when fewer
    than 2 point pairs are given.
    """
    src = np.asarray(src_xy, dtype=np.float64)
    dst = np.asarray(dst_xy, dtype=np.float64)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 2 or len(src) < 2:
        raise StackSubsError(
            f"need >= 2 matching (N, 2) point pairs, got {src.shape} vs {dst.shape}"
        )
    n = len(src)
    A = np.zeros((2 * n, 4))
    bvec = np.zeros(2 * n)
    A[0::2, 0] = src[:, 0]
    A[0::2, 1] = -src[:, 1]
    A[0::2, 2] = 1.0
    A[1::2, 0] = src[:, 1]
    A[1::2, 1] = src[:, 0]
    A[1::2, 3] = 1.0
    bvec[0::2] = dst[:, 0]
    bvec[1::2] = dst[:, 1]
    sol, *_ = np.linalg.lstsq(A, bvec, rcond=None)
    return float(sol[0]), float(sol[1]), float(sol[2]), float(sol[3])


def warp_to_reference(
    array: Any, a: float, b: float, tx: float, ty: float
) -> np.ndarray:
    """Warp ``array`` (the SUB frame) into the reference frame, given the
    fitted similarity ``sub = M @ ref + t`` (``M = [[a, -b], [b, a]]`` in
    ``(x, y)`` order) mapping reference pixels to sub pixels.

    Uses :func:`scipy.ndimage.affine_transform` (lazy import) so that
    ``output[ref] = input[M @ ref + t]``; the shape is kept and the
    warped-in corners are NaN-filled (combine with
    :func:`median_combine` ``nan_safe=True``). Linear interpolation.
    """
    if not isinstance(array, np.ndarray):
        raise TypeError(f"array must be a numpy array, got {type(array).__name__}")
    if array.ndim < 2:
        raise StackSubsError(f"array must have at least 2 axes, got {array.shape!r}")
    if not np.issubdtype(array.dtype, np.floating):
        array = array.astype(np.float32)  # NaN corner fill needs a float dtype
    from scipy import ndimage  # lazy: heavy third-party import

    M = np.array([[a, -b], [b, a]], dtype=np.float64)
    t = np.array([tx, ty], dtype=np.float64)
    # ndimage works in (row, col) = (y, x) axis order: input = M_xy @ output_xy + t
    matrix = np.array([[M[1, 1], M[1, 0]], [M[0, 1], M[0, 0]]])
    offset = np.array([t[1], t[0]])
    warped = ndimage.affine_transform(
        array,
        matrix,
        offset=offset,
        output_shape=array.shape,
        order=1,
        mode="constant",
        cval=np.nan,
    )
    return warped
