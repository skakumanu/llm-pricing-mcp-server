'use strict';

/**
 * Reads the plain words someone types after `pick`, such as "for 3d" or "fix a python bug".
 *
 * The published costs by effort level come from a coding test, so the words count as coding only
 * when they clearly name code. Words that name 3D work get the 3D answer, which has no figures of its
 * own. Words that name other work, several kinds or none get the general figures. Everything is
 * matched here, on the user's computer; the words are never sent anywhere.
 *
 * The word lists are in ./words.json, a copy of the server's src/services/pick_words.json. The server
 * reads words the same way for its API, its assistant tools and its chat (src/services/pick_words.py).
 */

const data = require('./words.json');

const set = (lines) => new Set(lines.join(' ').split(/\s+/));
const LISTS = Object.fromEntries(Object.entries(data.lists).map(([name, { words }]) => [name, set(words)]));
const TOPICS = Object.entries(data.topics).map(([name, words]) => ({ name, words: set(words) }));
// "Code" in phrases like "dress code" has nothing to do with programs
const NOT_CODE = new RegExp(data.patterns.not_code, 'g');
const PHRASES = new RegExp(data.patterns.phrases, 'g');
// A limit in plain words is easy to miss, so it gets its own notice. PowerShell turns "$1" into nothing.
const LIMIT = new RegExp(data.patterns.limit);
const SMALL = new RegExp(data.patterns.small);

const unique = (list) => [...new Set(list)];

/** What the words say: { asked, kind, clear, because, limit, threeD, level, topic }. `first` is the kind they started with, if any. */
function readWords(words, first = null) {
  // Control characters would let pasted text repaint the terminal
  const asked = words.join(' ').replace(/[\p{Cc}\p{Cf}]+/gu, ' ').replace(/\s+/g, ' ').trim();
  const text = asked.toLowerCase();
  const limit = LIMIT.test(text);
  const rest = text.replace(NOT_CODE, ' ');
  const tokens = (rest.match(/[\p{L}\p{N}][\p{L}\p{N}+#.]*/gu) || []).map((t) => t.replace(/\.+$/, ''));
  const solid = tokens.filter((t) => LISTS.three_d.has(t));
  const threeD = solid.length > 0;
  if (first) return { asked, kind: first, clear: true, because: [first], limit, threeD, level: null, topic: null };

  const code = [...(rest.match(PHRASES) || []), ...tokens.filter((t) => LISTS.code.has(t))];
  if (tokens.some((t) => LISTS.build.has(t))) code.push(...tokens.filter((t) => LISTS.built.has(t)));
  if (tokens.some((t) => LISTS.parts.has(t))) code.push(...tokens.filter((t) => LISTS.tools.has(t)));
  const other = tokens.filter((t) => LISTS.other.has(t));

  if (threeD && !code.length && !other.length) return { asked, kind: '3d', clear: true, because: unique(solid), limit, threeD };
  if (code.length && !other.length) return { asked, kind: 'coding', clear: true, because: unique(code), limit, threeD };
  // Words for code too, or for 3D: it isn't clear which work this is, so nothing more is read into it
  const level = code.length || threeD ? null
    : tokens.some((t) => LISTS.demanding.has(t)) ? 'demanding' : tokens.some((t) => LISTS.everyday.has(t)) ? 'everyday' : null;
  const topic = (TOPICS.find(({ words: named }) => tokens.some((t) => named.has(t))) || { name: null }).name;
  const media = tokens.filter((t) => LISTS.media.has(t));
  if (media.length && !code.length && !threeD && tokens.some((t) => LISTS.make.has(t)) && !tokens.some((t) => LISTS.text_about.has(t))) {
    return { asked, kind: 'media', clear: true, because: unique(media), limit, threeD };
  }
  // "a 3d logo" and "a post about 3d printing" look alike here, so neither reading is called clear
  if (other.length && !code.length && !threeD) return { asked, kind: 'general', clear: true, because: unique(other), limit, threeD, level, topic };
  return { asked, kind: 'general', clear: false, because: unique([...code, ...other]), limit, threeD, level, topic };
}

/** The lines above the answer: how the words were read, which figures that means, and how to get the other answer. */
function explain(read, opts) {
  const quoted = read.because.slice(0, 3).map((w) => `"${w}"`).join(', ');
  const out = [`You asked about: ${read.asked}`];
  if (read.kind === 'media') {
    out.push(`Read as making images, video or sound, because of ${quoted}.`);
  } else if (read.kind === '3d') {
    out.push(`Read as 3D work, because of ${quoted}.`,
      'Figures used: prices only. There are no 3D test results here, so no model is picked.',
      'If you are writing code, run: npx -y llm-pricing-mcp pick coding');
  } else if (read.kind === 'coding') {
    out.push(`Read as coding work, because of ${quoted}.`,
      'Figures used: one published coding test. It did not test your own task.',
      'If this is not about writing code, run: npx -y llm-pricing-mcp pick general');
  } else {
    out.push(read.clear ? `Read as work other than coding, because of ${quoted}.`
      : 'These words could mean writing code or other work, so this is the general answer.',
    'Figures used: price and a general quality score. There are no test results here for this kind of work.',
    'If you are writing code, run: npx -y llm-pricing-mcp pick coding');
    if (read.level === 'demanding') out.push('Our rule of thumb: this is demanding work, so the answer starts with quality.');
    if (read.level === 'everyday') out.push('Our rule of thumb: this is everyday work, so the answer starts with cost.');
  }
  if (read.threeD && read.kind !== '3d') out.push('If you want a 3D model made, run: npx -y llm-pricing-mcp pick 3d');
  if (read.limit && opts.maxCost === null && opts.minScore === null) {
    out.push('A limit in plain words is not applied. Set it with --max-cost 1 or --min-score 45.');
  }
  if (opts.maxCost !== null) {
    out.push(`--max-cost ${opts.maxCost} is read as ${read.kind === 'coding' ? 'USD for one attempt' : 'the average price in USD per 1M tokens'}.`);
  }
  return out.join('\n');
}

module.exports = { readWords, explain, SMALL };
