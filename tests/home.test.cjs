// Home and the tabs: Ken runs their projects, so the pages are Home, Chat, Tasks, Projects, Brain, in that order, in
// the sidebar and (on a phone) a bar at the foot. Agents keep working; their list is one step in, from Brain.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const read = (name) => readFileSync(join(__dirname, '..', 'web', name), 'utf8');
const app = read('app.js'), css = read('style.css');
const part = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));

test('the tabs are Home, Chat, Tasks, Projects, Brain, the same in the sidebar and on a phone', () => {
  const nav = app.match(/const NAV = (\[\[.*\]\]);/)[1];
  assert.deepEqual(JSON.parse(nav.replace(/'/g, '"')), [['home', 'Home', '#/home'], ['chat', 'Chat', '#/'], ['tasks', 'Tasks', '#/tasks'], ['projects', 'Projects', '#/projects'], ['brain', 'Brain', '#/brain']]);
  assert.match(part('function SideNav(', 'function TabBar('), /NAV\.map/);
  assert.match(part('function TabBar(', 'function PageTop('), /class="tabbar narrow-only"[\s\S]*NAV\.map/);
  assert.match(part('function SideNav(', 'function TabBar('), /<a class="side-home" href="#\/home"/, 'the logo goes Home');
});

test('Home shows what Ken is doing, the decisions that wait on them, and their projects, from what Ken already keeps', () => {
  const home = part('function Home(', 'function Projects(');
  for (const said of ['Ken is doing now', 'Waiting on you', 'Projects', 'tasks?.running', 'tasks?.open', '<${ProjectCard}', '<${NoProjects}/>']) assert.ok(home.includes(said), said);
  assert.doesNotMatch(home, /setInterval\([^)]*api\(/, 'Home never asks Ken on a timer: a page left open must not keep a cloud computer awake');
  assert.match(app, /api\('\/api\/projects'\)\.catch\(\(\) => api\('\/api\/about\/home'\)/, 'a Ken not yet updated still lists its projects');
  assert.doesNotMatch(home, /todo-tick|type="checkbox"/, 'things they do themselves are in Tasks, not on Home');
});

// The rule itself, run: which to-do lines are decisions, and what a press of Yes or No says in the chat.
const rule = new Function(app.match(/const decisionOf = .*\nconst answerText = .*\n/)[0] + 'return { decisionOf, answerText };')();
test('a decision is a to-do line that starts "Yes/no:", and nothing else is', () => {
  assert.equal(rule.decisionOf({ text: 'Yes/no: Merge the free trial fix?' }), 'Merge the free trial fix?');
  assert.equal(rule.decisionOf({ text: 'yes or no: Send the creator messages?' }), 'Send the creator messages?');
  for (const task of ['Call the dentist', 'Ken: yes/no to merge the fix', 'Say yes/no: to the plan', 'Yes/no:', 'Yes/no:  ']) assert.equal(rule.decisionOf({ text: task }), null, task);
});

test('Yes or No sends the answer to Ken\'s chat as their reply, then ticks the line; three at most, hidden when none', () => {
  const home = part('function Home(', 'function Projects(');
  assert.equal(rule.answerText(true, 'Merge the free trial fix?'), 'Yes to "Merge the free trial fix?"');
  assert.equal(rule.answerText(false, 'Merge the free trial fix?'), 'No to "Merge the free trial fix?"');
  const send = home.indexOf("api('/api/chats/home/messages'"), tick = home.indexOf("method: 'PATCH', json: { done: true }");
  assert.ok(send > 0 && tick > send, 'the answer is sent first: a line is never ticked for an answer that did not arrive');
  assert.match(home, /asks\.length > 0 && html`<div class="front-card asks"/, 'no decisions, no card');
  assert.match(home, /asks\.slice\(0, HOME_DECISIONS\)/);
  assert.match(app, /const HOME_DECISIONS = 3,/);
  assert.match(home, /class="btn sm" .*>No<\/button>\s*<button class="btn sm primary" .*>Yes<\/button>/, 'No is outlined, Yes is the dark button');
});

test('no projects yet: one plain line on how to start, and the way to the chat', () => {
  const none = part('const NoProjects', 'const todayLine');
  assert.match(none, /No projects yet/);
  assert.match(none, /Tell Ken what you are working on/);
  assert.match(none, /href="#\/"/);
});

test('a project card is its name, its number and the small line of it; a dash when there is no number', () => {
  assert.match(app, /good: change === 0 \? null : \(change < 0\) === !!number\.lower/);
  const card = part('function ProjectCard(', 'const NoProjects');
  for (const said of ['p.name', 't.last.shown', 'p.number.label', '<${Spark}', 'class="pc-none"', "'#/projects/' + encodeURIComponent(p.id)"]) assert.ok(card.includes(said), said);
  for (const gone of ['No reading yet', 'First reading', 'p.about', 'pc-trend', 'pc-note']) assert.ok(!card.includes(gone), gone);
  const cards = css.slice(css.indexOf('/* What Ken is doing now'), css.indexOf('.no-projects {'));
  assert.doesNotMatch(cards, /text-overflow: ellipsis|--go\b|--danger/, 'nothing on Home is cut off with dots, and no colour but the accent');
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
