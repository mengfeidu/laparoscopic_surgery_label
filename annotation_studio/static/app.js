import { SurgicalTimeline, formatHms, formatShortDur } from "./timeline.js";
import { createL3Panel } from "./l3.js";

/* ==================== State ==================== */

const state = {
  packsData: null,
  cases: [],
  caseId: null,
  meta: null,
  annotation: null,
  thumbs: [],
  activeStage: "l1", // "l1" | "l2" | "l3"
  currentClipIdx: 0,
  globalTime: 0,
  playbackRate: 1.0,
  videoZoom: 1.0,
  selectedPhaseId: null,
  selectedEventId: null,
  selectedL3Id: null,
  l2FocusPhaseId: null, // L1 -> L2 filter/focus
  l3LinkedPhaseId: null, // L1 -> L3 link
  l3LinkedEventId: null, // L2 -> L3 link
  l3DraftStart: null,
  l3DraftEnd: null,
  pendingProcPackId: null,
  pendingStageAfterProc: "l2",
  expandedChipGroups: {},
  undoStack: [],
  redoStack: [],
  saveTimer: null,
  thumbPollTimer: null,
  phaseDefMap: {},
  eventDefMap: {},
};

let timeline = null;
let videoEl = null;
let pendingSeek = null;
// The guided entry point (/fine) shares this editor. Only navigation and persistence differ.
let guidedHost = null;
let l3 = null;

function uid(prefix = "id") {
  return `${prefix}_${Math.random().toString(36).slice(2, 9)}`;
}

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function showToast(msg, ms = 2400) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), ms);
}

/* ==================== Pack Helpers ==================== */

function getCurrentPack() {
  const pid = state.annotation?.pack_id || state.packsData?.default_pack_id || "generic_laparoscopy";
  return state.packsData.packs[pid] || Object.values(state.packsData.packs)[0];
}

function rebuildPackMaps() {
  const pack = getCurrentPack();
  state.phaseDefMap = {};
  for (const p of pack.phases || []) state.phaseDefMap[p.code] = p;
  state.eventDefMap = {};
  for (const e of pack.key_events || []) state.eventDefMap[e.id] = e;

  const qg = document.getElementById("l2QuickGrid");
  if (qg) qg.dataset.packId = "";
}

/* ==================== Undo / Redo & Auto-Save ==================== */

function pushUndo() {
  if (!state.annotation) return;
  state.undoStack.push(deepClone(state.annotation));
  if (state.undoStack.length > 60) state.undoStack.shift();
  state.redoStack = [];
  updateUndoButtons();
}

function restoreSnapshot(snapshot) {
  // Finishing L2 is workflow progress, not an edit, so undo never locks L3 again.
  state.annotation = { ...snapshot, l2_confirmed: isL3Unlocked() };
}

function doUndo() {
  if (!state.undoStack.length) return;
  state.redoStack.push(deepClone(state.annotation));
  restoreSnapshot(state.undoStack.pop());
  guidedHost?.syncTemplate();
  rebuildPackMaps();
  ensureValidSelection();
  renderAll();
  scheduleSave();
  updateUndoButtons();
  showToast("已撤销上一步操作");
}

function doRedo() {
  if (!state.redoStack.length) return;
  state.undoStack.push(deepClone(state.annotation));
  restoreSnapshot(state.redoStack.pop());
  guidedHost?.syncTemplate();
  rebuildPackMaps();
  ensureValidSelection();
  renderAll();
  scheduleSave();
  updateUndoButtons();
  showToast("已重做操作");
}

function updateUndoButtons() {
  document.getElementById("btnUndo").disabled = state.undoStack.length === 0;
  document.getElementById("btnRedo").disabled = state.redoStack.length === 0;
}

function setSaveStatus(text, isBusy = false) {
  const el = document.getElementById("saveStatus") || document.getElementById("saveState");
  if (!el) return;
  el.textContent = text;
  el.style.color = isBusy ? "var(--warn)" : "var(--text-muted)";
}

function scheduleSave() {
  if (guidedHost) return guidedHost.scheduleSave();
  setSaveStatus("待保存...", true);
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(saveNow, 550);
}

async function saveNow() {
  if (!state.caseId || !state.annotation) return;
  setSaveStatus("保存中...", true);
  try {
    const res = await fetch(`/api/cases/${encodeURIComponent(state.caseId)}/annotation`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.annotation),
    });
    if (!res.ok) throw new Error("save failed");
    const data = await res.json();
    setSaveStatus(`已保存 ${data.updated_at?.slice(11, 19) || ""}`);
  } catch (err) {
    setSaveStatus("保存失败", true);
    showToast("自动保存失败，请检查本地服务是否运行");
  }
}

/* ==================== Virtual Seamless Multi-Clip Video Engine ==================== */

function findClipForGlobalSec(gSec) {
  if (!state.meta || !state.meta.videos.length) return { idx: 0, localSec: 0 };
  const total = state.meta.total_duration_sec;
  const clamped = Math.max(0, Math.min(total, gSec));
  for (let i = 0; i < state.meta.videos.length; i++) {
    const v = state.meta.videos[i];
    if (clamped < v.global_end_sec - 0.001 || i === state.meta.videos.length - 1) {
      return { idx: i, localSec: Math.max(0, Math.min(v.duration_sec, clamped - v.global_start_sec)) };
    }
  }
  return { idx: 0, localSec: 0 };
}

function seekGlobal(gSec, keepPlaying = null) {
  if (!state.meta) return;
  const total = state.meta.total_duration_sec;
  const target = Math.max(0, Math.min(total, gSec));
  const { idx, localSec } = findClipForGlobalSec(target);
  const wasPlaying = keepPlaying !== null ? keepPlaying : !videoEl.paused;

  state.globalTime = target;
  updateHudAndPlayhead(true);

  if (idx !== state.currentClipIdx) {
    state.currentClipIdx = idx;
    const clip = state.meta.videos[idx];
    pendingSeek = { localSec, play: wasPlaying };
    videoEl.src = `/api/cases/${encodeURIComponent(state.caseId)}/video/${encodeURIComponent(clip.video_id)}`;
    videoEl.load();
    renderClipJumpBar();
  } else {
    if (videoEl.readyState >= 1) {
      videoEl.currentTime = localSec;
      if (wasPlaying) videoEl.play().catch(() => {});
    } else {
      pendingSeek = { localSec, play: wasPlaying };
    }
  }
}

function togglePlayPause() {
  if (!videoEl.src) return;
  if (videoEl.paused) {
    videoEl.playbackRate = state.playbackRate;
    videoEl.play().catch(() => {});
  } else {
    videoEl.pause();
  }
}

function setPlaybackRate(rate) {
  state.playbackRate = rate;
  videoEl.playbackRate = rate;
  document.querySelectorAll(".speed-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.rate) === rate);
  });
}

function updateHudAndPlayhead(followTimeline = false) {
  if (!state.meta) return;
  const clip = state.meta.videos[state.currentClipIdx];
  const localSec = Math.max(0, state.globalTime - (clip ? clip.global_start_sec : 0));
  document.getElementById("hudClip").textContent = clip ? clip.video_id : "VID";
  document.getElementById("hudLocalTime").textContent = formatHms(localSec, true);
  document.getElementById("hudGlobalTime").textContent = formatHms(state.globalTime, true);

  const ph = getPhaseAtTime(state.globalTime);
  const hudPhase = document.getElementById("hudCurrentPhase");
  if (ph) {
    const def = state.phaseDefMap[ph.standard_phase_code];
    hudPhase.textContent = ph.phase_name_zh || (def ? def.short_zh || def.name_zh : "未分类阶段");
  } else {
    hudPhase.textContent = "未覆盖";
  }

  if (timeline) timeline.updatePlayhead(state.globalTime, followTimeline);
}

/* ==================== 3-Stage Single-Page Controller ==================== */

function setActiveStage(stage, opts = {}) {
  const { skipProcedureGate = false } = opts;
  // In guided /fine mode, Step 1 (L1) and Procedure Confirmation live on the guided page (/).
  if (guidedHost && stage === "l1") {
    guidedHost.openOverview();
    return;
  }
  // Gate between L1 and L2: after rough viewing in L1, confirm surgery procedure before L2!
  if ((stage === "l2" || stage === "l3") && !skipProcedureGate && state.annotation && !state.annotation.procedure_confirmed) {
    openProcedureGateModal(stage);
    return;
  }

  // L3 builds on the L2 key events, so it opens only after the doctor finishes L2.
  if (stage === "l3" && !isL3Unlocked()) {
    showToast("请先标完 L2，再点右下角「完成 L2，进入 L3 三元组」");
    if (state.activeStage === "l2") return;
    stage = "l2";
  }

  state.activeStage = stage;
  document.body.dataset.stage = stage;

  // Toggle right stage pages (STRICTLY one stage visible!)
  document.getElementById("stageL1").classList.toggle("active", stage === "l1");
  document.getElementById("stageL2").classList.toggle("active", stage === "l2");
  document.getElementById("stageL3").classList.toggle("active", stage === "l3");

  // Update top stepper pills
  document.querySelectorAll("[data-stage-btn]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.stageBtn === stage);
  });

  // Update timeline tracks & header title per stage
  const titles = {
    l1: "手术时间轴 · 第 1 步 L1 粗看分段",
    l2: "手术时间轴 · 第 2 步 L2 关键点打点（上方 L1 可点选定位）",
    l3: "手术时间轴 · 第 3 步 L3 三元组（点 L2 关键点或 L1 阶段定位）",
  };
  document.getElementById("tlStageTitle").textContent = titles[stage] || "手术时间轴";
  if (timeline) {
    timeline.setStageTracks(stage);
    if (state.meta && state.annotation) timeline.render(state);
  }

  renderAll();
}

function isL3Unlocked() {
  return !!(state.annotation?.l2_confirmed || state.annotation?.l3_actions?.length);
}

function finishL2() {
  if (!state.annotation) return;
  if (!isL3Unlocked() && !(state.annotation.key_events || []).length &&
      !window.confirm("还没有标任何 L2 关键点。确认本例没有关键点，直接进入 L3？")) return;
  if (!state.annotation.l2_confirmed) {
    state.annotation.l2_confirmed = true;
    scheduleSave();
  }
  setActiveStage("l3");
}

function openProcedureGateModal(nextStage = "l2") {
  state.pendingStageAfterProc = nextStage;
  state.pendingProcPackId = state.annotation?.pack_id || state.packsData.default_pack_id;

  const phases = state.annotation?.phases || [];
  const hrCount = phases.filter((p) => p.precision_tier === "high_precision_key_window").length;
  document.getElementById("procGatePhaseStats").textContent = `${phases.length} 个阶段（其中 ${hrCount} 段标为高危精标段）`;

  const grid = document.getElementById("procGateGrid");
  grid.innerHTML = "";
  for (const [pid, pk] of Object.entries(state.packsData.packs)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "proc-gate-btn" + (pid === state.pendingProcPackId ? " selected" : "");
    btn.innerHTML = `
      <span class="proc-gate-spec">${pk.specialty_zh}</span>
      <span class="proc-gate-name">${pk.short_zh}</span>
      <span class="proc-gate-desc">${(pk.phases || []).length - 2} 个标准阶段 · ${(pk.l2_quick_presets || []).length} 个高频关键点</span>
    `;
    btn.addEventListener("click", () => {
      state.pendingProcPackId = pid;
      grid.querySelectorAll(".proc-gate-btn").forEach((x) => x.classList.remove("selected"));
      btn.classList.add("selected");
    });
    grid.appendChild(btn);
  }

  document.getElementById("modalProcedureGate").classList.remove("hidden");
}

function confirmProcedureGateSelection() {
  if (!state.annotation || !state.pendingProcPackId) return;
  pushUndo();
  const changed = state.annotation.pack_id !== state.pendingProcPackId;
  state.annotation.pack_id = state.pendingProcPackId;
  state.annotation.procedure_confirmed = true;
  if (state.annotation.l0_metadata) {
    state.annotation.l0_metadata.procedure_verified_by_expert = true;
    state.annotation.l0_metadata.procedure_name_zh = getCurrentPack().name_zh;
  }
  rebuildPackMaps();
  document.getElementById("modalProcedureGate").classList.add("hidden");
  scheduleSave();
  const pk = getCurrentPack();
  showToast(`已确认术式：${pk.short_zh}${changed ? "（已切换对应高频关键点与词表）" : ""}`);
  setActiveStage(state.pendingStageAfterProc || "l2", { skipProcedureGate: true });
}

/* ==================== L1 Phase Operations ==================== */

function getPhaseAtTime(sec) {
  const phases = state.annotation?.phases || [];
  for (let i = 0; i < phases.length; i++) {
    const p = phases[i];
    const isLast = i === phases.length - 1;
    if (sec >= p.start_sec - 0.001 && (isLast ? sec <= p.end_sec + 0.001 : sec < p.end_sec - 0.0005)) {
      return p;
    }
  }
  return phases[0] || null;
}

function getSelectedPhase() {
  const phases = state.annotation?.phases || [];
  return phases.find((p) => p.id === state.selectedPhaseId) || phases[0] || null;
}

function getPhaseDisplayName(ph) {
  if (!ph) return "未分类阶段";
  const def = state.phaseDefMap[ph.standard_phase_code];
  return ph.phase_name_zh || (def ? def.short_zh || def.name_zh : "未分类阶段");
}

function ensureValidSelection() {
  const phases = state.annotation?.phases || [];
  if (!phases.length) return;
  if (!phases.some((p) => p.id === state.selectedPhaseId)) {
    state.selectedPhaseId = phases[0].id;
  }
  const evs = state.annotation?.key_events || [];
  if (state.selectedEventId && !evs.some((e) => e.id === state.selectedEventId)) {
    state.selectedEventId = null;
  }
  const l3 = state.annotation?.l3_actions || [];
  if (state.selectedL3Id && !l3.some((a) => a.id === state.selectedL3Id)) {
    state.selectedL3Id = null;
  }
}

function splitPhaseAtPlayhead() {
  const t = Math.round(state.globalTime * 5) / 5;
  const phases = state.annotation.phases;
  const idx = phases.findIndex((p) => t > p.start_sec + 0.8 && t < p.end_sec - 0.8);
  if (idx === -1) {
    showToast("播放头距离已有边界过近（需间隔 > 0.8 秒）");
    return;
  }
  pushUndo();
  const cur = phases[idx];
  const right = {
    id: uid("ph"),
    start_sec: t,
    end_sec: cur.end_sec,
    standard_phase_code: "",
    phase_name_zh: "",
    step_intent: "",
    precision_tier: "routine_segment",
    review_status: "expert_verified",
    anatomy: [],
    instruments: [],
    findings: [],
    role_relations: [],
    exposed_landmarks: [],
    risk_structures: [],
    safety_check_status: "not_applicable",
    clip_retention_note: "",
    clinical_pearl_zh: "",
    note_zh: "",
    hallucination_traps: [],
    is_non_surgical: false,
  };
  cur.end_sec = t;
  phases.splice(idx + 1, 0, right);
  state.selectedPhaseId = right.id;
  renderAll();
  scheduleSave();
  showToast(`已在 ${formatHms(t)} 切分出新阶段，请在右侧点选阶段标签`);
}

function mergeSelectedPhase(direction) {
  const phases = state.annotation.phases;
  const idx = phases.findIndex((p) => p.id === state.selectedPhaseId);
  if (idx === -1) return;
  const targetIdx = direction === "prev" ? idx - 1 : idx + 1;
  if (targetIdx < 0 || targetIdx >= phases.length) {
    showToast(direction === "prev" ? "已经是第一段" : "已经是最后一段");
    return;
  }
  pushUndo();
  const keepIdx = Math.min(idx, targetIdx);
  const dropIdx = Math.max(idx, targetIdx);
  const keep = phases[keepIdx];
  const drop = phases[dropIdx];
  keep.end_sec = drop.end_sec;
  keep.anatomy = [...new Set([...(keep.anatomy || []), ...(drop.anatomy || [])])];
  keep.instruments = [...new Set([...(keep.instruments || []), ...(drop.instruments || [])])];
  phases.splice(dropIdx, 1);
  state.selectedPhaseId = keep.id;
  renderAll();
  scheduleSave();
  showToast("已合并相邻阶段");
}

function markCurrentPhaseOutOfBody() {
  const ph = getPhaseAtTime(state.globalTime) || getSelectedPhase();
  if (!ph) return;
  pushUndo();
  ph.standard_phase_code = "P0_out_of_body";
  ph.phase_name_zh = "镜头体外 / 擦镜模糊 / 纯黑隐私";
  ph.is_non_surgical = true;
  state.selectedPhaseId = ph.id;
  renderAll();
  scheduleSave();
  showToast("已将当前段标为 P0 体外/隐私");
}

/* ==================== L2 Key Events (Linked to L1 Phases!) ==================== */

function findLatestOpenEpisodeId(forTypeId, beforeSec) {
  const evs = (state.annotation?.key_events || []).filter((x) => Number(x.sec) <= beforeSec + 0.01);
  const openerTypes = forTypeId === "occlusion_changed"
    ? new Set(["occlusion_changed"])
    : new Set(["bleeding_onset", "adverse_event_detected"]);
  const closedSet = new Set();
  for (const x of evs) {
    if (!x.episode_id) continue;
    if (x.type_id === "incident_controlled" || (x.type_id === "occlusion_changed" && x.result === "occlusion_off")) {
      closedSet.add(x.episode_id);
    }
  }
  for (let i = evs.length - 1; i >= 0; i--) {
    const x = evs[i];
    if (!x.episode_id || closedSet.has(x.episode_id)) continue;
    if (openerTypes.has(x.type_id)) {
      if (x.type_id === "occlusion_changed" && x.result !== "occlusion_on") continue;
      return x.episode_id;
    }
  }
  return "";
}

function normalizeLegacyL2Events() {
  const legacyMap = state.packsData?.legacy_l2_type_map || {};
  const evs = state.annotation?.key_events || [];
  for (const ev of evs) {
    if (legacyMap[ev.type_id]) {
      const m = legacyMap[ev.type_id];
      ev.type_id = m.type_id;
      if (m.method && !ev.method) ev.method = m.method;
      if (m.result && !ev.result) ev.result = m.result;
      if (m.state && !ev.result) ev.result = m.state;
      if (m.target_zh && !ev.target_zh) ev.target_zh = m.target_zh;
    }
    const def = state.eventDefMap[ev.type_id];
    if (def && !ev.label_zh) ev.label_zh = def.label_zh;
    if (!ev.method) ev.method = "unspecified";
    if (!ev.side_role) ev.side_role = "na";
    if (!ev.result) ev.result = "achieved_pass";
    if (!ev.evidence) ev.evidence = "direct_visible";
    if (!ev.count) ev.count = 1;
    if (!Array.isArray(ev.secondary_outcomes)) ev.secondary_outcomes = [];
    if (!ev.linked_phase_id) {
      const owner = getPhaseAtTime(Number(ev.sec) || 0);
      if (owner) ev.linked_phase_id = owner.id;
    }
  }
}

function dropKeyEvent(typeId, preset = null) {
  const packEvents = getCurrentPack().key_events || [];
  const resolvedType = preset?.type_id || typeId;
  const def = state.eventDefMap[resolvedType] || packEvents[0];
  if (!def) return;
  pushUndo();

  const sec = Math.round(state.globalTime * 5) / 5;
  const ownerPhase = getPhaseAtTime(sec);
  const d = preset?.defaults || {};
  const resultVal = d.result || (def.id === "occlusion_changed" ? "occlusion_on" : "achieved_pass");

  let episodeId = "";
  if (def.id === "bleeding_onset" || def.id === "adverse_event_detected" || (def.id === "occlusion_changed" && resultVal === "occlusion_on")) {
    const prefix = def.id === "occlusion_changed" ? "occ" : (def.id === "bleeding_onset" ? "bleed" : "adv");
    const n = (state.annotation.key_events || []).filter((x) => (x.episode_id || "").startsWith(`ep_${prefix}_`)).length + 1;
    episodeId = `ep_${prefix}_${String(n).padStart(2, "0")}`;
  } else if (def.id === "incident_controlled" || (def.id === "occlusion_changed" && resultVal === "occlusion_off")) {
    episodeId = findLatestOpenEpisodeId(def.id, sec);
  }

  const isLcPack = ["hospital_lc", "lc_lcbde"].includes(getCurrentPack()?.pack_id);
  const defaultIaeCat = def.id === "bleeding_onset"
    ? "bleeding"
    : def.id === "adverse_event_detected" && /胆汁|穿孔|溢出|结石|粪石/.test(d.target_zh || preset?.label_zh || "")
      ? "spillage_contamination"
      : "unspecified";
  const ev = {
    id: uid("ev"),
    sec,
    linked_phase_id: ownerPhase ? ownerPhase.id : "",
    type_id: def.id,
    label_zh: def.label_zh,
    preset_label_zh: preset?.label_zh || "",
    target_zh: d.target_zh || "",
    method: d.method || "unspecified",
    side_role: d.side_role || "na",
    result: resultVal,
    evidence: d.evidence || "direct_visible",
    episode_id: episodeId,
    count: 1,
    secondary_outcomes: [],
    ...(def.id === "safety_checkpoint" && isLcPack ? { cvs_criteria: { c1: true, c2: true, c3: true } } : {}),
    iae_grade: "unspecified",
    iae_category: defaultIaeCat,
    note_zh: "",
  };
  state.annotation.key_events.push(ev);
  state.annotation.key_events.sort((a, b) => a.sec - b.sec);
  state.selectedEventId = ev.id;
  renderAll();
  scheduleSave();
  const shown = preset?.label_zh || def.label_zh;
  showToast(`已打点：${shown} @ ${formatHms(ev.sec, true)}`);
}

/* ==================== Rendering ==================== */

function renderClipJumpBar() {
  const bar = document.getElementById("clipJumpBar");
  bar.innerHTML = "";
  if (!state.meta) return;
  document.getElementById("clipCountPill").textContent = `${state.meta.video_count} 分片 · ${formatHms(state.meta.total_duration_sec)}`;
  state.meta.videos.forEach((v, i) => {
    const b = document.createElement("button");
    b.className = "clip-pill" + (i === state.currentClipIdx ? " active" : "");
    b.textContent = v.video_id;
    b.title = `跳至 ${v.video_id} (${formatHms(v.global_start_sec)})`;
    b.addEventListener("click", () => seekGlobal(v.global_start_sec + 0.05));
    bar.appendChild(b);
  });
}

function renderStepperCounts() {
  const l3Pill = document.querySelector('[data-stage-btn="l3"]');
  l3Pill.classList.toggle("locked", !isL3Unlocked());
  l3Pill.title = isL3Unlocked() ? "" : "标完 L2 后开放";
  const phases = state.annotation?.phases || [];
  const evs = state.annotation?.key_events || [];
  const l3 = state.annotation?.l3_actions || [];
  document.getElementById("stepCountL1").textContent = String(phases.length);
  document.getElementById("stepCountL2").textContent = String(evs.length);
  document.getElementById("stepCountL3").textContent = String(l3.length);
}

function renderSlotChips(containerId, pool, recommended, selected, onClick, extraClass = "") {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = "";
  const recSet = new Set(recommended);
  const selSet = new Set(selected);
  const ordered = [...new Set([...selected, ...recommended, ...pool])];

  const compactable = containerId === "anatomyChips" || containerId === "instrumentChips";
  const isExpanded = !!state.expandedChipGroups[containerId];
  const baseLimit = Math.max(6, selected.length);
  const visible = compactable && !isExpanded && ordered.length > baseLimit ? ordered.slice(0, baseLimit) : ordered;

  for (const item of visible) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip" + (extraClass ? " " + extraClass : "");
    if (recSet.has(item)) btn.classList.add("recommended");
    if (selSet.has(item)) btn.classList.add("active");
    btn.textContent = item;
    btn.addEventListener("click", () => onClick(item));
    el.appendChild(btn);
  }

  if (compactable && ordered.length > baseLimit) {
    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "chip-expand-btn";
    moreBtn.textContent = isExpanded ? "收起" : `+ 更多 (${ordered.length - visible.length})`;
    moreBtn.addEventListener("click", () => {
      state.expandedChipGroups[containerId] = !isExpanded;
      renderL1Panel();
    });
    el.appendChild(moreBtn);
  }
}

function renderL1Panel() {
  const phases = state.annotation?.phases || [];
  const ph = getSelectedPhase();
  if (!ph) return;
  const pack = getCurrentPack();
  const idx = phases.indexOf(ph);

  document.getElementById("l1TotalCount").textContent = `${phases.length} 段`;
  const assignedCount = phases.filter((p) => !!p.standard_phase_code).length;
  document.getElementById("l1FooterSummary").textContent = `已分类 ${assignedCount}/${phases.length} 段`;

  // Overview list of all segmented L1 phases
  const ovList = document.getElementById("l1PhaseOverviewList");
  ovList.innerHTML = "";
  phases.forEach((p, i) => {
    const def = state.phaseDefMap[p.standard_phase_code];
    const isHr = p.precision_tier === "high_precision_key_window";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "context-nav-item" + (p.id === ph.id ? " active" : "") + (isHr ? " high-risk" : "");
    btn.innerHTML = `
      <span class="context-nav-left">
        <span class="phase-dot" style="background:${def ? def.color : "#94a3b8"}"></span>
        <span class="context-nav-name">${isHr ? "★ " : ""}#${i + 1} ${getPhaseDisplayName(p)}</span>
      </span>
      <span class="context-nav-meta mono">${formatHms(p.start_sec)} · ${formatShortDur(p.end_sec - p.start_sec)}</span>
    `;
    btn.addEventListener("click", () => {
      state.selectedPhaseId = p.id;
      seekGlobal(p.start_sec);
      renderL1Panel();
      timeline?.render(state);
    });
    ovList.appendChild(btn);
  });

  document.getElementById("l1PhaseIndexBadge").textContent = `阶段 #${idx + 1} / ${phases.length}`;
  document.getElementById("l1PhaseDuration").textContent = formatShortDur(ph.end_sec - ph.start_sec);
  document.getElementById("l1StartHms").textContent = formatHms(ph.start_sec, true);
  document.getElementById("l1EndHms").textContent = formatHms(ph.end_sec, true);
  document.getElementById("btnMergePrev").disabled = idx <= 0;
  document.getElementById("btnMergeNext").disabled = idx >= phases.length - 1;

  // Precision tier pills
  const tier = ph.precision_tier || "routine_segment";
  document.querySelectorAll(".tier-pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.tier === tier);
  });

  // Phase buttons
  const codeGrid = document.getElementById("phaseCodeGrid");
  codeGrid.innerHTML = "";
  for (const pdef of pack.phases || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "phase-code-btn" + (ph.standard_phase_code === pdef.code ? " active" : "");
    btn.title = pdef.definition_zh || pdef.name_zh;
    btn.innerHTML = `<span class="phase-dot" style="background:${pdef.color}"></span><span>${pdef.short_zh || pdef.name_zh}</span>`;
    btn.addEventListener("click", () => {
      pushUndo();
      ph.standard_phase_code = pdef.code;
      ph.is_non_surgical = !!pdef.is_non_surgical;
      if (!ph.phase_name_zh || Object.values(state.phaseDefMap).some((d) => d.name_zh === ph.phase_name_zh)) {
        ph.phase_name_zh = pdef.name_zh;
      }
      if ((pack.high_risk_phase_codes || []).includes(pdef.code) && ph.precision_tier !== "high_precision_key_window") {
        ph.precision_tier = "high_precision_key_window";
        showToast("已识别高危阶段，自动标为「★ 高危精标段」");
      } else if (pdef.code === "P99_other_surgical") {
        document.getElementById("l1PhaseName")?.focus();
        showToast("已选「P99 其他/特殊操作」，请在下方写明具体操作名称");
      }
      renderAll();
      scheduleSave();
    });
    codeGrid.appendChild(btn);
  }

  const curDef = state.phaseDefMap[ph.standard_phase_code];
  document.getElementById("l1PhaseDefHint").textContent = curDef
    ? `阶段说明：${curDef.definition_zh}`
    : "这里填什么：按粗看印象点选最贴合的阶段（支持跳步与重复；未列举操作选「P99 其他/特殊操作」；镜头体外选「P0 体外/隐私」）。";

  // Text inputs
  const nameIn = document.getElementById("l1PhaseName");
  if (nameIn && document.activeElement !== nameIn) nameIn.value = ph.phase_name_zh || "";
  const pearlIn = document.getElementById("l1ClinicalPearl");
  if (pearlIn && document.activeElement !== pearlIn) pearlIn.value = ph.clinical_pearl_zh || "";

  // Clinical Safety & Experience
  document.getElementById("l1SafetyCheckLabel").textContent = `③ ${pack.safety_check_label_zh || "关键安全视野是否达成"}`;
  const safetySel = document.getElementById("l1SafetyCheck");
  if (safetySel && !safetySel.options.length && state.packsData?.safety_check_options) {
    fillSelect("l1SafetyCheck", state.packsData.safety_check_options, "code", "label_zh");
  }
  if (safetySel) safetySel.value = ph.safety_check_status || "not_applicable";

  ph.exposed_landmarks = ph.exposed_landmarks || [];
  ph.risk_structures = ph.risk_structures || [];
  ph.anatomy = ph.anatomy || [];
  ph.instruments = ph.instruments || [];

  renderSlotChips("landmarkChips", pack.landmark_pool || [], [], ph.exposed_landmarks, (val) => {
    pushUndo();
    toggleArrayItem(ph.exposed_landmarks, val);
    renderL1Panel();
    scheduleSave();
  });
  renderSlotChips("riskChips", pack.risk_structure_pool || [], [], ph.risk_structures, (val) => {
    pushUndo();
    toggleArrayItem(ph.risk_structures, val);
    renderL1Panel();
    scheduleSave();
  }, "risk-chip");
  renderSlotChips("anatomyChips", pack.anatomy_pool || [], curDef?.recommended_anatomy || [], ph.anatomy, (val) => {
    pushUndo();
    toggleArrayItem(ph.anatomy, val);
    renderL1Panel();
    timeline?.render(state);
    scheduleSave();
  });
  renderSlotChips("instrumentChips", pack.instrument_pool || [], curDef?.recommended_instruments || [], ph.instruments, (val) => {
    pushUndo();
    toggleArrayItem(ph.instruments, val);
    renderL1Panel();
    timeline?.render(state);
    scheduleSave();
  });
}

function isPhaseHighRisk(p) {
  if (!p || p.is_non_surgical) return false;
  if (p.precision_tier === "high_precision_key_window") return true;
  const hrCodes = getCurrentPack()?.high_risk_phase_codes || [];
  return !!(p.standard_phase_code && hrCodes.includes(p.standard_phase_code) && p.precision_tier !== "routine_segment_explicit");
}

function renderL2Panel() {
  normalizeLegacyL2Events();
  const evs = state.annotation.key_events || [];
  const phases = state.annotation.phases || [];
  const pack = getCurrentPack();
  const packEvents = pack.key_events || [];
  const presets = pack.l2_quick_presets || [];

  const confirmedTitle = (guidedHost && state.annotation?.l0_metadata?.procedure_name_zh) || pack.short_zh;
  document.getElementById("l2ProcedureName").textContent = confirmedTitle;

  // 1. Render L1 -> L2 Phase Locator List!
  const onlyHr = !!document.getElementById("chkL2OnlyHighRisk")?.checked;
  const navList = document.getElementById("l2PhaseNavList");
  navList.innerHTML = "";
  const shownPhases = phases.filter((p) => !p.is_non_surgical && (!onlyHr || isPhaseHighRisk(p)));
  if (!shownPhases.length) {
    navList.innerHTML = `<div class="muted-text sm-text">${onlyHr ? "当前无高危精标段，可取消勾选查看全部阶段并用右侧 ★ 标记重点段。" : "请先在第一步划分 L1 阶段。"}</div>`;
  } else {
    for (const p of shownPhases) {
      const def = state.phaseDefMap[p.standard_phase_code];
      const isHr = isPhaseHighRisk(p);
      const cnt = evs.filter((e) => e.linked_phase_id === p.id || (e.sec >= p.start_sec - 0.1 && e.sec <= p.end_sec + 0.1)).length;
      const row = document.createElement("div");
      row.className = "context-nav-item" + (state.l2FocusPhaseId === p.id ? " active" : "") + (isHr ? " high-risk" : "");
      row.setAttribute("role", "button");
      row.tabIndex = 0;
      row.innerHTML = `
        <span class="context-nav-left">
          <span class="phase-dot" style="background:${def ? def.color : "#94a3b8"}"></span>
          <span class="context-nav-name">${getPhaseDisplayName(p)}</span>
        </span>
        <span class="context-nav-right">
          <span class="context-nav-meta mono">${formatHms(p.start_sec)} · ${cnt} 点</span>
          <button type="button" class="star-toggle-btn${isHr ? " active" : ""}" title="${isHr ? "取消高危精标标记" : "标为高危精标段（便于 L2/L3 聚焦）"}" aria-label="切换高危精标段">${isHr ? "★" : "☆"}</button>
        </span>
      `;
      row.querySelector(".star-toggle-btn").addEventListener("click", (e) => {
        e.stopPropagation();
        pushUndo();
        p.precision_tier = isHr ? "routine_segment_explicit" : "high_precision_key_window";
        renderL2Panel();
        timeline?.render(state);
        scheduleSave();
      });
      const focusThisPhase = () => {
        state.l2FocusPhaseId = p.id;
        state.selectedPhaseId = p.id;
        seekGlobal(p.start_sec, false);
        timeline?.focusWindow(p.start_sec, p.end_sec, 0.12);
        renderL2Panel();
        timeline?.render(state);
      };
      row.addEventListener("click", focusThisPhase);
      row.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          focusThisPhase();
        }
      });
      navList.appendChild(row);
    }
  }

  // 2. Populate structured attribute selects once
  const l2Ont = state.packsData?.l2_attribute_ontology || {};
  const mSel = document.getElementById("l2EditMethod");
  if (mSel && !mSel.options.length && l2Ont.methods) {
    fillSelect("l2EditMethod", l2Ont.methods, "code", "label_zh");
    fillSelect("l2EditSideRole", l2Ont.side_roles || [], "code", "label_zh");
    fillSelect("l2EditResult", l2Ont.results || [], "code", "label_zh");
    fillSelect("l2EditEvidence", l2Ont.evidences || [], "code", "label_zh");
    fillSelect("l2EditIaeGrade", l2Ont.iae_grades || [], "code", "label_zh");
    fillSelect("l2EditIaeCategory", l2Ont.iae_categories || [], "code", "label_zh");
  }

  // 3. Per-pack 10 clinical quick preset buttons + 14 universal buttons
  const quickGrid = document.getElementById("l2QuickGrid");
  const univGrid = document.getElementById("l2UniversalGrid");
  if (quickGrid.dataset.packId !== pack.pack_id) {
    quickGrid.dataset.packId = pack.pack_id;
    quickGrid.innerHTML = "";
    for (const pr of presets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "l2-quick-btn";
      btn.style.setProperty("--ev-color", pr.color || "#4b6b8a");
      btn.title = pr.hint || "";
      btn.innerHTML = `<div class="l2-quick-top"><span>${pr.label_zh}</span>${pr.shortcut ? `<kbd>${pr.shortcut}</kbd>` : ""}</div>`;
      btn.addEventListener("click", () => dropKeyEvent(pr.type_id, pr));
      quickGrid.appendChild(btn);
    }
    if (univGrid) {
      univGrid.innerHTML = "";
      for (const def of packEvents) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "l2-quick-btn";
        btn.style.setProperty("--ev-color", def.color);
        btn.title = def.hint || "";
        btn.innerHTML = `<div class="l2-quick-top"><span>${def.label_zh}</span></div>`;
        btn.addEventListener("click", () => dropKeyEvent(def.id, null));
        univGrid.appendChild(btn);
      }
    }
    const typeSelect = document.getElementById("l2EditType");
    typeSelect.innerHTML = "";
    const groups = new Map();
    for (const def of packEvents) {
      const g = def.group_zh || "其他";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(def);
    }
    for (const [gName, items] of groups.entries()) {
      const og = document.createElement("optgroup");
      og.label = gName;
      for (const def of items) {
        const opt = document.createElement("option");
        opt.value = def.id;
        opt.textContent = def.label_zh;
        og.appendChild(opt);
      }
      typeSelect.appendChild(og);
    }
  }

  // 4. Selected L2 Editor Card (Streamlined & Context-Aware: zero irrelevant fields!)
  const editorCard = document.getElementById("l2EditorCard");
  const sel = evs.find((e) => e.id === state.selectedEventId);
  if (sel) {
    editorCard.classList.remove("hidden");
    const def = state.eventDefMap[sel.type_id] || { label_zh: sel.label_zh };
    const titleEl = document.getElementById("l2EditTitle");
    if (titleEl) titleEl.textContent = sel.preset_label_zh || def.label_zh || "已选关键点";
    const owner = phases.find((p) => p.id === sel.linked_phase_id) || getPhaseAtTime(sel.sec);
    document.getElementById("l2LinkedPhaseBadge").textContent = owner
      ? `归属：${getPhaseDisplayName(owner)}`
      : "";
    const hmsEl = document.getElementById("l2EditHms");
    if (hmsEl) hmsEl.textContent = formatHms(sel.sec, true);
    document.getElementById("l2EditType").value = sel.type_id;
    document.getElementById("l2EditSec").value = sel.sec;
    const tIn = document.getElementById("l2EditTarget");
    if (document.activeElement !== tIn) tIn.value = sel.target_zh || "";
    const nIn = document.getElementById("l2EditNote");
    if (document.activeElement !== nIn) nIn.value = sel.note_zh || "";
    const epIn = document.getElementById("l2EditEpisodeId");
    if (epIn && document.activeElement !== epIn) epIn.value = sel.episode_id || "";
    const cIn = document.getElementById("l2EditCount");
    if (cIn && document.activeElement !== cIn) cIn.value = String(sel.count || 1);
    if (mSel) mSel.value = sel.method || "unspecified";
    document.getElementById("l2EditSideRole").value = sel.side_role || "na";
    document.getElementById("l2EditResult").value = sel.result || "achieved_pass";
    document.getElementById("l2EditEvidence").value = sel.evidence || "direct_visible";
    document.getElementById("l2EditAlsoDetached").checked = (sel.secondary_outcomes || []).includes("specimen_detached");
    const cvs = sel.cvs_criteria || { c1: false, c2: false, c3: false };
    const c1El = document.getElementById("l2EditCvsC1");
    if (c1El) c1El.checked = !!cvs.c1;
    const c2El = document.getElementById("l2EditCvsC2");
    if (c2El) c2El.checked = !!cvs.c2;
    const c3El = document.getElementById("l2EditCvsC3");
    if (c3El) c3El.checked = !!cvs.c3;
    const iaeGradeEl = document.getElementById("l2EditIaeGrade");
    if (iaeGradeEl) iaeGradeEl.value = sel.iae_grade || "unspecified";
    const iaeCatEl = document.getElementById("l2EditIaeCategory");
    if (iaeCatEl) iaeCatEl.value = sel.iae_category || (sel.type_id === "bleeding_onset" ? "bleeding" : "unspecified");

    // Show ONLY the contextual row(s) that actually matter for this event type!
    const t = sel.type_id;
    const isLcPack = pack.pack_id === "hospital_lc" || pack.pack_id === "lc_lcbde";
    const showMethodCount = [
      "structure_secured", "structure_transected", "stapler_fired",
      "closure_completed", "anastomosis_completed", "device_positioned",
    ].includes(t);
    const showResult = [
      "specimen_status_changed", "verification_result", "safety_checkpoint", "occlusion_changed",
    ].includes(t);
    const showCvs = t === "safety_checkpoint" && isLcPack;
    const showIae = ["bleeding_onset", "adverse_event_detected"].includes(t);
    const showEpisode = [
      "bleeding_onset", "adverse_event_detected", "incident_controlled", "occlusion_changed",
    ].includes(t);
    const showAlsoDetached = ["structure_transected", "stapler_fired"].includes(t);

    document.getElementById("l2CtxMethodCount")?.classList.toggle("hidden", !showMethodCount);
    document.getElementById("l2CtxResult")?.classList.toggle("hidden", !showResult);
    document.getElementById("l2CtxCvs")?.classList.toggle("hidden", !showCvs);
    document.getElementById("l2CtxIae")?.classList.toggle("hidden", !showIae);
    document.getElementById("l2CtxEpisode")?.classList.toggle("hidden", !showEpisode);
    document.getElementById("l2AlsoDetachedRow")?.classList.toggle("hidden", !showAlsoDetached);

    const resLbl = document.getElementById("l2CtxResultLabel");
    if (resLbl) {
      resLbl.textContent = t === "specimen_status_changed"
        ? "标本当前状态（入袋 / 已取出）"
        : t === "occlusion_changed"
          ? "阻断状态（开始阻断 / 开放恢复）"
          : "安全确认 / 检查结果";
    }
  } else {
    editorCard.classList.add("hidden");
  }

  // 5. Event list (scoped to focused L1 phase if active, with quick "显示全片" toggle)
  const focusPh = state.l2FocusPhaseId ? phases.find((p) => p.id === state.l2FocusPhaseId) : null;
  const visibleEvs = focusPh
    ? evs.filter((e) => e.linked_phase_id === focusPh.id || (e.sec >= focusPh.start_sec - 0.1 && e.sec <= focusPh.end_sec + 0.1))
    : evs;
  document.getElementById("l2CountLabel").textContent = focusPh
    ? `本段 ${visibleEvs.length} 条 / 全片 ${evs.length} 条`
    : `${evs.length} 条`;
  document.getElementById("btnL2ShowAllEvents").classList.toggle("hidden", !focusPh);

  const listEl = document.getElementById("l2EventList");
  listEl.innerHTML = "";
  if (!visibleEvs.length) {
    listEl.innerHTML = `<div class="muted-text sm-text">${focusPh ? "本阶段暂未打点，播放并按 1–9/0 即可直接关联本阶段打点。" : "尚未打点，先点选上方 L1 阶段定位，再按 1–9/0 瞬间打点。"}</div>`;
    return;
  }
  for (const ev of visibleEvs) {
    const def = state.eventDefMap[ev.type_id] || { color: "#db2777", label_zh: ev.label_zh };
    const titleMain = ev.preset_label_zh || def.label_zh || ev.label_zh;
    const metaTags = [];
    if (ev.count && Number(ev.count) > 1) metaTags.push(`×${ev.count}`);
    if (ev.episode_id) metaTags.push(ev.episode_id);
    if (ev.evidence === "not_observable") metaTags.push("不可观察");
    if ((ev.secondary_outcomes || []).includes("specimen_detached")) metaTags.push("+离体");
    const row = document.createElement("div");
    row.className = "list-row" + (ev.id === state.selectedEventId ? " active" : "");
    row.innerHTML = `
      <span class="phase-dot" style="background:${def.color}"></span>
      <div class="list-row-main">
        <div class="list-row-title">${titleMain}${ev.target_zh ? " · " + ev.target_zh : ""}</div>
        <div class="list-row-sub">${[metaTags.join(" · "), ev.note_zh].filter(Boolean).join(" — ") || def.label_zh}</div>
      </div>
      <span class="mono sm-text muted-text">${formatHms(ev.sec, true)}</span>
    `;
    row.addEventListener("click", () => {
      state.selectedEventId = ev.id;
      seekGlobal(ev.sec, false);
      renderL2Panel();
      timeline?.render(state);
    });
    listEl.appendChild(row);
  }
}

function renderAll() {
  if (!state.meta || !state.annotation) return;
  renderStepperCounts();
  renderClipJumpBar();
  if (state.activeStage === "l1") renderL1Panel();
  else if (state.activeStage === "l2") renderL2Panel();
  else if (state.activeStage === "l3") l3.render();
  if (timeline) timeline.render(state);
  updateHudAndPlayhead(false);
}

/* ==================== Helpers & Thumbnail Polling ==================== */

function fillSelect(id, items, valKey, labelKey) {
  const sel = document.getElementById(id);
  if (!sel) return;
  sel.innerHTML = "";
  for (const it of items) {
    const opt = document.createElement("option");
    opt.value = it[valKey];
    opt.textContent = it[labelKey];
    sel.appendChild(opt);
  }
}

function toggleArrayItem(arr, item) {
  const idx = arr.indexOf(item);
  if (idx >= 0) arr.splice(idx, 1);
  else arr.push(item);
}

function bindCustomChipAdd(inputId, btnId, onAdd) {
  const input = document.getElementById(inputId);
  const btn = document.getElementById(btnId);
  if (!input || !btn) return;
  const submit = () => {
    const val = input.value.trim();
    if (!val) return;
    input.value = "";
    onAdd(val);
  };
  btn.addEventListener("click", submit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submit();
    }
  });
}

async function pollThumbnails(caseId) {
  clearTimeout(state.thumbPollTimer);
  const badge = document.getElementById("thumbProgressBadge");
  try {
    const res = await fetch(`/api/cases/${encodeURIComponent(caseId)}/thumbs`);
    const data = await res.json();
    if (state.caseId !== caseId) return;
    if (data.status === "ready") {
      badge.classList.add("hidden");
      state.thumbs = data.thumbs || data.thumbnails || [];
      if (timeline) timeline.render(state);
    } else {
      badge.classList.remove("hidden");
      badge.textContent = `预览图生成中 ${data.done || 0}/${data.total || "?"}...`;
      state.thumbPollTimer = setTimeout(() => pollThumbnails(caseId), 1400);
    }
  } catch (_) {
    badge.classList.add("hidden");
  }
}

async function triggerExport() {
  if (!guidedHost) await saveNow();
  showToast("正在生成 L1/L2/L3 关联评测标注包...", 3000);
  try {
    const res = guidedHost
      ? await guidedHost.exportBundle()
      : await fetch(`/api/cases/${encodeURIComponent(state.caseId)}/export`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(state.annotation),
        });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || "导出失败");
    const body = document.getElementById("exportResultBody");
    const fileItems = Array.isArray(data.files)
      ? data.files
      : Object.entries(data.download_urls || {}).map(([name, url]) => ({ name, url }));
    const links = fileItems
      .map((f) => {
        const dlName = f.download_name || f.name;
        return `<div class="export-file-row"><span>${dlName}</span><a href="${f.url}" download="${dlName}">下载</a></div>`;
      })
      .join("");
    const phaseCount = data.phase_count ?? data.summary?.phase_count ?? 0;
    const eventCount = data.key_event_count ?? data.summary?.key_event_count ?? 0;
    const l3Count = data.l3_action_count ?? data.summary?.l3_action_count ?? 0;
    const idLine = data.annotator_id
      ? `<div class="sm-text mt-4">专家账号 ID：<code>${data.annotator_id}</code>（已写入全部导出文件）</div>`
      : "";
    body.innerHTML = `
      <div class="sm-text">已保存至 <code>${data.export_dir}</code></div>
      ${idLine}
      <div class="sm-text muted-text mt-4">
        L1 阶段 ${phaseCount} 段 · L2 关键点 ${eventCount} 条 · L3 三元组 ${l3Count} 条
      </div>
      <div class="mt-8">${links}</div>
    `;
    document.getElementById("modalExport").classList.remove("hidden");
  } catch (err) {
    showToast(`导出失败：${err?.message || "请检查服务端日志"}`);
  }
}

/* ==================== Data Loading ==================== */

async function loadCase(caseId) {
  state.caseId = caseId;
  state.undoStack = [];
  state.redoStack = [];
  state.l2FocusPhaseId = null;
  l3.resetForCase();
  updateUndoButtons();

  const [metaRes, annRes] = await Promise.all([
    fetch(`/api/cases/${encodeURIComponent(caseId)}/meta`),
    fetch(`/api/cases/${encodeURIComponent(caseId)}/annotation`),
  ]);
  if (metaRes.status === 401 || annRes.status === 401) {
    location.replace(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
    return;
  }
  state.meta = await metaRes.json();
  state.annotation = await annRes.json();
  if (guidedHost) await guidedHost.prepare();
  state.thumbs = [];

  rebuildPackMaps();
  ensureValidSelection();

  state.currentClipIdx = 0;
  state.globalTime = 0;
  const firstClip = state.meta.videos[0];
  videoEl.src = `/api/cases/${encodeURIComponent(caseId)}/video/${encodeURIComponent(firstClip.video_id)}`;
  videoEl.load();

  setActiveStage(guidedHost ? "l2" : "l1", { skipProcedureGate: true });
  pollThumbnails(caseId);
}

/* ==================== Event Bindings ==================== */

function bindUiEvents() {
  document.getElementById("caseSelect").addEventListener("change", (e) => {
    if (guidedHost) guidedHost.switchCase(e.target.value);
    else loadCase(e.target.value);
  });

  // Top 3-stage Stepper buttons
  document.querySelectorAll("[data-stage-btn]").forEach((btn) => {
    btn.addEventListener("click", () => setActiveStage(btn.dataset.stageBtn));
  });

  // Step Footer Navigation Buttons
  document.getElementById("btnGoToL2").addEventListener("click", () => setActiveStage("l2"));
  document.getElementById("btnBackToL1").addEventListener("click", () => {
    if (guidedHost) guidedHost.openOverview();
    else setActiveStage("l1", { skipProcedureGate: true });
  });
  document.getElementById("btnGoToL3").addEventListener("click", finishL2);
  document.getElementById("btnBackToL2").addEventListener("click", () => setActiveStage("l2", { skipProcedureGate: true }));
  document.getElementById("btnExport").addEventListener("click", triggerExport);

  // Procedure Confirmation Gate (L1 -> L2, also accessible via "切换词表" / "修改术式")
  document.getElementById("btnSwitchPackInL1").addEventListener("click", () => openProcedureGateModal("l1"));
  document.getElementById("btnChangeProcedure").addEventListener("click", () => {
    if (guidedHost) guidedHost.openOverview();
    else openProcedureGateModal("l2");
  });
  document.getElementById("btnConfirmProcedureGate").addEventListener("click", confirmProcedureGateSelection);

  // Soft Low-Contrast Theme Toggle (synced with Guided L1 via localStorage "laparo_theme")
  const applyTheme = (mode) => {
    const isDark = mode === "soft-dark";
    document.body.classList.toggle("theme-soft-dark", isDark);
    const btn = document.getElementById("btnThemeToggle");
    if (btn) btn.textContent = isDark ? "☀ 浅灰" : "☾ 深灰";
    localStorage.setItem("laparo_theme", isDark ? "soft-dark" : "soft-light");
  };
  applyTheme(localStorage.getItem("laparo_theme") || (guidedHost ? "soft-dark" : "soft-light"));
  document.getElementById("btnThemeToggle")?.addEventListener("click", () => {
    const next = document.body.classList.contains("theme-soft-dark") ? "soft-light" : "soft-dark";
    applyTheme(next);
  });

  // Examples Modal & generic modal close
  document.getElementById("btnExamplesModal").addEventListener("click", () => {
    document.getElementById("modalExamples").classList.remove("hidden");
  });
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => document.getElementById(btn.dataset.close).classList.add("hidden"));
  });

  // Undo / Redo
  document.getElementById("btnUndo").addEventListener("click", doUndo);
  document.getElementById("btnRedo").addEventListener("click", doRedo);

  // Transport controls
  document.getElementById("btnPlayPause").addEventListener("click", togglePlayPause);
  document.getElementById("btnStepBack5").addEventListener("click", () => seekGlobal(state.globalTime - 5));
  document.getElementById("btnStepFwd5").addEventListener("click", () => seekGlobal(state.globalTime + 5));
  document.getElementById("btnStepBackFrame").addEventListener("click", () => { videoEl.pause(); seekGlobal(state.globalTime - 0.2, false); });
  document.getElementById("btnStepFwdFrame").addEventListener("click", () => { videoEl.pause(); seekGlobal(state.globalTime + 0.2, false); });
  document.querySelectorAll(".speed-btn").forEach((b) => {
    b.addEventListener("click", () => setPlaybackRate(Number(b.dataset.rate)));
  });
  document.querySelectorAll("[data-zoom]").forEach((b) => {
    b.addEventListener("click", () => {
      state.videoZoom = Number(b.dataset.zoom);
      document.getElementById("videoTransformWrap").style.transform = `scale(${state.videoZoom})`;
      document.querySelectorAll("[data-zoom]").forEach((x) => x.classList.toggle("active", Number(x.dataset.zoom) === state.videoZoom));
    });
  });

  // L1 Controls
  document.getElementById("btnSplitPhase").addEventListener("click", splitPhaseAtPlayhead);
  document.getElementById("btnMarkOutOfBody").addEventListener("click", markCurrentPhaseOutOfBody);
  document.getElementById("btnMergePrev").addEventListener("click", () => mergeSelectedPhase("prev"));
  document.getElementById("btnMergeNext").addEventListener("click", () => mergeSelectedPhase("next"));
  document.getElementById("btnJumpPhaseStart").addEventListener("click", () => { const p = getSelectedPhase(); if (p) seekGlobal(p.start_sec); });
  document.getElementById("btnJumpPhaseEnd").addEventListener("click", () => { const p = getSelectedPhase(); if (p) seekGlobal(Math.max(p.start_sec, p.end_sec - 0.2)); });
  document.getElementById("btnCopyPrevSlots").addEventListener("click", () => {
    const phases = state.annotation.phases;
    const idx = phases.findIndex((p) => p.id === state.selectedPhaseId);
    if (idx <= 0) return;
    pushUndo();
    const prev = phases[idx - 1];
    const cur = phases[idx];
    cur.anatomy = [...new Set([...(cur.anatomy || []), ...(prev.anatomy || [])])];
    cur.instruments = [...new Set([...(cur.instruments || []), ...(prev.instruments || [])])];
    renderAll();
    scheduleSave();
    showToast("已沿用上一段的解剖与器械");
  });

  document.querySelectorAll(".tier-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ph = getSelectedPhase();
      if (!ph) return;
      pushUndo();
      ph.precision_tier = btn.dataset.tier;
      renderL1Panel();
      timeline?.render(state);
      scheduleSave();
    });
  });

  document.getElementById("l1PhaseName").addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.phase_name_zh = e.target.value;
    timeline?.render(state);
    updateHudAndPlayhead(false);
    scheduleSave();
  });
  document.getElementById("l1SafetyCheck").addEventListener("change", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.safety_check_status = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1ClinicalPearl").addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.clinical_pearl_zh = e.target.value;
    scheduleSave();
  });
  bindCustomChipAdd("customLandmarkInput", "btnAddLandmark", (val) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.exposed_landmarks = ph.exposed_landmarks || [];
    if (!ph.exposed_landmarks.includes(val)) ph.exposed_landmarks.push(val);
    renderL1Panel();
    scheduleSave();
  });
  bindCustomChipAdd("customRiskInput", "btnAddRisk", (val) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.risk_structures = ph.risk_structures || [];
    if (!ph.risk_structures.includes(val)) ph.risk_structures.push(val);
    renderL1Panel();
    scheduleSave();
  });
  bindCustomChipAdd("customAnatomyInput", "btnAddAnatomy", (val) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    if (!ph.anatomy.includes(val)) ph.anatomy.push(val);
    renderL1Panel();
    scheduleSave();
  });
  bindCustomChipAdd("customInstrumentInput", "btnAddInstrument", (val) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    if (!ph.instruments.includes(val)) ph.instruments.push(val);
    renderL1Panel();
    scheduleSave();
  });

  // L2 Controls
  document.getElementById("chkL2OnlyHighRisk").addEventListener("change", () => renderL2Panel());
  document.getElementById("btnL2ShowAllEvents").addEventListener("click", () => {
    state.l2FocusPhaseId = null;
    timeline?.setZoom(1);
    renderL2Panel();
  });
  document.getElementById("l2EditType").addEventListener("change", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    const def = state.eventDefMap[e.target.value];
    sel.type_id = def.id;
    sel.label_zh = def.label_zh;
    sel.preset_label_zh = "";
    renderAll();
    scheduleSave();
  });
  document.getElementById("l2EditSec").addEventListener("change", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    sel.sec = Math.max(0, Math.min(state.meta.total_duration_sec, Number(e.target.value) || 0));
    sel.linked_phase_id = getPhaseAtTime(sel.sec)?.id || sel.linked_phase_id;
    state.annotation.key_events.sort((a, b) => a.sec - b.sec);
    renderAll();
    scheduleSave();
  });
  const nudgeL2Sec = (delta) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    sel.sec = Math.round(Math.max(0, Math.min(state.meta.total_duration_sec, sel.sec + delta)) * 10) / 10;
    sel.linked_phase_id = getPhaseAtTime(sel.sec)?.id || sel.linked_phase_id;
    state.annotation.key_events.sort((a, b) => a.sec - b.sec);
    seekGlobal(sel.sec, false);
    renderAll();
    scheduleSave();
  };
  document.getElementById("btnL2NudgeBack")?.addEventListener("click", () => nudgeL2Sec(-0.2));
  document.getElementById("btnL2NudgeFwd")?.addEventListener("click", () => nudgeL2Sec(0.2));
  document.getElementById("btnL2SetNow").addEventListener("click", () => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    sel.sec = Math.round(state.globalTime * 5) / 5;
    sel.linked_phase_id = getPhaseAtTime(sel.sec)?.id || sel.linked_phase_id;
    state.annotation.key_events.sort((a, b) => a.sec - b.sec);
    renderAll();
    scheduleSave();
  });
  const bindL2 = (id, prop, evType = "change", fn = (v) => v) => {
    document.getElementById(id)?.addEventListener(evType, (e) => {
      const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
      if (!sel) return;
      sel[prop] = fn(e.target.value);
      renderL2Panel();
      scheduleSave();
    });
  };
  bindL2("l2EditTarget", "target_zh", "input");
  bindL2("l2EditNote", "note_zh", "input");
  bindL2("l2EditMethod", "method");
  bindL2("l2EditSideRole", "side_role");
  bindL2("l2EditResult", "result");
  bindL2("l2EditEvidence", "evidence");
  bindL2("l2EditEpisodeId", "episode_id", "input", (v) => v.trim());
  bindL2("l2EditCount", "count", "change", (v) => Math.max(1, parseInt(v, 10) || 1));
  bindL2("l2EditIaeGrade", "iae_grade");
  bindL2("l2EditIaeCategory", "iae_category");
  for (const [elId, key] of [["l2EditCvsC1", "c1"], ["l2EditCvsC2", "c2"], ["l2EditCvsC3", "c3"]]) {
    document.getElementById(elId)?.addEventListener("change", (e) => {
      const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
      if (!sel) return;
      sel.cvs_criteria = { c1: false, c2: false, c3: false, ...(sel.cvs_criteria || {}), [key]: e.target.checked };
      renderL2Panel();
      scheduleSave();
    });
  }

  document.getElementById("btnL2PairEpisode").addEventListener("click", () => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    const ep = findLatestOpenEpisodeId(sel.type_id, sel.sec);
    if (!ep) { showToast("未找到在此之前尚未闭合的出血/阻断/异常记录"); return; }
    pushUndo();
    sel.episode_id = ep;
    renderL2Panel();
    scheduleSave();
    showToast(`已关联事件组：${ep}`);
  });
  document.getElementById("l2EditAlsoDetached").addEventListener("change", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    const list = new Set(sel.secondary_outcomes || []);
    if (e.target.checked) list.add("specimen_detached");
    else list.delete("specimen_detached");
    sel.secondary_outcomes = [...list];
    renderL2Panel();
    scheduleSave();
  });
  document.getElementById("btnDeleteL2").addEventListener("click", () => {
    if (!state.selectedEventId) return;
    pushUndo();
    state.annotation.key_events = state.annotation.key_events.filter((x) => x.id !== state.selectedEventId);
    state.selectedEventId = null;
    renderAll();
    scheduleSave();
    showToast("已删除关键点");
  });

  // Timeline Zoom Controls
  const zoomSlider = document.getElementById("zoomSlider");
  zoomSlider.addEventListener("input", () => timeline.setZoom(Number(zoomSlider.value)));
  document.getElementById("btnZoomFit").addEventListener("click", () => timeline.setZoom(1));
  document.getElementById("btnZoomIn").addEventListener("click", () => timeline.setZoom(timeline.zoom * 1.6));
  document.getElementById("btnZoomOut").addEventListener("click", () => timeline.setZoom(timeline.zoom / 1.6));

  // Stage-Scoped Clean Keyboard Shortcuts
  window.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;

    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (e.shiftKey) doRedo();
      else doUndo();
      return;
    }
    if (e.code === "Space") { e.preventDefault(); togglePlayPause(); return; }
    if (e.key === "ArrowLeft") { e.preventDefault(); videoEl.pause(); seekGlobal(state.globalTime - (e.shiftKey ? 5 : 0.2), false); return; }
    if (e.key === "ArrowRight") { e.preventDefault(); videoEl.pause(); seekGlobal(state.globalTime + (e.shiftKey ? 5 : 0.2), false); return; }
    if (e.key.toLowerCase() === "j") { e.preventDefault(); seekGlobal(state.globalTime - 5); return; }
    if (e.key.toLowerCase() === "l") { e.preventDefault(); seekGlobal(state.globalTime + 5); return; }

    // L1-only shortcuts
    if (state.activeStage === "l1") {
      if (e.key.toLowerCase() === "k") { e.preventDefault(); splitPhaseAtPlayhead(); }
      else if (e.key.toLowerCase() === "o") { e.preventDefault(); markCurrentPhaseOutOfBody(); }
    }
    // L2-only shortcuts (1-9, 0 trigger active pack's 10 clinical high-frequency presets)
    else if (state.activeStage === "l2" && /^[0-9]$/.test(e.key)) {
      const preset = (getCurrentPack()?.l2_quick_presets || []).find((pr) => pr.shortcut === e.key);
      if (preset) {
        e.preventDefault();
        dropKeyEvent(preset.type_id, preset);
      }
    }
    // L3-only shortcuts
    else if (state.activeStage === "l3") {
      if (l3.onKey(e)) e.preventDefault();
    }
  });
}

/* ==================== Video Element Wiring & Bootstrap ==================== */

function bindVideoEvents() {
  videoEl.addEventListener("loadedmetadata", () => {
    videoEl.playbackRate = state.playbackRate;
    if (pendingSeek) {
      const { localSec, play } = pendingSeek;
      pendingSeek = null;
      videoEl.currentTime = Math.min(videoEl.duration || localSec, localSec);
      if (play) videoEl.play().catch(() => {});
    }
  });
  videoEl.addEventListener("timeupdate", () => {
    if (!state.meta) return;
    const clip = state.meta.videos[state.currentClipIdx];
    if (!clip) return;
    state.globalTime = Math.min(state.meta.total_duration_sec, clip.global_start_sec + videoEl.currentTime);
    updateHudAndPlayhead(!videoEl.paused);
  });
  videoEl.addEventListener("play", () => { document.getElementById("btnPlayPause").textContent = "❚❚ 暂停"; });
  videoEl.addEventListener("pause", () => { document.getElementById("btnPlayPause").textContent = "▶ 播放"; });
  videoEl.addEventListener("ended", () => {
    if (!state.meta) return;
    if (state.currentClipIdx + 1 < state.meta.videos.length) {
      const next = state.meta.videos[state.currentClipIdx + 1];
      seekGlobal(next.global_start_sec + 0.02, true);
    }
  });
}

async function bootstrap() {
  videoEl = document.getElementById("videoPlayer");
  bindVideoEvents();
  l3 = createL3Panel({
    state, seekGlobal, pushUndo, renderAll, scheduleSave, showToast, uid,
    getPhaseAtTime, getCurrentPack,
    getTimeline: () => timeline,
  });

  timeline = new SurgicalTimeline({
    minWidth: guidedHost ? 1 : 600,
    onSeek: (sec) => seekGlobal(sec),
    onZoomChange: (z) => {
      document.getElementById("zoomSlider").value = String(z);
      document.getElementById("zoomLabel").textContent = `${z.toFixed(1)}×`;
    },
    onRequestRender: () => {
      if (state.meta && state.annotation) timeline.render(state);
    },
    onSelectPhase: (phaseId, jumpToStart) => {
      const ph = (state.annotation.phases || []).find((p) => p.id === phaseId);
      if (!ph) return;
      state.selectedPhaseId = phaseId;
      if (state.activeStage === "l1") {
        if (jumpToStart) seekGlobal(ph.start_sec);
        renderL1Panel();
      } else if (state.activeStage === "l2") {
        state.l2FocusPhaseId = ph.id;
        seekGlobal(ph.start_sec, false);
        timeline.focusWindow(ph.start_sec, ph.end_sec, 0.12);
        renderL2Panel();
      } else if (state.activeStage === "l3") {
        l3.focusPhase(ph);
      }
      timeline.render(state);
    },
    onBoundaryDragStart: () => {
      if (state.activeStage !== "l1") return;
      pushUndo();
    },
    onBoundaryDragMove: (leftIdx, rightIdx, sec) => {
      if (state.activeStage !== "l1") return;
      const phases = state.annotation.phases;
      const left = phases[leftIdx];
      const right = phases[rightIdx];
      const clamped = Math.max(left.start_sec + 1.0, Math.min(right.end_sec - 1.0, sec));
      left.end_sec = clamped;
      right.start_sec = clamped;
      seekGlobal(clamped, false);
      renderL1Panel();
      timeline.render(state);
    },
    onBoundaryDragEnd: () => {
      if (state.activeStage !== "l1") return;
      scheduleSave();
    },
    onSelectEvent: (evId) => {
      const ev = (state.annotation.key_events || []).find((x) => x.id === evId);
      if (!ev) return;
      state.selectedEventId = evId;
      if (state.activeStage === "l2") {
        seekGlobal(ev.sec, false);
        renderL2Panel();
      } else if (state.activeStage === "l3") {
        l3.focusEvent(ev);
      }
      timeline.render(state);
    },
    onSelectL3: (actId) => {
      if (state.activeStage === "l3") l3.load(actId);
    },
    describeL3: (act) => l3.describe(act),
  });

  const [packsRes, casesRes] = await Promise.all([
    fetch(guidedHost ? "/api/studio/packs" : "/api/packs"),
    fetch("/api/cases"),
  ]);
  if (packsRes.status === 401 || casesRes.status === 401) {
    location.replace(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
    return;
  }
  state.packsData = await packsRes.json();
  const casesJson = await casesRes.json();
  state.cases = casesJson.cases || [];

  const caseSel = document.getElementById("caseSelect");
  caseSel.innerHTML = "";
  for (const c of state.cases) {
    const opt = document.createElement("option");
    opt.value = c.case_id;
    opt.textContent = `${c.display_name} (${c.video_count}段)`;
    caseSel.appendChild(opt);
  }

  l3.init();
  bindUiEvents();

  if (state.cases.length > 0) {
    const first = guidedHost ? guidedHost.initialCase() : state.cases[0].case_id;
    caseSel.value = first;
    await loadCase(first);
    guidedHost?.ready();
  } else {
    showToast("未在 data/ 目录发现任何 .mp4 视频病例", 5000);
  }
}

async function startApp() {
  if (location.pathname === "/fine") {
    const { createFineHost } = await import("/static/fine.mjs");
    guidedHost = createFineHost({
      state,
      getVideoEl: () => videoEl,
      setActiveStage,
      seekGlobal,
      rebuildPackMaps,
    });
    bootstrap().catch(guidedHost.failBoot);
  } else {
    bootstrap();
  }
}

if (document.readyState === "loading") {
  window.addEventListener("DOMContentLoaded", startApp);
} else {
  startApp();
}
