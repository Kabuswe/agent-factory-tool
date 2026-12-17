// Keep every edit in memory until the user confirms the review screen.
export const titles = ['Primary', 'Fallback', 'Traces', 'Review'];
export const names = {codex: 'Codex', claude: 'Claude Code', gemini: 'Gemini CLI', opencode: 'OpenCode', grok: 'Grok Build', hermes: 'Hermes Agent', none: 'No fallback'};
export const stage = field => ({primary: 0, model: 0, fallback: 1, fallback_model: 1, routes: 1, extra: 1, extra_model: 1, limit: 2, review: 3})[field];
export const listing = field => ['primary', 'fallback', 'extra'].includes(field);
export const choices = (config, field) => field === 'fallback' ? ['none', ...config.providers] : config.providers;

export const harness = (v, field) => field === 'model' ? v.primary : field === 'extra_model' ? v.extra : v.fallback;
export const qualified = name => ['opencode', 'hermes'].includes(name);
export const routeList = v => [v.primary + '=' + v.model,
  ...(v.fallback === 'none' ? [] : [v.fallback + '=' + v.fallback_model, ...(v.extra_routes || [])])];

function arrange(state, routes, index) {
  const [primary, model] = routes[0].split('=');
  const [fallback, fallback_model] = (routes[1] || 'none=').split('=');
  const values = {...state.values, primary, model, fallback, fallback_model, extra_routes: routes.slice(2)};
  return {...go(state, 'routes', values), index};
}

export function start(config) {
  return {field: 'primary', values: {...config.choice, limit: config.limit}, draft: '', error: ''};
}

function go(state, field, values = state.values) {
  return {field, values, draft: String(values[field] ?? ''), replace: true, error: ''};
}

export function step(config, state, input, key = {}) {
  const {field, values, draft} = state;
  if (key.ctrl && input === 'c') return {cancel: true};
  if (key.escape) {
    const previous = {routes: 'fallback', extra: 'routes', extra_model: 'extra', model: 'primary', fallback: 'model', fallback_model: 'fallback',
      limit: config.maxRoutes ? 'routes' : values.fallback === 'none' ? 'fallback' : 'fallback_model', review: 'limit'};
    return field === 'primary' ? {cancel: true} : go(state, previous[field]);
  }
  const nextPage = config.maxRoutes ? 'routes' : 'limit';
  if (field === 'routes') {
    const routes = routeList(values);
    const i = state.index || 0;
    if (key.upArrow || key.downArrow)
      return {...state, index: (i + (key.downArrow ? 1 : -1) + routes.length) % routes.length};
    if (input === 'a' && routes.length < config.maxRoutes) {
      const extra = config.installed[0] || config.providers[0];
      return go(state, 'extra', {...values, extra, extra_model: config.defaults[extra]});
    }
    if (input === 'x' && routes.length > 1) {
      routes.splice(i, 1);
      return arrange(state, routes, Math.min(i, routes.length - 1));
    }
    if (key.leftArrow || key.rightArrow) {
      const j = i + (key.rightArrow ? 1 : -1);
      if (j < 0 || j >= routes.length) return state;
      [routes[i], routes[j]] = [routes[j], routes[i]];
      return arrange(state, routes, j);
    }
    if (key.return) {
      if (new Set(routes).size !== routes.length) return {...state, error: 'Remove duplicate routes with x.'};
      return go(state, 'limit');
    }
    return state;
  }
  if (listing(field)) {
    const items = choices(config, field);
    const delta = key.downArrow || key.rightArrow ? 1 : key.upArrow || key.leftArrow ? -1 : 0;
    if (delta) {
      const provider = items[(items.indexOf(values[field]) + delta + items.length) % items.length];
      const model = field === 'primary' ? 'model' : field + '_model';
      const saved = config.choice[field] === provider ? config.choice[model] : config.defaults[provider];
      return {...state, values: {...values, [field]: provider, [model]: provider === 'none' ? '' : saved}};
    }
    if (!key.return) return state;
    return go(state, field === 'primary' ? 'model' : values[field] === 'none' ? nextPage : field + '_model');
  }
  if (field === 'review') return key.return ? {confirmed: config.maxRoutes ?
    {routes: routeList(values), limit: values.limit} : values} : state;
  const provider = harness(values, field);
  const options = config.catalog?.[provider] || [];
  if (field !== 'limit' && options.length && (key.upArrow || key.downArrow)) {
    const i = options.indexOf(draft);
    const index = i < 0 ? 0 : (i + (key.downArrow ? 1 : -1) + options.length) % options.length;
    return {...state, draft: options[index], replace: true, error: ''};
  }
  if (key.return) {
    const value = draft.trim();
    if (field === 'limit') {
      if (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > config.max)
        return {...state, error: 'Choose a whole number from 1 to ' + config.max + '.', replace: true};
      return go(state, 'review', {...values, limit: Number(value)});
    }
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._:/+~-]{0,127}$/.test(value))
      return {...state, error: 'Enter a valid model ID.', replace: true};
    if (qualified(provider) && !/^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9]/.test(value))
      return {...state, error: 'Enter provider/model, including the provider ID.', replace: true};
    if (field === 'extra_model') {
      const routes = routeList(values);
      const item = provider + '=' + value;
      if (routes.includes(item)) return {...state, error: 'Already in the route list.', replace: true};
      return arrange(state, [...routes, item], routes.length);
    }
    if (field === 'fallback_model' && values.primary === values.fallback && value === values.model)
      return {...state, error: 'Choose a different model or provider.', replace: true};
    return go(state, field === 'model' ? 'fallback' : nextPage, {...values, [field]: value});
  }
  if (key.backspace || key.delete || (key.ctrl && input === 'u'))
    return {...state, draft: key.ctrl ? '' : draft.slice(0, -1), replace: false, error: ''};
  if (key.ctrl || key.meta || !input || /[\x00-\x1f\x7f]/.test(input)) return state;
  const next = (state.replace ? '' : draft) + input;
  return {...state, draft: next, replace: false, error: ''};
}
