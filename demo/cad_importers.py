from __future__ import annotations

import glob
import io
import math
import os
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import ezdxf
from ezdxf import path as ezdxf_path
import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import polygonize, unary_union

from database import get_setting
from pdf_extractor import (
    _detect_circle,
    _make_circle_points,
    _parse_metadata_from_text_and_filename,
    _simplify_ring_coords,
    compute_part_metrics,
    extract_parts_from_pdf,
    render_pdf_page_png,
)

SUPPORTED_EXTENSIONS = {".pdf", ".dxf", ".dwg", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".zip"}


# =========================================================================
# 1. Native DXF Vector Part Extractor + Preview Renderer
# =========================================================================

SKIP_LINETYPES = {"CENTER", "CENTER2", "CENTERX2", "DASHED", "DASHED2", "PHANTOM", "HIDDEN", "DOT"}
SKIP_DXF_TYPES = {
    "DIMENSION",
    "LEADER",
    "MLEADER",
    "HATCH",
    "TEXT",
    "MTEXT",
    "ATTRIB",
    "ATTDEF",
    "POINT",
    "VIEWPORT",
}


def extract_parts_from_dxf(
    dxf_path: str,
    filename: Optional[str] = None,
    crop_bbox_norm: Optional[List[float]] = None,
) -> Tuple[Dict[str, Any], bytes]:
    """
    Parse AutoCAD DXF (1:1 mm) into closed single-part outer contours + inner holes,
    and render a clean visual preview PNG for the left dual-screen viewer.
    """
    fname = filename or os.path.basename(dxf_path)
    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()

    texts: List[str] = []
    raw_lines: List[LineString] = []
    closed_polys: List[Polygon] = []
    preview_polylines: List[List[Tuple[float, float]]] = []

    def process_entity(ent: Any) -> None:
        dxftype = ent.dxftype()
        if dxftype in ("TEXT", "MTEXT"):
            try:
                t = ent.plain_text() if hasattr(ent, "plain_text") else str(ent.dxf.text)
                if t:
                    texts.append(t)
            except Exception:
                pass
            return

        if dxftype == "INSERT":
            try:
                for sub in ent.virtual_entities():
                    process_entity(sub)
            except Exception:
                pass
            return

        if dxftype in SKIP_DXF_TYPES:
            return

        ltype = str(getattr(ent.dxf, "linetype", "") or "").upper()
        layer = str(getattr(ent.dxf, "layer", "") or "").upper()
        if any(sk in ltype for sk in SKIP_LINETYPES) or any(
            sk in layer for sk in ("DIM", "TEXT", "CENTER", "AXIS", "BORDER", "TITLE", "FRAME", "标注", "中心线", "图框")
        ):
            return

        if dxftype == "CIRCLE":
            c = ent.dxf.center
            r = float(ent.dxf.radius)
            if r > 0.4:
                pts = [(c.x + r * math.cos(2 * math.pi * i / 64), c.y + r * math.sin(2 * math.pi * i / 64)) for i in range(65)]
                poly = Polygon(pts)
                if poly.is_valid and poly.area > 1.0:
                    closed_polys.append(poly)
                raw_lines.append(LineString(pts))
                preview_polylines.append(pts)
            return

        try:
            p = ezdxf_path.make_path(ent)
            pts = [(round( float(v.x), 3), round(float(v.y), 3)) for v in p.flattening(distance=0.35)]
            if len(pts) >= 2:
                preview_polylines.append(pts)
                if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.5 and len(pts) >= 4:
                    poly = Polygon(pts)
                    if not poly.is_valid:
                        poly = poly.buffer(0)
                    if isinstance(poly, Polygon) and poly.area > 4.0:
                        closed_polys.append(poly)
                raw_lines.append(LineString(pts))
        except Exception:
            pass

    for entity in msp:
        process_entity(entity)

    meta = _parse_metadata_from_text_and_filename("\n".join(texts), fname)

    # Determine overall drawing bounds for preview PNG & normalized bbox
    all_xs = [pt[0] for pl in preview_polylines for pt in pl]
    all_ys = [pt[1] for pl in preview_polylines for pt in pl]
    if not all_xs:
        empty_img = Image.new("RGB", (800, 600), (255, 255, 255))
        buf = io.BytesIO()
        empty_img.save(buf, format="PNG")
        return {
            "filename": fname,
            "detected_scale_label": "DXF 1:1 (mm)",
            "parts": [],
        }, buf.getvalue()

    g_minx, g_maxx = min(all_xs), max(all_xs)
    g_miny, g_maxy = min(all_ys), max(all_ys)
    span_w = max(10.0, g_maxx - g_minx)
    span_h = max(10.0, g_maxy - g_miny)
    pad_w = span_w * 0.06
    pad_h = span_h * 0.06
    v_minx, v_maxx = g_minx - pad_w, g_maxx + pad_w
    v_miny, v_maxy = g_miny - pad_h, g_maxy + pad_h
    v_w = v_maxx - v_minx
    v_h = v_maxy - v_miny

    # Render crisp white-paper technical drawing PNG for left comparison screen
    img_w = 1200
    img_h = max(500, min(1800, int(round(img_w * (v_h / v_w)))))
    scale_px = min(img_w / v_w, img_h / v_h)
    off_x = (img_w - v_w * scale_px) * 0.5
    off_y = (img_h - v_h * scale_px) * 0.5

    def dxf_to_px(x: float, y: float) -> Tuple[float, float]:
        px = off_x + (x - v_minx) * scale_px
        py = img_h - (off_y + (y - v_miny) * scale_px)
        return (px, py)

    preview_img = Image.new("RGB", (img_w, img_h), (255, 255, 255))
    draw = ImageDraw.Draw(preview_img)
    for pl in preview_polylines:
        px_pts = [dxf_to_px(x, y) for x, y in pl]
        if len(px_pts) >= 2:
            draw.line(px_pts, fill=(20, 30, 45), width=2)

    png_buf = io.BytesIO()
    preview_img.save(png_buf, format="PNG")
    png_bytes = png_buf.getvalue()

    # Optional region crop filter
    crop_geom = None
    if crop_bbox_norm and len(crop_bbox_norm) == 4:
        nx0, ny0, nx1, ny1 = crop_bbox_norm
        # Map normalized image coordinates back to DXF coordinates
        px0, px1 = sorted([nx0 * img_w, nx1 * img_w])
        py0, py1 = sorted([ny0 * img_h, ny1 * img_h])
        dx0 = v_minx + (px0 - off_x) / scale_px
        dx1 = v_minx + (px1 - off_x) / scale_px
        dy1 = v_miny + (img_h - py0 - off_y) / scale_px
        dy0 = v_miny + (img_h - py1 - off_y) / scale_px
        crop_geom = box(min(dx0, dx1), min(dy0, dy1), max(dx0, dx1), max(dy0, dy1))

    # Polygonize all DXF curves
    candidates: List[Polygon] = list(closed_polys)
    if raw_lines:
        active_lines = (
            [ln for ln in raw_lines if crop_geom.buffer(2.0).intersects(ln)]
            if crop_geom is not None
            else raw_lines
        )
        if active_lines:
            merged = unary_union(active_lines)
            for p in polygonize(merged):
                if p.is_valid and p.area > 4.0:
                    candidates.append(p)

    shells: List[Polygon] = []
    for p in candidates:
        if crop_geom is not None and not crop_geom.buffer(2.0).contains(p.representative_point()):
            continue
        sh = Polygon(p.exterior)
        if not sh.is_valid:
            sh = sh.buffer(0)
        if isinstance(sh, Polygon) and sh.area > 4.0:
            # Skip giant drawing frame if multiple inner parts exist
            shells.append(sh)
            for intr in p.interiors:
                ip = Polygon(intr)
                if ip.is_valid and ip.area > 4.0:
                    shells.append(ip)

    shells.sort(key=lambda g: g.area, reverse=True)
    # Remove giant sheet border frame if it encloses multiple disjoint sub-parts and spans >85% of drawing
    if len(shells) >= 3 and crop_geom is None:
        top_b = shells[0].bounds
        if (top_b[2] - top_b[0]) > span_w * 0.88 and (top_b[3] - top_b[1]) > span_h * 0.88:
            # Check if there are substantial parts inside that aren't concentric circles
            if _detect_circle(shells[0]) is None and shells[1].area < shells[0].area * 0.45:
                shells = shells[1:]

    # Deduplicate IoU > 0.90
    unique_polys: List[Polygon] = []
    for p in shells:
        dup = False
        for q in unique_polys:
            if abs(p.area - q.area) / max(p.area, q.area) < 0.08:
                inter = p.intersection(q).area
                ua = p.area + q.area - inter
                if ua > 0 and inter / ua > 0.88:
                    dup = True
                    break
        if not dup:
            unique_polys.append(p)

    outer_polys: List[Polygon] = []
    children_map: Dict[int, List[Polygon]] = {}
    for p in unique_polys:
        parent_idx = None
        best_area = float("inf")
        for idx, op in enumerate(outer_polys):
            if op.area > p.area * 1.04 and op.buffer(0.8).contains(p.representative_point()):
                if op.buffer(0.8).intersection(p).area / p.area > 0.88 and op.area < best_area:
                    best_area = op.area
                    parent_idx = idx
        if parent_idx is not None:
            children_map.setdefault(parent_idx, []).append(p)
        else:
            outer_polys.append(p)

    parts = _build_part_objects_from_polygons(
        outer_polys=outer_polys,
        children_map=children_map,
        meta=meta,
        scale_to_mm=1.0,
        y_is_up=True,
        to_norm_bbox=lambda minx, miny, maxx, maxy: [
            round(dxf_to_px(minx, maxy)[0] / img_w, 4),
            round(dxf_to_px(minx, maxy)[1] / img_h, 4),
            round(dxf_to_px(maxx, miny)[0] / img_w, 4),
            round(dxf_to_px(maxx, miny)[1] / img_h, 4),
        ],
        scale_label="DXF 1:1 (mm)",
    )
    return {
        "filename": fname,
        "detected_scale_label": "DXF 1:1 (mm)",
        "parts": parts,
    }, png_bytes


# =========================================================================
# 2. Raster Image (PNG/JPG/BMP) & Scanned PDF Contour Vectorizer
#    Pure NumPy RLE + Shapely C++ GEOS Topology (Zero OpenCV dependency!)
# =========================================================================

def _otsu_threshold(gray: np.ndarray) -> int:
    hist, _ = np.histogram(gray.ravel(), bins=256, range=(0, 256))
    total = gray.size
    sum_total = float(np.dot(np.arange(256), hist))
    sum_b = 0.0
    w_b = 0
    max_var = -1.0
    thresh = 128
    for t in range(256):
        w_b += int(hist[t])
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += float(t * hist[t])
        m_b = sum_b / w_b
        m_f = (sum_total - sum_b) / w_f
        var_between = float(w_b) * float(w_f) * (m_b - m_f) ** 2
        if var_between > max_var:
            max_var = var_between
            thresh = t
    return thresh


def _binary_mask_to_shapely_polygons(mask: np.ndarray) -> List[Polygon]:
    """
    Convert a 2D boolean mask (H, W) into exact topological Shapely Polygons
    (preserving both exterior contours and interior holes!) via fast row RLE + GEOS unary_union.
    """
    h, w = mask.shape
    boxes: List[Polygon] = []
    # Pad each row with False on left & right to find run starts/ends cleanly with np.diff
    padded = np.zeros((h, w + 2), dtype=np.int8)
    padded[:, 1:-1] = mask.astype(np.int8)
    diffs = np.diff(padded, axis=1)
    starts_y, starts_x = np.where(diffs == 1)
    ends_y, ends_x = np.where(diffs == -1)

    for y0, x0, x1 in zip(starts_y.tolist(), starts_x.tolist(), ends_x.tolist()):
        if x1 > x0:
            boxes.append(box(float(x0), float(y0), float(x1), float(y0 + 1)))

    if not boxes:
        return []

    merged = unary_union(boxes)
    if isinstance(merged, Polygon):
        return [merged]
    if isinstance(merged, MultiPolygon):
        return list(merged.geoms)
    return []


def extract_parts_from_image_bytes(
    image_bytes: bytes,
    filename: str,
    rotation: int = 0,
    crop_bbox_norm: Optional[List[float]] = None,
) -> Tuple[Dict[str, Any], bytes]:
    """
    Extract CAD single-part contours & holes from a raster image (JPG/PNG/BMP or scanned PDF page).
    Handles both technical line drawings (dark lines on white background / light lines on dark CAD screen)
    and solid part silhouettes!
    """
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if rotation:
        # PIL rotate is CCW; clockwise rotation by `rotation` = -rotation
        img = img.rotate(-rotation, expand=True)

    orig_w, orig_h = img.size
    out_buf = io.BytesIO()
    img.save(out_buf, format="PNG")
    normalized_png = out_buf.getvalue()

    # Crop if user dragged a region box
    rx0, ry0, rx1, ry1 = 0, 0, orig_w, orig_h
    if crop_bbox_norm and len(crop_bbox_norm) == 4:
        nx0, ny0, nx1, ny1 = crop_bbox_norm
        rx0 = int(max(0, min(orig_w - 2, min(nx0, nx1) * orig_w)))
        rx1 = int(max(rx0 + 4, min(orig_w, max(nx0, nx1) * orig_w)))
        ry0 = int(max(0, min(orig_h - 2, min(ny0, ny1) * orig_h)))
        ry1 = int(max(ry0 + 4, min(orig_h, max(ny0, ny1) * orig_h)))

    work_img = img.crop((rx0, ry0, rx1, ry1))
    cw, ch = work_img.size

    # Resize working copy to max ~800 px for fast morphological closing & clean line sealing
    max_side = 800.0
    work_scale = min(1.0, max_side / max(cw, ch))
    sw = max(16, int(round(cw * work_scale)))
    sh = max(16, int(round(ch * work_scale)))
    small_gray = work_img.resize((sw, sh), Image.Resampling.BILINEAR).convert("L")

    # Morphological closing on foreground ink: first detect background brightness from border pixels
    arr = np.array(small_gray, dtype=np.uint8)
    border_pixels = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]])
    bg_is_light = float(np.median(border_pixels)) >= 127.0

    # Convert so foreground (ink/lines or dark object) is bright (high value)
    inv_img = ImageOps.invert(small_gray) if bg_is_light else small_gray
    # Morphological closing (MaxFilter 3 -> MinFilter 3) bridges 1px broken scan lines!
    closed_img = inv_img.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
    fg_arr = np.array(closed_img, dtype=np.uint8)
    thr = max(35, min(220, _otsu_threshold(fg_arr)))
    fg_mask = fg_arr >= thr

    # Clear 2px outer border so edge scan artifacts don't fuse everything to image frame
    fg_mask[:2, :] = False
    fg_mask[-2:, :] = False
    fg_mask[:, :2] = False
    fg_mask[:, -2:] = False

    fg_polys = _binary_mask_to_shapely_polygons(fg_mask)
    min_area_px = max(80.0, sw * sh * 0.002)
    fg_polys = [p for p in fg_polys if p.area >= min_area_px]
    fg_polys.sort(key=lambda g: g.area, reverse=True)

    # Distinguish Line-Drawing vs Solid Silhouette:
    # In a line-drawing (black outline on white paper), `p` is a thin stroke ribbon whose interior rings
    # enclose the actual white part interior (and inner holes are nested stroke islands inside that interior)!
    extracted_outers: List[Polygon] = []
    extracted_holes: Dict[int, List[Polygon]] = {}

    for p in fg_polys[:8]:
        minx, miny, maxx, maxy = p.bounds
        bw, bh = maxx - minx, maxy - miny
        # Skip full-page outer frame if not cropping
        if not crop_bbox_norm and bw > sw * 0.90 and bh > sh * 0.90 and len(p.interiors) >= 1:
            continue

        fill_density = p.area / max(1.0, bw * bh)
        largest_interior = (
            max((Polygon(intr) for intr in p.interiors), key=lambda g: g.area)
            if len(p.interiors) > 0
            else None
        )

        if largest_interior is not None and fill_density < 0.35 and largest_interior.area > p.area * 0.45:
            # Line-drawing mode! The enclosed interior ring IS the part's outer boundary!
            part_shell = largest_interior.simplify(1.2, preserve_topology=True)
            if isinstance(part_shell, Polygon) and part_shell.area >= min_area_px:
                o_idx = len(extracted_outers)
                extracted_outers.append(part_shell)
                # Any other smaller foreground stroke loops strictly inside `part_shell` are inner holes!
                holes_for_part = []
                for other_fg in fg_polys:
                    if other_fg is p:
                        continue
                    if part_shell.contains(other_fg.representative_point()) and other_fg.area < part_shell.area * 0.85:
                        # Use its inner loop or outer shell
                        h_poly = (
                            max((Polygon(i) for i in other_fg.interiors), key=lambda g: g.area)
                            if len(other_fg.interiors) > 0
                            else Polygon(other_fg.exterior)
                        )
                        h_poly = h_poly.simplify(1.0, preserve_topology=True)
                        if isinstance(h_poly, Polygon) and h_poly.area >= 20.0:
                            holes_for_part.append(h_poly)
                extracted_holes[o_idx] = holes_for_part
        else:
            # Solid silhouette mode! `p.exterior` is outer contour, `p.interiors` are holes!
            part_shell = Polygon(p.exterior).simplify(1.2, preserve_topology=True)
            if isinstance(part_shell, Polygon) and part_shell.area >= min_area_px:
                o_idx = len(extracted_outers)
                extracted_outers.append(part_shell)
                holes_for_part = []
                for intr in p.interiors:
                    hp = Polygon(intr).simplify(1.0, preserve_topology=True)
                    if isinstance(hp, Polygon) and hp.area >= 20.0:
                        holes_for_part.append(hp)
                extracted_holes[o_idx] = holes_for_part

    meta = _parse_metadata_from_text_and_filename("", filename)
    # Default pixel-to-mm scale (~0.5 mm/px -> 400px = 200mm; operator confirms/calibrates exact W×H in Step 2!)
    px_to_mm = (1.0 / work_scale) * 0.35

    def _img_bbox_norm(minx: float, miny: float, maxx: float, maxy: float) -> List[float]:
        ox0 = rx0 + minx / work_scale
        oy0 = ry0 + miny / work_scale
        ox1 = rx0 + maxx / work_scale
        oy1 = ry0 + maxy / work_scale
        return [
            round(ox0 / orig_w, 4),
            round(oy0 / orig_h, 4),
            round(ox1 / orig_w, 4),
            round(oy1 / orig_h, 4),
        ]

    parts = _build_part_objects_from_polygons(
        outer_polys=extracted_outers[:6],
        children_map=extracted_holes,
        meta=meta,
        scale_to_mm=px_to_mm,
        y_is_up=False,
        to_norm_bbox=_img_bbox_norm,
        scale_label="图像轮廓矢量化 (请核对校准尺寸)",
    )
    return {
        "filename": filename,
        "detected_scale_label": "图像轮廓矢量化 (请核对校准尺寸)",
        "parts": parts,
    }, normalized_png


# =========================================================================
# 3. DWG Converter Discovery + Embedded Preview Fallback
# =========================================================================

def find_dwg_converter() -> Optional[Tuple[str, str]]:
    """
    Search for ODAFileConverter.exe or LibreDWG dwg2dxf.exe on Windows / PATH / user setting.
    Returns (converter_type, exe_path) or None.
    """
    custom = get_setting("oda_converter_path", "").strip()
    if custom and os.path.isfile(custom):
        kind = "dwg2dxf" if "dwg2dxf" in os.path.basename(custom).lower() else "oda"
        return (kind, custom)

    w_oda = shutil.which("ODAFileConverter")
    if w_oda:
        return ("oda", w_oda)
    w_lib = shutil.which("dwg2dxf")
    if w_lib:
        return ("dwg2dxf", w_lib)

    for pattern in [
        r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter*\ODAFileConverter.exe",
    ]:
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches and os.path.isfile(matches[0]):
            return ("oda", matches[0])
    return None


def _extract_embedded_dwg_png(dwg_path: str) -> Optional[bytes]:
    data = open(dwg_path, "rb").read()
    i0 = data.find(b"\x89PNG\r\n\x1a\n")
    if i0 < 0:
        return None
    i1 = data.find(b"IEND", i0)
    if i1 < 0:
        return None
    raw_png = data[i0 : i1 + 8]
    # Upscale small 256px thumbnail cleanly onto a crisp canvas so operator can view clearly
    im = Image.open(io.BytesIO(raw_png)).convert("RGB")
    w, h = im.size
    if w < 600:
        factor = max(2, int(round(900 / max(1, w))))
        im = im.resize((w * factor, h * factor), Image.Resampling.NEAREST)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def extract_parts_from_dwg(dwg_path: str, filename: Optional[str] = None) -> Tuple[Dict[str, Any], bytes, str]:
    """
    Attempt 1:1 DWG -> DXF vector conversion via ODAFileConverter / dwg2dxf;
    if unavailable on host PC, extract embedded DWG preview thumbnail + raster contours with clear notice.
    """
    fname = filename or os.path.basename(dwg_path)
    conv = find_dwg_converter()
    if conv is not None:
        kind, exe = conv
        in_dir = tempfile.mkdtemp(prefix="dwg_in_")
        out_dir = tempfile.mkdtemp(prefix="dwg_out_")
        try:
            tmp_dwg = os.path.join(in_dir, "input.dwg")
            shutil.copyfile(dwg_path, tmp_dwg)
            out_dxf = os.path.join(out_dir, "input.dxf")
            if kind == "oda":
                # ODAFileConverter <in_dir> <out_dir> ACAD2018 DXF 0 1 *.dwg
                subprocess.run(
                    [exe, in_dir, out_dir, "ACAD2018", "DXF", "0", "1", "*.dwg"],
                    timeout=30,
                    check=False,
                )
            else:
                subprocess.run([exe, "-o", out_dxf, tmp_dwg], timeout=30, check=False)

            if os.path.isfile(out_dxf):
                res, png = extract_parts_from_dxf(out_dxf, filename=fname)
                res["detected_scale_label"] = "DWG→DXF 1:1 矢量解析"
                return res, png, "已通过 DWG 转换器完成 1:1 矢量提取"
        finally:
            shutil.rmtree(in_dir, ignore_errors=True)
            shutil.rmtree(out_dir, ignore_errors=True)

    # Fallback: extract embedded AutoCAD PNG thumbnail inside DWG binary
    thumb_png = _extract_embedded_dwg_png(dwg_path)
    if thumb_png:
        res, norm_png = extract_parts_from_image_bytes(thumb_png, filename=fname)
        res["detected_scale_label"] = "DWG 内嵌预览识别 (配置 ODA 可获 1:1 矢量)"
        # If tiny low-res DWG thumbnail didn't yield clean contour, seed a default editable plate from metadata
        if not res["parts"]:
            meta = _parse_metadata_from_text_and_filename("", fname)
            outer = [[0.0, 0.0], [200.0, 0.0], [200.0, 120.0], [0.0, 120.0]]
            metrics = compute_part_metrics(outer, [], meta["thickness"])
            res["parts"] = [
                {
                    "id": f"part-{uuid.uuid4().hex[:8]}",
                    "name": meta["base_name"],
                    "material": meta["material"],
                    "thickness": meta["thickness"],
                    "quantity": meta["quantity"],
                    "status": "pending",
                    "include_in_nesting": True,
                    "pdf_bbox": [0.1, 0.1, 0.9, 0.9],
                    "outer": outer,
                    "holes": [],
                    "scale_label": res["detected_scale_label"],
                    **metrics,
                }
            ]
        return res, norm_png, "本机未安装 ODAFileConverter，已读取 DWG 内嵌预览图（可在系统设置配置 ODA 或导出 DXF/PDF）"

    raise ValueError("无法解析该 DWG 文件，请安装 ODA File Converter 或另存为 DXF/PDF 导入")


# =========================================================================
# 4. Shared Polygon -> PartObject Builder & Batch File Dispatcher
# =========================================================================

def _build_part_objects_from_polygons(
    outer_polys: List[Polygon],
    children_map: Dict[int, List[Polygon]],
    meta: Dict[str, Any],
    scale_to_mm: float,
    y_is_up: bool,
    to_norm_bbox: Any,
    scale_label: str,
) -> List[Dict[str, Any]]:
    parts: List[Dict[str, Any]] = []
    for idx, op in enumerate(outer_polys):
        minx, miny, maxx, maxy = op.bounds

        def to_local_mm(x: float, y: float) -> Tuple[float, float]:
            lx = (x - minx) * scale_to_mm
            ly = ((y - miny) if y_is_up else (maxy - y)) * scale_to_mm
            return (lx, ly)

        outer_coords = [to_local_mm(x, y) for x, y in list(op.exterior.coords)]
        outer_pts = _simplify_ring_coords(outer_coords, tol=0.12)
        if len(outer_pts) < 3:
            continue

        holes_out: List[Dict[str, Any]] = []
        accepted: List[Polygon] = []
        kids = sorted(children_map.get(idx, []), key=lambda g: g.area, reverse=True)
        for hk in kids:
            if hk.area > op.area * 0.92:
                continue
            if any(a.buffer(0.5).contains(hk.representative_point()) for a in accepted):
                continue
            accepted.append(hk)
            hk_coords = [to_local_mm(x, y) for x, y in list(hk.exterior.coords)]
            hk_poly = Polygon(hk_coords)
            circ = _detect_circle(hk_poly)
            hid = f"hole-{uuid.uuid4().hex[:6]}"
            if circ is not None:
                cx, cy, diam = circ
                cx_r, cy_r, d_r = round(cx, 2), round(cy, 2), round(diam, 2)
                holes_out.append(
                    {
                        "id": hid,
                        "type": "circle",
                        "cx": cx_r,
                        "cy": cy_r,
                        "diameter": d_r,
                        "points": _make_circle_points(cx_r, cy_r, d_r, n=48),
                    }
                )
            else:
                h_pts = _simplify_ring_coords(hk_coords, tol=0.12)
                if len(h_pts) >= 3:
                    holes_out.append({"id": hid, "type": "polygon", "points": h_pts})

        metrics = compute_part_metrics(outer_pts, holes_out, meta["thickness"])
        pname = meta["base_name"] if len(outer_polys) == 1 else f"{meta['base_name']}-零件{idx + 1}"
        parts.append(
            {
                "id": f"part-{uuid.uuid4().hex[:8]}",
                "name": pname,
                "material": meta["material"],
                "thickness": meta["thickness"],
                "quantity": meta["quantity"],
                "status": "pending",
                "include_in_nesting": True,
                "pdf_bbox": to_norm_bbox(minx, miny, maxx, maxy),
                "outer": outer_pts,
                "holes": holes_out,
                "scale_label": scale_label,
                **metrics,
            }
        )
    return parts


def expand_zip_files(zip_path: str, extract_dir: str) -> List[Tuple[str, str]]:
    """Unpack supported CAD/PDF/Image files from a .zip archive (handling Chinese GBK/UTF-8 filenames)."""
    results: List[Tuple[str, str]] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename
            # Fix legacy GBK-encoded zip filenames on Windows
            if not (info.flag_bits & 0x800):
                try:
                    raw_name = raw_name.encode("cp437").decode("gbk")
                except Exception:
                    pass
            base = os.path.basename(raw_name)
            if not base or base.startswith(".") or base.startswith("__MACOSX"):
                continue
            ext = os.path.splitext(base)[1].lower()
            if ext in SUPPORTED_EXTENSIONS and ext != ".zip":
                dest = os.path.join(extract_dir, f"{uuid.uuid4().hex[:8]}_{base}")
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                results.append((dest, base))
    return results


def parse_single_drawing_file(
    file_path: str,
    original_name: str,
    storage_dir: str,
) -> List[Dict[str, Any]]:
    """
    Unified dispatcher for a single PDF (supports multi-page + scanned fallback),
    DXF, DWG, or Image (PNG/JPG/BMP/WEBP).
    Returns a list of `FileEntry` dicts (1 entry per page for multi-page PDFs),
    saving each entry's preview PNG & source file in `storage_dir`.
    """
    ext = os.path.splitext(original_name)[1].lower()
    entries: List[Dict[str, Any]] = []

    if ext == ".pdf":
        doc = pymupdf.open(file_path)
        page_count = min(20, len(doc))  # cap 20 pages per PDF for safety
        doc.close()

        saved_src = os.path.join(storage_dir, f"{uuid.uuid4().hex[:10]}.pdf")
        shutil.copyfile(file_path, saved_src)

        for p_idx in range(page_count):
            fid = f"file-{uuid.uuid4().hex[:8]}"
            display_name = original_name if page_count == 1 else f"{original_name} [第{p_idx + 1}页]"
            res = extract_parts_from_pdf(saved_src, filename=display_name, rotation=0, page_index=p_idx)
            png_bytes = render_pdf_page_png(saved_src, rotation=0, dpi=160, page_index=p_idx)
            note = f"矢量识别 {len(res['parts'])} 个零件"

            # Scanned raster PDF fallback!
            if len(res["parts"]) == 0:
                img_res, _ = extract_parts_from_image_bytes(png_bytes, filename=display_name)
                if img_res["parts"]:
                    res = img_res
                    note = f"扫描件图像识别 {len(res['parts'])} 个轮廓"
                else:
                    note = "未检出自动闭合轮廓（支持框选或手动新建）"

            png_path = os.path.join(storage_dir, f"{fid}.png")
            with open(png_path, "wb") as f:
                f.write(png_bytes)

            for pt in res["parts"]:
                pt["source_file_id"] = fid
                pt["source_filename"] = display_name

            entries.append(
                {
                    "file_id": fid,
                    "filename": display_name,
                    "file_type": "PDF",
                    "source_path": saved_src,
                    "page_index": p_idx,
                    "rotation": 0,
                    "preview_png_path": png_path,
                    "detected_scale_label": res["detected_scale_label"],
                    "parse_note": note,
                    "parts": res["parts"],
                }
            )
        return entries

    elif ext == ".dxf":
        fid = f"file-{uuid.uuid4().hex[:8]}"
        saved_src = os.path.join(storage_dir, f"{fid}.dxf")
        shutil.copyfile(file_path, saved_src)
        res, png_bytes = extract_parts_from_dxf(saved_src, filename=original_name)
        png_path = os.path.join(storage_dir, f"{fid}.png")
        with open(png_path, "wb") as f:
            f.write(png_bytes)
        for pt in res["parts"]:
            pt["source_file_id"] = fid
            pt["source_filename"] = original_name
        entries.append(
            {
                "file_id": fid,
                "filename": original_name,
                "file_type": "DXF",
                "source_path": saved_src,
                "page_index": 0,
                "rotation": 0,
                "preview_png_path": png_path,
                "detected_scale_label": res["detected_scale_label"],
                "parse_note": f"DXF 1:1 提取 {len(res['parts'])} 个零件",
                "parts": res["parts"],
            }
        )
        return entries

    elif ext == ".dwg":
        fid = f"file-{uuid.uuid4().hex[:8]}"
        saved_src = os.path.join(storage_dir, f"{fid}.dwg")
        shutil.copyfile(file_path, saved_src)
        res, png_bytes, note = extract_parts_from_dwg(saved_src, filename=original_name)
        png_path = os.path.join(storage_dir, f"{fid}.png")
        with open(png_path, "wb") as f:
            f.write(png_bytes)
        for pt in res["parts"]:
            pt["source_file_id"] = fid
            pt["source_filename"] = original_name
        entries.append(
            {
                "file_id": fid,
                "filename": original_name,
                "file_type": "DWG",
                "source_path": saved_src,
                "page_index": 0,
                "rotation": 0,
                "preview_png_path": png_path,
                "detected_scale_label": res["detected_scale_label"],
                "parse_note": note,
                "parts": res["parts"],
            }
        )
        return entries

    elif ext in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
        fid = f"file-{uuid.uuid4().hex[:8]}"
        raw_bytes = open(file_path, "rb").read()
        res, norm_png = extract_parts_from_image_bytes(raw_bytes, filename=original_name)
        png_path = os.path.join(storage_dir, f"{fid}.png")
        with open(png_path, "wb") as f:
            f.write(norm_png)
        for pt in res["parts"]:
            pt["source_file_id"] = fid
            pt["source_filename"] = original_name
        entries.append(
            {
                "file_id": fid,
                "filename": original_name,
                "file_type": "IMG",
                "source_path": png_path,
                "page_index": 0,
                "rotation": 0,
                "preview_png_path": png_path,
                "detected_scale_label": res["detected_scale_label"],
                "parse_note": f"图像轮廓识别 {len(res['parts'])} 个零件",
                "parts": res["parts"],
            }
        )
        return entries

    raise ValueError(f"暂不支持的文件格式: {ext}")
