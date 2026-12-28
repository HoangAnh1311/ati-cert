// node --test tests/cfg/test_groups.cjs — exercise the real conversion without loading the browser UI.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const js = readFileSync(join(__dirname, '../../apps/web/app.js'), 'utf8');
function section(start, end = '\n') {
  const i = js.indexOf(start);
  const j = js.indexOf(end, i);
  assert.ok(i >= 0 && j > i, `missing conversion helper ${start}`);
  return js.slice(i, j);
}
const cfgGroup = vm.runInNewContext([
  ...['uid', 'newItem', 'accName', 'cfgNum'].map((name) => section(`const ${name} =`)),
  section('const MAIN_BODY_RE =', 'function groupChipIds('),
  section('function cfgFlat(', 'function cfgTree('),
  section('const CFG_FIELD', 'async function cfgToGroups('),
  'cfgGroup',
].join('\n'));

function group(lines, children = [], label = {}) {
  const machine = { id: 'm1', title: 'Máy thử', qty: { n: 2 }, lines, children, label };
  const before = JSON.stringify(machine);
  const result = cfgGroup(machine);
  assert.equal(JSON.stringify(machine), before);
  return JSON.parse(JSON.stringify(result));
}

test('qualified main code becomes the matching model and group key', () => {
  const g = group(['Ký mã hiệu máy chính: PSO-4000']);
  assert.equal(g.item.ky_ma_hieu, 'PSO-4000');
  assert.equal(g.item.model, 'PSO-4000');
  assert.equal(g.model_key, 'PSO-4000');
});

test('only a paired field splits model and product code', () => {
  const g = group(['Ký mã hiệu/ Mã sản phẩm thiết bị chính: HomeChoice Claria APD Cycler/ 5C6M10']);
  assert.equal(g.item.model, 'HomeChoice Claria APD Cycler');
  assert.equal(g.item.ref, '5C6M10');
  assert.equal(group(['Model/Ký mã hiệu: A/B']).item.model, 'A/B');
});

test('a REF alone is matchable without requiring a serial or printing it as an extra line', () => {
  const g = group(['Model: X-1', 'REF: X-2'], [
    { level: 1, text: 'Máy chính', lines: ['Model: BODY'] },
    { level: 1, text: 'Vật tư', lines: ['REF: DR-92751', '(ghi chú)'] },
    { level: 1, text: 'Màn hình', lines: ['Model: LCD', 'REF: P-01'] },
  ]);
  assert.equal(g.item.model, 'X-1');
  assert.equal(g.item.ref, 'X-2');
  const [part, screen] = g.item.phu_kien;
  assert.equal(part.ref, 'DR-92751');
  assert.equal(part.model, '');
  assert.equal(part.co_tem, false);
  assert.deepEqual(part.dong_them, ['(ghi chú)']);
  assert.equal(screen.model, 'LCD');
  assert.equal(screen.ref, 'P-01');
  assert.deepEqual(Object.keys(g.cells), ['main', 'a2']);
});

test('main-body codes and read-back label fields survive conversion', () => {
  const g = group([], [
    { main: true, level: 1, text: 'Thân máy', lines: ['Model: BODY', 'REF: BODY-1'] },
    { level: 1, text: 'Màn hình', label: { model: 'LCD', ref: 'P-01' } },
  ]);
  assert.equal(g.item.model, 'BODY');
  assert.equal(g.item.ref, 'BODY-1');
  assert.equal(g.item.phu_kien[0].model, 'LCD');
  assert.equal(g.item.phu_kien[0].ref, 'P-01');
  assert.equal(group(['Model: H-1'], [], { model: 'H-1', ref: 'R-1' }).item.ref, 'R-1');
});

test('server order places serials; a unique product REF read as Model does not bounce into the tray', () => {
  const g = group(['Ký mã hiệu/ Mã sản phẩm thiết bị chính: Test Machine/ 5C6M10']);
  const images = ['last', 'first'].map(id => ({
    id, group_id: g.id, status: 'done', unit: -1,
    ai: { photo: 'tem', model: '5C6M10', sn: id, kind: 'main' },
  }));
  const place = () => JSON.parse(execFileSync(process.execPath,
    [join(__dirname, '../../bench/web_replay.js'), join(__dirname, '../../apps/web/app.js')],
    { input: JSON.stringify({ images, data: { groups: [g], chips: {}, placed: {} }, shot_order: ['first', 'last'] }) }));
  const data = place();
  assert.deepEqual(data.groups[0].cells.main.map(([id]) => data.chips[id].sn), ['first', 'last']);
  g.overrides.main = { model: 'Override' };
  assert.equal(place().groups[0].tray.length, 2);
  delete g.overrides.main;
  g.item.phu_kien.push({ key: 'a1', ref: '5C6M10' });
  assert.equal(place().groups[0].tray.length, 2);
});
