from __future__ import annotations

import math
import os
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import pymupdf
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import polygonize, unary_union

from drawing_ocr import drawing_labels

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
    defaults = []

    # Material detection
    mat_patterns = [
        r"(?<![A-Z0-9])(Q\d{3}(?:-?[A-Z]{1,3})?)(?![A-Z0-9])",
        r"(?<![A-Z0-9])(?:SUS)?(304|316L?|201)(?![A-Z0-9])",
        r"(45#|40Cr|20#|16MnR?)",
        r"(65Mn|NM\d{3}|HG\d+)",
    ]
    material = "Q235B"
    for pat in mat_patterns:
        m = re.search(pat, combined, re.IGNORECASE | re.ASCII)
        if m:
            material = m.group(1).upper().replace("-B", "B")
            break
    else:
        defaults.append("材质")

    # Thickness detection (e.g. "12mm", "厚25", "厚55", "δ=15", "t=10")
    thickness = 10.0
    thk_patterns = [
        r"厚\s*(\d+(?:\.\d+)?)",
        r"(?:δ|(?<![A-Za-z])t)\s*=?\s*(\d+(?:\.\d+)?)",
        r"(\d+(?:\.\d+)?)\s*mm",
    ]
    for pat in thk_patterns:
        # "150 mm" anywhere in the drawing may be a length, not the plate thickness.
        m = re.search(pat, stem_clean if pat.endswith("mm") else combined, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if 0.5 <= val <= 300:
                thickness = val
                break
    else:
        defaults.append("板厚")

    # Quantity detection (e.g. "750件", "数量:16件", "-2件")
    quantity = 1
    qty_patterns = [
        r"数量\s*[:：]?\s*(\d+)\s*件?",
        r"[-_](\d+)\s*件",
        r"(\d+)\s*件",
    ]
    for pat in qty_patterns:
        values = {int(q) for q in re.findall(pat, combined) if 1 <= int(q) <= 100000}
        if len(values) == 1:
            quantity = values.pop()
            break
        if values:
            defaults.append("数量（多处标注）")
            break
    else:
        defaults.append("数量")

    # Clean part name
    part_name = re.sub(r"[-_]?\d+件.*$", "", stem_clean)
    part_name = re.sub(r"[（(].*?[）)]", "", part_name).strip() or stem_clean

    return {
        "base_name": part_name,
        "material": material,
        "thickness": thickness,
        "quantity": quantity,
        "defaults": defaults,
        "review_reasons": _default_warning(defaults),
    }


def _default_warning(defaults):
    return ["、".join(defaults) + "为默认值，请按图纸修正"] if defaults else []


def _detect_circle(poly: Polygon, *, raster: bool = False) -> Optional[Tuple[float, float, float]]:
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
        # Check radial consistency
        coords = list(poly.exterior.coords)[:-1]
        if len(coords) >= (8 if raster else 12):
            radii = [math.hypot(x - cx, y - cy) for x, y in coords]
            mean_r = sum(radii) / len(radii)
            if mean_r > 0 and max(abs(r - mean_r) for r in radii) / mean_r < (.08 if raster else .025):
                return (cx, cy, 2.0 * mean_r)
    return None


def compute_part_metrics(
    outer_pts: List[List[float]],
    holes: List[Dict[str, Any]],
    thickness_mm: float,
    circular_outer: bool = False,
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

    area = math.pi * (width_mm / 2) ** 2 if circular_outer else outer_poly.area
    perimeter = math.pi * width_mm if circular_outer else outer_poly.length
    net_area_mm2 = max(0.0, area - hole_area)
    cut_length_mm = perimeter + hole_perim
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


def _diameter_scale(profiles, words):
    """Cross-check a ring's outer diameter against concentric inner or tooth diameters."""
    if len(profiles) != 1:
        return None
    outer, holes = profiles[0]
    circle = _detect_circle(outer)
    if not circle or not holes:
        return None
    cx, cy, diameter = circle
    if len(outer.exterior.coords) < 48 or any(
        abs(math.hypot(x-cx, y-cy) - diameter/2) > diameter * .0005
        for x, y in outer.exterior.coords
    ):
        return None
    bore = max(holes, key=lambda h: h.area)
    if math.dist((cx, cy), bore.centroid.coords[0]) > diameter * .01:
        return None
    spans = [2 * math.hypot(x-cx, y-cy) for x, y in bore.exterior.coords]
    labels = set()
    for x0, y0, x1, y1, token in words:
        # OCR may transcribe the diameter sign as a leading zero. Never
        # accept this on its own or confuse it with an ordinary decimal.
        m = re.fullmatch(r"[Øø∅Φφ⌀0]\s*([1-9]\d{1,4}(?:\.\d+)?)", token)
        if m and math.dist((cx, cy), ((x0+x1)/2, (y0+y1)/2)) <= diameter:
            labels.add(float(m[1]))
    matches = []
    for label in labels:
        scale = label / diameter
        support = {v for v in labels if v < label and
                   any(abs(v / (s * scale) - 1) < .006 for s in (min(spans), max(spans)) if s > 0)}
        if support:
            matches.append((scale, label))
    return matches[0] if len(matches) == 1 else None


def _estimate_scale_mm_per_pt(
    profiles: list, words: list, text: str
) -> Tuple[float, str, bool]:
    """Require independent dimensions; a square and a single label are one observation."""
    votes = []
    radial = _diameter_scale(profiles, words)
    if radial:
        scale, diameter = radial
        return scale, f"内外径匹配 (外径 {diameter:g} mm)", False
    for poly, _ in profiles:
        x0, y0, x1, y1 = poly.bounds
        for left, top, right, bottom, token, *_ in words:
            if not re.fullmatch(r"[1-9]\d{0,4}(?:\.\d+)?", token):
                continue
            value = float(token)
            x, y = (left + right) / 2, (top + bottom) / 2
            for length, offset, distance in (
                (x1 - x0, abs(x - (x0 + x1) / 2), min(abs(y - y0), abs(y - y1))),
                (y1 - y0, abs(y - (y0 + y1) / 2), min(abs(x - x0), abs(x - x1))),
            ):
                if offset > max(12, length * 0.18) or distance > max(140, length * 0.5):
                    continue
                ratio = value / length
                if PT_TO_MM / 20 <= ratio <= PT_TO_MM * 100:
                    votes.append((ratio, value, length))

    # Group by distinct labelled values, not number of paths or duplicate text runs.
    best = {}
    ambiguous = False
    for ratio, _, _ in votes:
        cluster = {}
        for r, value, length in votes:
            if abs(r / ratio - 1) < 0.008:
                cluster[value] = max(length, cluster.get(value, 0))
        if len(cluster) > len(best):
            best, ambiguous = cluster, False
        elif len(cluster) == len(best) and cluster != best:
            ambiguous = True
    if len(best) >= 2 and not ambiguous:
        # Longer dimensions are less affected by plotting resolution.
        factor = sum(v * l for v, l in best.items()) / sum(l*l for l in best.values())
        return factor, f"{len(best)} 个尺寸匹配 (×{factor / PT_TO_MM:.4g})", False

    ratios = set()
    for a, b in re.findall(r"(?im)^\s*(?:比例|scale)?\s*(\d+(?:\.\d+)?)\s*[:：]\s*(\d+(?:\.\d+)?)\s*$", text):
        if float(a) and 0.05 <= float(b) / float(a) <= 100:
            ratios.add(float(b) / float(a))
    if len(ratios) == 1:
        ratio = ratios.pop()
        return PT_TO_MM * ratio, f"标注比例 ×{ratio:g}（请核对打印缩放）", True
    return PT_TO_MM, "纸面尺寸（比例未知，需校准）", True


def _drawing_edges(drawing: dict, matrix: pymupdf.Matrix):
    """Retain the vertices actually connected by the plotter, including tiny fillets."""
    def xy(point):
        p = point * matrix
        return round(p.x, 3), round(p.y, 3)

    for item in drawing["items"]:
        op = item[0]
        if op == "l":
            yield xy(item[1]), xy(item[2])
        elif op == "c":
            points = _sample_cubic_bezier(*(xy(pt) for pt in item[1:5]))
            yield from zip(points, points[1:])
        elif op in ("re", "qu"):
            r = item[1]
            corners = (r.tl, r.tr, r.br, r.bl) if op == "re" else (r.ul, r.ur, r.lr, r.ll)
            pts = [xy(q) for q in corners]
            yield from zip(pts, pts[1:] + pts[:1])


def _closed_profiles(drawings, matrix, pw, ph, crop):
    # A single path can contain a frame AND many disconnected parts. Inspect
    # individual edges, not the bounding rectangle of the whole PDF path.
    by_width = {}
    for d in drawings:
        if d.get("type") not in ("s", "fs") or d.get("stroke_opacity") == 0:
            continue
        if str(d.get("dashes") or "").replace(" ", "") not in ("", "[]0"):
            continue
        edges = by_width.setdefault(round(float(d.get("width") or 0), 3), {})
        for a, b in _drawing_edges(d, matrix):
            if a != b:
                edges[(a, b) if a < b else (b, a)] = None

    widths = sorted(by_width)
    if not widths:
        return [], []
    heavy = by_width[widths[-1]]
    spans = sum(abs(x1-x0) > pw * .65 or abs(y1-y0) > ph * .65
                for (x0, y0), (x1, y1) in heavy)
    preferred = None
    if len(widths) > 1 and spans >= 3 and any(
        min(x, pw-x) < pw*.08 or min(y, ph-y) < ph*.08
        for edge in heavy for x, y in edge
    ):
        # Heavy drawing frame and title grid, even when one edge is split.
        widths.pop()
    elif len(widths) > 1 and widths[-1] >= widths[-2] * 1.5 and len(heavy) >= 4:
        # Thick outlines often have thinner dimensions across them. Keep
        # independent closed paths of other widths (e.g. drilled holes) too.
        preferred = widths[-1]

    # Do not node at crossings. A dimension extension passing through a
    # contour isn't a junction. Polygonize each lineweight separately first.
    shells = []
    main_shells = []
    for w in widths:
        for p in polygonize(list(by_width[w])):
            shell = Polygon(p.exterior)
            if shell.area < 4 or not shell.is_valid:
                continue
            x0, y0, x1, y1 = shell.bounds
            bw, bh = x1-x0, y1-y0
            if crop is not None:
                if not crop.covers(shell):
                    continue
            elif (bw > pw * .72 and bh > ph * .72 and shell.area > .97*bw*bh
                  or min(x0, y0, pw-x1, ph-y1) < 0):
                continue
            if min(bw, bh) >= 1.5:
                shells.append(shell)
                if w == preferred and shell.area >= 120:
                    main_shells.append(shell)
    if main_shells:
        shells = [p for p in shells if any(q.covers(p) for q in main_shells)]

    # Classify by full containment, never by a single representative point.
    # A nested ring can cover almost the entire outer area on a thin washer.
    shells.sort(key=lambda p: -p.area)
    profiles = []
    warnings = []
    for shell in shells:
        for outer, holes in profiles:
            if outer.equals(shell):
                break
            if outer.contains_properly(shell):
                if (shell.area < 40 and len(shell.exterior.coords) > 8
                        and _detect_circle(shell) is None):
                    warnings.append("已过滤疑似标注字符，请核对细小异形孔")
                    break
                if any(h.intersects(shell) for h in holes):
                    warnings.append("内轮廓有嵌套或交叠，请核对孔位和局部详图")
                else:
                    holes.append(shell)
                break
        else:
            if shell.area >= 120:
                profiles.append((shell, []))

    if not profiles:
        return [], []
    # Merge only exactly shared edges, never bridge a clearance with buffer().
    # This recovers a side view split by a visible step.
    merged = unary_union([p for p, _ in profiles])
    outers = [merged] if isinstance(merged, Polygon) else list(merged.geoms)
    if len(outers) < len(profiles):
        warnings.append("有相连或重叠的轮廓，请核对合并边界")
    output = []
    for p in outers:
        outer = Polygon(p.exterior)
        holes = [h for parent, children in profiles if outer.covers(parent) for h in children]
        holes += [Polygon(r) for r in p.interiors]
        output.append((outer, holes))
    output.sort(key=lambda entry: -entry[0].area)
    return output, list(dict.fromkeys(warnings))


def _orthographic_front(profiles):
    """Recognize a matching front/rectangular side/isometric set conservatively."""
    if len(profiles) != 3:
        return None
    for iso, _ in profiles:
        coords = list(iso.exterior.coords)
        angles = {round(math.degrees(math.atan2(y2-y1, x2-x1))) % 180
                  for (x1, y1), (x2, y2) in zip(coords, coords[1:])}
        for rotation in (0, 90):
            if angles != {(a+rotation) % 180 for a in (30, 90, 150)}:
                continue
            views = [entry for entry in profiles if entry[0] is not iso]
            for (front, holes), (side, side_holes) in (views, views[::-1]):
                if side_holes or not side.equals(side.envelope) or front.equals(front.envelope):
                    continue
                def size(p):
                    x0, y0, x1, y1 = p.bounds
                    return (x1-x0, y1-y0) if not rotation else (y1-y0, x1-x0)
                w, h = size(front)
                depth, side_h = size(side)
                iso_w, _ = size(iso)
                # Both true isometric projection and full-scale isometric drawing.
                if abs(h - side_h) < .2 and any(
                    abs(iso_w - (w + depth) * k) < .3
                    for k in (math.sqrt(.5), math.cos(math.pi/6))
                ):
                    return (front, holes), side
    return None


def _side_thickness(outer, others, words, scale):
    """Only suggest a depth when a matching side view has a local dimension."""
    values = set()
    left, top, right, bottom = outer.bounds
    for side, holes in others:
        if holes or not side.equals(side.envelope):
            continue
        a, b, c, d = side.bounds
        if abs((bottom-top) - (d-b)) < .25:
            depth = c-a
        elif abs((right-left) - (c-a)) < .25:
            depth = d-b
        else:
            continue
        for x0, y0, x1, y1, token in words:
            if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d+)?", token):
                value = float(token)
                if (abs(depth * scale / value - 1) < .01 and value <= 300
                        and a-35 < (x0+x1)/2 < c+35 and b-35 < (y0+y1)/2 < d+35):
                    values.add(value)
    return values.pop() if len(values) == 1 else None


def _local_quantities(profiles, words):
    """Associate separate callouts only when they map unambiguously one-to-one."""
    quantities = {}
    for x0, y0, x1, y1, token in words:
        match = re.search(r"(\d+)\s*件", token)
        if not match or not 1 <= int(match[1]) <= 100000:
            continue
        pos = ((x0+x1)/2, (y0+y1)/2)
        distances = sorted((math.dist(pos, poly.envelope.centroid.coords[0]), i)
                           for i, (poly, _) in enumerate(profiles))
        if len(distances) < 2 or distances[0][0] >= .75 * distances[1][0]:
            return {}
        idx = distances[0][1]
        if idx in quantities and quantities[idx] != int(match[1]):
            return {}
        quantities[idx] = int(match[1])
    return quantities if len(quantities) == len(profiles) else {}


def extract_parts_from_pdf(
    pdf_path: str,
    filename: Optional[str] = None,
    rotation: int = 0,
    crop_bbox_norm: Optional[List[float]] = None,
    page_index: int = 0,
) -> Dict[str, Any]:
    """Extract visible vector loops in the same coordinate system as the PNG preview."""
    fname = filename or os.path.basename(pdf_path)
    with pymupdf.open(pdf_path) as doc:
        page_count = len(doc)
        p_idx = max(0, min(page_index, page_count - 1))
        page = doc[p_idx]
        page.set_rotation((page.rotation + rotation) % 360)
        pw, ph = page.rect.width, page.rect.height
        matrix = page.rotation_matrix
        raw_text = page.get_text("text") or ""
        words = [(*tuple(pymupdf.Rect(word[:4]) * matrix), word[4])
                 for word in page.get_text("words")]
        crop = None
        if crop_bbox_norm is not None:
            nx0, ny0, nx1, ny1 = [min(1, max(0, v)) for v in crop_bbox_norm]
            crop = box(nx0 * pw, ny0 * ph, nx1 * pw, ny1 * ph)
        drawings = page.get_drawings()
        profiles, warnings = _closed_profiles(drawings, matrix, pw, ph, crop)
        # A failed vector search is not evidence that the page was scanned.
        # In particular never vectorize annotation text just outside a crop.
        region = crop if crop is not None else box(0, 0, pw, ph)
        raster_fallback = not profiles and region.area > 0 and any(
            region.intersection(box(*tuple(pymupdf.Rect(img["bbox"]) * matrix))).area
            >= region.area * .5 for img in page.get_image_info()
        )

    # Keep small detached views around for checking depth, not as separate plates.
    min_area = profiles[0][0].area * .04 if profiles else 0
    small = [entry for entry in profiles if entry[0].area < min_area]
    profiles = [entry for entry in profiles if entry[0].area >= min_area]
    front = _orthographic_front(profiles)
    if front:
        profiles = [front[0]]
        small = [(front[1], [])]
        warnings.append("检测到侧视图与轴测图，仅提取主视图，请核对下料方向")
    elif len(profiles) > 1:
        warnings.append("同页有多个轮廓，请排除副视图并逐件核对数量")
    mm_per_pt, scale_label, needs_calibration = _estimate_scale_mm_per_pt(profiles, words, raw_text)
    if profiles and sum(len(d["items"]) for d in drawings) > 100 and (needs_calibration or
            _parse_metadata_from_text_and_filename(raw_text, fname)["defaults"]):
        ocr = drawing_labels(pdf_path, p_idx, matrix)
        if ocr:
            words.extend(ocr)
            raw_text += "\n" + "\n".join(w[4] for w in ocr)
            warnings.append("使用了本地 OCR 标注，请核对尺寸、材质、板厚和件数")
            if needs_calibration:
                mm_per_pt, scale_label, needs_calibration = _estimate_scale_mm_per_pt(profiles, words, raw_text)
        else:
            warnings.append("未取得 OCR 标注，请核对原图")

    meta = _parse_metadata_from_text_and_filename(raw_text, fname)
    if len(profiles) == 1 and not needs_calibration and "板厚" in meta["defaults"]:
        depth = _side_thickness(profiles[0][0], small, words, mm_per_pt)
        if depth:
            meta["thickness"] = depth
            meta["defaults"].remove("板厚")
            warnings.append(f"按侧视图推算厚度 {depth:g} mm，请核对")
    if re.search(r"\bM\s*\d+\s*[-×x]", raw_text, re.I):
        warnings.append("含螺纹标注，图示孔径与加工底孔可能不同")
    quantities = _local_quantities(profiles, words)
    if quantities:
        meta["defaults"] = [d for d in meta["defaults"] if not d.startswith("数量")]
    warnings.extend(_default_warning(meta["defaults"]))

    parts: List[Dict[str, Any]] = []
    for idx, (op, raw_kids) in enumerate(profiles):
        minx, miny, maxx, maxy = op.bounds
        part_scale = mm_per_pt
        part_label = scale_label
        calibrate = needs_calibration
        if len(profiles) > 1:
            # Separate views on one sheet may have different drawing scales.
            local_scale, local_label, uncertain = _estimate_scale_mm_per_pt([(op, raw_kids)], words, raw_text)
            if not uncertain and (needs_calibration or abs(local_scale / mm_per_pt - 1) > .008):
                part_scale, part_label, calibrate = local_scale, local_label, False
            elif uncertain:
                calibrate = True

        def to_cad_mm(x_pt: float, y_pt: float) -> Tuple[float, float]:
            return (x_pt - minx) * part_scale, (maxy - y_pt) * part_scale

        outer_cad_coords = [to_cad_mm(x, y) for x, y in op.exterior.coords]
        tolerance = min(0.05, part_scale * .04)
        outer_pts = _simplify_ring_coords(outer_cad_coords, tol=tolerance)
        circular_outer = _diameter_scale([(op, raw_kids)], words)
        if circular_outer:
            _, diameter = circular_outer
            outer_pts = _make_circle_points(diameter / 2, diameter / 2, diameter, n=1024)
        holes_out: List[Dict[str, Any]] = []
        for hk in raw_kids:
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
                h_pts = _simplify_ring_coords(hk_cad_coords, tol=tolerance)
                if len(h_pts) >= 3:
                    holes_out.append(
                        {
                            "id": hid,
                            "type": "polygon",
                            "points": h_pts,
                        }
                    )

        metrics = compute_part_metrics(outer_pts, holes_out, meta["thickness"], bool(circular_outer))
        pname = (
            meta["base_name"]
            if len(profiles) == 1
            else f"{meta['base_name']}-零件{idx + 1}"
        )

        parts.append(
            {
                "id": f"part-{uuid.uuid4().hex[:8]}",
                "name": pname,
                "material": meta["material"],
                "thickness": meta["thickness"],
                "quantity": quantities.get(idx, meta["quantity"]),
                "status": "pending",
                "needs_calibration": calibrate,
                "circular_outer": bool(circular_outer),
                "review_reasons": list(warnings),
                "include_in_nesting": True,
                "pdf_bbox": [
                    round(minx / pw, 4),
                    round(miny / ph, 4),
                    round(maxx / pw, 4),
                    round(maxy / ph, 4),
                ],
                "outer": outer_pts,
                "holes": holes_out,
                "scale_label": part_label,
                **metrics,
            }
        )

    if len({p["scale_label"] for p in parts}) > 1:
        scale_label = "多种比例，请逐件核对"
    elif parts:
        scale_label = parts[0]["scale_label"]
    return {
        "filename": fname,
        "page_count": page_count,
        "page_index": p_idx,
        "page_width_pt": round(pw, 2),
        "page_height_pt": round(ph, 2),
        "detected_scale_label": scale_label,
        "raster_fallback": raster_fallback,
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
