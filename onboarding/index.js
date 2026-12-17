import {createElement as h, useRef, useState} from 'react';
import {readFileSync, writeFileSync} from 'node:fs';
import {render, useApp, useInput, usePaste, useWindowSize} from 'ink';
import {Screen} from './screen.js';
import {start, step} from './flow.js';

function Wizard({config}) {
  const [state, setState] = useState(() => start(config));
  const latest = useRef(state);
  const {exit} = useApp();
  const {columns, rows} = useWindowSize();
  function handle(input, key = {}) {
    if ((columns < 34 || rows < 15) && !(key.ctrl && input === 'c')) return;
    if (latest.current.cancel || latest.current.confirmed) return;
    const next = step(config, latest.current, input, key);
    latest.current = next;
    if (next.cancel || next.confirmed) exit(next);
    else setState(next);
  }
  useInput(handle);
  usePaste(value => handle(value.trim()));
  return h(Screen, {config, state, columns, rows});
}

if (Number(process.versions.node.split('.')[0]) < 22 || !process.stdin.isTTY || !process.stdout.isTTY || !process.argv[3]) {
  console.error('Run python af.py init --ink in a terminal with Node 22+.');
  process.exitCode = 1;
} else {
  const config = JSON.parse(readFileSync(process.argv[2], 'utf8'));
  const app = render(h(Wizard, {config}), {alternateScreen: true, exitOnCtrlC: false, patchConsole: false});
  const result = await app.waitUntilExit();
  if (result?.confirmed) writeFileSync(process.argv[3], JSON.stringify(result.confirmed), {flag: 'wx', mode: 0o600});
  else process.exitCode = 130;
}
