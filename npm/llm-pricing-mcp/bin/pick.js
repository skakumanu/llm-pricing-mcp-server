'use strict';

/**
 * `llm-pricing-mcp pick`: which model and effort level to use, answered in the terminal.
 *
 * Words typed after `pick` are read here, by ./words.js, and never sent. The server's public GET /pick,
 * which needs no key, gets the kind of work and the limits and returns the answer. The rule lives there
 * (src/services/pick.py), so this command, the API, the assistant tools and the website chat agree.
 */

const { readWords, explain, SMALL } = require('./words.js');
const { printable } = require('./ask.js');

const USAGE = `Which model and effort level should I use? No sign-up, no key.

  npx -y llm-pricing-mcp pick [coding|general|small|3d|your own words] [options]

  coding      cost and score of one attempt at each effort level (default)
  general     price and quality score, for work with no published effort costs
  small       the same for small language models, up to 15 billion parameters
  3d          where to see who is best at 3D, and what the models cost
  your words  such as: pick fix a python bug, or: pick write a sales email
              They are read on your computer and never sent. The server only gets
              the kind of work they name and your limits.

  --max-cost <usd>    coding: most to pay for one attempt
                      general, small and 3d: highest average price per 1M tokens
  --min-score <n>     lowest score to accept (coding: test score, others: quality score)
  --json              print the answer as JSON
  --help              show this text
`;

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
  if (SMALL.test(words.join(' ').toLowerCase())) return { ...opts, kind: 'small' };
  const first = ['coding', 'general'].find((kind) => words.length && words[0].toLowerCase() === kind);
  if (first && words.length === 1) opts.kind = first;
  else if (words.length) {
    opts.read = readWords(words, first);
    opts.kind = opts.read.kind;
  }
  return opts;
}

/** The public address for an answer. `pick` puts the kind of work and the limits in it, never the words. */
function address(endpoint, query) {
  const url = new URL('pick', endpoint);
  for (const [name, value] of Object.entries(query)) if (value !== null && value !== undefined) url.searchParams.set(name, value);
  return url;
}

async function fetchAnswer(url, timeoutMs, retryMs = 3000) {
  const where = `${url.origin}${url.pathname}`;
  let res, body;
  try {
    res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
    body = await res.json().catch((err) => {
      if (err.name === 'TimeoutError') throw err;
      return null;
    });
  } catch (err) {
    throw new Error(err.name === 'TimeoutError' ? `No answer from ${where} in time. Please try again.` : `Could not reach ${where}: ${err.message}`);
  }
  if (res.status === 404) {
    throw new Error(`${where} was not found. The server needs version 1.120.0 or later. If it is being updated, try again in a few minutes.`);
  }
  if (res.status === 503 && body && typeof body.detail === 'string') {
    throw Object.assign(new Error(printable(body.detail)), { noFigures: true });
  }
  // No answer from the server itself: it is starting again, which takes a few seconds
  if ([502, 503, 504].includes(res.status) && retryMs) {
    await new Promise((resolve) => setTimeout(resolve, retryMs));
    return fetchAnswer(url, timeoutMs, 0);
  }
  if (!res.ok) throw new Error(`${where} answered HTTP ${res.status}. Please try again later.`);
  if (!body || !Array.isArray(body.results) || typeof body.text !== 'string') throw new Error(`${where} did not send an answer.`);
  return body;
}

/** Runs the command and returns the exit code: 0 answered, 1 nothing fits or no data, 2 wrong usage. */
async function run(argv, { endpoint, timeoutMs, stdout, stderr }) {
  try {
    const opts = parseArgs(argv);
    if (opts.help) {
      stdout.write(USAGE);
      return 0;
    }
    const { read } = opts;
    const { results, text } = await fetchAnswer(address(endpoint, {
      kind: read && !read.clear ? 'unclear' : opts.kind, level: read && read.level, topic: read && read.topic,
      max_cost: opts.maxCost, min_score: opts.minScore,
    }), timeoutMs);
    if (opts.json) {
      const asked = read ? { asked: read.asked, read_as: read.clear ? read.kind : 'unclear' } : {};
      stdout.write(`${JSON.stringify(results.map((r) => ({ ...asked, ...r })), null, 2)}\n`);
    } else stdout.write(`${read ? `${explain(read, opts)}\n\n` : ''}${printable(text)}\n`);
    return results.some((r) => r.pick || (r.prices && r.prices.length)) ? 0 : 1;
  } catch (err) {
    stderr.write(`llm-pricing-mcp: ${err.message}\n${err instanceof UsageError ? `\n${USAGE}` : ''}`);
    return err instanceof UsageError ? 2 : 1;
  }
}

module.exports = { run, USAGE, UsageError, address, fetchAnswer };
