// Run the client conversions shipped in app.js, without rendering a UI or making requests.
'use strict';
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const noop = () => {};
const el = { addEventListener: noop, setAttribute: noop, classList: { toggle: noop } };
const context = vm.createContext({
  document: { querySelector: () => el, addEventListener: noop },
  window: { addEventListener: noop }, location: { href: 'http://localhost/' }, URL,
  localStorage: { getItem: () => null, setItem: noop }, navigator: { onLine: true },
  clearTimeout: noop, setTimeout: noop, requestAnimationFrame: noop, cancelAnimationFrame: noop,
  input,
});
const source = fs.readFileSync(process.argv[2], 'utf8');
if (!/\nboot\(\);\s*$/.test(source)) throw Error('Check client bootstrap before replay');
vm.runInContext(source.replace(/\nboot\(\);\s*$/, ''), context);
const output = vm.runInContext(`
  S.cert = { data: input.data };
  if (input.configuration) {
    S.cfg = input.configuration;
  } else if (input.images) {
    S.images = input.images;
    if (input.shot_order) setShotOrder(input.shot_order);
    S.seq = input.seq;
    syncChips();
    if (input.step4) dedupeSns();
  } else {
    S.cert.data.groups = S.cert.data.cfg_draft.machines.map(cfgGroup);
  }
  JSON.stringify(input.configuration ? cfgDefaultStts() : S.cert.data);
`, context);
process.stdout.write(output);
