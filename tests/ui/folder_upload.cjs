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

const jpg = (n) => ({ name: `IMG_${n}.jpg`, type: 'image/jpeg', hash: String(n) });
function uploader() {
  const S = { cert: { id: 'draft' }, pending: [], rejects: {} };
  const UP = { total: 0, queue: [], failed: [], offline: true };
  const messages = [];
  const context = {
    S, UP, messages, AbortSignal, toast: msg => messages.push(msg),
    $: (sel, el) => el.querySelector(sel),
    paintUnit() {}, updateBar() {}, api: async () => ({ existing: true }),
    async fileHash(f) { if (!f.hash) throw new Error('unreadable'); return f.hash; },
  };
  return vm.runInNewContext([
    section('const uid =', '// Use the same capture order'),
    section('function dropZone(', '// long files'),
    section('function bindDrop(', 'function handleFolder('),
    section('const POOL_ID =', 'const POOL_DRAG ='),
    section('function addPoolFiles(', 'function bindPool('),
    section('const isImage =', 'const THUMB_LIMIT ='),
    section('const HASH_CHUNK =', 'function dropFailed('),
    '({ S, UP, messages, dropZone, bindDrop, addFiles, addPoolFiles, readPhotoDrop, retryUpload })',
  ].join('\n'), context);
}

test('unreadable image does not strand the rest of a 422-file folder, including later chunks', async () => {
  const { S, UP, addFiles, retryUpload } = uploader();
  const files = Array.from({ length: 422 }, (_, i) => jpg(i));
  files[2].hash = null;
  files[41].hash = 'existing';
  files[420].hash = '1';
  await addFiles({ id: 'g' }, -1, files);
  assert.equal(UP.queue.length, 419);
  assert.equal(UP.queue.at(-1).file, files[421]);
  assert.equal(UP.failed.length, 1);
  assert.equal(UP.failed[0].file, files[2]);
  assert.equal(S.pending.length, 420);
  retryUpload([...UP.failed]);
  assert.equal(UP.failed.length, 0);
  assert.equal(UP.queue.at(-1).file, files[2]);
});

test('dragged folder: continue across unreadable entries and multiple directory pages', async () => {
  const { readPhotoDrop, messages } = uploader();
  const file = n => ({ isFile: true, file: ok => ok(jpg(n)) });
  const pages = [[file(1), { isFile: true, name: 'bad.jpg', file: (_, fail) => fail(new Error()) }],
    [file(2)], []];
  const dir = { name: 'Máy 1', isDirectory: true, createReader: () => ({ readEntries: ok => ok(pages.shift()) }) };
  const items = await readPhotoDrop({ items: [{ webkitGetAsEntry: () => dir }] }, x => x);
  assert.deepEqual(Array.from(items, x => x.path), ['Máy 1/IMG_1.jpg', 'Máy 1/IMG_2.jpg']);
  assert.equal(messages.length, 1);
  assert.match(messages[0], /bad\.jpg/);
});

test('a folder dropped before switching drafts cannot upload into another certificate', async () => {
  const { readPhotoDrop, S } = uploader();
  const drop = readPhotoDrop({ files: [jpg(1)] }, () => assert.fail('wrong draft'));
  S.cert = { id: 'second' };
  await drop;
});

test('both folder pickers can select the same folder again and preserve nested paths', () => {
  const { dropZone, bindDrop } = uploader();
  for (const folderFirst of [true, false]) {
    const html = dropZone('', '', '', 'image/*', true, '', folderFirst);
    const inputs = html.match(/<input [^>]+>/g);
    const idx = folderFirst ? 0 : 1;
    assert.match(inputs[idx], /webkitdirectory/);
    assert.doesNotMatch(inputs[idx], /accept=/);
    assert.match(inputs[1 - idx], /accept="image\/\*"/);
    const element = () => ({
      events: {}, addEventListener(type, cb) { this.events[type] = cb; },
      click() { this.value = 'folder'; this.events.change(); },
    });
    const zone = element(), button = element(), controls = [element(), element()];
    zone.querySelector = () => controls[0];
    zone.nextElementSibling = { classList: { contains: () => true },
      querySelector: s => s === '[data-pick-folder]' ? button : controls[1] };
    const path = 'Ảnh/Máy 1/IMG_3.jpg';
    controls[idx].files = [{ ...jpg(3), webkitRelativePath: path }];
    const paths = [];
    bindDrop(zone, () => {}, input => paths.push(input.files[0].webkitRelativePath));
    for (let i = 0; i < 2; ++i) {
      if (folderFirst) zone.events.click({ target: zone });
      else button.events.click();
      assert.equal(controls[idx].value, '');
    }
    assert.deepEqual(paths, [path, path]);
  }
});

test('certificate folder keeps natural path order and skips Mac metadata files', async () => {
  const { addPoolFiles, UP } = uploader();
  const photos = [jpg(10), jpg(2), { ...jpg(3), name: '._IMG_3.jpg' }];
  await addPoolFiles(photos.map(file => ({ file, path: `Folder/sub/${file.name}` })));
  assert.deepEqual(Array.from(UP.queue, p => p.file.poolPath), ['Folder/sub/IMG_2.jpg', 'Folder/sub/IMG_10.jpg']);
  assert.ok(UP.queue[0].file.poolSeq < UP.queue[1].file.poolSeq);
});
