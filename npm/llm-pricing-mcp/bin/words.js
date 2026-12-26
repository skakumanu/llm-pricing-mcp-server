'use strict';

/**
 * Reads the plain words someone types after `pick`, such as "for 3d" or "fix a python bug".
 *
 * The published costs by effort level come from a coding test, so the words count as coding only
 * when they clearly name code. Words that name 3D work get the 3D answer, which has no figures of its
 * own. Words that name other work, several kinds or none get the general figures. Everything is
 * matched here, on the user's computer; the words are never sent anywhere.
 */

const set = (words) => new Set(words.split(/\s+/));

// Words that hardly mean anything but code
const CODE = set(`
  code coding codebase programming programmer refactor refactoring debug debugging debugger bugfix
  python javascript typescript kotlin golang php haskell c++ c# sql mysql postgres postgresql sqlite html css
  django fastapi laravel node.js nodejs next.js three.js webgl opengl shader shaders powershell terraform kubernetes
  dockerfile regex backend frontend api apis sdk repo repos repository compiler unittest unittests github gitlab
`.trim());

// Names of languages and tools that are also everyday words. They need a word from PARTS beside them
const TOOLS = set('rust react java swift ruby perl scala angular vue svelte flask rails bash apex docker unity unreal');
const PARTS = set(`
  app apps script scripts function functions program programs component components module class server servers
  database endpoint endpoints library package game games bug bugs error errors test tests query service
`.trim());

// Things that are code when someone builds them, and something else when someone writes about them
const BUILT = set('app apps website websites webpage webapp software plugin plugins chatbot');
const BUILD = set('build develop developing make making create creating write writing fix fixing implement implementing deploy');

// Words that name other work
const OTHER = set(`
  about email emails mail letter letters essay essays blog blogs article articles post posts newsletter story stories
  poem poems novel book books speech presentation slides report reports summary summaries summarize summarise
  summarizing translate translating translation copy copywriting text description descriptions documentation docs
  proofread proofreading edit editing rewrite rewriting marketing sales advert ads campaign slogan seo resume cv
  interview interviews contract contracts legal law policy policies research analysis analyze analyse plan planning
  strategy brainstorm brainstorming ideas advice chat conversation support customer explain explaining teach teaching
  learn learning lesson lessons course tutorial homework quiz questions math maths medical health finance accounting
  tax taxes budget invoice invoices recipe recipes travel trip meeting meetings notes minutes classify classification
  extract extraction spreadsheet image images picture pictures photo photos logo video videos audio music voice
  transcribe transcription
`.trim());

// Work where a wrong answer is costly, so the answer starts with quality. A rule of thumb, not a test
const DEMANDING = set(`
  research analysis analyze analyse strategy legal law contract contracts policy policies medical health finance accounting
  tax taxes math maths
`.trim());

// Short, routine work that a low-cost model is usually tried on first
const EVERYDAY = set(`
  email emails mail newsletter post posts summary summaries summarize summarise summarizing translate translating translation
  proofread proofreading rewrite rewriting description descriptions notes minutes classify classification extract extraction
  support customer chat conversation recipe recipes
`.trim());

// Making these takes another kind of model. Reading or writing about them does not
const MEDIA = set('image images picture pictures photo photos logo video videos audio music voice song songs');
const MAKE = set('make making create creating generate generating generation generator draw drawing design designing edit editing produce compose');
const ABOUT = set(`about describe description descriptions explain read caption captions analyze analyse analysis extract script lyrics title titles text copy
  summarize summarise summarizing summary summaries transcribe transcription email emails post posts blog blogs article articles
  speech lesson quiz questions ideas plan`);

// Where people can see results for this kind of work. Nothing is copied from these pages
const BOARDS = [
  { words: set('research'), name: 'Arena, search', how: 'people vote between two answers that used web search',
    url: 'https://arena.ai/leaderboard/chat/search' },
  { words: set('story stories poem poems novel book books essay essays blog blogs article articles speech copywriting'),
    name: 'Arena, creative writing', how: 'people vote between two texts', url: 'https://arena.ai/leaderboard/text/creative-writing' },
  { words: set('contract contracts report reports docs documentation'), name: 'Arena, documents',
    how: 'people vote between two answers about a document', url: 'https://arena.ai/leaderboard/document' },
];

// Words that name 3D models. Beside words for code or other work they only add a pointer to the 3D answer
const THREE_D = set('3d blender cad freecad openscad cadquery solidworks onshape autocad');

// "Code" in these phrases has nothing to do with programs
const NOT_CODE = new RegExp('\\b(?:dress|zip|post|postal|area|country|promo|discount|coupon|voucher|gift|access|door|building|secret|cheat|dial|team'
  + '|tax|penal|legal|civil|morse|qr|bar|medical|billing|diagnosis) cod(?:e|es|ing)\\b|\\bcodes? of (?:conduct|ethics|honou?r)\\b', 'g');

const PHRASES = /\b(?:unit tests?|pull requests?|merge conflicts?|stack traces?|computer programs?|visual basic|fix(?:ing)? (?:\S+ ){0,2}bugs?)\b/g;

// A limit in plain words is easy to miss, so it gets its own notice. PowerShell turns "$1" into nothing.
const LIMIT = /\$\s*\d|\b\d+(?:\.\d+)?\s*(?:dollars?|usd|cents?)\b|\b(?:max|min)(?:imum)?[- ]?(?:cost|price|score)\b|\b(?:under|below|less than|at most|up to|no more than)\s*(?:$|\$|\d)/;

const unique = (list) => [...new Set(list)];

/** What the words say: { asked, kind, clear, because, limit, threeD, level, board }. `first` is the kind they started with, if any. */
function readWords(words, first = null) {
  // Control characters would let pasted text repaint the terminal
  const asked = words.join(' ').replace(/[\p{Cc}\p{Cf}]+/gu, ' ').replace(/\s+/g, ' ').trim();
  const text = asked.toLowerCase();
  const limit = LIMIT.test(text);
  const rest = text.replace(NOT_CODE, ' ');
  const tokens = (rest.match(/[\p{L}\p{N}][\p{L}\p{N}+#.]*/gu) || []).map((t) => t.replace(/\.+$/, ''));
  const solid = tokens.filter((t) => THREE_D.has(t));
  const threeD = solid.length > 0;
  if (first) return { asked, kind: first, clear: true, because: [first], limit, threeD, level: null, board: null };

  const code = [...(rest.match(PHRASES) || []), ...tokens.filter((t) => CODE.has(t))];
  if (tokens.some((t) => BUILD.has(t))) code.push(...tokens.filter((t) => BUILT.has(t)));
  if (tokens.some((t) => PARTS.has(t))) code.push(...tokens.filter((t) => TOOLS.has(t)));
  const other = tokens.filter((t) => OTHER.has(t));

  if (threeD && !code.length && !other.length) return { asked, kind: '3d', clear: true, because: unique(solid), limit, threeD };
  if (code.length && !other.length) return { asked, kind: 'coding', clear: true, because: unique(code), limit, threeD };
  // Words for code too, or for 3D: it isn't clear which work this is, so nothing more is read into it
  const level = code.length || threeD ? null
    : tokens.some((t) => DEMANDING.has(t)) ? 'demanding' : tokens.some((t) => EVERYDAY.has(t)) ? 'everyday' : null;
  const board = BOARDS.find((b) => tokens.some((t) => b.words.has(t))) || null;
  const media = tokens.filter((t) => MEDIA.has(t));
  if (media.length && !code.length && !threeD && tokens.some((t) => MAKE.has(t)) && !tokens.some((t) => ABOUT.has(t))) {
    return { asked, kind: 'media', clear: true, because: unique(media), limit, threeD };
  }
  // "a 3d logo" and "a post about 3d printing" look alike here, so neither reading is called clear
  if (other.length && !code.length && !threeD) return { asked, kind: 'general', clear: true, because: unique(other), limit, threeD, level, board };
  return { asked, kind: 'general', clear: false, because: unique([...code, ...other]), limit, threeD, level, board };
}

/** The lines above the answer: how the words were read, which figures that means, and how to get the other answer. */
function explain(read, opts) {
  const quoted = read.because.slice(0, 3).map((w) => `"${w}"`).join(', ');
  const out = [`You asked about: ${read.asked}`];
  if (read.kind === '3d') {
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

module.exports = { readWords, explain };
