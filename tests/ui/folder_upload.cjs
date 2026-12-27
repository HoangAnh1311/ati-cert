// node --test tests/ui/folder_upload.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');

const js = readFileSync(join(__dirname, '../../apps/web/app.js'), 'utf8');
function section(from, to) {
  const start = js.indexOf(from);
  const end = js.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return js.slice(start, end);
}

test('continuous uploads bring an idle poll forward but never postpone a progress update', () => {
  let now = 0;
  const timers = new Map();
  const start = vm.runInNewContext([
    section('let pollTimer =', 'async function pollOnce()'),
    'startPolling',
  ].join('\n'), {
    Date: { now: () => now },
    setTimeout(fn, delay) { const id = Symbol(); timers.set(id, now + delay); return id; },
    clearTimeout(id) { timers.delete(id); },
    pollOnce() {},
  });
  start(15000);
  for (now = 0; now < 2000; now += 100) start();
  assert.deepEqual([...timers.values()], [2000]);
});

test('ETA counts results received during upload and resets when changing drafts', () => {
  let now = 0;
  const eta = vm.runInNewContext(section('const fmtDuration =', 'function updateBar(') + 'readingEta',
    { UP: {}, Date: { now: () => now } });
  assert.equal(eta('draft', 0, 3, true), '');
  now = 60000;
  assert.equal(eta('draft', 80, 342, true), '');
  assert.equal(eta('draft', 80, 342, false), ' · còn khoảng 4 phút');
  assert.equal(eta('second', 200, 4, false), '');
  assert.equal(eta('second', 204, 0, false), '');
});

