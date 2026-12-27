'use strict';

/**
 * `llm-pricing-mcp ask`: sends a question to the server's pricing chat and prints the answer.
 *
 * Unlike `pick`, which reads the words on this computer, this sends them to POST /agent/chat, where an
 * AI model answers. It says so before it sends. The service key is never sent: the chat needs none, and
 * with it the question would be stored under that account.
 */

const USAGE = `Ask the pricing chat a question. No sign-up, no key.

  npx -y llm-pricing-mcp ask "your question"

  Such as: ask "which model should I use for deep research, and why?"
  Your question is sent to the server and an AI model answers it, so check what matters.
  Questions and answers are stored for up to 90 days. Leave out private details.
  There is a daily limit. To keep your words on your computer, use pick instead.
`;

const MAX_CHARS = 10000;

class UsageError extends Error {}

function readQuestion(argv) {
  if (argv.length && /^[-\u2010-\u2015\u2212]/.test(argv[0])) throw new UsageError(`Unknown option: ${argv[0]}`);
  const question = argv.join(' ').trim();
  if (!question) throw new UsageError('Please type a question.');
  if (question.length > MAX_CHARS) throw new UsageError(`A question can have up to ${MAX_CHARS} characters. This one has ${question.length}.`);
  return question;
}

/** Text from the server without the characters that could repaint or reorder the terminal. */
const printable = (text) => text.replace(/\r\n/g, '\n').replace(/[^\P{Cc}\n\t]|[\u200e\u200f\u202a-\u202e\u2066-\u2069]/gu, '');

async function send(question, url, timeoutMs) {
  let res;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ message: question }),
      signal: AbortSignal.timeout(timeoutMs),
    });
    const body = await res.json().catch((err) => {
      if (err.name === 'TimeoutError') throw err;
      return null;
    });
    if (res.ok && body && typeof body.reply === 'string' && body.reply.trim()) return printable(body.reply).trim();
    if (res.status === 429) {
      const why = body && typeof body.detail === 'string' ? printable(body.detail) : 'The chat has had too many questions. Please try again later.';
      throw new Error(`${why}\nThis still works: npx -y llm-pricing-mcp pick`);
    }
  } catch (err) {
    if (err.name === 'TimeoutError') throw new Error('No answer in time. Please try a shorter question.');
    if (res) throw err;
    throw new Error(`Could not reach ${url}: ${err.message}`);
  }
  if (res.status === 503) throw new Error('The chat is not available on this server right now.');
  if (res.status === 504) throw new Error('The chat took too long. Please try a shorter question.');
  throw new Error(res.ok ? 'The chat sent no answer. Please try again.' : `The chat answered HTTP ${res.status}. Please try again later.`);
}

/** Runs the command and returns the exit code: 0 answered, 1 no answer, 2 wrong usage. Only the answer goes to stdout. */
async function run(argv, { endpoint, timeoutMs, stdout, stderr }) {
  try {
    if (['--help', '-h'].includes(argv[0])) {
      stdout.write(USAGE);
      return 0;
    }
    const question = readQuestion(argv);
    const url = new URL('agent/chat', endpoint);
    stderr.write(`Sending your question to ${url.host}. An AI model answers it, and it is stored for up to 90 days.\n\n`);
    stdout.write(`${await send(question, url.href, timeoutMs)}\n`);
    stderr.write('\nAn AI model wrote this and it can be wrong. Prices without AI: npx -y llm-pricing-mcp pick\n');
    return 0;
  } catch (err) {
    stderr.write(`llm-pricing-mcp: ${err.message}\n${err instanceof UsageError ? `\n${USAGE}` : ''}`);
    return err instanceof UsageError ? 2 : 1;
  }
}

module.exports = { run, USAGE, printable };
