import {test} from 'node:test';
import assert from 'node:assert/strict';
import {prefillFromEvent, targetFromText} from '../static/l3.js';
import {packLanes} from '../static/timeline.js';

const codes = ['cystic_duct', 'cystic_artery', 'gallbladder', 'gallstone', 'cbd_incision', 'drain_tube',
  'renal_vessels', 'specimen', 'artery'];
const targets = [...codes.map(code => ({code, label_zh: code})),
  {code: 'mesoappendix', label_zh: '阑尾系膜/动脉 (mesoappendix)'}];

test('an L2 target is mapped only when it names one structure', () => {
  assert.equal(targetFromText('胆囊管', targets), 'cystic_duct');
  assert.equal(targetFromText('胆囊动脉/胆囊管', targets), '');
  assert.equal(targetFromText('肾动脉/肾静脉', targets), 'renal_vessels');
  assert.equal(targetFromText('阑尾系膜/动脉', targets), 'mesoappendix');
  assert.equal(targetFromText('胆总管结石', targets), 'gallstone');
  assert.equal(targetFromText('腹膜前引流管', targets), 'drain_tube');
  assert.equal(targetFromText('脾脏', targets), '', 'not in this vocabulary');
  assert.equal(targetFromText('', targets), '');
});

test('prefill repeats what L2 recorded and leaves the rest empty', () => {
  const run = ev => prefillFromEvent(ev, targets);
  assert.deepEqual(run({type_id: 'structure_secured', method: 'clip', target_zh: '胆囊管'}),
    {instruments: 'clip_applier', verbs: 'clip', targets: 'cystic_duct'});
  assert.deepEqual(run({type_id: 'structure_transected', method: 'unspecified', target_zh: '胆囊管'}),
    {instruments: '', verbs: 'cut', targets: 'cystic_duct'});
  assert.deepEqual(run({type_id: 'specimen_status_changed', method: 'unspecified', result: 'packed', target_zh: '胆囊'}),
    {instruments: '', verbs: 'pack', targets: 'gallbladder'});
  assert.deepEqual(run({type_id: 'bleeding_onset', method: 'unspecified', target_zh: '胆囊动脉'}),
    {instruments: '', verbs: '', targets: ''});
});

test('overlapping actions get separate rows and touching ones share a row', () => {
  const {rows, count} = packLanes([
    {id: 'b', start_sec: 1, end_sec: 4}, {id: 'a', start_sec: 0, end_sec: 3}, {id: 'c', start_sec: 3, end_sec: 5},
  ]);
  assert.equal(count, 2);
  assert.deepEqual([rows.get('a'), rows.get('b'), rows.get('c')], [0, 1, 0]);
});
