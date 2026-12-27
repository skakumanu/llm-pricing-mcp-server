'use strict';

/**
 * `llm-pricing-mcp pick`: which model and effort level to use, answered in the terminal.
 *
 * Reads the hosted server's public GET /performance, which needs no key, and does the
 * comparison here. For coding it uses the published cost and score of one attempt at each
 * effort level, one test at a time, because figures from two tests can't be compared. For
 * other work there are no such figures, so it compares price and quality score and says so:
 * demanding work starts with quality, everyday work with cost, and anything else shows both ends.
 * For 3D work it picks nothing: it names public 3D boards and lists prices. It links to those boards
 * and copies no result from them, because their terms don't allow it or don't say.
 * `pick small` compares small language models the same way as other work, and says how many have no score.
 * Plain words, such as `pick for 3d`, are read in ./words.js.
 */

const { readWords, explain } = require('./words.js');

const USAGE = `Which model and effort level should I use? No sign-up, no key.

  npx -y llm-pricing-mcp pick [coding|general|small|3d|your own words] [options]

  coding      cost and score of one attempt at each effort level (default)
  general     price and quality score, for work with no published effort costs
  small       the same for small language models, up to 15 billion parameters
  3d          where to see who is best at 3D, and what the models cost
  your words  such as: pick fix a python bug, or: pick write a sales email
              They are read on your computer and never sent.

  --max-cost <usd>    coding: most to pay for one attempt
                      general, small and 3d: highest average price per 1M tokens
  --min-score <n>     lowest score to accept (coding: test score, others: quality score)
  --json              print the answer as JSON
  --help              show this text
`;

// Without limits, the pick is the cheapest option that scores at least this share of the top score.
const NEAR_TOP = 0.9;

const BOARDS_3D = [
  { name: 'Design Arena, Blender', good_for: 'Blender models and scenes', how: 'people vote between two results',
    url: 'https://intelligence.ai/leaderboard/code/blender' },
  { name: 'BenchCAD', good_for: 'Exact parts from drawings', how: 'measured; makers report some of the scores themselves',
    url: 'https://benchcad.com/leaderboard.html' },
];
const PRICES_SHOWN = 10;

const MEDIA_ANSWER = (read) => `You asked about: ${read.asked}
Read as making images, video or sound, because of ${read.because.slice(0, 3).map((w) => `"${w}"`).join(', ')}.

No answer: this command covers models that write text. It has no prices or tests for this kind of work.
If you want text about it, run: npx -y llm-pricing-mcp pick general`;

const ASK = 'For an answer about your own task, an AI model can help. This sends your question to the server:\n'
  + 'npx -y llm-pricing-mcp ask "your question"';

class UsageError extends Error {}

function parseArgs(argv) {
  const opts = { kind: 'coding', read: null, maxCost: null, minScore: null, json: false, help: false };
  const words = [];
  for (let i = 0; i < argv.length; i++) {
    const [flag, inline] = argv[i].split(/=(.*)/s);
    if (flag === '--json') opts.json = true;
    else if (flag === '--help' || flag === '-h') opts.help = true;
    else if (flag === '--max-cost' || flag === '--min-score') {
      const raw = inline !== undefined ? inline : argv[++i];
      const value = Number(raw);
      if (raw === undefined || raw.trim() === '' || !Number.isFinite(value) || value < 0) {
        throw new UsageError(`${flag} needs a number, for example ${flag} ${flag === '--max-cost' ? '1' : '45'}`);
      }
      opts[flag === '--max-cost' ? 'maxCost' : 'minScore'] = value;
    } else if (/^[-\u2010-\u2015\u2212]/.test(argv[i])) {
      // Also the long dashes that a document editor puts in, or a limit would be taken for a word
      throw new UsageError(`Unknown option: ${argv[i]}`);
    } else words.push(...argv[i].split(/\s+/).filter(Boolean));
  }
  // Only `3d` alone asks for that answer: "3d blog post" still has to be read
  if (words.length === 1 && words[0].toLowerCase() === '3d') return { ...opts, kind: '3d' };
  // The same for `small`: "small business website" is about the business
  if (/^small(?: (?:language )?models?)?$/i.test(words.join(' '))) return { ...opts, kind: 'small' };
  const first = ['coding', 'general'].find((kind) => words.length && words[0].toLowerCase() === kind);
  if (first && words.length === 1) opts.kind = first;
  else if (words.length) {
    opts.read = readWords(words, first);
    opts.kind = opts.read.kind;
  }
  return opts;
}

/** Options worth considering: cheapest first, each one scoring higher than every cheaper one. */
function worthConsidering(options) {
  const sorted = [...options].sort((a, b) => a.cost - b.cost || b.score - a.score);
  let best = -Infinity;
  return sorted.filter((o) => o.score > best && ((best = o.score), true));
}

function choose(options, { maxCost, minScore, read }) {
  const list = worthConsidering(options);
  const affordable = maxCost === null ? list : list.filter((o) => o.cost <= maxCost);
  if (minScore !== null) return affordable.find((o) => o.score >= minScore) || null;
  if (maxCost !== null) return affordable[affordable.length - 1] || null;
  const top = list[list.length - 1];
  if (read && read.level === 'demanding') return top;
  return list.find((o) => o.score >= top.score * NEAR_TOP);
}

function reason(opts, pick) {
  const { maxCost, minScore } = opts;
  if (minScore !== null && maxCost !== null) return 'the cheapest that meets both limits';
  if (minScore !== null) return `the cheapest that scores ${minScore} or more`;
  if (maxCost !== null) return `the highest score for ${usd(maxCost)} or less`;
  return pick.isTop ? 'the highest score' : 'the cheapest within 10% of the top score';
}

function usd(n) {
  return `$${n >= 0.1 || n === 0 ? n.toFixed(2) : Number(n.toPrecision(2))}`;
}

const obtainable = (m) => !(m.access && m.access.status === 'restricted');

function codingTests(models) {
  const tests = new Map();
  for (const m of models.filter(obtainable)) {
    for (const t of m.task_costs || []) {
      if (!tests.has(t.test)) tests.set(t.test, { about: t, models: new Set(), options: [] });
      const entry = tests.get(t.test);
      entry.models.add(m.model_name);
      for (const l of t.levels) {
        entry.options.push({ model: m.model_name, provider: m.provider, effort: l.effort, cost: l.cost_usd, score: l.score });
      }
    }
  }
  return [...tests.values()];
}

function generalOptions(models) {
  return models
    .filter((m) => obtainable(m) && m.quality_score && m.cost_per_input_token > 0 && m.cost_per_output_token > 0)
    .map((m) => ({
      model: m.model_name,
      provider: m.provider,
      input: m.cost_per_input_token * 1e6,
      output: m.cost_per_output_token * 1e6,
      // Rounded so that 2e-6 + 1e-5 is not a hair above the limit someone types
      ...(isSmall(m) ? { billions: m.size.billion_parameters } : {}),
      cost: Number((((m.cost_per_input_token + m.cost_per_output_token) / 2) * 1e6).toFixed(6)),
      score: m.quality_score,
      source: m.quality_source,
    }));
}

const isSmall = (m) => Boolean(m.size && m.size.is_small);

/** Small models with a price but no quality score: they can't be ranked, only counted and priced. */
function unscoredSmall(models) {
  const free = models.filter((m) => isSmall(m) && obtainable(m) && !m.quality_score && m.cost_per_input_token > 0 && m.cost_per_output_token > 0);
  // Scored as 1 only to reuse the same price conversion; the score is dropped again
  return generalOptions(free.map((m) => ({ ...m, quality_score: 1 })))
    .map(({ score, source, ...o }) => o).sort((a, b) => a.cost - b.cost);
}

function table(rows) {
  const widths = rows[0].map((_, c) => Math.max(...rows.map((r) => r[c].length)));
  return rows.map((r) => ('  ' + r.map((cell, c) => cell.padEnd(widths[c])).join('  ')).trimEnd()).join('\n');
}

function answer(options, opts) {
  const list = worthConsidering(options);
  const pick = choose(options, opts);
  const top = list[list.length - 1];
  if (pick) pick.isTop = pick === top;
  // Nothing says how hard the work is: a single pick would only show the rule, so both ends are given
  const unsure = opts.kind !== 'coding' && opts.maxCost === null && opts.minScore === null && !(opts.read && opts.read.level);
  return { list, pick, strongest: unsure && pick && pick !== top ? top : null };
}

function nothingFits(list, what) {
  const [cheapest, top] = [list[0], list[list.length - 1]];
  return `Nothing fits those limits. The cheapest ${what} is ${usd(cheapest.cost)} and the top score is ${top.score}.`;
}

function renderCoding(test, opts) {
  const { list, pick } = answer(test.options, opts);
  const a = test.about;
  // The publisher is not a neutral party when it tested its own models
  const makers = [...new Set(test.options.map((o) => o.provider))].filter((p) => a.credit.includes(p));
  const out = ['For a coding task'];
  if (pick) {
    out.push('', `  Start with ${pick.model} at ${pick.effort} effort: ${usd(pick.cost)} an attempt, score ${pick.score.toFixed(1)}`,
      `  (${reason(opts, pick)})`);
  } else out.push('', `  ${nothingFits(list, 'attempt')}`);
  out.push('', 'Paying more only helps in these steps:', '',
    table([['', 'COST', 'SCORE', 'MODEL', 'EFFORT'],
      ...list.map((o) => [o === pick ? '>' : '', usd(o.cost), o.score.toFixed(1), o.model, o.effort])]), '',
    `The other ${test.options.length - list.length} of ${test.options.length} combinations cost as much or more without scoring higher.`, '',
    `Source: ${a.test}, ${a.measures}. ${a.credit}, ${a.published_on}.`,
    `${a.url}`,
    `One test, ${test.models.size} models. Cost is one attempt, finished or not; score is out of 100.`,
    ...(makers.length ? [`${makers.join(' and ')} makes some of the models in this test.`] : []),
    'Your own tasks will cost something else, and other kinds of work may rank differently.');
  return out.join('\n');
}

function renderGeneral(options, opts) {
  const { list, pick, strongest } = answer(options, opts);
  const about = (o) => `${o.model} from ${o.provider}: ${usd(o.input)} in and ${usd(o.output)} out per 1M tokens, quality ${o.score.toFixed(1)}`;
  const source = (list.find((o) => o.source) || {}).source;
  const out = [opts.read && !opts.read.clear ? 'General answer' : 'For work other than coding'];
  if (strongest) {
    out.push('', `  Low cost:  ${about(pick)}`, `  Strongest: ${about(strongest)}`,
      '  Try the first for simple, repeated work and the second where a wrong answer is costly.');
  } else if (pick) {
    out.push('', `  Start with ${about(pick)}`, `  (${reason(opts, pick)})`);
  } else out.push('', `  ${nothingFits(list, 'average price per 1M tokens')}`);
  out.push('', 'Paying more only helps in these steps:', '',
    table([['', 'IN', 'OUT', 'QUALITY', 'MODEL', 'PROVIDER'],
      ...list.map((o) => [o === pick || o === strongest ? '>' : '', usd(o.input), usd(o.output), o.score.toFixed(1), o.model, o.provider])]), '',
    ...(opts.read && opts.read.board ? [`See how people rate models at this work: ${opts.read.board.name} (${opts.read.board.how})`, opts.read.board.url, ''] : []),
    'No effort level here: no published test in this data covers other kinds of work.',
    'A higher effort level means more thinking, and thinking is billed as output.',
    `Quality is out of 100${source ? `, from the ${source.name} (${source.url}), read ${source.as_of}` : ''}. Prices are per 1M tokens in USD.`, '', ASK);
  return out.join('\n');
}

function renderSmall(options, unscored, opts) {
  const { list, pick, strongest } = answer(options, opts);
  const about = (o) => `${o.model} from ${o.provider}: ${usd(o.input)} in and ${usd(o.output)} out per 1M tokens, quality ${o.score.toFixed(1)}`;
  const source = (list.find((o) => o.source) || {}).source;
  const out = ['Small language models, up to 15 billion parameters'];
  if (strongest) out.push('', `  Low cost:  ${about(pick)}`, `  Strongest: ${about(strongest)}`);
  else if (pick) out.push('', `  Start with ${about(pick)}`, `  (${reason(opts, pick)})`);
  else out.push('', `  ${nothingFits(list, 'average price per 1M tokens')}`);
  out.push('', 'Paying more only helps in these steps:', '',
    table([['', 'IN', 'OUT', 'QUALITY', 'BILLIONS', 'MODEL', 'PROVIDER'],
      ...list.map((o) => [o === pick || o === strongest ? '>' : '', usd(o.input), usd(o.output), o.score.toFixed(1), String(o.billions), o.model, o.provider])]), '');
  if (unscored.length) {
    const c = unscored[0];
    out.push(`Not compared: ${unscored.length} more small ${unscored.length === 1 ? 'listing has' : 'listings have'} no quality score. The cheapest is ${c.model} from ${c.provider}, ${usd(c.input)} in and ${usd(c.output)} out.`);
  }
  out.push('Models without a recorded size are left out. BILLIONS is the total number of parameters.',
    'Small models score lower than the largest ones: pick general compares them all.',
    `Quality is out of 100${source ? `, from the ${source.name} (${source.url}), read ${source.as_of}` : ''}. Prices are per 1M tokens in USD.`, '', ASK);
  return out.join('\n');
}

/** The models with the highest general quality score within the limits, cheapest first. */
function prices3d(options, { maxCost, minScore }) {
  return options
    .filter((o) => (maxCost === null || o.cost <= maxCost) && (minScore === null || o.score >= minScore))
    .sort((a, b) => b.score - a.score || a.cost - b.cost)
    .slice(0, PRICES_SHOWN)
    .sort((a, b) => a.cost - b.cost || b.score - a.score);
}

function render3d(list) {
  const out = ['For 3D work', '', '  No pick: price and general quality do not show which model is good at 3D.', '',
    'See who leads on the board that fits your work:', ''];
  for (const b of BOARDS_3D) out.push(`  ${b.good_for}: ${b.name} (${b.how})`, `  ${b.url}`, '');
  if (!list.length) return [...out, 'No model here fits those limits.'].join('\n');
  out.push('Then check what it costs, per 1M tokens in USD:', '',
    table([['IN', 'OUT', 'MODEL', 'PROVIDER'], ...list.map((o) => [usd(o.input), usd(o.output), o.model, o.provider])]), '',
    `Shown: up to ${PRICES_SHOWN} models with the highest general quality scores here, cheapest first. This is not a 3D ranking.`,
    'The boards are run by others and can change. Their results are not copied here.', '', ASK);
  return out.join('\n');
}

function asJson(options, opts, extra) {
  const { list, pick, strongest } = answer(options, opts);
  const clean = ({ isTop, source, ...o }) => o;
  return { ...extra, pick: pick ? { ...clean(pick), reason: reason(opts, pick) } : null,
    ...(strongest ? { strongest: clean(strongest) } : {}), steps: list.map(clean) };
}

async function fetchModels(endpoint, timeoutMs) {
  const url = new URL('performance', endpoint).href;
  let res;
  try {
    res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
  } catch (err) {
    throw new Error(err.name === 'TimeoutError' ? `No answer from ${url} in time. Please try again.` : `Could not reach ${url}: ${err.message}`);
  }
  if (!res.ok) throw new Error(`${url} answered HTTP ${res.status}. Please try again later.`);
  const body = await res.json().catch(() => null);
  if (!body || !Array.isArray(body.models)) throw new Error(`${url} did not answer with a list of models.`);
  return body.models;
}

/** Runs the command and returns the exit code: 0 answered, 1 nothing fits or no data, 2 wrong usage. */
async function run(argv, { endpoint, timeoutMs, stdout, stderr }) {
  try {
    const opts = parseArgs(argv);
    if (opts.help) {
      stdout.write(USAGE);
      return 0;
    }
    if (opts.kind === 'media') {
      const asked = { asked: opts.read.asked, read_as: 'media', kind: 'media', pick: null };
      stdout.write((opts.json ? JSON.stringify([asked], null, 2) : MEDIA_ANSWER(opts.read)) + '\n');
      return 1;
    }
    const models = await fetchModels(endpoint, timeoutMs);
    const asked = opts.read ? { asked: opts.read.asked, read_as: opts.read.clear ? opts.kind : 'unclear' } : {};
    let results, text;
    if (opts.kind === 'coding') {
      const tests = codingTests(models);
      results = tests.map((t) => asJson(t.options, opts, {
        ...asked, kind: 'coding', test: t.about.test, cost: 'USD for one attempt', credit: t.about.credit,
        url: t.about.url, published_on: t.about.published_on,
      }));
      text = () => tests.map((t) => renderCoding(t, opts)).join('\n\n');
    } else if (opts.kind === 'small') {
      const options = generalOptions(models.filter(isSmall));
      const unscored = unscoredSmall(models);
      results = options.length ? [asJson(options, opts, { kind: 'small', max_billion_parameters: 15,
        cost: 'average USD per 1M tokens', without_score: unscored })] : [];
      text = () => renderSmall(options, unscored, opts);
    } else if (opts.kind === '3d') {
      const options = generalOptions(models);
      const list = prices3d(options, opts);
      results = options.length ? [{ ...asked, kind: '3d', pick: null, why_no_pick: 'no 3D test results in this data',
        boards: BOARDS_3D, cost: 'average USD per 1M tokens', prices: list.map(({ source, ...o }) => o) }] : [];
      text = () => render3d(list);
    } else {
      const options = generalOptions(models);
      results = options.length ? [asJson(options, opts, { ...asked, kind: 'general',
        ...(opts.read && opts.read.level ? { level: opts.read.level } : {}),
        ...(opts.read && opts.read.board ? { board: { name: opts.read.board.name, how: opts.read.board.how, url: opts.read.board.url } } : {}),
        cost: 'average USD per 1M tokens' })] : [];
      text = () => renderGeneral(options, opts);
    }
    if (!results.length) {
      throw new Error(opts.kind === 'coding'
        ? 'The server has no published costs by effort level right now. Try: npx -y llm-pricing-mcp pick general'
        : `The server has no priced ${opts.kind === 'small' ? 'small models' : 'models'} with a quality score right now.`);
    }
    const intro = opts.read ? `${explain(opts.read, opts)}\n\n` : '';
    stdout.write((opts.json ? JSON.stringify(results, null, 2) : intro + text()) + '\n');
    return results.some((r) => r.pick || (r.prices && r.prices.length)) ? 0 : 1;
  } catch (err) {
    stderr.write(`llm-pricing-mcp: ${err.message}\n${err instanceof UsageError ? `\n${USAGE}` : ''}`);
    return err instanceof UsageError ? 2 : 1;
  }
}

module.exports = { run, USAGE, UsageError, choose, codingTests, fetchModels, generalOptions, table, usd };
