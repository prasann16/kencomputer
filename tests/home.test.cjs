// Home and the tabs: Ken runs their projects, so the pages are Home, Chat, Projects, Tasks, Brain, in that order, in
// the sidebar and (on a phone) a bar at the foot. Agents keep working; their list is one step in, from Brain.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const read = (name) => readFileSync(join(__dirname, '..', 'web', name), 'utf8');
const app = read('app.js'), css = read('style.css');
const part = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));

test('the tabs are Home, Chat, Projects, Tasks, Brain, the same in the sidebar and on a phone', () => {
  const nav = app.match(/const NAV = (\[\[.*\]\]);/)[1];
  assert.deepEqual(JSON.parse(nav.replace(/'/g, '"')), [['home', 'Home', '#/home'], ['chat', 'Chat', '#/'], ['projects', 'Projects', '#/projects'], ['tasks', 'Tasks', '#/tasks'], ['brain', 'Brain', '#/brain']]);
  assert.match(part('function SideNav(', 'function TabBar('), /NAV\.map/);
  assert.match(part('function TabBar(', 'function PageTop('), /class="tabbar narrow-only"[\s\S]*NAV\.map/);
  assert.match(part('function SideNav(', 'function TabBar('), /<a class="side-home" href="#\/home"/, 'the logo goes Home');
});

test('Home shows what Ken is doing, what waits on them, and their projects, from what Ken already keeps', () => {
  const home = part('function Home(', 'function Projects(');
  for (const said of ['Ken is doing now', 'Waiting on you', 'Projects', 'tasks?.running', 'tasks?.open', '<${ProjectCard}', '<${NoProjects}/>']) assert.ok(home.includes(said), said);
  assert.doesNotMatch(home, /setInterval\([^)]*api\(/, 'Home never asks Ken on a timer: a page left open must not keep a cloud computer awake');
  assert.match(app, /api\('\/api\/projects'\)\.catch\(\(\) => api\('\/api\/about\/home'\)/, 'a Ken not yet updated still lists its projects');
});

test('no projects yet: one plain line on how to start, and the way to the chat', () => {
  const none = part('const NoProjects', 'const todayLine');
  assert.match(none, /No projects yet/);
  assert.match(none, /Tell Ken what you are working on/);
  assert.match(none, /href="#\/"/);
});

test('a project card says which way its number went, and a falling number can be the good one', () => {
  assert.match(app, /good: change === 0 \? null : \(change < 0\) === !!number\.lower/);
  const card = part('function ProjectCard(', 'const NoProjects');
  for (const said of ['t.last.shown', 'p.number.label', 'No reading yet', "'#/projects/' + encodeURIComponent(p.id)"]) assert.ok(card.includes(said), said);
});

test('agents are off the first screen and one step in from Brain', () => {
  assert.doesNotMatch(part('function SideNav(', 'function TabBar('), /agent/i);
  assert.match(part('function About(', 'function ClearChat('), /key: 'agents', title: 'Agents', href: '#\/chats'/);
  assert.match(part('function ChatList(', "// Their Library: the photos"), /New agent/);
  assert.match(app, /page === 'agents' \? html`<\$\{ChatList\}/);
});

test('Ken opens on Home once there is a project, and on the chat before that', () => {
  assert.match(app, /if \(location\.hash === '' && cached\('has-projects'\)\) location\.replace\('#\/home'\);/);
  assert.match(app, /keep\('has-projects', projects\.length > 0\)/);
});

test('the sidebar still hides, and a phone gets the bar of tabs instead of it', () => {
  assert.match(part('function SideNav(', 'function TabBar('), /<aside class="chat-list side side-nav"/);
  assert.match(css, /\.tabbar \{ display: flex;/);
});
