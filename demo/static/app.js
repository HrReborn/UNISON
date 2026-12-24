/* =========================================================================
   UNISON 智能识图 · 零件核对 · 自动套料 · 报价模板 · 合同一体化前端工作台
   ========================================================================= */

const STEEL_DENSITY = 7.85;

const state = {
  step: 1,
  sessionId: null,
  taskNo: "",
  taskTitle: "",
  customerName: "",
  files: [],            // Batch uploaded drawings [{ file_id, filename, file_type, preview_url, ... }]
  activeFileId: null,
  pdfImgCache: {},      // file_id -> HTMLImageElement
  pdfImg: null,

  parts: [],
  selectedPartId: null,
  selectedHoleId: null,
  editingHoleId: null,

  pdfView: { scale: 1, tx: 0, ty: 0, dragging: false, lastX: 0, lastY: 0 },
  boxExtractMode: false,
  cropDrag: null,

  cadView: { scale: 1, tx: 0, ty: 0, dragging: false, lastX: 0, lastY: 0, showDims: true },

  // Step 3: Nesting
  nestGroups: [],
  nestingRevision: 0,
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
  collisions: new Set(),
  undoStack: [],

  // Step 4 & 5: Templates, Equipment, Quotations & Contracts
  templates: [],
  equipCatalog: [],
  equipPresets: [],
  currentQuote: null,
  currentContract: null,
  equipModalTarget: "quote", // "quote" | "contract"
  equipModalDraft: [],
};

// -------------------- Utilities & Native Desktop Save Helpers --------------------
function toast(msg, isError = false) {
  const wrap = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " error" : "");
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

function uid(prefix = "id") {
  return `${prefix}-${Math.random().toString(36).slice(2, 9)}`;
}

async function showRequestError(res, fallback) {
  const { detail } = await res.json().catch(() => ({}));
  toast(typeof detail === "string" && detail ? detail : fallback, true);
}

function isIncluded(p) {
  return p.status !== "ignored" && p.include_in_nesting !== false;
}

function reviewReasons(p) {
  return Array.isArray(p.review_reasons) ? p.review_reasons : [];
}

function needsSingleCheck(p) {
  return p.needs_calibration === true || (p.status !== "confirmed" && reviewReasons(p).length > 0);
}

function checkReadyForProcessing() {
  const parts = state.parts.filter(isIncluded);
  if (!parts.length) {
    toast("请先勾选要排版和报价的零件", true);
    return false;
  }
  const pending = parts.find((p) => p.needs_calibration || p.status !== "confirmed");
  if (!pending) return true;
  toast(`请先在「CAD零件核对」中${pending.needs_calibration ? "校准尺寸并" : ""}确认「${pending.name}」`, true);
  return false;
}

function arrayBufferToBase64(buffer) {
  let binary = "";
  const bytes = new Uint8Array(buffer);
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

async function saveDownloadedResponse(res, defaultFilename, fileTypeDesc, isBinary = true) {
  if (window.pywebview && window.pywebview.api) {
    if (isBinary && window.pywebview.api.save_binary_file) {
      const buf = await res.arrayBuffer();
      const b64 = arrayBufferToBase64(buf);
      const out = await window.pywebview.api.save_binary_file(defaultFilename, b64, fileTypeDesc);
      if (out && out.saved) toast(`已保存至: ${out.path}`);
      return;
    } else if (!isBinary && window.pywebview.api.save_text_file) {
      const txt = await res.text();
      const out = await window.pywebview.api.save_text_file(defaultFilename, txt, fileTypeDesc);
      if (out && out.saved) toast(`已保存至: ${out.path}`);
      return;
    }
  }
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = defaultFilename;
  a.click();
  toast(`已导出: ${defaultFilename}`);
}

function amountToRmbUpperJS(amount) {
  if (amount < 0) return "负" + amountToRmbUpperJS(-amount);
  const val = Math.round((Number(amount) || 0) * 100);
  if (val === 0) return "零元整";
  const digits = "零壹贰叁肆伍陆柒捌玖";
  const intUnits = ["", "拾", "佰", "仟"];
  const secUnits = ["", "万", "亿", "兆"];
  const intPart = Math.floor(val / 100);
  const fracPart = val % 100;
  const jiao = Math.floor(fracPart / 10);
  const fen = fracPart % 10;

  let res = "";
  if (intPart > 0) {
    let s = String(intPart);
    const groups = [];
    while (s.length > 0) {
      groups.push(s.slice(-4));
      s = s.slice(0, -4);
    }
    let zeroFlag = false;
    for (let gIdx = groups.length - 1; gIdx >= 0; gIdx--) {
      const grp = groups[gIdx];
      const grpVal = Number(grp);
      if (grpVal === 0) {
        zeroFlag = true;
        continue;
      }
      if ((zeroFlag || (grp.length === 4 && grp[0] === "0")) && res) res += "零";
      zeroFlag = false;
      let innerZero = false;
      let started = false;
      for (let i = 0; i < grp.length; i++) {
        const d = Number(grp[i]);
        const pos = grp.length - 1 - i;
        if (d === 0) {
          if (started) innerZero = true;
        } else {
          if (innerZero) {
            res += "零";
            innerZero = false;
          }
          res += digits[d] + intUnits[pos];
          started = true;
        }
      }
      res += secUnits[gIdx];
    }
    res += "元";
  }
  if (fracPart === 0) {
    res += "整";
  } else {
    if (jiao > 0) res += digits[jiao] + "角";
    else if (intPart > 0) res += "零";
    if (fen > 0) res += digits[fen] + "分";
  }
  return res;
}

// -------------------- Geometry Helpers --------------------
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
    pts.push([Number((cx + r * Math.cos(a)).toFixed(2)), Number((cy + r * Math.sin(a)).toFixed(2))]);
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
  markPartChanged(part);
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [x, y] of part.outer) {
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  if (Math.abs(minX) > 1e-3 || Math.abs(minY) > 1e-3) {
    part.outer = part.outer.map(([x, y]) => [Number((x - minX).toFixed(2)), Number((y - minY).toFixed(2))]);
    for (const h of part.holes || []) {
      if (h.type === "circle") {
        h.cx = Number((h.cx - minX).toFixed(2));
        h.cy = Number((h.cy - minY).toFixed(2));
      }
      if (h.points) {
        h.points = h.points.map(([x, y]) => [Number((x - minX).toFixed(2)), Number((y - minY).toFixed(2))]);
      }
    }
    maxX -= minX;
    maxY -= minY;
  }
  part.width_mm = Number(Math.max(0.1, maxX).toFixed(2));
  part.height_mm = Number(Math.max(0.1, maxY).toFixed(2));

  const outerArea = part.circular_outer ? Math.PI * (part.width_mm / 2) ** 2 : Math.abs(polygonSignedArea(part.outer));
  const perimeter = part.circular_outer ? Math.PI * part.width_mm : polygonPerimeter(part.outer);
  let holeArea = 0, holePerim = 0;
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
  const netArea = Math.max(0, outerArea - holeArea);
  part.net_area_mm2 = Number(netArea.toFixed(1));
  part.cut_length_mm = Number((perimeter + holePerim).toFixed(1));
  part.weight_kg = Number((netArea * Math.max(0.1, Number(part.thickness) || 10) * STEEL_DENSITY * 1e-6).toFixed(3));
}

// -------------------- Step Switching --------------------
function switchStep(step) {
  state.step = step;
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.step) === step);
  });
  for (let i = 1; i <= 5; i++) {
    document.getElementById(`viewStep${i}`).classList.toggle("active", step === i);
  }
  if (step === 1) {
    loadTaskHistoryList();
  } else if (step === 2) {
    requestAnimationFrame(() => {
      resizeStage2Canvases();
      fitPdfCanvas();
      fitCadCanvas();
    });
  } else if (step === 3) {
    renderNestSidebars();
    recomputeSheetCollisionsAndKPIs();
    requestAnimationFrame(() => {
      resizeNestCanvas();
      fitNestCanvas();
    });
  } else if (step === 4) {
    loadQuoteHistoryList();
    if (!state.currentQuote) initBlankQuotationIfEmpty();
  } else if (step === 5) {
    loadContractHistoryList();
  }
}

function updateTopBadges() {
  const activeParts = state.parts.filter(isIncluded);
  const confirmedParts = activeParts.filter((p) => p.status === "confirmed" && !p.needs_calibration);
  const manualCount = activeParts.filter(needsSingleCheck).length;
  const batch = document.getElementById("btnConfirmAllAndNest");
  batch.disabled = !activeParts.length || manualCount > 0;
  batch.textContent = manualCount ? `请先逐件核对（剩余 ${manualCount} 件）` : "确认勾选件并自动排版 →";
  document.getElementById("badgeFileCount").textContent = String(state.files.length);
  document.getElementById("badgeConfirmCount").textContent = `${confirmedParts.length}/${activeParts.length}`;
  document.getElementById("tabStep2").disabled = state.files.length === 0 && state.parts.length === 0;
  document.getElementById("tabStep3").disabled = activeParts.length === 0;
  document.getElementById("btnGoStep2FromQueue").disabled = state.files.length === 0 && state.parts.length === 0;
  document.getElementById("queuePartCountLabel").textContent = String(state.parts.length);
}

// =========================================================================
// STEP 1: BATCH MULTI-FORMAT UPLOAD, SAMPLES & TASK HISTORY
// =========================================================================

async function loadSamplesList() {
  const grid = document.getElementById("sampleListGrid");
  try {
    const res = await fetch("/api/samples");
    const data = await res.json();
    const noteEl = document.getElementById("dwgConverterStatusNote");
    noteEl.textContent = data.dwg_converter_ready
      ? `✓ 已就绪 DWG 矢量转换器`
      : "DWG 转换器未配置，内嵌缩略图仅供预览，无法提取零件";

    grid.innerHTML = "";
    for (const item of data.samples || []) {
      const div = document.createElement("div");
      div.className = "sample-item";
      div.innerHTML = `
        <label class="sample-left" onclick="event.stopPropagation()">
          <input type="checkbox" class="sample-chk" value="${item.filename}" ${item.file_type === "PDF" ? "" : ""} />
          <div>
            <div class="sample-name"><span class="type-tag ${item.file_type}">${item.file_type}</span> ${item.filename}</div>
            <div class="sample-meta">${item.size_kb} KB</div>
          </div>
        </label>
        <span class="sample-action" title="单独直接载入">单载 →</span>
      `;
      div.querySelector(".sample-action").addEventListener("click", (e) => {
        e.stopPropagation();
        loadSamplesBatch([item.filename], true);
      });
      div.addEventListener("click", () => {
        const chk = div.querySelector(".sample-chk");
        chk.checked = !chk.checked;
      });
      grid.appendChild(div);
    }
  } catch (err) {
    grid.innerHTML = `<div class="empty-hint">读取样本失败: ${err.message}</div>`;
  }
}

async function loadSamplesBatch(filenames, autoJumpStep2 = false) {
  if (!filenames || !filenames.length) {
    toast("请先勾选至少一份样本图纸", true);
    return;
  }
  const typedTitle = document.getElementById("inpTaskTitle").value.trim();
  const typedCustomer = document.getElementById("inpTaskCustomer").value.trim();
  toast(`正在批量解析 ${filenames.length} 份图纸...`);
  try {
    const res = await fetch("/api/load-samples-batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filenames,
        session_id: state.sessionId,
        title: typedTitle || undefined,
        customer_name: typedCustomer || undefined,
      }),
    });
    if (!res.ok) throw new Error((await res.json()).detail || "载入失败");
    const session = await res.json();
    await applySessionState(session, autoJumpStep2, true);
  } catch (err) {
    toast(err.message, true);
  }
}

async function uploadBatchFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const typedTitle = document.getElementById("inpTaskTitle").value.trim();
  const typedCustomer = document.getElementById("inpTaskCustomer").value.trim();
  toast(`正在批量上传并解析 ${fileList.length} 个文件...`);
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);
  if (state.sessionId) fd.append("session_id", state.sessionId);
  if (typedTitle) fd.append("title", typedTitle);
  if (typedCustomer) fd.append("customer_name", typedCustomer);

  try {
    const res = await fetch("/api/upload-batch", { method: "POST", body: fd });
    if (!res.ok) throw new Error((await res.json()).detail || "批量解析失败");
    const session = await res.json();
    await applySessionState(session, fileList.length === 1, true);
  } catch (err) {
    toast(err.message, true);
  }
}

async function applySessionState(session, jumpStep2 = false, importing = false) {
  const appending = importing && state.sessionId === session.session_id;
  const oldFiles = new Set(state.files.map((f) => f.file_id));
  state.sessionId = session.session_id;
  state.taskNo = session.task_no || "";
  state.taskTitle = session.title || "";
  state.customerName = session.customer_name || "";
  state.files = session.files || [];
  // Appending drawings must not replace unsaved corrections or locally added parts.
  const incoming = session.parts || [];
  state.parts = appending ? state.parts.concat(incoming.filter((p) => !oldFiles.has(p.source_file_id))) : incoming;
  resetNesting(importing ? [] : session.nesting?.groups || []);

  document.getElementById("inpTaskTitle").value = state.taskTitle;
  document.getElementById("inpTaskCustomer").value = state.customerName;

  state.pdfImgCache = {};
  const first = (appending && state.files.find((f) => !oldFiles.has(f.file_id))) || state.files[0];
  renderUploadedQueueTable();
  await selectSourceFile(first?.file_id ?? null);

  if (jumpStep2) {
    switchStep(2);
  }
  toast(`当前任务共 ${state.files.length} 份图纸，提取 ${state.parts.length} 个候选零件`);
}

async function selectSourceFile(fileId, part = state.parts.find((p) => p.source_file_id === fileId)) {
  state.activeFileId = fileId;
  state.selectedPartId = part?.id ?? null;
  state.selectedHoleId = null;
  state.pdfImg = null;
  setBoxExtractMode(false);
  renderSourceFileSelect();
  renderPartList();
  populatePartInspector();
  fitCadCanvas();
  if (fileId && await ensureFilePreviewLoaded(fileId)) fitPdfCanvas();
}

async function ensureFilePreviewLoaded(fileId) {
  const f = state.files.find((x) => x.file_id === fileId);
  if (!f) return null;
  const cacheKey = `${fileId}_${f.rotation || 0}`;
  if (state.pdfImgCache[cacheKey]) {
    state.pdfImg = state.pdfImgCache[cacheKey];
    return state.pdfImg;
  }
  return new Promise((resolve) => {
    const cache = state.pdfImgCache;
    const img = new Image();
    img.onload = () => {
      if (cache !== state.pdfImgCache || state.activeFileId !== fileId) return resolve(null);
      cache[cacheKey] = img;
      state.pdfImg = img;
      resolve(img);
    };
    img.onerror = () => {
      if (state.activeFileId === fileId && cache === state.pdfImgCache) toast("图纸预览加载失败", true);
      resolve(null);
    };
    img.src = f.preview_url + (f.preview_url.includes("?") ? "&" : "?") + "_t=" + Date.now();
  });
}

function renderUploadedQueueTable() {
  const box = document.getElementById("uploadedQueueBox");
  const tbody = document.getElementById("uploadedQueueTbody");
  document.getElementById("uploadedFilesCount").textContent = String(state.files.length);

  if (!state.files.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  tbody.innerHTML = "";

  for (const f of state.files) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><span class="type-tag ${f.file_type}">${f.file_type}</span></td>
      <td><strong>${f.filename}</strong></td>
      <td>${f.detected_scale_label}</td>
      <td>${f.parse_note}</td>
      <td><strong>${state.parts.filter((p) => p.source_file_id === f.file_id).length}</strong> 件</td>
      <td><button class="btn btn-xs btn-outline">查看核对</button></td>
    `;
    tr.querySelector("button").addEventListener("click", async () => {
      await selectSourceFile(f.file_id);
      switchStep(2);
    });
    tbody.appendChild(tr);
  }
}

async function saveCurrentTaskToDB() {
  if (!state.sessionId && !state.files.length && !state.parts.length) {
    toast("当前任务为空，请先导入图纸", true);
    return;
  }
  state.taskTitle = document.getElementById("inpTaskTitle").value.trim() || state.taskTitle || "出图任务";
  state.customerName = document.getElementById("inpTaskCustomer").value.trim();

  const res = await fetch("/api/tasks/save", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: state.sessionId,
      title: state.taskTitle,
      customer_name: state.customerName,
      parts: state.parts,
      nesting: { groups: state.nestGroups },
      status: state.nestGroups.length ? "已排版" : "核对中",
    }),
  });
  if (res.ok) {
    const data = await res.json();
    state.taskNo = data.task.task_no;
    toast(`任务已持久化保存: ${data.task.task_no}`);
    loadTaskHistoryList();
  }
}

async function loadTaskHistoryList() {
  const kw = document.getElementById("inpTaskSearch").value.trim();
  const res = await fetch(`/api/tasks?keyword=${encodeURIComponent(kw)}`);
  if (!res.ok) return;
  const data = await res.json();
  const box = document.getElementById("historyTaskList");
  box.innerHTML = "";

  if (!data.tasks || !data.tasks.length) {
    box.innerHTML = `<div class="empty-hint">暂无历史任务（点击右上角“💾 保存任务”可长期归档）</div>`;
    return;
  }
  for (const t of data.tasks) {
    const card = document.createElement("div");
    card.className = "part-card" + (t.id === state.sessionId ? " active" : "");
    card.innerHTML = `
      <div class="part-card-top">
        <span class="part-card-title">${t.title}</span>
        <span class="status-pill confirmed">${t.status}</span>
      </div>
      <div class="part-card-meta">
        <div>单号: ${t.task_no} ${t.customer_name ? "· " + t.customer_name : ""}</div>
        <div>图纸 ${t.file_count} 份 · 零件 ${t.part_count} 个</div>
        <div style="display:flex;justify-content:space-between;margin-top:3px">
          <span>${t.updated_at.slice(0, 16)}</span>
          <button class="icon-btn del-task" title="删除历史任务">🗑</button>
        </div>
      </div>
    `;
    card.addEventListener("click", async (e) => {
      if (e.target.closest(".del-task")) return;
      const r = await fetch(`/api/tasks/${t.id}`);
      if (r.ok) {
        await applySessionState(await r.json(), false);
        toast(`已载入历史任务: ${t.title}`);
      }
    });
    card.querySelector(".del-task").addEventListener("click", async (e) => {
      e.stopPropagation();
      await fetch(`/api/tasks/${t.id}`, { method: "DELETE" });
      loadTaskHistoryList();
    });
    box.appendChild(card);
  }
}

// =========================================================================
// STEP 2: DUAL-SCREEN MULTI-FILE PART CONFIRM & MANUAL GEOMETRY EDITOR
// =========================================================================

function renderSourceFileSelect() {
  const sel = document.getElementById("selActiveSourceFile");
  sel.innerHTML = "";
  for (const f of state.files) {
    const opt = document.createElement("option");
    opt.value = f.file_id;
    opt.textContent = `[${f.file_type}] ${f.filename}`;
    if (f.file_id === state.activeFileId) opt.selected = true;
    sel.appendChild(opt);
  }
  const curF = state.files.find((x) => x.file_id === state.activeFileId);
  const previewOnly = curF?.preview_only === true;
  document.getElementById("previewOnlyNote").hidden = !previewOnly;
  document.getElementById("btnToggleBoxExtract").disabled = !curF || previewOnly;
  document.getElementById("leftSourceFileBadge").textContent = curF ? `${curF.file_type}: ${curF.filename}` : "原始图纸";
  document.getElementById("scaleInfoText").textContent = curF ? `比例: ${curF.detected_scale_label}` : "比例: --";
}

function setBoxExtractMode(on) {
  state.boxExtractMode = on;
  state.cropDrag = null;
  document.getElementById("btnToggleBoxExtract").classList.toggle("active", on);
  document.getElementById("cropHintBanner").hidden = !on;
  document.getElementById("pdfCanvas").style.cursor = on ? "crosshair" : "grab";
  drawPdfCanvas();
}

function alreadyExtracted(candidate) {
  const a = candidate.pdf_bbox;
  if (!a) return false;
  return state.parts.some((part) => {
    const b = part.pdf_bbox;
    if (!b || part.source_file_id !== candidate.source_file_id || part.status === "ignored") return false;
    const w = Math.min(a[2], b[2]) - Math.max(a[0], b[0]);
    const h = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
    if (w <= 0 || h <= 0) return false;
    const union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h;
    return w * h / union >= 0.9;
  });
}

function partStatus(p) {
  if (p.status === "ignored") return ["已忽略", "ignored"];
  if (p.needs_calibration) return ["待校准", "pending"];
  if (p.status === "confirmed") return ["已确认", "confirmed"];
  return [needsSingleCheck(p) ? "需单件核对" : "待确认", "pending"];
}

function renderPartList() {
  const container = document.getElementById("partListContainer");
  container.innerHTML = "";
  updateTopBadges();

  if (!state.parts.length) {
    container.innerHTML = `<div class="empty-hint">暂无零件，可手动新建</div>`;
    return;
  }

  for (const p of state.parts) {
    const div = document.createElement("div");
    div.className =
      "part-card" +
      (p.id === state.selectedPartId ? " active" : "") +
      (p.status === "ignored" ? " ignored" : "");
    const [stLabel, stCls] = partStatus(p);

    div.innerHTML = `
      <div class="part-card-top">
        <span class="part-card-title" title="${p.name}">${p.name}</span>
        <span class="status-pill ${stCls}">${stLabel}</span>
      </div>
      <div class="part-card-meta">
        <div>${p.material} · 厚 ${p.thickness}mm · <strong>${p.quantity} 件</strong></div>
        <div>${p.width_mm} × ${p.height_mm} mm · 内孔 ${p.holes.length}</div>
        ${!isIncluded(p) ? "<strong>不参与排版与报价</strong>" : ""}
        ${state.files.length > 1 && p.source_filename ? `<div style="color:#0284c7">源自: ${p.source_filename}</div>` : ""}
      </div>
    `;
    div.addEventListener("click", () => {
      if (p.source_file_id && p.source_file_id !== state.activeFileId) {
        return selectSourceFile(p.source_file_id, p);
      }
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

function renderReviewStatus(p) {
  const pill = document.getElementById("curPartStatusPill");
  const [stText, stCls] = p ? partStatus(p) : ["无零件", "ignored"];
  pill.textContent = stText;
  pill.className = `status-pill ${stCls}`;
  const note = document.getElementById("partReviewNote");
  const confirmBtn = document.getElementById("btnConfirmCurPart");
  confirmBtn.disabled = !p || !!p.needs_calibration || p.status === "ignored";
  confirmBtn.textContent = p?.needs_calibration ? "请先校准尺寸" : "✓ 确认零件并继续";
  const messages = [];
  if (!p) {
    const file = state.files.find((f) => f.file_id === state.activeFileId);
    if (file && !file.preview_only) messages.push(file.parse_note || "本页未识别到零件");
  } else {
    if (p.needs_calibration) messages.push("请对照原图，应用准确的外形尺寸或快捷比例。");
    if (p.manually_calibrated && !p.needs_calibration) messages.push(`已人工校准至 ${p.width_mm} × ${p.height_mm} mm`);
    if (reviewReasons(p).length) {
      messages.push("识别时的提示", ...reviewReasons(p).map((reason) => "• " + reason));
    }
  }
  note.hidden = !messages.length;
  note.classList.toggle("checked", !!p && !needsSingleCheck(p));
  note.textContent = messages.join("\n");
}

function populatePartInspector() {
  const p = getSelectedPart();
  renderReviewStatus(p);
  if (p) {
    const label = p.manually_calibrated ? "已人工校准" : p.scale_label || "手动创建";
    document.getElementById("scaleInfoText").textContent = label;
  }
  document.getElementById("partInspectorBody").hidden = !p;
  document.getElementById("btnIgnorePart").disabled = !p;
  document.getElementById("btnDeleteSelectedHole").disabled = !state.selectedHoleId;
  if (!p) return;
  document.getElementById("btnIgnorePart").textContent = p.status === "ignored" ? "恢复此项" : "忽略此项";
  document.getElementById("inpPartName").value = p.name;
  document.getElementById("inpPartMaterial").value = p.material;
  document.getElementById("inpPartThickness").value = p.thickness;
  document.getElementById("inpPartQty").value = p.quantity;
  document.getElementById("chkIncludeNesting").checked = isIncluded(p);
  document.getElementById("chkIncludeNesting").disabled = p.status === "ignored";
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
    list.innerHTML = `<div class="empty-hint">无内孔（可点击 ＋添加圆孔）</div>`;
    return;
  }
  p.holes.forEach((h, idx) => {
    const row = document.createElement("div");
    row.className = "hole-item" + (h.id === state.selectedHoleId ? " selected" : "");
    const desc =
      h.type === "circle"
        ? `圆孔 #${idx + 1}: Ø${h.diameter} @ (${h.cx}, ${h.cy})`
        : `异形孔 #${idx + 1} (${h.points.length} 顶点)`;
    row.innerHTML = `
      <span>${desc}</span>
      <span class="hole-item-actions">
        ${h.type === "circle" ? `<button class="icon-btn edit-h" title="编辑圆孔">✎</button>` : ""}
        <button class="icon-btn del-h" title="删除内孔">✕</button>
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
    if (editBtn) editBtn.addEventListener("click", () => openHoleModal(h));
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

// ---------- Dual-Screen Canvases ----------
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
  const pad = 20;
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
  ctx.drawImage(img, 0, 0);

  const cur = getSelectedPart();
  if (cur && cur.pdf_bbox && cur.pdf_bbox.length === 4 && (!cur.source_file_id || cur.source_file_id === state.activeFileId)) {
    const [nx0, ny0, nx1, ny1] = cur.pdf_bbox;
    const x = Math.min(nx0, nx1) * img.width;
    const y = Math.min(ny0, ny1) * img.height;
    const w = Math.abs(nx1 - nx0) * img.width;
    const h = Math.abs(ny1 - ny0) * img.height;
    ctx.strokeStyle = "#d92d20";
    ctx.lineWidth = 2.2 / state.pdfView.scale;
    ctx.setLineDash([7 / state.pdfView.scale, 4 / state.pdfView.scale]);
    ctx.strokeRect(x - 4, y - 4, w + 8, h + 8);
    ctx.fillStyle = "rgba(217, 45, 32, 0.08)";
    ctx.fillRect(x - 4, y - 4, w + 8, h + 8);
  }
  ctx.restore();

  if (state.cropDrag) {
    const { startX, startY, curX, curY } = state.cropDrag;
    ctx.save();
    ctx.strokeStyle = "#d92d20";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(Math.min(startX, curX), Math.min(startY, curY), Math.abs(curX - startX), Math.abs(curY - startY));
    ctx.fillStyle = "rgba(217, 45, 32, 0.14)";
    ctx.fillRect(Math.min(startX, curX), Math.min(startY, curY), Math.abs(curX - startX), Math.abs(curY - startY));
    ctx.restore();
  }
}

function fitCadCanvas() {
  const cvs = document.getElementById("cadCanvas");
  const p = getSelectedPart();
  if (!cvs || !p) {
    drawCadCanvas();
    return;
  }
  const pad = 62;
  const w = Math.max(1, p.width_mm);
  const h = Math.max(1, p.height_mm);
  const s = Math.min((cvs.width - pad * 2) / w, (cvs.height - pad * 2) / h);
  state.cadView.scale = Math.max(0.02, s);
  state.cadView.tx = (cvs.width - w * state.cadView.scale) * 0.5;
  state.cadView.ty = cvs.height - (cvs.height - h * state.cadView.scale) * 0.5;
  drawCadCanvas();
}

function cadToScreen(x, y) {
  return [state.cadView.tx + x * state.cadView.scale, state.cadView.ty - y * state.cadView.scale];
}
function screenToCad(sx, sy) {
  return [(sx - state.cadView.tx) / state.cadView.scale, (state.cadView.ty - sy) / state.cadView.scale];
}

function drawCadGrid(ctx, w, h, view) {
  const rawStep = 70 / view.scale;
  const steps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
  const step = steps.find((s) => s >= rawStep) || 1000;
  const minX = -view.tx / view.scale;
  const maxX = (w - view.tx) / view.scale;
  const minY = (view.ty - h) / view.scale;
  const maxY = view.ty / view.scale;

  ctx.save();
  ctx.strokeStyle = "rgba(148, 163, 184, 0.08)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let gx = Math.floor(minX / step) * step; gx <= maxX; gx += step) {
    const sx = view.tx + gx * view.scale;
    ctx.moveTo(sx, 0);
    ctx.lineTo(sx, h);
  }
  for (let gy = Math.floor(minY / step) * step; gy <= maxY; gy += step) {
    const sy = view.ty - gy * view.scale;
    ctx.moveTo(0, sy);
    ctx.lineTo(w, sy);
  }
  ctx.stroke();
  ctx.restore();
}

function drawCadDimensionLine(ctx, x1, y1, x2, y2, label, offsetPx = 28) {
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy);
  if (len < 12) return;
  const nx = -dy / len, ny = dx / len;
  const ax1 = x1 + nx * offsetPx, ay1 = y1 + ny * offsetPx;
  const ax2 = x2 + nx * offsetPx, ay2 = y2 + ny * offsetPx;

  ctx.save();
  ctx.strokeStyle = "#22c55e";
  ctx.fillStyle = "#4ade80";
  ctx.lineWidth = 1.1;
  ctx.font = "12px Consolas, 'Microsoft YaHei', monospace";
  ctx.beginPath();
  ctx.moveTo(x1 + nx * 4, y1 + ny * 4);
  ctx.lineTo(ax1 + nx * 5, ay1 + ny * 5);
  ctx.moveTo(x2 + nx * 4, y2 + ny * 4);
  ctx.lineTo(ax2 + nx * 5, ay2 + ny * 5);
  ctx.moveTo(ax1, ay1);
  ctx.lineTo(ax2, ay2);
  ctx.stroke();

  const ux = dx / len, uy = dy / len;
  for (const [px, py, dir] of [[ax1, ay1, 1], [ax2, ay2, -1]]) {
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.lineTo(px + dir * ux * 7 + nx * 2.5, py + dir * uy * 7 + ny * 2.5);
    ctx.lineTo(px + dir * ux * 7 - nx * 2.5, py + dir * uy * 7 - ny * 2.5);
    ctx.closePath();
    ctx.fill();
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(label, (ax1 + ax2) * 0.5 + nx * 10, (ay1 + ay2) * 0.5 + ny * 10);
  ctx.restore();
}

function drawCadCanvas() {
  const cvs = document.getElementById("cadCanvas");
  if (!cvs) return;
  const ctx = cvs.getContext("2d");
  ctx.clearRect(0, 0, cvs.width, cvs.height);
  drawCadGrid(ctx, cvs.width, cvs.height, state.cadView);

  const p = getSelectedPart();
  const hud = document.getElementById("cadHudInfo");
  if (!p || !p.outer || p.outer.length < 3) {
    hud.textContent = "未选择有效零件";
    return;
  }
  hud.textContent = `${p.name} | 外轮廓 ${p.outer.length} 顶点 | 内孔 ${p.holes.length} 个`;

  ctx.save();
  ctx.beginPath();
  p.outer.forEach(([x, y], i) => {
    const [sx, sy] = cadToScreen(x, y);
    if (i === 0) ctx.moveTo(sx, sy);
    else ctx.lineTo(sx, sy);
  });
  ctx.closePath();
  for (const h of p.holes || []) {
    (h.points || []).forEach(([x, y], i) => {
      const [sx, sy] = cadToScreen(x, y);
      if (i === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
  }
  ctx.fillStyle = "rgba(0, 240, 104, 0.08)";
  ctx.fill("evenodd");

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
  }

  if (state.cadView.showDims) {
    const [x0, y0] = cadToScreen(0, 0);
    const [x1, y0b] = cadToScreen(p.width_mm, 0);
    const [x1t, y1] = cadToScreen(p.width_mm, p.height_mm);
    drawCadDimensionLine(ctx, x0, y0, x1, y0b, `${p.width_mm} mm`, -26);
    drawCadDimensionLine(ctx, x1, y0b, x1t, y1, `${p.height_mm} mm`, -32);
    for (const h of (p.holes || []).filter((x) => x.type === "circle").slice(0, 6)) {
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

function pointInPoly(pt, poly) {
  let inside = false;
  const [px, py] = pt;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i];
    const [xj, yj] = poly[j];
    if (yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi) {
      inside = !inside;
    }
  }
  return inside;
}

function scalePartGeometry(part, factorX, factorY) {
  if (Math.abs(factorX - factorY) * part.width_mm > .01) part.circular_outer = false;
  part.needs_calibration = false;
  part.manually_calibrated = true;
  if (part.circular_outer) {
    const d = Number((part.width_mm * factorX).toFixed(2));
    part.outer = makeCirclePoints(d / 2, d / 2, d, part.outer.length);
  } else {
    part.outer = part.outer.map(([x, y]) => [Number((x * factorX).toFixed(2)), Number((y * factorY).toFixed(2))]);
  }
  for (const h of part.holes || []) {
    if (h.type === "circle" && Math.abs(factorX - factorY) < 1e-3) {
      h.cx = Number((h.cx * factorX).toFixed(2));
      h.cy = Number((h.cy * factorY).toFixed(2));
      h.diameter = Number((h.diameter * factorX).toFixed(2));
      h.points = makeCirclePoints(h.cx, h.cy, h.diameter);
    } else {
      h.type = "polygon";
      delete h.diameter;
      h.points = (h.points || []).map(([x, y]) => [Number((x * factorX).toFixed(2)), Number((y * factorY).toFixed(2))]);
    }
  }
  recalcPartLocal(part);
}

function rotatePartGeometry90(part) {
  const H = part.height_mm;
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

// =========================================================================
// STEP 3: AUTO-NESTING, MANUAL ADJUSTMENT & EXCEL (.XLSX) EXPORT
// =========================================================================

function getActiveGroup() {
  return state.nestGroups[state.activeGroupIdx] || null;
}
function getActiveSheet() {
  const g = getActiveGroup();
  return g && g.sheets ? g.sheets[state.activeSheetIdx] || null : null;
}

function resetNesting(groups = []) {
  state.nestingRevision++;
  state.nestGroups = groups;
  state.activeGroupIdx = 0;
  state.activeSheetIdx = 0;
  state.selectedPlacementUid = null;
  state.undoStack = [];
  state.collisions.clear();
  document.getElementById("btnNestUndo").disabled = true;
  document.getElementById("badgeNestSummary").textContent = groups.length ? "已排版" : "未排版";
  if (state.step === 3) {
    renderNestSidebars();
    recomputeSheetCollisionsAndKPIs();
    drawNestCanvas();
  }
}

function markPartChanged(p) {
  if (p.status === "confirmed") p.status = "pending";
  if (isIncluded(p)) resetNesting();
}

function pushUndoSnapshot() {
  const g = getActiveGroup();
  if (!g) return;
  state.undoStack.push(JSON.stringify(g.sheets));
  if (state.undoStack.length > 35) state.undoStack.shift();
  document.getElementById("btnNestUndo").disabled = state.undoStack.length === 0;
}

function popUndoSnapshot() {
  const g = getActiveGroup();
  if (!g || !state.undoStack.length) return;
  g.sheets = JSON.parse(state.undoStack.pop());
  document.getElementById("btnNestUndo").disabled = state.undoStack.length === 0;
  if (state.activeSheetIdx >= g.sheets.length) state.activeSheetIdx = Math.max(0, g.sheets.length - 1);
  recomputeSheetCollisionsAndKPIs();
  renderNestSidebars();
  drawNestCanvas();
}

async function runAutoNesting() {
  if (!checkReadyForProcessing()) return;
  const revision = state.nestingRevision;
  const activeParts = state.parts.filter(isIncluded);
  const sheetW = Number(document.getElementById("inpSheetW").value) || 6000;
  const sheetH = Number(document.getElementById("inpSheetH").value) || 1500;
  const margin = Number(document.getElementById("inpSheetMargin").value) || 0;
  const spacing = Number(document.getElementById("inpPartSpacing").value) || 0;
  const rotStep = Number(document.getElementById("selRotStep").value);

  toast("正在按材质+板厚分组执行二维真实轮廓自动套料...");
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
  if (!res.ok) return showRequestError(res, "自动排版失败");
  const data = await res.json();
  if (revision !== state.nestingRevision) return toast("零件已变动，请重新排版", true);
  resetNesting(data.groups || []);
  switchStep(3);
  const unplaced = state.nestGroups.reduce((n, g) => n + (g.unplaced_count || 0), 0);
  if (unplaced) toast(`有 ${unplaced} 件未排入，请检查尺寸、板幅和数量`, true);
  else toast(`排版完成（共 ${state.nestGroups.length} 个材质/板厚分组）`);
}

function getPlacementWorldGeometry(pl, part) {
  const lcx = part.width_mm * 0.5, lcy = part.height_mm * 0.5;
  const rad = (pl.angle * Math.PI) / 180;
  const cosA = Math.cos(rad), sinA = Math.sin(rad);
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
  const vx = bx - ax, vy = by - ay;
  const lenSq = vx * vx + vy * vy;
  if (lenSq < 1e-9) return (px - ax) ** 2 + (py - ay) ** 2;
  const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / lenSq));
  return (px - (ax + t * vx)) ** 2 + (py - (ay + t * vy)) ** 2;
}
function ringToRingConflict(ringA, ringB, minSpacingSq) {
  for (let i = 0; i < ringA.length; i++) {
    const [ax, ay] = ringA[i];
    const [bx, by] = ringA[(i + 1) % ringA.length];
    for (let j = 0; j < ringB.length; j++) {
      const [cx, cy] = ringB[j];
      const [dx, dy] = ringB[(j + 1) % ringB.length];
      if (segmentsProperIntersect(ax, ay, bx, by, cx, cy, dx, dy)) return true;
      if (minSpacingSq > 0) {
        if (pointToSegDistSq(ax, ay, cx, cy, dx, dy) < minSpacingSq || pointToSegDistSq(cx, cy, ax, ay, bx, by) < minSpacingSq) {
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
    if (hRing.length >= 3 && pointInPoly(pt, hRing)) return false;
  }
  return true;
}
function placementsCollide(geomA, geomB, spacingMm) {
  const tol = Math.max(0, spacingMm - 0.35);
  const [ax0, ay0, ax1, ay1] = geomA.aabb;
  const [bx0, by0, bx1, by1] = geomB.aabb;
  if (ax1 + tol < bx0 || bx1 + tol < ax0 || ay1 + tol < by0 || by1 + tol < ay0) return false;
  const minDistSq = tol * tol;
  if (ringToRingConflict(geomA.outer, geomB.outer, minDistSq)) return true;
  for (const hA of geomA.holes) if (hA.length >= 3 && ringToRingConflict(hA, geomB.outer, minDistSq)) return true;
  for (const hB of geomB.holes) if (hB.length >= 3 && ringToRingConflict(geomA.outer, hB, minDistSq)) return true;
  if (pointInSolidPart(geomA.outer[0], geomB) || pointInSolidPart(geomB.outer[0], geomA)) return true;
  return false;
}

function recomputeSheetCollisionsAndKPIs() {
  state.collisions.clear();
  const g = getActiveGroup();
  const sheet = getActiveSheet();
  const partsMap = getPartsByIdMap();
  if (!g || !sheet) {
    document.getElementById("nestCanvasTitle").textContent = g ? "本组尚未排入零件" : "请执行自动排版";
    document.getElementById("collisionStatusBadge").textContent = "待排版";
    document.getElementById("nestQtyCheckList").textContent = "";
    document.getElementById("selectedPlacementEmpty").hidden = false;
    document.getElementById("selectedPlacementForm").hidden = true;
    document.querySelectorAll("#viewStep3 .metrics-card [id^='kpi']").forEach((el) => {
      if (el.id === "kpiCurSheetBar") el.style.width = "0%";
      else el.textContent = "--";
    });
    return;
  }

  const sw = g.sheet_width, sh = g.sheet_height;
  const margin = Number(document.getElementById("inpSheetMargin").value) || 0;
  const spacing = Number(document.getElementById("inpPartSpacing").value) || 0;
  g.margin = margin;
  g.spacing = spacing;

  const pls = sheet.placements || [];
  const geoms = pls.map((pl) => (partsMap[pl.part_id] ? getPlacementWorldGeometry(pl, partsMap[pl.part_id]) : null));

  for (let i = 0; i < pls.length; i++) {
    const gm = geoms[i];
    if (!gm) continue;
    const [x0, y0, x1, y1] = gm.aabb;
    if (x0 < margin - 0.35 || y0 < margin - 0.35 || x1 > sw - margin + 0.35 || y1 > sh - margin + 0.35) {
      state.collisions.add(pls[i].uid);
    }
  }
  if (pls.length <= 280) {
    for (let i = 0; i < pls.length; i++) {
      if (!geoms[i]) continue;
      for (let j = i + 1; j < pls.length; j++) {
        if (geoms[j] && placementsCollide(geoms[i], geoms[j], spacing)) {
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
    badge.textContent = `⚠ ${state.collisions.size} 处碰撞或越界`;
  }

  const sheetArea = Math.max(1, sw * sh);
  let totalUsedArea = 0, totalPlaced = 0, totalNetWeight = 0, totalCutMm = 0, totalPierces = 0;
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
  const grossWeight = sheetArea * g.thickness * STEEL_DENSITY * 1e-6 * sheetCount;
  const scrapWeight = Math.max(0, grossWeight - totalNetWeight);

  document.getElementById("kpiCurSheetUtil").textContent = `${sheet.utilization_pct}%`;
  document.getElementById("kpiCurSheetBar").style.width = `${Math.min(100, sheet.utilization_pct)}%`;
  document.getElementById("kpiTotalUtil").textContent = `${totalUtil}%`;
  document.getElementById("kpiSheetCount").textContent = `${sheetCount} 张`;
  document.getElementById("kpiPlacedCount").textContent = `${totalPlaced} 件`;
  document.getElementById("kpiNetWeight").textContent = `${totalNetWeight.toFixed(2)} kg`;
  document.getElementById("kpiGrossWeight").textContent = `${grossWeight.toFixed(2)} kg`;
  document.getElementById("kpiScrapWeight").textContent = `${scrapWeight.toFixed(2)} kg`;
  document.getElementById("kpiCutMeters").textContent = `${(totalCutMm / 1000).toFixed(2)} m`;
  document.getElementById("kpiPierceCount").textContent = `${totalPierces} 次`;

  const allSheetsCnt = state.nestGroups.reduce((acc, gg) => acc + (gg.sheets ? gg.sheets.length : 0), 0);
  document.getElementById("badgeNestSummary").textContent = `${allSheetsCnt}张板 · ${totalUtil}%`;
  document.getElementById("nestCanvasTitle").textContent = `${g.material} 厚${g.thickness}mm — 钢板 #${sheet.sheet_index}`;

  const selPl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
  document.getElementById("selectedPlacementEmpty").hidden = Boolean(selPl);
  document.getElementById("selectedPlacementForm").hidden = !selPl;
  if (selPl) {
    document.getElementById("selPlPartName").textContent = selPl.part_name;
    document.getElementById("inpPlX").value = Number(selPl.cx.toFixed(1));
    document.getElementById("inpPlY").value = Number(selPl.cy.toFixed(1));
    document.getElementById("inpPlAngle").value = Number(selPl.angle.toFixed(1));
  }

  const qtyBox = document.getElementById("nestQtyCheckList");
  qtyBox.innerHTML = "";
  const counts = {};
  for (const s of g.sheets) for (const pl of s.placements) counts[pl.part_id] = (counts[pl.part_id] || 0) + 1;
  const groupParts = state.parts.filter(
    (p) => p.status !== "ignored" && p.include_in_nesting !== false && `${p.material}_${p.thickness}mm` === g.group_key
  );
  for (const p of groupParts) {
    const placed = counts[p.id] || 0;
    const row = document.createElement("div");
    row.className = "qty-check-item";
    row.innerHTML = `<span>${p.name}</span><strong style="color:${placed === Number(p.quantity) ? "#15803d" : "#d97706"}">${placed} / ${p.quantity} 件</strong>`;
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
    btn.textContent = `${g.material} · ${g.thickness}mm (${g.sheets.length}张)`;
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
    div.innerHTML = `<div><strong>钢板 #${s.sheet_index}</strong><div class="sub-caption">已排 ${s.placements.length} 件</div></div><strong>${s.utilization_pct}%</strong>`;
    div.addEventListener("click", () => {
      state.activeSheetIdx = idx;
      state.selectedPlacementUid = null;
      renderNestSidebars();
      recomputeSheetCollisionsAndKPIs();
      drawNestCanvas();
    });
    sList.appendChild(div);
  });

  const groupParts = state.parts.filter((p) => isIncluded(p) && `${p.material}_${p.thickness}mm` === g.group_key);
  for (const p of groupParts) {
    const item = document.createElement("div");
    item.className = "palette-item";
    item.innerHTML = `<span>${p.name}</span><button class="btn btn-xs btn-outline">＋放入</button>`;
    item.querySelector("button").addEventListener("click", () => {
      const sheet = getActiveSheet();
      if (!sheet) return;
      pushUndoSnapshot();
      const newPl = { uid: uid("pl"), part_id: p.id, part_name: p.name, cx: Number((g.sheet_width * 0.5).toFixed(1)), cy: Number((g.sheet_height * 0.5).toFixed(1)), angle: 0 };
      sheet.placements.push(newPl);
      state.selectedPlacementUid = newPl.uid;
      recomputeSheetCollisionsAndKPIs();
      renderNestSidebars();
      drawNestCanvas();
    });
    pal.appendChild(item);
  }
}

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
  return [state.nestView.tx + wx * state.nestView.scale, state.nestView.ty - wy * state.nestView.scale];
}
function screenToNest(sx, sy) {
  return [(sx - state.nestView.tx) / state.nestView.scale, (state.nestView.ty - sy) / state.nestView.scale];
}
function getSelectedRotationHandleScreenPos(selPl, part) {
  const gm = getPlacementWorldGeometry(selPl, part);
  const [sx, topSy] = nestToScreen(selPl.cx, gm.aabb[3]);
  return [sx, topSy - 24];
}

function drawNestCanvas() {
  const cvs = document.getElementById("nestCanvas");
  if (!cvs) return;
  const ctx = cvs.getContext("2d");
  ctx.clearRect(0, 0, cvs.width, cvs.height);
  drawCadGrid(ctx, cvs.width, cvs.height, state.nestView);

  const g = getActiveGroup();
  const sheet = getActiveSheet();
  if (!g || !sheet) return;
  const partsMap = getPartsByIdMap();
  const [sx0, sy0] = nestToScreen(0, g.sheet_height);
  const [sx1, sy1] = nestToScreen(g.sheet_width, 0);

  ctx.save();
  ctx.fillStyle = "rgba(30, 41, 59, 0.55)";
  ctx.fillRect(sx0, sy0, sx1 - sx0, sy1 - sy0);
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 2;
  ctx.strokeRect(sx0, sy0, sx1 - sx0, sy1 - sy0);

  if (g.margin > 0) {
    const [mx0, my0] = nestToScreen(g.margin, g.sheet_height - g.margin);
    const [mx1, my1] = nestToScreen(g.sheet_width - g.margin, g.margin);
    ctx.strokeStyle = "rgba(148, 163, 184, 0.45)";
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(mx0, my0, mx1 - mx0, my1 - my0);
    ctx.setLineDash([]);
  }

  ctx.fillStyle = "#94a3b8";
  ctx.font = "12px Consolas, monospace";
  ctx.fillText(`0`, sx0, sy1 + 16);
  ctx.fillText(`X: ${g.sheet_width} mm`, Math.max(sx0 + 36, sx1 - 86), sy1 + 16);
  ctx.fillText(`Y: ${g.sheet_height} mm`, sx0, Math.max(14, sy0 - 7));

  let selInfo = null;
  sheet.placements.forEach((pl, idx) => {
    const part = partsMap[pl.part_id];
    if (!part) return;
    const gm = getPlacementWorldGeometry(pl, part);
    const isSel = pl.uid === state.selectedPlacementUid;
    const isErr = state.collisions.has(pl.uid);
    if (isSel) selInfo = { pl, part, gm };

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
    ctx.fillStyle = isErr ? "rgba(239, 68, 68, 0.36)" : isSel ? "rgba(250, 204, 21, 0.28)" : "rgba(0, 240, 104, 0.17)";
    ctx.fill("evenodd");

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

  if (selInfo) {
    const { pl, part, gm } = selInfo;
    const [bx0, by0] = nestToScreen(gm.aabb[0], gm.aabb[3]);
    const [bx1, by1] = nestToScreen(gm.aabb[2], gm.aabb[1]);
    const [hx, hy] = getSelectedRotationHandleScreenPos(pl, part);
    ctx.strokeStyle = "#ffd166";
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(bx0 - 2, by0 - 2, bx1 - bx0 + 4, by1 - by0 + 4);
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.moveTo((bx0 + bx1) * 0.5, by0 - 2);
    ctx.lineTo(hx, hy);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(hx, hy, 6.5, 0, Math.PI * 2);
    ctx.fillStyle = "#ffd166";
    ctx.fill();
  }
  ctx.restore();
}

function snapSelectedPlacementBottomLeft() {
  const g = getActiveGroup(), sheet = getActiveSheet();
  if (!g || !sheet || !state.selectedPlacementUid) return;
  const selPl = sheet.placements.find((x) => x.uid === state.selectedPlacementUid);
  const partsMap = getPartsByIdMap();
  const part = selPl ? partsMap[selPl.part_id] : null;
  if (!selPl || !part) return;

  const others = sheet.placements
    .filter((x) => x.uid !== selPl.uid)
    .map((x) => ({ gm: getPlacementWorldGeometry(x, partsMap[x.part_id]) }))
    .filter((x) => x.gm);

  const isValidAt = (cx, cy) => {
    const gm = getPlacementWorldGeometry({ ...selPl, cx, cy }, part);
    if (gm.aabb[0] < g.margin - 0.05 || gm.aabb[1] < g.margin - 0.05 || gm.aabb[2] > g.sheet_width - g.margin + 0.05 || gm.aabb[3] > g.sheet_height - g.margin + 0.05) return false;
    for (const o of others) if (placementsCollide(gm, o.gm, g.spacing + 0.25)) return false;
    return true;
  };
  if (!isValidAt(selPl.cx, selPl.cy)) {
    toast("当前零件存在碰撞或越界，请先移至空白区再点击紧凑贴合", true);
    return;
  }
  pushUndoSnapshot();
  for (const step of [20, 5, 1]) {
    while (isValidAt(selPl.cx - step, selPl.cy)) selPl.cx = Number((selPl.cx - step).toFixed(2));
    while (isValidAt(selPl.cx, selPl.cy - step)) selPl.cy = Number((selPl.cy - step).toFixed(2));
    while (isValidAt(selPl.cx - step, selPl.cy)) selPl.cx = Number((selPl.cx - step).toFixed(2));
  }
  recomputeSheetCollisionsAndKPIs();
  renderNestSidebars();
  drawNestCanvas();
  toast("已向左下紧凑贴合");
}

// =========================================================================
// STEP 4: QUOTATION TEMPLATES, AUTO-IMPORT, HISTORY & EQUIPMENT CONFIG
// =========================================================================

async function loadTemplatesAndEquipmentMeta() {
  const [tplRes, eqRes] = await Promise.all([
    fetch("/api/quote-templates"),
    fetch("/api/equipment/catalog"),
  ]);
  if (tplRes.ok) state.templates = (await tplRes.json()).templates || [];
  if (eqRes.ok) {
    const d = await eqRes.json();
    state.equipCatalog = d.catalog || [];
    state.equipPresets = d.presets || [];
  }
  renderTemplateAndPresetSelectors();
}

function renderTemplateAndPresetSelectors() {
  const selTpl = document.getElementById("selQuoteTemplate");
  selTpl.innerHTML = "";
  for (const t of state.templates) {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.name;
    selTpl.appendChild(opt);
  }

  const selEq = document.getElementById("selEquipPreset");
  selEq.innerHTML = "";
  for (const p of state.equipPresets) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.name;
    selEq.appendChild(opt);
  }
}

function initBlankQuotationIfEmpty() {
  const tpl = state.templates[0] || {};
  const preset = state.equipPresets[0] || { items: [], include_in_total: false };
  const today = new Date().toISOString().slice(0, 10);
  state.currentQuote = {
    id: "",
    quote_no: "待保存生成",
    template_id: tpl.id || "",
    template_name: tpl.name || "",
    customer_name: state.customerName || "待填客户单位",
    customer_contact: "",
    customer_phone: "",
    customer_address: "",
    project_name: state.taskTitle || "钢板下料加工项目",
    quote_date: today,
    valid_until: today,
    tax_rate: tpl.tax_rate || 13,
    freight: tpl.default_freight || 0,
    discount_amount: 0,
    include_equip_in_total: Boolean(preset.include_in_total),
    items: [
      { seq: 1, name: "示例割板零件", spec: "354×236×55", material: "Q355D", unit: "件", quantity: 10, unit_weight_kg: 29.05, unit_price: 185.0, amount: 1850.0, remark: "数控下料" },
    ],
    equipment: JSON.parse(JSON.stringify(preset.items || [])),
    nesting_summary: {},
    supplier_info: {
      company_name: tpl.company_name || "优尼森精密制造科技有限公司",
      company_contact: tpl.company_contact || "",
      company_phone: tpl.company_phone || "",
      company_address: tpl.company_address || "",
      company_bank: tpl.company_bank || "",
      company_tax_no: tpl.company_tax_no || "",
    },
    terms_text: tpl.quote_terms || "",
    status: "已保存",
  };
  recalcDocTotalsJS(state.currentQuote);
  renderQuotationSheet();
}

async function generateQuotationFromNesting() {
  if (!checkReadyForProcessing()) return;
  const revision = state.nestingRevision;
  await saveCurrentTaskToDB();
  if (state.nestingRevision !== revision) return toast("零件已变动，请重新核对", true);
  const tplId = document.getElementById("selQuoteTemplate").value || (state.templates[0] && state.templates[0].id) || "";
  const eqPresetId = document.getElementById("selEquipPreset").value || (state.equipPresets[0] && state.equipPresets[0].id) || "";

  toast("正在将零件与套料数据自动导入报价模板...");
  const res = await fetch("/api/quotations/generate-from-nesting", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      task_id: state.sessionId,
      task_title: state.taskTitle,
      customer_name: state.customerName,
      project_name: state.taskTitle,
      template_id: tplId,
      equipment_preset_id: eqPresetId,
      parts: state.parts,
      groups: state.nestGroups,
    }),
  });
  if (!res.ok) return showRequestError(res, "生成报价单失败");
  const data = await res.json();
  state.currentQuote = data.quotation;
  switchStep(4);
  renderQuotationSheet();
  loadQuoteHistoryList();
  toast(`已生成并保存正式报价单: ${state.currentQuote.quote_no}`);
}

function recalcDocTotalsJS(doc) {
  if (!doc) return;
  let subParts = 0;
  (doc.items || []).forEach((it, i) => {
    it.seq = i + 1;
    const q = Number(it.quantity) || 0;
    const up = Number(it.unit_price) || 0;
    it.amount = Number((q * up).toFixed(2));
    subParts += it.amount;
  });
  let subEq = 0;
  (doc.equipment || []).forEach((eq, i) => {
    eq.seq = i + 1;
    const q = Number(eq.quantity) || 0;
    const up = Number(eq.unit_price) || 0;
    eq.amount = Number((q * up).toFixed(2));
    subEq += eq.amount;
  });
  const freight = Number(doc.freight) || 0;
  const discount = Number(doc.discount_amount) || 0;
  const total = Math.max(0, Number((subParts + (doc.include_equip_in_total ? subEq : 0) + freight - discount).toFixed(2)));
  doc.subtotal_parts = Number(subParts.toFixed(2));
  doc.subtotal_equip = Number(subEq.toFixed(2));
  doc.total_amount = total;
  doc.total_amount_cn = amountToRmbUpperJS(total);
}

function renderQuotationSheet() {
  const q = state.currentQuote;
  if (!q) return;
  recalcDocTotalsJS(q);

  const sup = q.supplier_info || {};
  document.getElementById("quoteActiveNoBadge").textContent = q.quote_no || "草稿";
  document.getElementById("quoteActiveStatusBadge").textContent = q.status || "已保存";
  document.getElementById("qSupCompanyTitle").textContent = sup.company_name || "供方单位";
  document.getElementById("qCustomerName").value = q.customer_name || "";
  document.getElementById("qQuoteNo").value = q.quote_no || "";
  document.getElementById("qCustomerContact").value = q.customer_contact || "";
  document.getElementById("qCustomerPhone").value = q.customer_phone || "";
  document.getElementById("qQuoteDate").value = q.quote_date || "";
  document.getElementById("qProjectName").value = q.project_name || "";
  document.getElementById("qValidUntil").value = q.valid_until || "";

  document.getElementById("qFreightInp").value = q.freight || 0;
  document.getElementById("qDiscountInp").value = q.discount_amount || 0;
  document.getElementById("qTaxRateInp").value = q.tax_rate ?? 13;
  document.getElementById("qTermsTextarea").value = q.terms_text || "";

  document.getElementById("inpQSupName").value = sup.company_name || "";
  document.getElementById("inpQSupContact").value = sup.company_contact || "";
  document.getElementById("inpQSupPhone").value = sup.company_phone || "";
  document.getElementById("inpQSupAddr").value = sup.company_address || "";
  document.getElementById("selQuoteStatus").value = q.status || "已保存";
  document.getElementById("chkQuoteEquipInTotal").checked = Boolean(q.include_equip_in_total);
  if (q.template_id) document.getElementById("selQuoteTemplate").value = q.template_id;

  const ns = q.nesting_summary || {};
  document.getElementById("quoteNestSnapText").textContent = ns.total_sheets
    ? `排料钢板 ${ns.total_sheets} 张 · 净重 ${ns.total_net_kg} kg · 投料毛重 ${ns.total_gross_kg} kg · 平均利用率 ${ns.avg_utilization_pct}%`
    : "无关联排料快照或手工创建报价单";

  // Items rows
  const tbody = document.getElementById("quoteItemsTbody");
  tbody.innerHTML = "";
  (q.items || []).forEach((it, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="text-center">${idx + 1}</td>
      <td><input type="text" data-f="name" value="${it.name || ""}" /></td>
      <td><input type="text" data-f="spec" value="${it.spec || ""}" /></td>
      <td><input type="text" data-f="material" value="${it.material || ""}" class="text-center" /></td>
      <td><input type="text" data-f="unit" value="${it.unit || "件"}" class="text-center" /></td>
      <td><input type="number" data-f="quantity" value="${it.quantity}" class="num" step="1" /></td>
      <td><input type="number" data-f="unit_weight_kg" value="${it.unit_weight_kg || 0}" class="num" step="0.01" /></td>
      <td><input type="number" data-f="unit_price" value="${it.unit_price}" class="num" step="0.1" /></td>
      <td class="text-right"><strong class="row-amt">${it.amount.toFixed(2)}</strong></td>
      <td><input type="text" data-f="remark" value="${it.remark || ""}" /></td>
      <td class="text-center no-print"><button class="icon-btn del-r">✕</button></td>
    `;
    tr.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const f = inp.dataset.f;
        it[f] = inp.type === "number" ? Number(inp.value) || 0 : inp.value;
        recalcDocTotalsJS(q);
        tr.querySelector(".row-amt").textContent = it.amount.toFixed(2);
        updateQuoteTotalsFoot(q);
      });
    });
    tr.querySelector(".del-r").addEventListener("click", () => {
      q.items.splice(idx, 1);
      renderQuotationSheet();
    });
    tbody.appendChild(tr);
  });

  // Equipment table
  renderEquipmentSubtable(q, "quoteEquipBlock", "qEquipSectionTitle", "quoteEquipTbody");
  updateQuoteTotalsFoot(q);
}

function renderEquipmentSubtable(doc, blockId, titleId, tbodyId) {
  const block = document.getElementById(blockId);
  const tbody = document.getElementById(tbodyId);
  const eqs = doc.equipment || [];
  block.hidden = false;
  document.getElementById(titleId).textContent = doc.include_equip_in_total
    ? "配套设备清单（随单交付，金额计入总价）"
    : "配套加工与质检设备配置清单（供方产线保障配置，不额外计费）";

  tbody.innerHTML = "";
  if (!eqs.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="text-center" style="color:#64748b">未配置设备清单（可点击右上角“按要求配置设备清单”按需选配）</td></tr>`;
    return;
  }
  eqs.forEach((eq, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="text-center">${idx + 1}</td>
      <td>${eq.name || ""}</td>
      <td class="text-center">${eq.model || ""}</td>
      <td class="text-center">${eq.category || ""}</td>
      <td class="text-center">${eq.unit || "台"}</td>
      <td class="text-right">${eq.quantity || 1}</td>
      <td>${eq.specs || ""}</td>
      <td class="text-right">${doc.include_equip_in_total ? Number(eq.unit_price || 0).toFixed(2) : "-"}</td>
      <td class="text-right">${doc.include_equip_in_total ? Number(eq.amount || 0).toFixed(2) : "-"}</td>
    `;
    tbody.appendChild(tr);
  });
}

function updateQuoteTotalsFoot(q) {
  const sup = q.supplier_info || {};
  document.getElementById("qSubtotalParts").textContent = q.subtotal_parts.toFixed(2);
  document.getElementById("qTaxRateLabel").textContent = q.tax_rate;
  const extra = (Number(q.freight) || 0) - (Number(q.discount_amount) || 0) + (q.include_equip_in_total ? q.subtotal_equip : 0);
  document.getElementById("qExtraDiff").textContent = extra.toFixed(2);
  document.getElementById("qTotalCn").textContent = q.total_amount_cn;
  document.getElementById("qTotalNum").textContent = `¥${q.total_amount.toFixed(2)}`;

  document.getElementById("qSignSupName").textContent = sup.company_name || "";
  document.getElementById("qSignSupContact").textContent = sup.company_contact || "";
  document.getElementById("qSignSupPhone").textContent = sup.company_phone || "";
  document.getElementById("qSignSupAddr").textContent = sup.company_address || "";
  document.getElementById("qSignCusName").textContent = q.customer_name || "";
}

function syncQuoteInputsFromDOM() {
  const q = state.currentQuote;
  if (!q) return;
  q.customer_name = document.getElementById("qCustomerName").value.trim();
  q.customer_contact = document.getElementById("qCustomerContact").value.trim();
  q.customer_phone = document.getElementById("qCustomerPhone").value.trim();
  q.quote_date = document.getElementById("qQuoteDate").value;
  q.project_name = document.getElementById("qProjectName").value.trim();
  q.valid_until = document.getElementById("qValidUntil").value;
  q.freight = Number(document.getElementById("qFreightInp").value) || 0;
  q.discount_amount = Number(document.getElementById("qDiscountInp").value) || 0;
  q.tax_rate = Number(document.getElementById("qTaxRateInp").value) || 13;
  q.terms_text = document.getElementById("qTermsTextarea").value;
  q.status = document.getElementById("selQuoteStatus").value;
  q.include_equip_in_total = document.getElementById("chkQuoteEquipInTotal").checked;
  q.supplier_info = {
    ...(q.supplier_info || {}),
    company_name: document.getElementById("inpQSupName").value.trim(),
    company_contact: document.getElementById("inpQSupContact").value.trim(),
    company_phone: document.getElementById("inpQSupPhone").value.trim(),
    company_address: document.getElementById("inpQSupAddr").value.trim(),
  };
  recalcDocTotalsJS(q);
}

async function saveCurrentQuotation(silent = false) {
  if (!state.currentQuote) return null;
  syncQuoteInputsFromDOM();
  if (state.currentQuote.quote_no === "待保存生成") delete state.currentQuote.quote_no;
  const res = await fetch("/api/quotations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(state.currentQuote),
  });
  if (res.ok) {
    state.currentQuote = (await res.json()).quotation;
    renderQuotationSheet();
    loadQuoteHistoryList();
    if (!silent) toast(`报价单已保存: ${state.currentQuote.quote_no}`);
    return state.currentQuote;
  }
  return null;
}

async function loadQuoteHistoryList() {
  const kw = document.getElementById("inpQuoteSearch").value.trim();
  const res = await fetch(`/api/quotations?keyword=${encodeURIComponent(kw)}`);
  if (!res.ok) return;
  const data = await res.json();
  const box = document.getElementById("quoteHistoryList");
  box.innerHTML = "";
  if (!data.quotations || !data.quotations.length) {
    box.innerHTML = `<div class="empty-hint">暂无历史报价单</div>`;
    return;
  }
  for (const q of data.quotations) {
    const card = document.createElement("div");
    card.className = "part-card" + (state.currentQuote && state.currentQuote.id === q.id ? " active" : "");
    card.innerHTML = `
      <div class="part-card-top">
        <span class="part-card-title">${q.customer_name}</span>
        <span class="status-pill ${q.status === "已转合同" ? "confirmed" : "pending"}">${q.status}</span>
      </div>
      <div class="part-card-meta">
        <div><strong>${q.quote_no}</strong> · ¥${Number(q.total_amount).toFixed(2)}</div>
        <div>${q.project_name || ""} (${q.items.length}项)</div>
        <div style="display:flex;justify-content:space-between;margin-top:3px">
          <span>${q.updated_at.slice(0, 16)}</span>
          <button class="icon-btn del-q" title="删除">🗑</button>
        </div>
      </div>
    `;
    card.addEventListener("click", (e) => {
      if (e.target.closest(".del-q")) return;
      state.currentQuote = q;
      renderQuotationSheet();
      loadQuoteHistoryList();
    });
    card.querySelector(".del-q").addEventListener("click", async (e) => {
      e.stopPropagation();
      await fetch(`/api/quotations/${q.id}`, { method: "DELETE" });
      loadQuoteHistoryList();
    });
    box.appendChild(card);
  }
}

// =========================================================================
// STEP 5: 1-CLICK QUOTATION -> CONTRACT AUTO-CONVERSION & ARCHIVE
// =========================================================================

async function convertActiveQuoteToContract() {
  const savedQ = await saveCurrentQuotation(true);
  if (!savedQ || !savedQ.id) {
    toast("请先保存报价单后再转换合同", true);
    return;
  }
  const res = await fetch(`/api/quotations/${savedQ.id}/convert-to-contract`, { method: "POST" });
  if (!res.ok) {
    toast("转换合同失败", true);
    return;
  }
  const data = await res.json();
  state.currentContract = data.contract;
  state.currentQuote.status = "已转合同";
  state.currentQuote.linked_contract_id = state.currentContract.id;
  switchStep(5);
  renderContractSheet();
  loadContractHistoryList();
  toast(`已自动转换为同格式合同: ${state.currentContract.contract_no}`);
}

function renderContractSheet() {
  const ct = state.currentContract;
  if (!ct) return;
  recalcDocTotalsJS(ct);

  const buyer = ct.buyer_info || {};
  const seller = ct.seller_info || {};
  const clauses = ct.clauses || {};

  document.getElementById("ctActiveNoBadge").textContent = ct.contract_no || "草稿合同";
  document.getElementById("ctLinkedQuoteNote").textContent = ct.quote_no ? `源自报价单: ${ct.quote_no}` : "";
  document.getElementById("ctTitleInp").value = ct.contract_title || "产品购销及钢板下料加工合同";
  document.getElementById("ctBuyerName").value = buyer.name || "";
  document.getElementById("ctContractNo").value = ct.contract_no || "";
  document.getElementById("ctSellerName").value = seller.name || "";
  document.getElementById("ctQuoteNo").value = ct.quote_no || "";
  document.getElementById("ctProjectName").value = ct.project_name || "";
  document.getElementById("ctSignDate").value = ct.sign_date || "";
  document.getElementById("ctSignPlace").value = ct.sign_place || "";

  document.getElementById("selContractStatus").value = ct.status || "待签署";
  document.getElementById("inpCtFreight").value = ct.freight || 0;
  document.getElementById("inpCtDiscount").value = ct.discount_amount || 0;
  document.getElementById("chkCtEquipInTotal").checked = Boolean(ct.include_equip_in_total);

  // Render IDENTICAL 10-column commercial table
  const tbody = document.getElementById("contractItemsTbody");
  tbody.innerHTML = "";
  (ct.items || []).forEach((it, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="text-center">${idx + 1}</td>
      <td><input type="text" data-f="name" value="${it.name || ""}" /></td>
      <td><input type="text" data-f="spec" value="${it.spec || ""}" /></td>
      <td><input type="text" data-f="material" value="${it.material || ""}" class="text-center" /></td>
      <td><input type="text" data-f="unit" value="${it.unit || "件"}" class="text-center" /></td>
      <td><input type="number" data-f="quantity" value="${it.quantity}" class="num" step="1" /></td>
      <td><input type="number" data-f="unit_weight_kg" value="${it.unit_weight_kg || 0}" class="num" step="0.01" /></td>
      <td><input type="number" data-f="unit_price" value="${it.unit_price}" class="num" step="0.1" /></td>
      <td class="text-right"><strong class="row-amt">${it.amount.toFixed(2)}</strong></td>
      <td><input type="text" data-f="remark" value="${it.remark || ""}" /></td>
    `;
    tr.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const f = inp.dataset.f;
        it[f] = inp.type === "number" ? Number(inp.value) || 0 : inp.value;
        recalcDocTotalsJS(ct);
        tr.querySelector(".row-amt").textContent = it.amount.toFixed(2);
        updateContractTotalsFoot(ct);
      });
    });
    tbody.appendChild(tr);
  });

  renderEquipmentSubtable(ct, "contractEquipBlock", "ctEquipSectionTitle", "contractEquipTbody");

  document.getElementById("ctClauseDeliveryTime").value = clauses.delivery_time || "";
  document.getElementById("ctClauseDeliveryPlace").value = clauses.delivery_place || "";
  document.getElementById("ctClausePayment").value = clauses.payment_terms || "";
  document.getElementById("ctClauseQuality").value = clauses.quality_terms || "";
  document.getElementById("ctClauseDispute").value = clauses.dispute_terms || "";

  document.getElementById("ctSealBuyerName").textContent = buyer.name || "";
  document.getElementById("ctBuyerContact").value = buyer.contact || "";
  document.getElementById("ctBuyerPhone").value = buyer.phone || "";
  document.getElementById("ctBuyerAddr").value = buyer.address || "";
  document.getElementById("ctBuyerTaxNo").value = buyer.tax_no || "";
  document.getElementById("ctBuyerBank").value = buyer.bank || "";

  document.getElementById("ctSealSellerName").textContent = seller.name || "";
  document.getElementById("ctSellerContact").value = seller.contact || "";
  document.getElementById("ctSellerPhone").value = seller.phone || "";
  document.getElementById("ctSellerAddr").value = seller.address || "";
  document.getElementById("ctSellerTaxNo").value = seller.tax_no || "";
  document.getElementById("ctSellerBank").value = seller.bank || "";

  updateContractTotalsFoot(ct);
}

function updateContractTotalsFoot(ct) {
  document.getElementById("ctSubtotalParts").textContent = ct.subtotal_parts.toFixed(2);
  document.getElementById("ctTaxRateLabel").textContent = ct.tax_rate;
  document.getElementById("ctTotalCn").textContent = ct.total_amount_cn;
  document.getElementById("ctTotalNum").textContent = `¥${ct.total_amount.toFixed(2)}`;
}

function syncContractInputsFromDOM() {
  const ct = state.currentContract;
  if (!ct) return;
  ct.contract_title = document.getElementById("ctTitleInp").value.trim();
  ct.project_name = document.getElementById("ctProjectName").value.trim();
  ct.sign_date = document.getElementById("ctSignDate").value;
  ct.sign_place = document.getElementById("ctSignPlace").value.trim();
  ct.status = document.getElementById("selContractStatus").value;
  ct.freight = Number(document.getElementById("inpCtFreight").value) || 0;
  ct.discount_amount = Number(document.getElementById("inpCtDiscount").value) || 0;
  ct.include_equip_in_total = document.getElementById("chkCtEquipInTotal").checked;

  ct.buyer_info = {
    name: document.getElementById("ctBuyerName").value.trim(),
    contact: document.getElementById("ctBuyerContact").value.trim(),
    phone: document.getElementById("ctBuyerPhone").value.trim(),
    address: document.getElementById("ctBuyerAddr").value.trim(),
    tax_no: document.getElementById("ctBuyerTaxNo").value.trim(),
    bank: document.getElementById("ctBuyerBank").value.trim(),
  };
  ct.seller_info = {
    name: document.getElementById("ctSellerName").value.trim(),
    contact: document.getElementById("ctSellerContact").value.trim(),
    phone: document.getElementById("ctSellerPhone").value.trim(),
    address: document.getElementById("ctSellerAddr").value.trim(),
    tax_no: document.getElementById("ctSellerTaxNo").value.trim(),
    bank: document.getElementById("ctSellerBank").value.trim(),
  };
  ct.clauses = {
    delivery_time: document.getElementById("ctClauseDeliveryTime").value.trim(),
    delivery_place: document.getElementById("ctClauseDeliveryPlace").value.trim(),
    payment_terms: document.getElementById("ctClausePayment").value.trim(),
    quality_terms: document.getElementById("ctClauseQuality").value.trim(),
    dispute_terms: document.getElementById("ctClauseDispute").value.trim(),
  };
  recalcDocTotalsJS(ct);
}

async function saveCurrentContract() {
  if (!state.currentContract) return null;
  syncContractInputsFromDOM();
  const res = await fetch("/api/contracts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(state.currentContract),
  });
  if (res.ok) {
    state.currentContract = (await res.json()).contract;
    renderContractSheet();
    loadContractHistoryList();
    toast(`合同已保存: ${state.currentContract.contract_no}`);
    return state.currentContract;
  }
  return null;
}

async function loadContractHistoryList() {
  const kw = document.getElementById("inpContractSearch").value.trim();
  const res = await fetch(`/api/contracts?keyword=${encodeURIComponent(kw)}`);
  if (!res.ok) return;
  const data = await res.json();
  const box = document.getElementById("contractHistoryList");
  box.innerHTML = "";
  if (!data.contracts || !data.contracts.length) {
    box.innerHTML = `<div class="empty-hint">暂无历史合同（可在步骤 4 报价单中点击“一键转为同格式合同”）</div>`;
    return;
  }
  if (!state.currentContract) {
    state.currentContract = data.contracts[0];
    renderContractSheet();
  }
  for (const c of data.contracts) {
    const card = document.createElement("div");
    card.className = "part-card" + (state.currentContract && state.currentContract.id === c.id ? " active" : "");
    card.innerHTML = `
      <div class="part-card-top">
        <span class="part-card-title">${(c.buyer_info && c.buyer_info.name) || "甲方客户"}</span>
        <span class="status-pill confirmed">${c.status}</span>
      </div>
      <div class="part-card-meta">
        <div><strong>${c.contract_no}</strong> · ¥${Number(c.total_amount).toFixed(2)}</div>
        <div>源报价: ${c.quote_no || "--"}</div>
        <div style="display:flex;justify-content:space-between;margin-top:3px">
          <span>${c.updated_at.slice(0, 16)}</span>
          <button class="icon-btn del-c" title="删除">🗑</button>
        </div>
      </div>
    `;
    card.addEventListener("click", (e) => {
      if (e.target.closest(".del-c")) return;
      state.currentContract = c;
      renderContractSheet();
      loadContractHistoryList();
    });
    card.querySelector(".del-c").addEventListener("click", async (e) => {
      e.stopPropagation();
      await fetch(`/api/contracts/${c.id}`, { method: "DELETE" });
      if (state.currentContract && state.currentContract.id === c.id) state.currentContract = null;
      loadContractHistoryList();
    });
    box.appendChild(card);
  }
}

// =========================================================================
// MODALS: HOLE, PARAM PART, QUOTE TEMPLATE MANAGER, EQUIPMENT CONFIG, SETTINGS
// =========================================================================

function showModalCard(cardId) {
  document.getElementById("modalBackdrop").hidden = false;
  for (const id of ["modalHoleCard", "modalParamPartCard", "modalTemplateCard", "modalEquipCard", "modalSettingsCard"]) {
    document.getElementById(id).hidden = id !== cardId;
  }
}

function closeModals() {
  document.getElementById("modalBackdrop").hidden = true;
}

function openHoleModal(existingHole = null) {
  const p = getSelectedPart();
  if (!p) return;
  state.editingHoleId = existingHole ? existingHole.id : null;
  document.getElementById("modalHoleX").value = existingHole ? existingHole.cx : Number((p.width_mm * 0.5).toFixed(1));
  document.getElementById("modalHoleY").value = existingHole ? existingHole.cy : Number((p.height_mm * 0.5).toFixed(1));
  document.getElementById("modalHoleD").value = existingHole ? existingHole.diameter : 20;
  showModalCard("modalHoleCard");
}

function openTemplateModal() {
  const sel = document.getElementById("tplModalSelect");
  sel.innerHTML = "";
  for (const t of state.templates) {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.name;
    sel.appendChild(opt);
  }
  const curId = document.getElementById("selQuoteTemplate").value;
  if (curId) sel.value = curId;
  populateTemplateModalFields(sel.value);
  showModalCard("modalTemplateCard");
}

function populateTemplateModalFields(tplId) {
  const t = state.templates.find((x) => x.id === tplId) || state.templates[0] || {};
  document.getElementById("tplModalName").value = t.name || "";
  document.getElementById("tplCompanyName").value = t.company_name || "";
  document.getElementById("tplCompanyContact").value = t.company_contact || "";
  document.getElementById("tplCompanyPhone").value = t.company_phone || "";
  document.getElementById("tplCompanyAddr").value = t.company_address || "";
  document.getElementById("tplCompanyBank").value = t.company_bank || "";
  document.getElementById("tplWeightMode").value = t.weight_mode || "gross";
  document.getElementById("tplLossFactor").value = t.loss_factor ?? 1.15;
  document.getElementById("tplTaxRate").value = t.tax_rate ?? 13;
  document.getElementById("tplCutRate").value = t.cut_price_per_m_mm ?? 0.18;
  document.getElementById("tplPierceRate").value = t.pierce_price ?? 0.5;
  document.getElementById("tplMarginPct").value = t.profit_margin_pct ?? 12;
  document.getElementById("tplMatPricesJson").value = JSON.stringify(t.material_prices || { Q235B: 4.2, Q345R: 5.1, Q355D: 4.85 });
  document.getElementById("tplQuoteTerms").value = t.quote_terms || "";
}

function openEquipmentModal(target = "quote") {
  state.equipModalTarget = target;
  const doc = target === "contract" ? state.currentContract : state.currentQuote;
  if (!doc) return;
  state.equipModalDraft = JSON.parse(JSON.stringify(doc.equipment || []));
  document.getElementById("modalChkEquipInTotal").checked = Boolean(doc.include_equip_in_total);
  renderEquipmentModalLists();
  showModalCard("modalEquipCard");
}

function renderEquipmentModalLists() {
  const catBox = document.getElementById("equipCatalogModalList");
  catBox.innerHTML = "";
  for (const eq of state.equipCatalog) {
    const row = document.createElement("div");
    row.className = "hole-item";
    row.innerHTML = `
      <div><strong>[${eq.category}] ${eq.name}</strong> <span style="color:#64748b">${eq.model}</span></div>
      <button class="btn btn-xs btn-outline">＋加入</button>
    `;
    row.querySelector("button").addEventListener("click", () => {
      const existing = state.equipModalDraft.find((x) => x.name === eq.name && x.model === eq.model);
      if (existing) {
        existing.quantity = Number(existing.quantity || 1) + 1;
      } else {
        state.equipModalDraft.push({
          equip_id: eq.id,
          category: eq.category,
          name: eq.name,
          model: eq.model,
          specs: eq.specs,
          unit: eq.unit || "台",
          quantity: 1,
          unit_price: eq.unit_price || 0,
          remark: eq.remark || "",
        });
      }
      renderEquipmentModalLists();
    });
    catBox.appendChild(row);
  }

  const activeBox = document.getElementById("docActiveEquipModalList");
  activeBox.innerHTML = "";
  if (!state.equipModalDraft.length) {
    activeBox.innerHTML = `<div class="empty-hint">未选配设备，请从左侧点击“＋加入”</div>`;
    return;
  }
  state.equipModalDraft.forEach((eq, idx) => {
    const row = document.createElement("div");
    row.className = "hole-item";
    row.innerHTML = `
      <div style="flex:1;min-width:0">
        <strong>${eq.name}</strong> (${eq.model || "标准"})
      </div>
      <div style="display:flex;align-items:center;gap:4px">
        <input type="number" class="mini-num-inp eq-q" value="${eq.quantity || 1}" min="1" style="width:48px !important" title="数量" />
        <input type="number" class="mini-num-inp eq-p" value="${eq.unit_price || 0}" step="50" style="width:66px !important" title="单价(元)" />
        <button class="icon-btn del-eq">✕</button>
      </div>
    `;
    row.querySelector(".eq-q").addEventListener("input", (e) => {
      eq.quantity = Math.max(1, Number(e.target.value) || 1);
    });
    row.querySelector(".eq-p").addEventListener("input", (e) => {
      eq.unit_price = Math.max(0, Number(e.target.value) || 0);
    });
    row.querySelector(".del-eq").addEventListener("click", () => {
      state.equipModalDraft.splice(idx, 1);
      renderEquipmentModalLists();
    });
    activeBox.appendChild(row);
  });
}

// =========================================================================
// EVENT BINDINGS
// =========================================================================

function bindEvents() {
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!btn.disabled) switchStep(Number(btn.dataset.step));
    });
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => btn.addEventListener("click", closeModals));

  // Topbar Save Task & Settings
  document.getElementById("btnSaveTaskTop").addEventListener("click", saveCurrentTaskToDB);
  document.getElementById("btnOpenSettings").addEventListener("click", async () => {
    const r = await fetch("/api/settings");
    if (r.ok) {
      const d = await r.json();
      document.getElementById("inpOdaPath").value = d.oda_converter_path || "";
      document.getElementById("detectedOdaHint").textContent = d.dwg_converter_detected
        ? `当前已生效转换器: ${d.dwg_converter_detected}`
          : "当前未检测到 DWG 转换器，内嵌缩略图仅供预览。请配置矢量转换器后重新导入，或提供 DXF 文件。";
    }
    showModalCard("modalSettingsCard");
  });
  document.getElementById("btnSaveSettings").addEventListener("click", async () => {
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ oda_converter_path: document.getElementById("inpOdaPath").value }),
    });
    closeModals();
    loadSamplesList();
    toast("系统设置已更新");
  });

  // Step 1 Events
  document.getElementById("btnNewBlankTask").addEventListener("click", () => {
    state.sessionId = null;
    state.taskNo = "";
    state.taskTitle = "";
    state.customerName = "";
    state.files = [];
    state.parts = [];
    resetNesting();
    document.getElementById("inpTaskTitle").value = "";
    document.getElementById("inpTaskCustomer").value = "";
    renderUploadedQueueTable();
    updateTopBadges();
    toast("已开启新空白任务");
  });
  document.getElementById("inpTaskSearch").addEventListener("input", loadTaskHistoryList);
  document.getElementById("btnGoStep2FromQueue").addEventListener("click", () => switchStep(2));
  document.getElementById("btnClearSessionFiles").addEventListener("click", () => {
    state.sessionId = null;
    state.files = [];
    state.parts = [];
    resetNesting();
    renderUploadedQueueTable();
    updateTopBadges();
  });

  const dz = document.getElementById("batchDropzone");
  const fi = document.getElementById("batchFileInput");
  dz.addEventListener("click", () => fi.click());
  fi.addEventListener("change", (e) => {
    if (e.target.files.length) uploadBatchFiles(Array.from(e.target.files));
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
    if (e.dataTransfer.files.length) uploadBatchFiles(Array.from(e.dataTransfer.files));
  });

  document.getElementById("btnSelectAllPdfSamples").addEventListener("click", () => {
    document.querySelectorAll(".sample-chk").forEach((c) => {
      if (c.value.toLowerCase().endsWith(".pdf")) c.checked = true;
    });
  });
  document.getElementById("btnLoadSelectedSamples").addEventListener("click", () => {
    const names = Array.from(document.querySelectorAll(".sample-chk:checked")).map((c) => c.value);
    loadSamplesBatch(names, true);
  });

  // Step 2 Events
  document.getElementById("selActiveSourceFile").addEventListener("change", (e) => selectSourceFile(e.target.value));

  document.getElementById("btnPdfFit").addEventListener("click", fitPdfCanvas);
  document.getElementById("btnPdfZoomIn").addEventListener("click", () => {
    state.pdfView.scale *= 1.25;
    drawPdfCanvas();
  });
  document.getElementById("btnPdfZoomOut").addEventListener("click", () => {
    state.pdfView.scale /= 1.25;
    drawPdfCanvas();
  });
  const rotateBtn = document.getElementById("btnPdfRotate");
  rotateBtn.addEventListener("click", async () => {
    const { sessionId, activeFileId: fileId } = state;
    if (!sessionId || !fileId) return;
    const isPageCandidate = (p) => p.source_file_id === fileId && p.source_filename !== "手动参数化创建";
    if (state.parts.some(isPageCandidate) &&
        !window.confirm("旋转将重新识别本页，替换本页的识别结果、框选件及其人工修改，并清除当前排版。继续旋转吗？")) return;
    setBoxExtractMode(false);
    rotateBtn.disabled = true;
    try {
      const res = await fetch(`/api/session/${sessionId}/file/${fileId}/rotate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ delta_deg: 90 }),
      });
      if (!res.ok) return showRequestError(res, "旋转图纸失败");
      const s = await res.json();
      if (state.sessionId !== sessionId) return;
      const page = s.files.find((f) => f.file_id === fileId);
      state.files = state.files.map((f) => f.file_id === fileId ? page : f);
      const incoming = s.parts.filter(isPageCandidate);
      if (incoming.length || state.parts.some(isPageCandidate)) {
        state.parts = state.parts.filter((p) => !isPageCandidate(p)).concat(incoming);
        resetNesting();
      }
      state.pdfImgCache = {};
      renderUploadedQueueTable();
      if (state.activeFileId === fileId) await selectSourceFile(fileId, incoming[0]);
      else renderPartList();
    } catch (err) {
      toast(`旋转图纸失败，${err.message}`, true);
    } finally {
      rotateBtn.disabled = false;
    }
  });

  const btnBoxExtract = document.getElementById("btnToggleBoxExtract");
  btnBoxExtract.addEventListener("click", () => setBoxExtractMode(!state.boxExtractMode));

  const pdfCvs = document.getElementById("pdfCanvas");
  pdfCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = pdfCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const f = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    state.pdfView.tx = mx - (mx - state.pdfView.tx) * f;
    state.pdfView.ty = my - (my - state.pdfView.ty) * f;
    state.pdfView.scale *= f;
    drawPdfCanvas();
  });
  pdfCvs.addEventListener("mousedown", (e) => {
    const rect = pdfCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    if (state.boxExtractMode && e.button === 0) {
      state.cropDrag = { startX: mx, startY: my, curX: mx, curY: my };
    } else {
      state.pdfView.dragging = true;
      state.pdfView.lastX = e.clientX;
      state.pdfView.lastY = e.clientY;
    }
  });

  const cadCvs = document.getElementById("cadCanvas");
  cadCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = cadCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const f = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    state.cadView.tx = mx - (mx - state.cadView.tx) * f;
    state.cadView.ty = my - (my - state.cadView.ty) * f;
    state.cadView.scale *= f;
    drawCadCanvas();
  });
  let cadDownPos = null;
  cadCvs.addEventListener("mousedown", (e) => {
    state.cadView.dragging = true;
    state.cadView.lastX = e.clientX;
    state.cadView.lastY = e.clientY;
    cadDownPos = { x: e.clientX, y: e.clientY };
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
    renderPartList();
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
    if (p.status !== "confirmed" || p.needs_calibration) {
      const warning = p.needs_calibration ? "尺寸未经校准" : "零件尚未确认";
      if (!window.confirm([`「${p.name}」${warning}。`, ...reviewReasons(p), "导出文件仅供核对，不可直接下料。继续导出草稿吗？"].join("\n"))) return;
    }
    const res = await fetch("/api/export/part-dxf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ part: p }),
    });
    if (!res.ok) return showRequestError(res, "单件 DXF 导出失败");
    await saveDownloadedResponse(res, `${p.name}.dxf`, "CAD DXF 文件 (*.dxf)", false);
  });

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
      else markPartChanged(p);
      renderReviewStatus(p);
      updatePartMetricsDisplay(p);
      renderPartList();
    });
  }
  document.getElementById("chkIncludeNesting").addEventListener("change", (e) => {
    const p = getSelectedPart();
    if (!p) return;
    p.include_in_nesting = e.target.checked;
    resetNesting();
    renderPartList();
  });

  const inpW = document.getElementById("inpCalibW");
  const inpH = document.getElementById("inpCalibH");
  for (const input of [inpW, inpH]) {
    input.addEventListener("input", () => {
      const p = getSelectedPart();
      if (!p || p.needs_calibration) return;
      p.needs_calibration = true;
      markPartChanged(p);
      renderReviewStatus(p);
      renderPartList();
    });
  }
  inpW.addEventListener("input", () => {
    const p = getSelectedPart();
    if (p && document.getElementById("chkLockAspect").checked && p.width_mm > 0) {
      inpH.value = Number(((p.height_mm * (Number(inpW.value) || p.width_mm)) / p.width_mm).toFixed(2));
    }
  });
  inpH.addEventListener("input", () => {
    const p = getSelectedPart();
    if (p && document.getElementById("chkLockAspect").checked && p.height_mm > 0) {
      inpW.value = Number(((p.width_mm * (Number(inpH.value) || p.height_mm)) / p.height_mm).toFixed(2));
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
      toast(`已按比例 ×${m} 校准尺寸`);
    });
  });
  document.getElementById("btnApplySizeCalib").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    const tw = Number(inpW.value), th = Number(inpH.value);
    if (Number.isFinite(tw) && Number.isFinite(th) && tw > 0.5 && th > 0.5 && p.width_mm > 0 && p.height_mm > 0) {
      scalePartGeometry(p, tw / p.width_mm, th / p.height_mm);
      populatePartInspector();
      renderPartList();
      fitCadCanvas();
      toast(`已校准为 ${p.width_mm} × ${p.height_mm} mm`);
    } else toast("请输入有效的宽度和高度（均需大于 0.5 mm）", true);
  });

  document.getElementById("btnIgnorePart").addEventListener("click", () => {
    const p = getSelectedPart();
    if (!p) return;
    p.status = p.status === "ignored" ? "pending" : "ignored";
    resetNesting();
    populatePartInspector();
    renderPartList();
  });

  document.getElementById("btnConfirmCurPart").addEventListener("click", async () => {
    const p = getSelectedPart();
    if (!p || p.status === "ignored") return;
    if (p.needs_calibration) return toast("请先应用外形尺寸校准", true);
    p.status = "confirmed";
    const nextPending = state.parts.find((x) => isIncluded(x) && (x.status !== "confirmed" || x.needs_calibration));
    if (nextPending) {
      await selectSourceFile(nextPending.source_file_id, nextPending);
      toast("已确认并切至下一零件");
    } else {
      renderPartList();
      populatePartInspector();
      toast("已确认，所有勾选件均已核对");
    }
  });

  document.getElementById("btnConfirmAllAndNest").addEventListener("click", () => {
    const selected = state.parts.filter(isIncluded);
    if (selected.some(needsSingleCheck)) return toast("有零件尚需人工核对，请逐件确认或取消勾选", true);
    for (const p of selected) p.status = "confirmed";
    renderPartList();
    populatePartInspector();
    runAutoNesting();
  });

  // Hole & Parametric Part Modal Saves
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
      p.holes.push({ id: uid("hole"), type: "circle", cx, cy, diameter: d, points: makeCirclePoints(cx, cy, d) });
    }
    recalcPartLocal(p);
    closeModals();
    populatePartInspector();
    renderPartList();
    drawCadCanvas();
  });

  document.getElementById("btnNewParamPart").addEventListener("click", () => showModalCard("modalParamPartCard"));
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
    const cx = d1 * 0.5, cy = shape === "ring" ? d1 * 0.5 : d2 * 0.5;
    const outer = shape === "ring" ? makeCirclePoints(cx, cy, d1, 64) : [[0, 0], [d1, 0], [d1, d2], [0, d2]];
    const holes = [];
    if (hd > 0 && hd < Math.min(d1, shape === "ring" ? d1 : d2)) {
      holes.push({ id: uid("hole"), type: "circle", cx, cy, diameter: hd, points: makeCirclePoints(cx, cy, hd, 48) });
    }
    const base = getSelectedPart();
    const newP = {
      id: uid("part"),
      name,
      material: base ? base.material : "Q235B",
      thickness: base ? base.thickness : 12,
      quantity: 4,
      status: "pending",
      include_in_nesting: true,
      source_file_id: state.activeFileId,
      source_filename: "手动参数化创建",
      circular_outer: shape === "ring",
      pdf_bbox: null,
      outer,
      holes,
    };
    recalcPartLocal(newP);
    state.parts.push(newP);
    renderUploadedQueueTable();
    state.selectedPartId = newP.id;
    state.selectedHoleId = null;
    closeModals();
    renderPartList();
    populatePartInspector();
    fitCadCanvas();
  });

  // Step 3 Nesting Events
  document.getElementById("selSheetPreset").addEventListener("change", (e) => {
    if (e.target.value !== "custom") {
      const [w, h] = e.target.value.split("x").map(Number);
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
    g.sheets.push({ sheet_index: g.sheets.length + 1, utilization_pct: 0, part_count: 0, placements: [] });
    state.activeSheetIdx = g.sheets.length - 1;
    state.selectedPlacementUid = null;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  });

  const rotateSelectedPl = (deg) => {
    const s = getActiveSheet();
    const pl = s && state.selectedPlacementUid ? s.placements.find((x) => x.uid === state.selectedPlacementUid) : null;
    if (!pl) return;
    pushUndoSnapshot();
    pl.angle = Number((((pl.angle + deg) % 360) + 360) % 360);
    recomputeSheetCollisionsAndKPIs();
    drawNestCanvas();
  };
  document.getElementById("btnNestRotLeft90").addEventListener("click", () => rotateSelectedPl(90));
  document.getElementById("btnNestRotRight90").addEventListener("click", () => rotateSelectedPl(-90));
  document.getElementById("btnNestRot15").addEventListener("click", () => rotateSelectedPl(15));

  document.getElementById("btnNestDuplicate").addEventListener("click", () => {
    const s = getActiveSheet();
    const pl = s && state.selectedPlacementUid ? s.placements.find((x) => x.uid === state.selectedPlacementUid) : null;
    if (!pl) return;
    pushUndoSnapshot();
    const copy = { ...pl, uid: uid("pl"), cx: pl.cx + 45, cy: pl.cy + 45 };
    s.placements.push(copy);
    state.selectedPlacementUid = copy.uid;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  });

  const deleteSelectedPl = () => {
    const s = getActiveSheet();
    if (!s || !state.selectedPlacementUid) return;
    pushUndoSnapshot();
    s.placements = s.placements.filter((x) => x.uid !== state.selectedPlacementUid);
    state.selectedPlacementUid = null;
    recomputeSheetCollisionsAndKPIs();
    renderNestSidebars();
    drawNestCanvas();
  };
  document.getElementById("btnNestDeletePl").addEventListener("click", deleteSelectedPl);

  for (const [id, key] of [["inpPlX", "cx"], ["inpPlY", "cy"], ["inpPlAngle", "angle"]]) {
    document.getElementById(id).addEventListener("change", () => pushUndoSnapshot());
    document.getElementById(id).addEventListener("input", (e) => {
      const s = getActiveSheet();
      const pl = s && state.selectedPlacementUid ? s.placements.find((x) => x.uid === state.selectedPlacementUid) : null;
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

  const nestCvs = document.getElementById("nestCanvas");
  nestCvs.addEventListener("contextmenu", (e) => e.preventDefault());
  nestCvs.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = nestCvs.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const f = e.deltaY < 0 ? 1.16 : 1 / 1.16;
    state.nestView.tx = mx - (mx - state.nestView.tx) * f;
    state.nestView.ty = my - (my - state.nestView.ty) * f;
    state.nestView.scale *= f;
    drawNestCanvas();
  });

  nestCvs.addEventListener("mousedown", (e) => {
    const sheet = getActiveSheet();
    if (!sheet) return;
    const rect = nestCvs.getBoundingClientRect();
    const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
    const partsMap = getPartsByIdMap();
    if (e.button === 1 || e.button === 2) {
      state.nestView.panning = true;
      state.nestView.lastX = e.clientX;
      state.nestView.lastY = e.clientY;
      return;
    }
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
    const [wx, wy] = screenToNest(sx, sy);
    let hitPl = null, bestArea = Infinity;
    for (let i = sheet.placements.length - 1; i >= 0; i--) {
      const pl = sheet.placements[i];
      const part = partsMap[pl.part_id];
      if (!part) continue;
      const gm = getPlacementWorldGeometry(pl, part);
      if (wx >= gm.aabb[0] && wx <= gm.aabb[2] && wy >= gm.aabb[1] && wy <= gm.aabb[3] && pointInPoly([wx, wy], gm.outer)) {
        const area = (gm.aabb[2] - gm.aabb[0]) * (gm.aabb[3] - gm.aabb[1]);
        if (area < bestArea) {
          bestArea = area;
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
    } else {
      state.selectedPlacementUid = null;
      state.nestView.panning = true;
      state.nestView.lastX = e.clientX;
      state.nestView.lastY = e.clientY;
    }
    recomputeSheetCollisionsAndKPIs();
    drawNestCanvas();
  });

  // Global Mouse Move & Up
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
    } else if (state.cadView.dragging) {
      state.cadView.tx += e.clientX - state.cadView.lastX;
      state.cadView.ty += e.clientY - state.cadView.lastY;
      state.cadView.lastX = e.clientX;
      state.cadView.lastY = e.clientY;
      drawCadCanvas();
    } else if (state.nestView.draggingPart) {
      const sheet = getActiveSheet();
      const pl = sheet ? sheet.placements.find((x) => x.uid === state.selectedPlacementUid) : null;
      if (pl) {
        const rect = nestCvs.getBoundingClientRect();
        const [wx, wy] = screenToNest(e.clientX - rect.left, e.clientY - rect.top);
        pl.cx = Number((wx - state.nestView.dragOffsetMmX).toFixed(1));
        pl.cy = Number((wy - state.nestView.dragOffsetMmY).toFixed(1));
        recomputeSheetCollisionsAndKPIs();
        drawNestCanvas();
      }
    } else if (state.nestView.rotatingPart) {
      const sheet = getActiveSheet();
      const pl = sheet ? sheet.placements.find((x) => x.uid === state.selectedPlacementUid) : null;
      if (pl) {
        const rect = nestCvs.getBoundingClientRect();
        const [wx, wy] = screenToNest(e.clientX - rect.left, e.clientY - rect.top);
        let deg = (Math.atan2(wy - pl.cy, wx - pl.cx) * 180) / Math.PI - 90;
        deg = ((deg % 360) + 360) % 360;
        if (!e.shiftKey) {
          const n15 = Math.round(deg / 15) * 15;
          if (Math.abs(deg - n15) < 2.2) deg = n15 % 360;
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

  window.addEventListener("mouseup", async (e) => {
    state.pdfView.dragging = false;
    if (state.cropDrag && state.pdfImg && state.sessionId && state.activeFileId) {
      const { startX, startY, curX, curY } = state.cropDrag;
      setBoxExtractMode(false);
      if (Math.abs(curX - startX) > 12 && Math.abs(curY - startY) > 12) {
        const img = state.pdfImg;
        const ix0 = (Math.min(startX, curX) - state.pdfView.tx) / (state.pdfView.scale * img.width);
        const iy0 = (Math.min(startY, curY) - state.pdfView.ty) / (state.pdfView.scale * img.height);
        const ix1 = (Math.max(startX, curX) - state.pdfView.tx) / (state.pdfView.scale * img.width);
        const iy1 = (Math.max(startY, curY) - state.pdfView.ty) / (state.pdfView.scale * img.height);
        toast("正在提取框选区域的 CAD 轮廓...");
        const { sessionId, activeFileId, pdfImgCache } = state;
        const res = await fetch(`/api/session/${sessionId}/file/${activeFileId}/extract-region`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ crop_bbox: [ix0, iy0, ix1, iy1].map((v) => Math.max(0, Math.min(1, v))) }),
        });
        if (!res.ok) await showRequestError(res, "框选提取失败");
        else {
          const data = await res.json();
          if (sessionId !== state.sessionId || activeFileId !== state.activeFileId || pdfImgCache !== state.pdfImgCache) {
            return toast("原图已切换，已取消本次框选", true);
          }
          if (data.parts && data.parts.length) {
            const added = [];
            for (const np of data.parts) {
              if (alreadyExtracted(np)) continue;
              np.name = `框选零件-${state.parts.length + 1}`;
              state.parts.push(np);
              added.push(np);
            }
            if (!added.length) return toast("该区域已有候选件。如需替换，请先忽略旧件再框选", true);
            state.selectedPartId = added[0].id;
            state.selectedHoleId = null;
            resetNesting();
            renderUploadedQueueTable();
            renderPartList();
            populatePartInspector();
            fitCadCanvas();
            drawPdfCanvas();
            const skipped = data.parts.length - added.length;
            toast(`新增 ${added.length} 个候选件${skipped ? `，跳过 ${skipped} 个疑似重复件` : ""}`);
          } else {
            toast("框选区域未检出闭合轮廓", true);
          }
        }
      }
    }
    if (state.cadView.dragging && cadDownPos && Math.hypot(e.clientX - cadDownPos.x, e.clientY - cadDownPos.y) < 4 && e.target === cadCvs) {
      const p = getSelectedPart();
      if (p && p.holes.length) {
        const rect = cadCvs.getBoundingClientRect();
        const [cx, cy] = screenToCad(e.clientX - rect.left, e.clientY - rect.top);
        const hit = p.holes.find((h) => h.points && pointInPoly([cx, cy], h.points));
        state.selectedHoleId = hit ? hit.id : null;
        document.getElementById("btnDeleteSelectedHole").disabled = !state.selectedHoleId;
        renderHoleList(p);
        drawCadCanvas();
      }
    }
    state.cadView.dragging = false;
    cadDownPos = null;
    if (state.nestView.draggingPart || state.nestView.rotatingPart) renderNestSidebars();
    state.nestView.draggingPart = false;
    state.nestView.rotatingPart = false;
    state.nestView.panning = false;
  });

  // Step 3 Exports & Auto-Import to Quotation
  document.getElementById("btnExportSheetDxf").addEventListener("click", async () => {
    const g = getActiveGroup();
    if (!g) return toast("请先完成排版", true);
    const res = await fetch("/api/export/sheet-dxf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ group: g, parts: state.parts }),
    });
    if (!res.ok) return showRequestError(res, "整板 DXF 导出失败");
    await saveDownloadedResponse(res, `钢板排版_${g.group_key}.dxf`, "CAD DXF 文件 (*.dxf)", false);
  });

  document.getElementById("btnExportNestingXlsx").addEventListener("click", async () => {
    if (!checkReadyForProcessing()) return;
    const title = state.taskTitle || "钢板套料任务";
    const res = await fetch("/api/export/nesting-xlsx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_title: title, parts: state.parts, groups: state.nestGroups }),
    });
    if (!res.ok) return showRequestError(res, "排版明细导出失败");
    await saveDownloadedResponse(res, `排版与零件汇总_${title}.xlsx`, "Excel 工作簿 (*.xlsx)", true);
  });

  document.getElementById("btnAutoImportToQuote").addEventListener("click", generateQuotationFromNesting);

  // ==================== Step 4 Quotation Events ====================
  document.getElementById("inpQuoteSearch").addEventListener("input", loadQuoteHistoryList);
  document.getElementById("btnNewBlankQuote").addEventListener("click", () => {
    state.currentQuote = null;
    initBlankQuotationIfEmpty();
  });
  document.getElementById("btnAddQuoteRow").addEventListener("click", () => {
    if (!state.currentQuote) return;
    state.currentQuote.items.push({
      seq: state.currentQuote.items.length + 1,
      name: "新增加工项",
      spec: "按图",
      material: "Q235B",
      unit: "件",
      quantity: 1,
      unit_weight_kg: 0,
      unit_price: 100,
      amount: 100,
      remark: "",
    });
    renderQuotationSheet();
  });
  document.getElementById("btnDuplicateQuote").addEventListener("click", async () => {
    if (!state.currentQuote) return;
    syncQuoteInputsFromDOM();
    const copy = JSON.parse(JSON.stringify(state.currentQuote));
    delete copy.id;
    delete copy.quote_no;
    copy.status = "已保存";
    copy.linked_contract_id = "";
    state.currentQuote = copy;
    await saveCurrentQuotation();
  });
  document.getElementById("btnSaveQuote").addEventListener("click", () => saveCurrentQuotation(false));

  for (const id of ["qFreightInp", "qDiscountInp", "qTaxRateInp", "qCustomerName", "inpQSupName", "inpQSupContact", "inpQSupPhone", "inpQSupAddr"]) {
    document.getElementById(id).addEventListener("input", () => {
      syncQuoteInputsFromDOM();
      updateQuoteTotalsFoot(state.currentQuote);
    });
  }
  document.getElementById("chkQuoteEquipInTotal").addEventListener("change", () => {
    syncQuoteInputsFromDOM();
    renderQuotationSheet();
  });

  document.getElementById("btnReapplyTemplatePricing").addEventListener("click", async () => {
    if (state.parts.length) {
      await generateQuotationFromNesting();
    } else if (state.currentQuote) {
      const tpl = state.templates.find((t) => t.id === document.getElementById("selQuoteTemplate").value);
      if (tpl) {
        state.currentQuote.template_id = tpl.id;
        state.currentQuote.template_name = tpl.name;
        state.currentQuote.tax_rate = tpl.tax_rate;
        state.currentQuote.terms_text = tpl.quote_terms;
        state.currentQuote.supplier_info = {
          company_name: tpl.company_name,
          company_contact: tpl.company_contact,
          company_phone: tpl.company_phone,
          company_address: tpl.company_address,
          company_bank: tpl.company_bank,
          company_tax_no: tpl.company_tax_no,
        };
        renderQuotationSheet();
        toast(`已套用模板抬头与条款: ${tpl.name}`);
      }
    }
  });

  document.getElementById("btnApplyEquipPresetToQuote").addEventListener("click", () => {
    if (!state.currentQuote) return;
    const pr = state.equipPresets.find((x) => x.id === document.getElementById("selEquipPreset").value);
    if (!pr) return;
    state.currentQuote.equipment = JSON.parse(JSON.stringify(pr.items || []));
    state.currentQuote.include_equip_in_total = Boolean(pr.include_in_total);
    renderQuotationSheet();
    toast(`已套用设备配置预设: ${pr.name}`);
  });

  document.getElementById("btnExportQuoteXlsx").addEventListener("click", async () => {
    if (!state.currentQuote) return;
    syncQuoteInputsFromDOM();
    const res = await fetch("/api/export/quotation-xlsx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.currentQuote),
    });
    if (res.ok) {
      const fn = `报价单_${state.currentQuote.quote_no || "草稿"}_${state.currentQuote.customer_name || ""}.xlsx`;
      await saveDownloadedResponse(res, fn, "Excel 工作簿 (*.xlsx)", true);
    }
  });

  document.getElementById("btnPrintQuote").addEventListener("click", () => window.print());
  document.getElementById("btnConvertToContract").addEventListener("click", convertActiveQuoteToContract);
  document.getElementById("btnConvertToContractSide").addEventListener("click", convertActiveQuoteToContract);

  // Template Modal Events
  document.getElementById("btnOpenTemplateModal").addEventListener("click", openTemplateModal);
  document.getElementById("tplModalSelect").addEventListener("change", (e) => populateTemplateModalFields(e.target.value));
  const saveTplFromModal = async (asNew = false) => {
    let matPrices = {};
    try {
      matPrices = JSON.parse(document.getElementById("tplMatPricesJson").value || "{}");
    } catch {
      toast("材质单价 JSON 格式有误，请检查", true);
      return;
    }
    const curId = asNew ? "" : document.getElementById("tplModalSelect").value;
    const payload = {
      id: curId,
      name: document.getElementById("tplModalName").value.trim() || "自定义报价模板",
      company_name: document.getElementById("tplCompanyName").value.trim(),
      company_contact: document.getElementById("tplCompanyContact").value.trim(),
      company_phone: document.getElementById("tplCompanyPhone").value.trim(),
      company_address: document.getElementById("tplCompanyAddr").value.trim(),
      company_bank: document.getElementById("tplCompanyBank").value.trim(),
      weight_mode: document.getElementById("tplWeightMode").value,
      loss_factor: Number(document.getElementById("tplLossFactor").value) || 1.15,
      tax_rate: Number(document.getElementById("tplTaxRate").value) || 13,
      cut_price_per_m_mm: Number(document.getElementById("tplCutRate").value) || 0.18,
      pierce_price: Number(document.getElementById("tplPierceRate").value) || 0.5,
      profit_margin_pct: Number(document.getElementById("tplMarginPct").value) || 12,
      material_prices: matPrices,
      quote_terms: document.getElementById("tplQuoteTerms").value,
    };
    const res = await fetch("/api/quote-templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      await loadTemplatesAndEquipmentMeta();
      closeModals();
      toast("报价单模板已保存");
    }
  };
  document.getElementById("btnSaveTemplateModal").addEventListener("click", () => saveTplFromModal(false));
  document.getElementById("btnNewTplInModal").addEventListener("click", () => saveTplFromModal(true));

  // Equipment Modal Events
  document.getElementById("btnOpenEquipModal").addEventListener("click", () => openEquipmentModal("quote"));
  document.getElementById("btnOpenEquipModalFromQuote").addEventListener("click", () => openEquipmentModal("quote"));
  document.getElementById("btnOpenEquipModalFromContract").addEventListener("click", () => openEquipmentModal("contract"));
  document.getElementById("btnClearDocEquip").addEventListener("click", () => {
    state.equipModalDraft = [];
    renderEquipmentModalLists();
  });
  document.getElementById("btnAddNewCatalogEquip").addEventListener("click", async () => {
    const name = document.getElementById("newEqName").value.trim();
    const model = document.getElementById("newEqModel").value.trim();
    if (!name) {
      toast("请输入设备名称", true);
      return;
    }
    const res = await fetch("/api/equipment/catalog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category: "自定义配置设备", name, model, specs: model, unit: "台", unit_price: 0 }),
    });
    if (res.ok) {
      document.getElementById("newEqName").value = "";
      document.getElementById("newEqModel").value = "";
      await loadTemplatesAndEquipmentMeta();
      renderEquipmentModalLists();
      toast("已存入基础设备库");
    }
  });
  document.getElementById("btnSaveEquipAsPreset").addEventListener("click", async () => {
    const pname = prompt("请输入新设备配置预设名称：", "客户定制设备配置方案");
    if (!pname) return;
    const res = await fetch("/api/equipment/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: pname,
        include_in_total: document.getElementById("modalChkEquipInTotal").checked,
        items: state.equipModalDraft,
      }),
    });
    if (res.ok) {
      await loadTemplatesAndEquipmentMeta();
      toast(`已保存预设方案: ${pname}`);
    }
  });
  document.getElementById("btnApplyEquipModal").addEventListener("click", () => {
    const inc = document.getElementById("modalChkEquipInTotal").checked;
    const targetDoc = state.equipModalTarget === "contract" ? state.currentContract : state.currentQuote;
    if (targetDoc) {
      targetDoc.equipment = JSON.parse(JSON.stringify(state.equipModalDraft));
      targetDoc.include_equip_in_total = inc;
      if (state.equipModalTarget === "contract") renderContractSheet();
      else renderQuotationSheet();
    }
    closeModals();
    toast("已按要求更新单据设备清单");
  });

  // ==================== Step 5 Contract Events ====================
  document.getElementById("inpContractSearch").addEventListener("input", loadContractHistoryList);
  document.getElementById("btnBackToLinkedQuote").addEventListener("click", async () => {
    if (state.currentContract && state.currentContract.quote_id) {
      const r = await fetch(`/api/quotations/${state.currentContract.quote_id}`);
      if (r.ok) {
        state.currentQuote = (await r.json()).quotation;
        renderQuotationSheet();
      }
    }
    switchStep(4);
  });
  document.getElementById("btnSaveContract").addEventListener("click", saveCurrentContract);
  document.getElementById("btnSaveContractSide").addEventListener("click", saveCurrentContract);

  for (const id of ["inpCtFreight", "inpCtDiscount", "ctBuyerName", "ctSellerName"]) {
    document.getElementById(id).addEventListener("input", () => {
      syncContractInputsFromDOM();
      document.getElementById("ctSealBuyerName").textContent = state.currentContract.buyer_info.name;
      document.getElementById("ctSealSellerName").textContent = state.currentContract.seller_info.name;
      updateContractTotalsFoot(state.currentContract);
    });
  }
  document.getElementById("chkCtEquipInTotal").addEventListener("change", () => {
    syncContractInputsFromDOM();
    renderContractSheet();
  });

  const exportActiveContractXlsx = async () => {
    if (!state.currentContract) return;
    syncContractInputsFromDOM();
    const res = await fetch("/api/export/contract-xlsx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.currentContract),
    });
    if (res.ok) {
      const fn = `合同_${state.currentContract.contract_no || "草稿"}_${(state.currentContract.buyer_info && state.currentContract.buyer_info.name) || ""}.xlsx`;
      await saveDownloadedResponse(res, fn, "Excel 工作簿 (*.xlsx)", true);
    }
  };
  document.getElementById("btnExportContractXlsx").addEventListener("click", exportActiveContractXlsx);
  document.getElementById("btnExportContractXlsxSide").addEventListener("click", exportActiveContractXlsx);
  document.getElementById("btnPrintContract").addEventListener("click", () => window.print());

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || e.target.tagName === "TEXTAREA") return;
    if (e.key === "Escape") {
      if (state.boxExtractMode) setBoxExtractMode(false);
      closeModals();
    }
    if (state.step === 3) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        popUndoSnapshot();
      } else if ((e.key === "Delete" || e.key === "Backspace") && state.selectedPlacementUid) {
        e.preventDefault();
        deleteSelectedPl();
      } else if (e.key.toLowerCase() === "r" && state.selectedPlacementUid) {
        rotateSelectedPl(90);
      }
    } else if (state.step === 2 && (e.key === "Delete" || e.key === "Backspace") && state.selectedHoleId) {
      document.getElementById("btnDeleteSelectedHole").click();
    }
  });

  window.addEventListener("resize", () => {
    if (state.step === 2) resizeStage2Canvases();
    if (state.step === 3) resizeNestCanvas();
  });
}

// Init
document.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  await Promise.all([loadSamplesList(), loadTaskHistoryList(), loadTemplatesAndEquipmentMeta()]);
});
