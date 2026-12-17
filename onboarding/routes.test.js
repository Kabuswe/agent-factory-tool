import {test} from 'node:test';
import assert from 'node:assert/strict';
import {step, start, routeList} from './flow.js';
import {Screen} from './screen.js';
import {renderToString} from 'ink';
import {createElement} from 'react';

const cfg = {
  providers: ['codex', 'opencode', 'grok', 'hermes'], installed: ['opencode'],
  maxRoutes: 8, defaults: {codex: 'test', opencode: '', grok: '', hermes: ''},
  catalog: {opencode: ['local/demo', 'another/model']},
  choice: {primary: 'codex', model: 'test', fallback: 'none', fallback_model: ''},
  data: '~/data', limit: 16, max: 256, ceiling: 256,
};
const key = (s, k) => step(cfg, s, '', {[k]: true});
const enter = s => key(s, 'return');

test('select OpenCode, discover an ID, add a second backend, reorder, remove and confirm', () => {
  let s = enter(key(start(cfg), 'downArrow'));
  assert.ok(enter(step(cfg, s, 'unqualified')).error);
  s = enter(key(s, 'downArrow'));
  s = enter(s);
  assert.equal(s.field, 'routes');
  s = enter(step(cfg, s, 'a'));
  s = enter(step(cfg, s, 'other/backup'));
  assert.deepEqual(routeList(s.values), ['opencode=local/demo', 'opencode=other/backup']);
  s = key(s, 'leftArrow');
  assert.equal(s.values.model, 'other/backup');
  s = step(cfg, s, 'x');
  assert.deepEqual(enter(enter(enter(s))).confirmed, {routes: ['opencode=local/demo'], limit: 16});
});

test('model browser, fallback order, validation and effective size render before confirmation', () => {
  const config = {...cfg, ceiling: 8};
  const render = state => renderToString(createElement(Screen, {config, state, columns: 90, rows: 26}), {columns: 90});
  let s = enter(key(start(cfg), 'downArrow'));
  assert.match(render(s), /Browse 2/);
  assert.match(render(enter(s)), /Enter a valid model ID/);
  s = key(s, 'upArrow');
  assert.match(render(s), /local\s*\/demo/);
  s = enter(enter(s));
  assert.match(render(s), /Remove/);
  assert.match(render(s), /OpenCode/);
  s = enter(s);
  assert.match(render(s), /effective cap 8 MiB/);
  assert.equal(key(s, 'escape').field, 'routes');
});

test('maximum, duplicate and disabled routes never silently change the saved order', () => {
  let s = enter(enter(enter(start(cfg))));
  assert.deepEqual(step(cfg, s, 'x'), s);
  assert.deepEqual(key(s, 'leftArrow'), s);
  const extra = enter(step(cfg, s, 'a'));
  assert.match(enter(step(cfg, extra, 'local/test')).field, /routes/);
  const same = enter(key(step(cfg, s, 'a'), 'upArrow'));
  assert.match(enter(same).error, /Already/);
  s = enter(step(cfg, extra, 'local/test'));
  assert.equal(step({...cfg, maxRoutes: 2}, s, 'a').field, 'routes');
  assert.deepEqual(key(key(s, 'leftArrow'), 'rightArrow').values, s.values);
  assert.equal(key(s, 'upArrow').index, 0);
  assert.equal(key(key(s, 'upArrow'), 'downArrow').index, 1);
});

test('existing ordered routes survive Enter and are visible during review', () => {
  const config = {...cfg, choice: {...cfg.choice, fallback: 'grok', fallback_model: 'test',
    extra_routes: ['hermes=cloud/model']}};
  let s = start(config);
  for (let i = 0; i < 6; i++) s = step(config, s, '', {return: true});
  assert.equal(s.field, 'review');
  for (const columns of [42, 72, 100]) {
    const screen = renderToString(createElement(Screen, {config, state: s, columns, rows: 32}), {columns});
    assert.match(screen, /Hermes Agent/);
    assert.match(screen, /Grok Build/);
  }
  assert.deepEqual(enter(s).confirmed.routes, ['codex=test', 'grok=test', 'hermes=cloud/model']);
});
