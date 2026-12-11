"""Georeferencing of an ALF map digitized by CartoDialect.

CartoDialect gives the position of the survey points on the image for only a
few maps (including map 2, "ABOYER"). Since all ALF maps are printed on the
same base map, the image of the requested map is registered onto that of map 2
(block-wise phase correlation), then a polynomial (longitude, latitude) ->
image coordinates is fitted.

Image coordinates are OpenSeadragon's: x and y divided by the image width.

Besides maps of the whole of France, this handles the partial maps at the end of the
atlas (from 1422 on): the southern half of France ("B" maps), the south-east quarter
with doubled longitudes ("C" maps, like 1912), and plates holding two "C" maps side by
side, which CartoDialect gives to both maps (1903 and 1904).
"""
import io
import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, TypedDict

import numpy as np
from PIL import Image
from scipy import ndimage

REFERENCE_MAP = "0002"
REFERENCE_IMAGE = "cartealf0002"
LON0, LAT0 = 2.5, 46.5  # centering, for a well-conditioned polynomial fit
GEO_ORDER = 3

type ReadDzc = Callable[[str], bytes]  # reads a file of the DZI collection (descriptor or tile)
type Transform = Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]


class SurveyPoint(TypedDict):
    """An ALF survey point, as returned by CartoDialect's findAllSurveyPoints."""
    spIdentifier: int  # ALF point number
    placeName: str
    dbPediaLink: str
    bnfLink: str
    gallicaNoteBookLink: str  # "pas de Carnet" when there is none
    country: str  # e.g. "FR"
    latitude: str  # decimal degrees, as text: "46.792"
    longitude: str
    dateEnquete: str  # survey date, "1899-01-18"
    nbTemoins: int  # number of informants
    sexeTemoin1: str  # first informant's sex: "féminin"...
    ageTemoin1: str  # first informant's age: "30", or "inconnu"
    infosTemoins: list[str]  # one description per informant


class InventoryEntry(TypedDict):
    """A survey point on a map, as returned by CartoDialect's findAllInventoryEntriesForD3."""
    inventoryEntry: str  # resource URI
    xViewport: float  # position on the map image, divided by the image width
    yViewport: float
    mapIdentifier: str  # e.g. "0002"
    spIdentifier: int  # ALF point number (see SurveyPoint)
    hasResponse: bool
    rousselotPhoneticForm: str
    complementaryInformation: str
    author: str
    color: str  # CSS color: "rgb(44, 62, 80)"
    isMultipleAuthor: bool


class Georef(TypedDict):
    """Georeferencing of a map, as sent to the interface (static/app.js)."""
    map_id: str
    width: int  # image size, in pixels
    height: int
    x_range: list[float]  # part of the image showing the map, divided by its width: [0, 1], or one half of a plate of two maps
    lon0: float
    lat0: float
    order: int
    cx: list[float]  # polynomial coefficients: x = sum(cx[k] * (lon - lon0)**i * (lat - lat0)**j)
    cy: list[float]
    matched_blocks: int | None  # None for the reference map, which needs no registration
    registration_residual: float
    median_error: float
    fitted_points: int


def reduced_image(read_dzc: ReadDzc, image: str, target: int = 1200) -> tuple[Image.Image, int, int]:
    """Rebuilds the map image from its DZI tiles, at ~`target` px."""
    xml = read_dzc(f"{image}.xml").decode("utf-8-sig")
    attr = lambda name: int(re.findall(rf'{name}="(\d+)"', xml)[0])
    W, H, ts, ov = attr("Width"), attr("Height"), attr("TileSize"), attr("Overlap")
    max_level = math.ceil(math.log2(max(W, H)))
    level = max_level
    while max(W, H) / 2 ** (max_level - level + 1) >= target:
        level -= 1
    w, h = math.ceil(W / 2 ** (max_level - level)), math.ceil(H / 2 ** (max_level - level))
    img = Image.new("L", (w, h))
    tiles = [(c, r) for c in range(math.ceil(w / ts)) for r in range(math.ceil(h / ts))]

    def load(cr: tuple[int, int]) -> tuple[tuple[int, int], Image.Image]:
        c, r = cr
        data = read_dzc(f"{image}_files/{level}/{c}_{r}.jpg")
        return cr, Image.open(io.BytesIO(data)).convert("L")

    with ThreadPoolExecutor(8) as ex:
        for (c, r), t in ex.map(load, tiles):
            img.paste(t, (c * ts - (ov if c else 0), r * ts - (ov if r else 0)))
    return img, W, H


def same_image(read_dzc: ReadDzc, a: str, b: str) -> bool:
    """Whether two DZI images show the same scan (compared at ~200 px)."""
    ia, ib = (np.asarray(reduced_image(read_dzc, image, target=200)[0], dtype=np.float32) for image in (a, b))
    return ia.shape == ib.shape and float(np.abs(ia - ib).mean()) < 1


def _prep(img: Image.Image, width: int) -> np.ndarray:
    """Image -> "positive ink" array, high-pass filtered, at the given width."""
    h = round(img.height * width / img.width)
    a = 255 - np.asarray(img.resize((width, h), Image.Resampling.LANCZOS), dtype=np.float32)
    return np.clip(a - ndimage.uniform_filter(a, 15), 0, None)


def _phase_correlation(a: np.ndarray, b: np.ndarray) -> tuple[int, int, float]:
    """Shift (dy, dx) that overlays b on a, and sharpness of the peak."""
    H, W = max(a.shape[0], b.shape[0]), max(a.shape[1], b.shape[1])
    R = np.fft.rfft2(a, (H, W)) * np.conj(np.fft.rfft2(b, (H, W)))
    c = np.fft.irfft2(R / (np.abs(R) + 1e-9), (H, W))
    c = ndimage.gaussian_filter(c, 1, mode="wrap")
    i = np.unravel_index(np.argmax(c), c.shape)
    dy, dx = [int(v) if v <= n // 2 else int(v - n) for v, n in zip(i, c.shape)]
    return dy, dx, float(c[i] / (c.std() + 1e-12))


def _terms(x: np.ndarray, y: np.ndarray, order: int) -> np.ndarray:
    return np.stack([x**i * y**j for i in range(order + 1) for j in range(order + 1 - i)], 1)


def _fit(src: np.ndarray, dst: np.ndarray, order: int,
         threshold: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Iterative least squares, discarding outliers.
    -> x and y coefficients, mask of the points kept, residual of each point"""
    keep = np.ones(len(src), bool)
    A = _terms(src[:, 0], src[:, 1], order)
    for _ in range(6):
        cx, *_ = np.linalg.lstsq(A[keep], dst[keep, 0], rcond=None)
        cy, *_ = np.linalg.lstsq(A[keep], dst[keep, 1], rcond=None)
        r = np.hypot(A @ cx - dst[:, 0], A @ cy - dst[:, 1])
        keep = r < max(threshold, 3 * np.median(r[keep]))
    return cx, cy, keep, r


def _global_scale(R: np.ndarray, target: Image.Image, coarse: int) -> tuple[float, float, int, int]:
    """Finds the scale and shift that overlay `target` on `R`.
    -> (peak sharpness, scale, dx, dy)"""
    candidates = []
    for s in np.exp(np.arange(math.log(0.4), math.log(2.6), 0.015)):
        dy, dx, peak = _phase_correlation(_prep(target, round(coarse * s)), R)
        candidates.append((peak, float(s), dx, dy))
    return max(candidates, key=lambda c: c[0])


def register(ref: Image.Image, target: Image.Image, coarse: int = 500, fine: int = 1200,
             block: int = 128, step: int = 96) -> tuple[Transform, int, float]:
    """Transform (2nd-order polynomial) from `ref` coordinates to `target` coordinates.
    -> transform, number of matched blocks, median residual"""
    # 1. global scale and shift. Half maps (A/B) and "C" maps have a "doubled
    #    longitude scale": if nothing matches, squeeze them to half their width
    #    and try again.
    R = _prep(ref, coarse)
    candidates = []
    for stretch in (1, 2):
        t = target if stretch == 1 else target.resize((target.width // 2, target.height))
        peak, s, dx, dy = _global_scale(R, t, coarse)
        candidates.append((peak, s, dx, dy, stretch, t))
        if peak > 15:
            break
    _, s, dx, dy, stretch, target = max(candidates, key=lambda c: c[0])
    # 2. block-by-block refinement, with blocks close enough for about 12 of them across
    #    the part of the reference the target shows (much less than its width for a "C" map)
    Rf, Tf = _prep(ref, fine), _prep(target, round(fine * s))
    k, m = fine / coarse, block // 2
    shown_width = min(Rf.shape[1], Tf.shape[1] - dx * k) - max(0, -dx * k)
    step = max(24, min(step, round(shown_width / 12)))
    src: list[tuple[float, float]] = []
    dst: list[tuple[float, float]] = []
    for y0 in range(0, Rf.shape[0] - block, step):
        for x0 in range(0, Rf.shape[1] - block, step):
            a = Rf[y0:y0 + block, x0:x0 + block]
            tx, ty = round(x0 + dx * k), round(y0 + dy * k)
            if a.std() < 2 or tx < m or ty < m or ty + block + m > Tf.shape[0] or tx + block + m > Tf.shape[1]:
                continue
            ddy, ddx, peak = _phase_correlation(Tf[ty - m:ty + block + m, tx - m:tx + block + m], np.pad(a, m))
            if peak < 6:
                continue
            cx, cy = x0 + block / 2, y0 + block / 2
            src.append((cx / fine, cy / fine))
            dst.append(((cx + dx * k + ddx) / Tf.shape[1], (cy + dy * k + ddy) / Tf.shape[1]))
    if len(src) < 20:
        raise ValueError("recalage impossible sur le fond de la carte de référence, pas assez de correspondances")
    coef_x, coef_y, keep, r = _fit(np.array(src), np.array(dst), 2, 3 / fine)

    def transform(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        # (coordinates are divided by the width: the horizontal squeeze only changes y)
        return _terms(x, y, 2) @ coef_x, _terms(x, y, 2) @ coef_y / stretch

    return transform, int(keep.sum()), float(np.median(r[keep]))


def georeference(map_id: str, image: str, read_dzc: ReadDzc, survey_points: list[SurveyPoint],
                 reference_positions: list[InventoryEntry],
                 half: Literal["left", "right"] | None = None) -> Georef:
    """Computes the georeferencing of map `map_id` (DZI image `image`).

    survey_points       : findAllSurveyPoints response (lat/lon of the ALF survey points)
    reference_positions : findAllInventoryEntriesForD3 response for the reference map
    half                : on a plate holding two maps side by side, the half showing this one
    """
    geo = {p["spIdentifier"]: (float(p["longitude"]), float(p["latitude"])) for p in survey_points}
    pos = [e for e in reference_positions if e["spIdentifier"] in geo and e["xViewport"] > 0]
    x = np.array([e["xViewport"] for e in pos])
    y = np.array([e["yViewport"] for e in pos])
    ll = np.array([geo[e["spIdentifier"]] for e in pos]) - (LON0, LAT0)

    img, W, H = reduced_image(read_dzc, image)
    left, width = (0, img.width) if half is None else (0 if half == "left" else img.width // 2, img.width // 2)
    blocks: int | None = None
    residual = 0.0
    if image != REFERENCE_IMAGE:
        ref, _, _ = reduced_image(read_dzc, REFERENCE_IMAGE)
        transform, blocks, residual = register(ref, img.crop((left, 0, left + width, img.height)))
        x, y = transform(x, y)  # divided by the width of the cropped image
        # (on a partial map, the survey points outside the map are kept: they are
        # extrapolated by the registration, and steady the fit near the edges)
        x, y = (x * width + left) / img.width, y * width / img.width
    cx, cy, keep, r = _fit(ll, np.stack([x, y], 1), GEO_ORDER, 0.004)
    return {
        "map_id": map_id,
        "width": W,
        "height": H,
        "x_range": [left / img.width, (left + width) / img.width],
        "lon0": LON0,
        "lat0": LAT0,
        "order": GEO_ORDER,
        "cx": cx.tolist(),
        "cy": cy.tolist(),
        "matched_blocks": blocks,
        "registration_residual": residual,
        "median_error": float(np.median(r[keep])),
        "fitted_points": int(keep.sum()),
    }
