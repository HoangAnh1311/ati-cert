'use strict';

// Run with `node tests/astra/browser.js`. No server, browser, or real timers.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../../apps/web/astra.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const digest = 'ab12ef34' + '9'.repeat(56);

function browser(hash = '', hidden = false, protocol = 'https') {
  const location = new URL(`${protocol}://example.test/app?lang=vi` + hash);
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
  const disconnect = Object.assign(new EventTarget(), {
    hidden: true, disabled: false,
    click() { this.dispatchEvent(new Event('click')); },
  });
  const document = Object.assign(new EventTarget(), {
    hidden,
    getElementById(id) {
      if (id === 'astra-disconnect') return disconnect;
      assert.equal(id, 'astra-status');
      return status;
    },
    createElement() { return { style: {}, setAttribute() {} }; },
  });
  const requests = [], toasts = [], timers = new Map();
  const answers = [], prompts = [], findings = [];
  const context = vm.createContext({
    URL, AbortController, document, location,
    history: { replaceState(_, __, url) { location.href = new URL(url, location).href; } },
    addEventListener: events.addEventListener.bind(events),
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    confirm(msg) {
      prompts.push({ msg, hash: location.hash, requests: requests.length });
      return answers.shift() ?? false;
    },
    showAstraFindings(data) { findings.push(data); },
    showLogin() { context.stopAstra(); },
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
    ...context, state, requests, status, timers, toasts, disconnect, answers, prompts, findings,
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
    async reply(data, ok = true, status = ok ? 200 : 403) {
      requests.at(-1).resolve({ ok, status, json: async () => data });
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
  assert.match(b.status.textContent, /Astra: Sẵn sàng/);
  assert.equal(b.disconnect.hidden, true);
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

test('local link is scrubbed before login; only a visible, confirmed link is sent', async () => {
  const b = browser(`#/connect/codex/${digest}`, true);
  assert.equal(b.location.href, 'https://example.test/app?lang=vi');
  b.stopAstra();
  b.startAstra();
  assert.equal(b.prompts.length, 0);
  assert.equal(b.requests.length, 0);
  b.answers.push(true);
  b.visibility(false);
  b.startAstra();
  assert.equal(b.prompts.length, 1);
  const prompt = b.prompts[0];
  assert.equal(prompt.requests, 0);
  assert.equal(prompt.hash, '');
  for (const text of ['AB12EF34', 'Terminal', 'Codex', 'chạy nền', 'máy của bạn', 'hạn mức']) {
    assert.ok(prompt.msg.includes(text));
  }
  assert.doesNotMatch(prompt.msg, /ab12ef349/i);
  const req = b.requests[0];
  assert.equal(req.path, '/api/astra/connect');
  assert.deepEqual(req.body, { provider: 'codex', digest });
  assert.equal(req.options.method, 'POST');
  assert.equal(req.options.credentials, 'same-origin');
  assert.equal(req.options.mode, 'same-origin');
  assert.equal(req.options.headers['Content-Type'], 'application/json');
  assert.equal(req.options.redirect, 'error');
  assert.equal(b.status.hidden, true);
  assert.deepEqual(b.toasts, []);
  await b.reply({ ok: true });
  assert.deepEqual(b.toasts, [{ msg: 'Đã kết nối Codex', bad: false }]);
  assert.equal(b.requests[1].path, '/api/astra/status');
  assert.deepEqual(b.requests[1].body, { cert_id: null });
  await b.reply({ state: 'offline', provider: 'codex' });
  assert.match(b.status.textContent, /Codex: Mất kết nối/);
  assert.equal(b.disconnect.hidden, false);
  b.tick();
  b.requests.at(-1).reject(new Error('unavailable'));
  await flush();
  assert.match(b.status.textContent, /Codex: Mất kết nối/);
  assert.equal(b.disconnect.hidden, false);
});

test('cancel preserves the route, active review, and outstanding poll without reconnecting', async () => {
  const b = browser('#/cert/one/3');
  Object.assign(b.state, { cert: { id: 'one' }, step: 3 });
  let routes = 0;
  b.addEventListener('hashchange', () => routes++);
  b.startAstra();
  const report = { state: 'ready', provider: 'claude', result: [3], revision: 'r1' };
  await b.reply(report);
  const before = b.status['aria-label'];
  b.tick();
  b.navigate(`#/connect/codex/${digest}`);
  assert.equal(b.prompts[0].hash, '#/cert/one/3');
  assert.equal(b.location.hash, '#/cert/one/3');
  assert.equal(routes, 0);
  assert.equal(b.requests.length, 2);
  assert.equal(b.requests[1].options.signal.aborted, false);
  assert.equal(b.status['aria-label'], before);
  assert.equal(b.findings.at(-1), report);
  assert.equal(b.disconnect.hidden, false);
  assert.deepEqual(b.toasts, []);
  await b.reply({ state: 'busy', provider: 'claude' });
  assert.match(b.status.textContent, /Claude: Đang xử lý/);
  b.tick();
  assert.equal(b.requests.at(-1).path, '/api/astra/status');
  assert.equal(b.prompts.length, 1);
});

test('unpaired stays idle on cancel or malformed links; a fresh link can connect once', async () => {
  const b = browser('#/catalog');
  b.startAstra();
  await b.reply({ state: 'unpaired', provider: 'claude' });
  assert.equal(b.disconnect.hidden, true);
  for (const suffix of [`codex/${digest.toUpperCase()}`, `claude/${digest.slice(1)}`, `codex/${digest}0`,
    `claude/${digest}/extra`, `other/${digest}`, `<img>/${digest}`, '']) {
    b.navigate('#/connect/' + suffix);
    assert.equal(b.location.hash, '#/catalog');
    assert.equal(b.toasts.at(-1).bad, true);
  }
  assert.equal(b.prompts.length, 0);
  assert.ok(b.toasts.every(t => !t.msg.includes(digest) && !t.msg.includes('<')));
  b.navigate(`#/connect/claude/${digest}`);
  b.visibility(true);
  b.visibility(false);
  assert.equal(b.prompts.length, 1);
  assert.equal(b.requests.length, 1);
  assert.equal(b.timers.size, 0);
  b.answers.push(true, true);
  b.navigate(`#/connect/claude/${digest}`);
  assert.match(b.prompts.at(-1).msg, /Claude/);
  assert.deepEqual(b.requests.at(-1).body, { provider: 'claude', digest });
  await b.reply({ ok: 'true', detail: digest });
  assert.equal(b.toasts.at(-1).bad, true);
  assert.ok(!b.toasts.at(-1).msg.includes(digest));
  assert.equal(b.timers.size, 0);
  assert.equal(b.requests.length, 2);
  b.navigate(`#/connect/claude/${digest}`);
  await b.reply({ ok: true });
  await b.reply({ state: 'ready', provider: 'claude' });
  assert.match(b.status.textContent, /Claude: Sẵn sàng/);
  assert.equal(b.disconnect.hidden, false);

  const insecure = browser(`#/connect/claude/${digest}`, false, 'http');
  assert.equal(insecure.location.hash, '');
  insecure.startAstra();
  assert.equal(insecure.prompts.length, 0);
  assert.equal(insecure.requests[0].path, '/api/astra/status');
});

test('disconnect requires consent, recovers on failure, and clears stale results on success', async () => {
  const b = browser('#/cert/one/4');
  Object.assign(b.state, { cert: { id: 'one' }, step: 4 });
  b.startAstra();
  const report = { state: 'ready', provider: 'claude', result: [4], revision: 'r1' };
  await b.reply(report);
  b.disconnect.click();
  assert.match(b.prompts[0].msg, /Ngắt kết nối Claude/);
  assert.equal(b.requests.length, 1);
  assert.equal(b.findings.at(-1), report);
  b.answers.push(true, true);
  b.disconnect.click();
  const req = b.requests.at(-1);
  assert.equal(req.path, '/api/astra/disconnect');
  assert.deepEqual(req.body, {});
  assert.equal(req.options.method, 'POST');
  assert.equal(req.options.redirect, 'error');
  assert.equal(req.options.credentials, 'same-origin');
  assert.equal(req.options.headers['Content-Type'], 'application/json');
  assert.equal(b.findings.at(-1), null);
  assert.equal(b.status.title, '');
  assert.equal(b.disconnect.disabled, true);
  assert.deepEqual(b.toasts, []);
  await b.reply({ detail: '<script>' }, false);
  assert.equal(b.toasts.at(-1).bad, true);
  assert.equal(b.disconnect.disabled, false);
  await b.reply(report);
  b.tick();
  const poll = b.requests.at(-1);
  b.disconnect.click();
  assert.equal(poll.options.signal.aborted, true);
  await b.reply({ ok: true });
  assert.equal(b.toasts.at(-1).bad, false);
  assert.equal(b.status.hidden, true);
  assert.equal(b.disconnect.hidden, true);
  assert.equal(b.findings.at(-1), null);
  assert.equal(b.timers.size, 0);
  b.visibility(false);
  assert.equal(b.requests.at(-1).path, '/api/astra/disconnect');
});

test('reject unknown provider labels and discard stale checks and session-bound links', async () => {
  const b = browser('#/cert/one/3');
  Object.assign(b.state, { cert: { id: 'one' }, step: 3 });
  b.startAstra();
  b.state.reviewEpoch = 1;
  await b.reply({ state: 'ready', provider: '<img onerror=alert(1)>', check: { tray: 2 }, result: [1] });
  assert.equal(b.status['aria-label'], 'Astra: Sẵn sàng');
  assert.equal(b.status.title, '');
  assert.equal(b.findings.at(-1), null);
  assert.equal(b.disconnect.hidden, true);
  b.visibility(true);
  b.navigate(`#/connect/claude/${digest}`);
  b.stopAstra();
  b.startAstra();
  b.visibility(false);
  assert.equal(b.prompts.length, 0);
  assert.equal(b.requests.at(-1).path, '/api/astra/status');
  await b.reply({ state: 'ready', provider: 'codex' });
  b.answers.push(true);
  b.navigate(`#/connect/claude/${digest}`);
  await b.reply({}, false, 401);
  assert.equal(b.timers.size, 0);
  assert.equal(b.status.hidden, true);
  assert.equal(b.disconnect.hidden, true);
  b.startAstra();
  assert.equal(b.requests.at(-1).path, '/api/astra/status');
  assert.equal(b.prompts.length, 1);
});
