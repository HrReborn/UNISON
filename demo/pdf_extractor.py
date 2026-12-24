from __future__ import annotations

import math
import os
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf
from shapely.affinity import scale as shp_scale, translate as shp_translate
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import polygonize, unary_union

PT_TO_MM = 25.4 / 72.0
STEEL_DENSITY_G_CM3 = 7.85


def _sample_cubic_bezier(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
    steps: int = 16,
) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            mt**3 * p0[0]
            + 3 * mt**2 * t * p1[0]
            + 3 * mt * t**2 * p2[0]
            + t**3 * p3[0]
        )
        y = (
            mt**3 * p0[1]
            + 3 * mt**2 * t * p1[1]
            + 3 * mt * t**2 * p2[1]
            + t**3 * p3[1]
        )
        pts.append((round(x, 3), round(y, 3)))
    return pts


def _parse_metadata_from_text_and_filename(text: str, filename: str) -> Dict[str, Any]:
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem_clean = re.sub(r"\(\d+\)$", "", stem).strip()
    combined = f"{stem_clean}\n{text}"

    # Material detection
    mat_patterns = [
        r"(Q\d{3}[A-Z0-9\-]*)",
        r"(304|316L?|201)",
        r"(45#|40Cr|20#|16MnR?)",
        r"(65Mn|NM\d{3}|HG\d+)",
    ]
    material = "Q235B"
    for pat in mat_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            material = m.group(1).upper().replace("-B", "B")
            break

    # Thickness detection (e.g. "12mm", "厚25", "厚55", "δ=15", "t=10")
    thickness = 10.0
    thk_patterns = [
        r"厚\s*(\d+(?:\.\d+)?)",
        r"(\d+(?:\.\d+)?)\s*mm",
        r"[δtT]\s*=?\s*(\d+(?:\.\d+)?)",
    ]
    for pat in thk_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if 0.5 <= val <= 300:
                thickness = val
                break

    # Quantity detection (e.g. "750件", "数量:16件", "-2件")
    quantity = 1
    qty_patterns = [
        r"数量\s*[:：]?\s*(\d+)\s*件?",
        r"[-_](\d+)\s*件",
        r"(\d+)\s*件",
    ]
    for pat in qty_patterns:
        m = re.search(pat, combined)
        if m:
            q = int(m.group(1))
            if 1 <= q <= 100000:
                quantity = q
                break

    # Clean part name
    part_name = re.sub(r"[-_]?\d+件.*$", "", stem_clean)
    part_name = re.sub(r"（.*?）|\(.*?\)", "", part_name).strip() or stem_clean

    # Extract explicit dimension numbers from PDF text
    dim_numbers: List[float] = []
    for tok in re.findall(r"(?<![A-Za-z0-9])(\d{2,4}(?:\.\d+)?)(?![A-Za-z0-9])", text):
        v = float(tok)
        if 10.0 <= v <= 6000.0 and not (2020 <= v <= 2035):
            dim_numbers.append(v)

    return {
        "base_name": part_name,
        "material": material,
        "thickness": thickness,
        "quantity": quantity,
        "dim_numbers": sorted(set(dim_numbers)),
    }


def _detect_circle(poly: Polygon) -> Optional[Tuple[float, float, float]]:
    """If polygon is circular, return (cx, cy, diameter)."""
    area = poly.area
    perim = poly.length
    if area <= 1e-3 or perim <= 1e-3:
        return None
    circularity = 4.0 * math.pi * area / (perim * perim)
    minx, miny, maxx, maxy = poly.bounds
    w = maxx - minx
    h = maxy - miny
    if w <= 1e-3 or h <= 1e-3:
        return None
    aspect = min(w, h) / max(w, h)
    if circularity >= 0.88 and aspect >= 0.90:
        cx = 0.5 * (minx + maxx)
        cy = 0.5 * (miny + maxy)
        diam = 0.5 * (w + h)
        # Check radial consistency
        coords = list(poly.exterior.coords)[:-1]
        if len(coords) >= 8:
            radii = [math.hypot(x - cx, y - cy) for x, y in coords]
            mean_r = sum(radii) / len(radii)
            if mean_r > 0 and max(abs(r - mean_r) for r in radii) / mean_r < 0.08:
                return (cx, cy, 2.0 * mean_r)
    return None


def compute_part_metrics(
    outer_pts: List[List[float]],
    holes: List[Dict[str, Any]],
    thickness_mm: float,
) -> Dict[str, float]:
    outer_poly = Polygon(outer_pts)
    if not outer_poly.is_valid:
        outer_poly = outer_poly.buffer(0)
    if isinstance(outer_poly, MultiPolygon):
        outer_poly = max(outer_poly.geoms, key=lambda g: g.area)

    minx, miny, maxx, maxy = outer_poly.bounds
    width_mm = max(0.0, maxx - minx)
    height_mm = max(0.0, maxy - miny)

    hole_area = 0.0
    hole_perim = 0.0
    for h in holes:
        if h.get("type") == "circle" and h.get("diameter"):
            r = float(h["diameter"]) * 0.5
            hole_area += math.pi * r * r
            hole_perim += 2.0 * math.pi * r
        elif len(h.get("points", [])) >= 3:
            hp = Polygon(h["points"])
            hole_area += abs(hp.area)
            hole_perim += hp.length

    net_area_mm2 = max(1.0, abs(outer_poly.area) - hole_area)
    cut_length_mm = outer_poly.length + hole_perim
    # weight (kg) = area (mm^2) * thickness (mm) * 7.85e-6
    weight_kg = net_area_mm2 * max(0.1, thickness_mm) * STEEL_DENSITY_G_CM3 * 1e-6

    return {
        "width_mm": round(width_mm, 2),
        "height_mm": round(height_mm, 2),
        "net_area_mm2": round(net_area_mm2, 1),
        "cut_length_mm": round(cut_length_mm, 1),
        "weight_kg": round(weight_kg, 3),
    }


def _simplify_ring_coords(coords: List[Tuple[float, float]], tol: float = 0.15) -> List[List[float]]:
    poly = Polygon(coords)
    if tol > 0:
        s = poly.simplify(tol, preserve_topology=True)
        if not s.is_empty and isinstance(s, Polygon) and len(s.exterior.coords) >= 4:
            poly = s
    pts = [[round(float(x), 2), round(float(y), 2)] for x, y in list(poly.exterior.coords)[:-1]]
    return pts


def _make_circle_points(cx: float, cy: float, diameter: float, n: int = 48) -> List[List[float]]:
    r = diameter * 0.5
    return [
        [
            round(cx + r * math.cos(2.0 * math.pi * i / n), 2),
            round(cy + r * math.sin(2.0 * math.pi * i / n), 2),
        ]
        for i in range(n)
    ]


def _find_collinear_dash_dot_segments(
    raw_lines: List[Tuple[Tuple[float, float], Tuple[float, float]]]
) -> set:
    """
    Detect AutoCAD plotted CENTER / DASHED chains:
    short dash segments (1.5..9 pt) collinear with longer segments separated by small gaps (1..8 pt).
    Returns indices of segments belonging to centerline chains.
    """
    short_indices = []
    seg_info = []
    for idx, (p1, p2) in enumerate(raw_lines):
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        length = math.hypot(dx, dy)
        ang = math.atan2(dy, dx) % math.pi
        seg_info.append((p1, p2, length, ang, dx, dy))
        if 1.2 <= length <= 9.5:
            short_indices.append(idx)

    if not short_indices:
        return set()

    centerline_ids = set()
    for s_idx in short_indices:
        sp1, sp2, slen, sang, sdx, sdy = seg_info[s_idx]
        ux, uy = sdx / slen, sdy / slen
        mx, my = 0.5 * (sp1[0] + sp2[0]), 0.5 * (sp1[1] + sp2[1])
        # Find all segments collinear with this short dash
        collinear = []
        long_neighbors = 0
        for j, (qp1, qp2, qlen, qang, _, _) in enumerate(seg_info):
            if qlen < 1.0:
                continue
            ang_diff = min(abs(sang - qang), math.pi - abs(sang - qang))
            if ang_diff > 0.035:
                continue
            # Perpendicular distance from line
            perp = abs((qp1[0] - mx) * (-uy) + (qp1[1] - my) * ux)
            if perp > 0.8:
                continue
            t1 = (qp1[0] - mx) * ux + (qp1[1] - my) * uy
            t2 = (qp2[0] - mx) * ux + (qp2[1] - my) * uy
            tmin, tmax = min(t1, t2), max(t1, t2)
            collinear.append((tmin, tmax, j, qlen))
            if qlen >= 12.0 and abs(tmin) < 85.0 or abs(tmax) < 85.0:
                if min(abs(tmin), abs(tmax)) < 45.0:
                    long_neighbors += 1

        if long_neighbors >= 2 and len(collinear) >= 3:
            collinear.sort(key=lambda x: x[0])
            # Walk contiguous chain around s_idx with small gaps (< 10 pt)
            pos = next(k for k, item in enumerate(collinear) if item[2] == s_idx)
            chain = {s_idx}
            cur_min, cur_max = collinear[pos][0], collinear[pos][1]
            for k in range(pos + 1, len(collinear)):
                tmin, tmax, j, _ = collinear[k]
                if 0.3 <= (tmin - cur_max) <= 10.5:
                    chain.add(j)
                    cur_max = tmax
                elif tmin - cur_max > 10.5:
                    break
            for k in range(pos - 1, -1, -1):
                tmin, tmax, j, _ = collinear[k]
                if 0.3 <= (cur_min - tmax) <= 10.5:
                    chain.add(j)
                    cur_min = tmin
                elif cur_min - tmax > 10.5:
                    break
            if len(chain) >= 3:
                centerline_ids.update(chain)

    return centerline_ids


def _estimate_scale_mm_per_pt(
    candidate_polys_pt: List[Polygon],
    dim_numbers: List[float],
    page_w_pt: float,
    page_h_pt: float,
    filename: str,
) -> Tuple[float, str]:
    """
    Estimate scale factor converting PDF points -> real part millimeters.
    1 pt = 25.4/72 mm on paper; if drawing is 1:S, real_mm = pt * (25.4/72) * S.
    Also accounts for AutoCAD 'Fit to paper' ~3.1% shrink when detected.
    """
    base = PT_TO_MM
    if not candidate_polys_pt:
        return base, "1:1"

    # Collect characteristic widths/heights (in 1:1 paper mm) of the primary outer polygon
    paper_dims_mm: List[float] = []
    for p in candidate_polys_pt[:1]:
        minx, miny, maxx, maxy = p.bounds
        w_mm = (maxx - minx) * base
        h_mm = (maxy - miny) * base
        if w_mm > 3.0:
            paper_dims_mm.append(w_mm)
        if h_mm > 3.0:
            paper_dims_mm.append(h_mm)

    # 1. Try matching against explicit dimension numbers extracted from PDF text
    if dim_numbers and paper_dims_mm:
        ratio_votes: List[float] = []
        for d_val in dim_numbers:
            for pm in paper_dims_mm:
                ratio = d_val / pm
                if 0.2 <= ratio <= 25.0:
                    ratio_votes.append(ratio)
        # Also test against all top-3 polygons if multiple parts on page
        for p in candidate_polys_pt[1:3]:
            b = p.bounds
            for pm in ((b[2] - b[0]) * base, (b[3] - b[1]) * base):
                if pm > 3.0:
                    for d_val in dim_numbers:
                        ratio = d_val / pm
                        if 0.2 <= ratio <= 25.0:
                            ratio_votes.append(ratio)
        best_cluster: List[float] = []
        for r in ratio_votes:
            cluster = [x for x in ratio_votes if abs(x - r) / r < 0.012]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster
        if len(best_cluster) >= 2:
            avg_ratio = sum(best_cluster) / len(best_cluster)
            return base * avg_ratio, f"自动匹配尺寸 (×{avg_ratio:.3f})"

    # 2. Check common standard engineering drawing scales (both exact and AutoCAD A4/A3 fit-to-printable ~1.0316x)
    standard_scales = [1.0, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 10.0, 0.5]
    best_s = 1.0
    best_label = "1:1"
    best_score = -1e9
    for s in standard_scales:
        for fit_mult, tag in [(1.0, ""), (1.0316, " 适配打印幅面")]:
            eff_s = s * fit_mult
            scaled = [d * eff_s for d in paper_dims_mm]
            if not scaled:
                continue
            max_d = max(scaled)
            if max_d < 25.0 or max_d > 3000.0:
                continue
            int_err = sum(abs(v - round(v)) for v in scaled) / len(scaled)
            penalty = 0.0 if fit_mult == 1.0 else 0.035
            # Prefer common scales 1:1, 1:2, 1:2.5, 1:3 over 1:10
            if s in (1.0, 2.0, 2.5, 3.0):
                prior = 0.06 - s * 0.005
            else:
                prior = -0.04 - s * 0.005
            score = -int_err - penalty + prior
            if score > best_score:
                best_score = score
                best_s = eff_s
                best_label = f"1:{s:g}{tag}"

    return base * best_s, best_label


def extract_parts_from_pdf(
    pdf_path: str,
    filename: Optional[str] = None,
    rotation: int = 0,
    crop_bbox_norm: Optional[List[float]] = None,
    page_index: int = 0,
) -> Dict[str, Any]:
    """
    Extract 2D CAD single parts (outer contour + inner holes) and metadata from a vector PDF page.
    If crop_bbox_norm = [nx0, ny0, nx1, ny1] in [0..1] of the rotated page is provided,
    only extracts geometry inside that user-selected box!
    """
    fname = filename or os.path.basename(pdf_path)
    doc = pymupdf.open(pdf_path)
    page_count = len(doc)
    p_idx = max(0, min(page_index, page_count - 1))
    page = doc[p_idx]
    if rotation:
        page.set_rotation((page.rotation + rotation) % 360)

    rect = page.rect
    pw, ph = float(rect.width), float(rect.height)
    raw_text = page.get_text("text") or ""
    meta = _parse_metadata_from_text_and_filename(raw_text, fname)

    crop_rect_pt: Optional[Tuple[float, float, float, float]] = None
    if crop_bbox_norm and len(crop_bbox_norm) == 4:
        nx0, ny0, nx1, ny1 = crop_bbox_norm
        cx0, cx1 = sorted([max(0.0, min(1.0, nx0)) * pw, max(0.0, min(1.0, nx1)) * pw])
        cy0, cy1 = sorted([max(0.0, min(1.0, ny0)) * ph, max(0.0, min(1.0, ny1)) * ph])
        if (cx1 - cx0) > 5.0 and (cy1 - cy0) > 5.0:
            crop_rect_pt = (cx0, cy0, cx1, cy1)

    drawings = page.get_drawings()

    # 1. Identify filled triangle arrowheads (3-5 items, small size 1.5..18 pt)
    arrow_boxes: List[Polygon] = []
    stroke_drawings = []
    for d in drawings:
        r = d["rect"]
        dtype = d.get("type")
        max_dim = max(r.width, r.height)
        if dtype in ("f", "fs") and 1.2 <= max_dim <= 18.0 and 2 <= len(d["items"]) <= 5:
            arrow_boxes.append(box(r.x0 - 1.8, r.y0 - 1.8, r.x1 + 1.8, r.y1 + 1.8))
        if dtype in ("s", "fs"):
            stroke_drawings.append(d)

    arrow_union = unary_union(arrow_boxes) if arrow_boxes else None

    # 2. Check stroke width distribution to detect CAD layered PDFs
    #    Case A (AutoCAD default): part lines ~0.48-0.96, outer sheet border ~2.04
    #    Case B (SolidWorks/NX): visible part contour is thickest non-border stroke (~1.98), dims/frames thinner (~0.22-0.99)
    non_border_widths = []
    for d in stroke_drawings:
        r = d["rect"]
        w = round(float(d.get("width") or 0.0), 3)
        if w > 0 and not (r.width > pw * 0.72 and r.height > ph * 0.72):
            if max(r.width, r.height) > 20.0:
                non_border_widths.append((w, len(d["items"]), d))

    distinct_widths = sorted(set(w for w, _, _ in non_border_widths))
    preferred_thick_contour_width: Optional[float] = None
    if len(distinct_widths) >= 3:
        max_w = distinct_widths[-1]
        second_w = distinct_widths[-2]
        # Check if max_w is exclusively part contours (not spanning >80% of page as frame)
        max_w_paths = [d for w, _, d in non_border_widths if w == max_w]
        total_items_max_w = sum(len(d["items"]) for d in max_w_paths)
        spans_full_page = any(
            d["rect"].width > pw * 0.75 or d["rect"].height > ph * 0.75 for d in max_w_paths
        )
        if not spans_full_page and max_w >= second_w * 1.5 and total_items_max_w >= 4:
            preferred_thick_contour_width = max_w

    # Identify border-frame heavy width (like 2.04 in AutoCAD A4 border frames)
    border_frame_width: Optional[float] = None
    if not crop_rect_pt and len(distinct_widths) >= 2:
        top_w = distinct_widths[-1]
        border_like = [
            d
            for d in stroke_drawings
            if round(float(d.get("width") or 0.0), 3) == top_w
            and (d["rect"].width > pw * 0.65 or d["rect"].height > ph * 0.65)
        ]
        if len(border_like) >= 3 and preferred_thick_contour_width != top_w:
            border_frame_width = top_w

    # 3. Extract self-closed curves (circles, quads, closed polylines) & raw line segments
    self_closed_polys: List[Polygon] = []
    raw_segments: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
    curve_linestrings: List[LineString] = []

    crop_box_geom = box(*crop_rect_pt) if crop_rect_pt else None
    # Collect heavy frame / title-block lines so we can reject title-block table cells
    heavy_frame_lines: List[LineString] = []
    if border_frame_width is not None and not crop_rect_pt:
        for d in stroke_drawings:
            w = round(float(d.get("width") or 0.0), 3)
            if abs(w - border_frame_width) <= 0.05:
                for it in d["items"]:
                    if it[0] == "l":
                        heavy_frame_lines.append(
                            LineString([(it[1].x, it[1].y), (it[2].x, it[2].y)])
                        )
    heavy_frame_union = unary_union(heavy_frame_lines).buffer(1.2) if heavy_frame_lines else None

    for d in stroke_drawings:
        r = d["rect"]
        w = round(float(d.get("width") or 0.0), 3)

        # Apply crop filter if user box-selected a region
        if crop_box_geom is not None:
            d_box = box(r.x0, r.y0, r.x1, r.y1)
            if not crop_box_geom.intersects(d_box):
                continue
        else:
            # Skip full-page frames
            if r.width > pw * 0.78 and r.height > ph * 0.78:
                continue
            # Skip small glyph strokes (< 6.5 pt)
            if max(r.width, r.height) < 6.5:
                continue
            if preferred_thick_contour_width is not None:
                if abs(w - preferred_thick_contour_width) > 0.05:
                    continue
            elif border_frame_width is not None and abs(w - border_frame_width) < 0.05:
                continue

        # Skip PDF dashed lines if explicitly marked dashed
        dashes = str(d.get("dashes") or "").strip()
        if dashes and dashes != "[] 0":
            continue

        items = d["items"]
        if not items:
            continue

        # Check single-item quad / rect
        if len(items) == 1 and items[0][0] in ("re", "qu"):
            op = items[0][0]
            if op == "re":
                rr = items[0][1]
                pts = [(rr.x0, rr.y0), (rr.x1, rr.y0), (rr.x1, rr.y1), (rr.x0, rr.y1)]
            else:
                q = items[0][1]
                pts = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
            poly = Polygon(pts)
            if poly.is_valid and poly.area > 25.0:
                if crop_box_geom is None or crop_box_geom.contains(poly.centroid):
                    self_closed_polys.append(poly)
                    for k in range(len(pts)):
                        raw_segments.append((pts[k], pts[(k + 1) % len(pts)]))
            continue

        # Assemble contiguous subpaths within this drawing
        subpaths: List[List[Tuple[float, float]]] = []
        cur_pts: List[Tuple[float, float]] = []

        for it in items:
            op = it[0]
            if op == "l":
                p1 = (round(it[1].x, 3), round(it[1].y, 3))
                p2 = (round(it[2].x, 3), round(it[2].y, 3))
                if crop_box_geom is not None:
                    seg_g = LineString([p1, p2])
                    if not crop_box_geom.Buffer(2.0).contains(seg_g) if hasattr(crop_box_geom, "Buffer") else not crop_box_geom.buffer(2.0).contains(seg_g):
                        continue
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.15:
                    continue
                if not cur_pts:
                    cur_pts = [p1, p2]
                elif math.hypot(cur_pts[-1][0] - p1[0], cur_pts[-1][1] - p1[1]) <= 0.6:
                    cur_pts.append(p2)
                else:
                    subpaths.append(cur_pts)
                    cur_pts = [p1, p2]
            elif op == "c":
                bpts = _sample_cubic_bezier(
                    (it[1].x, it[1].y),
                    (it[2].x, it[2].y),
                    (it[3].x, it[3].y),
                    (it[4].x, it[4].y),
                    steps=12,
                )
                if crop_box_geom is not None and not crop_box_geom.buffer(2.0).contains(LineString(bpts)):
                    continue
                if not cur_pts:
                    cur_pts = list(bpts)
                elif math.hypot(cur_pts[-1][0] - bpts[0][0], cur_pts[-1][1] - bpts[0][1]) <= 0.6:
                    cur_pts.extend(bpts[1:])
                else:
                    subpaths.append(cur_pts)
                    cur_pts = list(bpts)
            elif op == "re":
                rr = it[1]
                pts = [(rr.x0, rr.y0), (rr.x1, rr.y0), (rr.x1, rr.y1), (rr.x0, rr.y1), (rr.x0, rr.y0)]
                subpaths.append(pts)
            elif op == "qu":
                q = it[1]
                pts = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y), (q.ul.x, q.ul.y)]
                subpaths.append(pts)

        if cur_pts:
            subpaths.append(cur_pts)

        for sp in subpaths:
            if len(sp) < 2:
                continue
            closed = math.hypot(sp[0][0] - sp[-1][0], sp[0][1] - sp[-1][1]) <= 1.2
            if closed and len(sp) >= 4:
                poly = Polygon(sp)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if isinstance(poly, Polygon) and poly.area > 18.0:
                    minx, miny, maxx, maxy = poly.bounds
                    if crop_rect_pt or not (maxx - minx > pw * 0.75 and maxy - miny > ph * 0.75):
                        self_closed_polys.append(poly)
                curve_linestrings.append(LineString(sp + [sp[0]]))
            elif len(sp) >= 5:
                # Multi-point smooth arc/curve (like crescent arcs R351 / R399) -> keep intact!
                curve_linestrings.append(LineString(sp))
            else:
                # Individual straight segments -> subject to dimension-arrow & centerline filtering
                for k in range(len(sp) - 1):
                    raw_segments.append((sp[k], sp[k + 1]))

    # 4. Filter out dimension lines (segments touching arrowheads) & dash-dot centerlines
    centerline_ids = (
        _find_collinear_dash_dot_segments(raw_segments)
        if preferred_thick_contour_width is None
        else set()
    )

    clean_lines: List[LineString] = list(curve_linestrings)
    for idx, (p1, p2) in enumerate(raw_segments):
        if idx in centerline_ids:
            continue
        seg = LineString([p1, p2])
        if preferred_thick_contour_width is None and arrow_union is not None:
            # Dimension line endpoints touch arrowheads!
            # Only reject if an endpoint of this straight segment lies inside an arrowhead box
            if arrow_union.contains(Point(p1)) or arrow_union.contains(Point(p2)):
                continue
        clean_lines.append(seg)

    # 5. Polygonize clean lines + combine with self-closed loops
    all_candidate_polys: List[Polygon] = list(self_closed_polys)
    if clean_lines:
        # Snap slightly disconnected endpoints (0.35 pt tolerance) via unary_union
        merged = unary_union(clean_lines)
        for p in polygonize(merged):
            if p.is_valid and p.area > 20.0:
                all_candidate_polys.append(p)

    # Filter out title-block cells & page-border frames
    filtered_polys: List[Polygon] = []
    margin_guard = 16.0
    for p in all_candidate_polys:
        minx, miny, maxx, maxy = p.bounds
        bw, bh = maxx - minx, maxy - miny
        if not crop_rect_pt:
            # Reject page frames
            if bw > pw * 0.72 and bh > ph * 0.72:
                continue
            # Reject polygons touching outer page border margin (title block cells!)
            touches_outer = (
                minx < margin_guard
                or miny < margin_guard
                or maxx > pw - margin_guard
                or maxy > ph - margin_guard
            )
            if touches_outer:
                continue
            # Reject title-block cells touching heavy border/divider lines (width 2.04 etc.)
            if heavy_frame_union is not None and p.boundary.intersects(heavy_frame_union):
                continue
            # Also reject title block cells anchored directly against an inner frame border (within 32pt of page edge)
            if border_frame_width is None:
                near_edge_count = sum(
                    [
                        minx < 32.0,
                        miny < 32.0,
                        maxx > pw - 32.0,
                        maxy > ph - 32.0,
                    ]
                )
                if near_edge_count >= 1 and (bw > pw * 0.35 or bh < 45.0):
                    continue
        # Filter tiny noise / text loops (allow small bolt holes down to ~2.2 pt)
        if min(bw, bh) < 2.2 or p.area < 4.0:
            continue
        # Normalize polygon to its filled outer shell so holes are handled cleanly via containment!
        shell = Polygon(p.exterior)
        if not shell.is_valid:
            shell = shell.buffer(0)
        if isinstance(shell, Polygon) and shell.area > 4.0:
            filtered_polys.append(shell)
            # Also preserve any interior rings as candidate holes!
            for intr in p.interiors:
                ip = Polygon(intr)
                if ip.is_valid and ip.area > 4.0:
                    filtered_polys.append(ip)

    # Deduplicate polygons that represent almost identical filled shells (IoU > 0.90)
    filtered_polys.sort(key=lambda g: g.area, reverse=True)
    unique_polys: List[Polygon] = []
    for p in filtered_polys:
        is_dup = False
        for q in unique_polys:
            if abs(p.area - q.area) / max(p.area, q.area) < 0.08:
                inter = p.intersection(q).area
                union_a = p.area + q.area - inter
                if union_a > 0 and inter / union_a > 0.88:
                    is_dup = True
                    break
        if not is_dup:
            unique_polys.append(p)

    # Separate top-level outer shells vs inner holes using FILLED shell containment!
    outer_polys: List[Polygon] = []
    child_polys_map: Dict[int, List[Polygon]] = {}

    for p in unique_polys:
        parent_idx: Optional[int] = None
        best_parent_area = float("inf")
        for idx, op in enumerate(outer_polys):
            if op.area > p.area * 1.04 and op.buffer(1.2).contains(p.representative_point()):
                overlap_ratio = op.buffer(1.2).intersection(p).area / p.area
                if overlap_ratio > 0.88 and op.area < best_parent_area:
                    best_parent_area = op.area
                    parent_idx = idx
        if parent_idx is not None:
            child_polys_map.setdefault(parent_idx, []).append(p)
        else:
            outer_polys.append(p)

    # Merge adjacent touching outer polygons ONLY if neither is inside the other and they share a seam > 8 pt
    if len(outer_polys) >= 2:
        merged_groups: List[Tuple[int, Polygon]] = []
        used = [False] * len(outer_polys)
        for i in range(len(outer_polys)):
            if used[i]:
                continue
            cur = outer_polys[i]
            used[i] = True
            changed = True
            while changed:
                changed = False
                for j in range(len(outer_polys)):
                    if used[j]:
                        continue
                    other = outer_polys[j]
                    # Never merge if one lies inside the other!
                    if cur.buffer(1.0).contains(other.representative_point()) or other.buffer(1.0).contains(cur.representative_point()):
                        continue
                    shared = cur.boundary.buffer(0.6).intersection(other.boundary.buffer(0.6))
                    if shared.area > 8.0:
                        u = unary_union([cur.buffer(0.25), other.buffer(0.25)]).buffer(-0.25)
                        if isinstance(u, Polygon):
                            cur = Polygon(u.exterior)
                            used[j] = True
                            child_polys_map.setdefault(i, []).extend(child_polys_map.get(j, []))
                            changed = True
            merged_groups.append((i, cur))
        new_outers: List[Polygon] = []
        new_children: Dict[int, List[Polygon]] = {}
        for new_idx, (old_idx, poly) in enumerate(merged_groups):
            new_outers.append(poly)
            kids = []
            for ch in child_polys_map.get(old_idx, []):
                if ch.area < poly.area * 0.92 and poly.buffer(1.2).contains(ch.representative_point()):
                    kids.append(ch)
            new_children[new_idx] = kids
        outer_polys = new_outers
        child_polys_map = new_children

    # Filter out tiny orphan artifacts when large real parts exist
    if outer_polys:
        max_area = max(p.area for p in outer_polys)
        keep_indices = [
            i
            for i, p in enumerate(outer_polys)
            if p.area >= max_area * 0.04 and p.area >= 120.0
        ]
        outer_polys = [outer_polys[i] for i in keep_indices]
        child_polys_map = {
            new_i: child_polys_map.get(old_i, []) for new_i, old_i in enumerate(keep_indices)
        }

    # Estimate mm/pt scale
    mm_per_pt, scale_label = _estimate_scale_mm_per_pt(
        outer_polys, meta["dim_numbers"], pw, ph, fname
    )

    parts: List[Dict[str, Any]] = []
    for idx, op in enumerate(outer_polys):
        minx, miny, maxx, maxy = op.bounds
        # PDF coordinates are Y-down (0 at top); convert to CAD Y-up local mm coordinates (min_x=0, min_y=0)!
        def to_cad_mm(x_pt: float, y_pt: float) -> Tuple[float, float]:
            x_mm = (x_pt - minx) * mm_per_pt
            y_mm = (maxy - y_pt) * mm_per_pt
            return (x_mm, y_mm)

        outer_cad_coords = [to_cad_mm(x, y) for x, y in list(op.exterior.coords)]
        outer_pts = _simplify_ring_coords(outer_cad_coords, tol=0.12)
        if len(outer_pts) < 3:
            continue

        # Process holes inside this outer polygon
        raw_kids = child_polys_map.get(idx, [])
        # Keep maximal holes (don't keep sub-islands inside a hole unless needed; deduplicate)
        raw_kids.sort(key=lambda g: g.area, reverse=True)
        accepted_hole_geoms: List[Polygon] = []
        holes_out: List[Dict[str, Any]] = []

        # Also include any interior rings already present on op
        for interior in op.interiors:
            ip = Polygon(interior)
            if ip.area > 8.0:
                raw_kids.append(ip)

        for hk in raw_kids:
            if hk.area < 6.0 or hk.area > op.area * 0.92:
                continue
            # Skip if already covered by a larger hole
            if any(ah.buffer(0.8).contains(hk.representative_point()) for ah in accepted_hole_geoms):
                continue
            accepted_hole_geoms.append(hk)

            hk_cad_coords = [to_cad_mm(x, y) for x, y in list(hk.exterior.coords)]
            hk_cad_poly = Polygon(hk_cad_coords)
            circ = _detect_circle(hk_cad_poly)
            hid = f"hole-{uuid.uuid4().hex[:6]}"
            if circ is not None:
                cx, cy, diam = circ
                diam_r = round(diam, 2)
                cx_r, cy_r = round(cx, 2), round(cy, 2)
                holes_out.append(
                    {
                        "id": hid,
                        "type": "circle",
                        "cx": cx_r,
                        "cy": cy_r,
                        "diameter": diam_r,
                        "points": _make_circle_points(cx_r, cy_r, diam_r, n=48),
                    }
                )
            else:
                h_pts = _simplify_ring_coords(hk_cad_coords, tol=0.12)
                if len(h_pts) >= 3:
                    holes_out.append(
                        {
                            "id": hid,
                            "type": "polygon",
                            "points": h_pts,
                        }
                    )

        metrics = compute_part_metrics(outer_pts, holes_out, meta["thickness"])
        pname = (
            meta["base_name"]
            if len(outer_polys) == 1
            else f"{meta['base_name']}-零件{idx + 1}"
        )

        parts.append(
            {
                "id": f"part-{uuid.uuid4().hex[:8]}",
                "name": pname,
                "material": meta["material"],
                "thickness": meta["thickness"],
                "quantity": meta["quantity"],
                "status": "pending",
                "include_in_nesting": True,
                "pdf_bbox": [
                    round(minx / pw, 4),
                    round(miny / ph, 4),
                    round(maxx / pw, 4),
                    round(maxy / ph, 4),
                ],
                "outer": outer_pts,
                "holes": holes_out,
                "scale_label": scale_label,
                **metrics,
            }
        )

    doc.close()
    return {
        "filename": fname,
        "page_count": page_count,
        "page_index": p_idx,
        "page_width_pt": round(pw, 2),
        "page_height_pt": round(ph, 2),
        "detected_scale_label": scale_label,
        "parts": parts,
    }


def render_pdf_page_png(pdf_path: str, rotation: int = 0, dpi: int = 160, page_index: int = 0) -> bytes:
    doc = pymupdf.open(pdf_path)
    p_idx = max(0, min(page_index, len(doc) - 1))
    page = doc[p_idx]
    if rotation:
        page.set_rotation((page.rotation + rotation) % 360)
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    png_bytes = pix.tobytes("png")
    doc.close()
    return png_bytes
