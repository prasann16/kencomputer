// Standalone UI checks with the real ChatPage and an in-memory conversation.
// From tools/cards: CHROMIUM=/path/to/chrome node browser.mjs
import { chromium } from 'playwright-core';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';

const web = resolve('../../web');
const catalog = JSON.parse(readFileSync(web + '/cards/catalog.json'));
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
const page = await browser.newPage({ viewport: { width: 900, height: 900 } });
page.setDefaultTimeout(3500);
const logs = [], requests = [];
page.on('pageerror', e => logs.push(e.message));
page.on('console', e => { if (e.type() === 'error') logs.push(e.text()); });
const demo = {
  WorldClock: [['Lisbon','Europe/Lisbon'],['London','Europe/London']], Timer: [['Stretch', '1']],
  Agenda: [['09:00', 'Team standup', 'Studio'], ['11:30', 'Product review', 'Room 2']],
  Metrics: [['Meetings', '3'], ['Focus time', '2h 30m'], ['Due today', '2']],
  Choices: [['Move lunch'], ['Keep both']],
  Checklist: [['Review contracts'], ['Send meeting notes']],
  Compare: [['Flight', 'Fare', 'Duration'], ['TP', '€1,250', '4 h'], ['AZ','—','50 min'], ['BA', '€89', '1 h'], ['AC', '€900', '3 h']],
  Trend: [['Mon', '40'], ['Tue', '20'], ['Wed', '60'], ['Thu', '37'], ['Fri', '70']],
  Weather: [['Fri', 'Rain', '19°C', '65%'], ['Sat', 'Cloudy', '21°C'], ['Sun', 'Sunny', '24°C']],
  Flights: [['Lisbon to London', '08:15', '11:00', 'TAP', '€124']],
  Budget: [['Groceries', '72', '120', 'EUR'], ['Travel', '320', '400', 'EUR']],
  Split: [['75', '3', 'EUR']], Form: [['Meeting date','date']], Sources: [['Site','https://example.org/']],
  Calendar: [['2026-12-24', 'Dinner']], Table: [['A', 'B'], ['1', '2']], Range: [['Guests','1','10']],
};
function program(names) {
  const keys = names.map((_, i) => 's' + i);
  return ['root = Card("Thursday", [' + keys.join(',') + '])', ...names.map((name, i) => {
    const cells = demo[name] || [catalog[name].split(',').map((_, j) => String(j + 1))];
    return keys[i] + ' = ' + name + '(' + JSON.stringify(cells) + ')';
  })].join('\n');
}
let id = 0;
async function show(names, source = program(names)) {
  const [text, extra] = JSON.parse(execFileSync('python3', ['-c',
    'import sys,json,cards; print(json.dumps(cards.extract(sys.stdin.read(),str)))'],
    { cwd: '../..', input: 'Your afternoon is free.\n\n```ken-ui\n' + source + '\n```' }));
  assert(extra.ui, source);
  await page.evaluate(m => window.show(m), { id: ++id, ts: id, role: 'ken', text, ...extra });
  await page.locator('.kc').waitFor();
  assert.equal(await page.locator('.kc section').count(), names.length);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Page overflow');
}
try {
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    requests.push(path);
    if (url.origin !== 'https://ken.test') return route.abort();
    if (path === '/app.js') {
      const code = readFileSync(web + path, 'utf8').split('render(html`<${App}/>')[0];
      return route.fulfill({ contentType:'text/javascript', body: code + `
        window.show = m => render(html\`<\${ChatPage} pid="home" chat=\${{messages:[m]}}
          files=\${[]} projects=\${[]} />\`, document.getElementById('app'));
        window.show({role:'ken', id:0, ts:0, text:'Plain text'});` });
    }
    const asset = resolve(web, '.' + (path === '/' ? '/index.html' : path));
    assert(asset.startsWith(web + '/'));
    return route.fulfill({ path: asset });
  });
  await page.goto('https://ken.test/');
  await page.getByText('Plain text').waitFor();
  assert(!requests.some(p => /cards|openui/.test(p)));
  await show(['Metrics','Agenda','Checklist','Choices']);
  const draft = page.locator('textarea');
  await draft.fill('Existing draft');
  await page.getByText('Move lunch').click();
  await page.getByText('Add to reply').click();
  await page.waitForFunction(() => document.querySelector('textarea').value.endsWith('Move lunch'));
  assert.equal(await draft.inputValue(), 'Existing draft\nThursday — Move lunch');
  await page.getByText('Review contracts').click();
  await page.getByText('1 of 2 checked here').waitFor();
  if (process.env.SHOTS) await page.screenshot({animations:'disabled',path: process.env.SHOTS + '/cards.png'});
  await show(['Compare','Split']);
  await page.getByText('Fare').click();
  assert.equal(await page.locator('tbody tr:first-child th').innerText(),'BA');
  assert.equal(await page.locator('tbody tr:last-child th').innerText(),'AZ');
  assert.equal(await page.getByRole('button',{name:'Duration'}).count(),0);
  await page.getByText('Fare').click();
  assert.equal(await page.locator('tbody tr:first-child th').innerText(),'TP');
  assert.equal(await page.locator('tbody tr:last-child th').innerText(),'AZ');
  await page.getByText('+',{exact:true}).click();
  await page.getByText('18.75 EUR each').waitFor();
  await show(['Budget','Progress','Habits'], 'root = Card("Goals", [a,b,c])\na = Budget([["Travel",120,100,"EUR"]])\nb = Progress([["Walk",12000,10000]])\nc = Habits([["Read",12,10]])');
  assert.equal(await page.locator('.kc-meter .over').count(), 1);
  assert.equal(await page.locator('section[aria-label="Budget"] .over').count(), 1);
  await show(['Timer','WorldClock']);
  await page.getByText('Start',{exact:true}).click();
  await page.getByText('Done',{exact:true}).waitFor();
  await page.setViewportSize({width: 360, height: 900});
  await page.evaluate(() => document.documentElement.dataset.theme = 'dark');
  await show(['Weather','Flights','Budget','Trend']);
  if (process.env.SHOTS) await page.screenshot({animations:'disabled',path: process.env.SHOTS + '/phone.png'});
  for (const name of Object.keys(catalog)) {
    await show([name]);
    assert(await page.locator('.kc section').innerText(), name);
  }
  await page.evaluate(() => window.show({id:900,ts:900,role:'ken',text:'Hi\n\nFallback',ui:{v:1,lines:1,source:'root = Card("Oops", [missing])'}}));
  await page.getByText('Fallback').waitFor();
  assert.equal(requests.filter(p => p === '/vendor/openui.js').length,1);
  assert.equal(requests.filter(p => p.startsWith('/api/')).length,0);
  assert.deepEqual(logs,[]);
  console.log('Passed',Object.keys(catalog).length,'components, lazy loading, drafts, sorting, local state and fallback.');
} finally {
  if (logs.length) console.log(logs);
  await browser.close();
}
