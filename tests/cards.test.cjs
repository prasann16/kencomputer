const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { gzipSync } = require('node:zlib');
const catalog = require('../web/cards/catalog.json');
const parser = import('../web/cards/parser.js').then(({cardParser}) => cardParser(catalog));

test('every Ken component resolves through the shipped OpenUI parser', async () => {
  const parse = await parser;
  for (const [name, columns] of Object.entries(catalog)) {
    const rows = ['Compare', 'Table'].includes(name) ? [['Plan', 'Time'], ['Visit', '08:00']] :
      [columns.split(',').map(col => col + ' – €4.99')];
    const source = 'root = Card("Plan", [a])\na = ' + name + '(' + JSON.stringify(rows) + ')';
    const { items } = parse(source);
    assert.deepEqual(items[0].props.rows, rows);
    assert.equal(items[0].typeName, name);
  }
});

test('reject incomplete, orphaned, unknown and dynamic replies as a whole', async () => {
  const parse = await parser;
  const first = 'root = Card("Today", [a,b])\na = List([["First"]])';
  assert.equal(parse(first), null);
  const both = first + '\nb = Facts([["Time","09:00"]])';
  assert.equal(parse(both).items.length, 2);
  assert.equal(parse(both.replace('a,b','a')), null);
  assert.equal(parse(both.replace('Facts','Unknown')), null);
  assert.equal(parse(both.replace(',"09:00"','')), null);
  assert.equal(parse(both + '\nx = Query("fetch", {})'), null);
  assert.equal(parse(both + '\nx = Mutation("write", {})'), null);
  assert.equal(parse(both.replace('"09:00"', '$time')), null);
});

test('card assets stay under 65 KiB gzipped and off the initial load path', () => {
  const files = ['vendor/openui.js', 'cards/catalog.json', 'cards/parser.js', 'cards/view.js', 'cards/sort.js', 'cards/style.css', 'cards/icons.svg'];
  const size = files.reduce((total, file) => total + gzipSync(readFileSync(require.resolve('../web/' + file))).length, 0);
  assert.ok(size < 65 * 1024, size);
  assert.doesNotMatch(readFileSync(require.resolve('../web/index.html'), 'utf8'), /openui|cards\//);
});

test('table sorting recognizes signed percentages, units, decimals and grouped prices', async () => {
  const { columnSort } = await import('../web/cards/sort.js');
  for (const ordered of [
    ['89 €', '900 €', '1.250 €'], ['$900K', '$1.2M'], ['Ann', 'James', 'Sue'],
    ['€89', '€900', '€1,250'], ['-10%', '-5%', '3%'], ['1.25 h', '1.5 h'],
    ['-€2.70', '€0.01', '€3.10'], ['30,50 €', '1.200,50 €'], ['-12', '-1', '0', '8'],
  ]) {
    const rows = [...ordered].reverse().map(v => [v]);
    const compare = columnSort(rows, 0);
    assert.deepEqual(rows.sort((a,b) => compare(a,b,1)).flat(), ordered);
    assert.deepEqual(rows.sort((a,b) => compare(a,b,-1)).flat(), [...ordered].reverse());
  }
});

test('unpriced rows stay last and mixed units cannot be ranked', async () => {
  const { columnSort } = await import('../web/cards/sort.js');
  const rows = ['€1,250', '—', '€900', 'Free', '€89'].map(v => [v]);
  const compare = columnSort(rows, 0);
  assert.deepEqual(rows.sort((a,b) => compare(a,b,1)).flat(), ['€89', '€900', '€1,250', '—', 'Free']);
  assert.deepEqual(rows.sort((a,b) => compare(a,b,-1)).flat(), ['€1,250', '€900', '€89', '—', 'Free']);
  assert.equal(columnSort([['€900'], ['$20']], 0), null);
  assert.equal(columnSort([['3 min'], ['2 h']], 0), null);
  assert.equal(columnSort([['3h'], ['2h 45m'], ['4h 10m']], 0), null);
  assert.equal(columnSort([['11 am'], ['9:30 am'], ['9 am']], 0), null);
  assert.equal(columnSort([['€900'], ['from €89']], 0), null);
});
