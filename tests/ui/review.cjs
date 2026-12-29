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
