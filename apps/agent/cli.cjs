#!/usr/bin/env node
'use strict';

const { spawnSync } = require('node:child_process');
const { resolve } = require('node:path');

const root = resolve(__dirname, '../..');
const args = process.argv.slice(2);
if (!args.length) args.push('install');
if (['codex', 'claude'].includes(args[0])) args.splice(0, 1, 'install', args[0], '--run');
if (args[0] === 'install') args.push('--user');

const candidates = process.platform === 'win32'
  ? [['py', '-3'], ['python'], ['python3']]
  : [['python3'], ['python']];
for (const [cmd, ...flags] of candidates) {
  const options = { cwd: root, windowsHide: true };
  const check = spawnSync(cmd, [...flags, '-I', '-c', 'import sys; sys.exit(sys.version_info < (3, 9))'], options);
  if (check.status !== 0) continue;
  const result = spawnSync(cmd, [...flags, '-E', '-s', '-B', '-m', 'apps.agent', ...args],
    { ...options, stdio: 'inherit' });
  if (result.error) console.error(result.error.message);
  process.exit(result.status ?? (result.signal === 'SIGINT' ? 130 : 1));
}
console.error('ATICert needs Python 3.9 or newer on PATH.');
process.exit(1);
