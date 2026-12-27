// The sidebar can be hidden on a wide screen and brought back: one button at the left of the chat's top bar (there
// whether the sidebar shows or not, so it is never lost), a shortcut, and the choice kept across restarts.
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

test('hidden, the sidebar is gone, on wide screens only', () => {
  assert.match(inside(css, 'min-width: 761px'), /\.shell\.side-hidden \.chat-list \{ display: none; \}/);
  // A phone shows the list or the chat, never both: nothing to hide there, so no button either.
  assert.match(inside(css, 'max-width: 760px'), /\.chat-top > \.side-toggle \{ display: none; \}/);
  assert.doesNotMatch(inside(css, 'max-width: 760px'), /side-hidden/);
});

test('the button is in the chat bar, outside the sidebar, so a hidden sidebar can always be brought back', () => {
  const header = app.slice(app.indexOf('function ChatHeader('), app.indexOf('function Connect('));
  assert.match(header, /onSide && html`<\$\{SideToggle\} hidden=\$\{sideHidden\} onToggle=\$\{onSide\}\/>`/);
  const list = app.slice(app.indexOf('function ChatList('), app.indexOf('const gbLabel'));
  assert.doesNotMatch(list, /SideToggle/);
  assert.match(app, /<\$\{ChatHeader\} sideHidden=\$\{sideHidden\} onSide=\$\{toggleSide\}/);
  assert.match(app, /sideHidden && !route\.library \? ' side-hidden' : ''/, 'the Library keeps its sidebar: it is how you move around there');
  assert.match(app, /const label = hidden \? 'Show sidebar' : 'Hide sidebar'/);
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
