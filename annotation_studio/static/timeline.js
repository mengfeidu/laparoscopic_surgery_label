/**
 * Multi-track interactive surgical timeline engine.
 * Supports adaptive ruler, filmstrip preview, clip boundaries, seamless L1 phase
 * boundary dragging, L2 event pins, and collapsible L3 concurrent action tracks.
 */

export function formatHms(sec, withDec = false) {
  const s = Math.max(0, Number(sec) || 0);
  const totalTenth = Math.round(s * 10);
  const tenth = totalTenth % 10;
  const totalSec = Math.floor(totalTenth / 10);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const rem = totalSec % 60;
  const base = `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  return withDec ? `${base}.${tenth}` : base;
}

export function formatShortDur(sec) {
  const s = Math.max(0, Math.round(sec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  if (m >= 60) {
    const h = Math.floor(m / 60);
    return `${h}h${String(m % 60).padStart(2, "0")}m`;
  }
  return m > 0 ? `${m}m${String(r).padStart(2, "0")}s` : `${r}s`;
}

/** Put overlapping actions on separate rows. Returns {rows: Map(id -> row), count}. */
export function packLanes(actions) {
  const ends = [];
  const rows = new Map();
  for (const a of [...actions].sort((x, y) => x.start_sec - y.start_sec || x.end_sec - y.end_sec)) {
    let row = ends.findIndex((end) => end <= a.start_sec + 1e-6);
    if (row < 0) row = ends.length;
    ends[row] = a.end_sec;
    rows.set(a.id, row);
  }
  return { rows, count: ends.length };
}

export class SurgicalTimeline {
  constructor(callbacks) {
    this.cb = callbacks;
    this.scrollEl = document.getElementById("timelineScroll");
    this.contentEl = document.getElementById("timelineContent");
    this.rulerEl = document.getElementById("trackRuler");
    this.filmEl = document.getElementById("trackFilmstrip");
    this.phasesEl = document.getElementById("trackPhases");
    this.eventsEl = document.getElementById("trackEvents");
    this.playheadEl = document.getElementById("playhead");

    this.zoom = 1.0;
    this.totalDur = 1;
    this.meta = null;
    this.thumbs = [];
    this.nsCandidates = [];
    this.l3Expanded = false;
    this._scrubbing = false;
    this._draggingBoundary = null;

    this._bindInteractions();
  }

  _bindInteractions() {
    // Scrubbing on ruler or filmstrip
    const startScrub = (e) => {
      if (e.button !== 0) return;
      this._scrubbing = true;
      this._seekFromClientX(e.clientX);
    };
    this.rulerEl.addEventListener("mousedown", startScrub);
    this.filmEl.addEventListener("mousedown", startScrub);

    window.addEventListener("mousemove", (e) => {
      if (this._scrubbing) {
        this._seekFromClientX(e.clientX);
      } else if (this._draggingBoundary) {
        this._onBoundaryDrag(e.clientX);
      }
    });

    window.addEventListener("mouseup", () => {
      if (this._scrubbing) {
        this._scrubbing = false;
      }
      if (this._draggingBoundary) {
        const info = this._draggingBoundary;
        this._draggingBoundary = null;
        this.cb.onBoundaryDragEnd(info);
      }
    });

    // Alt/Ctrl/Meta + wheel to zoom around cursor
    this.scrollEl.addEventListener(
      "wheel",
      (e) => {
        if (e.altKey || e.ctrlKey || e.metaKey) {
          e.preventDefault();
          const rect = this.scrollEl.getBoundingClientRect();
          const cursorOffset = e.clientX - rect.left;
          const timeAtCursor = this.pxToSec(this.scrollEl.scrollLeft + cursorOffset);
          const factor = e.deltaY < 0 ? 1.25 : 0.8;
          this.setZoom(this.zoom * factor, timeAtCursor, cursorOffset);
        }
      },
      { passive: false }
    );

    window.addEventListener("resize", () => {
      if (this.meta) this.cb.onRequestRender();
    });
  }

  getContentWidth() {
    const base = Math.max(this.cb.minWidth ?? 600, this.scrollEl.clientWidth - 2);
    return Math.round(base * this.zoom);
  }

  secToPx(sec) {
    if (!this.totalDur) return 0;
    return (sec / this.totalDur) * this.getContentWidth();
  }

  pxToSec(px) {
    const w = this.getContentWidth();
    if (!w) return 0;
    return Math.max(0, Math.min(this.totalDur, (px / w) * this.totalDur));
  }

  _seekFromClientX(clientX) {
    const rect = this.contentEl.getBoundingClientRect();
    const x = clientX - rect.left;
    const sec = this.pxToSec(x);
    this.cb.onSeek(sec);
  }

  setZoom(newZoom, anchorSec = null, anchorViewportOffset = null) {
    const clamped = Math.max(1.0, Math.min(60.0, Number(newZoom) || 1.0));
    const rect = this.scrollEl.getBoundingClientRect();
    const focusSec = anchorSec !== null ? anchorSec : this.pxToSec(this.scrollEl.scrollLeft + rect.width / 2);
    const offset = anchorViewportOffset !== null ? anchorViewportOffset : rect.width / 2;

    this.zoom = clamped;
    this.cb.onZoomChange(this.zoom);
    this.cb.onRequestRender();

    const newX = this.secToPx(focusSec);
    this.scrollEl.scrollLeft = Math.max(0, newX - offset);
  }

  focusWindow(startSec, endSec, padRatio = 0.15) {
    const dur = Math.max(8.0, (endSec - startSec) * (1 + padRatio * 2));
    const targetZoom = Math.max(1.0, Math.min(60.0, this.totalDur / dur));
    const center = (startSec + endSec) / 2;
    this.setZoom(targetZoom, center, this.scrollEl.clientWidth / 2);
  }

  setStageTracks(stage) {
    // Stage-scoped clean timeline:
    // l1: ruler + film + phases ONLY
    // l2: ruler + film + phases (context) + events
    // l3: ruler + film + phases (context) + events (context) + L3 concurrent tracks
    const showL2 = stage === "l2" || stage === "l3";
    const showL3 = stage === "l3";
    this.l3Expanded = showL3;
    document.getElementById("app").classList.toggle("l3-expanded", showL3);
    document.querySelectorAll("[data-l2-row], [data-l2-track]").forEach((el) => {
      el.classList.toggle("hidden", !showL2);
    });
    document.querySelectorAll("[data-l3-row], [data-l3-track]").forEach((el) => {
      el.classList.toggle("hidden", !showL3);
    });
  }

  updatePlayhead(globalSec, autoFollow = false) {
    const x = this.secToPx(globalSec);
    this.playheadEl.style.left = `${x}px`;
    if (autoFollow) {
      const left = this.scrollEl.scrollLeft;
      const w = this.scrollEl.clientWidth;
      if (x < left + 20 || x > left + w - 40) {
        this.scrollEl.scrollLeft = Math.max(0, x - w * 0.25);
      }
    }
  }

  render(state) {
    this.meta = state.meta;
    this.totalDur = state.meta ? state.meta.total_duration_sec : 1;
    this.thumbs = state.thumbs || [];
    this.nsCandidates = state.nsCandidates || [];

    const totalW = this.getContentWidth();
    this.contentEl.style.width = `${totalW}px`;

    this._renderRuler(totalW);
    this._renderFilmstrip(totalW);
    this._renderPhases(state, totalW);
    this._renderEvents(state, totalW);
    if (this.l3Expanded) {
      this._renderL3Tracks(state, totalW);
    }
    this.updatePlayhead(state.globalTime, false);
  }

  _renderRuler(totalW) {
    this.rulerEl.innerHTML = "";
    const pxPerSec = totalW / this.totalDur;
    const stepCandidates = [5, 10, 15, 30, 60, 120, 300, 600, 900];
    let step = 600;
    for (const c of stepCandidates) {
      if (c * pxPerSec >= 72) {
        step = c;
        break;
      }
    }
    const frag = document.createDocumentFragment();
    for (let t = 0; t <= this.totalDur; t += step) {
      const tick = document.createElement("div");
      tick.className = "tick-mark";
      tick.style.left = `${(t / this.totalDur) * totalW}px`;
      tick.textContent = formatHms(t);
      frag.appendChild(tick);
    }

    // Clip boundaries across ruler
    if (this.meta) {
      for (const v of this.meta.videos) {
        const x = (v.global_start_sec / this.totalDur) * totalW;
        const line = document.createElement("div");
        line.className = "clip-boundary-line";
        line.style.left = `${x}px`;
        const tag = document.createElement("span");
        tag.className = "clip-boundary-tag";
        tag.textContent = v.video_id;
        line.appendChild(tag);
        frag.appendChild(line);
      }
    }
    this.rulerEl.appendChild(frag);
  }

  _renderFilmstrip(totalW) {
    this.filmEl.innerHTML = "";
    const frag = document.createDocumentFragment();

    // Choose tile spacing so thumbnails fill cleanly without excessive DOM nodes
    const targetTileW = 78;
    const maxTiles = Math.max(12, Math.floor(totalW / targetTileW));
    const count = this.thumbs.length;
    if (count > 0) {
      const stride = Math.max(1, Math.ceil(count / maxTiles));
      const tileW = Math.max(44, Math.min(96, totalW / Math.ceil(count / stride)));
      for (let i = 0; i < count; i += stride) {
        const th = this.thumbs[i];
        const img = document.createElement("img");
        img.className = "thumb-tile";
        img.loading = "lazy";
        img.src = th.url;
        img.style.left = `${(th.global_sec / this.totalDur) * totalW}px`;
        img.style.width = `${tileW}px`;
        img.title = `${th.video_id} · ${formatHms(th.global_sec)}${th.is_non_surgical ? " · " + th.non_surgical_reason : ""}`;
        frag.appendChild(img);
      }
    }

    // Unbiased non-surgical candidate highlights
    for (const c of this.nsCandidates) {
      const band = document.createElement("div");
      band.className = "ns-candidate-band";
      band.style.left = `${(c.start_sec / this.totalDur) * totalW}px`;
      band.style.width = `${Math.max(4, ((c.end_sec - c.start_sec) / this.totalDur) * totalW)}px`;
      band.title = `疑似非术野段：${c.reason} (${formatHms(c.start_sec)}–${formatHms(c.end_sec)})`;
      frag.appendChild(band);
    }

    // Subtle clip lines
    if (this.meta) {
      for (const v of this.meta.videos) {
        if (v.video_index === 1) continue;
        const line = document.createElement("div");
        line.className = "clip-boundary-line";
        line.style.left = `${(v.global_start_sec / this.totalDur) * totalW}px`;
        frag.appendChild(line);
      }
    }

    this.filmEl.appendChild(frag);
  }

  _renderPhases(state, totalW) {
    this.phasesEl.innerHTML = "";
    const phases = state.annotation.phases || [];
    const phaseMap = state.phaseDefMap || {};
    const frag = document.createDocumentFragment();

    phases.forEach((ph, idx) => {
      const left = (ph.start_sec / this.totalDur) * totalW;
      const width = Math.max(4, ((ph.end_sec - ph.start_sec) / this.totalDur) * totalW);
      const def = phaseMap[ph.standard_phase_code];

      const block = document.createElement("div");
      block.className = "phase-block";
      if (!ph.standard_phase_code) block.classList.add("unassigned");
      if (ph.id === state.selectedPhaseId) block.classList.add("selected");
      block.style.left = `${left}px`;
      block.style.width = `${width}px`;
      if (def) {
        block.style.background = `${def.color}28`;
        block.style.borderLeft = `3px solid ${def.color}`;
        block.style.color = "var(--text)";
      }

      const title = document.createElement("div");
      title.className = "phase-block-title";
      const tierPrefix = ph.precision_tier === "high_precision_key_window" ? "★精标 · " : "";
      title.textContent = tierPrefix + (ph.phase_name_zh || (def ? def.short_zh || def.name_zh : "未分类阶段（在右侧点选阶段类别）"));
      block.appendChild(title);

      if (width > 56) {
        const sub = document.createElement("div");
        sub.className = "phase-block-sub";
        const tags = [...(ph.instruments || []).slice(0, 2), ...(ph.anatomy || []).slice(0, 2)];
        sub.textContent = `${formatShortDur(ph.end_sec - ph.start_sec)}${tags.length ? " · " + tags.join("/") : ""}`;
        block.appendChild(sub);
      }

      block.addEventListener("click", (e) => {
        e.stopPropagation();
        this.cb.onSelectPhase(ph.id, false);
      });
      block.addEventListener("dblclick", (e) => {
        e.stopPropagation();
        this.cb.onSelectPhase(ph.id, true);
      });

      // Drag handle on right edge (between idx and idx+1)
      if (idx < phases.length - 1) {
        const handle = document.createElement("div");
        handle.className = "phase-handle";
        handle.title = "拖动调整相邻阶段边界（实时预览）";
        handle.addEventListener("mousedown", (e) => {
          e.stopPropagation();
          e.preventDefault();
          handle.classList.add("dragging");
          this._draggingBoundary = { leftIdx: idx, rightIdx: idx + 1, handleEl: handle };
          this.cb.onBoundaryDragStart();
        });
        block.appendChild(handle);
      }

      frag.appendChild(block);
    });

    this.phasesEl.appendChild(frag);
  }

  _onBoundaryDrag(clientX) {
    const rect = this.contentEl.getBoundingClientRect();
    const x = clientX - rect.left;
    const sec = Math.round(this.pxToSec(x) * 5) / 5; // snap to 0.2s (5Hz)
    this.cb.onBoundaryDragMove(this._draggingBoundary.leftIdx, this._draggingBoundary.rightIdx, sec);
  }

  _renderEvents(state, totalW) {
    this.eventsEl.innerHTML = "";
    const evList = state.annotation.key_events || [];
    const evDefMap = state.eventDefMap || {};
    const frag = document.createDocumentFragment();

    for (const ev of evList) {
      const def = evDefMap[ev.type_id] || { color: "#ec4899", label_zh: ev.label_zh };
      const pin = document.createElement("div");
      pin.className = "event-pin";
      if (ev.id === state.selectedEventId) pin.classList.add("selected");
      pin.style.left = `${(ev.sec / this.totalDur) * totalW}px`;
      pin.style.background = def.color;
      pin.title = `${formatHms(ev.sec, true)} · ${ev.label_zh}${ev.target_zh ? " (" + ev.target_zh + ")" : ""}${ev.note_zh ? " · " + ev.note_zh : ""}`;
      pin.addEventListener("click", (e) => {
        e.stopPropagation();
        this.cb.onSelectEvent(ev.id);
      });
      frag.appendChild(pin);
    }

    this.eventsEl.appendChild(frag);
  }

  _renderL3Tracks(state, totalW) {
    const trackEl = document.getElementById("trackL3");
    trackEl.replaceChildren();
    const actions = state.annotation.l3_actions || [];
    const { rows, count } = packLanes(actions);
    const laneHeight = trackEl.clientHeight / Math.max(3, count);

    for (const fw of state.annotation.l3_focus_windows || []) {
      const bg = document.createElement("div");
      bg.className = "focus-window-bg";
      bg.style.left = `${(fw.start_sec / this.totalDur) * totalW}px`;
      bg.style.width = `${Math.max(3, ((fw.end_sec - fw.start_sec) / this.totalDur) * totalW)}px`;
      trackEl.append(bg);
    }
    // The interval being edited, shown before it is saved.
    if (state.l3DraftStart !== null && state.l3DraftEnd !== null) {
      const draft = document.createElement("div");
      draft.className = "l3-draft";
      draft.style.left = `${(state.l3DraftStart / this.totalDur) * totalW}px`;
      draft.style.width = `${Math.max(3, ((state.l3DraftEnd - state.l3DraftStart) / this.totalDur) * totalW)}px`;
      trackEl.append(draft);
    }
    for (const act of actions) {
      const bar = document.createElement("button");
      bar.type = "button";
      bar.className = "l3-bar" + (act.track === "uncertain" ? " uncertain" : "") + (act.id === state.selectedL3Id ? " selected" : "");
      bar.style.left = `${(act.start_sec / this.totalDur) * totalW}px`;
      bar.style.width = `${Math.max(6, ((act.end_sec - act.start_sec) / this.totalDur) * totalW)}px`;
      bar.style.top = `${rows.get(act.id) * laneHeight + 1}px`;
      bar.style.height = `${laneHeight - 2}px`;
      bar.textContent = this.cb.describeL3(act);
      bar.title = `${formatHms(act.start_sec, true)}–${formatHms(act.end_sec, true)} | ${bar.textContent}`;
      bar.addEventListener("click", (e) => {
        e.stopPropagation();
        this.cb.onSelectL3(act.id);
      });
      trackEl.append(bar);
    }
  }
}
