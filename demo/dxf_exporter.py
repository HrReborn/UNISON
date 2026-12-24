from __future__ import annotations

import io
import math
from typing import Any, Dict, List, Tuple

import ezdxf


def _rotate_translate_pt(
    lx: float,
    ly: float,
    lcx: float,
    lcy: float,
    cx: float,
    cy: float,
    angle_deg: float,
) -> Tuple[float, float]:
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    dx = lx - lcx
    dy = ly - lcy
    wx = cx + dx * cos_a - dy * sin_a
    wy = cy + dx * sin_a + dy * cos_a
    return (round(wx, 3), round(wy, 3))


def export_single_part_dxf(part: Dict[str, Any]) -> bytes:
    """Export a single confirmed/edited CAD part to AutoCAD R2010 DXF (1:1 mm)."""
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()

    doc.layers.add("OUTER", color=3)       # Green
    doc.layers.add("HOLES", color=4)       # Cyan
    doc.layers.add("ANNOTATIONS", color=2) # Yellow

    outer = part.get("outer") or []
    if part.get("circular_outer") and part.get("width_mm"):
        radius = float(part["width_mm"]) * .5
        msp.add_circle((radius, radius), radius, dxfattribs={"layer": "OUTER"})
    elif len(outer) >= 3:
        msp.add_lwpolyline(
            [(float(p[0]), float(p[1])) for p in outer],
            close=True,
            dxfattribs={"layer": "OUTER"},
        )

    for h in part.get("holes", []):
        if h.get("type") == "circle" and h.get("diameter"):
            msp.add_circle(
                (float(h["cx"]), float(h["cy"])),
                radius=float(h["diameter"]) * 0.5,
                dxfattribs={"layer": "HOLES"},
            )
        else:
            pts = h.get("points") or []
            if len(pts) >= 3:
                msp.add_lwpolyline(
                    [(float(p[0]), float(p[1])) for p in pts],
                    close=True,
                    dxfattribs={"layer": "HOLES"},
                )

    w = float(part.get("width_mm") or 0)
    h_mm = float(part.get("height_mm") or 0)
    info = f"{part.get('name', 'PART')} | {part.get('material', '')} T={part.get('thickness', '')}mm | {w:.1f}x{h_mm:.1f}mm | QTY={part.get('quantity', 1)}"
    txt_h = max(3.5, min(18.0, max(w, h_mm) * 0.04))
    msp.add_text(
        info,
        dxfattribs={
            "layer": "ANNOTATIONS",
            "height": txt_h,
            "insert": (0.0, -txt_h * 2.2),
        },
    )

    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8")


def export_nested_sheets_dxf(
    group: Dict[str, Any],
    parts_by_id: Dict[str, Dict[str, Any]],
) -> bytes:
    """Export nested steel sheets (including all manual drag/rotate adjustments) to AutoCAD R2010 DXF."""
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()

    doc.layers.add("SHEET_BORDER", color=7)
    doc.layers.add("SAFE_MARGIN", color=8)
    doc.layers.add("PARTS_OUTER", color=3)
    doc.layers.add("PARTS_HOLES", color=4)
    doc.layers.add("LABELS", color=2)

    sw = float(group.get("sheet_width", 6000.0))
    sh = float(group.get("sheet_height", 1500.0))
    margin = float(group.get("margin", 10.0))
    gap_y = sh + 350.0

    for s_idx, sheet in enumerate(group.get("sheets", [])):
        y_base = -s_idx * gap_y
        # Sheet outer rectangle
        msp.add_lwpolyline(
            [(0, y_base), (sw, y_base), (sw, y_base + sh), (0, y_base + sh)],
            close=True,
            dxfattribs={"layer": "SHEET_BORDER"},
        )
        if margin > 0:
            msp.add_lwpolyline(
                [
                    (margin, y_base + margin),
                    (sw - margin, y_base + margin),
                    (sw - margin, y_base + sh - margin),
                    (margin, y_base + sh - margin),
                ],
                close=True,
                dxfattribs={"layer": "SAFE_MARGIN"},
            )

        msp.add_text(
            f"Sheet #{sheet.get('sheet_index', s_idx + 1)} | {group.get('material', '')} T={group.get('thickness', '')}mm | {sw:.0f}x{sh:.0f}mm | Count={len(sheet.get('placements', []))}",
            dxfattribs={
                "layer": "LABELS",
                "height": 36.0,
                "insert": (0.0, y_base + sh + 45.0),
            },
        )

        for pl in sheet.get("placements", []):
            part = parts_by_id.get(pl["part_id"])
            if not part:
                continue
            lcx = float(part["width_mm"]) * 0.5
            lcy = float(part["height_mm"]) * 0.5
            cx = float(pl["cx"])
            cy = float(pl["cy"])
            ang = float(pl.get("angle", 0.0))

            outer_world = [
                _rotate_translate_pt(float(p[0]), float(p[1]), lcx, lcy, cx, cy + y_base, ang)
                for p in part.get("outer", [])
            ]
            if part.get("circular_outer"):
                msp.add_circle((cx, cy + y_base), lcx, dxfattribs={"layer": "PARTS_OUTER"})
            elif len(outer_world) >= 3:
                msp.add_lwpolyline(
                    outer_world,
                    close=True,
                    dxfattribs={"layer": "PARTS_OUTER"},
                )

            for h in part.get("holes", []):
                if h.get("type") == "circle" and h.get("diameter"):
                    hcx, hcy = _rotate_translate_pt(
                        float(h["cx"]), float(h["cy"]), lcx, lcy, cx, cy + y_base, ang
                    )
                    msp.add_circle(
                        (hcx, hcy),
                        radius=float(h["diameter"]) * 0.5,
                        dxfattribs={"layer": "PARTS_HOLES"},
                    )
                else:
                    hpts = [
                        _rotate_translate_pt(float(p[0]), float(p[1]), lcx, lcy, cx, cy + y_base, ang)
                        for p in h.get("points", [])
                    ]
                    if len(hpts) >= 3:
                        msp.add_lwpolyline(
                            hpts,
                            close=True,
                            dxfattribs={"layer": "PARTS_HOLES"},
                        )

    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8")
