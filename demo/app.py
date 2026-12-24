from __future__ import annotations

import datetime
import glob
import os
import shutil
import sys
import tempfile
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from cad_importers import (
    SUPPORTED_EXTENSIONS,
    expand_zip_files,
    extract_parts_from_dwg,
    extract_parts_from_dxf,
    extract_parts_from_image_bytes,
    find_dwg_converter,
    parse_single_drawing_file,
    read_pdf_page,
)
from database import (
    amount_to_rmb_upper,
    convert_quotation_to_contract,
    delete_contract,
    delete_equipment_item,
    delete_quotation,
    delete_quote_template,
    delete_task_record,
    get_contract,
    get_persistent_data_dir,
    get_quotation,
    get_setting,
    get_task_record,
    init_db,
    list_contracts,
    list_equipment_catalog,
    list_equipment_presets,
    list_quotations,
    list_quote_templates,
    list_task_records,
    save_contract,
    save_equipment_item,
    save_equipment_preset,
    save_quotation,
    save_quote_template,
    save_task_record,
    set_setting,
)
from dxf_exporter import export_nested_sheets_dxf, export_single_part_dxf
from excel_exporter import (
    export_contract_xlsx,
    export_nesting_bom_xlsx,
    export_quotation_xlsx,
)
from nester import auto_nest_parts
from part_review import check_placements, reviewed_parts
from pdf_extractor import compute_part_metrics

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
STATIC_DIR = os.path.join(BUNDLE_DIR, "static")
FILES_ARCHIVE_DIR = os.path.join(get_persistent_data_dir(), "files")
os.makedirs(FILES_ARCHIVE_DIR, exist_ok=True)


def _resolve_sample_dir() -> str:
    exe_dir = (
        os.path.dirname(os.path.abspath(sys.executable))
        if getattr(sys, "frozen", False)
        else BASE_DIR
    )
    candidates = [
        os.path.abspath(os.path.join(exe_dir, "图纸")),
        os.path.abspath(os.path.join(exe_dir, "..", "图纸")),
        os.path.abspath(os.path.join(exe_dir, "..", "..", "图纸")),
        os.path.abspath(os.path.join(BASE_DIR, "..", "图纸")),
    ]
    for c in candidates:
        if os.path.isdir(c):
            return c
    return candidates[-1]


SAMPLE_DIR = _resolve_sample_dir()
STEEL_DENSITY = 7.85

init_db()

app = FastAPI(title="UNISON CAD 多格式识图 · 自动套料 · 报价合同一体化系统")

# Active sessions cache (backed by persistent files in FILES_ARCHIVE_DIR & tasks table)
SESSIONS: Dict[str, Dict[str, Any]] = {}


# -------------------- Request Schemas --------------------
class LoadSamplesBatchRequest(BaseModel):
    filenames: List[str]
    session_id: Optional[str] = None
    title: Optional[str] = None
    customer_name: Optional[str] = None


class RotateFileRequest(BaseModel):
    delta_deg: int = 90


class RegionExtractRequest(BaseModel):
    crop_bbox: List[float]


class RecalcMetricsRequest(BaseModel):
    outer: List[List[float]]
    holes: List[Dict[str, Any]]
    thickness: float = 10.0


class NestRequest(BaseModel):
    parts: List[Dict[str, Any]]
    sheet_width: float = 6000.0
    sheet_height: float = 1500.0
    margin: float = 10.0
    spacing: float = 5.0
    rotation_step: int = 90
    max_sheets: int = 30


class ExportPartDxfRequest(BaseModel):
    part: Dict[str, Any]


class ExportSheetDxfRequest(BaseModel):
    group: Dict[str, Any]
    parts: List[Dict[str, Any]]


class ExportNestingXlsxRequest(BaseModel):
    task_title: str = "钢板套料任务"
    parts: List[Dict[str, Any]]
    groups: List[Dict[str, Any]]


class GenerateQuoteFromNestingRequest(BaseModel):
    task_id: Optional[str] = ""
    task_title: Optional[str] = ""
    customer_name: Optional[str] = ""
    project_name: Optional[str] = ""
    template_id: Optional[str] = ""
    equipment_preset_id: Optional[str] = ""
    parts: List[Dict[str, Any]]
    groups: List[Dict[str, Any]]


class SettingsUpdateRequest(BaseModel):
    oda_converter_path: Optional[str] = None


# -------------------- Session Helpers --------------------
def _ensure_session(session_id: Optional[str] = None) -> Dict[str, Any]:
    if session_id and session_id in SESSIONS:
        return SESSIONS[session_id]
    # Check if session_id corresponds to a saved task in DB
    if session_id:
        saved = get_task_record(session_id)
        if saved:
            s = {
                "session_id": saved["id"],
                "task_no": saved["task_no"],
                "title": saved["title"],
                "customer_name": saved["customer_name"],
                "files": saved["files"],
                "parts": saved["parts"],
                "nesting": saved["nesting"],
            }
            SESSIONS[saved["id"]] = s
            return s

    sid = f"task-{uuid.uuid4().hex[:10]}"
    s = {
        "session_id": sid,
        "task_no": "",
        "title": f"出图套料任务 {datetime.datetime.now().strftime('%m-%d %H:%M')}",
        "customer_name": "",
        "files": [],
        "parts": [],
        "nesting": {},
    }
    SESSIONS[sid] = s
    return s


def _serialize_session(s: Dict[str, Any]) -> Dict[str, Any]:
    sid = s["session_id"]
    files_public = []
    for f in s["files"]:
        fid = f["file_id"]
        rot = f.get("rotation", 0)
        files_public.append(
            {
                "file_id": fid,
                "filename": f["filename"],
                "file_type": f["file_type"],
                "preview_only": f.get("preview_only", False),
                "page_index": f.get("page_index", 0),
                "rotation": rot,
                "detected_scale_label": f.get("detected_scale_label", "1:1"),
                "parse_note": f.get("parse_note", ""),
                "preview_url": f"/api/session/{sid}/file/{fid}/preview?rotation={rot}",
                "part_count": sum(1 for p in s["parts"] if p.get("source_file_id") == fid),
            }
        )
    return {
        "session_id": sid,
        "task_no": s.get("task_no", ""),
        "title": s.get("title", ""),
        "customer_name": s.get("customer_name", ""),
        "files": files_public,
        "parts": s["parts"],
        "nesting": s.get("nesting", {}),
    }


def _ingest_files_into_session(
    s: Dict[str, Any],
    file_tuples: List[tuple],  # [(local_path, original_name), ...]
) -> None:
    session_dir = os.path.join(FILES_ARCHIVE_DIR, s["session_id"])
    os.makedirs(session_dir, exist_ok=True)

    expanded: List[tuple] = []
    tmp_zip_dir = tempfile.mkdtemp(prefix="cad_zip_")
    try:
        for fpath, fname in file_tuples:
            ext = os.path.splitext(fname)[1].lower()
            if ext == ".zip":
                expanded.extend(expand_zip_files(fpath, tmp_zip_dir))
            elif ext in SUPPORTED_EXTENSIONS:
                expanded.append((fpath, fname))

        for fpath, fname in expanded:
            entries = parse_single_drawing_file(fpath, fname, session_dir)
            for ent in entries:
                entry_parts = ent.pop("parts", [])
                s["files"].append(ent)
                s["parts"].extend(entry_parts)
                s["nesting"] = {}
    finally:
        shutil.rmtree(tmp_zip_dir, ignore_errors=True)

    if s["files"] and s["title"].startswith("出图套料任务"):
        first_stem = os.path.splitext(s["files"][0]["filename"])[0]
        if len(s["files"]) == 1:
            s["title"] = first_stem
        else:
            s["title"] = f"{first_stem} 等 {len(s['files'])} 份图纸"


# =========================================================================
# Module 1 & 2: Multi-Format Batch Import, Preview, Rotate & Box-Extract
# =========================================================================

@app.get("/api/samples")
def list_samples() -> Dict[str, Any]:
    samples = []
    if os.path.isdir(SAMPLE_DIR):
        for p in sorted(glob.glob(os.path.join(SAMPLE_DIR, "*"))):
            if not os.path.isfile(p):
                continue
            ext = os.path.splitext(p)[1].lower()
            if ext in SUPPORTED_EXTENSIONS:
                samples.append(
                    {
                        "filename": os.path.basename(p),
                        "file_type": ext.lstrip(".").upper(),
                        "size_kb": round(os.path.getsize(p) / 1024.0, 1),
                    }
                )
    dwg_conv = find_dwg_converter()
    return {
        "samples": samples,
        "dwg_converter_ready": dwg_conv is not None,
        "dwg_converter_info": dwg_conv[1] if dwg_conv else "",
    }


@app.post("/api/upload-batch")
async def upload_batch(
    files: List[UploadFile] = File(...),
    session_id: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    customer_name: Optional[str] = Form(None),
) -> Dict[str, Any]:
    s = _ensure_session(session_id if session_id else None)
    if title and title.strip():
        s["title"] = title.strip()
    if customer_name and customer_name.strip():
        s["customer_name"] = customer_name.strip()
    tmp_dir = tempfile.mkdtemp(prefix="cad_up_")
    saved_pairs = []
    try:
        for uf in files:
            fname = uf.filename or "drawing.pdf"
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue
            tp = os.path.join(tmp_dir, f"{uuid.uuid4().hex[:6]}_{os.path.basename(fname)}")
            with open(tp, "wb") as out:
                out.write(await uf.read())
            saved_pairs.append((tp, fname))

        if not saved_pairs:
            raise HTTPException(status_code=400, detail="未检测到受支持的图纸格式 (支持 PDF/DXF/DWG/PNG/JPG/ZIP)")

        _ingest_files_into_session(s, saved_pairs)
        return _serialize_session(s)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.post("/api/load-samples-batch")
def load_samples_batch(req: LoadSamplesBatchRequest) -> Dict[str, Any]:
    s = _ensure_session(req.session_id)
    if req.title and req.title.strip():
        s["title"] = req.title.strip()
    if req.customer_name and req.customer_name.strip():
        s["customer_name"] = req.customer_name.strip()
    pairs = []
    for fn in req.filenames:
        p = os.path.join(SAMPLE_DIR, os.path.basename(fn))
        if os.path.isfile(p):
            pairs.append((p, os.path.basename(p)))
    if not pairs:
        raise HTTPException(status_code=404, detail="未找到所选样本图纸")
    _ingest_files_into_session(s, pairs)
    return _serialize_session(s)


@app.get("/api/session/{sid}/file/{fid}/preview")
def get_file_preview(sid: str, fid: str, rotation: int = Query(0)) -> Response:
    s = _ensure_session(sid)
    f_ent = next((x for x in s["files"] if x["file_id"] == fid), None)
    if not f_ent:
        raise HTTPException(status_code=404, detail="未找到图纸预览")
    png_path = f_ent.get("preview_png_path", "")
    if os.path.isfile(png_path):
        return FileResponse(png_path, media_type="image/png")
    raise HTTPException(status_code=404, detail="预览图文件不存在")


def _reextract(entry, rotation, crop=None):
    path, name, kind = entry["source_path"], entry["filename"], entry["file_type"]
    if kind == "PDF":
        return read_pdf_page(path, name, entry.get("page_index", 0), rotation, crop)
    if kind == "DWG":
        return extract_parts_from_dwg(path, name, crop_bbox_norm=crop, rotation=rotation)
    if kind == "DXF":
        res, png = extract_parts_from_dxf(path, name, crop_bbox_norm=crop, rotation=rotation)
    else:
        # For images the normalized preview itself is the source. Only apply the delta.
        with open(path, "rb") as source:
            delta = (rotation - entry.get("rotation", 0)) % 360
            res, png = extract_parts_from_image_bytes(source.read(), name, delta, crop)
    return res, png, f"{kind} 识别 {len(res['parts'])} 个候选件"


@app.post("/api/session/{sid}/file/{fid}/rotate")
def rotate_drawing_file(sid: str, fid: str, req: RotateFileRequest) -> Dict[str, Any]:
    s = _ensure_session(sid)
    f_ent = next((x for x in s["files"] if x["file_id"] == fid), None)
    if not f_ent:
        raise HTTPException(status_code=404, detail="未找到该图纸")

    if req.delta_deg % 90:
        raise HTTPException(status_code=400, detail="仅支持按 90° 的整数倍旋转")
    new_rot = (int(f_ent.get("rotation", 0)) + req.delta_deg) % 360
    res, png, note = _reextract(f_ent, new_rot)
    with open(f_ent["preview_png_path"], "wb") as f:
        f.write(png)
    f_ent.update(rotation=new_rot, detected_scale_label=res["detected_scale_label"],
                 parse_note=note, preview_only=res.get("preview_only", False))
    s["nesting"] = {}
    new_parts = res["parts"]

    for pt in new_parts:
        pt["source_file_id"] = fid
        pt["source_filename"] = f_ent["filename"]

    # Replace parts belonging to this file_id, keeping parts from other files in the batch intact!
    kept = [p for p in s["parts"] if p.get("source_file_id") != fid
            or p.get("source_filename") == "手动参数化创建"]
    s["parts"] = kept + new_parts
    return _serialize_session(s)


@app.post("/api/session/{sid}/file/{fid}/extract-region")
def extract_region_from_file(sid: str, fid: str, req: RegionExtractRequest) -> Dict[str, Any]:
    s = _ensure_session(sid)
    f_ent = next((x for x in s["files"] if x["file_id"] == fid), None)
    if not f_ent:
        raise HTTPException(status_code=404, detail="未找到该图纸")

    if len(req.crop_bbox) != 4 or any(not 0 <= v <= 1 for v in req.crop_bbox):
        raise HTTPException(status_code=400, detail="请在原图范围内框选")
    x0, y0, x1, y1 = req.crop_bbox
    if x0 == x1 or y0 == y1:
        raise HTTPException(status_code=400, detail="框选区域过小")
    res, _, _ = _reextract(f_ent, int(f_ent.get("rotation", 0)), req.crop_bbox)
    if res.get("preview_only"):
        raise HTTPException(status_code=400, detail="DWG 缩略图仅供预览，请配置转换器或导入 DXF")

    for pt in res["parts"]:
        pt["source_file_id"] = fid
        pt["source_filename"] = f_ent["filename"]

    return {"parts": res["parts"], "detected_scale_label": res["detected_scale_label"]}


@app.post("/api/recalc-metrics")
def recalc_metrics(req: RecalcMetricsRequest) -> Dict[str, float]:
    return compute_part_metrics(req.outer, req.holes, req.thickness)


# -------------------- Task History Persistence --------------------
@app.get("/api/tasks")
def api_list_tasks(keyword: str = Query("")) -> Dict[str, Any]:
    return {"tasks": list_task_records(keyword)}


@app.post("/api/tasks/save")
def api_save_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    sid = payload.get("session_id")
    s = _ensure_session(sid)
    s["title"] = payload.get("title") or s["title"]
    s["customer_name"] = payload.get("customer_name") or s.get("customer_name", "")
    if "parts" in payload:
        s["parts"] = payload["parts"]
    if "nesting" in payload:
        s["nesting"] = payload["nesting"]

    saved = save_task_record(
        {
            "id": s["session_id"],
            "task_no": s.get("task_no") or None,
            "title": s["title"],
            "customer_name": s["customer_name"],
            "status": payload.get("status") or "进行中",
            "files": s["files"],
            "parts": s["parts"],
            "nesting": s["nesting"],
        }
    )
    s["task_no"] = saved["task_no"]
    return {"task": saved, "session": _serialize_session(s)}


@app.get("/api/tasks/{task_id}")
def api_load_task(task_id: str) -> Dict[str, Any]:
    rec = get_task_record(task_id)
    if not rec:
        raise HTTPException(status_code=404, detail="历史任务不存在")
    s = _ensure_session(task_id)
    s["task_no"] = rec["task_no"]
    s["title"] = rec["title"]
    s["customer_name"] = rec["customer_name"]
    s["files"] = rec["files"]
    s["parts"] = rec["parts"]
    s["nesting"] = rec["nesting"]
    return _serialize_session(s)


@app.delete("/api/tasks/{task_id}")
def api_delete_task(task_id: str) -> Dict[str, Any]:
    delete_task_record(task_id)
    SESSIONS.pop(task_id, None)
    return {"ok": True}


# =========================================================================
# Module 3 & 4: Nesting, DXF Exports & Standard Excel (.xlsx) Export
# =========================================================================

def _checked_parts(parts, groups=None, *, single_group=False):
    try:
        selected = reviewed_parts(parts)
        if groups is not None:
            check_placements(selected, groups, single_group=single_group)
        return selected
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/nest")
def run_nesting(req: NestRequest) -> Dict[str, Any]:
    return auto_nest_parts(
        parts=_checked_parts(req.parts),
        sheet_width=req.sheet_width,
        sheet_height=req.sheet_height,
        margin=req.margin,
        spacing=req.spacing,
        rotation_step=req.rotation_step,
        max_sheets=req.max_sheets,
    )


@app.post("/api/export/part-dxf")
def export_part_dxf_endpoint(req: ExportPartDxfRequest) -> Response:
    dxf_bytes = export_single_part_dxf(req.part)
    safe_name = urllib.parse.quote(f"{req.part.get('name', 'part')}.dxf")
    return Response(
        content=dxf_bytes,
        media_type="application/dxf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


@app.post("/api/export/sheet-dxf")
def export_sheet_dxf_endpoint(req: ExportSheetDxfRequest) -> Response:
    selected = _checked_parts(req.parts, [req.group], single_group=True)
    parts_by_id = {p["id"]: p for p in selected}
    dxf_bytes = export_nested_sheets_dxf(req.group, parts_by_id)
    gkey = req.group.get("group_key", "nesting")
    safe_name = urllib.parse.quote(f"排版结果_{gkey}.dxf")
    return Response(
        content=dxf_bytes,
        media_type="application/dxf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


@app.post("/api/export/nesting-xlsx")
def export_nesting_xlsx_endpoint(req: ExportNestingXlsxRequest) -> Response:
    selected = _checked_parts(req.parts, req.groups)
    xlsx_bytes = export_nesting_bom_xlsx(req.task_title, selected, req.groups)
    safe_name = urllib.parse.quote(f"排版与零件汇总_{req.task_title}.xlsx")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


# =========================================================================
# Module 5: Quote Templates + Auto-Import Data into Quote + History Search
# =========================================================================

@app.get("/api/quote-templates")
def api_list_quote_templates() -> Dict[str, Any]:
    return {"templates": list_quote_templates()}


@app.post("/api/quote-templates")
def api_save_quote_template(tpl: Dict[str, Any]) -> Dict[str, Any]:
    return {"template": save_quote_template(tpl)}


@app.delete("/api/quote-templates/{tid}")
def api_delete_quote_template(tid: str) -> Dict[str, Any]:
    delete_quote_template(tid)
    return {"ok": True}


@app.post("/api/quotations/generate-from-nesting")
def api_generate_quote_from_nesting(req: GenerateQuoteFromNestingRequest) -> Dict[str, Any]:
    """
    Automatically import confirmed CAD parts + nesting sheet utilization data into the chosen Quote Template,
    calculate material/cutting/piercing/margin/tax unit prices, attach equipment preset, and return a Draft Quotation.
    """
    templates = list_quote_templates()
    tpl = next((t for t in templates if t["id"] == req.template_id), None) or (
        templates[0] if templates else {}
    )
    mat_prices: Dict[str, float] = tpl.get("material_prices") or {}
    weight_mode = tpl.get("weight_mode") or "gross"
    loss_factor = float(tpl.get("loss_factor", 1.15))
    cut_rate = float(tpl.get("cut_price_per_m_mm", 0.18))
    pierce_rate = float(tpl.get("pierce_price", 0.5))
    margin_pct = float(tpl.get("profit_margin_pct", 12.0))
    tax_rate = float(tpl.get("tax_rate", 13.0))

    # Compute actual nested utilization multiplier per (material_thickness) group if available
    group_gross_factor: Dict[str, float] = {}
    total_sheets = 0
    total_gross_kg = 0.0
    total_net_kg = 0.0

    # Net-weight quotations can be generated without a layout.
    active_parts = _checked_parts(req.parts, req.groups if req.groups or weight_mode == "gross" else None)
    parts_by_id = {p["id"]: p for p in active_parts}
    for g in req.groups:
        gkey = g.get("group_key", "")
        sw = float(g.get("sheet_width", 6000))
        sh = float(g.get("sheet_height", 1500))
        thk = float(g.get("thickness", 10))
        sheets = g.get("sheets") or []
        if not sheets:
            continue
        sheet_kg = sw * sh * thk * STEEL_DENSITY * 1e-6 * len(sheets)
        placed_net_kg = 0.0
        for s in sheets:
            for pl in s.get("placements", []):
                pt = parts_by_id.get(pl["part_id"])
                if pt:
                    placed_net_kg += float(pt.get("weight_kg", 0))
        total_sheets += len(sheets)
        total_gross_kg += sheet_kg
        total_net_kg += placed_net_kg
        if placed_net_kg > 0:
            # Cap extreme single-piece empty-sheet factor to reasonable max 1.65 unless full sheet used
            raw_ratio = sheet_kg / placed_net_kg
            group_gross_factor[gkey] = min(1.65, max(1.03, raw_ratio))

    quote_items: List[Dict[str, Any]] = []
    for idx, p in enumerate(active_parts, 1):
        mat = str(p.get("material") or "Q235B").upper()
        thk = float(p.get("thickness") or 10.0)
        qty = int(p.get("quantity") or 1)
        net_wt = float(p.get("weight_kg") or 0.0)
        cut_m = float(p.get("cut_length_mm") or 0.0) / 1000.0
        holes_cnt = len(p.get("holes") or [])
        pierces = 1 + holes_cnt

        if mat not in mat_prices:
            raise HTTPException(status_code=400, detail=f"报价模板缺少 {mat} 单价，请核对材质或补充价格")
        mat_kg_price = float(mat_prices[mat])
        gkey = f"{p.get('material')}_{thk:g}mm"
        if weight_mode == "gross" and gkey in group_gross_factor:
            eff_wt = net_wt * group_gross_factor[gkey]
            mode_note = f"含排版耗材系数×{group_gross_factor[gkey]:.2f}"
        else:
            eff_wt = net_wt * loss_factor
            mode_note = f"损耗系数×{loss_factor:.2f}"

        mat_cost = eff_wt * mat_kg_price
        process_cost = cut_m * thk * cut_rate + pierces * pierce_rate
        pre_tax = (mat_cost + process_cost) * (1.0 + margin_pct / 100.0)
        unit_price_inc_tax = round(pre_tax * (1.0 + tax_rate / 100.0), 2)
        amount = round(unit_price_inc_tax * qty, 2)

        quote_items.append(
            {
                "seq": idx,
                "part_id": p["id"],
                "name": p.get("name") or f"零件{idx}",
                "spec": f"{p.get('width_mm', 0)}×{p.get('height_mm', 0)}×{thk:g}",
                "material": mat,
                "unit": "件",
                "quantity": qty,
                "unit_weight_kg": round(net_wt, 3),
                "unit_price": unit_price_inc_tax,
                "amount": amount,
                "remark": f"内孔{holes_cnt}个 · {mode_note}",
            }
        )

    # Equipment Preset
    presets = list_equipment_presets()
    chosen_preset = None
    if req.equipment_preset_id:
        chosen_preset = next((pr for pr in presets if pr["id"] == req.equipment_preset_id), None)
    elif presets:
        chosen_preset = presets[0]

    equip_items = []
    include_equip_total = False
    if chosen_preset:
        include_equip_total = bool(chosen_preset.get("include_in_total"))
        for i_e, eq in enumerate(chosen_preset.get("items", []), 1):
            q_e = float(eq.get("quantity", 1))
            up_e = float(eq.get("unit_price", 0.0))
            equip_items.append(
                {
                    **eq,
                    "seq": i_e,
                    "amount": round(q_e * up_e, 2),
                }
            )

    today = datetime.date.today()
    valid_until = (today + datetime.timedelta(days=int(tpl.get("valid_days", 15)))).isoformat()
    avg_util = round(100.0 * total_net_kg / max(0.001, total_gross_kg), 2) if total_gross_kg > 0 else 0.0

    draft_quote = {
        "task_id": req.task_id or "",
        "template_id": tpl.get("id", ""),
        "template_name": tpl.get("name", ""),
        "customer_name": req.customer_name or "待填客户单位",
        "customer_contact": "",
        "customer_phone": "",
        "customer_address": "",
        "project_name": req.project_name or req.task_title or "钢板下料加工项目",
        "quote_date": today.isoformat(),
        "valid_until": valid_until,
        "tax_rate": tax_rate,
        "freight": float(tpl.get("default_freight", 0.0)),
        "discount_amount": 0.0,
        "include_equip_in_total": include_equip_total,
        "items": quote_items,
        "equipment": equip_items,
        "nesting_summary": {
            "total_sheets": total_sheets,
            "total_net_kg": round(total_net_kg, 2),
            "total_gross_kg": round(total_gross_kg, 2),
            "avg_utilization_pct": avg_util,
        },
        "supplier_info": {
            "company_name": tpl.get("company_name", ""),
            "company_contact": tpl.get("company_contact", ""),
            "company_phone": tpl.get("company_phone", ""),
            "company_address": tpl.get("company_address", ""),
            "company_bank": tpl.get("company_bank", ""),
            "company_tax_no": tpl.get("company_tax_no", ""),
        },
        "terms_text": tpl.get("quote_terms", ""),
        "status": "已保存",
    }
    saved_quote = save_quotation(draft_quote)
    return {"quotation": saved_quote}


@app.get("/api/quotations")
def api_list_quotations(keyword: str = Query(""), status: str = Query("")) -> Dict[str, Any]:
    return {"quotations": list_quotations(keyword, status)}


@app.get("/api/quotations/{qid}")
def api_get_quotation(qid: str) -> Dict[str, Any]:
    q = get_quotation(qid)
    if not q:
        raise HTTPException(status_code=404, detail="未找到该报价单")
    return {"quotation": q}


@app.post("/api/quotations")
def api_save_quotation(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"quotation": save_quotation(payload)}


@app.delete("/api/quotations/{qid}")
def api_delete_quotation(qid: str) -> Dict[str, Any]:
    delete_quotation(qid)
    return {"ok": True}


@app.post("/api/export/quotation-xlsx")
def api_export_quotation_xlsx(payload: Dict[str, Any]) -> Response:
    # Ensure totals & RMB upper are fresh
    if payload.get("total_amount") is not None:
        payload["total_amount_cn"] = amount_to_rmb_upper(float(payload["total_amount"]))
    xlsx_bytes = export_quotation_xlsx(payload)
    qno = payload.get("quote_no") or "报价单"
    safe_name = urllib.parse.quote(f"报价单_{qno}_{payload.get('customer_name', '')}.xlsx")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


# =========================================================================
# Module 6: Quotation -> Contract Auto-Conversion & Contracts History
# =========================================================================

@app.post("/api/quotations/{qid}/convert-to-contract")
def api_convert_quote_to_contract(qid: str) -> Dict[str, Any]:
    try:
        ct = convert_quotation_to_contract(qid)
        return {"contract": ct}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/api/contracts")
def api_list_contracts(keyword: str = Query("")) -> Dict[str, Any]:
    return {"contracts": list_contracts(keyword)}


@app.get("/api/contracts/{cid}")
def api_get_contract(cid: str) -> Dict[str, Any]:
    c = get_contract(cid)
    if not c:
        raise HTTPException(status_code=404, detail="未找到该合同")
    return {"contract": c}


@app.post("/api/contracts")
def api_save_contract(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"contract": save_contract(payload)}


@app.delete("/api/contracts/{cid}")
def api_delete_contract(cid: str) -> Dict[str, Any]:
    delete_contract(cid)
    return {"ok": True}


@app.post("/api/export/contract-xlsx")
def api_export_contract_xlsx(payload: Dict[str, Any]) -> Response:
    if payload.get("total_amount") is not None:
        payload["total_amount_cn"] = amount_to_rmb_upper(float(payload["total_amount"]))
    xlsx_bytes = export_contract_xlsx(payload)
    cno = payload.get("contract_no") or "合同"
    buyer_name = (payload.get("buyer_info") or {}).get("name", "")
    safe_name = urllib.parse.quote(f"合同_{cno}_{buyer_name}.xlsx")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


# =========================================================================
# Module 7: Equipment Library, Presets & Settings
# =========================================================================

@app.get("/api/equipment/catalog")
def api_list_equip_catalog() -> Dict[str, Any]:
    return {"catalog": list_equipment_catalog(), "presets": list_equipment_presets()}


@app.post("/api/equipment/catalog")
def api_save_equip_item(item: Dict[str, Any]) -> Dict[str, Any]:
    return {"item": save_equipment_item(item)}


@app.delete("/api/equipment/catalog/{eid}")
def api_delete_equip_item(eid: str) -> Dict[str, Any]:
    delete_equipment_item(eid)
    return {"ok": True}


@app.post("/api/equipment/presets")
def api_save_equip_preset(preset: Dict[str, Any]) -> Dict[str, Any]:
    return {"preset": save_equipment_preset(preset)}


@app.get("/api/settings")
def api_get_settings() -> Dict[str, Any]:
    conv = find_dwg_converter()
    return {
        "oda_converter_path": get_setting("oda_converter_path", ""),
        "dwg_converter_detected": conv[1] if conv else "",
    }


@app.post("/api/settings")
def api_update_settings(req: SettingsUpdateRequest) -> Dict[str, Any]:
    if req.oda_converter_path is not None:
        set_setting("oda_converter_path", req.oda_converter_path.strip())
    return api_get_settings()


os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8765, reload=False)
