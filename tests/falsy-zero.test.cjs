// In the page's templates `${n && html`…`}` draws a "0" when n is the number 0: an empty chat that was never cleared
// (cleared_at is 0) showed a stray 0 at the top. A number that guards a piece of the page is compared, never bare.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');

const web = join(__dirname, '..', 'web');
const files = [...readdirSync(web).filter((f) => f.endsWith('.js')).map((f) => join(web, f)),
  ...readdirSync(join(web, 'cards')).filter((f) => f.endsWith('.js')).map((f) => join(web, 'cards', f))];
// Fields the engine sends as numbers that can be 0.
const NUMBERS = 'cleared_at|duration|length|count|size|seconds|total|ts';
// Bare means not negated (`!list.length &&`) and not the right side of a comparison (`a.length > b.length &&`).
const bare = new RegExp(`(?<![!\\w.?\\]]|[<>=]\\s*)[\\w.?\\]]*\\b(?:${NUMBERS})\\s*&&\\s*html\``, 'g');

test('a number that can be 0 never guards a piece of the page on its own', () => {
  for (const file of files) {
    const found = readFileSync(file, 'utf8').match(bare) || [];
    assert.deepEqual(found, [], `${file}: compare it (> 0) so a 0 isn't drawn`);
  }
});

test('the empty chat only invites after a Clear, and draws nothing before one', () => {
  const app = readFileSync(join(web, 'app.js'), 'utf8');
  assert.match(app, /chat\.cleared_at > 0 && html`<div class="chat-empty">/);
});
