// The Ken stick is set up from Settings → Tools and nowhere else: no bar in the main window offers it when one is
// plugged in, and its row in Settings is there before a stick is set up, with the button that opens the window.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const page = readFileSync(join(__dirname, '..', 'web', 'app.js'), 'utf8');
const css = readFileSync(join(__dirname, '..', 'web', 'style.css'), 'utf8');
const between = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));

test('nothing in the main window offers stick set-up by itself', () => {
  assert.ok(!page.includes('stick-found') && !css.includes('stick-found'), 'the bar is gone');
  assert.ok(!page.includes('A Ken stick is plugged in'), 'and so are its words');
  assert.ok(!/stick\.new\b/.test(page), 'a newly plugged-in stick changes nothing on screen');
});

test('the Settings row is there before a stick is set up and opens the set-up window', () => {
  const row = between('function StickRow(', '\nfunction App()');
  assert.ok(row.includes("if (!stick) return '';"), 'hidden only where there is no stick view (not a Mac app)');
  assert.ok(!/if \(!stick\??\.paired\) return/.test(row), 'not hidden until a stick is paired');
  for (const label of ['>Set up<', '>Show<', '>Remove<']) assert.ok(row.includes(label), label);
  assert.ok(/<\$\{Settings\}[^\n]*onStickSetup=\$\{\(\) => setStickOpen\(true\)\}/.test(page), 'the row opens the window');
});

test('the window says to plug the stick in, and starts by itself when one is there', () => {
  const win = between('function StickSetup(', '\n// In Settings');
  assert.ok(win.includes('Plug your stick into this computer with its USB cable.'));
  assert.ok(/stick\.usb && \['idle', 'failed'\]\.includes\(step\)\) act\(\{ do: 'setup' \}\)/.test(win));
});
