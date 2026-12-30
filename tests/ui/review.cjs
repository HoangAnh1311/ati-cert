// Run with node --test and jsdom@26 available on NODE_PATH.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');
const read = name => fs.readFileSync(`${__dirname}/../../apps/web/${name}`, 'utf8');

function setup(t) {
  const dom = new JSDOM(read('index.html'), { runScripts: 'outside-only', url: 'https://example.test/#/cert/c/3' });
  t.after(() => dom.window.close());
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.CSS = { escape: String };
  w.structuredClone = structuredClone;
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; };
  w.document.querySelector('#app').innerHTML = '<div id="step"></div>';
  const run = s => vm.runInContext(s, dom.getInternalVMContext());
  run(read('app.js').replace(/\bboot\(\);\s*$/, ''));
  run(`save = renderSide = () => {}; api = async path => path.endsWith('/preview') ? preview : {};
    const g = { id:'g', units:10, item:{ten_hang:'Máy thử', model:'MX100', don_vi:'Bộ',
      phu_kien:Array.from({length:63}, (_, i) => ({key:'a'+i, ten:'Đầu dò '+i, model:'P10'+i, co_tem:i!==62, sl_moi_may:1}))} };
    const d = {info:{so:'TEST'}, groups:[g], chips:{}, placed:{}};
    S.cert = {id:'c', data:d}; S.step=3; ensureCells(g);
    const preview = {info:d.info, count_label:'10 Bộ', rows:['main', ...g.item.phu_kien.map(a=>a.key)].map(key=>({
      group_id:'g', key, qty:'10 Bộ', lines:[['Thiết bị '+key,true],['SN: TEST123',false]], checks:[], issues:[]
    })), appendix:[{title:'Mục 1',sns:Array.from({length:30},(_,i)=>'SN'+(1000+i))}]};
    preview.rows[1].checks = [{key:'model',field:'Model',status:'replaced',doc:'X1',image:'X2'}];
    preview.rows[1].issues = [{level:'warn',text:'Model: X2 cần xác nhận'}];`);
  return { run, doc:w.document };
}

test('local reviewer command copies the selected provider and web origin only', async t => {
  const { run, doc } = setup(t);
  run(`window.copied = ''; navigator.clipboard = { writeText: async value => { window.copied = value; } };
    connectReviewer()`);
  const command = doc.querySelector('[data-command]');
  assert.equal(command.value, 'npx -y github:HoangAnh1311/ati-cert codex --url https://example.test');
  const provider = doc.querySelector('[data-provider]');
  provider.value = 'claude';
  provider.onchange();
  await doc.querySelector('[data-copy]').onclick();
  assert.equal(run('window.copied'), 'npx -y github:HoangAnh1311/ati-cert claude --url https://example.test');
});

function uploadStep(t, multiple = false) {
  const { run, doc } = setup(t);
  run(`S.step = 2; window.requestAnimationFrame = fn => fn();
    const received = [];
    addFiles = (group, unit, files) => received.push([group.id, unit, ...files.map(f => f.poolPath || f.name)]);
    if (${multiple}) d.groups.push({id:'b', units:1, item:{ten_hang:'Máy B', phu_kien:[]}});
    renderGroups()`);
  function pick(selector = '[data-act="pool-files"]') {
    const input = doc.querySelector(selector + ' input');
    const files = ['10.jpg', '2.jpg', '._1.jpg', 'notes.txt'].map(name => ({
      name, type: '', webkitRelativePath: 'Photos/' + name,
    }));
    Object.defineProperty(input, 'files', { configurable: true, value: files });
    input.dispatchEvent(new doc.defaultView.Event('change'));
  }
  return { run, doc, pick };
}

test('one equipment group has one primary picker, inline progress and a cancellable folder confirmation', t => {
  const { run, doc, pick } = uploadStep(t);
  assert.equal(doc.querySelectorAll('#step .drop').length, 1);
  assert.match(doc.querySelector('#pool-title').textContent, /Thiết bị 01 · Máy thử/);
  assert.match(doc.querySelector('[data-pool]').textContent, /10 máy/);
  assert.ok(doc.querySelector('#photo-progress #upload-bar'));
  pick();
  assert.match(doc.querySelector('#dialog h2').textContent, /2 ảnh/);
  assert.match(doc.querySelector('#dialog .file-name').textContent, /Photos/);
  assert.equal(doc.querySelector('[data-photo-target]'), null);
  doc.querySelector('#dialog [data-close]').click();
  assert.equal(run('received.length'), 0);
  pick();
  doc.querySelector('[data-confirm-photos]').click();
  assert.equal(run('received[0].join()'), '_pool,-1,Photos/2.jpg,Photos/10.jpg');
  run('renderGroups()');
  assert.equal(doc.querySelectorAll('#photo-progress #upload-bar').length, 1);
});

test('multi-device upload defaults to automatic sorting and allows a destination change before sending', t => {
  const { run, doc, pick } = uploadStep(t, true);
  assert.equal(doc.querySelectorAll('#step .drop').length, 1);
  pick();
  const select = doc.querySelector('[data-photo-target]');
  assert.equal(select.value, '_pool');
  select.value = 'b';
  select.dispatchEvent(new doc.defaultView.Event('change'));
  assert.match(doc.querySelector('.photo-destination').textContent, /Thiết bị 02 · Máy B/);
  assert.equal(run('received.length'), 0);
  doc.querySelector('[data-confirm-photos]').click();
  assert.equal(run('received[0].slice(0,2).join()'), 'b,-1');
  doc.querySelector('[data-group="g"] [data-act="add-specific"]').click();
  pick('#dialog .drop');
  assert.equal(doc.querySelector('[data-photo-target]').value, 'g');
  run('S.cert = { id:"other", data:d }');
  doc.querySelector('[data-confirm-photos]').click();
  assert.equal(run('received.length'), 1);
});

test('explicit per-machine mode preserves the selected machine and has no automatic fallback', t => {
  const { run, doc, pick } = uploadStep(t, true);
  doc.querySelector('[data-act="split-on"]').click();
  pick('[data-unit="2"] .drop');
  assert.match(doc.querySelector('.photo-destination').textContent, /Máy 3/);
  assert.equal(doc.querySelector('[data-photo-target]'), null);
  doc.querySelector('[data-confirm-photos]').click();
  assert.equal(run('received[0].slice(0,2).join()'), 'g,2');
});

test('serial-free facts and manual labels count without creating serials', t => {
  const { run, doc } = setup(t);
  run(`g.facts = {a0:[{image:'p', ref:'R1', lot:'L1'}]};
    const state = key => labelState(g, {key,need:10}, d.chips);
    renderReview = () => {};
    chipDialog(g, {id:'c',images:[],src:'manual',sn:'',year:'',country:'',maker:'',model:''}, null, 'a1|0')`);
  assert.ok(run('state("a0").done && !state("a0").serialized'));
  doc.querySelector('#dialog [name=lot]').value = 'L2';
  doc.querySelector('#dialog [name=year]').value = '2025';
  doc.querySelector('#dialog [data-act=ok]').click();
  assert.ok(run('state("a1").done && !state("a1").serialized && !d.chips.c.sn'));
  run(`g.item.phu_kien[1].sn_doc = ['S1']`);
  assert.equal(run('state("a1").done'), false);
});

test('rechecking overview photos clears stale automatic serials but preserves confirmed entries', t => {
  const { run } = setup(t);
  run(`S.images = ['old', 'confirmed'].map((id,i) => ({id, status:'done', group_id:'g', unit:i,
      ai:{kind:'a0',photo:'tem',sn:'S'+i}}));
    syncChips();
    d.chips[d.placed.confirmed].userConfirmed = true;
    for (const img of S.images) img.ai = {photo:'thiet_bi',kind:'none'};
    S.seq = {g:{proof:{old:{sn:[],rows:[],excluded:true}}, facts:{a0:[{image:'close',ref:'R1',lot:'L1'}]}}};
    syncChips()`);
  assert.equal(run('d.placed.old'), 'skip');
  assert.equal(run('d.chips[d.placed.confirmed].sn'), 'S1');
  assert.equal(run('rowCandidates(g,"a0").length'), 0);
  run('removeChip(g,d.placed.confirmed)');
  assert.equal(run('labelState(g,{key:"a0",need:10},d.chips).serialized'), false);
  assert.equal(run('labelState(g,{key:"a0",need:10},d.chips).done'), true);
});

test('different LOTs on one serial survive deduplication and reordering', t => {
  const { run } = setup(t);
  run(`S.images = [['S1','L1'], ['S1','L2'], ['S1','L1'], ['S2','L3']].map(([sn,lot],i) =>
    ({id:'p'+i,status:'done',group_id:'g',unit:-1,ai:{kind:'main',sn,lot,ref:'R1'}}));
    syncChips()`);
  assert.equal(run('dedupeSns().length'), 0);
  assert.equal(run('rowSns(g,"main").join()'), 'S1,S2');
  assert.equal(run('g.cells.main[0].length'), 2);
  run(`setRowSns(g,"main",['S2','S1'])`);
  assert.equal(run('g.cells.main[1].map(id=>d.chips[id].lot).join()'), 'L1,L2');
  assert.equal(run('d.chips[g.cells.main[0][0]].lot'), 'L3');
});

async function independentReview(t) {
  const ctx = setup(t);
  await ctx.run(`g.item.phu_kien = g.item.phu_kien.slice(0,1);
    g.units=1; ensureCells(g);
    S.images = [{id:'photo',filename:'IMG_01.jpg',group_id:'g',unit:0,status:'done',ai:{kind:'main',sn:'S1234'}}];
    const report = {revision:'r1',findings:[{photo:1,image:'photo',group:1,current:1,row:2,
      reason:'ref',suggest:true,visual:1}]};
    const oldApi = api;
    api = async path => path === '/api/astra/status' ? report : oldApi(path);
    let undo;
    toast = (msg, bad, opts) => {undo=opts?.run};
    renderReview()`);
  ctx.run('showAstraFindings(report)');
  return ctx;
}

test('independent suggestion needs confirmation, supports cancel and undo', async t => {
  const {run,doc} = await independentReview(t);
  const button = doc.querySelector('tr[data-key="a0"] [data-astra-note] button');
  assert.ok(button);
  const current = () => run('chipRow(d.groups[0],d.placed.photo)');
  button.click();
  assert.equal(doc.querySelector('#dialog [name=move]').value, 'a0|0');
  assert.equal(current(), 'main');
  doc.querySelector('#dialog [data-close]').click();
  assert.equal(current(), 'main');
  button.click();
  doc.querySelector('#dialog [data-act=ok]').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(current(), 'a0');
  run('undo()');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(current(), 'main');
});

test('stale and protected placements cannot be changed by reviewer results', async t => {
  const {run,doc} = await independentReview(t);
  doc.querySelector('[data-astra-note] button').click();
  run(`api=async()=>({revision:'r2'})`);
  doc.querySelector('#dialog [data-act=ok]').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(run('chipRow(g,d.placed.photo)'), 'main');
  run('showAstraFindings(null);d.chips[d.placed.photo].userMoved=true;showAstraFindings(report)');
  assert.equal(doc.querySelector('[data-astra-note]'), null);
});

test('one source picker automatically hands technical tables to the correct draft once', async t => {
  const { run, doc } = setup(t);
  run(`window.removeEventListener('hashchange', route);
    S.step = 1; S.view = ''; S.cert.status = 'draft'; d.groups = []; renderInfo();
    const calls = [];
    xhr = async () => ({files:[{kind:'request',configuration:true}]});
    api = async (path, opts) => {
      calls.push(path);
      if (!opts) return {};
      const m = {file:opts.body.get('files').name, stt:'43', title:'Demo'};
      return {files:[{name:m.file, machines:[m],lines:[]}],machines:[m]};
    }`);
  assert.equal(doc.querySelectorAll('#step input[type=file]').length, 1);
  assert.equal(doc.querySelector('#cert-info-title').textContent, 'Thông tin bổ sung cho chứng thư');
  assert.equal(doc.querySelector('#source-kind').value, 'auto');
  assert.match(doc.title, /ATICert/);
  for (const use of doc.querySelectorAll('svg use')) assert.ok(doc.querySelector(use.getAttribute('href')));
  await run(`importFiles([new File(['test'], 'STT 43. ĐUKT.docx')], 'auto')`);
  assert.equal(doc.location.hash, '#/cert/c/cfg');
  await run(`S.view='cfg'; renderCfg()`);
  assert.equal(run('calls.join()'), '/api/certs/c/cfg/draft,/api/certs/c/cfg/machines');
  assert.ok(doc.querySelector('[data-stt="43"]').checked);
  assert.equal(run('pendingConfig'), null);
  run(`S.view=''; renderInfo()`);
  assert.ok(doc.querySelector('#cfg-start'));
  run(`S.view='append'; renderInfo()`);
  assert.ok(doc.querySelector('#append-drop'));
  assert.equal(doc.querySelector('#import-drop'), null);
});

test('64 rows × 10 units: certificate first, photos and controls in the same row, appendix intact', async t => {
  const { run, doc } = setup(t);
  await run('renderReview()');
  const rows = doc.querySelectorAll('table.matrix tbody tr');
  assert.equal(rows.length, 64);
  assert.equal(rows[0].cells.length, 1);
  assert.match(rows[0].querySelector('[data-output]').textContent, /SN: TEST123/);
  assert.equal(rows[0].querySelector('[data-qty]').textContent, '10 Bộ');
  assert.equal(rows[0].querySelectorAll('.evidence .unit-slot').length, 10);
  assert.equal(rows[0].querySelector('details').open, false);
  assert.equal(rows[1].querySelectorAll('.field-choice button').length, 2);
  assert.equal(rows[1].querySelectorAll('.issue').length, 0);
  assert.equal(rows[63].querySelectorAll('.cell').length, 0);
  rows[0].querySelector('details').open = true;
  rows[0].querySelector('[data-slot="9"]').click();
  assert.equal(doc.querySelector('select[name=move]').value, 'main|9');
  doc.querySelector('input[name=sn]').value = 'USER123';
  doc.querySelector('[data-act=ok]').click();
  assert.equal(run('d.chips[g.cells.main[9][0]].sn'), 'USER123');
  assert.ok(doc.querySelector('#evidence-g-main').open);
  await run('S.step=4; renderPreview()');
  assert.equal(doc.querySelectorAll('.result th').length, 3);
  assert.equal(doc.querySelectorAll('.sn-grid th').length, 8);
  assert.equal(doc.querySelectorAll('.sn-grid .mono').length, 30);
  assert.equal(doc.querySelector('.sn-grid tr:last-child .mono:last-child').textContent, 'SN1029');
  doc.querySelector('#row-g-a0 [data-fix-key]').click();
  await run('S.step=3; renderReview()');
  assert.ok(doc.querySelector('#evidence-g-a0').open);
  assert.match(read('styles.css'), /table\.matrix \{ table-layout: fixed; width: 100%/);
  assert.match(read('styles.css'), /\.unit-grid .*minmax\(min\(100%, 214px\)/);
});

test('mixed old photos: isolate conflicting model, never turn a rejected number into a serial', async t => {
  const { run, doc } = setup(t);
  await run(`
    S.images = ['a','b'].map(id=>({id, status:'done', group_id:'g', filename:id+'.jpg',
      ai:{kind:'main',photo:'tem',sn:'UNPROVED123',lot:'12',ref:'FALSE_REF'}}));
    S.seq={g:{proof:{a:{sn:['UNPROVED123'],lot:'12',ref:'',rows:['a0']},b:{sn:[],lot:'',ref:'',rows:[]}}}};
    g.cells.main[0]=['old']; d.placed={a:'old', b:'old'};
    d.chips.old={id:'old',kind:'main',src:'ai',images:['a','b'],sn:'UNPROVED123',lot:'12',ref:'FALSE_REF',ai0:{lot:''}};
    renderReview()`);
  assert.equal(run('g.tray[0]'), 'old');
  assert.equal(run('d.chips.old.lot'), '');
  assert.equal(run('d.chips.old.ref'), '');
  assert.equal(run('d.placed.b'), 'skip');
  assert.equal(run('g.cells.main[0].length'), 0);
  const row = doc.querySelector('#evidence-g-main');
  assert.doesNotMatch(row.textContent, /UNPROVED123|FALSE_REF/);
  row.querySelector('[data-cand-view=b]').click();
  doc.querySelector('[data-act=make]').click();
  for (const field of ['sn','lot','ref']) assert.equal(doc.querySelector(`input[name=${field}]`).value, '');
  assert.equal(run('syncChips()'), false);
});
