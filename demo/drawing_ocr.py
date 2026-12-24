"""Read plotted labels on the local CPU. Geometry always comes from the PDF paths."""
import logging
import os
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import pymupdf

_lock = Lock()
_log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _engine():
    import rapidocr

    # Explicit local paths disable RapidOCR's automatic model downloader.
    models = Path(rapidocr.__file__).parent / "models"
    return rapidocr.RapidOCR(params={
        "Det.model_path": str(models / "PP-OCRv6_det_small.onnx"),
        "Rec.model_path": str(models / "PP-OCRv6_rec_small.onnx"),
        "Cls.model_path": str(models / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
        "Global.log_level": "error",
        "EngineConfig.onnxruntime.intra_op_num_threads": 3,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })


@lru_cache(maxsize=24)
def _page_labels(path, page_index, mtime_ns, file_size):
    # Cache only word boxes and strings, not rendered pages. A rotation or crop
    # must use exactly the same recognition as the initial import.
    with pymupdf.open(path) as doc:
        page = doc[page_index]
        page.set_rotation(0)
        zoom = min(160 / 72, 3000 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    result = _engine()(image)
    labels = []
    for i, text in enumerate(result.txts or ()):
        if result.scores[i] < .85:
            continue
        corners = result.boxes[i] / zoom
        labels.append((*corners.min(axis=0), *corners.max(axis=0), text.strip()))
    return labels


def drawing_labels(path, page_index, matrix):
    if os.getenv("CAD_OCR", "1") == "0":
        return []
    try:
        info = os.stat(path)
        with _lock:
            labels = _page_labels(os.path.abspath(path), page_index, info.st_mtime_ns, info.st_size)
        return [(*tuple(pymupdf.Rect(word[:4]) * matrix), word[4]) for word in labels]
    except Exception:
        # Keep the editable vectors on machines without a working ONNX runtime.
        _log.warning("无法读取 OCR 标注，保留矢量轮廓并提示人工核对", exc_info=True)
        return []
