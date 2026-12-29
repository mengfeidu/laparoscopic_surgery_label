import { SurgicalTimeline, formatHms, formatShortDur } from "/static/timeline.js";

const L0_MODULE_PRESETS = [
  "腹腔镜胆囊切除 (LC)",
  "胆总管探查 (LCBDE)",
  "胆道镜取石",
  "T管引流与胆总管缝合",
  "胆总管一期缝合",
  "粘连松解",
  "腹腔镜胃癌根治",
  "腹腔镜结直肠癌切除",
  "消化道重建吻合",
];

const state = {
  packsData: null,
  cases: [],
  caseId: null,
  meta: null,
  annotation: null,
  thumbs: [],
  nsCandidates: [],
  phaseDefMap: {},
  eventDefMap: {},

  // Playback state
  globalTime: 0,
  currentClipIdx: 0,
  playbackRate: 1,
  isPlaying: false,
  pendingSeekLocal: null,
  pendingAutoPlay: false,
  videoZoom: 1,

  // Selection state
  selectedPhaseId: null,
  selectedEventId: null,
  selectedL3Id: null,
  l3DraftStart: null,
  l3DraftEnd: null,

  // UI complexity & progressive disclosure
  uiMode: "simple", // "simple" (default low-friction) | "full"
  expandedChipGroups: {},

  // History & autosave
  undoStack: [],
  redoStack: [],
  saveTimer: null,
  thumbPollTimer: null,
};

const videoEl = document.getElementById("videoPlayer");
let timeline = null;
// The guided entry point shares this editor. Only navigation and persistence differ.
let guidedHost = null;

function uid(prefix) {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
}

function showToast(msg, ms = 2200) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), ms);
}

function cloneAnnotation() {
  return JSON.parse(JSON.stringify(state.annotation));
}

function pushUndo() {
  if (!state.annotation) return;
  state.undoStack.push(cloneAnnotation());
  if (state.undoStack.length > 50) state.undoStack.shift();
  state.redoStack = [];
  updateUndoButtons();
}

function updateUndoButtons() {
  document.getElementById("btnUndo").disabled = state.undoStack.length === 0;
  document.getElementById("btnRedo").disabled = state.redoStack.length === 0;
}

function doUndo() {
  if (!state.undoStack.length) return;
  state.redoStack.push(cloneAnnotation());
  state.annotation = state.undoStack.pop();
  updateUndoButtons();
  guidedHost?.syncTemplate();
  ensureValidSelection();
  renderAll();
  scheduleSave();
  showToast("已撤销上一步操作");
}

function doRedo() {
  if (!state.redoStack.length) return;
  state.undoStack.push(cloneAnnotation());
  state.annotation = state.redoStack.pop();
  updateUndoButtons();
  guidedHost?.syncTemplate();
  ensureValidSelection();
  renderAll();
  scheduleSave();
  showToast("已重做操作");
}

function scheduleSave() {
  if (guidedHost) return guidedHost.scheduleSave();
  const statusEl = document.getElementById("saveStatus");
  statusEl.textContent = "保存中...";
  clearTimeout(state.saveTimer);
  try {
    localStorage.setItem(`laparolabel_${state.caseId}`, JSON.stringify(state.annotation));
  } catch (_) {}
  state.saveTimer = setTimeout(async () => {
    try {
      const res = await fetch(`/api/cases/${encodeURIComponent(state.caseId)}/annotation`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(state.annotation),
      });
      const data = await res.json();
      if (data.ok) {
        const t = (data.updated_at || "").split("T")[1] || "";
        statusEl.textContent = `已自动保存 ${t}`;
      } else {
        statusEl.textContent = "保存失败";
      }
    } catch (err) {
      statusEl.textContent = "离线缓存已保留";
    }
  }, 550);
}

function getCurrentPack() {
  const pid = state.annotation?.pack_id || state.packsData.default_pack_id;
  return state.packsData.packs[pid] || state.packsData.packs[state.packsData.default_pack_id];
}

function rebuildPackMaps() {
  const pack = getCurrentPack();
  state.phaseDefMap = {};
  for (const p of pack.phases) state.phaseDefMap[p.code] = p;
  state.eventDefMap = {};
  for (const ev of pack.key_events || []) state.eventDefMap[ev.id] = ev;
  // Also index events from all packs so previously tagged events still resolve colors cleanly
  for (const pk of Object.values(state.packsData.packs)) {
    for (const ev of pk.key_events || []) {
      if (!state.eventDefMap[ev.id]) state.eventDefMap[ev.id] = ev;
    }
  }
  // Force rebuild of L2 quick grid & reorder L3 target groups on pack change
  const qg = document.getElementById("l2QuickGrid");
  if (qg) qg.dataset.packId = "";
  populateL3TargetSelects();
}

/* ==================== Virtual Seamless Multi-Clip Player ==================== */

function findClipForGlobalTime(gSec) {
  const videos = state.meta.videos;
  const clamped = Math.max(0, Math.min(state.meta.total_duration_sec, gSec));
  for (let i = 0; i < videos.length; i++) {
    if (clamped < videos[i].global_end_sec - 1e-4 || i === videos.length - 1) {
      return {
        clipIdx: i,
        clip: videos[i],
        localSec: Math.max(0, Math.min(videos[i].duration_sec, clamped - videos[i].global_start_sec)),
      };
    }
  }
  return { clipIdx: 0, clip: videos[0], localSec: 0 };
}

function seekGlobal(gSec, keepPlayState = true) {
  if (!state.meta) return;
  const clamped = Math.max(0, Math.min(state.meta.total_duration_sec, gSec));
  const { clipIdx, clip, localSec } = findClipForGlobalTime(clamped);
  const wasPlaying = keepPlayState && !videoEl.paused;

  state.globalTime = clamped;
  updateHudAndPlayhead(false);

  if (clipIdx !== state.currentClipIdx || !videoEl.src.includes(`/video/${clip.video_id}`)) {
    state.currentClipIdx = clipIdx;
    state.pendingSeekLocal = localSec;
    state.pendingAutoPlay = wasPlaying;
    videoEl.src = `/api/cases/${encodeURIComponent(state.caseId)}/video/${encodeURIComponent(clip.video_id)}`;
    videoEl.load();
    renderClipJumpBar();
  } else if (videoEl.readyState >= 1) {
    videoEl.currentTime = localSec;
  } else {
    state.pendingSeekLocal = localSec;
  }

  // Highlight phase under playhead automatically when scrubbing if not actively editing text
  const ph = getPhaseAtTime(clamped);
  if (ph && ph.id !== state.selectedPhaseId && document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
    state.selectedPhaseId = ph.id;
    renderL1Panel();
    timeline.render(state);
  }
}

function togglePlayPause() {
  if (!state.meta) return;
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

function updateHudAndPlayhead(autoFollow = true) {
  if (!state.meta) return;
  const clip = state.meta.videos[state.currentClipIdx] || state.meta.videos[0];
  const localSec = Math.max(0, state.globalTime - clip.global_start_sec);
  document.getElementById("hudClip").textContent = clip.video_id;
  document.getElementById("hudLocalTime").textContent = formatHms(localSec, true);
  document.getElementById("hudGlobalTime").textContent = formatHms(state.globalTime, true);

  const ph = getPhaseAtTime(state.globalTime);
  const hudPhase = document.getElementById("hudCurrentPhase");
  if (ph) {
    const def = state.phaseDefMap[ph.standard_phase_code];
    hudPhase.textContent = ph.phase_name_zh || (def ? def.name_zh : "未分类阶段");
    hudPhase.style.borderColor = def ? def.color : "rgba(148,163,184,0.3)";
  } else {
    hudPhase.textContent = "—";
  }

  if (timeline) {
    timeline.updatePlayhead(state.globalTime, autoFollow);
  }
}

function setupVideoEvents() {
  videoEl.addEventListener("loadedmetadata", () => {
    videoEl.playbackRate = state.playbackRate;
    if (state.pendingSeekLocal !== null) {
      videoEl.currentTime = Math.min(state.pendingSeekLocal, Math.max(0, videoEl.duration - 0.05));
      state.pendingSeekLocal = null;
    }
    if (state.pendingAutoPlay) {
      state.pendingAutoPlay = false;
      videoEl.play().catch(() => {});
    }
  });

  videoEl.addEventListener("timeupdate", () => {
    if (!state.meta || state.pendingSeekLocal !== null) return;
    const clip = state.meta.videos[state.currentClipIdx];
    if (!clip) return;
    state.globalTime = clip.global_start_sec + videoEl.currentTime;
    updateHudAndPlayhead(!videoEl.paused);
  });

  videoEl.addEventListener("play", () => {
    state.isPlaying = true;
    document.getElementById("btnPlayPause").textContent = "❚❚ 暂停";
  });

  videoEl.addEventListener("pause", () => {
    state.isPlaying = false;
    document.getElementById("btnPlayPause").textContent = "▶ 播放";
  });

  videoEl.addEventListener("ended", () => {
    if (!state.meta) return;
    if (state.currentClipIdx + 1 < state.meta.videos.length) {
      const nextClip = state.meta.videos[state.currentClipIdx + 1];
      state.currentClipIdx += 1;
      state.pendingSeekLocal = 0;
      state.pendingAutoPlay = true;
      videoEl.src = `/api/cases/${encodeURIComponent(state.caseId)}/video/${encodeURIComponent(nextClip.video_id)}`;
      videoEl.load();
      renderClipJumpBar();
      showToast(`无缝切换至 ${nextClip.video_id}`);
    }
  });
}

/* ==================== Phase Operations (L1) ==================== */

function getPhaseAtTime(gSec) {
  const phases = state.annotation?.phases || [];
  return phases.find((p) => gSec >= p.start_sec - 1e-4 && gSec <= p.end_sec + 1e-4) || phases[0] || null;
}

function getSelectedPhase() {
  return (state.annotation?.phases || []).find((p) => p.id === state.selectedPhaseId) || null;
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
  const acts = state.annotation?.l3_actions || [];
  if (state.selectedL3Id && !acts.some((a) => a.id === state.selectedL3Id)) {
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
  switchInspectorTab("l1");
  renderAll();
  scheduleSave();
  showToast(`已在 ${formatHms(t)} 切分出新阶段，请在右侧点选阶段类别`);
}

function mergeSelectedPhase(direction) {
  const phases = state.annotation.phases;
  const idx = phases.findIndex((p) => p.id === state.selectedPhaseId);
  if (idx === -1) return;
  const targetIdx = direction === "prev" ? idx - 1 : idx + 1;
  if (targetIdx < 0 || targetIdx >= phases.length) {
    showToast("没有可合并的相邻阶段");
    return;
  }
  pushUndo();
  const keepIdx = Math.min(idx, targetIdx);
  const dropIdx = Math.max(idx, targetIdx);
  phases[keepIdx].end_sec = phases[dropIdx].end_sec;
  phases.splice(dropIdx, 1);
  state.selectedPhaseId = phases[keepIdx].id;
  renderAll();
  scheduleSave();
  showToast("已合并相邻阶段");
}

function markCurrentPhaseOutOfBody() {
  const ph = getSelectedPhase() || getPhaseAtTime(state.globalTime);
  if (!ph) return;
  pushUndo();
  ph.standard_phase_code = "P0_out_of_body";
  ph.phase_name_zh = "镜头拔出体外 / 非有效术野";
  ph.is_non_surgical = true;
  ph.anatomy = ["非腹腔术野"];
  ph.instruments = ["腹腔镜镜头"];
  ph.findings = ["镜头拔出体外"];
  state.selectedPhaseId = ph.id;
  renderAll();
  scheduleSave();
  showToast("已标记为 P0 体外/非术野（评测自动排除）");
}

function applyNonSurgicalInterval(startSec, endSec, reason) {
  const s = Math.max(0, Math.round(startSec * 5) / 5);
  const e = Math.min(state.meta.total_duration_sec, Math.round(endSec * 5) / 5);
  if (e - s < 2.0) return;

  const next = [];
  for (const ph of state.annotation.phases) {
    if (ph.end_sec <= s + 0.2 || ph.start_sec >= e - 0.2) {
      next.push(ph);
      continue;
    }
    if (ph.start_sec < s - 0.5) {
      next.push({ ...JSON.parse(JSON.stringify(ph)), id: uid("ph"), end_sec: s });
    }
    if (ph.end_sec > e + 0.5) {
      next.push({ ...JSON.parse(JSON.stringify(ph)), id: uid("ph"), start_sec: e });
    }
  }
  next.push({
    id: uid("ph"),
    start_sec: s,
    end_sec: e,
    standard_phase_code: "P0_out_of_body",
    phase_name_zh: reason || "镜头体外 / 非有效术野",
    step_intent: "",
    anatomy: ["非腹腔术野"],
    instruments: ["腹腔镜镜头"],
    findings: [reason || "镜头拔出体外"],
    note_zh: "由无偏像素统计初筛并经医生确认",
    hallucination_traps: ["此时段镜头在体外或无手术操作，严禁捏造腹腔内动作"],
    is_non_surgical: true,
  });
  next.sort((a, b) => a.start_sec - b.start_sec);
  // Stitch tiny floating gaps
  for (let i = 0; i < next.length - 1; i++) {
    next[i].end_sec = next[i + 1].start_sec;
  }
  if (next.length) {
    next[0].start_sec = 0;
    next[next.length - 1].end_sec = round3(state.meta.total_duration_sec);
  }
  state.annotation.phases = next;
}

function round3(v) {
  return Math.round(v * 1000) / 1000;
}

/* ==================== L2 Key Events ==================== */

function dropKeyEvent(typeId) {
  const packEvents = getCurrentPack().key_events || [];
  const def = state.eventDefMap[typeId] || packEvents[0];
  if (!def) return;
  pushUndo();
  const ev = {
    id: uid("ev"),
    sec: Math.round(state.globalTime * 5) / 5,
    type_id: def.id,
    label_zh: def.label_zh,
    target_zh: "",
    note_zh: "",
  };
  state.annotation.key_events.push(ev);
  state.annotation.key_events.sort((a, b) => a.sec - b.sec);
  state.selectedEventId = ev.id;
  renderAll();
  scheduleSave();
  showToast(`已打点：${def.label_zh} @ ${formatHms(ev.sec, true)}`);
}

/* ==================== Rendering UI ==================== */

function switchInspectorTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab${tabId.toUpperCase()}`));
}

function renderClipJumpBar() {
  const bar = document.getElementById("clipJumpBar");
  bar.innerHTML = "";
  if (!state.meta) return;
  document.getElementById("clipCountPill").textContent = `${state.meta.video_count} 分片 · ${formatHms(state.meta.total_duration_sec)}`;
  state.meta.videos.forEach((v, idx) => {
    const btn = document.createElement("button");
    btn.className = "clip-pill" + (idx === state.currentClipIdx ? " active" : "");
    btn.textContent = v.video_id;
    btn.title = `${v.filename} (${formatShortDur(v.duration_sec)})`;
    btn.addEventListener("click", () => seekGlobal(v.global_start_sec + 0.1));
    bar.appendChild(btn);
  });
}

function renderL1Panel() {
  const ph = getSelectedPhase();
  if (!ph) return;
  const pack = getCurrentPack();
  const phases = state.annotation.phases;
  const idx = phases.findIndex((p) => p.id === ph.id);

  document.getElementById("l1PhaseIndexBadge").textContent = `阶段 #${idx + 1} / ${phases.length}`;
  document.getElementById("l1PhaseDuration").textContent = formatShortDur(ph.end_sec - ph.start_sec);
  document.getElementById("l1StartHms").textContent = formatHms(ph.start_sec, true);
  document.getElementById("l1EndHms").textContent = formatHms(ph.end_sec, true);
  document.getElementById("btnMergePrev").disabled = idx <= 0;
  document.getElementById("btnMergeNext").disabled = idx >= phases.length - 1;
  document.getElementById("btnCopyPrevSlots").disabled = idx <= 0;

  // Phase code grid
  const codeGrid = document.getElementById("phaseCodeGrid");
  codeGrid.innerHTML = "";
  for (const pdef of pack.phases) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "phase-code-btn" + (ph.standard_phase_code === pdef.code ? " active" : "");
    btn.style.setProperty("--phase-color", pdef.color);
    btn.title = pdef.definition_zh;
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
        showToast("已识别高危阶段，自动切换为「高危精细段」提示");
      } else if (pdef.code === "P99_other_surgical") {
        const adv = document.getElementById("l1AdvancedBox");
        if (adv) adv.open = true;
        showToast("已选「P99 其他/特殊操作」，请在下方「阶段细化名」写清具体操作（如胆囊穿刺减压、术中造影等）", 4500);
      }
      renderAll();
      scheduleSave();
    });
    codeGrid.appendChild(btn);
  }

  // Precision tier pills (routine vs high_precision_key_window)
  const tier = ph.precision_tier || "routine_segment";
  document.querySelectorAll(".tier-pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.tier === tier);
  });
  const hrBanner = document.getElementById("highRiskGuidanceBanner");
  if (hrBanner) hrBanner.classList.toggle("hidden", tier !== "high_precision_key_window");

  const curDef = state.phaseDefMap[ph.standard_phase_code];
  document.getElementById("l1PhaseDefHint").textContent = curDef
    ? `阶段说明：${curDef.definition_zh}`
    : "这里填什么：点选本段核心阶段（支持跳步与重复出现）。遇穿刺减压、术中造影/超声、意外修补等选「P99 其他/特殊操作」；镜头拔出或全模糊选「P0 体外/隐私」。";

  // Inputs
  const nameIn = document.getElementById("l1PhaseName");
  if (nameIn && document.activeElement !== nameIn) nameIn.value = ph.phase_name_zh || "";
  const intentIn = document.getElementById("l1StepIntent");
  if (intentIn && document.activeElement !== intentIn) intentIn.value = ph.step_intent || "";
  const noteIn = document.getElementById("l1NoteZh");
  if (noteIn && document.activeElement !== noteIn) noteIn.value = ph.note_zh || "";
  const pearlIn = document.getElementById("l1ClinicalPearl");
  if (pearlIn && document.activeElement !== pearlIn) pearlIn.value = ph.clinical_pearl_zh || "";
  const clipIn = document.getElementById("l1ClipRetention");
  if (clipIn && document.activeElement !== clipIn) clipIn.value = ph.clip_retention_note || "";
  const idleChk = document.getElementById("l1HasIdleWait");
  if (idleChk) idleChk.checked = !!ph.has_idle_wait;
  const revSel = document.getElementById("l1ReviewStatus");
  if (revSel) revSel.value = ph.review_status || "expert_verified";

  // High-Value Clinical Experience: Safety Check Label & Select (procedure-adaptive!)
  const safetyLabel = document.getElementById("l1SafetyCheckLabel");
  if (safetyLabel) safetyLabel.textContent = `③ ${pack.safety_check_label_zh || "关键安全视野是否达成"}`;
  const safetySel = document.getElementById("l1SafetyCheck");
  if (safetySel) {
    if (!safetySel.options.length && state.packsData?.safety_check_options) {
      fillSelect("l1SafetyCheck", state.packsData.safety_check_options, "code", "label_zh");
    }
    safetySel.value = ph.safety_check_status || "not_applicable";
  }

  // Clinical Experience Chips: Exposed Landmarks & Risk Structures
  ph.exposed_landmarks = ph.exposed_landmarks || [];
  ph.risk_structures = ph.risk_structures || [];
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

  // Populate L1 Role-Bound Relation builder dropdowns (selected chips first, then pack pool)
  renderRelationBuilder(ph, pack);

  // Context-aware sorted chips (recommended for selected phase go FIRST!)
  renderSlotChips("anatomyChips", pack.anatomy_pool, curDef?.recommended_anatomy || [], ph.anatomy || [], (val) => {
    pushUndo();
    toggleArrayItem(ph.anatomy, val);
    renderL1Panel();
    timeline.render(state);
    scheduleSave();
  });

  renderSlotChips("instrumentChips", pack.instrument_pool, curDef?.recommended_instruments || [], ph.instruments || [], (val) => {
    pushUndo();
    toggleArrayItem(ph.instruments, val);
    renderL1Panel();
    timeline.render(state);
    scheduleSave();
  });

  renderSlotChips("findingChips", pack.finding_presets || pack.finding_pool || [], curDef?.recommended_findings || [], ph.findings || [], (val) => {
    pushUndo();
    toggleArrayItem(ph.findings, val);
    renderL1Panel();
    scheduleSave();
  });

  const defaultTraps = [
    ...(curDef?.hallucination_traps || []),
    "本段仅预施夹，未发生实质离断",
    "本段无活动性出血，勿捏造止血抢救",
    "严格区分目标管道与邻近重要管道",
    "严格区分动脉与伴行静脉",
  ];
  renderSlotChips("trapChips", defaultTraps, curDef?.hallucination_traps || [], ph.hallucination_traps || [], (val) => {
    pushUndo();
    toggleArrayItem(ph.hallucination_traps, val);
    renderL1Panel();
    scheduleSave();
  });
}

function renderRelationBuilder(ph, pack) {
  const instSel = document.getElementById("relInstSelect");
  const verbSel = document.getElementById("relVerbSelect");
  const anatSel = document.getElementById("relAnatSelect");
  const chainEl = document.getElementById("relationChainList");
  if (!instSel || !verbSel || !anatSel || !chainEl) return;

  const prevInst = instSel.value;
  const prevVerb = verbSel.value;
  const prevAnat = anatSel.value;

  const instOpts = [...new Set([...(ph.instruments || []), ...(pack.instrument_pool || [])])];
  const anatOpts = [...new Set([...(ph.anatomy || []), ...(pack.anatomy_pool || [])])];
  const verbOpts = state.packsData?.l1_relation_verbs || [];

  instSel.innerHTML = `<option value="">[器械(可选)]</option>` + instOpts.map((x) => `<option value="${x}">${x}</option>`).join("");
  verbSel.innerHTML = verbOpts.map((x) => `<option value="${x}">${x}</option>`).join("");
  anatSel.innerHTML = `<option value="">[解剖目标]</option>` + anatOpts.map((x) => `<option value="${x}">${x}</option>`).join("");

  if (prevInst && instOpts.includes(prevInst)) instSel.value = prevInst;
  if (prevVerb && verbOpts.includes(prevVerb)) verbSel.value = prevVerb;
  if (prevAnat && anatOpts.includes(prevAnat)) anatSel.value = prevAnat;

  chainEl.innerHTML = "";
  const rels = ph.role_relations || [];
  rels.forEach((rel, idx) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip active";
    const text = `${idx + 1}. ${rel.instrument ? rel.instrument + " → " : ""}${rel.verb} ${rel.anatomy}${rel.detail ? "（" + rel.detail + "）" : ""} ×`;
    chip.textContent = text;
    chip.title = "点击移除该关系绑定句";
    chip.addEventListener("click", () => {
      pushUndo();
      ph.role_relations.splice(idx, 1);
      renderL1Panel();
      renderQcBadge();
      scheduleSave();
    });
    chainEl.appendChild(chip);
  });
}

function toggleArrayItem(arr, val) {
  const i = arr.indexOf(val);
  if (i >= 0) arr.splice(i, 1);
  else arr.push(val);
}

function applyUiMode(mode) {
  state.uiMode = mode === "full" ? "full" : "simple";
  const isFull = state.uiMode === "full";
  document.getElementById("btnModeSimple")?.classList.toggle("active", !isFull);
  document.getElementById("btnModeFull")?.classList.toggle("active", isFull);

  // Show/hide L3 tab cleanly (always visible in full mode, hidden in simple mode unless user clicks full)
  const l3TabBtn = document.getElementById("tabBtnL3");
  if (l3TabBtn) {
    l3TabBtn.classList.toggle("hidden", !isFull);
    if (!isFull && l3TabBtn.classList.contains("active")) {
      switchInspectorTab("l1");
    }
  }

  // Open/close advanced drawer smoothly when switching modes
  const adv = document.getElementById("l1AdvancedDrawer");
  if (adv) adv.open = isFull;

  if (state.annotation) {
    renderL1Panel();
    renderQcBadge();
  }
}

function renderSlotChips(containerId, pool, recommended, selected, onClick, extraClass = "") {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = "";
  const recSet = new Set(recommended);
  const selSet = new Set(selected);
  const ordered = [...new Set([...selected, ...recommended, ...pool])];

  // In Simple Mode, keep Anatomy & Instrument chip grids compact (max 6 + selected) with "+ 更多"
  const compactable = containerId === "anatomyChips" || containerId === "instrumentChips";
  const isExpanded = state.uiMode === "full" || !!state.expandedChipGroups[containerId];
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

function renderL2Panel() {
  const evs = state.annotation.key_events || [];
  const pack = getCurrentPack();
  const packEvents = pack.key_events || [];
  document.getElementById("tabBadgeL2").textContent = String(evs.length);
  document.getElementById("l2CountLabel").textContent = `${evs.length} 条`;

  // Dynamic per-pack atomic quick drop grid (rebuilds automatically on pack switch!)
  const quickGrid = document.getElementById("l2QuickGrid");
  if (quickGrid.dataset.packId !== pack.pack_id) {
    quickGrid.dataset.packId = pack.pack_id;
    quickGrid.innerHTML = "";
    const typeSelect = document.getElementById("l2EditType");
    typeSelect.innerHTML = "";
    for (const def of packEvents) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "l2-quick-btn";
      btn.style.setProperty("--ev-color", def.color);
      btn.title = def.hint;
      btn.innerHTML = `<div class="l2-quick-top"><span>${def.label_zh}</span>${def.shortcut ? `<kbd>${def.shortcut}</kbd>` : ""}</div>`;
      btn.addEventListener("click", () => dropKeyEvent(def.id));
      quickGrid.appendChild(btn);

      const opt = document.createElement("option");
      opt.value = def.id;
      opt.textContent = def.shortcut ? `${def.label_zh} (${def.shortcut})` : def.label_zh;
      typeSelect.appendChild(opt);
    }
  }

  // Editor card
  const editorCard = document.getElementById("l2EditorCard");
  const sel = evs.find((e) => e.id === state.selectedEventId);
  if (sel) {
    editorCard.classList.remove("hidden");
    document.getElementById("l2EditType").value = sel.type_id;
    document.getElementById("l2EditSec").value = sel.sec;
    const tIn = document.getElementById("l2EditTarget");
    if (document.activeElement !== tIn) tIn.value = sel.target_zh || "";
    const nIn = document.getElementById("l2EditNote");
    if (document.activeElement !== nIn) nIn.value = sel.note_zh || "";
  } else {
    editorCard.classList.add("hidden");
  }

  // Event list
  const listEl = document.getElementById("l2EventList");
  listEl.innerHTML = "";
  if (!evs.length) {
    listEl.innerHTML = `<div class="muted-text sm-text">尚未打点。播放中直接按数字键 1–9 或点击上方按钮即可瞬间标记关键时刻。</div>`;
    return;
  }
  for (const ev of evs) {
    const def = state.eventDefMap[ev.type_id] || { color: "#ec4899" };
    const row = document.createElement("div");
    row.className = "list-row" + (ev.id === state.selectedEventId ? " active" : "");
    row.innerHTML = `
      <span class="phase-dot" style="background:${def.color}"></span>
      <div class="list-row-main">
        <div class="list-row-title">${ev.label_zh}${ev.target_zh ? " · " + ev.target_zh : ""}</div>
        <div class="list-row-sub">${ev.note_zh || "无备注"}</div>
      </div>
      <span class="mono sm-text muted-text">${formatHms(ev.sec, true)}</span>
    `;
    row.addEventListener("click", () => {
      state.selectedEventId = ev.id;
      seekGlobal(ev.sec);
      renderL2Panel();
      timeline.render(state);
    });
    listEl.appendChild(row);
  }
}

function populateL3TargetSelects() {
  const ont = state.packsData?.l3_ontology;
  if (!ont || !ont.targets) return;
  const pack = getCurrentPack();
  const priorityGroups = pack?.default_target_groups || ["通用解剖", "通用耗材/介质"];

  const grouped = new Map();
  for (const t of ont.targets) {
    const g = t.group || "其他";
    if (!grouped.has(g)) grouped.set(g, []);
    grouped.get(g).push(t);
  }
  const orderedGroups = [
    ...priorityGroups.filter((g) => grouped.has(g)),
    ...[...grouped.keys()].filter((g) => !priorityGroups.includes(g)),
  ];

  const fillGrouped = (selId, includeNone) => {
    const sel = document.getElementById(selId);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = "";
    if (includeNone) {
      const noneOpt = document.createElement("option");
      noneOpt.value = "none";
      noneOpt.textContent = "无经材料间接目标 (none)";
      sel.appendChild(noneOpt);
    }
    for (const g of orderedGroups) {
      const og = document.createElement("optgroup");
      og.label = g;
      for (const item of grouped.get(g)) {
        const opt = document.createElement("option");
        opt.value = item.code;
        opt.textContent = item.label_zh;
        og.appendChild(opt);
      }
      sel.appendChild(og);
    }
    if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
  };

  fillGrouped("l3DirectTarget", false);
  fillGrouped("l3MediatedTarget", true);
}

function initL3Controls() {
  const ont = state.packsData.l3_ontology;
  fillSelect("l3Track", ont.tracks, "id", "label_zh");
  fillSelect("l3Position", ont.positions, "code", "label_zh");
  fillSelect("l3Instrument", ont.instruments, "code", "label_zh");
  fillSelect("l3Verb", ont.verbs, "code", "label_zh");
  fillSelect("l3Mediator", ont.mediators, "code", "label_zh");
  fillSelect("l3Certainty", ont.certainties, "code", "label_zh");
  if (ont.retraction_qualities) fillSelect("l3RetractionQuality", ont.retraction_qualities, "code", "label_zh");
  populateL3TargetSelects();

  const updateVerbRule = () => {
    const code = document.getElementById("l3Verb").value;
    const found = ont.verbs.find((v) => v.code === code);
    document.getElementById("l3VerbRuleHint").textContent = found ? `V0.4 判据：${found.rule}` : "";
  };
  document.getElementById("l3Verb").addEventListener("change", updateVerbRule);
  updateVerbRule();

  document.getElementById("l3Track").addEventListener("change", (e) => {
    const isUnc = e.target.value === "uncertain";
    document.getElementById("l3ActionFields").classList.toggle("hidden", isUnc);
    document.getElementById("l3ResultLabel").textContent = isUnc ? "遮挡 / 不确定原因 (reason_zh)" : "局部可见结果 (result_zh)";
  });
}

function fillSelect(id, items, valKey, labelKey) {
  const sel = document.getElementById(id);
  sel.innerHTML = "";
  for (const item of items) {
    const opt = document.createElement("option");
    opt.value = item[valKey];
    opt.textContent = item[labelKey];
    sel.appendChild(opt);
  }
}

function renderL3Panel() {
  const acts = state.annotation.l3_actions || [];
  const fws = state.annotation.l3_focus_windows || [];
  document.getElementById("tabBadgeL3").textContent = String(acts.length);
  document.getElementById("l3CountLabel").textContent = `${acts.length} 条`;

  const sTxt = state.l3DraftStart !== null ? formatHms(state.l3DraftStart, true) : "起点未设";
  const eTxt = state.l3DraftEnd !== null ? formatHms(state.l3DraftEnd, true) : "终点未设";
  document.getElementById("l3DraftRange").textContent = `${sTxt} → ${eTxt}`;
  document.getElementById("btnDeleteL3").classList.toggle("hidden", !state.selectedL3Id);

  const fwEl = document.getElementById("l3FocusList");
  fwEl.innerHTML = "";
  for (const fw of fws) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip active";
    chip.textContent = `🎯 ${fw.label} (${formatHms(fw.start_sec)}–${formatHms(fw.end_sec)}) ×`;
    chip.title = "点击跳转；Shift+点击移除关注窗";
    chip.addEventListener("click", (e) => {
      if (e.shiftKey) {
        pushUndo();
        state.annotation.l3_focus_windows = state.annotation.l3_focus_windows.filter((x) => x.id !== fw.id);
        renderAll();
        scheduleSave();
      } else {
        seekGlobal(fw.start_sec);
        timeline.setZoom(Math.max(8, state.meta.total_duration_sec / Math.max(60, (fw.end_sec - fw.start_sec) * 1.4)), (fw.start_sec + fw.end_sec) / 2);
      }
    });
    fwEl.appendChild(chip);
  }

  const listEl = document.getElementById("l3ActionList");
  listEl.innerHTML = "";
  if (!acts.length) {
    listEl.innerHTML = `<div class="muted-text sm-text">尚未录制 L3 并发动作。建议仅在夹闭离断、胆总管缝合、出血止血等高危片段开启精标。</div>`;
    return;
  }
  for (const a of acts) {
    const row = document.createElement("div");
    row.className = "list-row" + (a.id === state.selectedL3Id ? " active" : "");
    const dt = a.direct_target_code || a.direct_target || "?";
    const mt = a.mediated_target_code && a.mediated_target_code !== "none" ? a.mediated_target_code : (a.mediated_target || "");
    const title =
      a.track === "uncertain"
        ? `[遮挡/不确定] ${a.result_zh || "工作端不可见"}`
        : `[${a.track}] ${a.instrument_code} · ${a.action_code} → ${dt}${mt ? " ⇢ " + mt : ""}`;
    row.innerHTML = `
      <div class="list-row-main">
        <div class="list-row-title">${title}</div>
        <div class="list-row-sub">${a.target_detail_zh ? "[" + a.target_detail_zh + "] " : ""}${a.result_zh || "—"} (${a.target_certainty || "visible_clear"})</div>
      </div>
      <span class="mono sm-text muted-text">${formatHms(a.start_sec, true)}</span>
    `;
    row.addEventListener("click", () => loadL3IntoForm(a.id));
    listEl.appendChild(row);
  }
}

function loadL3IntoForm(actId) {
  const act = (state.annotation.l3_actions || []).find((a) => a.id === actId);
  if (!act) return;
  state.selectedL3Id = act.id;
  state.l3DraftStart = act.start_sec;
  state.l3DraftEnd = act.end_sec;
  document.getElementById("l3Track").value = act.track;
  document.getElementById("l3Track").dispatchEvent(new Event("change"));
  document.getElementById("l3Position").value = act.tool_position || "right";
  if (act.track !== "uncertain") {
    document.getElementById("l3Instrument").value = act.instrument_code || "grasper";
    document.getElementById("l3Verb").value = act.action_code || "grasp";
    document.getElementById("l3Verb").dispatchEvent(new Event("change"));
    document.getElementById("l3DirectTarget").value = act.direct_target_code || "target_organ";
    document.getElementById("l3Mediator").value = act.mediator || "none";
    document.getElementById("l3MediatedTarget").value = act.mediated_target_code || "none";
    document.getElementById("l3Certainty").value = act.target_certainty || "visible_clear";
    const rq = document.getElementById("l3RetractionQuality");
    if (rq) rq.value = act.retraction_quality || "not_applicable";
    const det = document.getElementById("l3TargetDetail");
    if (det) det.value = act.target_detail_zh || "";
  }
  document.getElementById("l3ResultZh").value = act.result_zh || "";
  seekGlobal(act.start_sec);
  renderL3Panel();
  timeline.render(state);
}

/* ==================== Live QC Engine ==================== */

function computeQcIssues() {
  const issues = [];
  const phases = state.annotation?.phases || [];
  const highRisk = new Set(getCurrentPack()?.high_risk_phase_codes || []);
  let namedCount = 0;
  phases.forEach((ph, i) => {
    if (!ph.standard_phase_code) {
      issues.push({ level: "warn", sec: ph.start_sec, phaseId: ph.id, msg: `阶段 #${i + 1} (${formatHms(ph.start_sec)}–${formatHms(ph.end_sec)}) 尚未指定标准阶段类别` });
    } else {
      namedCount++;
      const isNs = ph.is_non_surgical || ph.standard_phase_code === "P0_out_of_body";
      if (!isNs && (!ph.anatomy?.length || !ph.instruments?.length)) {
        issues.push({
          level: "info",
          sec: ph.start_sec,
          phaseId: ph.id,
          msg: `阶段 #${i + 1}「${ph.phase_name_zh || ph.standard_phase_code}」缺少核心解剖或器械标签（影响 Rubric 四槽位完整度）`,
        });
      }
      if (!isNs && highRisk.has(ph.standard_phase_code) && !(ph.role_relations?.length) && !(ph.note_zh || "").trim()) {
        issues.push({
          level: "info",
          sec: ph.start_sec,
          phaseId: ph.id,
          msg: `高危核心阶段 #${i + 1}「${ph.phase_name_zh || ph.standard_phase_code}」建议添加至少 1 条关系绑定句或临床备注`,
        });
      }
    }
    if (i > 0 && Math.abs(ph.start_sec - phases[i - 1].end_sec) > 0.5) {
      issues.push({ level: "err", sec: ph.start_sec, phaseId: ph.id, msg: `阶段 #${i} 与 #${i + 1} 之间存在时间缝隙或重叠` });
    }
  });
  return { issues, namedCount, totalPhases: phases.length };
}

function renderQcBadge() {
  const { issues, namedCount, totalPhases } = computeQcIssues();
  const evCount = state.annotation?.key_events?.length || 0;
  const l3Count = state.annotation?.l3_actions?.length || 0;
  const errCount = issues.filter((x) => x.level === "err").length;
  const warnCount = issues.filter((x) => x.level === "warn").length;

  const dot = document.getElementById("qcDot");
  dot.className = "qc-dot " + (errCount > 0 ? "err" : warnCount > 0 ? "warn" : "ok");
  const l3Suffix = state.uiMode === "full" || l3Count > 0 ? ` · 动作 ${l3Count}` : "";
  document.getElementById("qcSummaryText").textContent = `阶段 ${namedCount}/${totalPhases} · 关键点 ${evCount}${l3Suffix}${warnCount ? ` · 待选 ${warnCount}` : ""}`;
}

function renderAll() {
  renderClipJumpBar();
  renderL1Panel();
  renderL2Panel();
  renderL3Panel();
  renderQcBadge();
  updateHudAndPlayhead(false);
  timeline.render(state);
}

/* ==================== Thumbnail & Unbiased Scan Polling ==================== */

async function pollThumbnails(caseId) {
  clearTimeout(state.thumbPollTimer);
  const badge = document.getElementById("thumbProgressBadge");
  try {
    const res = await fetch(`/api/cases/${encodeURIComponent(caseId)}/thumbs`);
    const data = await res.json();
    if (data.status === "ready") {
      state.thumbs = data.thumbs || [];
      state.nsCandidates = data.non_surgical_candidates || [];
      badge.classList.add("hidden");
      timeline.render(state);
      if (state.nsCandidates.length) {
        document.getElementById("btnScanNonSurgical").textContent = `体外段辅助 (${state.nsCandidates.length})`;
      }
    } else {
      badge.classList.remove("hidden");
      badge.textContent = `胶片预览生成中 ${data.done || 0}/${data.total || "?"}...`;
      state.thumbPollTimer = setTimeout(() => pollThumbnails(caseId), 1400);
    }
  } catch (_) {
    badge.classList.add("hidden");
  }
}

/* ==================== Data Loading ==================== */

async function loadCase(caseId) {
  state.caseId = caseId;
  state.undoStack = [];
  state.redoStack = [];
  updateUndoButtons();

  const [metaRes, annRes] = await Promise.all([
    fetch(`/api/cases/${encodeURIComponent(caseId)}/meta`),
    fetch(`/api/cases/${encodeURIComponent(caseId)}/annotation`),
  ]);
  state.meta = await metaRes.json();
  state.annotation = await annRes.json();
  if (guidedHost) await guidedHost.prepare();
  state.thumbs = [];
  state.nsCandidates = [];

  document.getElementById("packSelect").value = state.annotation.pack_id || state.packsData.default_pack_id;
  rebuildPackMaps();
  ensureValidSelection();

  // Expand L3 automatically if case already has L3 items
  const hasL3 = (state.annotation.l3_actions?.length || 0) > 0;
  document.getElementById("toggleL3Tracks").checked = hasL3;
  timeline.setL3Expanded(hasL3);

  // Load first clip
  state.currentClipIdx = 0;
  state.globalTime = 0;
  const firstClip = state.meta.videos[0];
  videoEl.src = `/api/cases/${encodeURIComponent(caseId)}/video/${encodeURIComponent(firstClip.video_id)}`;
  videoEl.load();

  renderAll();
  pollThumbnails(caseId);
}

/* ==================== Event Bindings ==================== */

function bindUiEvents() {
  // Case & Pack switching
  document.getElementById("caseSelect").addEventListener("change", (e) => guidedHost ? guidedHost.switchCase(e.target.value) : loadCase(e.target.value));
  document.getElementById("packSelect").addEventListener("change", (e) => {
    pushUndo();
    state.annotation.pack_id = e.target.value;
    rebuildPackMaps();
    renderAll();
    scheduleSave();
    showToast(`已切换${guidedHost ? "精标模板" : "术式"}：${getCurrentPack().short_zh}`);
  });

  // Soft Low-Contrast Theme Toggle (Default: Mist-Gray Light, Optional: Soft Slate Dark - never pure black)
  const applyTheme = (mode) => {
    const isDark = mode === "soft-dark";
    document.body.classList.toggle("theme-soft-dark", isDark);
    const btn = document.getElementById("btnThemeToggle");
    if (btn) btn.textContent = isDark ? "☀ 柔和护眼浅灰" : "☾ 柔和护眼深灰";
    localStorage.setItem("laparo_theme", isDark ? "soft-dark" : "soft-light");
  };
  applyTheme(localStorage.getItem("laparo_theme") || (guidedHost ? "soft-dark" : "soft-light"));
  document.getElementById("btnThemeToggle")?.addEventListener("click", () => {
    const next = document.body.classList.contains("theme-soft-dark") ? "soft-light" : "soft-dark";
    applyTheme(next);
  });

  // Real-case Examples Modal (病例255 + CholecT50)
  document.getElementById("btnExamplesModal")?.addEventListener("click", () => {
    document.getElementById("modalExamples")?.classList.remove("hidden");
  });

  // Simple / Full Mode Switcher
  document.getElementById("btnModeSimple")?.addEventListener("click", () => {
    applyUiMode("simple");
    showToast("已切换至简洁模式（仅保留高频核心项）");
  });
  document.getElementById("btnModeFull")?.addEventListener("click", () => {
    applyUiMode("full");
    showToast("已切换至完整模式（展开关系句与精细动作）");
  });

  // Dismissible 3-step onboarding strip
  const guideEl = document.getElementById("guideStrip");
  if (guideEl && localStorage.getItem("laparo_hide_guide") === "1") {
    guideEl.classList.add("hidden");
  }
  document.getElementById("btnCloseGuide")?.addEventListener("click", () => {
    guideEl?.classList.add("hidden");
    localStorage.setItem("laparo_hide_guide", "1");
  });

  // Undo/Redo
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

  // Video Zoom
  document.querySelectorAll("[data-zoom]").forEach((b) => {
    b.addEventListener("click", () => {
      state.videoZoom = Number(b.dataset.zoom);
      document.getElementById("videoTransformWrap").style.transform = `scale(${state.videoZoom})`;
      document.querySelectorAll("[data-zoom]").forEach((x) => x.classList.toggle("active", Number(x.dataset.zoom) === state.videoZoom));
    });
  });

  // Core quick actions
  document.getElementById("btnSplitPhase").addEventListener("click", splitPhaseAtPlayhead);
  document.getElementById("btnMarkOutOfBody").addEventListener("click", markCurrentPhaseOutOfBody);
  document.getElementById("btnQuickEvent").addEventListener("click", () => switchInspectorTab("l2"));

  // Inspector Tabs
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => switchInspectorTab(b.dataset.tab));
  });

  // L1 Operations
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
    showToast("已复用上一段的解剖与器械标签");
  });

  // L1 Precision Tier pills (routine_segment vs high_precision_key_window)
  document.querySelectorAll(".tier-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ph = getSelectedPhase();
      if (!ph) return;
      pushUndo();
      ph.precision_tier = btn.dataset.tier;
      renderL1Panel();
      timeline.render(state);
      scheduleSave();
      showToast(
        ph.precision_tier === "high_precision_key_window"
          ? "已设为高危精细段：建议填近远端留置夹、在 L2 打精确秒数"
          : "已设为常规操作段：仅需填核心阶段意图与安全标志"
      );
    });
  });

  // L1 High-Value Clinical Experience & Review inputs
  document.getElementById("l1SafetyCheck")?.addEventListener("change", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.safety_check_status = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1ClinicalPearl")?.addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.clinical_pearl_zh = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1ClipRetention")?.addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.clip_retention_note = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1ReviewStatus")?.addEventListener("change", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.review_status = e.target.value;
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

  // L1 text bindings
  document.getElementById("l1PhaseName").addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.phase_name_zh = e.target.value;
    timeline.render(state);
    updateHudAndPlayhead(false);
    scheduleSave();
  });
  document.getElementById("l1StepIntent").addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.step_intent = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1NoteZh").addEventListener("input", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    ph.note_zh = e.target.value;
    scheduleSave();
  });
  document.getElementById("l1HasIdleWait").addEventListener("change", (e) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.has_idle_wait = !!e.target.checked;
    scheduleSave();
  });
  document.getElementById("btnAddRelation").addEventListener("click", () => {
    const ph = getSelectedPhase();
    if (!ph) return;
    const instrument = document.getElementById("relInstSelect").value;
    const verb = document.getElementById("relVerbSelect").value;
    const anatomy = document.getElementById("relAnatSelect").value;
    const detail = document.getElementById("relDetailInput").value.trim();
    if (!anatomy && !instrument) {
      showToast("请至少选择器械或解剖目标再加入关系链");
      return;
    }
    pushUndo();
    ph.role_relations = ph.role_relations || [];
    ph.role_relations.push({ instrument, verb, anatomy, detail });
    // Auto-sync into S2/S3 chips so rubric slots stay consistent!
    ph.instruments = ph.instruments || [];
    ph.anatomy = ph.anatomy || [];
    if (instrument && !ph.instruments.includes(instrument)) ph.instruments.push(instrument);
    if (anatomy && !ph.anatomy.includes(anatomy)) ph.anatomy.push(anatomy);
    document.getElementById("relDetailInput").value = "";
    renderL1Panel();
    renderQcBadge();
    scheduleSave();
    showToast("已添加关系绑定句并同步到器械/解剖槽位");
  });

  // Custom chip additions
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
  bindCustomChipAdd("customTrapInput", "btnAddTrap", (val) => {
    const ph = getSelectedPhase();
    if (!ph) return;
    pushUndo();
    ph.hallucination_traps = ph.hallucination_traps || [];
    if (!ph.hallucination_traps.includes(val)) ph.hallucination_traps.push(val);
    renderL1Panel();
    scheduleSave();
  });

  // Voice dictation (Web Speech API)
  document.getElementById("btnVoiceNote").addEventListener("click", () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      showToast("当前浏览器不支持语音听写，请使用 Chrome/Edge 或直接输入");
      return;
    }
    const rec = new SR();
    rec.lang = "zh-CN";
    rec.interimResults = false;
    rec.onstart = () => showToast("🎤 请开始口述临床备注...", 4000);
    rec.onresult = (ev) => {
      const text = ev.results[0][0].transcript;
      const ph = getSelectedPhase();
      if (ph && text) {
        pushUndo();
        ph.note_zh = (ph.note_zh ? ph.note_zh + "；" : "") + text;
        renderL1Panel();
        scheduleSave();
        showToast("已写入语音备注");
      }
    };
    rec.onerror = () => showToast("语音听写未成功，请重试");
    rec.start();
  });

  // L2 Event editing
  document.getElementById("l2EditType").addEventListener("change", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    const def = state.eventDefMap[e.target.value];
    sel.type_id = def.id;
    sel.label_zh = def.label_zh;
    renderAll();
    scheduleSave();
  });
  document.getElementById("l2EditSec").addEventListener("change", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    sel.sec = Math.max(0, Math.min(state.meta.total_duration_sec, Number(e.target.value) || 0));
    state.annotation.key_events.sort((a, b) => a.sec - b.sec);
    renderAll();
    scheduleSave();
  });
  document.getElementById("btnL2SetNow").addEventListener("click", () => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    pushUndo();
    sel.sec = Math.round(state.globalTime * 5) / 5;
    state.annotation.key_events.sort((a, b) => a.sec - b.sec);
    renderAll();
    scheduleSave();
  });
  document.getElementById("l2EditTarget").addEventListener("input", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    sel.target_zh = e.target.value;
    renderL2Panel();
    scheduleSave();
  });
  document.getElementById("l2EditNote").addEventListener("input", (e) => {
    const sel = state.annotation.key_events.find((x) => x.id === state.selectedEventId);
    if (!sel) return;
    sel.note_zh = e.target.value;
    scheduleSave();
  });
  document.getElementById("btnDeleteL2").addEventListener("click", () => {
    if (!state.selectedEventId) return;
    pushUndo();
    state.annotation.key_events = state.annotation.key_events.filter((x) => x.id !== state.selectedEventId);
    state.selectedEventId = null;
    renderAll();
    scheduleSave();
    showToast("已删除关键事件点");
  });

  // L3 Controls
  document.getElementById("toggleL3Tracks").addEventListener("change", (e) => {
    timeline.setL3Expanded(e.target.checked);
    timeline.render(state);
  });
  document.getElementById("btnAddFocusWindow").addEventListener("click", () => {
    const ph = getSelectedPhase() || getPhaseAtTime(state.globalTime);
    if (!ph) return;
    pushUndo();
    state.annotation.l3_focus_windows = state.annotation.l3_focus_windows || [];
    state.annotation.l3_focus_windows.push({
      id: uid("fw"),
      start_sec: ph.start_sec,
      end_sec: ph.end_sec,
      label: ph.phase_name_zh || ph.standard_phase_code || "重点精标段",
    });
    document.getElementById("toggleL3Tracks").checked = true;
    timeline.setL3Expanded(true);
    renderAll();
    scheduleSave();
    showToast("已将当前阶段设为 L3 精标关注窗");
  });
  document.getElementById("btnL3MarkStart").addEventListener("click", () => {
    state.l3DraftStart = Math.round(state.globalTime * 5) / 5;
    renderL3Panel();
    showToast(`L3 起点设为 ${formatHms(state.l3DraftStart, true)}`);
  });
  document.getElementById("btnL3MarkEnd").addEventListener("click", () => {
    state.l3DraftEnd = Math.round(state.globalTime * 5) / 5;
    renderL3Panel();
    showToast(`L3 终点设为 ${formatHms(state.l3DraftEnd, true)}`);
  });
  document.getElementById("btnSaveL3").addEventListener("click", () => {
    if (state.l3DraftStart === null || state.l3DraftEnd === null || state.l3DraftEnd <= state.l3DraftStart) {
      showToast("请先用 [ 和 ] 设置有效的动作起止时间（终点须大于起点）");
      return;
    }
    const track = document.getElementById("l3Track").value;
    pushUndo();
    const record = {
      id: state.selectedL3Id || uid("l3"),
      track,
      start_sec: state.l3DraftStart,
      end_sec: state.l3DraftEnd,
      tool_position: document.getElementById("l3Position").value,
      instrument_code: track === "uncertain" ? null : document.getElementById("l3Instrument").value,
      action_code: track === "uncertain" ? null : document.getElementById("l3Verb").value,
      direct_target_code: track === "uncertain" ? "" : document.getElementById("l3DirectTarget").value,
      mediator: track === "uncertain" ? "none" : document.getElementById("l3Mediator").value,
      mediated_target_code: track === "uncertain" ? "none" : document.getElementById("l3MediatedTarget").value,
      target_detail_zh: track === "uncertain" ? "" : (document.getElementById("l3TargetDetail")?.value.trim() || ""),
      target_certainty: track === "uncertain" ? "uncertain" : document.getElementById("l3Certainty").value,
      retraction_quality: document.getElementById("l3RetractionQuality")?.value || "not_applicable",
      result_zh: document.getElementById("l3ResultZh").value.trim(),
    };
    const arr = state.annotation.l3_actions;
    const existIdx = arr.findIndex((a) => a.id === record.id);
    if (existIdx >= 0) arr[existIdx] = record;
    else arr.push(record);
    arr.sort((a, b) => a.start_sec - b.start_sec);
    state.selectedL3Id = record.id;
    document.getElementById("toggleL3Tracks").checked = true;
    timeline.setL3Expanded(true);
    renderAll();
    scheduleSave();
    showToast("已保存 L3 动作区间");
  });
  document.getElementById("btnResetL3Form").addEventListener("click", () => {
    state.selectedL3Id = null;
    state.l3DraftStart = null;
    state.l3DraftEnd = null;
    document.getElementById("l3MediatedTarget").value = "none";
    const det = document.getElementById("l3TargetDetail");
    if (det) det.value = "";
    document.getElementById("l3ResultZh").value = "";
    renderL3Panel();
    timeline.render(state);
  });
  document.getElementById("btnDeleteL3").addEventListener("click", () => {
    if (!state.selectedL3Id) return;
    pushUndo();
    state.annotation.l3_actions = state.annotation.l3_actions.filter((a) => a.id !== state.selectedL3Id);
    state.selectedL3Id = null;
    renderAll();
    scheduleSave();
    showToast("已删除 L3 动作条");
  });

  // Zoom controls
  const zoomSlider = document.getElementById("zoomSlider");
  zoomSlider.addEventListener("input", () => timeline.setZoom(Number(zoomSlider.value)));
  document.getElementById("btnZoomFit").addEventListener("click", () => timeline.setZoom(1));
  document.getElementById("btnZoomIn").addEventListener("click", () => timeline.setZoom(timeline.zoom * 1.6));
  document.getElementById("btnZoomOut").addEventListener("click", () => timeline.setZoom(timeline.zoom / 1.6));

  // Modals
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => document.getElementById(btn.dataset.close).classList.add("hidden"));
  });

  // L0 Modal
  document.getElementById("btnL0Modal").addEventListener("click", () => {
    const l0 = state.annotation.l0_metadata || {};
    document.getElementById("l0Annotator").value = l0.annotator_name || "";
    document.getElementById("l0CenterId").value = l0.center_id || "";
    document.getElementById("l0DeviceType").value = l0.device_type || "standard_handheld_laparoscope";
    document.getElementById("l0TrajectorySource").value = l0.trajectory_source || "cv_2d_model_pending";
    document.getElementById("l0PipelineProcedure").value = l0.pipeline_predicted_procedure || "";
    document.getElementById("l0AnnotationSource").value = l0.annotation_source || "human_expert";
    document.getElementById("l0Trocar").value = l0.trocar_layout || "";
    document.getElementById("l0ProcedureName").value = l0.procedure_name_zh || getCurrentPack().name_zh;
    document.getElementById("l0Variants").value = l0.anatomical_variants || "";
    document.getElementById("l0Quality").value = l0.video_quality_note || "";
    const mods = new Set(l0.procedure_modules || []);
    const grid = document.getElementById("l0ModulesGrid");
    grid.innerHTML = "";
    for (const m of L0_MODULE_PRESETS) {
      const c = document.createElement("button");
      c.type = "button";
      c.className = "chip" + (mods.has(m) ? " active" : "");
      c.textContent = m;
      c.addEventListener("click", () => {
        if (mods.has(m)) mods.delete(m);
        else mods.add(m);
        c.classList.toggle("active", mods.has(m));
        grid._selected = [...mods];
      });
      grid.appendChild(c);
    }
    grid._selected = [...mods];
    document.getElementById("modalL0").classList.remove("hidden");
  });
  document.getElementById("btnSaveL0").addEventListener("click", () => {
    pushUndo();
    state.annotation.l0_metadata = {
      ...(state.annotation.l0_metadata || {}),
      annotator_name: document.getElementById("l0Annotator").value.trim(),
      center_id: document.getElementById("l0CenterId").value.trim(),
      device_type: document.getElementById("l0DeviceType").value,
      trajectory_source: document.getElementById("l0TrajectorySource").value,
      pipeline_predicted_procedure: document.getElementById("l0PipelineProcedure").value.trim(),
      procedure_verified_by_expert: true,
      annotation_source: document.getElementById("l0AnnotationSource").value,
      trocar_layout: document.getElementById("l0Trocar").value.trim(),
      procedure_name_zh: document.getElementById("l0ProcedureName").value.trim(),
      procedure_modules: document.getElementById("l0ModulesGrid")._selected || [],
      anatomical_variants: document.getElementById("l0Variants").value.trim(),
      video_quality_note: document.getElementById("l0Quality").value.trim(),
    };
    document.getElementById("modalL0").classList.add("hidden");
    scheduleSave();
    showToast("已保存 L0 病例与采集元信息");
  });

  // Non-Surgical Candidates Modal
  document.getElementById("btnScanNonSurgical").addEventListener("click", () => {
    const list = document.getElementById("nonSurgicalList");
    list.innerHTML = "";
    if (!state.nsCandidates.length) {
      list.innerHTML = `<div class="muted-text sm-text">未检测到明显的纯黑/镜头体外候选段（或胶片缩略图仍在生成中）。</div>`;
    } else {
      for (const c of state.nsCandidates) {
        const row = document.createElement("div");
        row.className = "list-row";
        row.innerHTML = `
          <div class="list-row-main">
            <div class="list-row-title">${c.reason}（约 ${formatShortDur(c.end_sec - c.start_sec)}）</div>
            <div class="list-row-sub mono">${formatHms(c.start_sec)} → ${formatHms(c.end_sec)}（命中 ${c.sample_count} 个采样帧）</div>
          </div>
          <div class="inline-flex">
            <button class="mini-op-btn btn-jump">查看画面</button>
            <button class="mini-op-btn btn-apply">标为体外段</button>
          </div>
        `;
        row.querySelector(".btn-jump").addEventListener("click", (e) => {
          e.stopPropagation();
          seekGlobal((c.start_sec + c.end_sec) / 2);
          document.getElementById("modalNonSurgical").classList.add("hidden");
        });
        row.querySelector(".btn-apply").addEventListener("click", (e) => {
          e.stopPropagation();
          pushUndo();
          applyNonSurgicalInterval(c.start_sec, c.end_sec, c.reason);
          ensureValidSelection();
          renderAll();
          scheduleSave();
          showToast(`已将 ${formatHms(c.start_sec)}–${formatHms(c.end_sec)} 标为 P0 体外段`);
        });
        list.appendChild(row);
      }
    }
    document.getElementById("modalNonSurgical").classList.remove("hidden");
  });

  document.getElementById("btnApplyAllNonSurgical").addEventListener("click", () => {
    if (!state.nsCandidates.length) return;
    pushUndo();
    for (const c of state.nsCandidates) {
      applyNonSurgicalInterval(c.start_sec, c.end_sec, c.reason);
    }
    ensureValidSelection();
    renderAll();
    scheduleSave();
    document.getElementById("modalNonSurgical").classList.add("hidden");
    showToast(`已一键标记 ${state.nsCandidates.length} 段体外/非术野区间`);
  });

  // QC Modal
  document.getElementById("btnQcStatus").addEventListener("click", () => {
    const { issues } = computeQcIssues();
    const list = document.getElementById("qcDetailList");
    list.innerHTML = "";
    if (!issues.length) {
      list.innerHTML = `<div class="list-row"><strong style="color:#10b981">✓ 全部质控检查通过！所有阶段均已分类且具备四槽位核心信息，可直接导出 Benchmark 包。</strong></div>`;
    } else {
      for (const it of issues) {
        const row = document.createElement("div");
        row.className = "list-row";
        const color = it.level === "err" ? "#ef4444" : it.level === "warn" ? "#f59e0b" : "#38bdf8";
        row.innerHTML = `
          <span class="phase-dot" style="background:${color}"></span>
          <div class="list-row-main"><div class="list-row-title">${it.msg}</div></div>
          <span class="mono sm-text muted-text">${formatHms(it.sec)}</span>
        `;
        row.addEventListener("click", () => {
          state.selectedPhaseId = it.phaseId;
          seekGlobal(it.sec);
          switchInspectorTab("l1");
          renderAll();
          document.getElementById("modalQc").classList.add("hidden");
        });
        list.appendChild(row);
      }
    }
    document.getElementById("modalQc").classList.remove("hidden");
  });

  // Export Modal
  document.getElementById("btnExport").addEventListener("click", async () => {
    const modal = document.getElementById("modalExport");
    const body = document.getElementById("exportModalBody");
    body.innerHTML = "正在同步并生成标准 Benchmark 文件包...";
    modal.classList.remove("hidden");
    try {
      const res = guidedHost ? await guidedHost.exportBundle() : await fetch(`/api/cases/${encodeURIComponent(state.caseId)}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(state.annotation),
      });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || "导出失败");
      body.innerHTML = `
        <p class="sm-text">已自动按 <code>VID001–VID${String(state.meta.video_count).padStart(3, "0")}</code> 分片边界切分对齐（<strong>精确 VFR Packet PTS 帧号对齐</strong>），写入本地目录：<br/><code class="mono">${data.export_dir}</code></p>
        <div class="sub-card">
          <div>有效手术阶段分片：<strong>${data.phase_count}</strong> 段 · 体外/非术野排除：<strong>${data.non_surgical_count}</strong> 段</div>
          <div class="mt-4">L2 原子关键事件：<strong>${data.key_event_count}</strong> 条 · L3 并发动作：<strong>${data.l3_action_count}</strong> 条 · 遮挡区间：<strong>${data.l3_uncertain_count}</strong> 条</div>
        </div>
        ${data.files
          .map(
            (f) => `<div class="export-file-row">
              <span class="mono">${f.name}</span>
              <a href="${f.url}" download="${f.name}">下载文件</a>
            </div>`
          )
          .join("")}
      `;
    } catch (err) {
      body.innerHTML = `<div style="color:#ef4444">导出失败：${err.message}</div>`;
    }
  });

  // Help Modal
  document.getElementById("btnHelp").addEventListener("click", () => {
    document.getElementById("modalHelp").classList.remove("hidden");
  });

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    const tag = document.activeElement?.tagName;
    const isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      if (!isTyping) {
        e.preventDefault();
        if (e.shiftKey) doRedo();
        else doUndo();
      }
      return;
    }

    if (isTyping) return;

    if (e.code === "Space") {
      e.preventDefault();
      togglePlayPause();
    } else if (e.key.toLowerCase() === "k") {
      e.preventDefault();
      splitPhaseAtPlayhead();
    } else if (e.key.toLowerCase() === "o") {
      e.preventDefault();
      markCurrentPhaseOutOfBody();
    } else if (e.key.toLowerCase() === "e") {
      e.preventDefault();
      switchInspectorTab("l2");
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      videoEl.pause();
      seekGlobal(state.globalTime - (e.shiftKey ? 5 : 0.2), false);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      videoEl.pause();
      seekGlobal(state.globalTime + (e.shiftKey ? 5 : 0.2), false);
    } else if (e.key.toLowerCase() === "j") {
      e.preventDefault();
      seekGlobal(state.globalTime - 5);
    } else if (e.key.toLowerCase() === "l") {
      e.preventDefault();
      seekGlobal(state.globalTime + 5);
    } else if (e.key === "[") {
      e.preventDefault();
      state.l3DraftStart = Math.round(state.globalTime * 5) / 5;
      switchInspectorTab("l3");
      renderL3Panel();
      showToast(`L3 起点设为 ${formatHms(state.l3DraftStart, true)}`);
    } else if (e.key === "]") {
      e.preventDefault();
      state.l3DraftEnd = Math.round(state.globalTime * 5) / 5;
      switchInspectorTab("l3");
      renderL3Panel();
      showToast(`L3 终点设为 ${formatHms(state.l3DraftEnd, true)}`);
    } else if (e.key === "?" || (e.shiftKey && e.key === "/")) {
      document.getElementById("modalHelp").classList.toggle("hidden");
    } else if (/^[0-9]$/.test(e.key)) {
      const def = (getCurrentPack()?.key_events || []).find((ev) => ev.shortcut === e.key);
      if (def) {
        e.preventDefault();
        dropKeyEvent(def.id);
      }
    }
  });
}

function bindCustomChipAdd(inputId, btnId, onAdd) {
  const input = document.getElementById(inputId);
  const submit = () => {
    const val = input.value.trim();
    if (!val) return;
    input.value = "";
    onAdd(val);
  };
  document.getElementById(btnId).addEventListener("click", submit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submit();
    }
  });
}

/* ==================== Bootstrap ==================== */

async function bootstrap() {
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
      state.selectedPhaseId = phaseId;
      switchInspectorTab("l1");
      if (jumpToStart) {
        const ph = getSelectedPhase();
        if (ph) seekGlobal(ph.start_sec);
      }
      renderL1Panel();
      timeline.render(state);
    },
    onBoundaryDragStart: () => {
      pushUndo();
    },
    onBoundaryDragMove: (leftIdx, rightIdx, sec) => {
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
      scheduleSave();
      renderQcBadge();
    },
    onSelectEvent: (evId) => {
      state.selectedEventId = evId;
      switchInspectorTab("l2");
      const ev = state.annotation.key_events.find((x) => x.id === evId);
      if (ev) seekGlobal(ev.sec);
      renderL2Panel();
      timeline.render(state);
    },
    onSelectL3: (actId) => {
      switchInspectorTab("l3");
      loadL3IntoForm(actId);
    },
  });

  setupVideoEvents();
  bindUiEvents();

  const [packsRes, casesRes] = await Promise.all([fetch(guidedHost ? "/api/studio/packs" : "/api/packs"), fetch("/api/cases")]);
  state.packsData = await packsRes.json();
  const casesPayload = await casesRes.json();
  state.cases = casesPayload.cases || [];

  // Populate pack selector grouped by surgical specialty (loaded dynamically from procedure_packs/*.json)
  const packSel = document.getElementById("packSelect");
  packSel.innerHTML = "";
  const bySpec = new Map();
  for (const p of Object.values(state.packsData.packs)) {
    const spec = p.specialty_zh || "其他腹腔镜术式";
    if (!bySpec.has(spec)) bySpec.set(spec, []);
    bySpec.get(spec).push(p);
  }
  for (const [spec, list] of bySpec.entries()) {
    const og = document.createElement("optgroup");
    og.label = spec;
    for (const p of list) {
      const opt = document.createElement("option");
      opt.value = p.pack_id;
      opt.textContent = p.short_zh || p.short_name_zh || p.name_zh;
      og.appendChild(opt);
    }
    packSel.appendChild(og);
  }

  // Populate case selector
  const caseSel = document.getElementById("caseSelect");
  caseSel.innerHTML = "";
  for (const c of state.cases) {
    const opt = document.createElement("option");
    opt.value = c.case_id;
    opt.textContent = `${c.display_name} (${c.video_count}段)`;
    caseSel.appendChild(opt);
  }

  initL3Controls();

  if (state.cases.length > 0) {
    const first = guidedHost ? guidedHost.initialCase() : state.cases[0].case_id;
    caseSel.value = first;
    await loadCase(first);
    guidedHost?.ready();
  } else {
    showToast("未在 data/ 目录发现任何 .mp4 视频病例", 5000);
  }
}

if (location.pathname === "/fine") {
  const { createFineHost } = await import("/static/fine.mjs");
  guidedHost = createFineHost({ state, videoEl, applyUiMode, switchInspectorTab, seekGlobal, rebuildPackMaps });
  bootstrap().catch(guidedHost.failBoot);
} else {
  bootstrap();
}
