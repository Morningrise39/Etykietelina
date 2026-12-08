"""Core PDF label extraction, auto-cropping, scaling, 2D bin packing, and PDF assembly."""

from __future__ import annotations

import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

import pymupdf

PT_PER_MM = 72.0 / 25.4
A4_WIDTH_MM = 210.0
A4_HEIGHT_MM = 297.0
A4_AREA_MM2 = A4_WIDTH_MM * A4_HEIGHT_MM

# Pixel luminance below this threshold (0=black, 255=white) counts as visible ink/content.
CONTENT_GRAY_THRESHOLD = 245
_INK_TRANSLATE_TABLE = bytes(
    1 if v < CONTENT_GRAY_THRESHOLD else 0 for v in range(256)
)


@dataclass(frozen=True)
class MergeOptions:
    """Configuration for label sizing and A4 sheet packing."""

    # How to scale full-A4 labels:
    # - "half": shrink to 1/2 of an A4 page (A5 — 2 per A4, or 1 + two 1/4 labels per A4)
    # - "quarter": shrink to 1/4 of an A4 page (A6 — 50% linear scale, 4 per A4)
    large_label_mode: str = "half"
    margin_mm: float = 4.0
    gap_mm: float = 3.0
    draw_cut_lines: bool = False
    detect_dpi: int = 96
    pad_mm: float = 1.0

    @property
    def printable_w_mm(self) -> float:
        return A4_WIDTH_MM - 2.0 * self.margin_mm

    @property
    def printable_h_mm(self) -> float:
        return A4_HEIGHT_MM - 2.0 * self.margin_mm

    @property
    def quarter_slot_mm(self) -> tuple[float, float]:
        """(short_side, long_side) of one 1/4-page slot on A4 portrait."""
        w = (self.printable_w_mm - self.gap_mm) / 2.0
        h = (self.printable_h_mm - self.gap_mm) / 2.0
        return (min(w, h), max(w, h))

    @property
    def half_slot_mm(self) -> tuple[float, float]:
        """(short_side, long_side) of one 1/2-page slot on A4 portrait."""
        w = self.printable_w_mm
        h = (self.printable_h_mm - self.gap_mm) / 2.0
        return (min(w, h), max(w, h))


@dataclass
class LabelItem:
    """A single cropped label extracted from an input PDF page."""

    source_path: Path
    page_index: int
    source_page_size_mm: tuple[float, float]
    visual_crop_pt: pymupdf.Rect
    raw_crop_pt: pymupdf.Rect
    page_rotation: int
    content_w_mm: float
    content_h_mm: float
    size_class: str  # "full_a4", "double_label", "half_a4", "quarter_a4", "small"
    target_w_mm: float
    target_h_mm: float
    scale: float
    is_double_label: bool = False


@dataclass
class PlacedLabel:
    """Placement of a LabelItem on a specific output A4 page."""

    item: LabelItem
    output_page: int
    x_mm: float
    y_mm: float
    w_mm: float
    h_mm: float
    rotated: bool


@dataclass
class FileInspection:
    """Summary of labels found in a single input PDF file."""

    path: Path
    page_count: int
    labels: list[LabelItem]
    blank_pages: int
    error: str | None = None


@dataclass
class MergeResult:
    """Summary returned after building the merged output PDF."""

    output_path: Path
    input_files: int
    input_pages: int
    labels_placed: int
    blank_pages_skipped: int
    output_pages: int
    large_labels_scaled: int
    placements: list[PlacedLabel] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _detect_content_with_mask(
    page: pymupdf.Page,
    dpi: int = 96,
    pad_mm: float = 1.0,
) -> tuple[pymupdf.Rect, bytes, int, int, tuple[int, int, int, int]] | None:
    """Render page to grayscale ink mask and return (vis_rect, mask, w, h, px_bbox)."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    w, h = pix.width, pix.height
    if w <= 0 or h <= 0:
        return None

    mask = pix.samples.translate(_INK_TRANSLATE_TABLE)
    first_nz = mask.find(b"\x01")
    if first_nz == -1:
        return None
    last_nz = mask.rfind(b"\x01")

    y0 = first_nz // w
    y1 = last_nz // w + 1

    x0 = w
    x1 = 0
    for y in range(y0, y1):
        row = mask[y * w : (y + 1) * w]
        lx = row.find(b"\x01")
        if lx != -1:
            if lx < x0:
                x0 = lx
            rx = row.rfind(b"\x01") + 1
            if rx > x1:
                x1 = rx

    if x0 >= x1 or y0 >= y1:
        return None

    page_rect = page.rect
    sx = page_rect.width / w
    sy = page_rect.height / h
    pad_pt = pad_mm * PT_PER_MM

    vis_rect = pymupdf.Rect(
        max(page_rect.x0, x0 * sx - pad_pt),
        max(page_rect.y0, y0 * sy - pad_pt),
        min(page_rect.x1, x1 * sx + pad_pt),
        min(page_rect.y1, y1 * sy + pad_pt),
    )
    if vis_rect.width <= 1.0 or vis_rect.height <= 1.0:
        return None
    return (vis_rect, mask, w, h, (x0, y0, x1, y1))


def detect_content_bbox_pt(
    page: pymupdf.Page,
    dpi: int = 96,
    pad_mm: float = 1.0,
) -> pymupdf.Rect | None:
    """Detect the visual content bounding box of a PDF page in visual page coordinates.

    Renders the page in grayscale so invisible white full-page background rects or
    whitespace inside embedded raster images are ignored accurately.
    Returns None if the page is completely blank.
    """
    detected = _detect_content_with_mask(page, dpi=dpi, pad_mm=pad_mm)
    return None if detected is None else detected[0]


_TOKEN_RE = re.compile(r"[0-9A-Za-zÀ-ž]{3,}")


def _detect_double_panel_label(
    page: pymupdf.Page,
    vis_crop: pymupdf.Rect,
    mask: bytes,
    pix_w: int,
    pix_h: int,
    px_bbox: tuple[int, int, int, int],
) -> bool:
    """Detect a full-page two-panel/duplicate carrier label (e.g. Vinted InPost+Packeta).

    Some carriers emit a double label (outer parcel sticker + inner copy side-by-side)
    on an A6/custom MediaBox that fills ~80-95% of the PDF page. Printing that whole
    two-panel page at 1/4 A4 shrinks each label to unreadable A7; detecting it ensures
    it is treated as a large label (1/2 A4 by default, so each half is crisp A6).
    """
    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        return False
    page_fill_ratio = (vis_crop.width * vis_crop.height) / page_area
    if page_fill_ratio < 0.60:
        return False

    split_horiz = vis_crop.width >= vis_crop.height

    # 1. Text duplication check across the two halves along the long axis
    words = page.get_text("words")
    if words:
        mid = (
            (vis_crop.x0 + vis_crop.x1) / 2.0
            if split_horiz
            else (vis_crop.y0 + vis_crop.y1) / 2.0
        )
        tokens_a: set[str] = set()
        tokens_b: set[str] = set()
        for wx0, wy0, wx1, wy1, text, *_ in words:
            center = (wx0 + wx1) / 2.0 if split_horiz else (wy0 + wy1) / 2.0
            toks = [t.lower() for t in _TOKEN_RE.findall(text)]
            if not toks:
                continue
            if center < mid:
                tokens_a.update(toks)
            else:
                tokens_b.update(toks)
        min_count = min(len(tokens_a), len(tokens_b))
        if min_count >= 6:
            overlap = len(tokens_a & tokens_b) / min_count
            if overlap >= 0.45:
                return True

    # 2. Visual 16x16 grid similarity check (handles rasterized / image-only double labels)
    x0, y0, x1, y1 = px_bbox
    cw = x1 - x0
    ch = y1 - y0
    if cw < 32 or ch < 32:
        return False

    grid_n = 16
    if split_horiz:
        half_w = cw // 2
        if half_w < grid_n:
            return False
        ax0, ax1, ay0, ay1 = x0, x0 + half_w, y0, y1
        bx0, bx1, by0, by1 = x1 - half_w, x1, y0, y1
    else:
        half_h = ch // 2
        if half_h < grid_n:
            return False
        ax0, ax1, ay0, ay1 = x0, x1, y0, y0 + half_h
        bx0, bx1, by0, by1 = x0, x1, y1 - half_h, y1

    def _grid_vector(gx0: int, gx1: int, gy0: int, gy1: int) -> list[float]:
        gw = gx1 - gx0
        gh = gy1 - gy0
        vec: list[float] = []
        for gy in range(grid_n):
            ry0 = gy0 + (gy * gh) // grid_n
            ry1 = max(ry0 + 1, gy0 + ((gy + 1) * gh) // grid_n)
            for gx in range(grid_n):
                rx0 = gx0 + (gx * gw) // grid_n
                rx1 = max(rx0 + 1, gx0 + ((gx + 1) * gw) // grid_n)
                ink = 0
                total = (ry1 - ry0) * (rx1 - rx0)
                for ry in range(ry0, ry1):
                    ink += mask[ry * pix_w + rx0 : ry * pix_w + rx1].count(1)
                vec.append(ink / total if total else 0.0)
        return vec

    va = _grid_vector(ax0, ax1, ay0, ay1)
    vb = _grid_vector(bx0, bx1, by0, by1)
    mean_a = sum(va) / len(va)
    mean_b = sum(vb) / len(vb)
    if min(mean_a, mean_b) < 0.02:
        return False
    if min(mean_a, mean_b) / max(mean_a, mean_b) < 0.55:
        return False

    dot = sum(a * b for a, b in zip(va, vb))
    norm_a = math.sqrt(sum(a * a for a in va))
    norm_b = math.sqrt(sum(b * b for b in vb))
    if norm_a > 0 and norm_b > 0:
        cosine = dot / (norm_a * norm_b)
        if cosine >= 0.80:
            return True

    return False


def classify_and_size_label(
    content_w_mm: float,
    content_h_mm: float,
    options: MergeOptions,
    is_double_label: bool = False,
    size_override: str | None = None,
) -> tuple[str, float, float, float]:
    """Classify a label by its physical content size and compute its target size on A4.

    Returns (size_class, target_w_mm, target_h_mm, scale).
    """
    short_mm = min(content_w_mm, content_h_mm)
    long_mm = max(content_w_mm, content_h_mm)
    area_ratio = (content_w_mm * content_h_mm) / A4_AREA_MM2

    q_short, q_long = options.quarter_slot_mm
    h_short, h_long = options.half_slot_mm

    # Optional manual override from UI ("half" or "quarter")
    if size_override == "half":
        scale = min(h_short / short_mm, h_long / long_mm)
        return ("half_a4", content_w_mm * scale, content_h_mm * scale, scale)
    if size_override == "quarter":
        scale = min(q_short / short_mm, q_long / long_mm)
        return ("quarter_a4", content_w_mm * scale, content_h_mm * scale, scale)

    # 1. Large label (occupies full A4 page OR full-page double/two-panel label)
    is_full_a4 = area_ratio >= 0.52 or (short_mm > 152.0 and long_mm > 215.0)
    if is_full_a4 or is_double_label:
        if options.large_label_mode == "quarter":
            slot_short, slot_long = q_short, q_long
        else:
            slot_short, slot_long = h_short, h_long
        scale = min(slot_short / short_mm, slot_long / long_mm)
        if is_full_a4:
            scale = min(scale, 1.0)
        size_cls = "full_a4" if is_full_a4 else "double_label"
        return (size_cls, content_w_mm * scale, content_h_mm * scale, scale)

    # 2. Quarter-page (A6 / 100x150 / Orlen / InPost / DPD) or smaller label
    if short_mm <= 112.0 and long_mm <= 160.0:
        if short_mm <= q_short and long_mm <= q_long:
            size_class = "small" if area_ratio < 0.14 else "quarter_a4"
            return (size_class, content_w_mm, content_h_mm, 1.0)
        # Slightly oversized A6 (e.g., borderless 105x148 or 100x150) -> gently fit in 1/4 slot
        scale = min(q_short / short_mm, q_long / long_mm, 1.0)
        return ("quarter_a4", content_w_mm * scale, content_h_mm * scale, scale)

    # 3. Medium / half-page (A5) label
    if short_mm <= h_short and long_mm <= h_long:
        return ("half_a4", content_w_mm, content_h_mm, 1.0)
    scale = min(h_short / short_mm, h_long / long_mm, 1.0)
    return ("half_a4", content_w_mm * scale, content_h_mm * scale, scale)


def _open_pdf(path: Path) -> pymupdf.Document:
    doc = pymupdf.open(str(path))
    if doc.is_encrypted:
        if not doc.authenticate(""):
            doc.close()
            raise ValueError(f"Plik PDF jest zabezpieczony hasłem: {path.name}")
    return doc


def inspect_pdf_file(
    path: Path | str,
    options: MergeOptions | None = None,
) -> FileInspection:
    """Inspect one PDF file and extract LabelItem metadata for all non-blank pages."""
    opts = options or MergeOptions()
    pdf_path = Path(path)
    labels: list[LabelItem] = []
    blank_pages = 0

    try:
        doc = _open_pdf(pdf_path)
    except Exception as exc:
        return FileInspection(
            path=pdf_path,
            page_count=0,
            labels=[],
            blank_pages=0,
            error=str(exc),
        )

    try:
        page_count = len(doc)
        for pno in range(page_count):
            page = doc[pno]
            detected = _detect_content_with_mask(
                page, dpi=opts.detect_dpi, pad_mm=opts.pad_mm
            )
            if detected is None:
                blank_pages += 1
                continue

            vis_crop, mask, pix_w, pix_h, px_bbox = detected

            # page.derotation_matrix maps visual page.rect -> unrotated rect (0, 0, crop_w, crop_h),
            # which matches src_page.rect after src_page.set_rotation(0) in render_merged_pdf.
            unrot_bounds = pymupdf.Rect(
                0.0, 0.0, page.cropbox.width, page.cropbox.height
            )
            raw_crop = (vis_crop * page.derotation_matrix) & unrot_bounds
            if raw_crop.is_empty or raw_crop.width <= 1.0 or raw_crop.height <= 1.0:
                raw_crop = unrot_bounds

            content_w_mm = vis_crop.width / PT_PER_MM
            content_h_mm = vis_crop.height / PT_PER_MM
            is_double = _detect_double_panel_label(
                page, vis_crop, mask, pix_w, pix_h, px_bbox
            )
            size_class, target_w, target_h, scale = classify_and_size_label(
                content_w_mm, content_h_mm, opts, is_double_label=is_double
            )
            labels.append(
                LabelItem(
                    source_path=pdf_path,
                    page_index=pno,
                    source_page_size_mm=(
                        page.rect.width / PT_PER_MM,
                        page.rect.height / PT_PER_MM,
                    ),
                    visual_crop_pt=vis_crop,
                    raw_crop_pt=raw_crop,
                    page_rotation=int(page.rotation) % 360,
                    content_w_mm=content_w_mm,
                    content_h_mm=content_h_mm,
                    size_class=size_class,
                    target_w_mm=target_w,
                    target_h_mm=target_h,
                    scale=scale,
                    is_double_label=is_double,
                )
            )
    finally:
        doc.close()

    return FileInspection(
        path=pdf_path,
        page_count=page_count,
        labels=labels,
        blank_pages=blank_pages,
    )


# ---------------------------------------------------------------------------
# 2D MaxRects Bin Packer (with 90° rotation)
# ---------------------------------------------------------------------------

@dataclass
class _FreeRect:
    x: float
    y: float
    w: float
    h: float


class _MaxRectsBin:
    """Single A4 page bin using the MaxRects Best-Short-Side-Fit heuristic."""

    def __init__(self, width: float, height: float) -> None:
        self.width = width
        self.height = height
        self.free_rects: list[_FreeRect] = [_FreeRect(0.0, 0.0, width, height)]
        self.used_area: float = 0.0

    def find_best_position(
        self,
        w: float,
        h: float,
        rule: str = "bssf",
        prefer_portrait: bool | None = None,
    ) -> tuple[tuple[float, float, float, float, int], _FreeRect, bool] | None:
        """Find best placement for a rectangle (w, h), trying both 0° and 90° rotation."""
        best_score: tuple[float, float, float, float, int] | None = None
        best_rect: _FreeRect | None = None
        best_rot = False
        eps = 1e-4

        orientations: list[tuple[float, float, bool]] = [(w, h, False)]
        if abs(w - h) > eps:
            orientations.append((h, w, True))

        for fr in self.free_rects:
            for ow, oh, rot in orientations:
                if ow <= fr.w + eps and oh <= fr.h + eps:
                    leftover_h = abs(fr.w - ow)
                    leftover_v = abs(fr.h - oh)
                    short_fit = min(leftover_h, leftover_v)
                    long_fit = max(leftover_h, leftover_v)

                    if rule == "blsf":
                        score = (
                            round(long_fit, 3),
                            round(short_fit, 3),
                            round(fr.y, 3),
                            round(fr.x, 3),
                            1 if rot else 0,
                        )
                    elif rule == "canonical":
                        is_portrait = oh >= ow
                        orient_penalty = (
                            0
                            if (prefer_portrait is None or is_portrait == prefer_portrait)
                            else 1
                        )
                        score = (
                            float(orient_penalty),
                            round(fr.y, 3),
                            round(fr.x, 3),
                            round(short_fit, 3),
                            1 if rot else 0,
                        )
                    else:  # "bssf"
                        score = (
                            round(short_fit, 3),
                            round(long_fit, 3),
                            round(fr.y, 3),
                            round(fr.x, 3),
                            1 if rot else 0,
                        )

                    if best_score is None or score < best_score:
                        best_score = score
                        best_rect = _FreeRect(fr.x, fr.y, ow, oh)
                        best_rot = rot

        if best_score is None or best_rect is None:
            return None
        return (best_score, best_rect, best_rot)

    def place(self, placed: _FreeRect) -> None:
        """Split intersecting free rectangles and prune redundant ones."""
        new_free: list[_FreeRect] = []
        eps = 1e-4
        px0, py0 = placed.x, placed.y
        px1, py1 = placed.x + placed.w, placed.y + placed.h

        for fr in self.free_rects:
            fx0, fy0 = fr.x, fr.y
            fx1, fy1 = fr.x + fr.w, fr.y + fr.h
            if px0 >= fx1 - eps or px1 <= fx0 + eps or py0 >= fy1 - eps or py1 <= fy0 + eps:
                new_free.append(fr)
                continue

            if py0 > fy0 + eps:
                new_free.append(_FreeRect(fx0, fy0, fr.w, py0 - fy0))
            if py1 < fy1 - eps:
                new_free.append(_FreeRect(fx0, py1, fr.w, fy1 - py1))
            if px0 > fx0 + eps:
                new_free.append(_FreeRect(fx0, fy0, px0 - fx0, fr.h))
            if px1 < fx1 - eps:
                new_free.append(_FreeRect(px1, fy0, fx1 - px1, fr.h))

        # Prune rectangles completely contained inside another free rectangle
        pruned: list[_FreeRect] = []
        n = len(new_free)
        for i in range(n):
            a = new_free[i]
            contained = False
            for j in range(n):
                if i == j:
                    continue
                b = new_free[j]
                if (
                    a.x >= b.x - eps
                    and a.y >= b.y - eps
                    and a.x + a.w <= b.x + b.w + eps
                    and a.y + a.h <= b.y + b.h + eps
                ):
                    if (
                        abs(a.x - b.x) < eps
                        and abs(a.y - b.y) < eps
                        and abs(a.w - b.w) < eps
                        and abs(a.h - b.h) < eps
                        and j > i
                    ):
                        continue
                    contained = True
                    break
            if not contained:
                pruned.append(a)

        self.free_rects = pruned
        self.used_area += placed.w * placed.h


def _run_packing_order(
    ordered_items: Sequence[LabelItem],
    options: MergeOptions,
    rule: str = "bssf",
) -> tuple[int, list[PlacedLabel]]:
    """Pack an ordered list of labels across minimum A4 pages using MaxRects."""
    gap = options.gap_mm
    margin = options.margin_mm
    # Adding gap to both bin and each item enforces >= gap between labels
    # without wasting an extra gap along the right/bottom page margins.
    bin_w = options.printable_w_mm + gap
    bin_h = options.printable_h_mm + gap
    q_short, q_long = options.quarter_slot_mm

    bins: list[_MaxRectsBin] = []
    placements: list[PlacedLabel] = []

    for item in ordered_items:
        iw = item.target_w_mm
        ih = item.target_h_mm
        # Ensure at least one orientation fits inside the printable area, preserving aspect ratio
        fits_normal = (
            iw <= options.printable_w_mm + 1e-4
            and ih <= options.printable_h_mm + 1e-4
        )
        fits_rotated = (
            ih <= options.printable_w_mm + 1e-4
            and iw <= options.printable_h_mm + 1e-4
        )
        if not (fits_normal or fits_rotated):
            s_norm = min(options.printable_w_mm / iw, options.printable_h_mm / ih)
            s_rot = min(options.printable_w_mm / ih, options.printable_h_mm / iw)
            s = max(s_norm, s_rot)
            iw *= s
            ih *= s

        req_w = iw + gap
        req_h = ih + gap

        # On portrait A4: quarter-size labels pack 2x2 in portrait; half-size pack 1x2 in landscape
        if rule == "canonical":
            short_side = min(iw, ih)
            long_side = max(iw, ih)
            prefer_portrait: bool | None = (
                short_side <= q_short + 0.5 and long_side <= q_long + 0.5
            )
        else:
            prefer_portrait = None

        best_bin_idx = -1
        best_choice: tuple[tuple[float, float, float, float, int], _FreeRect, bool] | None = None

        for idx, b in enumerate(bins):
            candidate = b.find_best_position(
                req_w, req_h, rule=rule, prefer_portrait=prefer_portrait
            )
            if candidate is not None:
                if best_choice is None or candidate[0] < best_choice[0]:
                    best_choice = candidate
                    best_bin_idx = idx

        if best_choice is None:
            new_bin = _MaxRectsBin(bin_w, bin_h)
            bins.append(new_bin)
            best_bin_idx = len(bins) - 1
            best_choice = new_bin.find_best_position(
                req_w, req_h, rule=rule, prefer_portrait=prefer_portrait
            )
            if best_choice is None:
                placed_rect = _FreeRect(0.0, 0.0, min(req_w, bin_w), min(req_h, bin_h))
                rotated = False
            else:
                _, placed_rect, rotated = best_choice
        else:
            _, placed_rect, rotated = best_choice

        bins[best_bin_idx].place(placed_rect)
        drawn_w = ih if rotated else iw
        drawn_h = iw if rotated else ih
        placements.append(
            PlacedLabel(
                item=item,
                output_page=best_bin_idx,
                x_mm=margin + placed_rect.x,
                y_mm=margin + placed_rect.y,
                w_mm=drawn_w,
                h_mm=drawn_h,
                rotated=rotated,
            )
        )

    return (len(bins), placements)


def pack_labels(
    items: Sequence[LabelItem],
    options: MergeOptions | None = None,
) -> tuple[int, list[PlacedLabel]]:
    """Optimally pack LabelItems onto the minimum number of A4 pages.

    Evaluates several ordering and placement heuristics (Canonical, BLSF, BSSF)
    and selects the packing with the fewest output pages.
    """
    if not items:
        return (0, [])

    opts = options or MergeOptions()
    indexed = list(enumerate(items))

    orderings: list[list[LabelItem]] = [
        # Largest area first (classic FFD/BFD)
        [it for _, it in sorted(indexed, key=lambda p: (-(p[1].target_w_mm * p[1].target_h_mm), -max(p[1].target_w_mm, p[1].target_h_mm), p[0]))],
        # Longest side first
        [it for _, it in sorted(indexed, key=lambda p: (-max(p[1].target_w_mm, p[1].target_h_mm), -(p[1].target_w_mm * p[1].target_h_mm), p[0]))],
        # Largest perimeter first
        [it for _, it in sorted(indexed, key=lambda p: (-(p[1].target_w_mm + p[1].target_h_mm), -(p[1].target_w_mm * p[1].target_h_mm), p[0]))],
        # Original user order
        list(items),
    ]

    best_key: tuple[int, int, int, int] | None = None
    best_result: tuple[int, list[PlacedLabel]] = (0, [])

    for rule_idx, rule in enumerate(("canonical", "blsf", "bssf")):
        for order_idx, ordered in enumerate(orderings):
            num_pages, placements = _run_packing_order(ordered, opts, rule=rule)
            # Prefer clean consistent layouts: fewest pages first, then canonical/blsf, then fewest rotations
            rot_count = sum(1 for pl in placements if pl.rotated)
            key = (num_pages, rule_idx, rot_count, order_idx)
            if best_key is None or key < best_key:
                best_key = key
                best_result = (num_pages, placements)

    return best_result


def render_merged_pdf(
    placements: Sequence[PlacedLabel],
    num_pages: int,
    output_path: Path | str,
    options: MergeOptions | None = None,
) -> Path:
    """Assemble the final vector-quality merged A4 PDF from computed placements."""
    opts = options or MergeOptions()
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    a4_w_pt = A4_WIDTH_MM * PT_PER_MM
    a4_h_pt = A4_HEIGHT_MM * PT_PER_MM

    out_doc = pymupdf.open()
    src_docs: dict[Path, pymupdf.Document] = {}
    try:
        for _ in range(num_pages):
            out_doc.new_page(width=a4_w_pt, height=a4_h_pt)

        for pl in placements:
            src_path = pl.item.source_path
            if src_path not in src_docs:
                src_docs[src_path] = _open_pdf(src_path)
            src_doc = src_docs[src_path]
            src_page = src_doc[pl.item.page_index]
            # CRITICAL: PyMuPDF's show_pdf_page intersects `clip` with `src_page.rect`
            # (which is rotated for /Rotate=90/270), slicing unrotated `raw_crop_pt` into
            # a square! Resetting rotation to 0 in memory (never saved to source file)
            # makes src_page.rect match raw_crop_pt's coordinate frame cleanly.
            if src_page.rotation != 0:
                src_page.set_rotation(0)

            out_page = out_doc[pl.output_page]
            dest_rect = pymupdf.Rect(
                pl.x_mm * PT_PER_MM,
                pl.y_mm * PT_PER_MM,
                (pl.x_mm + pl.w_mm) * PT_PER_MM,
                (pl.y_mm + pl.h_mm) * PT_PER_MM,
            )

            # PDF /Rotate is clockwise, while show_pdf_page(rotate=...) is counter-clockwise.
            # Passing (-page_rotation) preserves exact visual orientation; +90 rotates 90° CCW
            # (which also turns sideways Orlen landscape labels upright on portrait A4!).
            extra_rot = 90 if pl.rotated else 0
            total_rot = (-pl.item.page_rotation + extra_rot) % 360

            out_page.show_pdf_page(
                dest_rect,
                src_doc,
                pl.item.page_index,
                clip=pl.item.raw_crop_pt,
                rotate=total_rot,
                keep_proportion=True,
            )

            if opts.draw_cut_lines:
                pad_pt = (opts.gap_mm / 2.0) * PT_PER_MM
                guide = pymupdf.Rect(
                    max(1.0, dest_rect.x0 - pad_pt),
                    max(1.0, dest_rect.y0 - pad_pt),
                    min(a4_w_pt - 1.0, dest_rect.x1 + pad_pt),
                    min(a4_h_pt - 1.0, dest_rect.y1 + pad_pt),
                )
                out_page.draw_rect(
                    guide,
                    color=(0.70, 0.70, 0.70),
                    width=0.45,
                    dashes="[4 4] 0",
                )

        # Save atomically via temp file in destination directory so overwriting an input works safely.
        fd, tmp_name = tempfile.mkstemp(suffix=".pdf", dir=str(out_path.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            out_doc.save(str(tmp_path), garbage=3, deflate=True)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
    finally:
        out_doc.close()
        for doc in src_docs.values():
            doc.close()

    os.replace(str(tmp_path), str(out_path))
    return out_path


def merge_pdfs(
    input_paths: Iterable[Path | str],
    output_path: Path | str,
    options: MergeOptions | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> MergeResult:
    """High-level API: inspect input PDFs, pack all labels optimally onto A4, and write output PDF."""
    opts = options or MergeOptions()
    paths = [Path(p) for p in input_paths]
    if not paths:
        raise ValueError("Nie wybrano żadnych plików PDF.")

    all_labels: list[LabelItem] = []
    warnings: list[str] = []
    total_input_pages = 0
    total_blank_pages = 0
    total_files = len(paths)

    for idx, p in enumerate(paths):
        if progress_callback:
            progress_callback(idx, total_files, f"Analizowanie: {p.name}")
        insp = inspect_pdf_file(p, opts)
        if insp.error:
            raise ValueError(f"Błąd odczytu pliku '{p.name}': {insp.error}")
        total_input_pages += insp.page_count
        total_blank_pages += insp.blank_pages
        if insp.blank_pages > 0:
            warnings.append(
                f"Pominięto {insp.blank_pages} pustą/puste strony w pliku {p.name}."
            )
        all_labels.extend(insp.labels)

    if not all_labels:
        raise ValueError("Wybrane pliki PDF nie zawierają żadnych widocznych etykiet.")

    if progress_callback:
        progress_callback(total_files, total_files, "Rozmieszczanie etykiet i zapis PDF...")

    num_pages, placements = pack_labels(all_labels, opts)
    saved_path = render_merged_pdf(placements, num_pages, output_path, opts)

    large_scaled = sum(
        1 for lb in all_labels if lb.size_class in ("full_a4", "double_label")
    )
    return MergeResult(
        output_path=saved_path,
        input_files=total_files,
        input_pages=total_input_pages,
        labels_placed=len(all_labels),
        blank_pages_skipped=total_blank_pages,
        output_pages=num_pages,
        large_labels_scaled=large_scaled,
        placements=placements,
        warnings=warnings,
    )
