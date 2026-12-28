'use strict';

/**
 * `llm-pricing-mcp auto-pick`: writes small setup files so that Claude Code, VS Code and Cursor choose a
 * model for each piece of work. The models come from the same figures and the same rule as `pick`.
 *
 * Claude Code and Cursor get three helpers (subagents), each tied to a model. VS Code gets a model router.
 * It compares Claude models only: all three tools offer them, and each maker's page shows how to name them.
 * It shows its plan first, only ever adds files of its own, and leaves alone any file that it didn't write or
 * that someone has edited since. No setting or existing file is changed.
 */

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const readline = require('readline');
const { address, fetchAnswer, UsageError } = require('./pick.js');

const USAGE = `Let Claude Code, VS Code (GitHub Copilot) and Cursor pick a model for each piece of work.

  npx -y llm-pricing-mcp auto-pick [claude] [vscode] [cursor] [options]

  It shows what it would write and asks first. With no tool named, it sets up the ones it finds.
  Run it again now and then: prices and scores change, and it updates only its own files.

  --show      also print what goes into each file
  --yes       write without asking
  --undo      remove the files it wrote
  --help      show this text
`;

const WORK = {
  'coding-work': {
    route: 'coding', about: 'ordinary coding',
    when: 'Ordinary coding work, such as adding a feature, fixing a bug, writing tests or changing several files.',
    does: 'Do the coding task you were given. Read the code before you change it, run the tests that cover it, and report what you changed.',
  },
  'hard-work': {
    route: 'hard', about: 'hard problems',
    when: 'Hard problems, such as a bug that resisted a first try, a design decision, a security question or a risky change.',
    does: 'Work out the hard problem you were given. Check your reasoning against the code, say what you are unsure of, and report your answer with the reasons.',
  },
  'quick-work': {
    route: 'quick', about: 'small, clear jobs',
    when: 'Small, clear jobs, such as finding a file, summarizing a log, renaming something or fixing a typo.',
    does: 'Do the small job you were given and nothing more. Reply in a few lines. If it is harder than described, stop and say so.',
  },
};

// Only the newest of each, because older ones are leaving the tools' menus.
// Fable is left out: Claude Code can stop to ask for extra usage credits before it runs
const CLAUDE = 'claude-haiku,claude-sonnet,claude-opus';
const FAMILY = /^claude-(haiku|sonnet|opus)-/;

/** Which model and effort each kind of work gets, from the server's `pick`. Null when it has no figures for them. */
async function picks(newest, endpoint, timeoutMs) {
  const ask = async (query) => (await fetchAnswer(address(endpoint, { ...query, newest }), timeoutMs)).results[0];
  try {
    // One at a time: the server builds its whole price list for each question
    const coding = await ask({ kind: 'coding' });
    const hard = await ask({ kind: 'coding', level: 'demanding' });
    const quick = await ask({ kind: 'general' });
    return { test: coding, source: quick.source, 'coding-work': coding.pick, 'hard-work': hard.pick, 'quick-work': quick.pick };
  } catch (err) {
    if (err.noFigures) return null;
    throw err;
  }
}

function usd(n) {
  return `$${n >= 0.1 || n === 0 ? n.toFixed(2) : Number(n.toPrecision(2))}`;
}

function table(rows) {
  const widths = rows[0].map((_, c) => Math.max(...rows.map((r) => r[c].length)));
  return rows.map((r) => ('  ' + r.map((cell, c) => cell.padEnd(widths[c])).join('  ')).trimEnd()).join('\n');
}

const familyOf = (name) => name.match(FAMILY)[1];

const agentFile = (name, model) => `---
name: ${name}
description: ${WORK[name].when} Use proactively for this kind of work.
${model}
---

${WORK[name].does}
`;

// quick-work names the family, which follows new versions by itself. The others name the exact version,
// because their effort level was measured on that version only
const claudeModel = (p) => (p.effort ? `model: ${p.model}\neffort: ${p.effort}` : `model: ${familyOf(p.model)}`);
const cursorModel = (p) => `model: ${p.model}${p.effort ? `[effort=${p.effort}]` : ''}`;

/** VS Code writes claude-opus-5-6 as claude-opus-5.6 */
const vscodeModel = (name) => name.replace(/-(\d+)-(\d+)$/, '-$1.$2');

function routerFile(all) {
  const route = (name) => {
    const p = all[name];
    const exact = vscodeModel(p.model);
    // coding-work has no second choice: its effort level suits that version only. VS Code skips a route whose
    // model you can't use and falls back to the first one left, so hard-work comes before quick-work. Some
    // plans have no Opus, so hard-work ends with Sonnet: otherwise only quick-work would be left
    const others = name === 'hard-work' ? [...new Set([familyOf(p.model), 'sonnet'])] : [familyOf(p.model)];
    return [`  - name: ${WORK[name].route}`,
      `    model: ${name === 'coding-work' ? exact : `[${[exact, ...others].join(', ')}]`}`,
      ...(p.effort ? [`    effort: ${p.effort}`] : []),
      `    when: ${WORK[name].when}`].join('\n');
  };
  return `version: 1
display-name: Auto-pick
description: Picks a model for the work in this chat, from published prices and test scores.
switching: auto
routes:
${Object.keys(WORK).map(route).join('\n')}
`;
}

const TOOLS = {
  claude: {
    label: 'Claude Code',
    home: (home, env) => env.CLAUDE_CONFIG_DIR || path.join(home, '.claude'),
    found: (home, env) => fs.existsSync(TOOLS.claude.home(home, env)),
    files: (home, env) => Object.keys(WORK).map((name) => ({
      file: path.join(TOOLS.claude.home(home, env), 'agents', `${name}.md`), text: (all) => agentFile(name, claudeModel(all[name])) })),
    next: 'Claude Code: nothing to turn on. Claude hands work to the helpers, and /tasks shows the model each one runs on.',
  },
  vscode: {
    label: 'VS Code',
    found: (home) => ['.vscode', '.vscode-insiders'].some((d) => fs.existsSync(path.join(home, d))),
    files: (home) => [{ file: path.join(home, '.agents', 'model-routers', 'auto-pick.model-router.yaml'), text: routerFile }],
    next: 'VS Code: turn on the setting chat.copilot.modelRouter.enabled, then choose Auto-pick under Routers in the model\n'
      + '  picker of a Copilot chat. It is a preview feature. Each answer shows the model it chose.',
  },
  cursor: {
    label: 'Cursor',
    found: (home) => fs.existsSync(path.join(home, '.cursor')),
    files: (home) => Object.keys(WORK).map((name) => ({
      file: path.join(home, '.cursor', 'agents', `${name}.md`), text: (all) => agentFile(name, cursorModel(all[name])) })),
    next: 'Cursor (now also called Grok Build): nothing to turn on. If your plan has no Claude models, it runs the helper on another one.',
  },
};

// The last line of every file says who wrote it, and its check shows whether anyone has edited the rest
const MARK = 'Written by llm-pricing-mcp auto-pick; --undo removes it. Check';
const digest = (text) => crypto.createHash('sha256').update(text).digest('hex').slice(0, 12);

function sign(file, text) {
  const line = `${MARK} ${digest(text)}`;
  return `${text}${file.endsWith('.yaml') ? `# ${line}` : `\n<!-- ${line} -->`}\n`;
}

/** 'new', 'ours', 'edited' or 'theirs', with the text that is there now. */
function inspect(file) {
  let stat;
  try {
    stat = fs.lstatSync(file);
  } catch (err) {
    if (err.code === 'ENOENT' || err.code === 'ENOTDIR') return { state: 'new' };
    throw err;
  }
  if (!stat.isFile()) return { state: 'theirs' };
  const now = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
  const at = now.lastIndexOf(MARK);
  if (at < 0) return { state: 'theirs' };
  const text = now.slice(0, now.lastIndexOf('\n', at) + 1).replace(/\n\n$/, '\n');
  return { state: sign(file, text) === now ? 'ours' : 'edited', now };
}

const LEFT = {
  theirs: 'left alone: you already have a file with this name',
  edited: 'left alone: it was edited after auto-pick wrote it',
};

function plan(file, text) {
  const { state, now } = inspect(file);
  if (LEFT[state]) return LEFT[state];
  return state === 'new' ? 'new' : now === text ? 'up to date' : 'update';
}

function write(file, text) {
  const doing = plan(file, text); // looked at again, because time passed while the person was deciding
  if (doing !== 'new' && doing !== 'update') return doing;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text, { flag: doing === 'new' ? 'wx' : 'w' });
  return 'written';
}

function remove(file) {
  const { state } = inspect(file);
  if (state !== 'ours') return LEFT[state];
  fs.unlinkSync(file);
  return 'removed';
}

function parseArgs(argv) {
  const opts = { tools: [], show: false, yes: false, undo: false, help: false };
  for (const arg of argv) {
    const word = arg.toLowerCase();
    if (word === '-h') opts.help = true;
    else if (['--show', '--yes', '--undo', '--help'].includes(word)) opts[word.slice(2)] = true;
    else if (Object.hasOwn(TOOLS, word)) opts.tools.push(word);
    else throw new UsageError(`${arg.startsWith('-') ? 'Unknown option' : 'Unknown tool'}: ${arg}`);
  }
  return opts;
}

/** The plan in words. `rivals` are the same picks from every maker's models. */
function describe(all, rivals) {
  const rows = Object.keys(WORK).map((name) => {
    const p = all[name];
    return [name, WORK[name].about, p.model, p.effort || 'default',
      p.effort ? `${usd(p.cost)} an attempt, score ${p.score.toFixed(1)}` : `${usd(p.input)} in, ${usd(p.output)} out, quality ${p.score.toFixed(1)}`];
  });
  // The same model on another maker's servers has the same figures, so it is no better pick
  const better = Object.keys(WORK).filter((name) => rivals && (rivals[name].cost !== all[name].cost || rivals[name].score !== all[name].score));
  return [table([['', 'FOR', 'MODEL', 'EFFORT', 'FIGURES'], ...rows]), '',
    'Only Claude models are compared, because all three tools offer them.',
    ...better.map((name) => `Among all makers, ${rivals[name].model} from ${rivals[name].provider} would be the pick for ${name}.`),
    `Attempts and scores: ${all.test.test}. ${all.test.credit}, ${all.test.published_on}. ${all.test.url}`,
    ...(all.source ? [`Quality: ${all.source.name}, ${all.source.url}, read ${all.source.as_of}. Prices are per 1M tokens in USD.`] : [])].join('\n');
}

function confirm(question, stdin, stdout) {
  return new Promise((resolve) => {
    const rl = readline.createInterface({ input: stdin, output: stdout });
    rl.on('close', () => resolve(false));
    rl.question(question, (reply) => {
      resolve(/^y(es)?$/i.test(reply.trim()));
      rl.close();
    });
  });
}

/** Runs the command and returns the exit code: 0 done or nothing to do, 1 something failed, 2 wrong usage. */
async function run(argv, { endpoint, timeoutMs, stdin, stdout, stderr, env = process.env, home = os.homedir() }) {
  try {
    const opts = parseArgs(argv);
    if (opts.help) {
      stdout.write(USAGE);
      return 0;
    }
    const say = (text) => stdout.write(`${text}\n`);
    const short = (file) => (file.startsWith(home + path.sep) ? `~${file.slice(home.length)}` : file);
    const list = (rows) => say(table(rows.map(([doing, file]) => [short(file), doing])));

    if (opts.undo) {
      const ids = opts.tools.length ? opts.tools : Object.keys(TOOLS);
      const rows = ids.flatMap((id) => TOOLS[id].files(home, env)).map(({ file }) => [remove(file), file]).filter(([doing]) => doing);
      if (rows.length) list(rows);
      else say('Nothing to remove.');
      return 0;
    }

    const ids = opts.tools.length ? opts.tools : Object.keys(TOOLS).filter((id) => TOOLS[id].found(home, env));
    if (!ids.length) throw new UsageError('No Claude Code, VS Code or Cursor found here. Name the one you use, for example: auto-pick claude');
    const all = await picks(CLAUDE, endpoint, timeoutMs);
    if (!all) throw new Error('The server has no prices and test costs for Claude models right now. Nothing was written.');
    const rivals = await picks(null, endpoint, timeoutMs);

    const files = ids.flatMap((id) => TOOLS[id].files(home, env)).map(({ file, text }) => ({ file, text: sign(file, text(all)) }));
    const planned = files.map((f) => [plan(f.file, f.text), f.file]);
    say(`A model for each kind of work, for ${ids.map((id) => TOOLS[id].label).join(', ')}\n`);
    say(`${describe(all, rivals)}\n`);
    list(planned);
    if (opts.show) for (const f of files) say(`\n----- ${short(f.file)}\n${f.text.trimEnd()}`);
    const todo = planned.filter(([doing]) => doing === 'new' || doing === 'update').length;
    say(`\nNo other file or setting is changed. To take it back: npx -y llm-pricing-mcp auto-pick --undo`);
    if (!todo) {
      say('Nothing to write.');
      return 0;
    }
    if (!opts.yes) {
      if (!stdin.isTTY) {
        say('Nothing was written. Add --yes to write these files.');
        return 0;
      }
      if (!await confirm(`\nWrite ${todo === 1 ? 'this file' : `these ${todo} files`}? (y/N) `, stdin, stdout)) {
        say('Nothing was written.');
        return 0;
      }
    }
    say('');
    list(files.map((f) => [write(f.file, f.text), f.file]));
    say(`\n${ids.map((id) => TOOLS[id].next).join('\n')}`);
    if (ids.some((id) => id !== 'claude')) say('The VS Code and Cursor files follow the makers\' guides. We have not tried them in those apps yet.');
    if (ids.some((id) => id !== 'vscode')) say('In Claude Code and Cursor your main chat keeps its own model. Only the helpers use these.');
    return 0;
  } catch (err) {
    stderr.write(`llm-pricing-mcp: ${err.message}\n${err instanceof UsageError ? `\n${USAGE}` : ''}`);
    return err instanceof UsageError ? 2 : 1;
  }
}

module.exports = { run, USAGE };
