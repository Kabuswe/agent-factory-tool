import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToString} from 'ink';
import {Screen} from './screen.js';
import {start, step} from './flow.js';

const config = {
  providers: ['codex', 'claude', 'gemini'], installed: ['codex', 'gemini'],
  choice: {primary: 'codex', model: 'saved', fallback: 'none', fallback_model: ''},
  defaults: {codex: 'default', gemini: 'auto', claude: 'haiku'},
  data: '~/Projects/agent-guidance', schedule: false, limit: 16, max: 256, ceiling: 128,
};
const press = (s, key) => step(config, s, '', {[key]: true});
const enter = s => press(s, 'return');
const type = (s, text) => step(config, s, text);

test('Enter keeps existing models and only a review confirmation can save', () => {
  const state = enter(enter(enter(enter(start(config)))));
  assert.equal(state.field, 'review');
  assert.equal(state.confirmed, undefined);
  assert.deepEqual(enter(state).confirmed, {...config.choice, limit: 16});
  assert.equal(press(state, 'escape').field, 'limit');
  assert.deepEqual(step(config, state, 'c', {ctrl: true}), {cancel: true});
  assert.deepEqual(press(start(config), 'escape'), {cancel: true});
});

test('select a second provider, paste a model and enforce bounds', () => {
  const fallback = enter(enter(start(config)));
  const model = enter(press(fallback, 'upArrow'));
  assert.equal(model.draft, 'auto');
  const limit = enter(type(model, 'custom:backup'));
  for (const bad of ['0', '-1', '257', '4.2']) assert.ok(enter(type(limit, bad)).error);
  const review = enter(type(limit, '64'));
  assert.deepEqual(enter(review).confirmed, {...config.choice, fallback: 'gemini', fallback_model: 'custom:backup', limit: 64});
});

test('duplicate model is rejected, alternate model on the same CLI works', () => {
  const second = enter(press(enter(enter(start(config))), 'downArrow'));
  assert.ok(enter(type(second, 'saved')).error);
  assert.equal(enter(type(second, 'alternate')).field, 'limit');
  assert.ok(enter(type(second, 'invalid id')).error);
  assert.equal(press(second, 'escape').field, 'fallback');
});

test('render at narrow, typical and wide widths with visible effective cap and privacy notice', () => {
  const review = enter(type(enter(enter(enter(start(config)))), '192'));
  for (const columns of [40, 68, 100]) {
    for (const state of [start(config), review]) {
      const output = renderToString(createElement(Screen, {config, state, columns, rows: 28}), {columns});
      assert.ok(output.includes('AGENT FACTORY'));
      assert.ok(output.split('\n').length <= 28);
      if (state === review) {
        const flat = output.replace(/[│\s]+/g, ' ');
        assert.match(flat, /effective cap 128 MiB/);
        assert.match(flat, /session data/);
        assert.match(flat, /Save and run setup/);
      }
    }
  }
});
