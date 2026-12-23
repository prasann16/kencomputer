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
const page = await browser.newPage({ viewport: { width: 900, height: 900 }, hasTouch: true });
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
  Flights: [['Lisbon to Paris', '08:20', '11:50', 'TP 440', '€124']],
  Facts: [['Language', 'French'], ['Currency', 'Euro'], ['Time zone', 'Central European']],
  Bills: [['Internet', 'Due Jun 15', '€35'], ['Phone', 'Due Jun 20', '€18'], ['Gym', 'Due Jun 25', '€30']],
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
  const add = page.getByRole('button', { name: 'Add to reply' });
  assert(await add.isDisabled());
  await page.getByText('Move lunch').click();
  await page.getByText('1 selected').waitFor();
  await add.click();
  await page.waitForFunction(() => document.querySelector('textarea').value.endsWith('Move lunch'));
  assert.equal(await draft.inputValue(), 'Existing draft\nThursday — Move lunch');
  const firstItem = page.getByText('Review contracts');
  const top = (await firstItem.boundingBox()).y;
  await firstItem.click();
  await page.getByText('1 of 2 checked here').waitFor();
  assert.equal((await firstItem.boundingBox()).y, top);
  assert.equal(await page.locator('.kc-meter i').evaluate(el => el.style.width), '50%');
  if (process.env.SHOTS) await page.screenshot({animations:'disabled',path: process.env.SHOTS + '/cards.png'});
  await page.getByText('Reset').click();
  await page.getByText('0 of 2 checked here').waitFor();
  assert.equal(await page.locator('.kc-check input:checked').count(), 0);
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
  assert(!requests.includes('/cards/icons.svg'));
  await show(['Budget','Progress','Habits'], 'root = Card("Goals", [a,b,c])\na = Budget([["Travel",120,100,"EUR"]])\nb = Progress([["Walk",12000,10000]])\nc = Habits([["Read",12,10]])');
  assert.equal(await page.locator('.kc-meter .over').count(), 1);
  assert.equal(await page.locator('section[aria-label="Budget"] .over').count(), 1);
  await page.getByText('20 EUR over budget').waitFor();
  await show(['Budget'], 'root = Card("Costs", [a])\na = Budget([["Travel",9.99,10,"EUR"],["Food",10.01,10,"EUR"],["Books",10,10,"EUR"]])');
  for (const amount of ['0.01 EUR left', '0.01 EUR over budget', 'At limit']) {
    await page.getByText(amount, { exact: true }).waitFor();
  }
  await show(['Timer','WorldClock']);
  await page.getByText('Start',{exact:true}).click();
  await page.getByText('Done',{exact:true}).waitFor();
  await page.setViewportSize({width: 360, height: 900});
  await page.evaluate(() => document.documentElement.dataset.theme = 'dark');
  await show(['Bills', 'Facts', 'Budget']);
  const labelIcons = () => page.locator('.kc-label use').evaluateAll(nodes => nodes.map(n => n.href.baseVal.split('#')[1]));
  assert.deepEqual(await labelIcons(), ['wifi','phone','gym','language','currency','clock','basket','travel']);
  await page.waitForFunction(() => [...document.querySelectorAll('.kc-label use')].every(n => n.getBBox().width > 0));
  await show(['Bills','Facts','Budget'], 'root = Card("Summary", [a,b,c])\n' +
    'a = Bills([["Internet bill","June","€35"],["Insurance quote","July","€20"]])\n' +
    'b = Facts([["Wi-Fi","Available"],["TIME ZONE:","UTC"],["constructor","Unknown"]])\n' +
    'c = Budget([["Dining",84,120,"EUR"],["Transport",42,100,"EUR"]])');
  assert.deepEqual(await labelIcons(), ['wifi','wifi','clock','dining','transport']);
  await page.getByText('Insurance quote').waitFor();
  await show(['Weather','Flights','Budget','Trend']);
  await page.getByText('TAP Air Portugal · TP 440').waitFor();
  const marks = () => page.locator('.kc-route use').evaluateAll(nodes => nodes.map(n => n.href.baseVal));
  assert.deepEqual(await marks(), ['/cards/icons.svg#tap']);
  await page.waitForFunction(() => document.querySelector('.kc-logo use')?.getBBox().width > 0);
  assert.equal(await page.locator('.kc-weather use').count(), 3);
  await page.getByText('48 EUR left').waitFor();
  if (process.env.SHOTS) await page.screenshot({animations:'disabled',path: process.env.SHOTS + '/phone.png'});
  const plot = page.getByRole('slider', { name: 'Explore trend' });
  assert.equal(await plot.getAttribute('aria-valuetext'), 'Fri, 70');
  await plot.tap();
  await page.locator('.kc-trend b', { hasText: '60' }).waitFor();
  assert.equal(await plot.getAttribute('aria-valuetext'), 'Wed, 60');
  await plot.press('ArrowLeft');
  assert.equal(await plot.getAttribute('aria-valuetext'), 'Tue, 20');
  await plot.press('Home');
  assert.equal(await plot.getAttribute('aria-valuetext'), 'Mon, 40');
  await page.getByText('All values').click();
  assert.equal(await page.locator('.kc-trend details[open] .kc-row').count(), 5);
  const operators = ['TAP', 'TP440', 'Air France', 'AF 1625', 'Other 12', 'TPX 440'];
  const flights = operators.map(op => ['Lisbon to Paris', '10:00', '13:30', op]);
  await show(['Flights'], 'root = Card("Paris", [a])\na = Flights(' + JSON.stringify(flights) + ')');
  assert.deepEqual(await marks(), ['tap','tap','air-france','air-france','plane','plane'].map(id => '/cards/icons.svg#' + id));
  assert.equal(await page.locator('.kc-route').count(), operators.length);
  await show(['MultiSelect'], 'root = Card("Plan", [a])\na = MultiSelect([["Design"],["Writing"],["Research"]])');
  await page.getByText('Design').click();
  await page.getByText('Research').click();
  await page.getByText('2 selected').waitFor();
  assert.equal(await page.locator('.kc-pick [aria-pressed=true]').count(), 2);
  await add.click();
  await page.waitForFunction(() => document.querySelector('textarea').value.endsWith('Plan — Design, Research'));
  await show(['Range']);
  const guests = page.locator('.kc-field input');
  await guests.press('End');
  await page.locator('.kc-field output', { hasText: '10' }).waitFor();
  await add.click();
  await page.waitForFunction(() => document.querySelector('textarea').value.endsWith('Thursday — Guests: 10'));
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
