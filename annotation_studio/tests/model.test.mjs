import {test} from 'node:test';
import assert from 'node:assert/strict';
import {
  OTHER, OUTSIDE, checkSegments, clock, indexAt, mergePrevious, mergeRanges,
  moveBoundary, selectPhase, splitSegment, unwatched,
} from '../guided/model.mjs';

const ENTRY = 'U_P01_access_exploration';
const phase = code => ({id:'p0', start_sec:0, end_sec:60, standard_phase_code:code, phase_name_zh:'原标签'});

test('K preserves the original left label and stable ID; repeat, find first gap and merge', () => {
  const p = [phase(ENTRY)];
  assert.equal(splitSegment(p, 0, 0, 'invalid'), false);
  assert.equal(splitSegment(p, 0, 14.49, 'p1'), true);
  assert.equal(splitSegment(p, 1, 31.34, 'p2'), true);
  assert.deepEqual(p.map(x => [x.id,x.start_sec,x.end_sec,x.standard_phase_code]), [
    ['p0',0,14.4,ENTRY], ['p1',14.4,31.4,''], ['p2',31.4,60,''],
  ]);
  assert.equal(indexAt(p, 14.4), 1);
  assert.equal(indexAt(p, 60), 2);
  assert.equal(checkSegments(p,60).index,1);
  assert.equal(mergePrevious(p,1), true);
  selectPhase(p[1], null, true);
  assert.equal(checkSegments(p,60), null);
  assert.equal(p[0].end_sec,31.4);
  assert.equal(p[0].id,'p0');
});

test('boundary dragging never introduces a hole, overlap or zero-length phase', () => {
  const p = [phase(ENTRY)];
  splitSegment(p,0,20,'p1');
  selectPhase(p[1],{code:OTHER,name:'其他操作'});
  for (const at of [-5, .01, .19, 18.4, 30.7, 59.99, 700]) {
    moveBoundary(p,1,at);
    assert.equal(p[1].start_sec,p[0].end_sec);
    assert.ok(p[1].start_sec >= .2 && p[0].end_sec <= 59.8);
    assert.equal(checkSegments(p,60),null);
  }
  p[1].start_sec = 55;
  assert.ok(checkSegments(p,60));
});

test('pending and out-of-body choices do not require a procedure', () => {
  const p = phase(ENTRY);
  selectPhase(p,{code:OUTSIDE,name:'体外 / 不可辨'});
  assert.equal(p.is_non_surgical,true);
  assert.equal(checkSegments([p],60),null);
  selectPhase(p,null,true);
  assert.equal(p.is_non_surgical,false);
  assert.equal(p.standard_phase_code,'');
  assert.equal(p.rough_pending,true);
  assert.equal(checkSegments([p],60),null);
});

test('played ranges count once, ignoring arbitrary seeks and retaining real gaps', () => {
  const merged = mergeRanges([[50,60],[10,20],[0,12],[9,10],[20,25]],60);
  assert.deepEqual(merged,[[0,25],[50,60]]);
  assert.deepEqual(unwatched(merged,60),[[25,50]]);
  assert.deepEqual(unwatched([],60),[[0,60]]);
  assert.equal(clock(3662.2,true),'1:01:02.2');
});
