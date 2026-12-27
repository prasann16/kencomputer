// The sidebar can be hidden on a wide screen and brought back: a button in its head, the same button in the chat's top
// bar while it is hidden (so it is never lost), a shortcut, and the choice kept across restarts.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const read = (name) => readFileSync(join(__dirname, '..', 'web', name), 'utf8');
const app = read('app.js'), css = read('style.css'), desktop = read('desktop.css');
// The body of every `@media (<query>) { … }` block in a stylesheet, joined.
const inside = (sheet, query) => sheet.split(`@media (${query}) {`).slice(1).map((rest) => {
  let depth = 1, i = 0;
  for (; i < rest.length && depth; i++) depth += rest[i] === '{' ? 1 : rest[i] === '}' ? -1 : 0;
  return rest.slice(0, i);
}).join('\n');

test('hidden, the sidebar is gone and the button that brings it back shows, on wide screens only', () => {
  const wide = inside(css, 'min-width: 761px');
  assert.match(wide, /\.shell\.side-hidden \.chat-list \{ display: none; \}/);
  assert.match(wide, /\.shell\.side-hidden \.chat-top > \.side-toggle \{ display: grid; \}/);
  assert.match(css, /^\.chat-top > \.side-toggle \{ display: none;/m, 'no second button while the sidebar is showing');
  // A phone shows the list or the chat, never both: nothing to hide there.
  assert.match(inside(css, 'max-width: 760px'), /\.chat-list-head \.side-toggle \{ display: none; \}/);
  assert.doesNotMatch(inside(css, 'max-width: 760px'), /side-hidden/);
});

test('the button is in the sidebar and in the chat bar, and the page takes the choice from one place', () => {
  assert.match(app, /onHide && html`<\$\{SideToggle\} onToggle=\$\{onHide\}\/>`/);
  assert.match(app, /onShowSide && html`<\$\{SideToggle\} hidden onToggle=\$\{onShowSide\}\/>`/);
  assert.match(app, /sideHidden && !route\.library \? ' side-hidden' : ''/, 'the Library keeps its sidebar: it is how you move around there');
  assert.match(app, /onShowSide=\$\{sideHidden \? toggleSide : null\}/);
  assert.match(app, /aria-label=\$\{label\}/);
});

test('the choice is remembered, and ⌘B / Ctrl+B flips it', () => {
  assert.match(app, /localStorage\.getItem\('ken-side-hidden'\) === '1'/);
  assert.match(app, /localStorage\.setItem\('ken-side-hidden', h \? '0' : '1'\)/);
  assert.match(app, /toLowerCase\(\) !== 'b'/);
  assert.match(app, /e\.metaKey && !e\.ctrlKey : e\.ctrlKey && !e\.metaKey/);
});

test('in the Mac app the chat bar leaves room for the window buttons when the sidebar is hidden', () => {
  assert.match(inside(desktop, 'min-width: 761px'), /html\[data-desktop='darwin'\] \.shell\.side-hidden \.chat-top \{ padding-left: 92px; \}/);
});
