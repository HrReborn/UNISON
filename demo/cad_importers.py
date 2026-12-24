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
from ezdxf import path as ezdxf_path, units
import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageOps
from shapely import STRtree
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import polygonize_full, unary_union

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


def _dxf_units(unit_code: int) -> Tuple[float, str, bool]:
    """Normalize model-space coordinates before applying any tolerance in mm."""
    if unit_code > 0:
        try:
            factor = units.conversion_factor(unit_code, units.MM)
            label = "DXF 1:1 (mm)" if unit_code == units.MM else f"DXF {units.decode(unit_code)} → mm (×{factor:g})"
            return factor, label, True
        except (ValueError, TypeError, IndexError):
            pass
    return 1.0, "DXF 单位未知，暂按 mm（请校准）", False


def extract_parts_from_dxf(
    dxf_path: str,
    filename: Optional[str] = None,
    crop_bbox_norm: Optional[List[float]] = None,
    rotation: int = 0,
) -> Tuple[Dict[str, Any], bytes]:
    """
    Extract in mm. Apply the clockwise preview rotation to the same coordinates
    used for region selection and part geometry, always from the original file.
    """
    fname = filename or os.path.basename(dxf_path)
    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    factor, scale_label, known_units = _dxf_units(doc.units)
    angle = math.radians(-rotation % 360)
    c, s = math.cos(angle) * factor, math.sin(angle) * factor
    layers = {layer.dxf.name.upper(): layer for layer in doc.layers}

    texts: List[str] = []
    raw_lines: List[LineString] = []
    closed_polys: List[Polygon] = []
    native_circles: Dict[Polygon, Tuple[float, float, float]] = {}
    review: set[str] = set()
    preview_polylines: List[List[Tuple[float, float]]] = []

    def to_mm(v: Any) -> Tuple[float, float]:
        return round(c * v.x - s * v.y, 3), round(s * v.x + c * v.y, 3)

    def process_entity(ent: Any, block_layer: str = "0", block_type: str = "CONTINUOUS") -> None:
        dxftype = ent.dxftype()
        if dxftype in ("TEXT", "MTEXT"):
            try:
                t = ent.plain_text() if hasattr(ent, "plain_text") else str(ent.dxf.text)
                if t:
                    texts.append(t)
            except Exception:
                pass
            return

        if dxftype in SKIP_DXF_TYPES or ent.dxf.get("invisible", 0):
            return

        layer = ent.dxf.layer.upper()
        if layer == "0":
            layer = block_layer
        layer_def = layers.get(layer)
        if layer_def is not None and (layer_def.is_off() or layer_def.is_frozen()):
            return
        ltype = ent.dxf.linetype.upper()
        if ltype == "BYLAYER" and layer_def is not None:
            ltype = layer_def.dxf.linetype.upper()
        elif ltype == "BYBLOCK":
            ltype = block_type
        if any(sk in ltype for sk in SKIP_LINETYPES) or any(
            sk in layer for sk in ("DIM", "TEXT", "CENTER", "AXIS", "BORDER", "TITLE", "FRAME", "SAFE_MARGIN", "标注", "中心线", "图框")
        ):
            return

        if dxftype == "INSERT":
            inserts = ent.multi_insert() if ent.mcount > 1 else (ent,)
            for insert in inserts:
                for sub in insert.virtual_entities():
                    process_entity(sub, layer, ltype)
            return

        try:
            if dxftype == "CIRCLE":
                # WCS vertices respect mirrored block references. Include all
                # four extrema. Thin rings are sensitive to outer-area error.
                radius = abs(ent.dxf.radius) * factor
                if radius <= 0:
                    return
                n = min(4096, max(64, 4 * math.ceil(math.pi / 4 * math.sqrt(radius / 0.002))))
                vertices = ent.vertices(i * 360.0 / n for i in range(n + 1))
            elif dxftype == "ARC":
                vertices = ent.flattening(0.01 / factor)
            else:
                vertices = ezdxf_path.make_path(ent).flattening(distance=0.01 / factor)
            pts = [to_mm(v) for v in vertices]
        except (TypeError, ValueError, ezdxf.DXFError):
            review.add("存在无法转换的 CAD 实体，请核对轮廓和孔位")
            return
        if len(pts) < 2:
            return
        preview_polylines.append(pts)
        if pts[0] != pts[-1]:
            raw_lines.append(LineString(pts))
        elif len(pts) >= 4:
            poly = Polygon(pts)
            if poly.is_valid:
                closed_polys.append(poly)
                if dxftype == "CIRCLE" and abs(ent.dxf.extrusion.z) == 1:
                    cx, cy = to_mm(ent.ocs().to_wcs(ent.dxf.center))
                    native_circles[poly] = (cx, cy, radius * 2)
            else:
                review.add("已跳过无效的闭合轮廓，请核对零件完整性")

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
            "detected_scale_label": scale_label,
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

    # Keep native closed boundaries intact. Noding these together with stray
    # construction lines can split one plate into several fictitious parts.
    if raw_lines:
        # polygonize emits each enclosed face, including those inside holes.
        # Match endpoints first. Crossing a dimension must not split a profile.
        faces, cuts, dangles, invalid = polygonize_full(raw_lines)
        closed_polys.extend(Polygon(p.exterior) for p in faces.geoms if p.is_valid)
        if not (cuts.is_empty and dangles.is_empty and invalid.is_empty):
            review.add("图中存在未闭合或无效的线段，请核对外形和孔位")

    # A plate with several small holes can span the whole drawing, just like
    # a border. Filter named frame layers above, never drop a shell by size.
    region = crop_geom.buffer(0.5) if crop_geom is not None else None
    shells = [p for p in closed_polys if p.area >= 0.01 and (region is None or region.covers(p))]
    shells.sort(key=lambda p: p.area, reverse=True)
    tree = STRtree(shells)
    outer_polys: List[Polygon] = []
    children_map: Dict[int, List[Polygon]] = {}
    # Even nesting depths are solids, odd depths are holes. An area ratio
    # cannot distinguish coincident duplicates from closely spaced thin rings.
    solids: Dict[int, int] = {}
    accepted: set[int] = set()
    for idx, p in enumerate(shells):
        neighbors = [j for j in tree.query(p, predicate="intersects") if j in accepted]
        containers = [j for j in neighbors if shells[j].contains(p)]
        if any(shells[j].equals(p) for j in containers):
            continue
        accepted.add(idx)
        parent = max((j for j in containers if shells[j].contains_properly(p)), default=None)
        if len(containers) != len(neighbors) or (containers and parent != max(containers)):
            review.add("轮廓相交或相切，请核对切割边界")
        if len(containers) > 1:
            review.add("存在多层嵌套轮廓，请核对孔与独立零件")
        if parent in solids:
            children_map.setdefault(solids[parent], []).append(p)
        else:
            solids[idx] = len(outer_polys)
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
        scale_label=scale_label,
        native_circles=native_circles,
    )
    for part in parts:
        part["review_reasons"].extend(sorted(review))
        if not known_units:
            part["needs_calibration"] = True
            part["review_reasons"].append("图纸单位未定义或不受支持，请按已知尺寸校准")
    return {
        "filename": fname,
        "detected_scale_label": scale_label,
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


def _raster_ink_mask(gray: Image.Image) -> np.ndarray:
    """Separate ink from the page without sealing gaps across missing pixels."""
    arr = np.asarray(gray)
    background = float(np.median(np.concatenate([arr[0], arr[-1], arr[:, 0], arr[:, -1]])))
    if background >= 127:
        arr = np.asarray(ImageOps.invert(gray))
        background = 255 - background
    # Otsu's threshold belongs to the lower class. Including it can turn
    # gray paper into a solid plate, even if the only other pixel is dust.
    mask = arr > max(background + 12, _otsu_threshold(arr))

    # Pixel boxes touching at just one corner are disconnected in GEOS.
    # Join diagonal neighbours only, preserving actual breaks in open lines.
    left, right = mask[:-1, :-1], mask[:-1, 1:]
    below_left, below_right = mask[1:, :-1], mask[1:, 1:]
    add_right = left & below_right & ~right & ~below_left
    add_left = right & below_left & ~left & ~below_right
    right |= add_right
    left |= add_left
    return mask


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
        rx1 = int(min(orig_w, max(rx0 + 4, max(nx0, nx1) * orig_w)))
        ry0 = int(max(0, min(orig_h - 2, min(ny0, ny1) * orig_h)))
        ry1 = int(min(orig_h, max(ry0 + 4, max(ny0, ny1) * orig_h)))

    work_img = img.crop((rx0, ry0, rx1, ry1))
    cw, ch = work_img.size

    # Bound the number of pixels sent to GEOS without enlarging tiny crops.
    max_side = 800.0
    work_scale = min(1.0, max_side / max(cw, ch))
    sw = max(1, int(round(cw * work_scale)))
    sh = max(1, int(round(ch * work_scale)))
    small_gray = work_img.resize((sw, sh), Image.Resampling.BILINEAR).convert("L")

    fg_polys = _binary_mask_to_shapely_polygons(_raster_ink_mask(small_gray))
    min_area_px = max(80.0, sw * sh * 0.002)
    candidates: List[Tuple[Polygon, bool, List[Polygon]]] = []
    for p in fg_polys:
        if p.area < 20:
            continue
        minx, miny, maxx, maxy = p.bounds
        bw, bh = maxx - minx, maxy - miny
        # A crop boundary must not become a synthetic cutting edge.
        if minx <= 0 or miny <= 0 or maxx >= sw or maxy >= sh:
            continue
        # Skip full-page outer frame if not cropping
        if not crop_bbox_norm and bw > sw * 0.90 and bh > sh * 0.90 and len(p.interiors) >= 1:
            continue

        fill_density = p.area / max(1.0, bw * bh)
        interiors = [Polygon(ring) for ring in p.interiors]
        largest = max(interiors, key=lambda g: g.area, default=None)
        if largest is None and (fill_density < 0.35 or min(bw, bh) <= 6):
            # A sparse, open stroke or a single ruler line has no inside.
            continue
        outlined = largest is not None and fill_density < 0.35 and largest.area > p.area * 0.45
        if outlined:
            shell = largest
            holes = []
        else:
            shell = Polygon(p.exterior)
            holes = [h.simplify(1.0) for h in interiors if h.area >= 20]
        if shell.area >= 20:
            candidates.append((shell.simplify(1.0), outlined, holes))

    # An outlined plate can contain holes drawn with more ink than the
    # outer stroke. Sort by enclosed area and assign each component once.
    extracted_outers: List[Polygon] = []
    extracted_holes: Dict[int, List[Polygon]] = {}
    outlines: List[int] = []
    for shell, outlined, holes in sorted(candidates, key=lambda c: c[0].area, reverse=True):
        parent = next((i for i in outlines if extracted_outers[i].contains_properly(shell)), None)
        if parent is not None:
            extracted_holes[parent].append(shell)
        elif shell.area >= min_area_px and len(extracted_outers) < 6:
            idx = len(extracted_outers)
            extracted_outers.append(shell)
            extracted_holes[idx] = holes
            if outlined:
                outlines.append(idx)

    meta = _parse_metadata_from_text_and_filename("", filename)
    # Display-only estimate. Raster pixels do not establish the real scale.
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
        outer_polys=extracted_outers,
        children_map=extracted_holes,
        meta=meta,
        scale_to_mm=px_to_mm,
        y_is_up=False,
        to_norm_bbox=_img_bbox_norm,
        scale_label="图像轮廓矢量化 (请核对校准尺寸)",
    )
    for part in parts:
        part["needs_calibration"] = True
        part["review_reasons"].append("图片没有可靠比例，请按标注校准尺寸并核对轮廓和孔位")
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
    with open(dwg_path, "rb") as source:
        data = source.read()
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


def extract_parts_from_dwg(
    dwg_path: str,
    filename: Optional[str] = None,
    crop_bbox_norm: Optional[List[float]] = None,
    rotation: int = 0,
) -> Tuple[Dict[str, Any], bytes, str]:
    """
    Convert DWG to DXF, or display the embedded thumbnail for reference only.
    A thumbnail has neither a reliable scale nor the full drawing geometry.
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
                converted = subprocess.run(
                    [exe, in_dir, out_dir, "ACAD2018", "DXF", "0", "1", "*.dwg"],
                    timeout=30,
                    check=False,
                )
            else:
                converted = subprocess.run([exe, "-o", out_dxf, tmp_dwg], timeout=30, check=False)

            if converted.returncode == 0 and os.path.isfile(out_dxf):
                res, png = extract_parts_from_dxf(
                    out_dxf, filename=fname, crop_bbox_norm=crop_bbox_norm, rotation=rotation
                )
                res["detected_scale_label"] = "DWG→" + res["detected_scale_label"]
                for part in res["parts"]:
                    part["scale_label"] = res["detected_scale_label"]
                return res, png, f"DWG 矢量提取 {len(res['parts'])} 个零件"
        finally:
            shutil.rmtree(in_dir, ignore_errors=True)
            shutil.rmtree(out_dir, ignore_errors=True)

    # Fallback: extract embedded AutoCAD PNG thumbnail inside DWG binary
    thumb_png = _extract_embedded_dwg_png(dwg_path)
    if thumb_png:
        if rotation % 360:
            out = io.BytesIO()
            with Image.open(io.BytesIO(thumb_png)) as image:
                image.rotate(-rotation, expand=True).save(out, format="PNG")
            thumb_png = out.getvalue()
        reason = "未配置 DWG 转换器" if conv is None else "DWG 矢量转换失败"
        return {
            "filename": fname,
            "detected_scale_label": "DWG 仅预览（比例未知）",
            "preview_only": True,
            "parts": [],
        }, thumb_png, f"{reason}，缩略图不参与报价。请配置转换器或另存为 DXF 导入"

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
    native_circles: Optional[Dict[Polygon, Tuple[float, float, float]]] = None,
) -> List[Dict[str, Any]]:
    # DXF input has explicit circle entities and verified ring containment.
    # Raster contours still require approximate circle fitting and de-noising.
    is_dxf = native_circles is not None
    tolerance = 0.0 if is_dxf else 0.12
    parts: List[Dict[str, Any]] = []
    for idx, op in enumerate(outer_polys):
        minx, miny, maxx, maxy = op.bounds

        def to_local_mm(x: float, y: float) -> Tuple[float, float]:
            lx = (x - minx) * scale_to_mm
            ly = ((y - miny) if y_is_up else (maxy - y)) * scale_to_mm
            return (lx, ly)

        outer_coords = [to_local_mm(x, y) for x, y in list(op.exterior.coords)]
        outer_pts = _simplify_ring_coords(outer_coords, tol=tolerance)
        if len(outer_pts) < 3:
            continue

        holes_out: List[Dict[str, Any]] = []
        accepted: List[Polygon] = []
        kids = sorted(children_map.get(idx, []), key=lambda g: g.area, reverse=True)
        for hk in kids:
            if not is_dxf:
                if hk.area > op.area * 0.92:
                    continue
                if any(a.buffer(0.5).contains(hk.representative_point()) for a in accepted):
                    continue
                accepted.append(hk)
            hk_coords = [to_local_mm(x, y) for x, y in list(hk.exterior.coords)]
            if native_circles is None:
                circ = _detect_circle(Polygon(hk_coords), raster=True)
            elif hk in native_circles:
                x, y, diameter = native_circles[hk]
                circ = (*to_local_mm(x, y), diameter * scale_to_mm)
            else:
                circ = None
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
                h_pts = _simplify_ring_coords(hk_coords, tol=tolerance)
                if len(h_pts) >= 3:
                    holes_out.append({"id": hid, "type": "polygon", "points": h_pts})

        circular_outer = native_circles is not None and op in native_circles
        metrics = compute_part_metrics(outer_pts, holes_out, meta["thickness"], circular_outer)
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
                "review_reasons": list(meta.get("review_reasons", [])),
                "circular_outer": circular_outer,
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


def read_pdf_page(path, filename, page_index, rotation=0, crop_bbox_norm=None):
    result = extract_parts_from_pdf(path, filename, rotation, crop_bbox_norm, page_index)
    png = render_pdf_page_png(path, rotation=rotation, dpi=160, page_index=page_index)
    source = "矢量"
    if result["raster_fallback"]:
        result, _ = extract_parts_from_image_bytes(png, filename, crop_bbox_norm=crop_bbox_norm)
        source = "扫描件"
    count = len(result["parts"])
    note = f"{source}识别 {count} 个候选件" if count else "未检出闭合轮廓，请核对原图或手工新建"
    return result, png, note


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
            res, png_bytes, note = read_pdf_page(saved_src, display_name, p_idx)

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
                "parse_note": f"DXF 矢量提取 {len(res['parts'])} 个零件",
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
                "preview_only": res.get("preview_only", False),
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
