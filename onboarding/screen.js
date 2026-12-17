import {createElement as h} from 'react';
import {Box, Text} from 'ink';
import {titles, names, stage, listing, choices, harness, qualified, routeList} from './flow.js';

const mint = '#5eead4', violet = '#c4b5fd', muted = '#94a3b8', bright = '#e2e8f0';
const text = (s, color = bright, props = {}) => h(Text, {color, ...props}, s);
const row = (props, ...children) => h(Box, props, ...children);
const stack = (props, ...children) => row({flexDirection: 'column', ...props}, ...children);
const heading = {
  routes: 'Set the fallback order', extra: 'Add a route', extra_model: 'Set the next model',
  primary: 'Choose a primary provider', model: 'Set the primary model',
  fallback: 'Choose a fallback', fallback_model: 'Set the fallback model',
  limit: 'Set the trace size limit', review: 'Review your setup',
};
const guide = {
  routes: 'Try each route in order. Use left and right to move the selected route.',
  extra: 'Choose the CLI for this route.', extra_model: 'Use an available model ID or type your own.',
  primary: 'This CLI handles triage and weekly analysis.',
  fallback: 'A second model can take over if the first fails.',
  model: 'Use the model ID supported by your chosen CLI.',
  fallback_model: 'You can use a different model on the same CLI.',
  limit: 'Larger files use more time and memory. Prompt sizes stay the same.',
  review: 'Providers may receive session data. Saving runs live model checks.',
};
const status = (config, v) => v === 'none' ? 'Stop on failure' :
  config.installed.includes(v) ? 'CLI detected' : 'Not on PATH';
const modelName = (provider, model) => names[provider] + (model ? '  /  ' + model : '');

export function Screen({config, state, columns, rows}) {
  const {values: v, field, draft, error} = state;
  const current = stage(field);
  const width = Math.min(columns, 90);
  const compact = width < 68 || rows < 23;
  const small = width < 48;
  if (width < 34 || rows < 15)
    return text('Enlarge terminal to 34 × 15 or press Ctrl+C.', violet);
  const progress = titles.map((title, n) =>
    text((n < current ? '✓ ' : n === current ? '● ' : '○ ') + title, n < current ? mint : n === current ? violet : muted,
      {key: title, bold: n === current}));
  const summary = (label, value) => row({key: label},
    row({width: small ? 10 : 15, flexShrink: 0}, text(label, muted)),
    row({flexShrink: 1}, text(value, bright)));
  const effective = n => Number(n) > config.ceiling ? '  (effective cap ' + config.ceiling + ' MiB)' : '';
  let content;
  if (field === 'routes') {
    content = routeList(v).map((item, i) => {
      const selected = i === (state.index || 0);
      const [provider, model] = item.split('=');
      return text((selected ? '\u276f ' : '  ') + (i + 1) + '   ' + modelName(provider, model),
        selected ? mint : bright, {key: i, bold: selected});
    });
    content.push(text(error || 'A  Add    X  Remove    \u2191\u2193  Select    \u2190\u2192  Move', error ? '#fb923c' : violet, {key: 'actions'}));
  } else if (listing(field)) {
    content = choices(config, field).map(id => {
      const selected = v[field] === id;
      return row({key: id, justifyContent: 'space-between', paddingRight: small ? 0 : 2},
        text((selected ? '❯ ' : '  ') + names[id], selected ? mint : bright, {bold: selected}),
        text(status(config, id), selected ? mint : muted));
    });
  } else if (field === 'review') {
    content = [
      summary('Primary', modelName(v.primary, v.model)),
      summary('Fallback', modelName(v.fallback, v.fallback_model)),
      ...routeList(v).slice(2).map((item, i) => summary('Route ' + (i + 3), modelName(...item.split('=')))),
      summary('Traces', v.limit + ' MiB per file' + effective(v.limit)),
      summary('Data', config.data.replace(/[\x00-\x1f\x7f]/g, '')),
      summary('Schedule', config.schedule ? 'Install Windows tasks' : 'No new tasks'),
    ];
  } else {
    const limit = field === 'limit';
    const hint = limit ? '1–' + config.max + ' MiB per file' + effective(draft) :
      names[harness(v, field)] + (qualified(harness(v, field)) ? '  /  provider/model' : '');
    const options = config.catalog?.[harness(v, field)] || [];
    content = [
      text(hint, violet, {key: 'hint'}),
      text('❯ ' + draft.slice(-Math.max(10, width - 14)) + '▏', mint, {bold: true, key: 'draft'}),
      !limit && options.length > 0 && text('\u2191\u2193  Browse ' + options.length + ' saved or listed IDs', muted, {key: 'catalog'}),
      text(error || 'Type to replace   ·   Ctrl+U clears', error ? '#fb923c' : muted, {key: 'edit'}),
    ];
  }
  const keyLegend = field === 'review' ? 'Enter  Save and run setup' :
    listing(field) ? '↑↓  Select    Enter  Continue' : 'Enter  Accept';
  return stack({width, paddingX: small ? 0 : 1},
    row({justifyContent: 'space-between', marginTop: compact ? 0 : 1},
      text('▰▰  AGENT FACTORY', mint, {bold: true}),
      text((small ? '' : 'SETUP   /   ') + '0' + (current + 1) + ' of 04', muted)),
    !small && row({marginTop: compact ? 0 : 1, justifyContent: 'space-between'}, ...progress),
    stack({borderStyle: 'round', borderColor: '#475569', paddingX: compact ? 1 : 3,
      paddingY: compact ? 0 : 1, marginTop: compact ? 0 : 1},
      text(heading[field], bright, {bold: true}),
      (!small || field === 'review' || field === 'routes') && text(guide[field], muted),
      stack({marginTop: 1, minHeight: compact ? 4 : 6}, ...content),
      !compact && field !== 'review' && text(field === 'primary' ?
        'CLI detection checks PATH. Model access is tested after setup.' :
        'Primary   ' + modelName(v.primary, v.model), violet)),
    row({marginTop: compact ? 0 : 1, justifyContent: 'space-between', flexWrap: 'wrap'},
      text(keyLegend, mint, {bold: true}), text(field === 'primary' ? 'Esc  Cancel' : 'Esc  Back    Ctrl+C  Cancel', muted)));
}
