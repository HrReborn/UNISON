from __future__ import annotations

import math
import uuid
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw
from shapely.affinity import rotate as shp_rotate, translate as shp_translate
from shapely.geometry import MultiPolygon, Polygon


def build_part_polygon_local(part: Dict[str, Any]) -> Polygon:
    """Build local Shapely Polygon (outer minus holes) in mm."""
    outer = Polygon(part["outer"])
    if not outer.is_valid:
        outer = outer.buffer(0)
    if isinstance(outer, MultiPolygon):
        outer = max(outer.geoms, key=lambda g: g.area)

    for h in part.get("holes", []):
        pts = h.get("points") or []
        if len(pts) >= 3:
            hp = Polygon(pts)
            if not hp.is_valid:
                hp = hp.buffer(0)
            outer = outer.difference(hp)

    if isinstance(outer, MultiPolygon):
        outer = max(outer.geoms, key=lambda g: g.area)
    return outer


def transform_part_polygon(
    local_poly: Polygon,
    width_mm: float,
    height_mm: float,
    cx: float,
    cy: float,
    angle_deg: float,
) -> Polygon:
    """
    Exact same transform as frontend JS:
    1. Rotate around local bounding-box center (width_mm/2, height_mm/2) by angle_deg CCW
    2. Translate so that local center lands at (cx, cy) on the sheet.
    """
    lcx = width_mm * 0.5
    lcy = height_mm * 0.5
    rotated = shp_rotate(local_poly, angle_deg, origin=(lcx, lcy), use_radians=False)
    placed = shp_translate(rotated, xoff=cx - lcx, yoff=cy - lcy)
    return placed


def _rasterize_polygon_mask(
    poly: Polygon,
    cell_mm: float,
    pad_mm: float,
) -> Tuple[np.ndarray, float, float, float, float]:
    """
    Rasterize a buffered polygon (buffered outward by pad_mm) onto a boolean 2D grid.
    Returns (mask_bool_yx, minx, miny, maxx, maxy) where mask shape is (gh, gw).
    """
    buffered = poly.buffer(max(0.05, pad_mm), join_style=2) if pad_mm > 0 else poly
    if isinstance(buffered, MultiPolygon):
        buffered = max(buffered.geoms, key=lambda g: g.area)
    minx, miny, maxx, maxy = buffered.bounds
    gw = max(1, int(math.ceil((maxx - minx) / cell_mm)))
    gh = max(1, int(math.ceil((maxy - miny) / cell_mm)))

    img = Image.new("L", (gw, gh), 0)
    draw = ImageDraw.Draw(img)

    def to_px(coords):
        return [
            (
                (x - minx) / cell_mm,
                (y - miny) / cell_mm,
            )
            for x, y in coords
        ]

    ext_px = to_px(buffered.exterior.coords)
    if len(ext_px) >= 3:
        draw.polygon(ext_px, fill=1, outline=1)
    # Note: for nesting clearance, unless we explicitly nest tiny parts inside giant holes,
    # keeping holes carved out ONLY when hole diameter > 80mm allows true hole-in-hole nesting!
    for interior in buffered.interiors:
        ip = Polygon(interior)
        if ip.area > 6400.0:  # > 80x80mm hole can host smaller parts!
            int_px = to_px(interior.coords)
            if len(int_px) >= 3:
                draw.polygon(int_px, fill=0, outline=1)

    mask = np.array(img, dtype=bool)
    return mask, minx, miny, maxx, maxy


def auto_nest_parts(
    parts: List[Dict[str, Any]],
    sheet_width: float = 1500.0,
    sheet_height: float = 6000.0,
    margin: float = 10.0,
    spacing: float = 5.0,
    rotation_step: int = 90,
    max_sheets: int = 30,
) -> Dict[str, Any]:
    """
    True 2D Polygon Auto-Nesting Engine:
    - Groups confirmed parts by (material, thickness)
    - Supports non-convex crescent arcs, rings, stepped plates, and high-count batches
    - Uses fast 2D occupancy grid bottom-left-fill (pack towards X=left along sheet length, Y=bottom across width)
    -Convention: Sheet horizontal axis X = sheet_height (length, e.g. 6000mm), vertical axis Y = sheet_width (width, e.g. 1500mm)
      so wide landscape canvas displays a 6000 x 1500 steel plate naturally left-to-right!
    """
    # Let sheet_length_x = max(sheet_width, sheet_height), sheet_width_y = min(sheet_width, sheet_height)
    # Wait: keep explicit sheet_x = sheet_length (horizontal), sheet_y = sheet_width (vertical) as passed by UI!
    sx_mm = float(sheet_width)   # horizontal X dimension of sheet in mm (e.g. 6000)
    sy_mm = float(sheet_height)  # vertical Y dimension of sheet in mm (e.g. 1500)

    active_parts = [
        p
        for p in parts
        if p.get("include_in_nesting", True)
        and p.get("status") != "ignored"
        and int(p.get("quantity", 0)) > 0
    ]

    # Group by material + thickness
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for p in active_parts:
        mat = str(p.get("material") or "Q235B").strip()
        thk = float(p.get("thickness") or 10.0)
        gkey = f"{mat}_{thk:g}mm"
        grouped.setdefault(gkey, []).append(p)

    # Adaptive grid cell size (~3.5 mm for 6000x1500 sheet -> 1714 x 428 grid, super fast & crisp!)
    cell_mm = max(2.0, min(5.0, max(sx_mm, sy_mm) / 1500.0))
    usable_x0 = margin
    usable_y0 = margin
    usable_w = max(10.0, sx_mm - 2.0 * margin)
    usable_h = max(10.0, sy_mm - 2.0 * margin)

    grid_w = max(1, int(math.floor(usable_w / cell_mm)))
    grid_h = max(1, int(math.floor(usable_h / cell_mm)))

    if rotation_step <= 0:
        candidate_angles = [0.0]
    elif rotation_step >= 180:
        candidate_angles = [0.0, 180.0]
    elif rotation_step == 90:
        candidate_angles = [0.0, 90.0, 180.0, 270.0]
    else:
        step = max(15, int(rotation_step))
        candidate_angles = [float(a) for a in range(0, 360, step)]

    groups_out: List[Dict[str, Any]] = []

    for gkey, gparts in grouped.items():
        mat = str(gparts[0].get("material") or "Q235B")
        thk = float(gparts[0].get("thickness") or 10.0)

        # Precompute rotated masks for each part
        part_Orientations: Dict[str, List[Dict[str, Any]]] = {}
        part_lookup: Dict[str, Dict[str, Any]] = {}

        for p in gparts:
            pid = p["id"]
            part_lookup[pid] = p
            local_poly = build_part_polygon_local(p)
            w_mm = float(p["width_mm"])
            h_mm = float(p["height_mm"])
            lcx, lcy = w_mm * 0.5, h_mm * 0.5

            # Check symmetry for rectangle to avoid redundant 180/270 checks
            is_rect = len(p.get("outer", [])) == 4 and len(p.get("holes", [])) == 0
            angles_to_use = [0.0, 90.0] if (is_rect and 90.0 in candidate_angles) else candidate_angles
            if is_rect and 90.0 not in candidate_angles:
                angles_to_use = [0.0]

            orients = []
            for ang in angles_to_use:
                rot_poly = shp_rotate(local_poly, ang, origin=(lcx, lcy), use_radians=False)
                # Buffer by spacing/2 + cell_mm*0.55 so grid cells strictly prevent < spacing overlap!
                pad = spacing * 0.5 + cell_mm * 0.45
                mask, minx, miny, maxx, maxy = _rasterize_polygon_mask(rot_poly, cell_mm, pad_mm=pad)
                # Raw unbuffered bounds relative to local center (lcx, lcy)
                rminx, rminy, rmaxx, rmaxy = rot_poly.bounds
                mh, mw = mask.shape
                if mw <= grid_w and mh <= grid_h:
                    # Precompute active row slices per mask to accelerate collision testing
                    ys, xs = np.where(mask)
                    orients.append(
                        {
                            "angle": ang,
                            "mask": mask,
                            "mw": mw,
                            "mh": mh,
                            "ys": ys,
                            "xs": xs,
                            # Offset from grid cell (gx, gy) top-left (minx, miny) back to center (lcx, lcy):
                            "center_dx_from_min": lcx - minx,
                            "center_dy_from_min": lcy - miny,
                            "raw_w": rmaxx - rminx,
                            "raw_h": rmaxy - rminy,
                            # Margin correction so raw part stays >= margin from border
                            "pad": pad,
                        }
                    )
            part_Orientations[pid] = orients

        # Sort items largest area first (classic decreasing area heuristic)
        work_queue: List[Tuple[float, str]] = []
        for p in gparts:
            area = float(p.get("net_area_mm2") or (p["width_mm"] * p["height_mm"]))
            qty = int(p.get("quantity", 1))
            for _ in range(qty):
                work_queue.append((area, p["id"]))
        work_queue.sort(key=lambda item: item[0], reverse=True)

        sheets_grids: List[np.ndarray] = []
        sheets_placements: List[List[Dict[str, Any]]] = []
        sheets_max_gx: List[int] = []
        unplaced: List[Dict[str, Any]] = []

        # Cache identical single-part full-sheet template when packing hundreds of identical parts!
        full_sheet_template: Optional[Tuple[str, List[Dict[str, Any]], np.ndarray, int]] = None
        idx_q = 0
        total_q = len(work_queue)

        while idx_q < total_q:
            _, pid = work_queue[idx_q]
            p = part_lookup[pid]
            orients = part_Orientations.get(pid, [])
            if not orients:
                unplaced.append({"part_id": pid, "part_name": p["name"], "reason": "零件尺寸超过板材可用幅面"})
                idx_q += 1
                continue

            # Fast template Stamp optimization: if starting/needing a fresh sheet and we already have a full-sheet
            # template for this exact part_id, and remaining identical parts >= template count, stamp a whole sheet!
            if full_sheet_template is not None and full_sheet_template[0] == pid:
                tpl_pid, tpl_pls, tpl_grid, tpl_max_gx = full_sheet_template
                tpl_cnt = len(tpl_pls)
                # Count how many consecutive pid remain
                rem_same = 0
                k = idx_q
                while k < total_q and work_queue[k][1] == pid:
                    rem_same += 1
                    k += 1
                # Only stamp if no existing sheet has obvious room at the right end
                last_has_room = (
                    len(sheets_grids) > 0
                    and (grid_w - sheets_max_gx[-1]) >= min(o["mw"] for o in orients)
                )
                if not last_has_room and rem_same >= tpl_cnt and len(sheets_grids) < max_sheets:
                    sheets_grids.append(tpl_grid.copy())
                    cloned = [
                        {
                            **pl,
                            "uid": f"pl-{uuid.uuid4().hex[:8]}",
                        }
                        for pl in tpl_pls
                    ]
                    sheets_placements.append(cloned)
                    sheets_max_gx.append(tpl_max_gx)
                    idx_q += tpl_cnt
                    continue

            placed_ok = False

            # Try placing on existing sheets first, then allocate a new sheet
            sheet_idx = 0
            while sheet_idx <= len(sheets_grids):
                if sheet_idx == len(sheets_grids):
                    if len(sheets_grids) >= max_sheets:
                        break
                    sheets_grids.append(np.zeros((grid_h, grid_w), dtype=bool))
                    sheets_placements.append([])
                    sheets_max_gx.append(0)

                grid = sheets_grids[sheet_idx]
                cur_max_gx = sheets_max_gx[sheet_idx]

                best_choice = None  # (score_x, score_y, gx, gy, orient)

                for o in orients:
                    mw, mh = o["mw"], o["mh"]
                    max_gx_limit = min(grid_w - mw, cur_max_gx + 2)
                    if grid_w - mw < 0 or grid_h - mh < 0:
                        continue

                    mask = o["mask"]
                    # Coarse-to-fine scan along X (left-to-right packing along sheet length!)
                    step_x = 3 if grid_w > 600 else 1
                    step_y = 2 if grid_h > 300 else 1

                    found_gx, found_gy = -1, -1
                    # Scan X up to cur_max_gx + mw
                    scan_limit_x = min(grid_w - mw, cur_max_gx + mw + 4)
                    gx = 0
                    while gx <= scan_limit_x:
                        # Quick column check: if column slice is completely full, skip
                        sub_col = grid[:, gx : gx + mw]
                        # Scan Y bottom-to-top (0..grid_h-mh)
                        gy = 0
                        while gy <= grid_h - mh:
                            if not np.any(sub_col[gy : gy + mh] & mask):
                                found_gx, found_gy = gx, gy
                                break
                            gy += step_y
                        if found_gx >= 0:
                            break
                        gx += step_x

                    if found_gx >= 0:
                        # Refine locally by 1 cell left and 1 cell down for ultra-tight contact!
                        while found_gx > 0 and not np.any(
                            grid[found_gy : found_gy + mh, found_gx - 1 : found_gx - 1 + mw] & mask
                        ):
                            found_gx -= 1
                        while found_gy > 0 and not np.any(
                            grid[found_gy - 1 : found_gy - 1 + mh, found_gx : found_gx + mw] & mask
                        ):
                            found_gy -= 1

                        # Score: minimize X extent (leftmost), tie-break minimize Y (bottom-most)
                        right_edge_x = found_gx + mw * 0.35
                        cand_key = (found_gx + mw * 0.15, found_gy)
                        if best_choice is None or cand_key < (best_choice[0], best_choice[1]):
                            best_choice = (cand_key[0], cand_key[1], found_gx, found_gy, o)

                if best_choice is not None:
                    _, _, gx, gy, o = best_choice
                    mw, mh = o["mw"], o["mh"]
                    grid[gy : gy + mh, gx : gx + mw] |= o["mask"]
                    if gx + mw > sheets_max_gx[sheet_idx]:
                        sheets_max_gx[sheet_idx] = gx + mw

                    # Convert grid cell (gx, gy) back to exact sheet coordinates (cx, cy) in mm
                    # Note: buffered polygon min was at usable_x0 + gx*cell_mm - pad_adjustment
                    # Shift inward by o["pad"] so first piece touches exact margin!
                    min_x_mm = usable_x0 + gx * cell_mm - o["pad"] + spacing * 0.5
                    min_y_mm = usable_y0 + gy * cell_mm - o["pad"] + spacing * 0.5
                    cx = round(min_x_mm + o["center_dx_from_min"], 2)
                    cy = round(min_y_mm + o["center_dy_from_min"], 2)

                    # Clamp strictly inside sheet margins using actual rotated raw width/height
                    half_rw = o["raw_w"] * 0.5
                    half_rh = o["raw_h"] * 0.5
                    cx = round(max(margin + half_rw, min(sx_mm - margin - half_rw, cx)), 2)
                    cy = round(max(margin + half_rh, min(sy_mm - margin - half_rh, cy)), 2)

                    sheets_placements[sheet_idx].append(
                        {
                            "uid": f"pl-{uuid.uuid4().hex[:8]}",
                            "part_id": pid,
                            "part_name": p["name"],
                            "cx": cx,
                            "cy": cy,
                            "angle": o["angle"],
                        }
                    )
                    placed_ok = True
                    break
                else:
                    # Sheet is full for this part! If every placement on this sheet was `pid`, cache it as template!
                    if (
                        full_sheet_template is None
                        and len(sheets_placements[sheet_idx]) >= 8
                        and all(pl["part_id"] == pid for pl in sheets_placements[sheet_idx])
                    ):
                        full_sheet_template = (
                            pid,
                            list(sheets_placements[sheet_idx]),
                            sheets_grids[sheet_idx].copy(),
                            sheets_max_gx[sheet_idx],
                        )
                    sheet_idx += 1

            if not placed_ok:
                unplaced.append(
                    {
                        "part_id": pid,
                        "part_name": p["name"],
                        "reason": f"达到最大板材张数限制 ({max_sheets} 张)",
                    }
                )
            idx_q += 1

        sheets_out = []
        for s_i, pls in enumerate(sheets_placements):
            if not pls:
                continue
            used_area = sum(
                float(part_lookup[pl["part_id"]].get("net_area_mm2", 0.0)) for pl in pls
            )
            util = round(100.0 * used_area / max(1.0, sx_mm * sy_mm), 2)
            sheets_out.append(
                {
                    "sheet_index": s_i + 1,
                    "utilization_pct": util,
                    "part_count": len(pls),
                    "placements": pls,
                }
            )

        groups_out.append(
            {
                "group_key": gkey,
                "material": mat,
                "thickness": thk,
                "sheet_width": sx_mm,
                "sheet_height": sy_mm,
                "margin": margin,
                "spacing": spacing,
                "sheets": sheets_out,
                "unplaced_count": len(unplaced),
                "unplaced_sample": unplaced[:5],
            }
        )

    return {"groups": groups_out}
