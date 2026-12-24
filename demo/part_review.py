"""Validate the actual geometry and refresh totals before processing a drawing."""
from collections import Counter
import math

from shapely.geometry import Point, Polygon
from shapely.errors import GEOSException

from pdf_extractor import compute_part_metrics, _make_circle_points


def _checked_geometry(part):
    outer = Polygon(part["outer"])
    if outer.is_empty or not outer.is_valid or outer.area <= 0:
        raise ValueError("外形无效或自交")
    # Use the true circle radius for clearance, including between polygon vertices.
    accepted = []
    holes = []
    for original in part.get("holes", []):
        hole = dict(original)
        if hole.get("type") == "circle":
            x, y, d = (float(hole[k]) for k in ("cx", "cy", "diameter"))
            if not all(map(math.isfinite, (x, y, d))) or d <= 0:
                raise ValueError("圆孔参数无效")
            shape, radius = Point(x, y), d / 2
            hole["points"] = _make_circle_points(x, y, d)
        else:
            shape, radius = Polygon(hole["points"]), 0
            if shape.is_empty or not shape.is_valid or shape.area <= 0:
                raise ValueError("异形孔无效或自交")
        if not outer.contains_properly(shape) or outer.boundary.distance(shape) <= radius:
            raise ValueError("孔超出外轮廓或与外边相切")
        if any(shape.distance(prev) <= radius + r for prev, r in accepted):
            raise ValueError("孔相交、相切或重复")
        accepted.append((shape, radius))
        holes.append(hole)
    return holes


def reviewed_parts(parts):
    active = []
    seen = set()
    for part in parts:
        if part.get("status") == "ignored" or not part.get("include_in_nesting", True):
            continue
        name = part.get("name") or "未命名零件"
        if "DWG 内嵌预览" in part.get("scale_label", ""):
            raise ValueError(f"「{name}」来自旧版 DWG 缩略图，请忽略并重新导入矢量图")
        if part.get("needs_calibration"):
            raise ValueError(f"请先校准「{name}」的尺寸")
        if part.get("status") != "confirmed":
            raise ValueError(f"请先核对并确认「{name}」或取消勾选")
        if not part.get("id") or part["id"] in seen:
            raise ValueError(f"「{name}」零件编号重复或缺失")
        seen.add(part["id"])
        try:
            thickness, qty = float(part["thickness"]), float(part["quantity"])
            material = (part.get("material") or "").strip()
            if not material or not math.isfinite(thickness) or thickness <= 0 or not qty.is_integer() or qty <= 0:
                raise ValueError("需要有效材质、正板厚和正整数件数")
            holes = _checked_geometry(part)
            metrics = compute_part_metrics(part["outer"], holes, thickness, part.get("circular_outer", False))
            if part.get("circular_outer"):
                r = metrics["width_mm"] / 2
                if len(part["outer"]) < 12 or any(
                    abs(math.hypot(x-r, y-r) - r) > .02 for x, y in part["outer"]
                ):
                    raise ValueError("圆形外轮廓与尺寸不符")
        except (ValueError, KeyError, TypeError, GEOSException) as exc:
            raise ValueError(f"请核对「{name}」的工艺参数与轮廓，{exc}") from exc
        active.append({**part, "material": material, "quantity": int(qty),
                       "thickness": thickness, "holes": holes, **metrics})
    if not active:
        raise ValueError("请先勾选并确认需要处理的零件")
    return active


def check_placements(parts, groups, *, single_group=False):
    """Do not allocate an old layout to changed or excluded parts."""
    by_id = {p["id"]: p for p in parts}
    placed = Counter()
    for group in groups:
        for sheet in group.get("sheets", []):
            for placement in sheet.get("placements", []):
                p = by_id.get(placement.get("part_id"))
                if (not p or group.get("material") != p["material"]
                        or group.get("thickness") != p["thickness"]):
                    raise ValueError("排版与当前零件、材质或板厚不符，请重新排版")
                placed[p["id"]] += 1
    expected = {p["id"]: p["quantity"] for p in parts if not single_group or
                (p["material"], p["thickness"]) == (groups[0].get("material"), groups[0].get("thickness"))}
    if not placed or placed != expected:
        raise ValueError("排版件数与勾选件数不符，请检查漏排、补放或重复后重新排版")
