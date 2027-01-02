/* MediaSlim local UI — no external libraries, no network calls except 127.0.0.1. */
(function () {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const PRESETS = {
    lossless: { image: 95, video: 18 },
    general: { image: 82, video: 24 },
    low_quality: { image: 75, video: 27 },
    custom: { image: null, video: null },
  };
  const CONCURRENCY_DEFAULTS = { image: 8, video: 1 };
  const ACTIVE = new Set(["RUNNING", "CLEANING"]);

  const S = {
    view: "new",
    mode: "image",
    preset: "lossless",
    busy: false,
    jobs: [],
    newDetail: null,
    detail: null,
    activeJobId: null,
    detailSig: "",
    pollBusy: false,
    sample: null,
    sampleParams: null,
    sampleLoading: false,
    prepareSeq: 0,
    prepareTaskId: null,
    prepareCancelBusy: false,
    sampleSeq: 0,
    sampleTimer: null,
    followLatest: true,
    runScrollTop: 0,
    renderedJobId: null,
    policyBusy: false,
    preflightStale: false,
    preflightError: "",
    lastJobsRefresh: 0,
    hardwareCapability: null,
    recoveryMessages: [],
  };

  let initialPreflightHTML = "";

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function fmtBytes(n) {
    if (n === null || n === undefined) return "未知";
    const x = Number(n || 0);
    if (x < 1024) return x + " B";
    if (x < 1024 * 1024) return (x / 1024).toFixed(1) + " KB";
    if (x < 1024 * 1024 * 1024) return (x / 1024 / 1024).toFixed(1) + " MB";
    return (x / 1024 / 1024 / 1024).toFixed(2) + " GB";
  }

  function fmtTime(s) {
    return String(s || "").replace("T", " ").replace("Z", "").slice(0, 16);
  }

  function isActive(status) { return ACTIVE.has(status); }

  function recoveryNoticeKey(messages) {
    const text = (messages || []).join("\n");
    let hash = 0;
    for (let i = 0; i < text.length; i++) hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
    return text.length + ":" + hash;
  }

  function renderRecoveryNotice() {
    const box = $("#recoveryNotice"), text = $("#recoveryNoticeText");
    if (!box || !text) return;
    const messages = S.recoveryMessages || [];
    if (!messages.length) { box.hidden = true; return; }
    let dismissed = "";
    try { dismissed = localStorage.getItem("mediaslim.recovery.dismissed") || ""; } catch (_) { /* ignore */ }
    if (dismissed === recoveryNoticeKey(messages)) { box.hidden = true; return; }
    text.textContent = "上次运行中断后的安全恢复：\n" + messages.join("\n");
    box.hidden = false;
  }

  function dismissRecoveryNotice() {
    const messages = S.recoveryMessages || [];
    try { localStorage.setItem("mediaslim.recovery.dismissed", recoveryNoticeKey(messages)); } catch (_) { /* ignore */ }
    const box = $("#recoveryNotice");
    if (box) box.hidden = true;
  }

  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("is-show");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => el.classList.remove("is-show"), 4200);
  }

  async function fetchJSON(url, opts) {
    const r = await fetch(url, opts || {});
    let data = null;
    try { data = await r.json(); } catch (_) { /* non-JSON */ }
    if (!r.ok) {
      throw new Error((data && data.error) ? data.error : ("请求失败 " + r.status));
    }
    return data;
  }

  function postJSON(url, body) {
    return fetchJSON(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  }

  function setToolChip(tools) {
    const chip = $("#toolChip");
    chip.classList.remove("is-loading", "ok", "bad");
    if (tools && tools.complete) {
      chip.classList.add("ok");
      chip.textContent = "工具就绪";
      chip.title = "ffmpeg / ffprobe / cwebp / ExifTool 均已找到，点击查看版本";
    } else {
      chip.classList.add("bad");
      chip.textContent = "缺少工具";
      chip.title = "缺少：" + ((tools && tools.missing) || []).join(", ");
    }
  }

  const Zoom = {
    scale: 1, x: 0, y: 0, fitScale: 1, naturalW: 0, naturalH: 0,
    dragging: false, startX: 0, startY: 0, originX: 0, originY: 0,
  };

  function clampZoom(value) { return Math.max(0.05, Math.min(20, value)); }

  function applyZoomTransform() {
    const canvas = $("#zoomCanvas");
    if (!canvas) return;
    canvas.style.transform = "translate(-50%, -50%) translate(" + Zoom.x + "px, " + Zoom.y + "px) scale(" + Zoom.scale + ")";
    const label = $("#zoomScale");
    if (label) label.textContent = Math.round(Zoom.scale * 100) + "%";
  }

  function setZoom(scale, x, y) {
    Zoom.scale = clampZoom(scale);
    if (x !== undefined) Zoom.x = x;
    if (y !== undefined) Zoom.y = y;
    applyZoomTransform();
  }

  function fitZoom() {
    const stage = $("#zoomStage");
    if (!stage || !Zoom.naturalW || !Zoom.naturalH) return;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const fit = Math.min(rect.width / Zoom.naturalW, rect.height / Zoom.naturalH, 1);
    Zoom.fitScale = fit || 1;
    setZoom(Zoom.fitScale, 0, 0);
  }

  function updateZoomCompare(value) {
    const top = $("#zoomTop");
    if (top) top.style.clipPath = "inset(0 0 0 " + Number(value) + "%)";
    const divider = $("#zoomDivider");
    if (divider) divider.style.left = Number(value) + "%";
  }

  function closeZoomViewer() {
    const viewer = $("#zoomViewer");
    if (!viewer || viewer.hidden) return;
    viewer.hidden = true;
    document.body.classList.remove("zoom-open");
    const base = $("#zoomBase"), top = $("#zoomTop");
    if (base) { base.onload = null; base.removeAttribute("src"); }
    if (top) top.removeAttribute("src");
  }

  function openZoomViewer(title, originalUrl, convertedUrl, compare) {
    const viewer = $("#zoomViewer");
    if (!viewer) return;
    $("#zoomTitle").textContent = title || "";
    const base = $("#zoomBase"), top = $("#zoomTop");
    Zoom.naturalW = 0; Zoom.naturalH = 0; Zoom.scale = 1; Zoom.x = 0; Zoom.y = 0;
    viewer.hidden = false;
    document.body.classList.add("zoom-open");
    base.style.visibility = "hidden";
    top.style.visibility = "hidden";
    const onLoaded = () => {
      if (viewer.hidden) return;
      Zoom.naturalW = base.naturalWidth;
      Zoom.naturalH = base.naturalHeight;
      base.style.visibility = "visible";
      top.style.visibility = "visible";
      fitZoom();
    };
    base.onload = onLoaded;
    base.src = originalUrl;
    top.src = convertedUrl;
    if (base.complete && base.naturalWidth) onLoaded();
    const cmp = $("#zoomCompare");
    cmp.value = String(compare == null ? 50 : compare);
    updateZoomCompare(cmp.value);
    applyZoomTransform();
  }

  function bindZoomEvents() {
    const viewer = $("#zoomViewer");
    if (!viewer) return;
    $("#zoomClose").addEventListener("click", closeZoomViewer);
    $$("#zoomViewer [data-zoom]").forEach((btn) => btn.addEventListener("click", () => {
      const action = btn.dataset.zoom;
      if (action === "in") setZoom(Zoom.scale * 1.25);
      else if (action === "out") setZoom(Zoom.scale / 1.25);
      else if (action === "actual") setZoom(1, 0, 0);
      else if (action === "fit") fitZoom();
    }));
    $("#zoomCompare").addEventListener("input", (e) => updateZoomCompare(e.target.value));
    const stage = $("#zoomStage");
    stage.addEventListener("wheel", (e) => {
      e.preventDefault();
      setZoom(Zoom.scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15));
    }, { passive: false });
    stage.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      Zoom.dragging = true;
      stage.classList.add("is-dragging");
      Zoom.startX = e.clientX; Zoom.startY = e.clientY;
      Zoom.originX = Zoom.x; Zoom.originY = Zoom.y;
      try { stage.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    });
    stage.addEventListener("pointermove", (e) => {
      if (!Zoom.dragging) return;
      Zoom.x = Zoom.originX + (e.clientX - Zoom.startX);
      Zoom.y = Zoom.originY + (e.clientY - Zoom.startY);
      applyZoomTransform();
    });
    const endDrag = (e) => {
      if (!Zoom.dragging) return;
      Zoom.dragging = false;
      stage.classList.remove("is-dragging");
      try { stage.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    };
    stage.addEventListener("pointerup", endDrag);
    stage.addEventListener("pointercancel", endDrag);
    stage.addEventListener("dblclick", () => {
      if (Math.abs(Zoom.scale - 1) < 0.01) fitZoom();
      else setZoom(1, 0, 0);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !viewer.hidden) closeZoomViewer();
    });
  }

  function bindGlobalEvents() {
    bindZoomEvents();
    $$(".nav-btn").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
    $("#showAllBtn").addEventListener("click", () => switchView("history"));
    $("#newTaskFromActive").addEventListener("click", () => switchView("new"));
    const recoveryClose = $("#recoveryNoticeClose");
    if (recoveryClose) recoveryClose.addEventListener("click", dismissRecoveryNotice);
    $("#refreshHistory").addEventListener("click", async () => { await refreshJobs(); if (S.view === "history") renderHistory(); });
    $("#prepareBtn").addEventListener("click", () => prepare());
    const prepareCancelBtn = $("#prepareCancelBtn");
    if (prepareCancelBtn) prepareCancelBtn.addEventListener("click", () => cancelPrepare());
    $("#sampleBtn").addEventListener("click", () => startSample());
    $("#pickFolder").addEventListener("click", () => pickFolder());
    $("#rootPath").addEventListener("input", () => invalidatePrepared());
    $("#preflightPanel").addEventListener("change", async (event) => {
      if (event.target && event.target.id === "allowMetadataLoss") {
        await setMetadataPolicy(event.target.checked);
      }
    });
    $("#baseline").addEventListener("input", onBaselineInput);
    ["concurrency", "adaptive", "minSaving", "x265Preset"].forEach((id) => {
      $("#" + id).addEventListener("change", () => invalidatePrepared());
    });
    const videoEncoderEl = $("#videoEncoder");
    if (videoEncoderEl) {
      videoEncoderEl.addEventListener("change", () => {
        updateHardwareUi();
        invalidatePrepared();
      });
    }
    $$("#modeGroup .seg").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
    $$("#presetGroup .preset-btn").forEach((b) => b.addEventListener("click", () => setPreset(b.dataset.preset)));
    $$("#cleanupGroup .cleanup-option input").forEach((i) => i.addEventListener("change", () => {
      updateRiskHint();
      invalidatePrepared();
    }));
    $("#dupPick").addEventListener("click", async () => {
      const btn = $("#dupPick");
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = "选择中…";
      try {
        const path = await pickFolderPath();
        if (path) $("#dupRoot").value = path;
      } catch (err) { toast(err.message); }
      finally {
        btn.disabled = false;
        btn.textContent = old;
      }
    });
    $("#dupExtract").addEventListener("click", () => extractDupFeatures());
    $("#dupAnalyze").addEventListener("click", () => analyzeDup());
    $("#dupCancel").addEventListener("click", async () => cancelDupTask());
    $("#runReadyJobs").addEventListener("click", () => runReadyJobs());

    // Delegated job row clicks + action buttons.
    document.addEventListener("click", async (event) => {
      const folderLink = event.target.closest("[data-open-folder]");
      if (folderLink) {
        event.preventDefault();
        event.stopPropagation();
        await openFolderInManager(folderLink.dataset.openFolder);
        return;
      }
      const actionEl = event.target.closest("[data-action]");
      if (actionEl) {
        event.preventDefault();
        const action = actionEl.dataset.action;
        const id = actionEl.dataset.jobId || (S.detail && S.detail.job.id) || S.activeJobId;
        if (action === "new-task") { switchView("new"); return; }
        if (action === "start-prepared") { startPrepared(); return; }
        if (!id) return;
        await jobAction(id, action);
        return;
      }
      const row = event.target.closest(".job-row[data-job-id]");
      if (row) {
        await selectJob(row.dataset.jobId);
      }
    });

    document.addEventListener("keydown", async (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const row = event.target.closest(".job-row[data-job-id]");
      if (row) { event.preventDefault(); await selectJob(row.dataset.jobId); }
    });

    $("#toolChip").addEventListener("click", async () => {
      try {
        const r = await fetchJSON("/api/tools");
        const v = r.versions || {};
        toast("工具版本：" + Object.keys(v).map((k) => k + " " + String(v[k]).split("\n")[0].slice(0, 22)).join(" · "));
      } catch (err) { toast(err.message); }
    });
  }

  function setMode(mode) {
    S.mode = mode === "video" ? "video" : "image";
    $$("#modeGroup .seg").forEach((b) => b.classList.toggle("is-active", b.dataset.mode === S.mode));
    $("#modeHint").textContent = S.mode === "image" ? "图片 → WebP" : "视频 → HEVC";
    $("#baselineLabel").textContent = S.mode === "image" ? "图片 quality" : "视频 CRF";
    const conc = $("#concurrency");
    if (conc) conc.value = CONCURRENCY_DEFAULTS[S.mode];
    const b = $("#baseline");
    b.min = "0";
    b.max = S.mode === "image" ? "100" : "51";
    if (S.preset !== "custom") {
      b.value = PRESETS[S.preset][S.mode];
    } else {
      const v = Number(b.value || 0);
      b.value = Math.max(0, Math.min(Number(b.max), v));
    }
    updateModeCopy();
    invalidatePrepared();
  }

  function backendLabel(cap) {
    return (cap && (cap.backend_label || cap.backend)) || "";
  }

  function applyHardwareCapability(cap) {
    S.hardwareCapability = cap || null;
    const sel = $("#videoEncoder");
    if (sel) {
      const hwOpt = sel.querySelector('option[value="hardware"]');
      const available = !!(cap && cap.available);
      if (hwOpt) {
        hwOpt.disabled = !available;
        hwOpt.textContent = available ? "硬件加速（自动检测）" : "硬件加速（不可用）";
      }
      if (!available && sel.value === "hardware") sel.value = "software";
    }
    updateHardwareUi();
  }

  function updateHardwareUi() {
    const sel = $("#videoEncoder");
    const conc = $("#concurrency");
    const hint = $("#hardwareHint");
    const row = $("#videoEncoderRow");
    const isVideo = S.mode === "video";
    if (row) row.style.display = isVideo ? "" : "none";
    if (hint) hint.style.display = isVideo ? "" : "none";
    const hardware = !!(isVideo && sel && sel.value === "hardware");
    if (conc) {
      if (hardware) {
        conc.value = "1";
        conc.disabled = true;
      } else {
        conc.disabled = false;
      }
    }
    if (!hint) return;
    const cap = S.hardwareCapability;
    if (hardware) {
      if (cap && cap.available) {
        const modeNote = cap.encode_ready
          ? "；硬件编码固定并发 1；硬件编码体积通常更大，可能更多触发 10% 低收益跳过。"
          : "；当前仅硬件解码，编码仍为软件 x265；硬件模式固定并发 1。";
        hint.textContent = "检测到 " + (cap.gpu_name || "受支持硬件") + " · " + backendLabel(cap) + modeNote;
      } else if (cap && cap.reason) {
        hint.textContent = "硬件加速不可用：" + cap.reason;
      } else {
        hint.textContent = "正在检测硬件加速能力…";
      }
    } else {
      hint.textContent = (cap && cap.available)
        ? ("可选用硬件加速：" + (cap.gpu_name || "") + " · " + backendLabel(cap))
        : ("硬件加速不可用：" + ((cap && cap.reason) || "未检测到受支持的硬件"));
    }
  }

  function updateModeCopy() {
    // Preset copy stays intentionally short; baseline numbers make the tradeoff concrete.
    const videoPresetRow = $("#videoPresetRow");
    if (videoPresetRow) videoPresetRow.style.display = S.mode === "video" ? "" : "none";
    updateHardwareUi();
    const labels = { lossless: "无损", general: "一般", low_quality: "低质转化", custom: "自定义" };
    $$("#presetGroup .preset-btn").forEach((b) => {
      const p = b.dataset.preset;
      const n = PRESETS[p][S.mode];
      if (n != null) b.title = labels[p] + "：" + (S.mode === "image" ? "quality " : "CRF ") + n;
    });
    updateRiskHint();
  }

  function currentCleanup() {
    return (document.querySelector("input[name=cleanup]:checked") || {}).value || "after";
  }

  function updateRiskHint() {
    const el = $("#cleanupRiskHint");
    if (!el) return;
    const cleanup = currentCleanup();
    const lossless = S.preset === "lossless";
    let text = "";
    if (cleanup === "trash") {
      text = lossless
        ? "原档移入同级“<目录名>-trash”，清空后不可恢复。"
        : "非无损：画质可能下降；原档移入同级“<目录名>-trash”，清空后不可恢复。";
    } else if (cleanup === "keep") {
      text = lossless ? "保留源文件。" : "非无损：画质可能下降；保留源文件。";
    } else {
      text = lossless ? "清理会永久删除原档。" : "非无损：画质可能下降；清理会永久删除原档。";
    }
    el.textContent = text;
    el.classList.toggle("is-risk", !lossless && cleanup !== "keep");
  }

  function setPreset(preset) {
    S.preset = PRESETS[preset] ? preset : "lossless";
    $$("#presetGroup .preset-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.preset === S.preset));
    if (S.preset !== "custom") {
      $("#baseline").value = PRESETS[S.preset][S.mode];
    }
    updateModeCopy();
    invalidatePrepared();
  }

  function onBaselineInput() {
    const v = Number($("#baseline").value);
    if (S.preset !== "custom") {
      const def = PRESETS[S.preset][S.mode];
      if (v !== def) {
        S.preset = "custom";
        $$("#presetGroup .preset-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.preset === "custom"));
        updateModeCopy();
      }
    }
    invalidatePrepared();
  }

  function collectConfig() {
    return {
      root_path: $("#rootPath").value.trim(),
      mode: S.mode,
      cleanup: currentCleanup(),
      preset: S.preset,
      baseline: Number($("#baseline").value),
      adaptive: $("#adaptive").checked,
      concurrency: Number($("#concurrency").value || CONCURRENCY_DEFAULTS[S.mode]),
      min_saving_percent: Number($("#minSaving").value || 0),
      allow_metadata_loss: true,
      x265_preset: ($("#x265Preset") && $("#x265Preset").value) || "auto",
      video_encoder: S.mode === "video"
        ? (($("#videoEncoder") && $("#videoEncoder").value) || "software") : "software",
    };
  }

  function invalidatePrepared() {
    S.prepareSeq += 1;
    if (S.sampleTimer) { clearTimeout(S.sampleTimer); S.sampleTimer = null; }
    const hadPreflight = !!S.newDetail || !!S.preflightError || S.preflightStale;
    if (S.newDetail) S.newDetail = null;
    if (hadPreflight) {
      S.preflightStale = true;
      S.preflightError = "";
      renderPreflight();
    }
    if (S.sample || S.sampleLoading) {
      S.sampleSeq += 1;
      S.sample = null;
      S.sampleParams = null;
      S.sampleLoading = false;
      renderSample();
    }
    updatePrepareButton();
  }

  function updatePrepareButton() {
    const btn = $("#prepareBtn");
    if (S.busy) return;
    btn.disabled = false;
    if (S.newDetail && S.newDetail.preflight && S.newDetail.preflight.passed) {
      btn.innerHTML = "重新扫描并预检 <span class=\"arrow\">→</span>";
    } else {
      btn.innerHTML = "扫描并预检 <span class=\"arrow\">→</span>";
    }
  }

  async function cancelPrepare() {
    const taskId = S.prepareTaskId;
    const btn = $("#prepareCancelBtn");
    if (!taskId || S.prepareCancelBusy) return;
    S.prepareCancelBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = "正在取消…"; }
    try {
      await postJSON("/api/prepare/cancel/" + encodeURIComponent(taskId), {});
    } catch (err) {
      S.prepareCancelBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = "取消预检"; }
      toast(err.message);
    }
  }

  async function prepare() {
    if (S.busy) return;
    const cfg = collectConfig();
    if (!cfg.root_path) { toast("请先选择或输入一个目录"); $("#rootPath").focus(); return; }
    S.busy = true;
    S.preflightStale = false;
    S.preflightError = "";
    S.prepareTaskId = null;
    S.prepareCancelBusy = false;
    const seq = S.prepareSeq;
    const btn = $("#prepareBtn");
    btn.disabled = true;
    btn.innerHTML = "<span class=\"spin\"></span>正在扫描与预检…";
    const box = $("#prepareProgress"), fill = $("#prepareProgressFill");
    const percentEl = $("#prepareProgressPercent"), textEl = $("#prepareProgressText");
    const cancelBtn = $("#prepareCancelBtn");
    if (cancelBtn) { cancelBtn.hidden = false; cancelBtn.disabled = false; cancelBtn.textContent = "取消预检"; }
    const phaseLabels = {
      scan: "扫描目录", analyze: "预检分析", finalize: "生成预检结果", done: "预检完成",
      cancelled: "已取消",
    };
    const setProgress = (pct, text, indeterminate) => {
      const value = Math.max(0, Math.min(100, Number(pct || 0)));
      if (box) box.hidden = false;
      if (fill) {
        fill.classList.toggle("is-indeterminate", !!indeterminate);
        fill.style.width = indeterminate ? "35%" : value + "%";
      }
      if (percentEl) percentEl.textContent = indeterminate ? "扫描中" : Math.round(value) + "%";
      if (textEl) textEl.textContent = text || "";
    };
    setProgress(0, "准备扫描目录…", true);
    try {
      const started = await postJSON("/api/prepare", Object.assign({}, cfg, { async: true }));
      const taskId = started.taskId;
      S.prepareTaskId = taskId;
      let state = started;
      while (true) {
        state = await fetchJSON("/api/prepare/status/" + encodeURIComponent(taskId));
        if (seq !== S.prepareSeq) return;  // form changed while scanning; discard stale result
        const phase = state.phase || "scan";
        const pct = Number(state.percent || 0);
        const total = Number(state.total || 0), completed = Number(state.completed || 0);
        const indeterminate = phase === "scan" && total <= 0;
        const current = state.currentPath ? String(state.currentPath).split(/[\\/]/).pop() : "";
        const label = state.message || (phaseLabels[phase] || phase);
        const count = total > 0 ? (" " + completed + "/" + total) : "";
        setProgress(pct, label + count + (current ? " · " + current : ""), indeterminate);
        if (state.cancelRequested && cancelBtn) {
          cancelBtn.disabled = true;
          cancelBtn.textContent = "正在取消…";
        }
        if (state.status === "completed" || state.status === "failed" || state.status === "cancelled") break;
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
      if (seq !== S.prepareSeq) return;
      if (state.status === "cancelled") throw new Error("预检已取消");
      if (state.status === "failed") throw new Error(state.error || "预检失败");
      const d = state.result;
      S.newDetail = d;
      renderPreflight();
      await refreshJobs();
      if (window.innerWidth < 930) $("#preflightPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      if (seq === S.prepareSeq) {
        S.newDetail = null;
        S.preflightError = err.message || "预检失败";
        renderPreflight();
        toast(err.message);
      }
    } finally {
      S.busy = false;
      S.prepareTaskId = null;
      S.prepareCancelBusy = false;
      updatePrepareButton();
      if (box) box.hidden = true;
      if (cancelBtn) { cancelBtn.hidden = true; cancelBtn.disabled = false; cancelBtn.textContent = "取消预检"; }
      if (fill) fill.classList.remove("is-indeterminate");
    }
  }

  async function openFolderInManager(path) {
    try {
      await postJSON("/api/open-folder", { path });
    } catch (err) { toast(err.message); }
  }

  async function pickFolderPath() {
    if (window.pywebview && window.pywebview.api
        && typeof window.pywebview.api.pick_folder === "function") {
      const path = await window.pywebview.api.pick_folder();
      return path || "";
    }
    const r = await fetchJSON("/api/pick-folder");
    return (r && r.path) || "";
  }

  function pickFolder() {
    const btn = $("#pickFolder");
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = "选择中…";
    pickFolderPath().then((path) => {
      if (path) {
        $("#rootPath").value = path;
        invalidatePrepared();
      }
    }).catch((err) => toast(err.message)).finally(() => {
      btn.disabled = false;
      btn.textContent = old;
    });
  }

  function preflightHTML() {
    const d = S.newDetail;
    if (!d || !d.preflight) {
      if (S.preflightError) {
        return '<h2>预检</h2><p class="soft-copy">预检失败：' + esc(S.preflightError) + '</p>';
      }
      if (S.preflightStale) {
        return '<h2>预检</h2><p class="soft-copy">参数已更改，请重新扫描并预检。</p>';
      }
      return initialPreflightHTML;
    }
    const pf = d.preflight, j = d.job;
    const passed = !!pf.passed;
    const reasons = pf.reasons || [];
    const warnings = pf.warnings || [];
    const skipped = Number(pf.skipped_count || 0);
    const candidates = Number(pf.candidate_count || 0);
    const sourceBytes = Number(pf.source_bytes || 0);
    const outLow = Number(pf.estimated_output_bytes_low ?? pf.estimated_output_bytes ?? 0);
    const outHigh = Number(pf.estimated_output_bytes_high ?? pf.estimated_output_bytes ?? 0);
    const saveLow = sourceBytes - outHigh;
    const saveHigh = sourceBytes - outLow;
    let savingLabel;
    if (sourceBytes <= 0) savingLabel = "—";
    else if (saveHigh <= 0) savingLabel = "可能无节省";
    else if (saveLow <= 0) savingLabel = "约 0–" + fmtBytes(saveHigh);
    else savingLabel = fmtBytes(saveLow) + "–" + fmtBytes(saveHigh);
    let html = "<div class=\"card-head\" style=\"margin-bottom:10px\"><h2>预检结果</h2>";
    html += "<span class=\"pill " + (passed ? "good" : "bad") + "\">" + (passed ? "通过" : "阻断") + "</span></div>";
    html += "<p class=\"run-root\">" + esc(j.root_path) + "</p>";
    html += "<div class=\"stat-strip\">";
    html += "<div class=\"mini-stat\"><b>" + candidates + "</b><span>可转换</span></div>";
    html += "<div class=\"mini-stat\"><b>" + skipped + "</b><span>已跳过</span></div>";
    html += "<div class=\"mini-stat\"><b>" + fmtBytes(pf.source_bytes || 0) + "</b><span>原档大小</span></div>";
    html += "<div class=\"mini-stat\"><b>" + esc(savingLabel) + "</b><span>预计可省（估算）</span></div>";
    html += "</div>";
    const encoderLabel = pf.video_encoder === "hardware" ? "硬件加速" : "软件 x265";
    html += "<p class=\"hint\">清理：" + esc(pf.cleanup_name || j.cleanup_label || "") +
      " · 最小节省 " + esc(pf.min_saving_percent != null ? pf.min_saving_percent : 10) + "%" +
      (j.mode === "video" ? " · 编码 " + esc(encoderLabel) : "") +
      (j.mode === "video" && pf.video_encoder !== "hardware" && pf.x265_preset
        ? " · x265 " + esc(pf.x265_preset) : "") + "</p>";
    if (j.mode === "video" && pf.video_encoder === "hardware" && pf.hardware) {
      const cap = pf.hardware;
      html += "<p class=\"hint\">硬件：" + esc((cap.gpu_name || "未知") +
        (cap.backend_label ? " · " + cap.backend_label : "") +
        (cap.available ? (cap.encode_ready ? "（硬件编码）" : "（硬件解码）") : "（不可用）")) + "</p>";
    }
    if (pf.trash_root) html += "<p class=\"hint\">回收站：" + esc(pf.trash_root) + "</p>";
    if (reasons.length) {
      html += "<ul class=\"reason-list\">" + reasons.map((r) => "<li>✗ " + esc(r) + "</li>").join("") + "</ul>";
    }
    if (warnings.length) {
      html += "<ul class=\"reason-list warn\" style=\"margin-top:10px\">" + warnings.slice(0, 8).map((w) => "<li>· " + esc(w) + "</li>").join("") + "</ul>";
    }
    if (pf.preset_risk_warning) {
      html += "<div class=\"panel-box\" style=\"background:var(--danger-soft);border-color:#f1c7be\"><h3>风险提醒</h3><p>" + esc(pf.preset_risk_warning) + "</p></div>";
    }
    const vqSelections = pf.video_quality_selections || [];
    const vqTotal = Number(pf.video_quality_selection_count ?? vqSelections.length);
    if (vqSelections.length) {
      const vqShown = vqSelections.slice(0, 20);
      html += '<div class="panel-box video-quality-box"><h3>视频源质量自适应</h3>';
      html += vqShown.map((s) => {
        let line = esc(s.relative_path || "");
        if (s.fallback) {
          line += "：回退基线（" + esc(s.fallback_reason || "preview_failed") + "）";
        } else if (s.mode) {
          line += "：选中 " + esc((s.backend || "") + " " + s.mode + "=" + s.value) +
            (s.canonical_crf != null ? "（canonical CRF " + esc(s.canonical_crf) + "）" : "");
        }
        if (s.metric && s.mean != null) {
          line += " · " + esc(String(s.metric).toUpperCase()) + " 均值 " + Number(s.mean).toFixed(3) +
            " / 1s 窗 " + Number(s.min_window).toFixed(3);
          if (s.mean_threshold != null) {
            line += "（阈值 " + esc(s.mean_threshold) + " / " + esc(s.min_window_threshold) + "）";
          }
        }
        if (s.skipped) {
          line += " · 预估低收益跳过" + (s.skip_reason ? "（" + esc(s.skip_reason) + "）" : "");
        } else if (s.predicted_saving_ratio != null) {
          line += " · 预估节省 " + (Number(s.predicted_saving_ratio) * 100).toFixed(1) + "%（估算）";
        }
        return '<div class="hint">' + line + '</div>';
      }).join("");
      if (pf.video_quality_selections_truncated || vqTotal > vqShown.length) {
        html += '<p class="hint">仅显示前 ' + vqShown.length + ' 个，共 ' + vqTotal +
          ' 个；完整逐文件明细见逐文件有效参数与任务报告。</p>';
      }
      html += '</div>';
    }
    const skipGroups = pf.skipped_groups || [];
    if (skipGroups.length) {
      html += "<div class=\"panel-box skipped-groups\"><h3>已跳过文件（按原因分类）</h3>";
      skipGroups.forEach((g) => {
        const items = g.items || [];
        html += "<details class=\"skipped-group\"><summary>" + esc(g.label || g.reason_code) +
          "<span class=\"pill soft\">" + Number(g.count || 0) + "</span></summary>";
        if (items.length) {
          html += "<ul class=\"skip-list\">" + items.map((it) =>
            "<li><span class=\"skip-path\">" + esc(it.relative_path || "") + "</span>" +
            (it.error_message ? "<small>" + esc(it.error_message) + "</small>" : "") + "</li>"
          ).join("") + "</ul>";
        } else {
          html += "<p class=\"hint\">扫描阶段按文件名/类型规则跳过（未逐个读取内容）。</p>";
        }
        if (g.truncated) {
          html += "<p class=\"hint\">仅显示前 " + items.length + " 个，共 " +
            Number(g.count || 0) + " 个；完整明细见任务报告。</p>";
        }
        html += "</details>";
      });
      html += "</div>";
    }
    const metaCount = Number(pf.metadata_unsupported_count || 0);
    if (metaCount > 0) {
      const metaItems = pf.metadata_unsupported_items || [];
      const fieldCounts = pf.metadata_unsupported_field_counts || {};
      const fieldPairs = Object.entries(fieldCounts).sort((a, b) => b[1] - a[1]);
      html += "<div class=\"panel-box metadata-warn\"><h3>WebP 不兼容元数据</h3>";
      html += "<p>" + metaCount + " 个文件包含无法保留的字段" +
        (fieldPairs.length ? "：" + fieldPairs.slice(0, 6).map(([f, n]) => esc(f) + " ×" + n).join("、") +
          (fieldPairs.length > 6 ? " …" : "") : "") + "</p>";
      html += "<label class=\"check-row\"><input type=\"checkbox\" id=\"allowMetadataLoss\"" +
        (pf.allow_metadata_loss ? " checked" : "") + (S.policyBusy ? " disabled" : "") +
        "><span>允许丢弃这些字段并继续压缩（默认）</span></label>";
      html += "<p class=\"hint\">不勾选时仅跳过这些文件。</p>";
      if (metaItems.length) {
        html += "<details class=\"metadata-details\"><summary>查看示例文件（前 " + metaItems.length +
          " 个" + (metaCount > metaItems.length ? "，共 " + metaCount + " 个" : "") + "）</summary>";
        html += "<ul class=\"reason-list metadata-list\">";
        html += metaItems.map((m) => {
          const fields = m.fields || [];
          const shown = fields.slice(0, 8).map((f) => esc(f)).join("、");
          const tail = fields.length > 8 ? " …（共 " + fields.length + " 项）" : "";
          return "<li><div class=\"metadata-file\">" + esc(m.relative_path) + "</div>" +
            "<div class=\"metadata-fields\">" + shown + tail + "</div></li>";
        }).join("");
        html += "</ul></details>";
      }
      html += "</div>";
    }
    if (passed) {
      const startHint = pf.cleanup === "keep" ? "不删除源文件。"
        : (pf.cleanup === "trash" ? "原档移入回收站。" : "清理后不可恢复。");
      html += "<div class=\"preflight-actions\"><button class=\"btn primary\" type=\"button\" data-action=\"start-prepared\" data-job-id=\"" + esc(j.id) + "\"" +
        (S.policyBusy ? " disabled" : "") + ">" + esc(pf.start_button_text || "开始转换") + " →</button></div>";
      html += "<p class=\"hint center\" style=\"margin-top:10px\">" + esc(startHint) + "</p>";
    }
    html += "<p class=\"hint\" style=\"margin-top:10px\">可用 " + esc(fmtBytes(pf.available_free_bytes)) + " · 预计峰值（保守上界） " + esc(fmtBytes(pf.estimated_peak_bytes)) + "</p>";
    html += "<p class=\"hint\">预计可省与空间峰值为经验估算，实际以转换结果为准。</p>";
    return html;
  }

  function renderPreflight() {
    const panel = $("#preflightPanel");
    panel.innerHTML = preflightHTML();
    updatePrepareButton();
  }

  async function setMetadataPolicy(allow) {
    if (!S.newDetail || S.policyBusy) return;
    const jobId = S.newDetail.job.id;
    S.policyBusy = true;
    renderPreflight();
    try {
      const d = await postJSON("/api/jobs/" + encodeURIComponent(jobId) + "/metadata-policy",
                               { allow: !!allow });
      S.newDetail = d;
    } catch (err) { toast(err.message); }
    finally {
      S.policyBusy = false;
      renderPreflight();
    }
  }

  function readSampleParamsFromForm() {
    return {
      preset: S.preset,
      baseline: Number($("#baseline").value || 0),
      adaptive: $("#adaptive").checked,
      video_encoder: S.mode === "video"
        ? (($("#videoEncoder") && $("#videoEncoder").value) || "software") : "software",
      x265_preset: ($("#x265Preset") && $("#x265Preset").value) || "auto",
    };
  }

  function startSample() {
    const root = $("#rootPath").value.trim();
    if (!root) { toast("请先选择或输入一个目录"); $("#rootPath").focus(); return; }
    S.sampleParams = readSampleParamsFromForm();
    S.sample = null;
    generateSample();
    setTimeout(() => {
      const panel = $("#samplePanel");
      if (panel && !panel.hidden) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }, 60);
  }

  function updateSampleButton() {
    const btn = $("#sampleBtn");
    if (!btn) return;
    btn.disabled = !!S.sampleLoading;
    btn.textContent = S.sampleLoading ? "正在试样…" : "试样对比";
  }

  function scheduleSampleRegenerate() {
    const p = S.sampleParams || readSampleParamsFromForm();
    S.sampleParams = p;
    S.sampleSeq += 1;  // discard any in-flight response for old parameters
    if (S.sampleTimer) clearTimeout(S.sampleTimer);
    S.sampleTimer = setTimeout(() => {
      S.sampleTimer = null;
      generateSample();
    }, 400);
  }

  async function generateSample() {
    if (S.sampleTimer) { clearTimeout(S.sampleTimer); S.sampleTimer = null; }
    const root = $("#rootPath").value.trim();
    if (!root) { toast("请先选择或输入一个目录"); $("#rootPath").focus(); return; }
    const p = S.sampleParams || readSampleParamsFromForm();
    S.sampleParams = p;
    const seq = ++S.sampleSeq;
    S.sampleLoading = true;
    renderSample();
    try {
      const r = await postJSON("/api/samples", {
        root_path: root,
        mode: S.mode,
        preset: p.preset,
        baseline: Number(p.baseline),
        adaptive: !!p.adaptive,
        video_encoder: p.video_encoder || "software",
        x265_preset: p.x265_preset || "auto",
      });
      if (seq !== S.sampleSeq) return;
      S.sample = r;
    } catch (err) {
      if (seq === S.sampleSeq) toast(err.message);
    } finally {
      if (seq === S.sampleSeq) {
        S.sampleLoading = false;
        renderSample();
      }
    }
  }

  function sampleMode() {
    return S.sample ? S.sample.mode : S.mode;
  }

  function bindSampleVideoSync() {
    const a = $("#sampleVideoOriginal");
    const b = $("#sampleVideoConverted");
    if (!a || !b) return;
    let syncing = false;
    const runSync = (fn) => {
      if (syncing) return;
      syncing = true;
      try { fn(); } finally { syncing = false; }
    };
    a.addEventListener("play", () => runSync(() => { b.play().catch(() => {}); }));
    b.addEventListener("play", () => runSync(() => { a.play().catch(() => {}); }));
    a.addEventListener("pause", () => runSync(() => b.pause()));
    b.addEventListener("pause", () => runSync(() => a.pause()));
    a.addEventListener("seeking", () => runSync(() => {
      if (Math.abs(b.currentTime - a.currentTime) > 0.15) b.currentTime = a.currentTime;
    }));
    b.addEventListener("seeking", () => runSync(() => {
      if (Math.abs(a.currentTime - b.currentTime) > 0.15) a.currentTime = b.currentTime;
    }));
    a.addEventListener("timeupdate", () => {
      if (!syncing && !b.paused && Math.abs(a.currentTime - b.currentTime) > 0.35) b.currentTime = a.currentTime;
    });
    b.addEventListener("timeupdate", () => {
      if (!syncing && !a.paused && Math.abs(a.currentTime - b.currentTime) > 0.35) a.currentTime = b.currentTime;
    });
  }

  function bindSampleEvents(mode) {
    const panel = $("#samplePanel");
    $$("[data-sample-preset]", panel).forEach((b) => b.addEventListener("click", () => {
      const p = S.sampleParams || readSampleParamsFromForm();
      p.preset = b.dataset.samplePreset;
      const def = PRESETS[p.preset] ? PRESETS[p.preset][mode] : null;
      if (def != null) p.baseline = def;
      S.sampleParams = p;
      generateSample();
    }));
    const baseline = $("#sampleBaseline");
    if (baseline) baseline.addEventListener("input", () => {
      const p = S.sampleParams || readSampleParamsFromForm();
      const v = Number(baseline.value || 0);
      p.baseline = Math.max(0, Math.min(mode === "image" ? 100 : 51, v));
      const def = PRESETS[p.preset] ? PRESETS[p.preset][mode] : null;
      if (def != null && p.baseline !== def) p.preset = "custom";
      S.sampleParams = p;
      $$("[data-sample-preset]", panel).forEach((b) =>
        b.classList.toggle("is-active", b.dataset.samplePreset === p.preset));
      scheduleSampleRegenerate();
    });
    const adaptive = $("#sampleAdaptive");
    if (adaptive) adaptive.addEventListener("change", () => {
      const p = S.sampleParams || readSampleParamsFromForm();
      p.adaptive = adaptive.checked;
      S.sampleParams = p;
      generateSample();
    });
    const retry = $("#sampleRetryBtn");
    if (retry) retry.addEventListener("click", () => generateSample());
    const apply = $("#sampleApplyBtn");
    if (apply) apply.addEventListener("click", () => applySampleParams());
    const close = $("#sampleCloseBtn");
    if (close) close.addEventListener("click", () => {
      if (S.sampleTimer) { clearTimeout(S.sampleTimer); S.sampleTimer = null; }
      S.sampleSeq += 1;
      S.sample = null;
      S.sampleParams = null;
      S.sampleLoading = false;
      renderSample();
    });
    $$(".compare-range", panel).forEach((input) => {
      input.addEventListener("input", () => {
        const wrap = input.closest(".compare-wrap");
        const top = wrap ? wrap.querySelector(".compare-top") : null;
        if (top) top.style.clipPath = "inset(0 0 0 " + input.value + "%)";
        const divider = wrap ? wrap.querySelector(".compare-divider") : null;
        if (divider) divider.style.left = input.value + "%";
      });
    });
    $$(".compare-wrap", panel).forEach((wrap) => {
      wrap.addEventListener("click", (ev) => {
        if (ev.target && ev.target.closest("input")) return;
        const imgs = wrap.querySelectorAll("img");
        if (imgs.length >= 2) {
          openZoomViewer(wrap.dataset.title || "", imgs[0].src, imgs[1].src,
                         Number(wrap.querySelector(".compare-range")?.value ?? 50));
        }
      });
    });
    $$(".sample-frame-pair", panel).forEach((pair) => {
      pair.addEventListener("click", () => {
        const imgs = pair.querySelectorAll("img");
        if (imgs.length >= 2) openZoomViewer(pair.dataset.title || "", imgs[0].src, imgs[1].src, 50);
      });
    });
    bindSampleVideoSync();
  }

  function applySampleParams() {
    const p = S.sampleParams || readSampleParamsFromForm();
    const mode = sampleMode();
    S.preset = PRESETS[p.preset] ? p.preset : "custom";
    $$("#presetGroup .preset-btn").forEach((b) =>
      b.classList.toggle("is-active", b.dataset.preset === S.preset));
    const baseline = $("#baseline");
    baseline.value = Number(p.baseline || 0);
    baseline.min = "0";
    baseline.max = mode === "image" ? "100" : "51";
    $("#adaptive").checked = !!p.adaptive;
    updateModeCopy();
    S.sample = null;
    S.sampleParams = null;
    invalidatePrepared();
    renderSample();
    toast("已应用到任务参数");
  }

  function renderSample() {
    updateSampleButton();
    const panel = $("#samplePanel");
    if (!panel) return;
    if (!S.sample && !S.sampleLoading) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    panel.hidden = false;
    const p = S.sampleParams || readSampleParamsFromForm();
    const mode = sampleMode();
    const max = mode === "image" ? 100 : 51;
    const unit = mode === "image" ? "quality" : "CRF";
    const sample = S.sample;
    let html = '<div class="card-head"><h2>试样对比</h2>' +
      '<div class="sample-head-actions"><button class="btn quiet sm" id="sampleCloseBtn" type="button">收起</button></div></div>';
    html += '<div class="sample-controls">';
    html += '<div class="preset-row" id="samplePresetGroup" role="group" aria-label="试样质量预设">';
    ["lossless", "general", "low_quality", "custom"].forEach((name) => {
      const labels = { lossless: "无损", general: "一般", low_quality: "低质转化", custom: "自定义" };
      html += '<button type="button" class="preset-btn' + (p.preset === name ? " is-active" : "") +
        '" data-sample-preset="' + name + '">' + labels[name] + '</button>';
    });
    html += '</div>';
    html += '<label class="mini-field">' + (mode === "image" ? "图片 quality" : "视频 CRF") +
      '<input id="sampleBaseline" class="text-input number-input" type="number" min="0" max="' + max +
      '" value="' + Number(p.baseline || 0) + '"></label>';
    html += '<label class="check-row"><input id="sampleAdaptive" type="checkbox"' +
      (p.adaptive ? " checked" : "") + '><span>源质量自适应</span></label>';
    html += '<div class="sample-actions">' +
      '<button class="btn primary" id="sampleRetryBtn" type="button"' + (S.sampleLoading ? " disabled" : "") + '>' +
      (S.sampleLoading ? "正在试样…" : "重新试样") + '</button>' +
      '<button class="btn quiet" id="sampleApplyBtn" type="button">应用参数到任务</button></div>';
    html += '</div>';
    if (sample && sample.video_encoder === "hardware" && sample.hardware_backend) {
      html += '<p class="hint">试样硬件编码：' + esc(sample.hardware_gpu || "") + ' · ' +
        esc(sample.hardware_backend) + '</p>';
    }
    if (sample && sample.warnings && sample.warnings.length) {
      html += '<ul class="reason-list warn sample-warnings">' +
        sample.warnings.slice(0, 8).map((w) => "<li>· " + esc(w) + "</li>").join("") + '</ul>';
    }
    if (S.sampleLoading && !sample) {
      html += '<div class="empty-state"><b>正在生成试样…</b></div>';
    }
    if (sample) {
      const baseUrl = "/api/samples/" + encodeURIComponent(sample.id) + "/file/";
      html += '<div class="sample-list">';
      (sample.items || []).forEach((item) => {
        const saving = item.source_size ? Math.max(0, 100 - (item.output_size / item.source_size * 100)) : 0;
        const requested = Number(sample.baseline != null ? sample.baseline : p.baseline);
        let qualityText = unit + " " + esc(item.effective);
        if (Number(item.effective) !== requested) {
          qualityText = unit + " " + esc(requested) + " → " + esc(item.effective) + "（自适应）";
        }
        html += '<div class="sample-item">';
        html += '<div class="sample-item-head"><b>' + esc(item.relative_path) + '</b>' +
          '<span>' + esc(fmtBytes(item.source_size)) + " → " + esc(fmtBytes(item.output_size)) +
          "（节省 " + saving.toFixed(1) + "%） · " + qualityText + '</span></div>';
        if (item.kind === "video" && item.selection_reason) {
          html += '<div class="hint sample-note">' + esc(item.selection_reason) + '</div>';
        }
        if (item.kind === "image") {
          html += '<div class="compare-wrap" data-title="' + esc(item.relative_path) + '" title="点击全屏放大">';
          html += '<img class="compare-base" src="' + esc(baseUrl + encodeURIComponent(item.original_preview)) + '" alt="原图">';
          html += '<img class="compare-top" src="' + esc(baseUrl + encodeURIComponent(item.converted_preview)) + '" alt="压缩后" style="clip-path: inset(0 0 0 50%)">';
          html += '<span class="compare-tag left">原图</span><span class="compare-tag right">压缩后</span>';
          html += '<div class="compare-divider" style="left:50%"></div>';
          html += '<input type="range" class="compare-range" min="0" max="100" value="50" aria-label="左右对比滑块">';
          html += '</div>';
        } else {
          const start = Number(item.segment_start || 0);
          const end = Number(item.segment_end || 0);
          html += '<div class="hint sample-note">片段 ' + start.toFixed(1) + "s – " + end.toFixed(1) +
            "s（分段时长 " + Number(item.duration_seconds || 0).toFixed(1) + "s）</div>";
          html += '<div class="sample-video-grid">';
          html += '<div><div class="hint">原片</div><video id="sampleVideoOriginal" controls preload="metadata" src="' +
            esc(baseUrl + encodeURIComponent(item.original_preview)) + '"></video></div>';
          html += '<div><div class="hint">压缩后</div><video id="sampleVideoConverted" controls preload="metadata" src="' +
            esc(baseUrl + encodeURIComponent(item.converted_preview)) + '"></video></div>';
          html += '</div>';
          if (item.frames && item.frames.length) {
            html += '<div class="sample-frames">';
            item.frames.forEach((fr, frameIdx) => {
              html += '<div class="sample-frame-pair" data-title="' + esc(item.relative_path + " 帧 " + (frameIdx + 1)) + '" title="点击全屏放大">' +
                '<img src="' + esc(baseUrl + encodeURIComponent(fr.original)) + '" alt="原片帧">' +
                '<img src="' + esc(baseUrl + encodeURIComponent(fr.converted)) + '" alt="压缩后帧">' +
                '</div>';
            });
            html += '</div>';
          }
        }
        html += '</div>';
      });
      html += '</div>';
      if (!(sample.items || []).length) {
        html += '<div class="empty-state"><b>没有可试样的素材</b>' +
          esc((sample.warnings || []).join("；")) + '</div>';
      }
    }
    panel.innerHTML = html;
    bindSampleEvents(mode);
  }

  function jobRow(j) {
    const when = fmtTime(j.created_at);
    let meta = [j.mode_label, j.cleanup_label, when].filter(Boolean).join(" · ");
    if (j.counts && j.total) meta += " · " + j.total + " 个文件";
    return '<div class="job-row" data-job-id="' + esc(j.id) + '" role="button" tabindex="0">' +
      '<div><div class="job-path">' + esc(j.root_path) + '</div><div class="job-meta">' + esc(meta) + '</div></div>' +
      '<span class="status-badge ' + esc(j.tone || "muted") + '">' + esc(j.status_label || j.status) + '</span>' +
      '<span class="job-arrow">→</span></div>';
  }

  function renderRecent() {
    const el = $("#recentList");
    if (!S.jobs.length) {
      el.innerHTML = '<div class="empty-state">还没有任务</div>';
      return;
    }
    el.innerHTML = S.jobs.slice(0, 4).map(jobRow).join("");
  }

  function renderHistory() {
    const el = $("#historyBody");
    if (!S.jobs.length) {
      el.innerHTML = '<div class="empty-state">没有历史任务</div>';
      return;
    }
    el.innerHTML = '<div class="job-list">' + S.jobs.map(jobRow).join("") + '</div>';
    const ready = S.jobs.filter((j) => j.status === "READY" || j.status === "PAUSED").length;
    $("#readyHint").textContent = ready ? ready + " 个任务可并行运行" : "没有待开始或已暂停的任务";
  }

  async function runReadyJobs() {
    const candidates = S.jobs.filter((j) => j.status === "READY" || j.status === "PAUSED");
    const ids = candidates.map((j) => j.id);
    if (!ids.length) { toast("没有待开始或已暂停的任务"); return; }
    if (candidates.some((j) => j.cleanup !== "keep")) {
      const lines = candidates.slice(0, 8).map((j) =>
        "· " + j.root_path + " — " + (j.cleanup_label || j.cleanup));
      if (candidates.length > lines.length) lines.push("… 共 " + candidates.length + " 个任务");
      if (!window.confirm("以下任务包含删除/移入回收站策略，确定并行运行？\n" + lines.join("\n"))) return;
    }
    const btn = $("#runReadyJobs");
    if (btn.disabled) return;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = "正在启动…";
    try {
      const parallel = Math.max(1, Math.min(16, Number($("#parallelJobs").value || 2)));
      const r = await postJSON("/api/jobs/run-many", { job_ids: ids, parallel });
      toast("已开始 " + r.jobIds.length + " 个任务，最多同时 " + r.parallel + " 个");
      await refreshJobs();
      if (r.jobIds.length) await selectJob(r.jobIds[0]);
    } catch (err) { toast(err.message); }
    finally { btn.disabled = false; btn.textContent = old; }
  }

  function startButtonLabel(cleanup, verb) {
    if (cleanup === "keep") return verb + "转换（保留源文件）";
    if (cleanup === "trash") return verb + "转换并移入回收站";
    return verb + "转换并清理";
  }

  function orderedRunItems(items) {
    const stateRank = {
      ENCODING: 0, VERIFYING: 0, COMMITTING: 0, CLEANING: 0, CLEANUP_PENDING: 0,
    };
    return (items || []).slice().sort((a, b) => {
      const ra = stateRank[a.state] != null ? stateRank[a.state] : 1;
      const rb = stateRank[b.state] != null ? stateRank[b.state] : 1;
      if (ra !== rb) return ra - rb;
      const ua = String(a.updated_at || "");
      const ub = String(b.updated_at || "");
      if (ua !== ub) return ub.localeCompare(ua);
      return Number(b.id || 0) - Number(a.id || 0);
    });
  }

  function failureReportHTML(job, items, failedItems) {
    const failed = (failedItems && failedItems.length)
      ? failedItems
      : items.filter((it) => it.state === "FAILED" || it.state === "CLEANUP_FAILED");
    if (!failed.length) return "";
    const totalFailed = Number((job.__counts || {}).failed || 0) + Number((job.__counts || {}).cleanup_failed || 0);
    const total = totalFailed || failed.length;
    let html = '<div class="panel-box failure-report"><h3>失败报告（' + total + '）</h3>';
    html += '<ul class="failure-list">' + failed.map((it) => {
      const reason = [it.error_code, it.error_message].filter(Boolean).join(" · ");
      return '<li><div class="failure-path">' + esc(it.relative_path || it.file_name || "") + '</div>' +
        '<div class="failure-reason">' + esc(reason || "未知错误") + '</div></li>';
    }).join("") + '</ul>';
    if (total > failed.length) html += '<p class="hint">仅显示前 ' + failed.length + ' 个失败项，共 ' + total + ' 个。</p>';
    if (job.report_dir) html += '<p class="hint">完整报告：' + esc(job.report_dir) + '</p>';
    html += '</div>';
    return html;
  }

  function runCardHTML(d) {
    const j = d.job, c = d.counts || {}, p = Number(d.progress || 0);
    const status = j.status;
    const active = isActive(status);
    const canResume = status === "PAUSED" || status === "READY";
    const items = orderedRunItems(d.items || []);
    const pausePending = !!j.pause_requested && active;
    const cancelPending = !!j.cancel_requested && active;
    let html = '<article class="card run-card">';
    html += '<div class="run-top"><div><h2>' + esc(j.status_label) + '</h2>' +
      '<p class="run-root">' + esc(j.root_path) + '</p></div>' +
      '<span class="status-badge ' + esc(j.tone || "muted") + '">' + esc(j.mode_label || "") + '</span></div>';
    html += '<div class="progress-track"><div class="progress-fill" style="width:' + Math.max(0, Math.min(100, p)) + '%"></div></div>';
    html += '<div class="progress-line"><b>' + p + '%</b><span>' + esc(j.status_label) + ' · ' + (c.total || 0) + ' 个文件</span></div>';
    html += '<div class="run-stats">';
    html += '<div class="run-stat"><b>' + (c.converted || 0) + '</b><span>已转换</span></div>';
    html += '<div class="run-stat"><b>' + fmtBytes(c.released_bytes || 0) + '</b><span>实际释放</span></div>';
    html += '<div class="run-stat"><b>' + (c.cleaned || 0) + '</b><span>已清理源文件</span></div>';
    html += '<div class="run-stat"><b>' + (c.skipped || 0) + '</b><span>已跳过</span></div>';
    html += '<div class="run-stat"><b>' + ((c.failed || 0) + (c.cleanup_failed || 0)) + '</b><span>失败</span></div>';
    html += '</div>';
    html += '<div class="run-actions">';
    if (active) {
      html += '<button class="btn quiet sm" type="button" data-action="pause" data-job-id="' + esc(j.id) + '"' +
        ((pausePending || cancelPending) ? " disabled" : "") + '>' + (pausePending ? "正在暂停…" : "暂停") + '</button>';
      html += '<button class="btn danger sm" type="button" data-action="cancel" data-job-id="' + esc(j.id) + '"' +
        (cancelPending ? " disabled" : "") + '>' + (cancelPending ? "正在取消…" : "取消") + '</button>';
    }
    if (canResume) {
      const verb = status === "READY" ? "开始" : "继续";
      html += '<button class="btn primary sm" type="button" data-action="' + (status === "READY" ? "start" : "resume") + '" data-job-id="' + esc(j.id) + '">' + esc(startButtonLabel(j.cleanup, verb)) + '</button>';
    }
    html += '<span class="spacer"></span><button class="btn quiet sm" type="button" data-action="new-task">＋ 新建任务</button>';
    html += '</div>';
    if (j.error_message) html += '<div class="panel-box" style="background:var(--danger-soft);border-color:#f1c7be"><h3>错误</h3><p style="word-break:break-word">' + esc(j.error_message) + '</p></div>';
    html += failureReportHTML(Object.assign({}, j, { __counts: c }), items, d.failed_items || []);
    if (items.length) {
      const shown = items.slice(0, 200);
      html += '<div class="run-list-bar"><span id="runFollowState" class="hint">' +
        (S.followLatest === false ? "已暂停跟随" : "自动跟随最新进展") + '</span>' +
        '<button class="btn quiet sm" id="followLatestBtn" type="button"' +
        (S.followLatest === false ? "" : " hidden") + '>回到最新</button></div>';
      html += '<div class="run-items-scroll" id="runItemsScroll">';
      html += '<table class="file-table"><thead><tr><th>文件</th><th>状态</th></tr></thead><tbody>';
      html += shown.map(itemRowHTML).join("");
      html += '</tbody></table></div>';
      const total = Number(c.total || items.length);
      if (total > shown.length) html += '<p class="hint">显示最近更新的 ' + shown.length + ' 个，共 ' + total + ' 个。</p>';
    } else {
      html += '<div class="empty-state" style="margin-top:18px">这个任务没有候选文件。</div>';
    }
    html += '</article>';
    return html;
  }

  function itemRowHTML(it) {
    let extra = "";
    let vqHint = "";
    if (it.effective_params_json) {
      try {
        const e = JSON.parse(it.effective_params_json);
        if (e && e.effective != null) extra = (it.kind && it.kind !== "JPEG" && it.kind !== "PNG" && it.kind !== "TIFF" && it.kind !== "BMP" ? "CRF " : "quality ") + e.effective;
        if (e && e.video_target_mode) {
          if (e.video_selection_fallback) {
            vqHint = "视频源质量自适应回退：" + (e.video_selection_fallback_reason || "preview_failed");
          } else if (e.video_native_mode != null && e.video_native_value != null) {
            vqHint = "源质量自适应 " + String(e.video_backend || "") + " " +
              e.video_native_mode + "=" + e.video_native_value +
              (e.video_metric ? " · " + String(e.video_metric).toUpperCase() + " " + Number(e.video_metric_mean || 0).toFixed(3) : "") +
              (e.video_secondary_metric ? " · " + String(e.video_secondary_metric).toUpperCase() + " " + Number(e.video_secondary_metric_mean || 0).toFixed(3) : "") +
              (e.video_predicted_saving_ratio != null ? " · 预估节省 " + (Number(e.video_predicted_saving_ratio) * 100).toFixed(1) + "%" : "");
          }
          if (e.video_selection_skipped) {
            const skipText = "预估低收益跳过" +
              (e.video_selection_skip_reason ? "（" + e.video_selection_skip_reason + "）" : "");
            vqHint = vqHint ? (vqHint + " · " + skipText) : skipText;
          }
        }
      } catch (_) { /* ignore */ }
    }
    const reason = [it.error_code, it.error_message].filter(Boolean).join(" · ");
    let stateLabel = it.state_label;
    const progress = Number(it.encode_progress || 0);
    if (it.state === "ENCODING" && progress > 0) {
      stateLabel += " " + Math.round(progress) + "%";
    }
    const rowClass = ["ENCODING", "VERIFYING", "COMMITTING", "CLEANING"].includes(it.state) ? ' class="is-active-row"' : "";
    return '<tr' + rowClass + '><td><div class="file-name">' + esc(it.relative_path || it.file_name) + '</div>' +
      (reason ? '<div class="file-reason">' + esc(reason) + '</div>' : "") +
      (vqHint ? '<div class="file-reason">' + esc(vqHint) + '</div>' : "") + '</td>' +
      '<td><span class="status-badge ' + esc(it.tone || "muted") + '">' + esc(stateLabel) + '</span>' +
      (extra ? '<div class="file-reason">' + esc(extra) + '</div>' : "") + '</td></tr>';
  }

  function renderActive() {
    const body = $("#activeBody");
    const dot = $("#activeDot");
    renderRecoveryNotice();
    if (!S.detail) {
      body.innerHTML = '<div class="empty-state">没有当前任务</div>';
      dot.hidden = true;
      return;
    }
    dot.hidden = !isActive(S.detail.job.status);
    const jobId = S.detail.job.id;
    if (S.renderedJobId !== jobId) {
      S.renderedJobId = jobId;
      S.followLatest = true;
      S.runScrollTop = 0;
    }
    body.innerHTML = runCardHTML(S.detail);
    const scroll = $("#runItemsScroll");
    const followBtn = $("#followLatestBtn");
    function updateFollowUi() {
      const state = $("#runFollowState");
      if (state) state.textContent = S.followLatest === false ? "已暂停跟随" : "自动跟随最新进展";
      if (followBtn) followBtn.hidden = S.followLatest !== false;
    }
    if (followBtn) followBtn.addEventListener("click", () => {
      S.followLatest = true;
      S.runScrollTop = 0;
      if (scroll) scroll.scrollTop = 0;
      updateFollowUi();
    });
    if (scroll) {
      scroll.addEventListener("scroll", () => {
        S.runScrollTop = scroll.scrollTop;
        S.followLatest = scroll.scrollTop <= 8;
        updateFollowUi();
      });
      scroll.scrollTop = S.followLatest === false ? (S.runScrollTop || 0) : 0;
    }
    updateFollowUi();
    S.detailSig = detailSignature(S.detail);
  }

  function detailSignature(d) {
    return [d.job.status, d.job.pause_requested, d.job.cancel_requested, d.progress,
      JSON.stringify(d.counts || {}),
      (d.items || []).map((i) => i.state + ":" + (i.error_code || "") + ":" + (i.updated_at || "")).join("|"),
      (d.failed_items || []).map((i) => i.state + ":" + (i.error_code || "")).join("|")].join("~");
  }

  async function refreshJobs() {
    try {
      const r = await fetchJSON("/api/jobs");
      S.jobs = r.jobs || [];
      renderRecent();
      if (S.view === "history") renderHistory();
      const dot = $("#activeDot");
      if (dot && (S.view !== "active" || !S.detail)) {
        dot.hidden = !S.jobs.some((j) => isActive(j.status));
      }
    } catch (_) { /* the page still works with the last snapshot */ }
  }

  function dupEmpty(text) {
    return '<div class="empty-state"><b>还没有分析结果</b>' + esc(text) + '</div>';
  }

  async function resolveDupRoot() {
    let root = $("#dupRoot").value.trim();
    if (root) return root;
    try {
      const picked = await pickFolderPath();
      if (picked) {
        $("#dupRoot").value = picked;
        root = picked.trim();
      }
    } catch (err) { toast(err.message); }
    if (!root) {
      $("#dupStatus").textContent = "请先选择要分析的目录";
      $("#dupRoot").focus();
      toast("请先选择要分析的目录");
    }
    return root;
  }

  let dupActiveTask = { id: null, kind: null };

  function setDupCancelVisible(visible) {
    const cancelBtn = $("#dupCancel");
    if (!cancelBtn) return;
    cancelBtn.hidden = !visible;
    cancelBtn.disabled = false;
  }

  async function cancelDupTask() {
    const task = dupActiveTask;
    if (!task.id) return;
    const cancelBtn = $("#dupCancel");
    if (cancelBtn) cancelBtn.disabled = true;
    $("#dupStatus").textContent = "正在取消…";
    try {
      const base = task.kind === "extract" ? "/api/features/extract/cancel/" : "/api/duplicates/cancel/";
      await postJSON(base + encodeURIComponent(task.id), {});
    } catch (err) {
      toast(err.message);
      if (cancelBtn) cancelBtn.disabled = false;
    }
  }

  async function extractDupFeatures() {
    const root = await resolveDupRoot();
    if (!root) return;
    const btn = $("#dupExtract");
    if (btn.disabled) return;
    btn.disabled = true; const old = btn.textContent; btn.textContent = "提取中…";
    setDupCancelVisible(true);
    const box = $("#dupProgress"), fill = $("#dupProgressFill");
    const percentEl = $("#dupProgressPercent"), textEl = $("#dupProgressText");
    const phaseLabels = {
      scan: "扫描目录", hash: "校验文件并检查变化",
      compute: "计算 pHash / 代表帧", done: "写入完成",
    };
    const setProgress = (pct, text) => {
      const value = Math.max(0, Math.min(100, Number(pct || 0)));
      if (box) box.hidden = false;
      if (fill) fill.style.width = value + "%";
      if (percentEl) percentEl.textContent = Math.round(value) + "%";
      if (textEl) textEl.textContent = text || "";
    };
    setProgress(0, "准备提取…");
    $("#dupStatus").textContent = "正在扫描并提取特征…";
    try {
      const concurrency = Math.max(1, Math.min(16, Number($("#dupConcurrency").value || 8)));
      const started = await postJSON("/api/features/extract", {
        root_path: root, mode: "both", concurrency, async: true,
      });
      const taskId = started.taskId;
      dupActiveTask = { id: taskId, kind: "extract" };
      let state = started;
      while (true) {
        state = await fetchJSON("/api/features/extract/status/" + encodeURIComponent(taskId));
        const pct = Number(state.percent || 0);
        const phase = phaseLabels[state.phase] || state.phase || "处理中";
        const total = Number(state.total || 0), done = Number(state.completed || 0);
        const count = total > 0 ? (" " + done + "/" + total) : "";
        const current = state.currentPath ? String(state.currentPath).split(/[\\/]/).pop() : "";
        setProgress(pct, phase + count + (current ? " · " + current : ""));
        $("#dupStatus").textContent = "特征提取中 " + Math.round(pct) + "% · " + phase + count;
        if (state.status === "completed" || state.status === "failed" || state.status === "cancelled") break;
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
      if (state.status === "cancelled") {
        $("#dupStatus").textContent = "特征提取已取消，特征库保持不变";
        if (box) box.hidden = true;
        return;
      }
      if (state.status === "failed") throw new Error(state.error || "特征提取失败");
      const r = state.result || {};
      setProgress(100, phaseLabels.done);
      $("#dupStatus").textContent = "特征库已更新：扫描 " + r.filesSeen + "，计算 " + r.computed + "，复用父库 " + (r.reused || 0) + "，未变 " + r.unchanged + "，失败 " + r.failed;
      if (r.errors && r.errors.length) toast("有 " + r.failed + " 个文件特征提取失败：" + r.errors[0]);
      await analyzeDup();
      if (box) box.hidden = true;
    } catch (err) {
      $("#dupStatus").textContent = err.message;
      if (box) box.hidden = true;
      toast(err.message);
    } finally {
      dupActiveTask = { id: null, kind: null };
      setDupCancelVisible(false);
      btn.disabled = false; btn.textContent = old;
    }
  }

  async function analyzeDup() {
    const root = await resolveDupRoot();
    if (!root) return;
    const btn = $("#dupAnalyze");
    if (btn.disabled) return;
    btn.disabled = true; const old = btn.textContent; btn.textContent = "分析中…";
    setDupCancelVisible(true);
    $("#dupStatus").textContent = "正在只读分析已有特征库…";
    try {
      const th = Number($("#dupThreshold").value || 8);
      const started = await postJSON("/api/duplicates/start", { root_path: root, threshold: th });
      const taskId = started.taskId;
      dupActiveTask = { id: taskId, kind: "analyze" };
      let state = started;
      while (true) {
        state = await fetchJSON("/api/duplicates/status/" + encodeURIComponent(taskId));
        if (state.status === "completed" || state.status === "failed" || state.status === "cancelled") break;
        $("#dupStatus").textContent = state.cancelRequested ? "正在取消重复分析…" : "正在只读分析已有特征库…";
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      if (state.status === "cancelled") {
        $("#dupStatus").textContent = "重复分析已取消";
        return;
      }
      if (state.status === "failed") throw new Error(state.error || "重复分析失败");
      const r = state.result || {};
      const ignoredMissing = r.excludedMissingFiles ? "，已忽略不存在 " + r.excludedMissingFiles + " 条" : "";
      $("#dupStatus").textContent = "特征库 " + (r.activeRows || 0) + " 条，已提取 " + (r.extractedOk || 0) + "，缺失 " + (r.missingFeatures || 0) + ignoredMissing;
      renderDuplicateReport(r);
    } catch (err) {
      $("#dupStatus").textContent = err.message;
      $("#duplicatesBody").innerHTML = dupEmpty(err.message + "。如果还没有特征库，请先点“提取 / 更新特征”。");
    } finally {
      dupActiveTask = { id: null, kind: null };
      setDupCancelVisible(false);
      btn.disabled = false; btn.textContent = old;
    }
  }

  function _normPath(value) {
    return String(value || "").replace(/\\/g, "/").replace(/\/+$/, "");
  }

  function _relativeParts(rootPath, fullPath) {
    const root = _normPath(rootPath);
    const full = _normPath(fullPath);
    let rel = full;
    if (root) {
      const prefix = root + "/";
      if (full.toLowerCase().startsWith(prefix.toLowerCase())) rel = full.slice(prefix.length);
      else if (full.toLowerCase() === root.toLowerCase()) rel = "";
    }
    return rel.split("/").filter(Boolean);
  }

  function _commonDirParts(rootPath, paths) {
    const dirs = paths.map((p) => _relativeParts(rootPath, p).slice(0, -1));
    if (!dirs.length) return [];
    let common = dirs[0].slice();
    for (const dir of dirs.slice(1)) {
      let n = 0;
      while (n < common.length && n < dir.length &&
             common[n].toLowerCase() === dir[n].toLowerCase()) n++;
      common = common.slice(0, n);
    }
    return common;
  }

  function _newDupNode(name, path) {
    return { name, path: path || "", children: new Map(), exact: [], image: [], video: [],
             dirPairs: new Map(), totalExact: 0, totalImage: 0, totalVideo: 0 };
  }

  function _joinChildPath(parentPath, part) {
    const base = _normPath(parentPath);
    return base ? base + "/" + part : part;
  }

  function _dupNodeFor(root, parts) {
    let node = root;
    for (const part of parts) {
      if (!node.children.has(part)) {
        node.children.set(part, _newDupNode(part, _joinChildPath(node.path, part)));
      }
      node = node.children.get(part);
    }
    return node;
  }

  function _dupDirParts(rootPath, fullPath) {
    return _relativeParts(rootPath, fullPath).slice(0, -1);
  }

  function _commonPartsOfDirs(dirs) {
    if (!dirs.length) return [];
    let common = dirs[0].slice();
    for (const dir of dirs.slice(1)) {
      let n = 0;
      while (n < common.length && n < dir.length &&
             common[n].toLowerCase() === dir[n].toLowerCase()) n++;
      common = common.slice(0, n);
    }
    return common;
  }

  function _uniqueDirs(dirs) {
    const seen = new Set();
    const out = [];
    for (const dir of dirs) {
      const key = dir.join("/").toLowerCase();
      if (!seen.has(key)) { seen.add(key); out.push(dir); }
    }
    return out;
  }

  function _addDupCandidate(root, rootPath, fullPaths, type, payload) {
    const dirs = _uniqueDirs(fullPaths.map((p) => _dupDirParts(rootPath, p)));
    if (!dirs.length) dirs.push([]);
    if (dirs.length === 1) {
      _dupNodeFor(root, dirs[0])[type].push(payload);
      return;
    }
    const sorted = dirs.slice().sort((a, b) =>
      (a.join("/") || ".").localeCompare(b.join("/") || ".", "zh"));
    const key = sorted.map((d) => d.join("/").toLowerCase()).join(" | ");
    const node = _dupNodeFor(root, _commonPartsOfDirs(sorted));
    if (!node.dirPairs.has(key)) {
      node.dirPairs.set(key, { dirs: sorted, exact: [], image: [], video: [] });
    }
    node.dirPairs.get(key)[type].push(payload);
  }

  function _finalizeDupNode(node) {
    node.totalExact = node.exact.length;
    node.totalImage = node.image.length;
    node.totalVideo = node.video.length;
    for (const pair of node.dirPairs.values()) {
      node.totalExact += pair.exact.length;
      node.totalImage += pair.image.length;
      node.totalVideo += pair.video.length;
    }
    node.children = new Map([...node.children.entries()].sort((a, b) => a[0].localeCompare(b[0], "zh")));
    for (const child of node.children.values()) {
      const c = _finalizeDupNode(child);
      node.totalExact += c.totalExact;
      node.totalImage += c.totalImage;
      node.totalVideo += c.totalVideo;
    }
    return node;
  }

  function _dupCountBadges(node) {
    const parts = [];
    if (node.totalExact) parts.push("完全重复 " + node.totalExact);
    if (node.totalImage) parts.push("图片 " + node.totalImage);
    if (node.totalVideo) parts.push("视频 " + node.totalVideo);
    return parts.join(" · ");
  }

  function _dupEntryBlocksHTML(exact, image, video) {
    let html = "";
    exact.forEach((g) => {
      html += '<div class="dup-entry exact"><div class="dup-entry-head"><b>完全重复</b><span>' +
        g.count + ' 个文件 · 可回收 ' + esc(fmtBytes(g.reclaimableBytes)) + ' · ' + esc(g.contentMd5) +
        '</span></div><ul class="dup-file-list">' +
        g.files.map((f) => '<li>' + esc(f.fullPath) + '</li>').join("") + '</ul></div>';
    });
    image.forEach((pair) => {
      html += '<div class="dup-pair"><div class="dup-pair-paths"><b>' + esc(pair.a.fullPath) + '</b><br>' +
        esc(pair.b.fullPath) + '</div><div class="dup-pair-metric"><strong>Hamming ' +
        esc(pair.hammingDistance) + '</strong>宽高比差 ' + esc(pair.aspectRatioDifference) + '</div></div>';
    });
    video.forEach((pair) => {
      html += '<div class="dup-pair"><div class="dup-pair-paths"><b>' + esc(pair.a.fullPath) + '</b><br>' +
        esc(pair.b.fullPath) + '</div><div class="dup-pair-metric"><strong>' +
        esc(pair.matchedKeyframes) + ' / ' + esc(pair.comparedFrames) + ' 帧</strong>时长差 ' +
        esc(pair.durationDifferenceRatio) + '</div></div>';
    });
    return html;
  }

  function _dupEntriesHTML(node) {
    return _dupEntryBlocksHTML(node.exact, node.image, node.video);
  }

  function _dupDirPath(rootPath, parts) {
    const base = _normPath(rootPath);
    const suffix = parts.join("/");
    if (suffix) return base ? base + "/" + suffix : suffix;
    return base;
  }

  function _dupDirLink(label, path) {
    return '<button type="button" class="dup-dir-link" data-open-folder="' +
      esc(path) + '" title="打开所在文件夹">' + esc(label) + '</button>';
  }

  function _renderDupNode(node, depth, rootPath) {
    const childHtml = [...node.children.values()].map((child) =>
      _renderDupNode(child, depth + 1, rootPath)).join("");
    const pairHtml = [...node.dirPairs.values()].map((pair) => {
      const labels = pair.dirs.map((d) => d.length ? d.join("/") : ".");
      const links = pair.dirs.map((d, i) =>
        (i ? '<span class="dup-dir-sep">↔</span>' : "") +
        _dupDirLink(labels[i], _dupDirPath(rootPath, d))).join("");
      const parts = [];
      if (pair.exact.length) parts.push("完全重复 " + pair.exact.length);
      if (pair.image.length) parts.push("图片相似 " + pair.image.length);
      if (pair.video.length) parts.push("视频相似 " + pair.video.length);
      return '<details class="dup-tree-node dup-dir-pair"><summary>' +
        '<span class="dup-dir-pair-name">' + links + '</span>' +
        '<span class="dup-node-counts">相似内容 · ' + esc(parts.join(" · ")) + '</span></summary>' +
        '<div class="dup-tree-body">' +
        _dupEntryBlocksHTML(pair.exact, pair.image, pair.video) + '</div></details>';
    }).join("");
    const entries = _dupEntriesHTML(node);
    const open = depth <= 1 ? " open" : "";
    const label = depth === 0
      ? (String(rootPath).split(/[\\/]/).filter(Boolean).pop() || rootPath)
      : node.name;
    const nodePath = depth === 0 ? _normPath(rootPath) : node.path;
    const title = _dupDirLink(label, nodePath);
    return '<details class="dup-tree-node"' + open + '><summary>' +
      '<span class="dup-dir-name"' + (depth === 0 ? ' title="' + esc(rootPath) + '"' : '') + '>' +
      title + '</span>' +
      '<span class="dup-node-counts">' + esc(_dupCountBadges(node)) + '</span></summary>' +
      '<div class="dup-tree-body">' + pairHtml + childHtml + entries + '</div></details>';
  }

  function renderDuplicateReport(r) {
    const groups = r.exactGroups || [], imgs = r.imageSimilar || [], vids = r.videoSimilar || [];
    const shownGroups = groups.slice(0, 100), shownImgs = imgs.slice(0, 100), shownVids = vids.slice(0, 100);
    let html = '<div class="duplicates-results">';
    html += '<div class="dup-summary"><span class="pill soft">只读 · 候选</span>' +
      '<span class="pill soft">完全重复 ' + groups.length + ' 组</span>' +
      '<span class="pill soft">图片相似 ' + imgs.length + ' 对</span>' +
      '<span class="pill soft">视频相似 ' + vids.length + ' 对</span></div>';
    if (r.needsReconciliation) html += '<div class="panel-box"><p>另有 ' + r.needsReconciliation + ' 条待对账特征，已从候选中排除。</p></div>';
    if (shownGroups.length || shownImgs.length || shownVids.length) {
      const root = _newDupNode("", r.rootPath || "");
      shownGroups.forEach((g) => {
        _addDupCandidate(root, r.rootPath || "", g.files.map((f) => f.fullPath), "exact", g);
      });
      shownImgs.forEach((p) => {
        _addDupCandidate(root, r.rootPath || "", [p.a.fullPath, p.b.fullPath], "image", p);
      });
      shownVids.forEach((p) => {
        _addDupCandidate(root, r.rootPath || "", [p.a.fullPath, p.b.fullPath], "video", p);
      });
      _finalizeDupNode(root);
      html += '<div class="dup-tree">' + _renderDupNode(root, 0, r.rootPath || "") + '</div>';
      const truncated = groups.length > 100 || imgs.length > 100 || vids.length > 100;
      if (truncated) {
        html += '<p class="hint">目录树每类仅展示前 100 组/对；完整结果可用 CLI `duplicates --out` 导出。</p>';
      }
    } else {
      html += '<div class="empty-state"><b>没有发现重复或相似候选</b></div>';
    }
    html += '<div class="panel-box"><p>仅为候选，不提供删除入口。</p></div></div>';
    $("#duplicatesBody").innerHTML = html;
  }

  async function selectJob(id) {
    try {
      const d = await fetchJSON("/api/jobs/" + encodeURIComponent(id));
      S.activeJobId = id;
      S.detail = d;
      if (S.view === "active") renderActive();
      else switchView("active");
    } catch (err) { toast(err.message); }
  }

  async function jobAction(id, action) {
    try {
      let d = null;
      const job = (S.detail && S.detail.job && S.detail.job.id === id) ? S.detail.job : S.jobs.find((j) => j.id === id);
      if (action === "cancel") {
        if (!window.confirm("确定取消该任务？正在处理的当前文件会中止并保留源文件，未开始的项会取消，已提交的文件不会回滚。")) return;
      } else if (action === "start" || action === "resume") {
        if (job && job.cleanup !== "keep") {
          if (!window.confirm("任务清理策略：" + (job.cleanup_label || job.cleanup) + "。原档会被删除或移入回收站，继续？")) return;
        }
      }
      if (action === "pause") d = await postJSON("/api/jobs/" + encodeURIComponent(id) + "/pause");
      else if (action === "cancel") d = await postJSON("/api/jobs/" + encodeURIComponent(id) + "/cancel");
      else if (action === "resume") d = await postJSON("/api/jobs/" + encodeURIComponent(id) + "/resume");
      else if (action === "start") d = await postJSON("/api/jobs/" + encodeURIComponent(id) + "/start");
      if (!d) return;
      if (d.error) { toast(d.error); if (d.detail) { S.detail = d.detail; S.activeJobId = id; renderActive(); } return; }
      if (d.job) { S.detail = d; S.activeJobId = id; renderActive(); }
      await refreshJobs();
    } catch (err) { toast(err.message); }
  }

  async function startPrepared() {
    if (!S.newDetail || S.policyBusy) return;
    const pf = S.newDetail.preflight || {};
    const jobInfo = S.newDetail.job;
    if (pf.cleanup !== "keep") {
      const msg = "目录：" + jobInfo.root_path + "\n候选文件：" + (pf.candidate_count || 0) +
        "\n清理策略：" + (pf.cleanup_name || jobInfo.cleanup_label || pf.cleanup) +
        "\n原档将被删除或移入回收站，确定开始？";
      if (!window.confirm(msg)) return;
    }
    try {
      const d = await postJSON("/api/jobs/" + encodeURIComponent(S.newDetail.job.id) + "/start");
      if (d.error) { toast(d.error); return; }
      S.detail = d;
      S.activeJobId = d.job.id;
      S.newDetail = null;
      renderPreflight();
      switchView("active");
      await refreshJobs();
    } catch (err) { toast(err.message); }
  }

  function switchView(view) {
    S.view = view;
    $$(".nav-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.view === view));
    $$(".view").forEach((el) => { el.hidden = el.id !== "view-" + view; });
    if (view === "new") renderPreflight();
    if (view === "history") renderHistory();
    if (view === "duplicates") {
      if (!$("#duplicatesBody").innerHTML.trim()) {
        $("#duplicatesBody").innerHTML = dupEmpty("选择目录，先提取特征，再分析重复。");
      }
      if (!$("#dupRoot").value.trim()) $("#dupRoot").value = $("#rootPath").value.trim();
    }
    if (view === "active") {
      renderRecoveryNotice();
      if (S.activeJobId) {
        if (!S.detail || S.detail.job.id !== S.activeJobId) selectJob(S.activeJobId);
        else renderActive();
      } else {
        renderActive();
      }
    }
  }

  async function pollActive() {
    if (S.pollBusy) return;
    if (S.view !== "active" || !S.detail || !isActive(S.detail.job.status)) {
      if (Date.now() - (S.lastJobsRefresh || 0) > 2000) {
        S.pollBusy = true;
        S.lastJobsRefresh = Date.now();
        try { await refreshJobs(); } catch (_) { /* ignore */ }
        finally { S.pollBusy = false; }
      }
      return;
    }
    S.pollBusy = true;
    try {
      const d = await fetchJSON("/api/jobs/" + encodeURIComponent(S.detail.job.id));
      if (!d.job) return;
      const sig = detailSignature(d);
      const wasActive = isActive(S.detail.job.status);
      if (sig !== S.detailSig) {
        S.detail = d;
        renderActive();
      }
      if (wasActive && !isActive(d.job.status)) await refreshJobs();
    } catch (_) { /* transient polling failure is invisible; next tick retries */ }
    finally { S.pollBusy = false; }
  }

  async function bootstrap() {
    initialPreflightHTML = $("#preflightPanel").innerHTML;
    bindGlobalEvents();
    setMode("image");
    setPreset("lossless");
    updateModeCopy();
    try {
      const r = await fetchJSON("/api/bootstrap");
      if (r.display_version || r.version) {
        const versionEl = $("#appVersion");
        if (versionEl) versionEl.textContent = "v" + (r.display_version || r.version);
      }
      setToolChip(r.tools || {});
      applyHardwareCapability(r.hardware || null);
      S.jobs = r.jobs || [];
      $("#dataDirFooter").textContent = r.data_dir ? "数据目录 · " + r.data_dir : "";
      S.recoveryMessages = Array.isArray(r.recovery_messages) ? r.recovery_messages : [];
      const notices = [];
      if (r.fallback_notice) notices.push(r.fallback_notice);
      if (notices.length) {
        const n = $("#notice");
        n.hidden = false;
        n.textContent = notices.join("\n\n");
      }
      renderRecent();
      if (r.active_job_id) {
        await selectJob(r.active_job_id);
      } else {
        switchView("new");
      }
    } catch (err) {
      toast("无法读取 MediaSlim 本地服务：" + err.message);
    }
    setInterval(pollActive, 850);
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
