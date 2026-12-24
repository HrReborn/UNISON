from __future__ import annotations

import glob
import os
import shutil
import sys
import tempfile
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dxf_exporter import export_nested_sheets_dxf, export_single_part_dxf
from nester import auto_nest_parts
from pdf_extractor import compute_part_metrics, extract_parts_from_pdf, render_pdf_page_png

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
STATIC_DIR = os.path.join(BUNDLE_DIR, "static")


def _resolve_sample_dir() -> str:
    exe_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else BASE_DIR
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
UPLOAD_CACHE_DIR = os.path.join(tempfile.gettempdir(), "cad_demo_sessions")
os.makedirs(UPLOAD_CACHE_DIR, exist_ok=True)

app = FastAPI(title="CAD PDF 零件提取与自动排版 Demo")

# In-memory session store for rapid demo verification
SESSIONS: Dict[str, Dict[str, Any]] = {}


class LoadSampleRequest(BaseModel):
    filename: str


class RotatePdfRequest(BaseModel):
    delta_deg: int = 90


class RegionExtractRequest(BaseModel):
    crop_bbox: List[float]  # [nx0, ny0, nx1, ny1] normalized 0..1 on current rotated page
    replace_part_id: Optional[str] = None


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


def _create_session_from_pdf(pdf_path: str, original_name: str) -> Dict[str, Any]:
    sid = uuid.uuid4().hex[:12]
    session_pdf = os.path.join(UPLOAD_CACHE_DIR, f"{sid}.pdf")
    shutil.copyfile(pdf_path, session_pdf)

    extracted = extract_parts_from_pdf(session_pdf, filename=original_name, rotation=0)
    session_data = {
        "session_id": sid,
        "pdf_path": session_pdf,
        "filename": original_name,
        "rotation": 0,
        "page_width_pt": extracted["page_width_pt"],
        "page_height_pt": extracted["page_height_pt"],
        "detected_scale_label": extracted["detected_scale_label"],
        "parts": extracted["parts"],
        "png_cache": {},
    }
    SESSIONS[sid] = session_data
    return _serialize_session(session_data)


def _serialize_session(s: Dict[str, Any]) -> Dict[str, Any]:
    sid = s["session_id"]
    rot = s["rotation"]
    return {
        "session_id": sid,
        "filename": s["filename"],
        "rotation": rot,
        "page_width_pt": s["page_width_pt"],
        "page_height_pt": s["page_height_pt"],
        "detected_scale_label": s["detected_scale_label"],
        "page_image_url": f"/api/session/{sid}/page-image?rotation={rot}",
        "parts": s["parts"],
    }


@app.get("/api/samples")
def list_samples() -> Dict[str, Any]:
    samples = []
    if os.path.isdir(SAMPLE_DIR):
        for p in sorted(glob.glob(os.path.join(SAMPLE_DIR, "*.pdf"))):
            samples.append(
                {
                    "filename": os.path.basename(p),
                    "size_kb": round(os.path.getsize(p) / 1024.0, 1),
                }
            )
    return {"samples": samples}


@app.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...)) -> Dict[str, Any]:
    fname = file.filename or "uploaded.pdf"
    if not fname.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="当前 Demo 仅支持导入 PDF 文件")
    tmp_path = os.path.join(UPLOAD_CACHE_DIR, f"raw_{uuid.uuid4().hex[:8]}.pdf")
    content = await file.read()
    with open(tmp_path, "wb") as f:
        f.write(content)
    try:
        return _create_session_from_pdf(tmp_path, fname)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@app.post("/api/load-sample")
def load_sample(req: LoadSampleRequest) -> Dict[str, Any]:
    target = os.path.join(SAMPLE_DIR, os.path.basename(req.filename))
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail=f"未找到样本文件: {req.filename}")
    return _create_session_from_pdf(target, os.path.basename(target))


@app.get("/api/session/{sid}/page-image")
def get_page_image(sid: str, rotation: int = Query(0)) -> Response:
    s = SESSIONS.get(sid)
    if not s:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    rot = rotation % 360
    cache = s["png_cache"]
    if rot not in cache:
        cache[rot] = render_pdf_page_png(s["pdf_path"], rotation=rot, dpi=160)
    return Response(content=cache[rot], media_type="image/png")


@app.post("/api/session/{sid}/rotate")
def rotate_session_pdf(sid: str, req: RotatePdfRequest) -> Dict[str, Any]:
    s = SESSIONS.get(sid)
    if not s:
        raise HTTPException(status_code=404, detail="会话不存在")
    new_rot = (s["rotation"] + req.delta_deg) % 360
    extracted = extract_parts_from_pdf(s["pdf_path"], filename=s["filename"], rotation=new_rot)
    s["rotation"] = new_rot
    s["page_width_pt"] = extracted["page_width_pt"]
    s["page_height_pt"] = extracted["page_height_pt"]
    s["detected_scale_label"] = extracted["detected_scale_label"]
    s["parts"] = extracted["parts"]
    return _serialize_session(s)


@app.post("/api/session/{sid}/extract-region")
def extract_region_part(sid: str, req: RegionExtractRequest) -> Dict[str, Any]:
    s = SESSIONS.get(sid)
    if not s:
        raise HTTPException(status_code=404, detail="会话不存在")
    extracted = extract_parts_from_pdf(
        s["pdf_path"],
        filename=s["filename"],
        rotation=s["rotation"],
        crop_bbox_norm=req.crop_bbox,
    )
    return {"parts": extracted["parts"], "detected_scale_label": extracted["detected_scale_label"]}


@app.post("/api/recalc-metrics")
def recalc_metrics(req: RecalcMetricsRequest) -> Dict[str, float]:
    return compute_part_metrics(req.outer, req.holes, req.thickness)


@app.post("/api/nest")
def run_nesting(req: NestRequest) -> Dict[str, Any]:
    return auto_nest_parts(
        parts=req.parts,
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
    parts_by_id = {p["id"]: p for p in req.parts}
    dxf_bytes = export_nested_sheets_dxf(req.group, parts_by_id)
    gkey = req.group.get("group_key", "nesting")
    safe_name = urllib.parse.quote(f"排版结果_{gkey}.dxf")
    return Response(
        content=dxf_bytes,
        media_type="application/dxf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8765, reload=False)
