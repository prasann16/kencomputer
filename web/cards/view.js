import { html, useEffect, useMemo, useState } from '../vendor/preact-htm.js';
import { columnSort } from './sort.js';
import { cardParser } from './parser.js';

const style = Object.assign(document.createElement('link'), { rel: 'stylesheet', href: '/cards/style.css' });
const styled = new Promise((resolve, reject) => {
  style.onload = resolve;
  style.onerror = reject;
  document.head.append(style);
});
const ready = Promise.all([fetch('/cards/catalog.json').then(r => r.json()).then(cardParser), styled]);
export async function prepare(source) {
  const [parse] = await ready;
  const data = parse(source);
  return data ? { Card, data } : null;
}

function Card({ data, onDraft }) {
  // Selections are local. Only a visible, editable draft can leave the card.
  // A slash at the start of the composer dispatches a host command on Send.
  const title = data.title.trimStart().startsWith('/') ? 'Re: ' + data.title : data.title;
  const add = text => onDraft(title + ' — ' + text);
  return html`<article class="kc" aria-label=${data.title}>
    <h3>${data.title}</h3>
    ${data.items.map(({ typeName, props, componentId }) => html`
      <section key=${componentId} aria-label=${typeName}>
        <${sections[typeName]} kind=${typeName} rows=${props.rows} add=${add}/>
      </section>`)}
  </article>`;
}

const note = value => value && html`<small>${value}</small>`;
const pair = (title, detail) => html`<div><strong>${title}</strong>${note(detail)}</div>`;
const button = (label, action, disabled = false) => html`<button type="button" class="kc-btn" disabled=${disabled} onClick=${action}>${label}</button>`;
const number = value => {
  const n = Number(value);
  if (!Number.isFinite(n) || Math.abs(n) > 1e15) throw new Error('Invalid quantity');
  return n;
};
const format = value => value.toLocaleString(undefined, { maximumFractionDigits: 2 });
const meter = (pct, budget = false) => html`<div class="kc-meter" aria-hidden="true">
  <i class=${budget && pct > 100 ? 'over' : ''} style=${{ width: Math.min(100, Math.max(0, pct)) + '%' }}></i>
</div>`;

function Metrics({ rows }) {
  return html`<div class="kc-grid">${rows.map(([label, value, detail]) =>
    html`<div>${note(label)}<b>${value}</b>${note(detail)}</div>`)}</div>`;
}

function Progress({ rows, kind }) {
  return rows.map(([label, done, goal, unit = '']) => {
    if (number(goal) <= 0 || number(done) < 0) throw new Error('Invalid goal');
    const pct = 100 * done / goal;
    return html`<div class="kc-space"><div class="kc-between"><strong>${label}</strong>
      <span>${done} / ${goal} ${unit}</span></div>${meter(pct, kind === 'Budget')}</div>`;
  });
}

function Series({ rows, kind }) {
  const values = rows.map(r => number(r[1]));
  const min = Math.min(...values), max = Math.max(...values);
  const total = values.reduce((a, b) => a + b, 0);
  const unit = rows[0][2] || '';
  if (rows.some(r => (r[2] || '') !== unit) || (kind === 'Breakdown' && (min < 0 || total <= 0))) throw new Error('Invalid series');
  const label = i => rows[i][1] + (unit ? ' ' + unit : '');
  if (kind === 'Trend' && values.length > 1) {
    const points = values.map((n, i) => [8 + 484 * i / (values.length - 1), max === min ? 54 : 98 - (n - min) * 88 / (max - min)]);
    return html`<div class="kc-trend">
      <div class="kc-between">${pair(label(0), rows[0][0])}${pair(label(values.length - 1), rows.at(-1)[0])}</div>
      <svg viewBox="0 0 500 108" aria-hidden="true">
        <polyline fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round" points=${points.join(' ')}/>
        ${points.map(([x, y], i) => html`<circle cx=${x} cy=${y} r="4" fill="currentColor"><title>${rows[i][0]} · ${label(i)}</title></circle>`)}
      </svg>
      <details><summary>All values</summary><${Facts} rows=${rows.map(([key], i) => [key, label(i)])}/></details></div>`;
  }
  const span = Math.max(0, max) - Math.min(0, min) || 1;
  return rows.map(([name], i) => {
    const n = values[i], pct = kind === 'Breakdown' ? n / total * 100 : Math.abs(n) / span * 100;
    return html`<div class="kc-space"><div class="kc-between"><span>${name}</span>
      <strong>${label(i)}${kind === 'Breakdown' && ' · ' + format(pct) + '%'}</strong></div>
      <div class="kc-meter" aria-hidden="true"><i class=${n < 0 ? 'negative' : 'bar'}
        style=${{ width: pct + '%', marginLeft: 100 * (Math.min(n, 0) - Math.min(min, 0)) / span + '%' }}></i></div></div>`;
  });
}

function SplitRow({ row: [total, people, unit] }) {
  const [count, setCount] = useState(number(people));
  if (!Number.isInteger(count) || count < 1 || count > 10000) throw new Error('Invalid group size');
  return html`<div class="kc-between kc-space">
    ${pair(format(number(total) / count) + ' ' + unit + ' each', total + ' ' + unit + ' total')}
    <div class="kc-inline">${button('−', () => setCount(count - 1), count <= 1)}
    <span aria-live="polite">${count} ${count === 1 ? 'person' : 'people'}</span>
    ${button('+', () => setCount(count + 1), count >= 10000)}</div></div>`;
}

function Table({ rows: [head, ...rows], kind }) {
  const [sort, setSort] = useState(null);
  const compare = head.map((_, col) => columnSort(rows, col));
  if (sort && compare[sort.col]) rows.sort((a, b) => compare[sort.col](a, b, sort.dir));
  return html`<div class="kc-scroll" tabIndex="0" role="region" aria-label="Sortable table">
    <table><thead><tr>${head.map((text, col) => {
      if (!compare[col]) return html`<th scope="col">${text}</th>`;
      const current = sort?.col === col ? sort.dir : 0;
      return html`<th scope="col" aria-sort=${current ? current === 1 ? 'ascending' : 'descending' : 'none'}>
        <button type="button" onClick=${() => setSort(current === -1 ? null : { col, dir: current ? -1 : 1 })}>
        ${text} <span aria-hidden="true">${current ? current === 1 ? '↑' : '↓' : '↕'}</span></button></th>`;
    })}</tr></thead><tbody>${rows.map(row => html`<tr>${row.map((cell, i) =>
      i === 0 && kind === 'Compare' ? html`<th scope="row">${cell}</th>` : html`<td>${cell}</td>`)}</tr>`)}
    </tbody></table></div>`;
}

function WorldClock({ rows }) {
  const [now, setNow] = useState(Date.now);
  const formats = useMemo(() => rows.map(([, timeZone]) =>
    new Intl.DateTimeFormat(undefined, { timeZone, weekday: 'short', hour: 'numeric', minute: '2-digit' })), [rows]);
  useEffect(() => {
    const tick = setTimeout(() => setNow(Date.now()), 60000 - now % 60000);
    return () => clearTimeout(tick);
  }, [now]);
  return html`<div class="kc-grid">${rows.map(([city, zone], i) =>
    html`<div><strong>${city}</strong><b>${formats[i].format(now)}</b>${note(zone)}</div>`)}</div>`;
}

function Timer({ row: [label, duration] }) {
  const seconds = number(duration);
  if (!Number.isInteger(seconds) || seconds < 1 || seconds > 86400) throw new Error('Invalid timer');
  const [left, remaining] = useState(seconds);
  const [end, until] = useState(null);
  useEffect(() => {
    if (!end) return;
    const tick = () => {
      const ms = end - Date.now();
      remaining(Math.max(0, Math.ceil(ms / 1000)));
      if (ms <= 0) until(null);
      else timer = setTimeout(tick, ms % 1000 || 1000);
    };
    let timer;
    tick();
    return () => clearTimeout(timer);
  }, [end]);
  const clock = Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
  return html`<div class="kc-space"><div class="kc-between">
    ${pair(label, 'Only while this chat stays open')}
    <div class="kc-inline"><b role="timer">${left ? clock : 'Done'}</b>
      ${button(end ? 'Pause' : left === seconds ? 'Start' : 'Resume', () => until(end ? null : Date.now() + left * 1000), !left)}
      ${button('Reset', () => { until(null); remaining(seconds); })}</div></div>
    ${meter(left / seconds * 100)}</div>`;
}

function Schedule({ rows, kind }) {
  return html`<ol class="kc-agenda">${rows.map(([when, title, detail]) => {
    const date = kind === 'Calendar' && new Date(when + 'T12:00:00');
    if (date && (isNaN(date) || date.getDate() !== Number(when.slice(-2)))) throw new Error('Invalid date');
    const day = date ? date.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }) : when;
    return html`<li><span>${day}</span><i aria-hidden="true"></i>${pair(title, detail)}</li>`;
  })}</ol>`;
}

function Trips({ rows }) {
  return rows.map(([route, from, to, via, cost]) => html`<div class="kc-route">
    <div class="kc-between"><strong>${route}</strong>${note(via)}</div>
    <div class="kc-inline"><b>${from}</b><i aria-hidden="true"></i><b>${to}</b>${cost && html`<strong>${cost}</strong>`}</div>
  </div>`);
}

function Weather({ rows }) {
  return html`<div class="kc-grid kc-weather">${rows.map(([day, sky, temp, rain]) =>
    html`<div><strong>${day}</strong><b>${temp}</b>${sky}${note(rain)}</div>`)}</div>`;
}

function Steps({ rows }) {
  return html`<ol class="kc-steps">${rows.map(([title, detail], i) => html`<li><span>${i + 1}</span>${pair(title, detail)}</li>`)}</ol>`;
}

function Checklist({ rows }) {
  const [checked, set] = useState([]);
  return html`<div class="kc-between">${note(checked.length + ' of ' + rows.length + ' checked here')}
    ${checked.length > 0 && button('Reset', () => set([]))}</div>
    ${rows.map(([item, ...details], i) => html`<label class="kc-check">
      <input type="checkbox" checked=${checked.includes(i)} onChange=${e => set(e.target.checked ? [...checked, i] : checked.filter(x => x !== i))}/>
      ${pair(item, details.join(' · '))}</label>`)}`;
}

function Choices({ rows, kind, add }) {
  const multi = kind === 'MultiSelect';
  const selection = i => {
    const [label, detail] = rows[i];
    return detail && rows.some(([other], j) => i !== j && label === other)
      ? label + ' (' + detail + ')' : label;
  };
  const [picked, set] = useState([]);
  return html`<div class="kc-options">${rows.map(([label, detail], i) =>
    html`<button type="button" aria-pressed=${picked.includes(i)} onClick=${() =>
      set(picked.includes(i) ? picked.filter(x => x !== i) : multi ? [...picked, i] : [i])}>${pair(label, detail)}</button>`)}</div>
    ${button('Add to reply', () => add(picked.map(selection).join(', ')), !picked.length)}`;
}

function Fields({ rows, kind, add }) {
  const [values, set] = useState({});
  const range = kind === 'Range';
  const answer = (row, i) => values[i] ?? (range ? row[1] : '');
  const complete = rows.every((r, i) => answer(r, i).trim());
  return html`${rows.map((row, i) => {
    const [label, type, max, unit = ''] = row;
    if (range ? number(type) >= number(max) : !['text', 'date', 'time', 'number'].includes(type)) throw new Error('Invalid field');
    const value = answer(row, i);
    return html`<label class="kc-field"><span class="kc-between">${label}${range && html`<output>${value} ${unit}</output>`}</span>
      <input type=${range ? 'range' : type} min=${range ? type : undefined} max=${max} step=${range ? (Number.isInteger(+type) && Number.isInteger(+max) ? 1 : 'any') : undefined}
        autocomplete="off" maxLength="300" value=${value} onInput=${e => set({ ...values, [i]: e.target.value })}/></label>`;
  })}
  ${button('Add to reply', () => add(rows.map((r, i) => r[0] + ': ' + answer(r, i) + (r[3] ? ' ' + r[3] : '')).join('\n')), !complete)}`;
}

function Question({ row: [question, answer, ...rest] }) {
  const [picked, set] = useState(null);
  const options = useMemo(() => {
    const choices = [...rest];
    choices.splice(Math.floor(Math.random() * (choices.length + 1)), 0, answer);
    return choices;
  }, [question, answer]);
  return html`<div class="kc-space"><strong>${question}</strong><div class="kc-options">
    ${options.map(option => html`<button type="button" aria-pressed=${option === picked} onClick=${() => set(option)}>${option}</button>`)}
    </div><span aria-live="polite">${picked && (picked === answer ? 'Correct' : 'Try again')}</span></div>`;
}

function Facts({ rows }) {
  return rows.map(([label, value]) => html`<div class="kc-between kc-row"><span>${label}</span><strong>${value}</strong></div>`);
}

function Sources({ rows }) {
  return rows.map(([title, link, detail]) => {
    const url = new URL(link);
    if (url.protocol !== 'https:' || url.username || url.password) throw new Error('Invalid source');
    return html`<div class="kc-row"><strong>${title}</strong>${note(detail)}
      <a href=${url.href} target="_blank" rel="noopener noreferrer">${url.hostname} ↗</a></div>`;
  });
}

function Directory({ rows }) {
  return rows.map(([name, text, more]) => html`<div class="kc-row kc-inline">
    <span class="kc-avatar" aria-hidden="true">${Array.from(name)[0]}</span>
    <div>${note(name)}<strong>${text}</strong>${note(more)}</div></div>`);
}

function Listings({ kind, rows }) {
  return rows.map(([name, detail, more, extra]) => {
    const amount = ['Transactions', 'Bills', 'Stays'].includes(kind) ? more : kind === 'Products' ? detail : null;
    const description = kind === 'Products' ? more : detail;
    return html`<div class="kc-between kc-row">${pair(name, [description, amount ? extra : more].filter(Boolean).join(' · '))}
      ${amount && html`<strong>${amount}</strong>`}</div>`;
  });
}

const sections = {
  WorldClock, Timer: ({ rows }) => rows.map(row => html`<${Timer} row=${row}/>`),
  Agenda: Schedule, Calendar: Schedule, Reminders: Schedule, Itinerary: Schedule, Timeline: Schedule,
  Tasks: Checklist, Checklist, Shopping: Checklist, Ingredients: Checklist, Steps, Recipe: Steps,
  Trips, Flights: Trips, Weather, Contacts: Directory, Inbox: Directory,
  Stays: Listings, Places: Listings, Packages: Listings, Products: Listings, Projects: Listings,
  Transactions: Listings, Bills: Listings, Workout: Listings, Files: Listings, Reading: Listings,
  Meals: Listings, List: Listings, Notes: Listings, Facts, Sources, Metrics, Progress, Budget: Progress,
  Habits: Progress, Bars: Series, Breakdown: Series, Trend: Series, Compare: Table, Table,
  Availability: Choices, Choices, MultiSelect: Choices, Form: Fields, Range: Fields,
  Split: ({ rows }) => rows.map(row => html`<${SplitRow} row=${row}/>`),
  Quiz: ({ rows }) => rows.map(row => html`<${Question} row=${row}/>`),
  Details: ({ rows }) => rows.map(([title, body]) => html`<details><summary>${title}</summary>${body}</details>`),
  Flashcards: ({ rows }) => rows.map(([q, a]) => html`<details class="kc-flash"><summary>${q}</summary>${a}</details>`),
  Draft: ({ rows }) => rows.map(([title, body]) => html`<div class="kc-draft">${note('Draft')}<strong>${title}</strong><div>${body}</div></div>`),
  Callout: ({ rows }) => rows.map(([title, text]) => html`<aside>${pair(title, text)}</aside>`),
};
