"""Comprehensive tests for Etykietelina PDF label merging engine."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from etykietelina.engine import (
    A4_HEIGHT_MM,
    A4_WIDTH_MM,
    PT_PER_MM,
    MergeOptions,
    PlacedLabel,
    inspect_pdf_file,
    merge_pdfs,
)


def _make_orlen_quarter_pdf(
    path: Path,
    label_id: str,
    add_white_bg: bool = False,
) -> Path:
    """Create a realistic Orlen Paczka PDF: landscape A4 with label in top-left 1/4."""
    doc = pymupdf.open()
    page = doc.new_page(width=297 * PT_PER_MM, height=210 * PT_PER_MM)
    if add_white_bg:
        page.draw_rect(page.rect, fill=(1, 1, 1), color=None)

    # Label occupies ~135 x 96 mm in top-left corner (matching attached Orlen samples)
    box = pymupdf.Rect(3 * PT_PER_MM, 2 * PT_PER_MM, 138 * PT_PER_MM, 98 * PT_PER_MM)
    page.draw_rect(box, color=(0, 0, 0), width=1.2)
    page.draw_line(
        pymupdf.Point(box.x0, box.y0 + 30 * PT_PER_MM),
        pymupdf.Point(box.x1, box.y0 + 30 * PT_PER_MM),
        color=(0, 0, 0),
        width=0.8,
    )
    page.insert_text(
        pymupdf.Point(box.x0 + 12, box.y0 + 28),
        f"ORLEN PACZKA {label_id}",
        fontsize=14,
        color=(0, 0, 0),
    )
    # Simulated barcode stripes
    for i in range(18):
        x = box.x0 + 18 + i * 5
        page.draw_rect(
            pymupdf.Rect(x, box.y0 + 40 * PT_PER_MM, x + 2.5, box.y0 + 75 * PT_PER_MM),
            fill=(0, 0, 0),
        )
    doc.save(str(path))
    doc.close()
    return path


def _make_full_a4_inpost_packeta_pdf(path: Path, label_id: str = "S01-207") -> Path:
    """Create a realistic full-A4 landscape InPost+Packeta cross-border PDF."""
    doc = pymupdf.open()
    page = doc.new_page(width=297 * PT_PER_MM, height=210 * PT_PER_MM)
    # Two halves occupying nearly full A4 (~280 x 200 mm)
    left = pymupdf.Rect(10 * PT_PER_MM, 5 * PT_PER_MM, 140 * PT_PER_MM, 205 * PT_PER_MM)
    right = pymupdf.Rect(157 * PT_PER_MM, 5 * PT_PER_MM, 287 * PT_PER_MM, 205 * PT_PER_MM)
    for half, title in [(left, "NAKLEJ NA PRZESYLKE"), (right, "WLOZ DO PRZESYLKI")]:
        page.draw_rect(half, color=(0, 0, 0), width=1.4)
        page.insert_text(
            pymupdf.Point(half.x0 + 15, half.y0 + 35),
            f"InPost + Packeta {label_id}",
            fontsize=15,
            color=(0, 0, 0),
        )
        page.insert_text(
            pymupdf.Point(half.x0 + 15, half.y0 + 60),
            title,
            fontsize=10,
            color=(0, 0, 0),
        )
        # Simulated dark banner at bottom
        banner = pymupdf.Rect(
            half.x0 + 10 * PT_PER_MM,
            half.y1 - 30 * PT_PER_MM,
            half.x1 - 10 * PT_PER_MM,
            half.y1 - 10 * PT_PER_MM,
        )
        page.draw_rect(banner, fill=(0, 0, 0))
        page.insert_text(
            pymupdf.Point(banner.x0 + 12, banner.y0 + 36),
            label_id,
            fontsize=22,
            color=(1, 1, 1),
        )
    # Center dashed divider
    page.draw_line(
        pymupdf.Point(148.5 * PT_PER_MM, 5 * PT_PER_MM),
        pymupdf.Point(148.5 * PT_PER_MM, 205 * PT_PER_MM),
        color=(0, 0, 0),
        width=1.0,
        dashes="[5 5] 0",
    )
    doc.save(str(path))
    doc.close()
    return path


def _make_thermal_a6_pdf(path: Path, w_mm: float, h_mm: float, text: str) -> Path:
    """Create a native thermal A6 / 100x150 mm label PDF."""
    doc = pymupdf.open()
    page = doc.new_page(width=w_mm * PT_PER_MM, height=h_mm * PT_PER_MM)
    page.draw_rect(
        pymupdf.Rect(1, 1, w_mm * PT_PER_MM - 1, h_mm * PT_PER_MM - 1),
        color=(0, 0, 0),
        width=1.2,
    )
    page.insert_text(pymupdf.Point(15, 40), text, fontsize=14, color=(0, 0, 0))
    doc.save(str(path))
    doc.close()
    return path


def _assert_no_overlaps_and_in_bounds(
    placements: list[PlacedLabel],
    margin_mm: float = 4.0,
    gap_mm: float = 3.0,
) -> None:
    eps = 0.2
    by_page: dict[int, list[PlacedLabel]] = {}
    for pl in placements:
        assert pl.x_mm >= margin_mm - eps
        assert pl.y_mm >= margin_mm - eps
        assert pl.x_mm + pl.w_mm <= A4_WIDTH_MM - margin_mm + eps
        assert pl.y_mm + pl.h_mm <= A4_HEIGHT_MM - margin_mm + eps
        by_page.setdefault(pl.output_page, []).append(pl)

    for page_idx, items in by_page.items():
        for i in range(len(items)):
            a = items[i]
            for j in range(i + 1, len(items)):
                b = items[j]
                sep_x = (a.x_mm + a.w_mm + gap_mm - eps <= b.x_mm) or (
                    b.x_mm + b.w_mm + gap_mm - eps <= a.x_mm
                )
                sep_y = (a.y_mm + a.h_mm + gap_mm - eps <= b.y_mm) or (
                    b.y_mm + b.h_mm + gap_mm - eps <= a.y_mm
                )
                assert sep_x or sep_y, (
                    f"Overlap/insufficient gap on page {page_idx}: {a} vs {b}"
                )


def test_user_example_4_quarter_plus_1_full_a4(tmp_path: Path) -> None:
    """User prompt example: 4x quarter-page + 1x full-A4 -> 2 A4 pages."""
    files = [
        _make_orlen_quarter_pdf(tmp_path / f"orlen_{i}.pdf", f"ORL-{i}")
        for i in range(1, 5)
    ]
    files.append(_make_full_a4_inpost_packeta_pdf(tmp_path / "inpost_full.pdf", "S01-207"))

    out = tmp_path / "merged.pdf"
    res = merge_pdfs(files, out)

    assert res.output_pages == 2
    assert res.labels_placed == 5
    assert res.large_labels_scaled == 1
    _assert_no_overlaps_and_in_bounds(res.placements)

    # Verify the output PDF actually has 2 A4 pages and contains all 5 labels' vector text
    with pymupdf.open(str(out)) as doc:
        assert len(doc) == 2
        all_text = "\n".join(p.get_text() for p in doc)
        for i in range(1, 5):
            assert f"ORL-{i}" in all_text
        assert "S01-207" in all_text
        for p in doc:
            assert abs(p.rect.width / PT_PER_MM - A4_WIDTH_MM) < 0.5
            assert abs(p.rect.height / PT_PER_MM - A4_HEIGHT_MM) < 0.5


def test_six_attached_samples_5_quarter_plus_1_full_a4_fits_on_2_pages(tmp_path: Path) -> None:
    """5 Orlen 1/4 labels + 1 Full A4 (scaled to 1/2) = 1.75 pages -> fits on 2 A4 pages."""
    files = [
        _make_orlen_quarter_pdf(tmp_path / f"orlen_{i}.pdf", f"ORL-{i}")
        for i in range(1, 6)
    ]
    files.append(_make_full_a4_inpost_packeta_pdf(tmp_path / "inpost_full.pdf"))

    out = tmp_path / "merged6.pdf"
    res = merge_pdfs(files, out)

    assert res.output_pages == 2
    assert res.labels_placed == 6
    _assert_no_overlaps_and_in_bounds(res.placements)


def test_2_quarter_plus_1_full_a4_fits_on_single_page(tmp_path: Path) -> None:
    """2x quarter-page (0.5) + 1x full-A4 shrunk to half (0.5) = 1 single A4 page."""
    files = [
        _make_orlen_quarter_pdf(tmp_path / "o1.pdf", "O1"),
        _make_orlen_quarter_pdf(tmp_path / "o2.pdf", "O2"),
        _make_full_a4_inpost_packeta_pdf(tmp_path / "full.pdf", "FULL1"),
    ]
    res = merge_pdfs(files, tmp_path / "one_page.pdf")
    assert res.output_pages == 1
    assert res.labels_placed == 3
    _assert_no_overlaps_and_in_bounds(res.placements)


def test_2_full_a4_fit_on_single_page(tmp_path: Path) -> None:
    """2 full-A4 labels each scaled to half-page (A5) fit on 1 A4 page."""
    files = [
        _make_full_a4_inpost_packeta_pdf(tmp_path / "f1.pdf", "F1"),
        _make_full_a4_inpost_packeta_pdf(tmp_path / "f2.pdf", "F2"),
    ]
    res = merge_pdfs(files, tmp_path / "two_full.pdf")
    assert res.output_pages == 1
    assert res.labels_placed == 2
    assert res.large_labels_scaled == 2
    _assert_no_overlaps_and_in_bounds(res.placements)


def test_large_mode_quarter_packs_3_orlen_plus_1_full_on_1_page(tmp_path: Path) -> None:
    """When large_label_mode='quarter', 3x quarter + 1x full A4 fit on 1 A4 page."""
    files = [
        _make_orlen_quarter_pdf(tmp_path / f"o{i}.pdf", f"O{i}") for i in range(3)
    ]
    files.append(_make_full_a4_inpost_packeta_pdf(tmp_path / "full.pdf", "QFULL"))

    res = merge_pdfs(
        files,
        tmp_path / "quarter_mode.pdf",
        options=MergeOptions(large_label_mode="quarter"),
    )
    assert res.output_pages == 1
    assert res.labels_placed == 4
    _assert_no_overlaps_and_in_bounds(res.placements)


def test_4_borderless_a6_thermal_labels_fit_on_1_page(tmp_path: Path) -> None:
    """4 full-bleed 105x148 mm and 100x150 mm thermal labels fit on 1 A4 page."""
    files = [
        _make_thermal_a6_pdf(tmp_path / "a6_1.pdf", 105, 148, "INPOST-1"),
        _make_thermal_a6_pdf(tmp_path / "a6_2.pdf", 105, 148, "INPOST-2"),
        _make_thermal_a6_pdf(tmp_path / "a6_3.pdf", 100, 150, "DPD-1"),
        _make_thermal_a6_pdf(tmp_path / "a6_4.pdf", 100, 150, "DHL-1"),
    ]
    res = merge_pdfs(files, tmp_path / "thermal4.pdf")
    assert res.output_pages == 1
    assert res.labels_placed == 4
    _assert_no_overlaps_and_in_bounds(res.placements)


def test_white_full_page_background_does_not_fool_cropper(tmp_path: Path) -> None:
    """A full-page white rect behind a 1/4 label must still crop to 1/4 label."""
    pdf = _make_orlen_quarter_pdf(tmp_path / "white_bg.pdf", "WBG", add_white_bg=True)
    insp = inspect_pdf_file(pdf)
    assert len(insp.labels) == 1
    assert insp.labels[0].size_class == "quarter_a4"
    assert insp.labels[0].content_w_mm < 145
    assert insp.labels[0].content_h_mm < 105


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_source_pages_preserve_content(tmp_path: Path, rotation: int) -> None:
    """Source pages with /Rotate = 0, 90, 180, 270 keep full visible ink after merge."""
    src = tmp_path / f"rot_{rotation}.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=297 * PT_PER_MM, height=210 * PT_PER_MM)
    page.draw_rect(
        pymupdf.Rect(10 * PT_PER_MM, 10 * PT_PER_MM, 120 * PT_PER_MM, 90 * PT_PER_MM),
        fill=(0.15, 0.15, 0.15),
    )
    page.insert_text(
        pymupdf.Point(20 * PT_PER_MM, 50 * PT_PER_MM),
        f"ROT-{rotation}",
        fontsize=16,
        color=(1, 1, 1),
    )
    page.set_rotation(rotation)
    doc.save(str(src))
    doc.close()

    out = tmp_path / f"out_{rotation}.pdf"
    res = merge_pdfs([src], out)
    assert res.output_pages == 1
    assert res.labels_placed == 1

    with pymupdf.open(str(out)) as odoc:
        pix = odoc[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        dark_px = sum(1 for b in pix.samples if b < 120)
        # 110mm x 80mm at 72 dpi ~= 312 x 227 px ~= 70,800 dark pixels
        assert dark_px > 55000, f"Content clipped/lost for rotation={rotation} (dark_px={dark_px})"


def test_multipage_and_blank_pages_and_cut_lines(tmp_path: Path) -> None:
    """Multi-page PDF with a blank page skips the blank page and renders cut lines cleanly."""
    src = tmp_path / "multi.pdf"
    doc = pymupdf.open()
    # Page 0: label
    p0 = doc.new_page(width=105 * PT_PER_MM, height=148 * PT_PER_MM)
    p0.draw_rect(pymupdf.Rect(10, 10, 280, 400), color=(0, 0, 0), width=1)
    p0.insert_text((30, 60), "PAGE-ZERO", fontsize=14)
    # Page 1: blank
    doc.new_page(width=210 * PT_PER_MM, height=297 * PT_PER_MM)
    # Page 2: label
    p2 = doc.new_page(width=105 * PT_PER_MM, height=148 * PT_PER_MM)
    p2.draw_rect(pymupdf.Rect(10, 10, 280, 400), color=(0, 0, 0), width=1)
    p2.insert_text((30, 60), "PAGE-TWO", fontsize=14)
    doc.save(str(src))
    doc.close()

    out = tmp_path / "out_multi.pdf"
    res = merge_pdfs([src], out, options=MergeOptions(draw_cut_lines=True))
    assert res.input_pages == 3
    assert res.blank_pages_skipped == 1
    assert res.labels_placed == 2
    assert res.output_pages == 1
    assert len(res.warnings) == 1

    with pymupdf.open(str(out)) as odoc:
        txt = odoc[0].get_text()
        assert "PAGE-ZERO" in txt
        assert "PAGE-TWO" in txt


def test_duplicate_input_and_overwrite_in_place(tmp_path: Path) -> None:
    """Passing the same PDF twice works, and overwriting an input path succeeds atomically."""
    src = _make_orlen_quarter_pdf(tmp_path / "dup.pdf", "DUP-1")
    res = merge_pdfs([src, src], src)
    assert res.labels_placed == 2
    assert res.output_pages == 1
    with pymupdf.open(str(src)) as odoc:
        assert odoc[0].get_text().count("DUP-1") == 2


def _make_rotated_a6_double_inpost_packeta_pdf(
    path: Path,
    rotation: int = 90,
    rasterize: bool = False,
) -> Path:
    """Reproduce Vinted's TCPDF InPost+Packeta PDF: A6 portrait MediaBox with /Rotate=90/270
    containing two side-by-side duplicate shipping labels filling ~90% of the page."""
    # Draw on landscape A6 (148 x 105 mm), then transfer or draw directly in portrait+rotate
    doc = pymupdf.open()
    # Portrait A6 MediaBox (105 x 148 mm), content drawn rotated so /Rotate=90 displays landscape
    pw, ph = 105 * PT_PER_MM, 148 * PT_PER_MM
    p = doc.new_page(width=pw, height=ph)
    # Two halves stacked vertically in unrotated portrait coords -> side-by-side when rotated 90/270!
    halves = [
        (pymupdf.Rect(4 * PT_PER_MM, 4 * PT_PER_MM, 101 * PT_PER_MM, 71 * PT_PER_MM), "NAKLEJ NA PRZESYLKE"),
        (pymupdf.Rect(4 * PT_PER_MM, 77 * PT_PER_MM, 101 * PT_PER_MM, 144 * PT_PER_MM), "WLOZ DO PRZESYLKI"),
    ]
    for rect, note in halves:
        p.draw_rect(rect, color=(0, 0, 0), width=1.2)
        p.insert_text(
            pymupdf.Point(rect.x0 + 8, rect.y0 + 18),
            "InPost VIN PL/BBA 620999668299993672370666",
            fontsize=7,
            color=(0, 0, 0),
        )
        p.insert_text(
            pymupdf.Point(rect.x0 + 8, rect.y0 + 34),
            "Packeta Z 392 6791 623 Lenka Halagackova S01-207",
            fontsize=7,
            color=(0, 0, 0),
        )
        p.insert_text(
            pymupdf.Point(rect.x0 + 8, rect.y0 + 50),
            f"Vinted Go UAB Return ID 98709091 {note}",
            fontsize=6,
            color=(0, 0, 0),
        )
        # Heavy dark banner near outer edge of each half so clipping is immediately detectable
        p.draw_rect(
            pymupdf.Rect(rect.x1 - 24 * PT_PER_MM, rect.y0 + 8 * PT_PER_MM, rect.x1 - 4 * PT_PER_MM, rect.y1 - 8 * PT_PER_MM),
            fill=(0, 0, 0),
        )
    p.set_rotation(rotation)

    if rasterize:
        pix = p.get_pixmap(dpi=150, alpha=False)
        doc.close()
        rdoc = pymupdf.open()
        # Create unrotated portrait page with rasterized rotated image + /Rotate
        rp = rdoc.new_page(width=148 * PT_PER_MM, height=105 * PT_PER_MM)
        rp.insert_image(rp.rect, pixmap=pix)
        rdoc.save(str(path))
        rdoc.close()
    else:
        doc.save(str(path))
        doc.close()
    return path


@pytest.mark.parametrize("rotation", [90, 270])
def test_rotated_full_page_not_clipped_to_square(tmp_path: Path, rotation: int) -> None:
    """Regression: full-page rotated PDF (/Rotate=90/270) must NOT be clipped into a square."""
    src = tmp_path / f"full_a4_rot_{rotation}.pdf"
    doc = pymupdf.open()
    pw, ph = 210 * PT_PER_MM, 297 * PT_PER_MM
    p = doc.new_page(width=pw, height=ph)
    # Paint dark corner markers at ALL FOUR corners of the unrotated page
    p.draw_rect(pymupdf.Rect(10, 10, pw - 10, ph - 10), color=(0, 0, 0), width=3)
    p.draw_rect(pymupdf.Rect(20, 20, 90, 90), fill=(0, 0, 0))
    p.draw_rect(pymupdf.Rect(pw - 90, ph - 90, pw - 20, ph - 20), fill=(0, 0, 0))
    p.draw_rect(pymupdf.Rect(20, ph - 90, 90, ph - 20), fill=(0, 0, 0))
    p.draw_rect(pymupdf.Rect(pw - 90, 20, pw - 20, 90), fill=(0, 0, 0))
    p.set_rotation(rotation)
    doc.save(str(src))
    doc.close()

    out = tmp_path / f"full_a4_rot_{rotation}_out.pdf"
    res = merge_pdfs([src], out)
    assert res.output_pages == 1
    pl = res.placements[0]
    # Placed half-page A5 should have ~1.41 aspect ratio (NOT 1.0 square!)
    assert pl.w_mm > 190.0 and pl.h_mm > 130.0

    with pymupdf.open(str(out)) as odoc:
        dest = pymupdf.Rect(
            pl.x_mm * PT_PER_MM,
            pl.y_mm * PT_PER_MM,
            (pl.x_mm + pl.w_mm) * PT_PER_MM,
            (pl.y_mm + pl.h_mm) * PT_PER_MM,
        )
        pix = odoc[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False, clip=dest)
        w, h = pix.width, pix.height
        s = pix.samples
        xs = [x for y in range(h) for x in range(w) if s[y * w + x] < 80]
        ys = [y for y in range(h) for x in range(w) if s[y * w + x] < 80]
        # Content must span >90% of BOTH width and height of the placed half-page rectangle
        assert (max(xs) - min(xs)) / w > 0.90
        assert (max(ys) - min(ys)) / h > 0.90


@pytest.mark.parametrize("rotation", [90, 270])
def test_vinted_a6_double_label_mixed_with_orlen_scales_to_half_and_unclipped(
    tmp_path: Path, rotation: int
) -> None:
    """Regression for user screenshot: 3x Orlen (1/4) + 1x rotated A6 double InPost+Packeta
    must place InPost+Packeta at 1/2 page (A5) with BOTH halves intact -> 2 A4 pages."""
    files = [
        _make_orlen_quarter_pdf(tmp_path / f"orlen_{i}.pdf", f"ORL-{i}")
        for i in range(1, 4)
    ]
    inpost = _make_rotated_a6_double_inpost_packeta_pdf(
        tmp_path / f"inpost_rot{rotation}.pdf", rotation=rotation
    )
    files.append(inpost)

    out = tmp_path / f"mixed_rot{rotation}.pdf"
    res = merge_pdfs(files, out)

    assert res.output_pages == 2
    assert res.labels_placed == 4
    _assert_no_overlaps_and_in_bounds(res.placements)

    pl_ip = [pl for pl in res.placements if pl.item.source_path == inpost][0]
    assert pl_ip.item.is_double_label is True
    assert pl_ip.item.size_class == "double_label"
    # Placed in 1/2-page slot (~200 x 140 mm), NOT 1/4-page (~98 x 140 mm)
    assert max(pl_ip.w_mm, pl_ip.h_mm) > 190.0
    assert min(pl_ip.w_mm, pl_ip.h_mm) > 130.0

    # Verify BOTH halves' text AND full unclipped bounding box exist in output PDF
    with pymupdf.open(str(out)) as odoc:
        page = odoc[pl_ip.output_page]
        txt = page.get_text()
        assert "NAKLEJ NA PRZESYLKE" in txt
        assert "WLOZ DO PRZESYLKI" in txt
        dest = pymupdf.Rect(
            pl_ip.x_mm * PT_PER_MM,
            pl_ip.y_mm * PT_PER_MM,
            (pl_ip.x_mm + pl_ip.w_mm) * PT_PER_MM,
            (pl_ip.y_mm + pl_ip.h_mm) * PT_PER_MM,
        )
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False, clip=dest)
        w, h = pix.width, pix.height
        s = pix.samples
        xs = [x for y in range(h) for x in range(w) if s[y * w + x] < 100]
        ys = [y for y in range(h) for x in range(w) if s[y * w + x] < 100]
        assert (max(xs) - min(xs)) / w > 0.90
        assert (max(ys) - min(ys)) / h > 0.90


def test_rasterized_double_label_a6_detected_as_half_page(tmp_path: Path) -> None:
    """Image-only (no text) double-panel A6 label is still detected and placed at 1/2 page."""
    inpost = _make_rotated_a6_double_inpost_packeta_pdf(
        tmp_path / "inpost_raster.pdf", rotation=90, rasterize=True
    )
    insp = inspect_pdf_file(inpost)
    assert len(insp.labels) == 1
    assert insp.labels[0].is_double_label is True
    assert max(insp.labels[0].target_w_mm, insp.labels[0].target_h_mm) > 190.0


def test_single_thermal_a6_not_misclassified_as_double(tmp_path: Path) -> None:
    """A normal single-label A6 thermal PDF must stay 1/4 page (NOT expanded to 1/2)."""
    single = _make_thermal_a6_pdf(tmp_path / "single_a6.pdf", 105, 148, "INPOST-SINGLE-123456")
    insp = inspect_pdf_file(single)
    assert len(insp.labels) == 1
    assert insp.labels[0].is_double_label is False
    assert insp.labels[0].size_class == "quarter_a4"

