import {clamp, clock, indexAt, mergeRanges, round} from './model.mjs';
import {$, esc, icon, notify, request} from './ui.mjs';

const video = $('video');
const viewport = $('viewport');
const track = $('track');
const scrub = $('scrub');
export class Player {
  constructor(onSegment, onCheckpoint) {
    this.onSegment = onSegment;
    this.onCheckpoint = onCheckpoint;
    this.time = 0;
    this.ready = false;
    this.frame = 0;
    this.thumbs = [];
    this.bindTransport();
    this.bindTimeline();
    new ResizeObserver(() => { if (this.doc) this.layout(); }).observe(viewport);
  }

  attach(meta, doc) {
    this.ready = false;
    this.meta = meta;
    this.doc = doc;
    this.duration = meta.total_duration_sec;
    this.thumbs = [];
    this.clip = null;
    this.index = -1;
    this.lastCheckpoint = performance.now();
    this.time = clamp(doc.guide.position, 0, this.duration);
    $('duration').textContent = ' / ' + clock(this.duration);
    scrub.max = this.duration;
    $('zoom').value = '0';
    this.loadAt(this.time);
    this.layout();
    this.thumbnails(meta);
  }

  async thumbnails(meta) {
    try {
      const result = await request('/api/cases/' + meta.case_id + '/thumbs');
      if (meta !== this.meta) return;
      this.thumbs = result.thumbs;
      this.film();
      if (result.status === 'running') setTimeout(() => {
        if (meta === this.meta) this.thumbnails(meta);
      }, 1800);
    } catch {
      if (meta === this.meta) notify('时间轴预览暂时无法载入，仍可正常播放和切分。');
    }
  }

  loadAt(t, play = false) {
    const clip = this.meta.videos.find(v => t < v.global_end_sec) || this.meta.videos.at(-1);
    if (clip !== this.clip) {
      this.collect();
      this.ready = false;
      this.clip = clip;
      this.resume = play;
      this.time = t;
      $('retryVideo').hidden = true;
      $('videoState').hidden = false;
      $('videoState').textContent = '正在载入视频…';
      video.src = '/api/cases/' + this.meta.case_id + '/video/' + encodeURIComponent(clip.video_id);
      video.load();
    } else if (this.ready) {
      video.currentTime = Math.max(0, t - clip.global_start_sec);
    }
    this.update(t, true);
  }

  collect() {
    if (!this.doc || !this.clip || !this.ready) return;
    const ranges = [...this.doc.guide.watched];
    const start = this.clip.global_start_sec;
    const played = video.played;
    for (let i = 0; i < played.length; i++) ranges.push([start + played.start(i), start + played.end(i)]);
    this.doc.guide.watched = mergeRanges(ranges, this.duration);
  }

  checkpoint() {
    if (!this.doc || !this.ready) return;
    this.lastCheckpoint = performance.now();
    const {position, watched} = this.doc.guide;
    this.collect();
    this.doc.guide.position = round(this.time);
    if (Math.abs(position - this.time) >= 0.001 ||
        JSON.stringify(watched) !== JSON.stringify(this.doc.guide.watched)) this.onCheckpoint();
  }

  pause() {
    this.resume = false;
    if (!video.paused) {
      video.pause();
      this.sync();
    }
    this.checkpoint();
  }

  async play() {
    if (!this.ready) { this.resume = true; return; }
    if (this.time >= this.duration - 0.001) this.loadAt(0, true);
    if (!this.ready) return;
    try { await video.play(); } catch (error) {
      if (error.name !== 'AbortError') notify('无法开始播放，请重新载入视频。');
    }
  }

  toggle() { if (video.paused) this.play(); else this.pause(); }

  seek(t, save = true) {
    if (!this.doc) return;
    this.pause();
    this.loadAt(clamp(t, 0, this.duration));
    if (save) this.checkpoint();
  }

  go(index) {
    const p = this.doc.phases[index];
    if (p) this.seek(p.start_sec);
  }

  update(t, follow = false) {
    this.time = clamp(t, 0, this.duration);
    const i = indexAt(this.doc.phases, this.time);
    const percent = this.time / this.duration;
    $('now').textContent = clock(this.time, true);
    scrub.value = this.time;
    scrub.setAttribute('aria-valuetext', clock(this.time, true));
    $('needle').style.left = 'calc(' + (percent * 100) + '% - ' + (percent * 2) + 'px)';
    if (follow && Number($('zoom').value) > 0) {
      const x = track.offsetWidth * percent;
      if (x < viewport.scrollLeft || x > viewport.scrollLeft + viewport.clientWidth - 3) {
        viewport.scrollLeft = x - viewport.clientWidth * 0.24;
      }
    }
    if (i !== this.index) {
      this.index = i;
      this.active();
      this.onSegment(i);
    }
  }

  active() {
    const count = this.doc.phases.length;
    $('currentSegment').textContent = `第 ${this.index + 1} / ${count} 段`;
    $('prev').disabled = this.index === 0;
    $('next').disabled = this.index === count - 1;
    $('merge').disabled = this.index === 0;
    for (const segment of $('lane').querySelectorAll('.segment')) {
      const selected = Number(segment.dataset.index) === this.index;
      segment.classList.toggle('current', selected);
      segment.setAttribute('aria-current', selected ? 'true' : 'false');
    }
  }

  sync() {
    if (!this.ready || video.seeking || this.dragging) return;
    const now = this.clip.global_start_sec + video.currentTime;
    this.update(now, true);
    if (performance.now() - this.lastCheckpoint > 6000) this.checkpoint();
  }

  bindTransport() {
    video.onloadedmetadata = () => {
      this.ready = true;
      video.currentTime = Math.max(0, this.time - this.clip.global_start_sec);
      video.playbackRate = Number($('speed').value);
      if (this.resume) this.play();
    };
    video.onloadeddata = () => { $('videoState').hidden = true; };
    video.onerror = () => {
      this.ready = false;
      $('videoState').hidden = false;
      $('videoState').textContent = '视频读取失败，请检查本机服务。';
      $('retryVideo').hidden = false;
    };
    $('retryVideo').onclick = () => { this.clip = null; this.loadAt(this.time); };
    video.onplay = () => {
      $('play').innerHTML = icon('pause');
      $('play').setAttribute('aria-label', '暂停');
      this.lastCheckpoint = performance.now();
      cancelAnimationFrame(this.frame);
      let previous = 0;
      const tick = t => {
        if (video.paused) return;
        if (t - previous >= 42) { this.sync(); previous = t; }
        this.frame = requestAnimationFrame(tick);
      };
      this.frame = requestAnimationFrame(tick);
    };
    video.onpause = () => {
      $('play').innerHTML = icon('play');
      $('play').setAttribute('aria-label', '播放');
      cancelAnimationFrame(this.frame);
      if (this.ready && !this.dragging) this.checkpoint();
    };
    video.onended = () => {
      this.collect();
      const next = this.meta.videos.indexOf(this.clip) + 1;
      if (next < this.meta.videos.length) this.loadAt(this.meta.videos[next].global_start_sec, true);
      else { this.update(this.duration, true); this.checkpoint(); }
    };
    $('play').onclick = video.onclick = () => this.toggle();
    $('rewind').onclick = () => this.seek(this.time - 5);
    $('forward').onclick = () => this.seek(this.time + 5);
    $('prev').onclick = () => this.go(this.index - 1);
    $('next').onclick = () => this.go(this.index + 1);
    $('currentSegment').onclick = () => this.go(this.index);
    $('speed').onchange = () => { video.playbackRate = Number($('speed').value); $('speed').blur(); };
    $('enlarge').onclick = async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else if ($('screen').requestFullscreen) await $('screen').requestFullscreen();
        else video.webkitEnterFullscreen();
      } catch { notify('当前窗口不支持全屏。'); }
    };
    document.addEventListener('fullscreenchange', () => {
      const label = document.fullscreenElement ? '退出全屏' : '全屏视频';
      $('enlarge').setAttribute('aria-label', label);
      $('enlarge').title = label;
      $('enlarge').innerHTML = icon(document.fullscreenElement ? 'shrink' : 'expand');
    });
  }

  pointerTime(event) {
    const rect = track.getBoundingClientRect();
    return clamp((event.clientX - rect.left) / rect.width * this.duration, 0, this.duration);
  }

  bindTimeline() {
    $('lane').onclick = e => {
      const b = e.target.closest('button[data-index]');
      if (b) this.go(Number(b.dataset.index));
    };
    scrub.oninput = () => this.seek(Number(scrub.value));
    scrub.onpointerdown = e => {
      if (e.button !== 0) return;
      e.preventDefault();
      this.pause();
      scrub.setPointerCapture(e.pointerId);
      this.dragging = true;
      this.loadAt(this.pointerTime(e));
      $('hoverTime').hidden = true;
    };
    scrub.onpointermove = e => {
      const t = this.pointerTime(e);
      if (this.dragging) this.loadAt(t);
      $('hoverTime').textContent = clock(t, true);
      $('hoverTime').hidden = false;
      $('hoverTime').style.left = `clamp(40px, ${100 * t / this.duration}%, 100% - 40px)`;
    };
    scrub.onpointerup = scrub.onpointercancel = scrub.onlostpointercapture = () => {
      if (!this.dragging) return;
      this.dragging = false;
      $('hoverTime').hidden = true;
      this.checkpoint();
    };
    scrub.onpointerleave = () => { $('hoverTime').hidden = true; };
    $('zoom').oninput = () => this.layout();
    $('zoomIn').onclick = () => { $('zoom').stepUp(); this.layout(); };
    $('zoomOut').onclick = () => { $('zoom').stepDown(); this.layout(); };
    $('fit').onclick = () => { $('zoom').value = '0'; this.layout(); };
  }

  layout() {
    const exp = Number($('zoom').value);
    $('zoomOut').disabled = $('fit').disabled = !exp;
    $('zoomIn').disabled = exp === Number($('zoom').max);
    viewport.classList.toggle('zoomed', exp > 0);
    track.style.width = (100 * (2 ** exp)) + '%';
    const width = track.clientWidth;
    const tick = [1, 2, 5, 10, 15, 30, 60, 120, 180, 300, 600, 900, 1800, 3600]
      .find(t => t * width / this.duration >= 60) || Math.max(3600, this.duration);
    const ticks = [0];
    for (let t = tick; t < this.duration - (56 * this.duration / Math.max(1, width)); t += tick) ticks.push(t);
    ticks.push(this.duration);
    $('ruler').innerHTML = ticks.map(t => `<span style="left:${100 * t / this.duration}%">${clock(t)}</span>`).join('');
    this.film();
    viewport.scrollLeft = width * this.time / this.duration - viewport.clientWidth / 2;
    this.lane();
  }

  film() {
    const list = this.thumbs;
    const n = list.length ? Math.min(640, Math.ceil(track.clientWidth / Math.max(54, $('film').clientHeight * 1.45))) : 0;
    $('film').innerHTML = Array.from({length: n}, (_, i) => {
      const target = this.duration * ((i + 0.5) / n);
      const thumb = list.reduce((a, b) => Math.abs(a.global_sec - target) <= Math.abs(b.global_sec - target) ? a : b);
      return `<img src="${esc(thumb.url)}" alt="" draggable="false">`;
    }).join('');
  }

  lane() {
    if (!this.doc) return;
    const raw = this.doc.phases;
    const titles = this.titles || [];
    const editable = this.doc.guide.step === 'coarse';
    const width = track.clientWidth;
    $('lane').innerHTML = raw.map((p, i) => {
      const left = 100 * p.start_sec / this.duration;
      const percent = 100 * (p.end_sec - p.start_sec) / this.duration;
      const idx = titles.findIndex(x => x.code === p.standard_phase_code);
      const name = idx >= 0 ? titles[idx].title :
        p.standard_phase_code ? p.phase_name_zh || p.standard_phase_code : p.rough_pending ? '待确认' : '待选阶段';
      const color = idx >= 0 ? `--phase:${esc(titles[idx].color)};` : '';
      const label = `第 ${i + 1} 段，${clock(p.start_sec, true)} 至 ${clock(p.end_sec, true)}，${name}`;
      const px = width * percent / 100;
      const visible = px < 26 ? '' : px < 88 ? String(i + 1) : name;
      const handle = editable && i > 0 ? `<div class="handle" style="left:${left}%" role="slider" tabindex="0"
        aria-label="调整第 ${i} 段结束时间" aria-valuenow="${p.start_sec}" aria-valuetext="${clock(p.start_sec, true)}"
        aria-valuemin="${raw[i-1].start_sec}" aria-valuemax="${p.end_sec}" data-handle="${i}" title="拖动调整相邻片段的边界"></div>` : '';
      return `<button class="segment ${idx < 0 ? 'empty' : ''}" style="left:${left}%;width:${percent}%;${color}"
        aria-label="${esc(label)}" title="${esc(label)}" data-index="${i}"><span>${esc(visible)}</span></button>${handle}`;
    }).join('');
    this.active();
  }
}
