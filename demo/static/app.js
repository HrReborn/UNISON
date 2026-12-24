/* =========================================================================
   CAD PDF 单件提取、双屏人工确认修正 & 自动钢板排版与人工微调 Demo
   ========================================================================= */

const STEEL_DENSITY = 7.85; // g/cm³ -> kg = mm³ * 7.85e-6

const state = {
  step: 1,
  sessionId: null,
  filename: "",
  rotation: 0,
  detectedScaleLabel: "",
  pdfImg: null,
  parts: [],
  selectedPartId: null,
  selectedHoleId: null,
  editingHoleId: null,

  // PDF viewer pan/zoom & box-extract mode
  pdfView: { scale: 1, tx: 0, ty: 0, dragging: false, lastX: 0, lastY: 0 },
  boxExtractMode: false,
  cropDrag: null, // { startX, startY, curX, curY } in canvas px

  // Single-part CAD viewer pan/zoom
  cadView: { scale: 1, tx: 0, ty: 0, dragging: false, lastX: 0, lastY: 0, showDims: true },

  // Nesting workbench state
  nestGroups: [],
  activeGroupIdx: 0,
  activeSheetIdx: 0,
  selectedPlacementUid: null,
  nestView: {
    scale: 0.15,
    tx: 40,
    ty: 40,
    panning: false,
    draggingPart: false,
    rotatingPart: false,
    dragOffsetMmX: 0,
    dragOffsetMmY: 0,
    lastX: 0,
    lastY: 0,
  },
  collisions: new Set(), // Set of placement uids currently colliding or out of margin
  undoStack: [],
};

// -------------------- Utilities --------------------
function toast(msg, isError = false) {
  const wrap = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " error" : "");
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

function uid(prefix = "id") {
  return `${prefix}-${Math.random().toString(36).slice(2, 9)}`;
}

function getSelectedPart() {
  return state.parts.find((p) => p.id === state.selectedPartId) || null;
}

function getPartsByIdMap() {
  const m = {};
  for (const p of state.parts) m[p.id] = p;
  return m;
}

function makeCirclePoints(cx, cy, diameter, n = 48) {
  const r = diameter * 0.5;
  const pts = [];
  for (let i = 0; i < n; i++) {
    const a = (2 * Math.PI * i) / n;
    pts.push([
      Number((cx + r * Math.cos(a)).toFixed(2)),
      Number((cy + r * Math.sin(a)).toFixed(2)),
    ]);
  }
  return pts;
}

function polygonSignedArea(pts) {
  let a = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    a += x1 * y2 - x2 * y1;
  }
  return a * 0.5;
}

function polygonPerimeter(pts) {
  let len = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    len += Math.hypot(x2 - x1, y2 - y1);
  }
  return len;
}

function recalcPartLocal(part) {
  if (!part || !part.outer || part.outer.length < 3) return;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [x, y] of part.outer) {
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  // Normalize local origin to (0, 0)
  if (Math.abs(minX) > 1e-3 || Math.abs(minY) > 1e-3) {
    part.outer = part.outer.map(([x, y]) => [
      Number((x - minX).toFixed(2)),
      Number((y - minY).toFixed(2)),
    ]);
    for (const h of part.holes || []) {
      if (h.type === "circle") {
        h.cx = Number((h.cx - minX).toFixed(2));
        h.cy = Number((h.cy - minY).toFixed(2));
      }
      if (h.points) {
        h.points = h.points.map(([x, y]) => [
          Number((x - minX).toFixed(2)),
          Number((y - minY).toFixed(2)),
        ]);
      }
    }
    maxX -= minX;
    maxY -= minY;
  }

  part.width_mm = Number(Math.max(0.1, maxX).toFixed(2));
  part.height_mm = Number(Math.max(0.1, maxY).toFixed(2));

  const outerArea = Math.abs(polygonSignedArea(part.outer));
  let holeArea = 0;
  let holePerim = 0;
  for (const h of part.holes || []) {
    if (h.type === "circle" && h.diameter > 0) {
      const r = h.diameter * 0.5;
      holeArea += Math.PI * r * r;
      holePerim += 2 * Math.PI * r;
    } else if (h.points && h.points.length >= 3) {
      holeArea += Math.abs(polygonSignedArea(h.points));
      holePerim += polygonPerimeter(h.points);
    }
  }
  const netArea = Math.max(1, outerArea - holeArea);
  part.net_area_mm2 = Number(netArea.toFixed(1));
  part.cut_length_mm = Number((polygonPerimeter(part.outer) + holePerim).toFixed(1));
  part.weight_kg = Number((netArea * Math.max(0.1, Number(part.thickness) || 10) * STEEL_DENSITY * 1e-6).toFixed(3));
}

// -------------------- Navigation --------------------
function switchStep(step) {
  state.step = step;
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.step) === step);
  });
  document.getElementById("viewStep1").classList.toggle("active", step === 1);
  document.getElementById("viewStep2").classList.toggle("active", step === 2);
  document.getElementById("viewStep3").classList.toggle("active", step === 3);

  if (step === 2) {
    requestAnimationFrame(() => {
      resizeStage2Canvases();
      fitPdfCanvas();
      fitCadCanvas();
    });
  } else if (step === 3) {
    requestAnimationFrame(() => {
      resizeNestCanvas();
      fitNestCanvas();
    });
  }
}

function updateTopBadges() {
  const activeParts = state.parts.filter((p) => p.status !== "ignored");
  const confirmedParts = activeParts.filter((p) => p.status === "confirmed");
  document.getElementById("badgeConfirmCount").textContent = `${confirmedParts.length}/${activeParts.length}`;
  document.getElementById("tabStep2").disabled = !state.sessionId;
  document.getElementById("tabStep3").disabled = activeParts.length === 0;

  const pill = document.getElementById("currentFilePill");
  if (state.filename) {
    pill.hidden = false;
    pill.textContent = `📄 ${state.filename}`;
  } else {
    pill.hidden = true;
  }
}

// -------------------- Step 1: Load Samples & Upload PDF --------------------
async function loadSamplesList() {
  const grid = document.getElementById("sampleListGrid");
  try {
    const res = await fetch("/api/samples");
    const data = await res.json();
    if (!data.samples || data.samples.length === 0) {
      grid.innerHTML = `<div class="empty-hint">未检测到本地样本 PDF，请直接上方选择或拖入 PDF 文件</div>`;
      return;
    }
    grid.innerHTML = "";
    for (const item of data.samples) {
      const div = document.createElement("div");
      div.className = "sample-item";
      div.innerHTML = `
        <div>
          <div class="sample-name">${item.filename}</div>
          <div class="sample-meta">矢量图纸 · ${item.size_kb} KB</div>
        </div>
        <span class="sample-action">载入 →</span>
      `;
      div.addEventListener("click", () => loadSamplePdf(item.filename));
      grid.appendChild(div);
    }
  } catch (err) {
    grid.innerHTML = `<div class="empty-hint">读取样本失败: ${err.message}</div>`;
  }
}

async function loadSamplePdf(filename) {
  toast(`正在解析矢量 PDF: ${filename} ...`);
  try {
    const res = await fetch("/api/load-sample", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename }),
    });
    if (!res.ok) throw new Error((await res.json()).detail || "加载失败");
    const session = await res.json();
    await applyLoadedSession(session);
  } catch (err) {
    toast(err.message, true);
  }
}

async function uploadUserPdf(file) {
  if (!file) return;
  toast(`正在上传并提取 CAD 零件: ${file.name} ...`);
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    if (!res.ok) throw new Error((await res.json()).detail || "上传解析失败");
    const session = await res.json();
    await applyLoadedSession(session);
  } catch (err) {
    toast(err.message, true);
  }
}

async function applyLoadedSession(session) {
  state.sessionId = session.session_id;
  state.filename = session.filename;
  state.rotation = session.rotation || 0;
  state.detectedScaleLabel = session.detected_scale_label || "1:1";
  state.parts = session.parts || [];
  state.selectedPartId = state.parts.length ? state.parts[0].id : null;
  state.selectedHoleId = null;
  state.nestGroups = [];

  await loadPdfPageImage(session.page_image_url);
  document.getElementById("scaleInfoText").textContent = `自动识别比例: ${state.detectedScaleLabel}`;

  updateTopBadges();
  renderPartList();
  populatePartInspector();
  switchStep(2);

  if (state.parts.length === 0) {
    toast("未自动闭合出零件轮廓，可使用左侧【框选区域提取】或【+新建】", true);
  } else {
    toast(`成功提取 ${state.parts.length} 个候选 CAD 零件，请人工核对确认`);
  }
}

function loadPdfPageImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      state.pdfImg = img;
      resolve(img);
    };
    img.onerror = () => reject(new Error("加载 PDF 预览图失败"));
    img.src = url + (url.includes("?") ? "&" : "?") + "_t=" + Date.now();
  });
}

// -------------------- Step 2: Dual-Screen View & Manual CAD Editor --------------------
function renderPartList() {
  const container = document.getElementById("partListContainer");
  container.innerHTML = "";
  updateTopBadges();

  if (state.parts.length === 0) {
    container.innerHTML = `<div class="empty-hint">暂无零件，请点击上方“框选区域提取”或“+新建”</div>`;
    return;
  }

  for (const p of state.parts) {
    const div = document.createElement("div");
    div.className =
      "part-card" +
      (p.id === state.selectedPartId ? " active" : "") +
      (p.status === "ignored" ? " ignored" : "");
    const statusMap = {
      pending: ["待确认", "pending"],
      confirmed: ["已确认", "confirmed"],
      ignored: ["已忽略", "ignored"],
    };
    const [stLabel, stCls] = statusMap[p.status] || statusMap.pending;

    div.innerHTML = `
      <div class="part-card-top">
        <span class="part-card-title" title="${p.name}">${p.name}</span>
        <span class="status-pill ${stCls}">${stLabel}</span>
      </div>
      <div class="part-card-meta">
        <div>${p.material} · 厚 ${p.thickness}mm · <strong>${p.quantity} 件</strong></div>
        <div>尺寸: ${p.width_mm} × ${p.height_mm} mm · 内孔 ${p.holes.length}</div>
      </div>
    `;
    div.addEventListener("click", () => {
      state.selectedPartId = p.id;
      state.selectedHoleId = null;
      renderPartList();
      populatePartInspector();
      fitCadCanvas();
      drawPdfCanvas();
    });
    container.appendChild(div);
  }
}

function populatePartInspector() {
  const p = getSelectedPart();
  const body = document.getElementById("partInspectorBody");
  const pill = document.getElementById("curPartStatusPill");
  document.getElementById("btnDeleteSelectedHole").disabled = !state.selectedHoleId;

  if (!p) {
    body.style.opacity = "0.4";
    pill.textContent = "无零件";
    pill.className = "status-pill ignored";
    return;
  }
  body.style.opacity = "1";

  const statusMap = {
    pending: ["待确认", "pending"],
    confirmed: ["已确认", "confirmed"],
    ignored: ["已忽略", "ignored"],
  };
  const [stText, stCls] = statusMap[p.status] || statusMap.pending;
  pill.textContent = stText;
  pill.className = `status-pill ${stCls}`;

  document.getElementById("inpPartName").value = p.name;
  document.getElementById("inpPartMaterial").value = p.material;
  document.getElementById("inpPartThickness").value = p.thickness;
  document.getElementById("inpPartQty").value = p.quantity;
  document.getElementById("chkIncludeNesting").checked = p.include_in_nesting !== false && p.status !== "ignored";

  document.getElementById("inpCalibW").value = p.width_mm;
  document.getElementById("inpCalibH").value = p.height_mm;

  renderHoleList(p);
  updatePartMetricsDisplay(p);
}

function updatePartMetricsDisplay(p) {
  document.getElementById("mBbox").textContent = `${p.width_mm} × ${p.height_mm} mm`;
  document.getElementById("mArea").textContent = `${(p.net_area_mm2 / 100).toFixed(1)} cm²`;
  document.getElementById("mCutLen").textContent = `${p.cut_length_mm} mm`;
  document.getElementById("mWeight").textContent = `${p.weight_kg} kg`;
}

function renderHoleList(p) {
  const list = document.getElementById("holeListContainer");
  document.getElementById("holeCountLabel").textContent = p.holes.length;
  list.innerHTML = "";

  if (!p.holes.length) {
    list.innerHTML = `<div class="empty-hint">无内孔（可点击右上角 ＋添加圆孔）</div>`;
    return;
  }

  p.holes.forEach((h, idx) => {
    const row = document.createElement("div");
    row.className = "hole-item" + (h.id === state.selectedHoleId ? " selected" : "");
    const desc =
      h.type === "circle"
        ? `圆孔 #${idx + 1}: Ø${h.diameter} @ (${h.cx}, ${h.cy})`
        : `异形内孔 #${idx + 1} (${h.points.length} 顶点)`;

    row.innerHTML = `
      <span>${desc}</span>
      <span class="hole-item-actions">
        ${h.type === "circle" ? `<button class="icon-btn edit-h" title="修改圆孔位置与孔径">✎</button>` : ""}
        <button class="icon-btn del-h" title="删除该内孔">✕</button>
      </span>
    `;
    row.addEventListener("click", (e) => {
      if (e.target.closest(".del-h") || e.target.closest(".edit-h")) return;
      state.selectedHoleId = state.selectedHoleId === h.id ? null : h.id;
      document.getElementById("btnDeleteSelectedHole").disabled = !state.selectedHoleId;
      renderHoleList(p);
      drawCadCanvas();
    });
    const editBtn = row.querySelector(".edit-h");
    if (editBtn) {
      editBtn.addEventListener("click", () => openHoleModal(h));
    }
    row.querySelector(".del-h").addEventListener("click", () => {
      p.holes = p.holes.filter((x) => x.id !== h.id);
      if (state.selectedHoleId === h.id) state.selectedHoleId = null;
      recalcPartLocal(p);
      populatePartInspector();
      renderPartList();
      drawCadCanvas();
    });
    list.appendChild(row);
  });
}

// ---------- PDF Left Canvas Rendering & Crop-Box Extraction ----------
function resizeStage2Canvases() {
  for (const [wrapId, canvasId] of [
    ["pdfCanvasWrap", "pdfCanvas"],
    ["cadCanvasWrap", "cadCanvas"],
  ]) {
    const wrap = document.getElementById(wrapId);
    const cvs = document.getElementById(canvasId);
    if (!wrap || !cvs) continue;
    cvs.width = Math.max(100, wrap.clientWidth);
    cvs.height = Math.max(100, wrap.clientHeight);
  }
  drawPdfCanvas();
  drawCadCanvas();
}

function fitPdfCanvas() {
  const cvs = document.getElementById("pdfCanvas");
  const img = state.pdfImg;
  if (!cvs || !img) return;
  const pad = 24;
  const s = Math.min((cvs.width - pad * 2) / img.width, (cvs.height - pad * 2) / img.height);
  state.pdfView.scale = Math.max(0.05, s);
  state.pdfView.tx = (cvs.width - img.width * state.pdfView.scale) * 0.5;
  state.pdfView.ty = (cvs.height - img.height * state.pdfView.scale) * 0.5;
  drawPdfCanvas();
}

function drawPdfCanvas() {
  const cvs = document.getElementById("pdfCanvas");
  if (!cvs) return;
  const ctx = cvs.getContext("2d");
  ctx.clearRect(0, 0, cvs.width, cvs.height);

  const img = state.pdfImg;
  if (!img) return;

  ctx.save();
  ctx.translate(state.pdfView.tx, state.pdfView.ty);
  ctx.scale(state.pdfView.scale, state.pdfView.scale);

  ctx.shadowColor = "rgba(15, 23, 42, 0.16)";
  ctx.shadowBlur = 14 / state.pdfView.scale;
  ctx.drawImage(img, 0, 0);
  ctx.shadowBlur = 0;

  // Highlight selected part bounding box on original PDF
  const cur = getSelectedPart();
  if (cur && cur.pdf_bbox && cur.pdf_bbox.length === 4) {
    const [nx0, ny0, nx1, ny1] = cur.pdf_bbox;
    const x = nx0 * img.width;
    const y = ny0 * img.height;
    const w = (nx1 - nx0) * img.width;
    const h = (ny1 - ny0) * img.height;
    ctx.strokeStyle = "#d92d20";
    ctx.lineWidth = 2.2 / state.pdfView.scale;
    ctx.setLineDash([7 / state.pdfView.scale, 4 / state.pdfView.scale]);
    ctx.strokeRect(x - 4, y - 4, w + 8, h + 8);
    ctx.fillStyle = "rgba(217, 45, 32, 0.08)";
    ctx.fillRect(x - 4, y - 4, w + 8, h + 8);
  }
  ctx.restore();

  // Draw active rubber-band crop box if dragging in box-extract mode
  if (state.cropDrag) {
    const { startX, startY, curX, curY } = state.cropDrag;
    const rx = Math.min(startX, curX);
    const ry = Math.min(startY, curY);
    const rw = Math.abs(curX - startX);
    const rh = Math.abs(curY - startY);
    ctx.save();
    ctx.strokeStyle = "#d92d20";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(rx, ry, rw, rh);
    ctx.fillStyle = "rgba(217, 45, 32, 0.14)";
    ctx.fillRect(rx, ry, rw, rh);
    ctx.restore();
  }
}

// ---------- Single-Part CAD Right Canvas Rendering ----------
function fitCadCanvas() {
  const cvs = document.getElementById("cadCanvas");
  const p = getSelectedPart();
  if (!cvs || !p) {
    drawCadCanvas();
    return;
  }
  const pad = 68;
  const w = Math.max(1, p.width_mm);
  const h = Math.max(1, p.height_mm);
  const s = Math.min((cvs.width - pad * 2) / w, (cvs.height - pad * 2) / h);
  state.cadView.scale = Math.max(0.02, s);
  // CAD Y-up: local (0,0) at bottom-left -> canvas (tx, ty) where world (x, y) -> (tx + x*s, ty - y*s)
  state.cadView.tx = (cvs.width - w * state.cadView.scale) * 0.5;
  state.cadView.ty = cvs.height - (cvs.height - h * state.cadView.scale) * 0.5;
  drawCadCanvas();
}

function cadToScreen(x, y) {
  return [
    state.cadView.tx + x * state.cadView.scale,
    state.cadView.ty - y * state.cadView.scale,
  ];
}

function screenToCad(sx, sy) {
  return [
    (sx - state.cadView.tx) / state.cadView.scale,
    (state.cadView.ty - sy) / state.cadView.scale,
  ];
}

function drawCadGrid(ctx, w, h, view, yUp = true) {
  // Adaptive millimeter grid
  const rawStep = 70 / view.scale;
  const steps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
  const step = steps.find((s) => s >= rawStep) || 1000;

  const minX = -view.tx / view.scale;
  const maxX = (w - view.tx) / view.scale;
  const minY = yUp ? (view.ty - h) / view.scale : -view.ty / view.scale;
  const maxY = yUp ? view.ty / view.scale : (h - view.ty) / view.scale;

  ctx.save();
  ctx.strokeStyle = "rgba(148, 163, 184, 0.08)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  const startX = Math.floor(minX / step) * step;
  for (let gx = startX; gx <= maxX; gx += step) {
    const sx = view.tx + gx * view.scale;
    ctx.moveTo(sx, 0);
    ctx.lineTo(sx, h);
  }
  const startY = Math.floor(minY / step) * step;
  for (let gy = startY; gy <= maxY; gy += step) {
    const sy = yUp ? view.ty - gy * view.scale : view.ty + gy * view.scale;
    ctx.moveTo(0, sy);
    ctx.lineTo(w, sy);
  }
  ctx.stroke();

  // Origin crosshair
  const ox = view.tx;
  const oy = view.ty;
  ctx.strokeStyle = "rgba(239, 68, 68, 0.45)";
  ctx.beginPath();
  ctx.moveTo(ox, oy);
  ctx.lineTo(ox + 26, oy);
  ctx.stroke();
  ctx.strokeStyle = "rgba(34, 197, 94, 0.45)";
  ctx.beginPath();
  ctx.moveTo(ox, oy);
  ctx.lineTo(ox, yUp ? oy - 26 : oy + 26);
  ctx.stroke();
  ctx.restore();
}

function drawCadDimensionLine(ctx, x1, y1, x2, y2, label, offsetPx = 28) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy);
  if (len < 12) return;
  const nx = -dy / len;
  const ny = dx / len;
  const ax1 = x1 + nx * offsetPx;
  const ay1 = y1 + ny * offsetPx;
  const ax2 = x2 + nx * offsetPx;
  const ay2 = y2 + ny * offsetPx;

  ctx.save();
  ctx.strokeStyle = "#22c55e";
  ctx.fillStyle = "#4ade80";
  ctx.lineWidth = 1.1;
  ctx.font = "12px Consolas, 'Microsoft YaHei', monospace";

  // Extension lines
  ctx.beginPath();
  ctx.moveTo(x1 + nx * 4, y1 + ny * 4);
  ctx.lineTo(ax1 + nx * 5, ay1 + ny * 5);
  ctx.moveTo(x2 + nx * 4, y2 + ny * 4);
  ctx.lineTo(ax2 + nx * 5, ay2 + ny * 5);
  // Main dim line
  ctx.moveTo(ax1, ay1);
  ctx.lineTo(ax2, ay2);
  ctx.stroke();

  // Arrow ticks
  const ux = dx / len;
  const uy = dy / len;
  for (const [px, py, dir] of [
    [ax1, ay1, 1],
    [ax2, ay2, -1],
  ]) {
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.lineTo(px + dir * ux * 7 + nx * 2.5, py + dir * uy * 7 + ny * 2.5);
    ctx.lineTo(px + dir * ux * 7 - nx * 2.5, py + dir * uy * 7 - ny * 2.5);
    ctx.closePath();
    ctx.fill();
  }

  // Text
  const mx = (ax1 + ax2) * 0.5 + nx * 10;
  const my = (ay1 + ay2) * 0.5 + ny * 10;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(label, mx, my);
  ctx.restore();
}

function drawCadCanvas() {
  const cvs = document.getElementById("cadCanvas");
  if (!cvs) return;
  const ctx = cvs.getContext("2d");
  ctx.clearRect(0, 0, cvs.width, cvs.height);

  drawCadGrid(ctx, cvs.width, cvs.height, state.cadView, true);

  const p = getSelectedPart();
  const hud = document.getElementById("cadHudInfo");
  if (!p || !p.outer || p.outer.length < 3) {
    hud.textContent = "未选择有效零件";
    return;
  }

  hud.textContent = `${p.name} | 外轮廓 ${p.outer.length} 顶点 | 内孔 ${p.holes.length} 个 | 点击内孔可选中删除或编辑`;

  // Fill subtle part body (even-odd rule punches holes cleanly!)
  ctx.save();
  ctx.beginPath();
  p.outer.forEach(([x, y], i) => {
    const [sx, sy] = cadToScreen(x, y);
    if (i === 0) ctx.moveTo(sx, sy);
    else ctx.lineTo(sx, sy);
  });
  ctx.closePath();
  for (const h of p.holes || []) {
    const pts = h.points || [];
    pts.forEach(([x, y], i) => {
      const [sx, sy] = cadToScreen(x, y);
      if (i === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
  }
  ctx.fillStyle = "rgba(0, 240, 104, 0.08)";
  ctx.fill("evenodd");

  // Stroke outer contour (bright CAD green, just like reference video!)
  ctx.beginPath();
  p.outer.forEach(([x, y], i) => {
    const [sx, sy] = cadToScreen(x, y);
    if (i === 0) ctx.moveTo(sx, sy);
    else ctx.lineTo(sx, sy);
  });
  ctx.closePath();
  ctx.strokeStyle = "#00f068";
  ctx.lineWidth = 2;
  ctx.stroke();

  // Stroke inner holes
  for (const h of p.holes || []) {
    const isSel = h.id === state.selectedHoleId;
    const pts = h.points || [];
    if (pts.length < 3) continue;
    ctx.beginPath();
    pts.forEach(([x, y], i) => {
      const [sx, sy] = cadToScreen(x, y);
      if (i === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
    ctx.strokeStyle = isSel ? "#ff9f1c" : "#00d8ff";
    ctx.lineWidth = isSel ? 2.8 : 1.7;
    ctx.stroke();

    // Crosshair for circular holes
    if (h.type === "circle") {
      const [cxS, cyS] = cadToScreen(h.cx, h.cy);
      ctx.strokeStyle = isSel ? "#ff9f1c" : "rgba(0, 216, 255, 0.55)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(cxS - 5, cyS);
      ctx.lineTo(cxS + 5, cyS);
      ctx.moveTo(cxS, cyS - 5);
      ctx.lineTo(cxS, cyS + 5);
      ctx.stroke();
    }
  }

  // Draw CAD dimension annotations
  if (state.cadView.showDims) {
    const [x0, y0] = cadToScreen(0, 0);
    const [x1, y0b] = cadToScreen(p.width_mm, 0);
    const [x1t, y1] = cadToScreen(p.width_mm, p.height_mm);

    // Bottom horizontal width dimension
    drawCadDimensionLine(ctx, x0, y0, x1, y0b, `${p.width_mm} mm`, -26);
    // Right vertical height dimension
    drawCadDimensionLine(ctx, x1, y0b, x1t, y1, `${p.height_mm} mm`, -32);

    // Circle hole diameter callout (up to first 6 unique/visible holes)
    const shownHoles = (p.holes || []).filter((h) => h.type === "circle").slice(0, 6);
    for (const h of shownHoles) {
      const [cxS, cyS] = cadToScreen(h.cx, h.cy);
      const rPx = h.diameter * 0.5 * state.cadView.scale;
      if (rPx >= 5) {
        ctx.fillStyle = "#38bdf8";
        ctx.font = "11px Consolas, monospace";
        ctx.fillText(`Ø${h.diameter}`, cxS + rPx * 0.72 + 4, cyS - rPx * 0.72 - 3);
      }
    }
  }
  ctx.restore();
}

// Point-in-polygon helper (2D)
function pointInPoly(pt, poly) {
  let inside = false;
  const [px, py] = pt;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i];
    const [xj, yj] = poly[j];
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

// -------------------- Step 2 Manual Correction Actions --------------------
function scalePartGeometry(part, factorX, factorY) {
  part.outer = part.outer.map(([x, y]) => [
    Number((x * factorX).toFixed(2)),
    Number((y * factorY).toFixed(2)),
  ]);
  for (const h of part.holes || []) {
    if (h.type === "circle" && Math.abs(factorX - factorY) < 1e-3) {
      h.cx = Number((h.cx * factorX).toFixed(2));
      h.cy = Number((h.cy * factorY).toFixed(2));
      h.diameter = Number((h.diameter * factorX).toFixed(2));
      h.points = makeCirclePoints(h.cx, h.cy, h.diameter);
    } else {
      h.type = "polygon";
      delete h.diameter;
      h.points = (h.points || []).map(([x, y]) => [
        Number((x * factorX).toFixed(2)),
        Number((y * factorY).toFixed(2)),
      ]);
    }
  }
  recalcPartLocal(part);
}

function rotatePartGeometry90(part) {
  const H = part.height_mm;
  // (x, y) -> (H - y, x)
  part.outer = part.outer.map(([x, y]) => [Number((H - y).toFixed(2)), Number(x.toFixed(2))]);
  for (const h of part.holes || []) {
    if (h.type === "circle") {
      const nx = Number((H - h.cy).toFixed(2));
      const ny = Number(h.cx.toFixed(2));
      h.cx = nx;
      h.cy = ny;
      h.points = makeCirclePoints(h.cx, h.cy, h.diameter);
    } else if (h.points) {
      h.points = h.points.map(([x, y]) => [Number((H - y).toFixed(2)), Number(x.toFixed(2))]);
    }
  }
  recalcPartLocal(part);
}

function flipPartGeometryH(part) {
  const W = part.width_mm;
  part.outer = part.outer.map(([x, y]) => [Number((W - x).toFixed(2)), y]);
  for (const h of part.holes || []) {
    if (h.type === "circle") {
      h.cx = Number((W - h.cx).toFixed(2));
      h.points = makeCirclePoints(h.cx, h.cy, h.diameter);
    } else if (h.points) {
      h.points = h.points.map(([x, y]) => [Number((W - x).toFixed(2)), y]);
    }
  }
  recalcPartLocal(part);
}

function openHoleModal(existingHole = null) {
  const p = getSelectedPart();
  if (!p) return;
  state.editingHoleId = existingHole ? existingHole.id : null;
  document.getElementById("modalHoleX").value = existingHole ? existingHole.cx : Number((p.width_mm * 0.5).toFixed(1));
  document.getElementById("modalHoleY").value = existingHole ? existingHole.cy : Number((p.height_mm * 0.5).toFixed(1));
  document.getElementById("modalHoleD").value = existingHole ? existingHole.diameter : 20;

  document.getElementById("modalBackdrop").hidden = false;
  document.getElementById("modalHoleCard").hidden = false;
  document.getElementById("modalParamPartCard").hidden = true;
}

function closeModals() {
  document.getElementById("modalBackdrop").hidden = true;
  document.getElementById("modalHoleCard").hidden = true;
  document.getElementById("modalParamPartCard").hidden = true;
}

// =========================================================================
// STEP 3: AUTO-NESTING & INTERACTIVE MANUAL DRAG / ROTATE / COLLISION CHECK
// =========================================================================

function getActiveGroup() {
  return state.nestGroups[state.activeGroupIdx] || null;
}

function getActiveSheet() {
  const g = getActiveGroup();
  if (!g || !g.sheets) return null;
  return g.sheets[state.activeSheetIdx] || null;
}

function pushUndoSnapshot() {
  const g = getActiveGroup();
  if (!g) return;
  const snap = JSON.stringify(g.sheets);
  state.undoStack.push(snap);
  if (state.undoStack.length > 35) state.undoStack.shift();
  document.getElementById("btnNestUndo").disabled = state.undoStack.length === 0;
}

function popUndoSnapshot() {
  const g = getActiveGroup();
  if (!g || state.undoStack.length === 0) return;
  g.sheets = JSON.parse(state.undoStack.pop());
  document.getElementById("btnNestUndo").disabled = state.undoStack.length === 0;
  if (state.activeSheetIdx >= g.sheets.length) state.activeSheetIdx = Math.max(0, g.sheets.length - 1);
  recomputeSheetCollisionsAndKPIs();
  renderNestSidebars();
  drawNestCanvas();
}

async function runAutoNesting() {
  const activeParts = state.parts.filter((p) => p.status !== "ignored" && p.include_in_nesting !== false);
  if (!activeParts.length) {
    toast("没有可参与排版的有效零件，请先确认至少一个零件", true);
    return;
  }

  const sheetW = Number(document.getElementById("inpSheetW").value) || 6000;
  const sheetH = Number(document.getElementById("inpSheetH").value) || 1500;
  const margin = Number(document.getElementById("inpSheetMargin").value) || 0;
  const spacing = Number(document.getElementById("inpPartSpacing").value) || 0;
  const rotStep = Number(document.getElementById("selRotStep").value);

  toast("正在执行二维真实轮廓自动套料排版...");
  try {
    const res = await fetch("/api/nest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        parts: activeParts,
        sheet_width: sheetW,
        sheet_height: sheetH,
        margin,
        spacing,
        rotation_step: rotStep,
        max_sheets: 30,
      }),
    });
    if (!res.ok) throw new Error("自动排版计算失败");
    const data = await res.json();
    state.nestGroups = data.groups || [];
    state.activeGroupIdx = 0;
    state.activeSheetIdx = 0;
    state.selectedPlacementUid = null;
    state.undoStack = [];
    document.getElementById("btnNestUndo").disabled = true;

    switchStep(3);
    renderNestSidebars();
    recomputeSheetCollisionsAndKPIs();
    fitNestCanvas();

    if (state.nestGroups.length && state.nestGroups[0].unplaced_count > 0) {
      toast(`已排满上限板数，仍有 ${state.nestGroups[0].unplaced_count} 件超出板数上限`, true);
    } else {
      toast("自动排版完成！可直接拖拽或旋转任意零件进行人工修正");
    }
  } catch (err) {
    toast(err.message, true);
  }
}

// Transform part local points -> sheet world points (mm)
function getPlacementWorldGeometry(pl, part) {
  const lcx = part.width_mm * 0.5;
  const lcy = part.height_mm * 0.5;
  const rad = (pl.angle * Math.PI) / 180;
  const cosA = Math.cos(rad);
  const sinA = Math.sin(rad);

  const xf = ([lx, ly]) => [
    pl.cx + (lx - lcx) * cosA - (ly - lcy) * sinA,
    pl.cy + (lx - lcx) * sinA + (ly - lcy) * cosA,
  ];

  const outer = part.outer.map(xf);
  const holes = (part.holes || []).map((h) => (h.points || []).map(xf));

  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [wx, wy] of outer) {
    if (wx < minX) minX = wx;
    if (wy < minY) minY = wy;
    if (wx > maxX) maxX = wx;
    if (wy > maxY) maxY = wy;
  }

  return { outer, holes, aabb: [minX, minY, maxX, maxY] };
}

// Exact 2D Segment Intersection & Segment-to-Segment Distance for real-time spacing collision check!
function orient2d(ax, ay, bx, by, cx, cy) {
  return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}

function segmentsProperIntersect(ax, ay, bx, by, cx, cy, dx, dy) {
  const o1 = orient2d(ax, ay, bx, by, cx, cy);
  const o2 = orient2d(ax, ay, bx, by, dx, dy);
  const o3 = orient2d(cx, cy, dx, dy, ax, ay);
  const o4 = orient2d(cx, cy, dx, dy, bx, by);
  return o1 * o2 < 0 && o3 * o4 < 0;
}

function pointToSegDistSq(px, py, ax, ay, bx, by) {
  const vx = bx - ax;
  const vy = by - ay;
  const lenSq = vx * vx + vy * vy;
  if (lenSq < 1e-9) return (px - ax) ** 2 + (py - ay) ** 2;
  const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / lenSq));
  const qx = ax + t * vx;
  const qy = ay + t * vy;
  return (px - qx) ** 2 + (py - qy) ** 2;
}

function ringToRingConflict(ringA, ringB, minSpacingSq) {
  const nA = ringA.length;
  const nB = ringB.length;
  for (let i = 0; i < nA; i++) {
    const [ax, ay] = ringA[i];
    const [bx, by] = ringA[(i + 1) % nA];
    for (let j = 0; j < nB; j++) {
      const [cx, cy] = ringB[j];
      const [dx, dy] = ringB[(j + 1) % nB];
      if (segmentsProperIntersect(ax, ay, bx, by, cx, cy, dx, dy)) return true;
      if (minSpacingSq > 0) {
        if (
          pointToSegDistSq(ax, ay, cx, cy, dx, dy) < minSpacingSq ||
          pointToSegDistSq(cx, cy, ax, ay, bx, by) < minSpacingSq
        ) {
          return true;
        }
      }
    }
  }
  return false;
}

function pointInSolidPart(pt, geom) {
  if (!pointInPoly(pt, geom.outer)) return false;
  for (const hRing of geom.holes) {
    if (hRing.length >= 3 && pointInPoly(pt, hRing)) return false; // Inside a hole = empty space!
  }
  return true;
}

function placementsCollide(geomA, geomB, spacingMm) {
  const tol = Math.max(0, spacingMm - 0.35); // tiny 0.35mm tolerance for raster grid edge contact
  const [ax0, ay0, ax1, ay1] = geomA.aabb;
  const [bx0, by0, bx1, by1] = geomB.aabb;
  if (ax1 + tol < bx0 || bx1 + tol < ax0 || ay1 + tol < by0 || by1 + tol < ay0) {
    return false;
  }
  const minDistSq = tol * tol;
  if (ringToRingConflict(geomA.outer, geomB.outer, minDistSq)) return true;
  for (const hA of geomA.holes) {
    if (hA.length >= 3 && ringToRingConflict(hA, geomB.outer, minDistSq)) return true;
  }
  for (const hB of geomB.holes) {
    if (hB.length >= 3 && ringToRingConflict(geomA.outer, hB, minDistSq)) return true;
  }
  // Check full containment (unless safely inside a large hole!)
  if (pointInSolidPart(geomA.outer[0], geomB)) return true;
  if (pointInSolidPart(geomB.outer[0], geomA)) return true;
  return false;
}

function recomputeSheetCollisionsAndKPIs() {
  state.collisions.clear();
  const g = getActiveGroup();
  const sheet = getActiveSheet();
  const partsMap = getPartsByIdMap();

  if (!g || !sheet) {
    updateNestingKPIDisplay(null, null);
    return;
  }

  const sw = g.sheet_width;
  const sh = g.sheet_height;
  const margin = Number(document.getElementById("inpSheetMargin").value) || 0;
  const spacing = Number(document.getElementById("inpPartSpacing").value) || 0;
  g.margin = margin;
  g.spacing = spacing;

  const pls = sheet.placements || [];
  const geoms = pls.map((pl) => {
    const part = partsMap[pl.part_id];
    return part ? getPlacementWorldGeometry(pl, part) : null;
  });

  // 1. Margin / Sheet boundary check
  for (let i = 0; i < pls.length; i++) {
    const gm = geoms[i];
    if (!gm) continue;
    const [x0, y0, x1, y1] = gm.aabb;
    if (x0 < margin - 0.35 || y0 < margin - 0.35 || x1 > sw - margin + 0.35 || y1 > sh - margin + 0.35) {
      state.collisions.add(pls[i].uid);
    }
  }

  // 2. Pairwise part collision check (fast for <= 250 parts on a single sheet)
  if (pls.length <= 280) {
    for (let i = 0; i < pls.length; i++) {
      if (!geoms[i]) continue;
      for (let j = i + 1; j < pls.length; j++) {
        if (!geoms[j]) continue;
        if (placementsCollide(geoms[i], geoms[j], spacing)) {
          state.collisions.add(pls[i].uid);
          state.collisions.add(pls[j].uid);
        }
      }
    }
  }

  const badge = document.getElementById("collisionStatusBadge");
  if (state.collisions.size === 0) {
    badge.className = "collision-badge ok";
    badge.textContent = "✓ 间距合规 · 无碰撞";
  } else {
    badge.className = "collision-badge err";
    badge.textContent = `⚠ 检测到 ${state.collisions.size} 个零件碰撞或越界`;
  }

  updateNestingKPIDisplay(g, sheet);
}

function updateNestingKPIDisplay(g, curSheet) {
  if (!g || !curSheet) return;
  const partsMap = getPartsByIdMap();
  const sheetArea = Math.max(1, g.sheet_width * g.sheet_height);

  // Update each sheet's utilization
  let totalUsedArea = 0;
  let totalPlaced = 0;
  let totalNetWeight = 0;
  let totalCutMm = 0;
  let totalPierces = 0;

  for (const s of g.sheets) {
    let sArea = 0;
    for (const pl of s.placements) {
      const pt = partsMap[pl.part_id];
      if (!pt) continue;
      sArea += pt.net_area_mm2;
      totalPlaced += 1;
      totalNetWeight += pt.weight_kg;
      totalCutMm += pt.cut_length_mm;
      totalPierces += 1 + (pt.holes ? pt.holes.length : 0);
    }
    s.part_count = s.placements.length;
    s.utilization_pct = Number(((100 * sArea) / sheetArea).toFixed(2));
    totalUsedArea += sArea;
  }

  const sheetCount = g.sheets.length;
  const totalUtil = sheetCount > 0 ? ((100 * totalUsedArea) / (sheetArea * sheetCount)).toFixed(2) : "0.00";
  const singleSheetWeight = sheetArea * g.thickness * STEEL_DENSITY * 1e-6;
  const grossWeight = singleSheetWeight * sheetCount;
  const scrapWeight = Math.max(0, grossWeight - totalNetWeight);

  document.getElementById("kpiCurSheetUtil").textContent = `${curSheet.utilization_pct}%`;
  document.getElementById("kpiCurSheetBar").style.width = `${Math.min(100, curSheet.utilization_pct)}%`;
  document.getElementById("kpiTotalUtil").textContent = `${totalUtil}%`;
  document.getElementById("kpiSheetCount").textContent = `${sheetCount} 张`;
  document.getElementById("kpiPlacedCount").textContent = `${totalPlaced} 件`;
  document.getElementById("kpiNetWeight").textContent = `${totalNetWeight.toFixed(2)} kg`;
  document.getElementById("kpiGrossWeight").textContent = `${grossWeight.toFixed(2)} kg`;
  document.getElementById("kpiScrapWeight").textContent = `${scrapWeight.toFixed(2)} kg`;
  document.getElementById("kpiCutMeters").textContent = `${(totalCutMm / 1000).toFixed(2)} m`;
  document.getElementById("kpiPierceCount").textContent = `${totalPierces} 次`;

  document.getElementById("badgeNestSummary").textContent = `${sheetCount}张板 · ${totalUtil}%`;
  document.getElementById("nestCanvasTitle").textContent = `${g.material} 厚${g.thickness}mm — 钢板 #${curSheet.sheet_index} (${g.sheet_width}×${g.sheet_height}mm)`;

  // Update selected placement inspector
  const selPl = curSheet.placements.find((x) => x.uid === state.selectedPlacementUid);
  const emptyEl = document.getElementById("selectedPlacementEmpty");
  const formEl = document.getElementById("selectedPlacementForm");
  if (selPl) {
    emptyEl.hidden = true;
    formEl.hidden = false;
    document.getElementById("selPlPartName").textContent = `${selPl.part_name}`;
    document.getElementById("inpPlX").value = Number(selPl.cx.toFixed(1));
    document.getElementById("inpPlY").value = Number(selPl.cy.toFixed(1));
    document.getElementById("inpPlAngle").value = Number(selPl.angle.toFixed(1));
  } else {
    emptyEl.hidden = false;
    formEl.hidden = true;
  }

  // Update qty breakdown
  const qtyBox = document.getElementById("nestQtyCheckList");
  qtyBox.innerHTML = "";
  const countsByPart = {};
  for (const s of g.sheets) {
    for (const pl of s.placements) {
      countsByPart[pl.part_id] = (countsByPart[pl.part_id] || 0) + 1;
    }
  }
  const groupParts = state.parts.filter(
    (p) => p.status !== "ignored" && p.include_in_nesting !== false && `${p.material}_${p.thickness}mm` === g.group_key
  );
  for (const p of groupParts) {
    const placed = countsByPart[p.id] || 0;
    const row = document.createElement("div");
    row.className = "qty-check-item";
    const ok = placed === Number(p.quantity);
    row.innerHTML = `
      <span>${p.name}</span>
      <strong style="color:${ok ? "#15803d" : "#d97706"}">${placed} / ${p.quantity} 件</strong>
    `;
    qtyBox.appendChild(row);
  }
}

function renderNestSidebars() {
  const gTabs = document.getElementById("nestGroupTabs");
  const sList = document.getElementById("nestSheetList");
  const pal = document.getElementById("nestPartPalette");
  gTabs.innerHTML = "";
  sList.innerHTML = "";
  pal.innerHTML = "";

  state.nestGroups.forEach((g, idx) => {
    const btn = document.createElement("button");
    btn.className = "group-tab" + (idx === state.activeGroupIdx ? " active" : "");
    btn.textContent = `${g.material} · ${g.thickness}mm`;
    btn.addEventListener("click", () => {
      state.activeGroupIdx = idx;
      state.activeSheetIdx = 0;
      state.selectedPlacementUid = null;
      renderNestSidebars();
      recomputeSheetCollisionsAndKPIs();
      fitNestCanvas();
    });
    gTabs.appendChild(btn);
  });

  const g = getActiveGroup();
  if (!g) return;

  g.sheets.forEach((s, idx) => {
    const div = document.createElement("div");
    div.className = "sheet-card" + (idx === state.activeSheetIdx ? " active" : "");
    div.innerHTML = `
      <div>
        <strong>钢板 #${s.sheet_index}</strong>
        <div class="sub-caption">已排 ${s.placements.length} 件</div>
      </div>
      <strong>${s.utilization_pct}%</strong>
    `;
    div.addEventListener("click", () => {
      state.activeSheetIdx = idx;
      state.selectedPlacementUid = null;
      renderNestSidebars();
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    });
    sList.appendChild(div);
  });

  // Palette for manually adding parts onto current sheet
  const groupParts = state.parts.filter(
    (p) => p.status !== "ignored" && `${p.material}_${p.thickness}mm` === g.group_key
  );
  for (const p of groupParts) {
    const item = document.createElement("div");
    item.className = "palette-item";
    item.innerHTML = `
      <span>${p.name} (${p.width_mm}×${p.height_mm})</span>
      <button class="btn btn-xs btn-outline">＋放入</button>
    `;
    item.querySelector("button").addEventListener("click", () => {
      const sheet = getActiveSheet();
      if (!sheet) return;
      pushUndoSnapshot();
      const newPl = {
        uid: uid("pl"),
        part_id: p.id,
        part_name: p.name,
        cx: Number((g.sheet_width * 0.5).toFixed(1)),
        cy: Number((g.sheet_height * 0.5).toFixed(1)),
        angle: 0,
      };
      sheet.placements.push(newPl);
      state.selectedPlacementUid = newPl.uid;
      recomputeSheetCollisionsAndKPIs();
      renderNestSidebars();
      drawNestCanvas();
    });
    pal.appendChild(item);
  }
}

// ---------- Nesting Canvas Rendering & Mouse Interaction ----------
function resizeNestCanvas() {
  const wrap = document.getElementById("nestCanvasWrap");
  const cvs = document.getElementById("nestCanvas");
  if (!wrap || !cvs) return;
  cvs.width = Math.max(100, wrap.clientWidth);
  cvs.height = Math.max(100, wrap.clientHeight);
  drawNestCanvas();
}

function fitNestCanvas() {
  const cvs = document.getElementById("nestCanvas");
  const g = getActiveGroup();
  if (!cvs || !g) return;
  const pad = 48;
  const s = Math.min((cvs.width - pad * 2) / g.sheet_width, (cvs.height - pad * 2) / g.sheet_height);
  state.nestView.scale = Math.max(0.02, s);
  state.nestView.tx = (cvs.width - g.sheet_width * state.nestView.scale) * 0.5;
  state.nestView.ty = cvs.height - (cvs.height - g.sheet_height * state.nestView.scale) * 0.5;
  drawNestCanvas();
}

function nestToScreen(wx, wy) {
  return [
    state.nestView.tx + wx * state.nestView.scale,
    state.nestView.ty - wy * state.nestView.scale,
  ];
}

function screenToNest(sx, sy) {
  return [
    (sx - state.nestView.tx) / state.nestView.scale,
    (state.nestView.ty - sy) / state.nestView.scale,
  ];
}

function getSelectedRotationHandleScreenPos(selPl, part) {
  const gm = getPlacementWorldGeometry(selPl, part);
  const [, , , maxY] = gm.aabb;
  const [sx, topSy] = nestToScreen(selPl.cx, maxY);
  return [sx, topSy - 24];
}

function drawNestCanvas() {
  const cvs = document.getElementById("nestCanvas");
  if (!cvs) return;
  const ctx = cvs.getContext("2d");
  ctx.clearRect(0, 0, cvs.width, cvs.height);

  drawCadGrid(ctx, cvs.width, cvs.height, state.nestView, true);

  const g = getActiveGroup();
  const sheet = getActiveSheet();
  if (!g || !sheet) return;

  const partsMap = getPartsByIdMap();
  const [sx0, sy0] = nestToScreen(0, g.sheet_height);
  const [sx1, sy1] = nestToScreen(g.sheet_width, 0);
  const swPx = sx1 - sx0;
  const shPx = sy1 - sy0;

  // Steel plate background & outer border
  ctx.save();
  ctx.fillStyle = "rgba(30, 41, 59, 0.55)";
  ctx.fillRect(sx0, sy0, swPx, shPx);
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 2;
  ctx.strokeRect(sx0, sy0, swPx, shPx);

  // Sheet margin dashed safe zone
  if (g.margin > 0) {
    const [mx0, my0] = nestToScreen(g.margin, g.sheet_height - g.margin);
    const [mx1, my1] = nestToScreen(g.sheet_width - g.margin, g.margin);
    ctx.strokeStyle = "rgba(148, 163, 184, 0.45)";
    ctx.lineWidth = 1;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(mx0, my0, mx1 - mx0, my1 - my0);
    ctx.setLineDash([]);
  }

  // Ruler dimension labels
  ctx.fillStyle = "#94a3b8";
  ctx.font = "12px Consolas, monospace";
  ctx.fillText(`0`, sx0, sy1 + 16);
  ctx.fillText(`X: ${g.sheet_width} mm`, Math.max(sx0 + 36, sx1 - 86), sy1 + 16);
  ctx.fillText(`Y: ${g.sheet_height} mm`, sx0, Math.max(14, sy0 - 7));

  // Draw all placed parts
  let selectedGeomAndPart = null;

  sheet.placements.forEach((pl, idx) => {
    const part = partsMap[pl.part_id];
    if (!part) return;
    const gm = getPlacementWorldGeometry(pl, part);
    const isSel = pl.uid === state.selectedPlacementUid;
    const isErr = state.collisions.has(pl.uid);

    if (isSel) selectedGeomAndPart = { pl, part, gm };

    ctx.beginPath();
    gm.outer.forEach(([wx, wy], i) => {
      const [px, py] = nestToScreen(wx, wy);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.closePath();
    for (const hRing of gm.holes) {
      hRing.forEach(([wx, wy], i) => {
        const [px, py] = nestToScreen(wx, wy);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
    }

    if (isErr) {
      ctx.fillStyle = "rgba(239, 68, 68, 0.36)";
    } else if (isSel) {
      ctx.fillStyle = "rgba(250, 204, 21, 0.28)";
    } else {
      ctx.fillStyle = "rgba(0, 240, 104, 0.17)";
    }
    ctx.fill("evenodd");

    // Outer contour stroke
    ctx.beginPath();
    gm.outer.forEach(([wx, wy], i) => {
      const [px, py] = nestToScreen(wx, wy);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.strokeStyle = isErr ? "#ff3b5c" : isSel ? "#ffd166" : "#00f068";
    ctx.lineWidth = isSel || isErr ? 2.2 : 1.4;
    ctx.stroke();

    // Inner holes stroke
    for (const hRing of gm.holes) {
      if (hRing.length < 3) continue;
      ctx.beginPath();
      hRing.forEach(([wx, wy], i) => {
        const [px, py] = nestToScreen(wx, wy);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.strokeStyle = isErr ? "#fca5a5" : "#00d8ff";
      ctx.lineWidth = 1.1;
      ctx.stroke();
    }

    // Part number label at center if big enough on screen
    const bwPx = (gm.aabb[2] - gm.aabb[0]) * state.nestView.scale;
    const bhPx = (gm.aabb[3] - gm.aabb[1]) * state.nestView.scale;
    if (Math.min(bwPx, bhPx) >= 16) {
      const [cxS, cyS] = nestToScreen(pl.cx, pl.cy);
      ctx.fillStyle = "#e2e8f0";
      ctx.font = "11px 'Microsoft YaHei', sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(`#${idx + 1}`, cxS, cyS);
    }
  });

  // Draw selection gizmo & rotation handle knob
  if (selectedGeomAndPart) {
    const { pl, part, gm } = selectedGeomAndPart;
    const [bx0, by0] = nestToScreen(gm.aabb[0], gm.aabb[3]);
    const [bx1, by1] = nestToScreen(gm.aabb[2], gm.aabb[1]);
    const [hx, hy] = getSelectedRotationHandleScreenPos(pl, part);
    const topMidX = (bx0 + bx1) * 0.5;

    ctx.strokeStyle = "#ffd166";
    ctx.lineWidth = 1.2;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(bx0 - 2, by0 - 2, bx1 - bx0 + 4, by1 - by0 + 4);
    ctx.setLineDash([]);

    // Stem & rotation knob
    ctx.beginPath();
    ctx.moveTo(topMidX, by0 - 2);
    ctx.lineTo(hx, hy);
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(hx, hy, 6.5, 0, Math.PI * 2);
    ctx.fillStyle = "#ffd166";
    ctx.fill();
    ctx.strokeStyle = "#0f172a";
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  ctx.restore();
}

// Smart Bottom-Left Snap for selected part (manual assist!)
function snapSelectedPlacementBottomLeft() {
  const g = getActiveGroup();
  const sheet = getActiveSheet();
  if (!g || !sheet || !state.selectedPlacementUid) return;
  const selPl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
  if (!selPl) return;
  const partsMap = getPartsByIdMap();
  const part = partsMap[selPl.part_id];
  if (!part) return;

  const others = sheet.placements
    .filter((x) => x.uid !== selPl.uid)
    .map((x) => ({ pl: x, gm: getPlacementWorldGeometry(x, partsMap[x.part_id]) }))
    .filter((x) => x.gm);

  const margin = g.margin;
  const spacing = g.spacing;
  const sw = g.sheet_width;
  const sh = g.sheet_height;

  const isValidAt = (cx, cy) => {
    const testPl = { ...selPl, cx, cy };
    const gm = getPlacementWorldGeometry(testPl, part);
    const [x0, y0, x1, y1] = gm.aabb;
    if (x0 < margin - 0.05 || y0 < margin - 0.05 || x1 > sw - margin + 0.05 || y1 > sh - margin + 0.05) {
      return false;
    }
    for (const o of others) {
      if (placementsCollide(gm, o.gm, spacing + 0.25)) return false;
    }
    return true;
  };

  if (!isValidAt(selPl.cx, selPl.cy)) {
    toast("当前位置存在重叠/越界，请先拖到空白处再点紧凑贴合", true);
    return;
  }

  pushUndoSnapshot();
  // Slide left (X-) then down (Y-) with coarse-to-fine steps
  for (const step of [20, 5, 1]) {
    while (isValidAt(selPl.cx - step, selPl.cy)) selPl.cx = Number((selPl.cx - step).toFixed(2));
    while (isValidAt(selPl.cx, selPl.cy - step)) selPl.cy = Number((selPl.cy - step).toFixed(2));
    while (isValidAt(selPl.cx - step, selPl.cy)) selPl.cx = Number((selPl.cx - step).toFixed(2));
  }
  recomputeSheetCollisionsAndKPIs();
  renderNestSidebars();
  drawNestCanvas();
  toast("已向左下自动紧凑贴合");
}

// -------------------- Event Bindings --------------------
function bindEvents() {
  // Top Step Tabs
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!btn.disabled) switchStep(Number(btn.dataset.step));
    });
  });

  // Step 1 Dropzone & File Input
  const dz = document.getElementById("pdfDropzone");
  const fi = document.getElementById("pdfFileInput");
  dz.addEventListener("click", () => fi.click());
  fi.addEventListener("change", (e) => {
    if (e.target.files[0]) uploadUserPdf(e.target.files[0]);
    fi.value = "";
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files[0]) uploadUserPdf(e.dataTransfer.files[0]);
  });

  // Step 2: PDF Viewer Controls & Box-Extract
  document.getElementById("btnPdfFit").addEventListener("click", fitPdfCanvas);
  document.getElementById("btnPdfZoomIn").addEventListener("click", () => {
    state.pdfView.scale *= 1.25;
    drawPdfCanvas();
  });
  document.getElementById("btnPdfZoomOut").addEventListener("click", () => {
    state.pdfView.scale /= 1.25;
    drawPdfCanvas();
  });
  document.getElementById("btnPdfRotate").addEventListener("click", async () => {
    if (!state.sessionId) return;
    toast("正在旋转图纸并重新映射坐标...");
    const res = await fetch(`/api/session/${state.sessionId}/rotate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delta_deg: 90 }),
    });
    if (res.ok) {
      await applyLoadedSession(await res.json());
    }
  });

  const btnBoxExtract = document.getElementById("btnToggleBoxExtract");
  const setBoxExtractMode = (on) => {
    state.boxExtractMode = on;
    state.cropDrag = null;
    btnBoxExtract.classList.toggle("active", on);
    document.getElementById("cropHintBanner").hidden = !on;
    document.getElementById("pdfCanvas").style.cursor = on ? "crosshair" : "grab";
    drawPdfCanvas();
  };
  btnBoxExtract.addEventListener("click", () => setBoxExtractMode(!state.boxExtractMode));

  const pdfCvs = document.getElementById("pdfCanvas");
  pdfCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = pdfCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    state.pdfView.tx = mx - (mx - state.pdfView.tx) * factor;
    state.pdfView.ty = my - (my - state.pdfView.ty) * factor;
    state.pdfView.scale *= factor;
    drawPdfCanvas();
  });

  pdfCvs.addEventListener("mousedown", (e) => {
    const rect = pdfCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    if (state.boxExtractMode && e.button === 0) {
      state.cropDrag = { startX: mx, startY: my, curX: mx, curY: my };
    } else {
      state.pdfView.dragging = true;
      state.pdfView.lastX = e.clientX;
      state.pdfView.lastY = e.clientY;
    }
  });

  window.addEventListener("mousemove", (e) => {
    if (state.cropDrag) {
      const rect = pdfCvs.getBoundingClientRect();
      state.cropDrag.curX = e.clientX - rect.left;
      state.cropDrag.curY = e.clientY - rect.top;
      drawPdfCanvas();
    } else if (state.pdfView.dragging) {
      state.pdfView.tx += e.clientX - state.pdfView.lastX;
      state.pdfView.ty += e.clientY - state.pdfView.lastY;
      state.pdfView.lastX = e.clientX;
      state.pdfView.lastY = e.clientY;
      drawPdfCanvas();
    }
  });

  window.addEventListener("mouseup", async () => {
    state.pdfView.dragging = false;
    if (state.cropDrag && state.pdfImg && state.sessionId) {
      const { startX, startY, curX, curY } = state.cropDrag;
      setBoxExtractMode(false);
      if (Math.abs(curX - startX) > 12 && Math.abs(curY - startY) > 12) {
        const img = state.pdfImg;
        const ix0 = (Math.min(startX, curX) - state.pdfView.tx) / (state.pdfView.scale * img.width);
        const iy0 = (Math.min(startY, curY) - state.pdfView.ty) / (state.pdfView.scale * img.height);
        const ix1 = (Math.max(startX, curX) - state.pdfView.tx) / (state.pdfView.scale * img.width);
        const iy1 = (Math.max(startY, curY) - state.pdfView.ty) / (state.pdfView.scale * img.height);
        toast("正在提取框选区域内的 CAD 几何...");
        const res = await fetch(`/api/session/${state.sessionId}/extract-region`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ crop_bbox: [ix0, iy0, ix1, iy1] }),
        });
        if (res.ok) {
          const data = await res.json();
          if (data.parts && data.parts.length > 0) {
            for (const np of data.parts) {
              np.name = `框选零件-${state.parts.length + 1}`;
              state.parts.push(np);
            }
            state.selectedPartId = data.parts[0].id;
            renderPartList();
            populatePartInspector();
            fitCadCanvas();
            drawPdfCanvas();
            toast(`已从框选区域提取 ${data.parts.length} 个零件`);
          } else {
            toast("框选区域内未检测到闭合矢量轮廓", true);
          }
        }
      }
    }
  });

  // Step 2: Single-Part CAD Canvas pan/zoom & click-to-select hole
  const cadCvs = document.getElementById("cadCanvas");
  cadCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = cadCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    state.cadView.tx = mx - (mx - state.cadView.tx) * factor;
    state.cadView.ty = my - (my - state.cadView.ty) * factor;
    state.cadView.scale *= factor;
    drawCadCanvas();
  });

  let cadDownPos = null;
  cadCvs.addEventListener("mousedown", (e) => {
    state.cadView.dragging = true;
    state.cadView.lastX = e.clientX;
    state.cadView.lastY = e.clientY;
    cadDownPos = { x: e.clientX, y: e.clientY };
  });
  window.addEventListener("mousemove", (e) => {
    if (state.cadView.dragging) {
      state.cadView.tx += e.clientX - state.cadView.lastX;
      state.cadView.ty += e.clientY - state.cadView.lastY;
      state.cadView.lastX = e.clientX;
      state.cadView.lastY = e.clientY;
      drawCadCanvas();
    }
  });
  window.addEventListener("mouseup", (e) => {
    if (state.cadView.dragging && cadDownPos) {
      const moved = Math.hypot(e.clientX - cadDownPos.x, e.clientY - cadDownPos.y);
      if (moved < 4 && e.target === cadCvs) {
        // Hit-test inner holes
        const p = getSelectedPart();
        if (p && p.holes.length) {
          const rect = cadCvs.getBoundingClientRect();
          const [cx, cy] = screenToCad(e.clientX - rect.left, e.clientY - rect.top);
          let hit = null;
          for (const h of p.holes) {
            if (h.points && pointInPoly([cx, cy], h.points)) {
              hit = h.id;
              break;
            }
          }
          state.selectedHoleId = hit;
          document.getElementById("btnDeleteSelectedHole").disabled = !hit;
          renderHoleList(p);
          drawCadCanvas();
        }
      }
    }
    state.cadView.dragging = false;
    cadDownPos = null;
  });

  document.getElementById("chkShowCadDims").addEventListener("change", (e) => {
    state.cadView.showDims = e.target.checked;
    drawCadCanvas();
  });
  document.getElementById("btnCadFit").addEventListener("click", fitCadCanvas);
  document.getElementById("btnPartRot90").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    rotatePartGeometry90(p);
    populatePartInspector();
    renderPartList();
    fitCadCanvas();
  });
  document.getElementById("btnPartFlipH").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    flipPartGeometryH(p);
    populatePartInspector();
    drawCadCanvas();
  });
  document.getElementById("btnAddCircleHole").addEventListener("click", () => openHoleModal(null));
  document.getElementById("btnAddHoleInline").addEventListener("click", () => openHoleModal(null));
  document.getElementById("btnDeleteSelectedHole").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p || !state.selectedHoleId) return;
    p.holes = p.holes.filter((h) => h.id !== state.selectedHoleId);
    state.selectedHoleId = null;
    recalcPartLocal(p);
    populatePartInspector();
    renderPartList();
    drawCadCanvas();
  });

  document.getElementById("btnExportPartDxf").addEventListener("click", async () => {
    const p = getSelectedPart();
    if (!p) return;
    const res = await fetch("/api/export/part-dxf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ part: p }),
    });
    if (res.ok) {
      const fname = `${p.name}.dxf`;
      if (window.pywebview && window.pywebview.api) {
        const text = await res.text();
        const saved = await window.pywebview.api.save_text_file(fname, text, "CAD DXF 文件 (*.dxf)");
        if (saved && saved.saved) toast(`已保存至: ${saved.path}`);
      } else {
        const blob = await res.blob();
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = fname;
        a.click();
        toast(`已导出单件 DXF: ${fname}`);
      }
    }
  });

  // Step 2: Right Inspector Live Bindings
  for (const [id, field, isNum] of [
    ["inpPartName", "name", false],
    ["inpPartMaterial", "material", false],
    ["inpPartThickness", "thickness", true],
    ["inpPartQty", "quantity", true],
  ]) {
    document.getElementById(id).addEventListener("input", (e) => {
      const p = getSelectedPart();
      if (!p) return;
      p[field] = isNum ? Math.max(0.1, Number(e.target.value) || 1) : e.target.value;
      if (field === "quantity") p.quantity = Math.max(1, Math.round(p.quantity));
      if (field === "thickness") recalcPartLocal(p);
      updatePartMetricsDisplay(p);
      renderPartList();
    });
  }

  document.getElementById("chkIncludeNesting").addEventListener("change", (e) => {
    const p = getSelectedPart();
    if (!p) return;
    p.include_in_nesting = e.target.checked;
  });

  // Aspect-locked dimension calibration inputs
  const inpW = document.getElementById("inpCalibW");
  const inpH = document.getElementById("inpCalibH");
  inpW.addEventListener("input", () => {
    const p = getSelectedPart();
    if (p && document.getElementById("chkLockAspect").checked && p.width_mm > 0) {
      const ratio = (Number(inpW.value) || p.width_mm) / p.width_mm;
      inpH.value = Number((p.height_mm * ratio).toFixed(2));
    }
  });
  inpH.addEventListener("input", () => {
    const p = getSelectedPart();
    if (p && document.getElementById("chkLockAspect").checked && p.height_mm > 0) {
      const ratio = (Number(inpH.value) || p.height_mm) / p.height_mm;
      inpW.value = Number((p.width_mm * ratio).toFixed(2));
    }
  });

  document.querySelectorAll(".chip-btn[data-mult]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = getSelectedPart();
      if (!p) return;
      const m = Number(btn.dataset.mult);
      scalePartGeometry(p, m, m);
      populatePartInspector();
      renderPartList();
      fitCadCanvas();
      toast(`已按比例 ×${m} 缩放零件尺寸`);
    });
  });

  document.getElementById("btnApplySizeCalib").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    const targetW = Number(inpW.value);
    const targetH = Number(inpH.value);
    if (targetW > 0.5 && targetH > 0.5 && p.width_mm > 0 && p.height_mm > 0) {
      scalePartGeometry(p, targetW / p.width_mm, targetH / p.height_mm);
      populatePartInspector();
      renderPartList();
      fitCadCanvas();
      toast(`尺寸已校准为 ${p.width_mm} × ${p.height_mm} mm`);
    }
  });

  // Confirm / Ignore / Next buttons
  document.getElementById("btnIgnorePart").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    p.status = p.status === "ignored" ? "pending" : "ignored";
    p.include_in_nesting = p.status !== "ignored";
    populatePartInspector();
    renderPartList();
  });

  document.getElementById("btnConfirmCurPart").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    p.status = "confirmed";
    p.include_in_nesting = true;

    // Jump to next pending part if any
    const nextPending = state.parts.find((x) => x.status === "pending");
    if (nextPending) {
      state.selectedPartId = nextPending.id;
      state.selectedHoleId = null;
      renderPartList();
      populatePartInspector();
      fitCadCanvas();
      drawPdfCanvas();
      toast("当前零件已确认，已切换至下一个待确认零件");
    } else {
      renderPartList();
      populatePartInspector();
      toast("所有零件均已确认！可点击左下角进入自动排版");
    }
  });

  document.getElementById("btnConfirmAllAndNest").addEventListener("click", () => {
    for (const p of state.parts) {
      if (p.status === "pending") {
        p.status = "confirmed";
        p.include_in_nesting = true;
      }
    }
    renderPartList();
    populatePartInspector();
    runAutoNesting();
  });

  // Modals (Hole & Parametric Part)
  document.getElementById("btnCancelModal").addEventListener("click", closeModals);
  document.getElementById("btnCancelParamModal").addEventListener("click", closeModals);
  document.getElementById("btnSaveHoleModal").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    const cx = Number(document.getElementById("modalHoleX").value) || 0;
    const cy = Number(document.getElementById("modalHoleY").value) || 0;
    const d = Math.max(0.5, Number(document.getElementById("modalHoleD").value) || 10);
    if (state.editingHoleId) {
      const h = p.holes.find((x) => x.id === state.editingHoleId);
      if (h) {
        h.type = "circle";
        h.cx = cx;
        h.cy = cy;
        h.diameter = d;
        h.points = makeCirclePoints(cx, cy, d);
      }
    } else {
      p.holes.push({
        id: uid("hole"),
        type: "circle",
        cx,
        cy,
        diameter: d,
        points: makeCirclePoints(cx, cy, d),
      });
    }
    recalcPartLocal(p);
    closeModals();
    populatePartInspector();
    renderPartList();
    drawCadCanvas();
  });

  document.getElementById("btnNewParamPart").addEventListener("click", () => {
    document.getElementById("modalBackdrop").hidden = false;
    document.getElementById("modalHoleCard").hidden = true;
    document.getElementById("modalParamPartCard").hidden = false;
  });

  document.getElementById("paramShapeType").addEventListener("change", (e) => {
    const isRing = e.target.value === "ring";
    document.getElementById("lblParamDim1").textContent = isRing ? "外径 Ø (mm)" : "宽度 X (mm)";
    document.getElementById("lblParamDim2").parentElement.style.display = isRing ? "none" : "";
  });

  document.getElementById("btnCreateParamPart").addEventListener("click", () => {
    const shape = document.getElementById("paramShapeType").value;
    const name = document.getElementById("paramPartName").value || "手动零件";
    const d1 = Math.max(5, Number(document.getElementById("paramDim1").value) || 200);
    const d2 = Math.max(5, Number(document.getElementById("paramDim2").value) || 300);
    const hd = Math.max(0, Number(document.getElementById("paramHoleD").value) || 0);

    let outer = [];
    const holes = [];
    let cx = d1 * 0.5, cy = d2 * 0.5;
    if (shape === "ring") {
      cx = d1 * 0.5;
      cy = d1 * 0.5;
      outer = makeCirclePoints(cx, cy, d1, 64);
    } else {
      outer = [
        [0, 0],
        [d1, 0],
        [d1, d2],
        [0, d2],
      ];
    }
    if (hd > 0 && hd < Math.min(d1, shape === "ring" ? d1 : d2)) {
      holes.push({
        id: uid("hole"),
        type: "circle",
        cx,
        cy,
        diameter: hd,
        points: makeCirclePoints(cx, cy, hd, 48),
      });
    }
    const basePart = getSelectedPart();
    const newP = {
      id: uid("part"),
      name,
      material: basePart ? basePart.material : "Q235B",
      thickness: basePart ? basePart.thickness : 12,
      quantity: 4,
      status: "pending",
      include_in_nesting: true,
      pdf_bbox: null,
      outer,
      holes,
    };
    recalcPartLocal(newP);
    state.parts.push(newP);
    state.selectedPartId = newP.id;
    closeModals();
    renderPartList();
    populatePartInspector();
    fitCadCanvas();
  });

  // ==================== Step 3 Nesting Events ====================
  document.getElementById("selSheetPreset").addEventListener("change", (e) => {
    const v = e.target.value;
    if (v !== "custom") {
      const [w, h] = v.split("x").map(Number);
      document.getElementById("inpSheetW").value = w;
      document.getElementById("inpSheetH").value = h;
    }
  });

  document.getElementById("btnRunAutoNest").addEventListener("click", runAutoNesting);
  document.getElementById("btnNestFit").addEventListener("click", fitNestCanvas);
  document.getElementById("btnNestUndo").addEventListener("click", popUndoSnapshot);
  document.getElementById("btnNestSnapBL").addEventListener("click", snapSelectedPlacementBottomLeft);

  document.getElementById("btnAddEmptySheet").addEventListener("click", () => {
    const g = getActiveGroup();
    if (!g) return;
    pushUndoSnapshot();
    g.sheets.push({
      sheet_index: g.sheets.length + 1,
      utilization_pct: 0,
      part_count: 0,
      placements: [],
    });
    state.activeSheetIdx = g.sheets.length - 1;
    state.selectedPlacementUid = null;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  });

  const rotateSelectedPl = (deltaDeg) => {
    const sheet = getActiveSheet();
    if (!sheet || !state.selectedPlacementUid) return;
    const pl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
    if (!pl) return;
    pushUndoSnapshot();
    pl.angle = Number((((pl.angle + deltaDeg) % 360) + 360) % 360);
    recomputeSheetCollisionsAndKPIs();
    drawNestCanvas();
  };

  document.getElementById("btnNestRotLeft90").addEventListener("click", () => rotateSelectedPl(90));
  document.getElementById("btnNestRotRight90").addEventListener("click", () => rotateSelectedPl(-90));
  document.getElementById("btnNestRot15").addEventListener("click", () => rotateSelectedPl(15));

  document.getElementById("btnNestDuplicate").addEventListener("click", () => {
    const sheet = getActiveSheet();
    if (!sheet || !state.selectedPlacementUid) return;
    const pl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
    if (!pl) return;
    pushUndoSnapshot();
    const copy = { ...pl, uid: uid("pl"), cx: pl.cx + 45, cy: pl.cy + 45 };
    sheet.placements.push(copy);
    state.selectedPlacementUid = copy.uid;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  });

  const deleteSelectedPl = () => {
    const sheet = getActiveSheet();
    if (!sheet || !state.selectedPlacementUid) return;
    pushUndoSnapshot();
    sheet.placements = sheet.placements.filter((x) => x.uid !== state.selectedPlacementUid);
    state.selectedPlacementUid = null;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  };
  document.getElementById("btnNestDeletePl").addEventListener("click", deleteSelectedPl);

  // Numeric X/Y/Angle manual tweak inputs
  for (const [id, key] of [
    ["inpPlX", "cx"],
    ["inpPlY", "cy"],
    ["inpPlAngle", "angle"],
  ]) {
    document.getElementById(id).addEventListener("change", () => pushUndoSnapshot());
    document.getElementById(id).addEventListener("input", (e) => {
      const sheet = getActiveSheet();
      if (!sheet || !state.selectedPlacementUid) return;
      const pl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
      if (!pl) return;
      pl[key] = Number(e.target.value) || 0;
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    });
  }

  for (const id of ["inpSheetMargin", "inpPartSpacing"]) {
    document.getElementById(id).addEventListener("input", () => {
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    });
  }

  // Interactive Nesting Canvas: Drag Part, Drag Rotation Knob, Pan & Zoom!
  const nestCvs = document.getElementById("nestCanvas");
  nestCvs.addEventListener("contextmenu", (e) => e.preventDefault());

  nestCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = nestCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.16 : 1 / 1.16;
    state.nestView.tx = mx - (mx - state.nestView.tx) * factor;
    state.nestView.ty = my - (my - state.nestView.ty) * factor;
    state.nestView.scale *= factor;
    drawNestCanvas();
  });

  nestCvs.addEventListener("mousedown", (e) => {
    const sheet = getActiveSheet();
    if (!sheet) return;
    const rect = nestCvs.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const partsMap = getPartsByIdMap();

    // Right or middle button -> always pan
    if (e.button === 1 || e.button === 2) {
      state.nestView.panning = true;
      state.nestView.lastX = e.clientX;
      state.nestView.lastY = e.clientY;
      return;
    }

    // 1. Check if clicking rotation handle knob of currently selected part
    if (state.selectedPlacementUid) {
      const selPl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
      if (selPl && partsMap[selPl.part_id]) {
        const [hx, hy] = getSelectedRotationHandleScreenPos(selPl, partsMap[selPl.part_id]);
        if (Math.hypot(sx - hx, sy - hy) <= 11) {
          pushUndoSnapshot();
          state.nestView.rotatingPart = true;
          return;
        }
      }
    }

    // 2. Hit-test placed parts (allow clicking anywhere inside outer contour, preferring smallest outer area if nested inside a hole!)
    const [wx, wy] = screenToNest(sx, sy);
    let hitPl = null;
    let bestArea = Infinity;
    for (let i = sheet.placements.length - 1; i >= 0; i--) {
      const pl = sheet.placements[i];
      const part = partsMap[pl.part_id];
      if (!part) continue;
      const gm = getPlacementWorldGeometry(pl, part);
      if (
        wx >= gm.aabb[0] &&
        wx <= gm.aabb[2] &&
        wy >= gm.aabb[1] &&
        wy <= gm.aabb[3] &&
        pointInPoly([wx, wy], gm.outer)
      ) {
        const boxArea = (gm.aabb[2] - gm.aabb[0]) * (gm.aabb[3] - gm.aabb[1]);
        if (boxArea < bestArea) {
          bestArea = boxArea;
          hitPl = pl;
        }
      }
    }

    if (hitPl) {
      pushUndoSnapshot();
      state.selectedPlacementUid = hitPl.uid;
      state.nestView.draggingPart = true;
      state.nestView.dragOffsetMmX = wx - hitPl.cx;
      state.nestView.dragOffsetMmY = wy - hitPl.cy;
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    } else {
      state.selectedPlacementUid = null;
      state.nestView.panning = true;
      state.nestView.lastX = e.clientX;
      state.nestView.lastY = e.clientY;
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    }
  });

  window.addEventListener("mousemove", (e) => {
    const sheet = getActiveSheet();
    if (state.nestView.draggingPart && sheet && state.selectedPlacementUid) {
      const rect = nestCvs.getBoundingClientRect();
      const [wx, wy] = screenToNest(e.clientX - rect.left, e.clientY - rect.top);
      const pl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
      if (pl) {
        pl.cx = Number((wx - state.nestView.dragOffsetMmX).toFixed(1));
        pl.cy = Number((wy - state.nestView.dragOffsetMmY).toFixed(1));
        recomputeSheetCollisionsAndKPIs();
        drawNestCanvas();
      }
    } else if (state.nestView.rotatingPart && sheet && state.selectedPlacementUid) {
      const rect = nestCvs.getBoundingClientRect();
      const [wx, wy] = screenToNest(e.clientX - rect.left, e.clientY - rect.top);
      const pl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
      if (pl) {
        // Angle relative to +Y (top handle at angle=0 points straight up +Y!)
        let deg = (Math.atan2(wy - pl.cy, wx - pl.cx) * 180) / Math.PI - 90;
        deg = ((deg % 360) + 360) % 360;
        if (!e.shiftKey) {
          // Snap to nearest 5° when within 2° for crisp manual alignment (hold Shift for free 0.1°)
          const nearest15 = Math.round(deg / 15) * 15;
          if (Math.abs(deg - nearest15) < 2.2) deg = nearest15 % 360;
        }
        pl.angle = Number(deg.toFixed(1));
        recomputeSheetCollisionsAndKPIs();
        drawNestCanvas();
      }
    } else if (state.nestView.panning) {
      state.nestView.tx += e.clientX - state.nestView.lastX;
      state.nestView.ty += e.clientY - state.nestView.lastY;
      state.nestView.lastX = e.clientX;
      state.nestView.lastY = e.clientY;
      drawNestCanvas();
    }
  });

  window.addEventListener("mouseup", () => {
    if (state.nestView.draggingPart || state.nestView.rotatingPart) {
      renderNestSidebars();
    }
    state.nestView.draggingPart = false;
    state.nestView.rotatingPart = false;
    state.nestView.panning = false;
  });

  // Keyboard shortcuts (ESC, Delete, R to rotate 90°, Ctrl+Z to undo)
  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
    if (e.key === "Escape" && state.boxExtractMode) {
      setBoxExtractMode(false);
    }
    if (state.step === 3) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        popUndoSnapshot();
      } else if (e.key === "Delete" || e.key === "Backspace") {
        if (state.selectedPlacementUid) {
          e.preventDefault();
          deleteSelectedPl();
        }
      } else if (e.key.toLowerCase() === "r" && state.selectedPlacementUid) {
        rotateSelectedPl(90);
      }
    } else if (state.step === 2 && (e.key === "Delete" || e.key === "Backspace") && state.selectedHoleId) {
      document.getElementById("btnDeleteSelectedHole").click();
    }
  });

  // Export Full Sheet DXF & CSV
  document.getElementById("btnExportSheetDxf").addEventListener("click", async () => {
    const g = getActiveGroup();
    if (!g) return;
    const res = await fetch("/api/export/sheet-dxf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ group: g, parts: state.parts }),
    });
    if (res.ok) {
      const fname = `钢板排版_${g.group_key}.dxf`;
      if (window.pywebview && window.pywebview.api) {
        const text = await res.text();
        const saved = await window.pywebview.api.save_text_file(fname, text, "CAD DXF 文件 (*.dxf)");
        if (saved && saved.saved) toast(`已保存至: ${saved.path}`);
      } else {
        const blob = await res.blob();
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = fname;
        a.click();
        toast(`已导出整板排版 DXF: ${fname}`);
      }
    }
  });

  document.getElementById("btnExportCsv").addEventListener("click", async () => {
    const g = getActiveGroup();
    if (!g) return;
    const partsMap = getPartsByIdMap();
    const rows = [
      ["材质", "板厚(mm)", "钢板规格(mm)", "钢板序号", "该板利用率(%)", "零件名称", "外形尺寸(mm)", "单重(kg)", "放置中心X(mm)", "放置中心Y(mm)", "旋转角度(°)"],
    ];
    for (const s of g.sheets) {
      for (const pl of s.placements) {
        const pt = partsMap[pl.part_id] || {};
        rows.push([
          g.material,
          g.thickness,
          `${g.sheet_width}x${g.sheet_height}`,
          `#${s.sheet_index}`,
          s.utilization_pct,
          pl.part_name,
          `${pt.width_mm || ""}x${pt.height_mm || ""}`,
          pt.weight_kg || "",
          pl.cx,
          pl.cy,
          pl.angle,
        ]);
      }
    }
    const csvContent = "\uFEFF" + rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\r\n");
    const fname = `排版汇总数据_${g.group_key}.csv`;
    if (window.pywebview && window.pywebview.api) {
      const saved = await window.pywebview.api.save_text_file(fname, csvContent, "CSV 表格文件 (*.csv)");
      if (saved && saved.saved) toast(`已保存至: ${saved.path}`);
    } else {
      const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      a.click();
      toast("已导出 Excel 可直接打开的 CSV 汇总表");
    }
  });

  window.addEventListener("resize", () => {
    if (state.step === 2) resizeStage2Canvases();
    if (state.step === 3) resizeNestCanvas();
  });
}

// Init
document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  loadSamplesList();
});
