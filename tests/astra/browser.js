'use strict';

// Run with `node tests/astra/browser.js`. No server, browser, or real timers.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../../apps/web/astra.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function browser(hash = '', hidden = false) {
  const location = new URL('https://example.test/app?lang=vi' + hash);
  const events = new EventTarget();
  const status = {
    hidden: true, style: {}, textContent: '',
    getAttribute(key) { return this[key] ?? null; },
    setAttribute(key, value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    replaceChildren(...nodes) {
      this.textContent = nodes.map(n => typeof n === 'string' ? n : n.textContent).join('');
    },
    set innerHTML(_) { assert.fail('HTML insertion'); },
  };
  const document = Object.assign(new EventTarget(), {
    hidden,
    getElementById(id) { assert.equal(id, 'astra-status'); return status; },
    createElement() { return { style: {}, setAttribute() {} }; },
  });
  const requests = [], toasts = [], timers = new Map();
  const context = vm.createContext({
    URL, AbortController, document, location,
    history: { replaceState(_, __, url) { location.href = new URL(url, location).href; } },
    addEventListener: events.addEventListener.bind(events),
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    fetch(path, options) {
      return new Promise((resolve, reject) => {
        requests.push({ path, options, body: JSON.parse(options.body), hash: location.hash, resolve, reject });
        options.signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    },
    toast(msg, bad = false) { toasts.push({ msg, bad }); },
  });
  // Same order as the classic scripts: S is a later lexical binding, not window.S.
  vm.runInContext('window = globalThis', context);
  vm.runInContext(source, context);
  const state = vm.runInContext('const S = { cert: null }; S', context);
  return {
    ...context, state, requests, status, timers, toasts,
    navigate(next) {
      const oldURL = location.href;
      location.hash = next;
      events.dispatchEvent(Object.assign(new Event('hashchange'), { oldURL }));
    },
    visibility(hidden) {
      document.hidden = hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    },
    tick(delay = 10000) {
      assert.equal(timers.size, 1);
      const [[fn, ms]] = timers;
      assert.equal(ms, delay);
      timers.delete(fn);
      fn();
    },
    async reply(data, ok = true) {
      requests.at(-1).resolve({ ok, json: async () => data });
      await flush();
    },
  };
}

test('scrub before login, pair once, then poll with the current certificate', async () => {
  const b = browser('#/pair/Ab_9-z');
  assert.equal(b.location.href, 'https://example.test/app?lang=vi');
  b.stopAstra(); // showLogin() before first successful boot
  assert.equal(b.requests.length, 0);
  b.startAstra();
  b.startAstra();
  assert.equal(b.requests.length, 1);
  const pair = b.requests[0];
  assert.equal(pair.path, '/api/astra/pair');
  assert.equal(pair.hash, '');
  assert.deepEqual(pair.body, { token: 'Ab_9-z' });
  await b.reply({ ok: true });
  assert.equal(b.requests.length, 2);
  const poll = b.requests[1];
  assert.equal(poll.path, '/api/astra/status');
  assert.deepEqual(poll.body, { cert_id: null });
  for (const { options } of [pair, poll]) {
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.equal(options.redirect, 'error');
  }
  await b.reply({ state: 'ready', result: [42] });
  assert.equal(b.status.hidden, false);
  assert.match(b.status.textContent, /Sẵn sàng/);
  assert.equal(b.status.title, '');
  b.state.cert = Object.freeze({ id: 'one' });
  b.navigate('#/cert/one/1');
  b.tick();
  assert.deepEqual(b.requests.at(-1).body, { cert_id: 'one' });
  await b.reply({ state: 'busy', result: [5, 2, 0, -3, 1.5, '<x>', '7'] });
  assert.match(b.status.textContent, /Đang xử lý/);
  assert.match(b.status.title, /thứ tự chụp.*5, 2$/);
  assert.ok(b.status['aria-label'].includes(b.status.title));
  assert.doesNotMatch(b.status.title, /0|-3|1\.5|<x>|7/);
  b.tick();
  await b.reply({ state: 'ready', result: [] });
  assert.equal(b.status.title, '');
  assert.equal(b.toasts.length, 1);
  assert.equal(b.toasts[0].bad, false);
  assert.doesNotMatch(b.toasts[0].msg, /Ab_9-z/);
});

test('step checks show a short warning only on the matching certificate step', async () => {
  const b = browser('#/cert/one/1');
  b.state.cert = { id: 'one' };
  b.state.step = 1;
  b.startAstra();
  assert.deepEqual(b.requests[0].body, { cert_id: 'one', step: 1 });
  await b.reply({ state: 'ready', check: { duplicate_parts: 1, repeated: [[1, 60, 64]] } });
  assert.match(b.status.textContent, /Bước 1: 1 phụ kiện có thể trùng .*60 và 64/);
  b.tick();
  b.navigate('#/cert/one/2');
  b.state.step = 2;
  await b.reply({ state: 'ready', check: { duplicate_parts: 2 } });
  assert.doesNotMatch(b.status.textContent, /Bước 1/);
  b.tick();
  await b.reply({ state: 'ready', check: { photos: 5, failed: 2 } });
  assert.match(b.status.textContent, /Bước 2: 2 ảnh lỗi/);
});

test('unpaired stops until a new link; failure is generic and never retried', async () => {
  const b = browser('#/cert/one/1');
  b.startAstra();
  await b.reply({ state: 'unpaired' });
  b.visibility(true);
  b.visibility(false);
  assert.equal(b.status.hidden, true);
  assert.equal(b.timers.size, 0);
  assert.equal(b.requests.length, 1);
  b.navigate('#/pair/expired');
  assert.equal(b.location.hash, '#/cert/one/1');
  await b.reply({ detail: 'expired' }, false);
  assert.equal(b.toasts.length, 1);
  assert.equal(b.toasts[0].bad, true);
  assert.doesNotMatch(b.toasts[0].msg, /expired/);
  b.navigate('#/pair/new_key');
  assert.deepEqual(b.requests.at(-1).body, { token: 'new_key' });
  await b.reply({ ok: true });
  await b.reply({ state: 'ready' });
  assert.equal(b.status.hidden, false);
  assert.equal(b.toasts.length, 2);
  assert.equal(b.requests.filter(r => r.path.endsWith('/pair')).length, 2);
});

test('malformed links are scrubbed without submitting or triggering route()', async () => {
  const b = browser('#/catalog');
  let routes = 0;
  b.addEventListener('hashchange', () => routes++);
  b.startAstra();
  await b.reply({ state: 'unpaired' });
  b.navigate('#/pair/not/valid');
  assert.equal(b.location.hash, '#/catalog');
  assert.equal(routes, 0);
  assert.equal(b.requests.length, 1);
  assert.equal(b.toasts[0].bad, true);
  b.navigate('#/train');
  assert.equal(routes, 1);
});

test('poll only when visible; outages are quiet and recover automatically', async () => {
  const b = browser('', true);
  b.startAstra();
  assert.equal(b.requests.length, 0);
  b.visibility(false);
  b.requests.at(-1).reject(new Error('network'));
  await flush();
  assert.equal(b.status.hidden, true); // pairing unknown
  for (const state of ['offline', 'error']) {
    b.tick();
    await b.reply({ state });
    assert.equal(b.status.hidden, false);
    assert.match(b.status.textContent, /Mất kết nối/);
  }
  b.tick();
  await b.reply({ state: 'ready' });
  assert.match(b.status.textContent, /Sẵn sàng/);
  b.tick();
  await b.reply(null, false);
  assert.match(b.status.textContent, /Mất kết nối/);
  b.tick();
  b.tick(15000); // hung request
  await flush();
  assert.equal(b.requests.at(-1).options.signal.aborted, true);
  b.tick();
  await b.reply({ state: 'ready' });
  assert.match(b.status.textContent, /Sẵn sàng/);
  b.visibility(true);
  assert.equal(b.timers.size, 0);
  b.visibility(false);
  await b.reply({ state: 'unpaired' });
  assert.equal(b.status.hidden, true);
  assert.equal(b.timers.size, 0);
  assert.deepEqual(b.toasts, []);
});

test('navigation clears old recommendations; stale replies and logout cannot restore them', async () => {
  const b = browser('#/cert/one/1');
  b.state.cert = { id: 'one' };
  b.startAstra();
  await b.reply({ state: 'ready', result: [6] });
  assert.match(b.status.title, /6/);
  b.tick();
  b.navigate('#/cert/two/1'); // app.js loads the next certificate asynchronously
  assert.equal(b.status.title, '');
  await b.reply({ state: 'ready', result: [9] });
  assert.equal(b.status.title, '');
  assert.doesNotMatch(b.status['aria-label'], /6|9/);
  b.tick();
  b.state.cert = { id: 'two' };
  await b.reply({ state: 'ready', result: [7] });
  assert.equal(b.status.title, '');
  b.tick();
  b.stopAstra();
  await b.reply({ state: 'ready', result: [8] });
  assert.equal(b.status.hidden, true);
  assert.equal(b.timers.size, 0);
  b.startAstra();
  assert.deepEqual(b.requests.at(-1).body, { cert_id: 'two' });
});
