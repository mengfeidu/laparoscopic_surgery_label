/**
 * Step 3 (L3): one interval + instrument · verb · target, all picked from fixed buttons.
 * Common buttons come from the confirmed procedure pack; the rest of the vocabulary sits under "更多".
 */
import { formatHms } from "./timeline.js";

const KINDS = ["instruments", "verbs", "targets"];
const FIELD = { instruments: "instrument_code", verbs: "action_code", targets: "direct_target_code" };
const PLACEHOLDER = { instruments: "器械", verbs: "动作", targets: "目标组织" };
const IDLE = "idle_no_action";
const NO_TARGET = "null_target";
const OTHER_TARGET = "other_anatomy";
const EVENT_PAD_SEC = 2; // Interval proposed on each side of an L2 key event.
const EVENT_LINK_SEC = 15; // An action further away than this no longer belongs to the event.

// What the L2 record itself states. Anything L2 did not record stays empty for the doctor to pick.
const METHOD_PREFILL = {
  clip: ["clip_applier", "clip"],
  scissors: ["scissors", "cut"],
  ultrasonic: ["ultrasonic_shears", "energy_dissect"],
  monopolar_hook: ["electrocautery_hook", "energy_dissect"],
  stapler: ["stapler", "staple"],
  suture: ["needle_holder", ""],
  vascular_clamp_tape: ["vascular_clamp", "clamp_unclamp"],
  bipolar_ligasure: ["", "coagulate"],
  compression_gauze: ["", "compress"],
};
const TYPE_PREFILL = {
  structure_transected: ["", "cut"],
  cbd_incision: ["", "cut"],
  stapler_fired: ["stapler", "staple"],
  occlusion_changed: ["vascular_clamp", "clamp_unclamp"],
  device_positioned: ["", "place_material"],
  stone_extracted: ["", "explore_extract_stone"],
};

// Longer words first, so "胆囊管" is never read as "胆囊".
const TARGET_WORDS = [
  ["肝十二指肠韧带", "hepatoduodenal_ligament"], ["胆总管切口", "cbd_incision"], ["第一肝门", "hepatoduodenal_ligament"],
  ["胆囊动脉", "cystic_artery"], ["胆囊管", "cystic_duct"], ["胆囊床", "liver_bed"], ["胆囊板", "cystic_plate"],
  ["阑尾系膜", "mesoappendix"], ["阑尾动脉", "mesoappendix"], ["子宫动脉", "uterine_artery"], ["子宫动静脉", "uterine_artery"],
  ["阴道残端", "vaginal_cuff"], ["阴道穹窿", "vaginal_cuff"], ["T型引流管", "t_tube"], ["T管", "t_tube"], ["引流管", "drain_tube"],
  ["胆总管", "common_bile_duct"], ["肝静脉", "hepatic_vein"], ["门静脉", "portal_vein"], ["肝断面", "liver_parenchyma"],
  ["Glisson", "glisson_pedicle"], ["肝蒂", "glisson_pedicle"], ["脾蒂", "splenic_hilum"], ["脾动脉", "artery"],
  ["肾动静脉", "renal_vessels"], ["肾动脉", "renal_vessels"], ["肾静脉", "renal_vessels"], ["肾蒂", "renal_vessels"],
  ["吻合口", "anastomosis"], ["输尿管", "ureter"], ["十二指肠", "duodenum"], ["结石", "gallstone"], ["补片", "mesh"],
  ["疝囊", "hernia_sac"], ["腹膜", "peritoneum"], ["标本", "specimen"], ["膀胱", "bladder"], ["胆囊", "gallbladder"],
  ["阑尾", "appendix"], ["子宫", "uterus"], ["脾脏", "spleen"],
];

/** Return one target code, or "" when the L2 text names several structures or none we know. */
export function targetFromText(text, targets = []) {
  const value = String(text || "").trim();
  const exact = targets.find((t) => shortLabel(t.label_zh) === value);
  if (exact) return exact.code;
  const known = new Set(targets.map((t) => t.code));
  const codes = value.split(/[/／、]/).map((part) => {
    if (/结石/.test(part)) return "gallstone";
    if (/标本/.test(part)) return "specimen";
    return TARGET_WORDS.find(([word]) => part.includes(word))?.[1] || "";
  });
  return codes.length && codes.every((c) => c && c === codes[0]) && known.has(codes[0]) ? codes[0] : "";
}

export function prefillFromEvent(ev, targets = []) {
  const [instrument, verb] =
    ev.type_id === "specimen_status_changed" ? ["", ev.result === "packed" ? "pack" : ev.result === "extracted" ? "retrieve" : ""]
    : METHOD_PREFILL[ev.method] || TYPE_PREFILL[ev.type_id] || ["", ""];
  // A check, a bleed or a finished repair is a finding, not an instrument acting on that target.
  const target = instrument || verb ? targetFromText(ev.target_zh, targets) : "";
  return { instruments: instrument, verbs: verb, targets: target };
}

export function shortLabel(label) {
  return String(label || "").replace(/\s*\([a-zA-Z_]+\)$/, "");
}

function make(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  if (tag === "button") el.type = "button";
  return el;
}

const $ = (id) => document.getElementById(id);
const snap = (sec) => Math.round(sec * 5) / 5;

export function createL3Panel(ctx) {
  const { state } = ctx;
  let vocab = null;
  let labels = {};
  let rules = {};
  let pick = { instruments: "", verbs: "", targets: "" };
  let prefilled = false;
  let expanded = { instruments: false, verbs: false, targets: false };

  const actions = () => state.annotation.l3_actions || [];
  const events = () => state.annotation.key_events || [];

  function clearPick() {
    pick = { instruments: "", verbs: "", targets: "" };
    prefilled = false;
    expanded = { instruments: false, verbs: false, targets: false };
    $("l3TargetDetail").value = "";
  }

  function resetForCase() {
    state.selectedL3Id = null;
    state.l3LinkedEventId = null;
    state.l3LinkedPhaseId = null;
    state.l3DraftStart = null;
    state.l3DraftEnd = null;
    clearPick();
  }

  function describe(act) {
    if (act.track === "uncertain") return "看不清" + (act.result_zh ? `：${act.result_zh}` : "");
    const name = (kind) => {
      const code = act[FIELD[kind]];
      if (kind === "targets" && code === OTHER_TARGET && act.target_detail_zh) return act.target_detail_zh;
      return labels[kind]?.[code] || code || "未填";
    };
    return `${name("instruments")} · ${name("verbs")} → ${name("targets")}`;
  }

  /* ---------- Vocabulary columns ---------- */

  function commonCodes(kind) {
    if (kind === "verbs" && pick.instruments && vocab.instrument_verbs[pick.instruments]) {
      return [...vocab.instrument_verbs[pick.instruments], IDLE];
    }
    return ctx.getCurrentPack().l3_common[kind];
  }

  function choose(kind, code) {
    pick[kind] = pick[kind] === code ? "" : code;
    if (kind === "instruments" && pick.instruments) {
      const typical = vocab.instrument_verbs[pick.instruments];
      if (typical && pick.verbs !== IDLE && !typical.includes(pick.verbs)) pick.verbs = typical.length === 1 ? typical[0] : "";
      expanded.verbs = false;
    }
    if (kind === "verbs") {
      if (pick.verbs === IDLE) pick.targets = NO_TARGET;
      else if (pick.targets === NO_TARGET) pick.targets = "";
    }
    prefilled = false;
    renderEditor();
    if (kind === "targets" && pick.targets === OTHER_TARGET) $("l3TargetDetail").focus();
  }

  function optionButton(kind, item) {
    const btn = make("button", "l3-opt" + (pick[kind] === item.code ? " active" : ""), labels[kind][item.code]);
    btn.dataset.code = item.code;
    btn.setAttribute("aria-pressed", String(pick[kind] === item.code));
    btn.title = item.rule ? `${item.label_zh}：${item.rule}` : item.label_zh;
    btn.addEventListener("click", () => choose(kind, item.code));
    return btn;
  }

  function renderColumn(kind) {
    const box = $("l3Col_" + kind);
    // Rebuilding the buttons drops focus, so give it back to the same option.
    const focused = box.contains(document.activeElement) ? document.activeElement.dataset.code : "";
    box.replaceChildren();
    const byCode = new Map(vocab[kind].map((item) => [item.code, item]));
    const shown = commonCodes(kind).filter((code) => byCode.has(code));
    if (pick[kind] && !shown.includes(pick[kind]) && byCode.has(pick[kind])) shown.push(pick[kind]);
    for (const code of shown) box.append(optionButton(kind, byCode.get(code)));

    const rest = vocab[kind].filter((item) => !shown.includes(item.code));
    if (rest.length) {
      const more = make("button", "l3-more", expanded[kind] ? "收起" : `更多 ${rest.length} 项`);
      more.dataset.code = "__more__";
      more.setAttribute("aria-expanded", String(expanded[kind]));
      more.addEventListener("click", () => { expanded[kind] = !expanded[kind]; renderColumn(kind); });
      box.append(more);
      if (expanded[kind]) {
        let group = "";
        for (const item of rest) {
          if (item.group && item.group !== group) box.append(make("div", "l3-group", (group = item.group)));
          box.append(optionButton(kind, item));
        }
      }
    }
    if (focused) box.querySelector(`[data-code="${focused}"]`)?.focus({ preventScroll: true });
  }

  /* ---------- Rendering ---------- */

  function renderEditor() {
    const { l3DraftStart: start, l3DraftEnd: end } = state;
    $("l3StartHms").textContent = start === null ? "未设" : formatHms(start, true);
    $("l3EndHms").textContent = end === null ? "未设" : formatHms(end, true);
    $("l3Duration").textContent = start !== null && end !== null && end > start ? `${(end - start).toFixed(1)} 秒` : "";
    for (const id of ["l3StartHms", "l3StartBack", "l3StartFwd"]) $(id).disabled = start === null;
    for (const id of ["l3EndHms", "l3EndBack", "l3EndFwd"]) $(id).disabled = end === null;

    KINDS.forEach(renderColumn);
    const rule = rules[pick.verbs];
    $("l3VerbRuleHint").textContent = rule ? `${labels.verbs[pick.verbs]}：${rule}` : "选中动作后，这里显示它的判定标准";
    $("l3DetailRow").classList.toggle("hidden", pick.targets !== OTHER_TARGET);

    KINDS.forEach((kind) => {
      const slot = $("l3Slot_" + kind);
      slot.textContent = pick[kind] ? labels[kind][pick[kind]] : PLACEHOLDER[kind];
      slot.classList.toggle("empty", !pick[kind]);
    });
    $("l3PrefillNote").classList.toggle("hidden", !prefilled);
    const selected = actions().find((a) => a.id === state.selectedL3Id);
    $("btnSaveL3").textContent = selected ? "保存修改" : "保存";
    $("btnDeleteL3").classList.toggle("hidden", !selected);
    $("btnResetL3Form").classList.toggle("hidden", !selected);
    $("btnL3Uncertain").classList.toggle("hidden", !!selected && selected.track !== "uncertain");
    $("l3EditorTitle").textContent = selected ? "修改这条三元组" : "点选三元组";
  }

  function renderList() {
    const linkedEvent = events().find((e) => e.id === state.l3LinkedEventId);
    const linkedPhase = (state.annotation.phases || []).find((p) => p.id === state.l3LinkedPhaseId);
    const shown = linkedEvent ? actions().filter((a) => a.linked_event_id === linkedEvent.id)
      : linkedPhase ? actions().filter((a) => a.linked_phase_id === linkedPhase.id) : actions();
    $("l3CountLabel").textContent = linkedEvent || linkedPhase ? `当前 ${shown.length} 条 / 共 ${actions().length} 条` : `${actions().length} 条`;
    $("btnL3ShowAllActions").classList.toggle("hidden", !linkedEvent && !linkedPhase);
    const box = $("l3ActionList");
    box.replaceChildren();
    for (const act of shown) {
      const row = make("button", "list-row l3-saved" + (act.id === state.selectedL3Id ? " active" : ""));
      row.append(make("span", "list-row-title", describe(act)),
        make("span", "mono sm-text muted-text", `${formatHms(act.start_sec, true)}–${formatHms(act.end_sec, true)}`));
      row.addEventListener("click", () => load(act.id));
      box.append(row);
    }
    if (!shown.length) box.append(make("div", "muted-text sm-text", "还没有三元组"));
  }

  function render() {
    if (state.selectedL3Id && !actions().some((a) => a.id === state.selectedL3Id)) state.selectedL3Id = null;
    renderEditor();
    renderList();
  }

  function refresh() {
    render();
    ctx.getTimeline()?.render(state);
  }

  /* ---------- Navigation from L1 / L2 ---------- */

  function focusEvent(ev) {
    const total = state.meta.total_duration_sec;
    state.selectedL3Id = null;
    state.selectedEventId = ev.id;
    state.l3LinkedEventId = ev.id;
    state.l3LinkedPhaseId = ctx.getPhaseAtTime(ev.sec)?.id || null;
    // Another instrument in the same moment starts from the interval already checked by the doctor.
    const last = actions().filter((a) => a.linked_event_id === ev.id).at(-1);
    state.l3DraftStart = last ? last.start_sec : snap(Math.max(0, ev.sec - EVENT_PAD_SEC));
    state.l3DraftEnd = last ? last.end_sec : Math.min(total, snap(ev.sec + EVENT_PAD_SEC));
    clearPick();
    // Prefill only the first triplet of an event; further ones describe other instruments.
    if (!last) {
      pick = prefillFromEvent(ev, vocab.targets);
      prefilled = KINDS.some((kind) => pick[kind]);
    }
    ctx.seekGlobal(state.l3DraftStart, false);
    ctx.getTimeline()?.focusWindow(Math.max(0, ev.sec - EVENT_LINK_SEC), Math.min(total, ev.sec + EVENT_LINK_SEC), 0.1);
    refresh();
  }

  function focusPhase(ph) {
    state.selectedL3Id = null;
    state.selectedEventId = null;
    state.l3LinkedEventId = null;
    state.l3LinkedPhaseId = ph.id;
    state.l3DraftStart = null;
    state.l3DraftEnd = null;
    clearPick();
    ctx.seekGlobal(ph.start_sec, false);
    ctx.getTimeline()?.focusWindow(ph.start_sec, ph.end_sec, 0.12);
    refresh();
  }

  function load(id) {
    const act = actions().find((a) => a.id === id);
    if (!act) return;
    clearPick();
    state.selectedL3Id = act.id;
    state.l3DraftStart = act.start_sec;
    state.l3DraftEnd = act.end_sec;
    state.l3LinkedPhaseId = act.linked_phase_id || null;
    state.l3LinkedEventId = act.linked_event_id || null;
    state.selectedEventId = state.l3LinkedEventId;
    for (const kind of KINDS) pick[kind] = labels[kind][act[FIELD[kind]]] ? act[FIELD[kind]] : "";
    $("l3TargetDetail").value = act.target_detail_zh || "";
    ctx.seekGlobal(act.start_sec, false);
    refresh();
  }

  /* ---------- Editing ---------- */

  function setEdge(edge, sec) {
    const value = Math.max(0, Math.min(state.meta.total_duration_sec, snap(sec)));
    if (edge === "start") {
      state.l3DraftStart = value;
      if (state.l3DraftEnd !== null && state.l3DraftEnd <= value) state.l3DraftEnd = null;
    } else {
      state.l3DraftEnd = value;
      if (state.l3DraftStart !== null && state.l3DraftStart >= value) state.l3DraftStart = null;
    }
    renderEditor();
    ctx.getTimeline()?.render(state);
  }

  function nudge(edge, delta) {
    const key = edge === "start" ? "l3DraftStart" : "l3DraftEnd";
    const next = snap(state[key] + delta);
    if (edge === "start" ? state.l3DraftEnd !== null && next >= state.l3DraftEnd : state.l3DraftStart !== null && next <= state.l3DraftStart) return;
    setEdge(edge, next);
    ctx.seekGlobal(state[key], false);
  }

  function store(fields) {
    const { l3DraftStart: start, l3DraftEnd: end } = state;
    if (start === null || end === null || end <= start) {
      ctx.showToast("请先设好起点和终点：播放到位置后按 [ 和 ]");
      return;
    }
    const previous = actions().find((a) => a.id === state.selectedL3Id);
    const ev = events().find((e) => e.id === state.l3LinkedEventId);
    const linked = ev && ev.sec >= start - EVENT_LINK_SEC && ev.sec <= end + EVENT_LINK_SEC;
    // Spread first: attributes recorded by earlier versions (hand, medium …) survive an edit.
    const record = {
      ...previous,
      id: previous?.id || ctx.uid("l3"),
      start_sec: start,
      end_sec: end,
      linked_phase_id: ctx.getPhaseAtTime((start + end) / 2)?.id || "",
      linked_event_id: linked ? ev.id : "",
      ...fields,
    };
    const same = actions().some((a) => a.id !== record.id && a.start_sec === start && a.end_sec === end &&
      a.track !== "uncertain" && record.track !== "uncertain" &&
      KINDS.every((kind) => a[FIELD[kind]] === record[FIELD[kind]]) && (a.target_detail_zh || "") === (record.target_detail_zh || ""));
    if (same) {
      ctx.showToast("同一时间段已有相同的三元组，没有重复保存");
      return;
    }
    ctx.pushUndo();
    state.annotation.l3_actions = [...actions().filter((a) => a.id !== record.id), record]
      .sort((a, b) => a.start_sec - b.start_sec || a.end_sec - b.end_sec);
    // Keep the interval and the L2 link, so another instrument in the same moment takes three clicks.
    state.selectedL3Id = null;
    if (!linked) {
      state.selectedEventId = null;
      state.l3LinkedEventId = null;
      state.l3LinkedPhaseId = null;
    }
    clearPick();
    ctx.renderAll();
    ctx.scheduleSave();
    ctx.showToast(`已保存：${describe(record)}`);
  }

  function save() {
    const missing = KINDS.filter((kind) => !pick[kind]).map((kind) => PLACEHOLDER[kind]);
    if (missing.length) {
      ctx.showToast(`还没选：${missing.join("、")}`);
      return;
    }
    const detail = pick.targets === OTHER_TARGET ? $("l3TargetDetail").value.trim() : "";
    if (pick.targets === OTHER_TARGET && !detail) {
      ctx.showToast("选了“其他结构”，请写明是什么");
      $("l3TargetDetail").focus();
      return;
    }
    const previous = actions().find((a) => a.id === state.selectedL3Id);
    const fields = {
      // Video alone does not show which hand holds an instrument, so new records do not claim one.
      track: previous?.track && previous.track !== "uncertain" ? previous.track : "unspecified",
      instrument_code: pick.instruments,
      action_code: pick.verbs,
      direct_target_code: pick.targets,
    };
    if (detail || previous?.target_detail_zh) {
      fields.target_detail_zh = detail || (previous.direct_target_code === pick.targets ? previous.target_detail_zh : "");
    }
    if (previous?.track === "uncertain") fields.target_certainty = "visible_clear";
    store(fields);
  }

  function remove() {
    if (!state.selectedL3Id) return;
    ctx.pushUndo();
    state.annotation.l3_actions = actions().filter((a) => a.id !== state.selectedL3Id);
    state.selectedL3Id = null;
    clearPick();
    ctx.renderAll();
    ctx.scheduleSave();
    ctx.showToast("已删除，可点撤销恢复");
  }

  function onKey(e) {
    if (e.key === "[") setEdge("start", state.globalTime);
    else if (e.key === "]") setEdge("end", state.globalTime);
    // Enter picks a focused button; once it is picked (or nothing is focused), Enter saves.
    else if (e.key === "Enter" && (e.target === document.body || e.target.closest?.(".l3-opt.active"))) save();
    else return false;
    return true;
  }

  function init() {
    vocab = state.packsData.l3_ontology;
    labels = Object.fromEntries(KINDS.map((kind) => [kind, Object.fromEntries(vocab[kind].map((i) => [i.code, shortLabel(i.label_zh)]))]));
    rules = Object.fromEntries(vocab.verbs.map((v) => [v.code, v.rule]));

    $("btnL3BarStart").addEventListener("click", () => setEdge("start", state.globalTime));
    $("btnL3BarEnd").addEventListener("click", () => setEdge("end", state.globalTime));
    $("l3StartHms").addEventListener("click", () => ctx.seekGlobal(state.l3DraftStart, false));
    $("l3EndHms").addEventListener("click", () => ctx.seekGlobal(state.l3DraftEnd, false));
    $("l3StartBack").addEventListener("click", () => nudge("start", -0.2));
    $("l3StartFwd").addEventListener("click", () => nudge("start", 0.2));
    $("l3EndBack").addEventListener("click", () => nudge("end", -0.2));
    $("l3EndFwd").addEventListener("click", () => nudge("end", 0.2));
    $("btnSaveL3").addEventListener("click", save);
    $("btnDeleteL3").addEventListener("click", remove);
    $("btnL3Uncertain").addEventListener("click", () => store({
      track: "uncertain", instrument_code: null, action_code: null, direct_target_code: "", target_certainty: "uncertain",
    }));
    $("btnResetL3Form").addEventListener("click", () => {
      state.selectedL3Id = null;
      clearPick();
      refresh();
    });
    $("btnL3ShowAllActions").addEventListener("click", () => {
      state.selectedEventId = null;
      state.l3LinkedEventId = null;
      state.l3LinkedPhaseId = null;
      ctx.getTimeline()?.setZoom(1);
      refresh();
    });
    $("l3TargetDetail").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); save(); }
    });
  }

  return { init, render, resetForCase, clearPick, focusEvent, focusPhase, load, onKey, describe };
}
