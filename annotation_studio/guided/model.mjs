// L1 domain rules shared by the timeline, editor and tests.
export const GENERIC = 'generic_laparoscopy';
export const OUTSIDE = 'P0_out_of_body';
export const OTHER = 'P99_other_surgical';
export const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
export const round = t => Math.round(t * 1000) / 1000;
export const snap = t => Math.round(t * 5) / 5;
export const isChosen = p => Boolean(p.standard_phase_code || p.rough_pending);

export function clock(seconds, fine = false) {
  const n = Math.max(0, Math.floor(seconds * 10 + 1e-6));
  const two = v => String(v).padStart(2, '0');
  const h = Math.floor(n / 36000);
  return (h ? h + ':' : '') + two(Math.floor(n / 600) % 60) + ':' +
    two(Math.floor(n / 10) % 60) + (fine ? '.' + n % 10 : '');
}

export function indexAt(phases, time) {
  const i = phases.findIndex(p => p.end_sec > time);
  return i === -1 ? phases.length - 1 : i;
}

export function checkSegments(phases, duration) {
  let end = 0;
  let missing = -1;
  const seen = new Set();
  for (const [i, phase] of phases.entries()) {
    if (!phase.id || seen.has(phase.id) || phase.start_sec !== end ||
        !Number.isFinite(phase.end_sec) || phase.end_sec <= phase.start_sec) {
      return {index: i, message: '时间段有空隙、重叠或长度错误，请撤销后重新切分。'};
    }
    seen.add(phase.id);
    end = phase.end_sec;
    if (missing === -1 && !isChosen(phase)) missing = i;
  }
  if (!phases.length || Math.abs(end - duration) > 0.001) {
    return {index: Math.max(0, phases.length - 1), message: '时间段需要覆盖到视频末尾。'};
  }
  if (missing !== -1) return {index: missing, message: '第 ' + (missing + 1) + ' 段还没选阶段。暂时无法判断时，可选“待确认”。'};
  return null;
}

export function selectPhase(phase, item, pending = false) {
  phase.standard_phase_code = item?.code || '';
  phase.phase_name_zh = item?.name || '';
  phase.rough_pending = pending;
  phase.is_non_surgical = item?.code === OUTSIDE;
  phase.review_status = 'flagged';
}

export function splitSegment(phases, index, time, id) {
  const p = phases[index];
  const at = snap(time);
  if (at - p.start_sec < 0.1999 || p.end_sec - at < 0.1999) return false;
  const right = {
    id, start_sec: at, end_sec: p.end_sec, precision_tier: 'routine_segment',
    review_status: 'flagged', step_intent: '', anatomy: [], instruments: [],
    findings: [], exposed_landmarks: [], risk_structures: [],
    safety_check_status: 'not_applicable', clinical_pearl_zh: '', clip_retention_note: '',
    role_relations: [], note_zh: '', hallucination_traps: [], has_idle_wait: false,
  };
  selectPhase(right, null);
  p.end_sec = at;
  phases.splice(index + 1, 0, right);
  return true;
}

export function moveBoundary(phases, rightIndex, time) {
  const left = phases[rightIndex - 1], right = phases[rightIndex];
  const low = Math.ceil((left.start_sec + 0.19999) * 5) / 5;
  const high = Math.floor((right.end_sec - 0.19999) * 5) / 5;
  if (high < low) return right.start_sec;
  const at = clamp(snap(time), low, high);
  left.end_sec = right.start_sec = at;
  return at;
}

export function mergePrevious(phases, rightIndex) {
  if (rightIndex <= 0 || rightIndex >= phases.length) return false;
  phases[rightIndex - 1].end_sec = phases[rightIndex].end_sec;
  phases.splice(rightIndex, 1);
  return true;
}

export function mergeRanges(ranges, duration) {
  const sorted = ranges.map(([a, b]) => [Math.max(0, round(a)), Math.min(duration, round(b))])
    .filter(([a, b]) => b > a).sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const [a, b] of sorted) {
    const last = merged.at(-1);
    if (last && a <= last[1] + 0.001) last[1] = Math.max(last[1], b);
    else merged.push([a, b]);
  }
  return merged;
}

export function unwatched(ranges, duration) {
  const gaps = [];
  let prev = 0;
  for (const [a, b] of ranges) {
    if (a > prev) gaps.push([prev, a]);
    prev = b;
  }
  if (prev < duration) gaps.push([prev, duration]);
  return gaps;
}
