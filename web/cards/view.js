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

function budgetBalance(balance, unit) {
  if (!balance) return 'At limit';
  // Round to the displayed precision before testing for a sub-cent balance.
  const cents = Math.round(Math.abs(balance) * 100);
  return (cents ? format(cents / 100) : '<0.01') + ' ' + unit + (balance < 0 ? ' over budget' : ' left');
}

function Progress({ rows, kind }) {
  return rows.map(([label, done, goal, unit = '']) => {
    if (number(goal) <= 0 || number(done) < 0) throw new Error('Invalid goal');
    const pct = 100 * done / goal;
    const budget = kind === 'Budget';
    const balance = goal - done;
    return html`<div class="kc-space"><div class="kc-between"><strong>${budget ? withIcon(label, spendingIcons) : label}</strong>
      <span>${done} / ${goal} ${unit}</span></div>${meter(pct, budget)}
      ${budget && html`<small class=${balance < 0 ? 'bad' : ''}>${budgetBalance(balance, unit)}</small>`}</div>`;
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
    return html`<${Trend} points=${points} rows=${rows.map(([key], i) => [key, label(i)])}/>`;
  }
  const span = Math.max(0, max) - Math.min(0, min) || 1;
  return rows.map(([name], i) => {
    const n = values[i], pct = kind === 'Breakdown' ? n / total * 100 : Math.abs(n) / span * 100;
    return html`<div class="kc-space"><div class="kc-between"><span>${kind === 'Breakdown' ? withIcon(name, spendingIcons) : name}</span>
      <strong>${label(i)}${kind === 'Breakdown' && ' · ' + format(pct) + '%'}</strong></div>
      <div class="kc-meter" aria-hidden="true"><i class=${n < 0 ? 'negative' : 'bar'}
        style=${{ width: pct + '%', marginLeft: 100 * (Math.min(n, 0) - Math.min(min, 0)) / span + '%' }}></i></div></div>`;
  });
}

// A native slider over the plot gives touch, keyboard and screen reader users
// the same point-by-point readout. The SVG draws its thumb at the data value.
function Trend({ points, rows }) {
  const last = rows.length - 1;
  const [index, select] = useState(last);
  const [key, value] = rows[index];
  const [x, y] = points[index];
  return html`<div class="kc-trend">
    <div class="kc-between"><b>${value}</b><strong>${key}</strong></div>
    <div class="kc-plot">
      <svg viewBox="0 0 500 108" aria-hidden="true">
        <path d="M8 10H492 M8 54H492 M8 98H492" stroke="var(--line-strong)" stroke-dasharray="4 5"/>
        <polygon points=${'8,98 ' + points.join(' ') + ' 492,98'} fill="currentColor" opacity=".09"/>
        <polyline fill="none" stroke="currentColor" stroke-width="3" stroke-linejoin="round" points=${points.join(' ')}/>
        <line x1=${x} x2=${x} y1="8" y2="100" stroke="currentColor" stroke-width="2" opacity=".55"/>
        ${points.length <= 16 && points.map(([cx, cy]) => html`<circle cx=${cx} cy=${cy} r="3" fill="currentColor"/>`)}
        <circle cx=${x} cy=${y} r="6" fill="var(--card)" stroke="currentColor" stroke-width="4"/>
      </svg>
      <input type="range" min="0" max=${last} value=${index} aria-label="Explore trend"
        aria-valuetext=${key + ', ' + value} onInput=${e => select(e.target.valueAsNumber)}/>
    </div>
    <div class="kc-between">${note(rows[0][0])}${note(rows[last][0])}</div>
    <details><summary>All values</summary><${Facts} rows=${rows}/></details></div>`;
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

// All references come from local constants. Never load a model-provided image URL.
function icon(id) {
  return html`<svg class="kc-icon" width="20" height="20" fill="none" stroke="currentColor"
    stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <use href=${'/cards/icons.svg#' + id}/></svg>`;
}

// Match complete labels locally. No extra fields in the card format, and
// unknown labels never become SVG references.
const spendingIcons = new Map(Object.entries({
  internet: 'wifi', broadband: 'wifi', wifi: 'wifi', 'home internet': 'wifi',
  phone: 'phone', mobile: 'phone', 'mobile phone': 'phone', 'cell phone': 'phone',
  gym: 'gym', 'gym membership': 'gym', fitness: 'gym',
  electricity: 'bolt', power: 'bolt', electric: 'bolt', water: 'water',
  rent: 'home', housing: 'home', mortgage: 'home', insurance: 'shield',
  subscriptions: 'repeat', streaming: 'repeat', health: 'health', healthcare: 'health',
  travel: 'travel', flights: 'plane', hotels: 'bed', lodging: 'bed',
  dining: 'dining', 'dining out': 'dining', restaurants: 'dining', food: 'dining',
  transport: 'transport', transportation: 'transport', 'public transport': 'transport',
  transit: 'transport', groceries: 'basket', shopping: 'basket'
}));
const factIcons = new Map(Object.entries({
  language: 'language', languages: 'language', 'official language': 'language',
  currency: 'currency', 'local currency': 'currency', 'time zone': 'clock',
  timezone: 'clock', 'local time': 'clock', time: 'clock', date: 'calendar',
  location: 'pin', address: 'pin', country: 'pin', city: 'pin', phone: 'phone', wifi: 'wifi'
}));

function withIcon(label, library) {
  const key = label.trim().toLowerCase().replace(/:$/, '').replace(/wi[-‑ ]fi/g, 'wifi').replace(/\s+/g, ' ');
  const id = library.get(library === spendingIcons ? key.replace(/ bills?$/, '') : key);
  return id ? html`<span class="kc-label">${icon(id)}<span>${label}</span></span>` : label;
}

const carriers = [
  { mark: 'tap', name: 'TAP Air Portugal', match: /^TAP(?: Air Portugal| Portugal)?\b/i, code: /^TP[ -]?\d{1,4}[A-Z]?\b/i },
  { mark: 'air-france', name: 'Air France', match: /^Air France\b/i, code: /^AF[ -]?\d{1,4}[A-Z]?\b/i },
];

function Trips({ rows, kind }) {
  return rows.map(([route, from, to, via, cost]) => {
    const airline = carriers.find(c => c.match.test(via) || c.code.test(via));
    const operator = airline?.code.test(via) ? airline.name + ' · ' + via : via;
    const fallback = kind === 'Flights' ? 'plane' : /\b(TGV|train|rail|Eurostar)\b/i.test(via) ? 'train' : 'route';
    return html`<div class="kc-route">
      <div class="kc-inline">
        <span class=${airline ? 'kc-logo' : 'kc-symbol'}>${icon(airline?.mark || fallback)}</span>
        ${pair(route, operator)}
      </div>
      <div class="kc-times"><b>${from}</b><i aria-hidden="true"></i><b>${to}</b>${cost && html`<strong>${cost}</strong>`}</div>
    </div>`;
  });
}

function forecastIcon(sky) {
  if (/^(sunny|clear|clear skies)$/i.test(sky)) return icon('sun');
  if (/^(cloudy|overcast|partly cloudy|mostly cloudy)$/i.test(sky)) return icon('cloud');
  if (/^(light |heavy )?(rain|rainy|showers|drizzle)$/i.test(sky)) return icon('rain');
  if (/^(light |heavy )?(snow|snowy|flurries)$/i.test(sky)) return icon('snow');
}

function Weather({ rows }) {
  return html`<div class="kc-grid kc-weather">${rows.map(([day, sky, temp, rain]) =>
    html`<div><strong>${day}</strong><div class="kc-temp"><b>${temp}</b>${forecastIcon(sky)}</div>
      ${sky}${note(rain)}</div>`)}</div>`;
}

function Steps({ rows }) {
  return html`<ol class="kc-steps">${rows.map(([title, detail], i) => html`<li><span>${i + 1}</span>${pair(title, detail)}</li>`)}</ol>`;
}

function Checklist({ rows }) {
  const [checked, set] = useState([]);
  return html`<div class="kc-between kc-count">
      <small role="status">${checked.length} of ${rows.length} checked here</small>
      <button type="button" class="btn ghost sm" disabled=${!checked.length} onClick=${() => set([])}>Reset</button>
    </div>
    ${meter(checked.length / rows.length * 100)}
    ${rows.map(([item, ...details], i) => html`<label class="kc-check">
      <input type="checkbox" checked=${checked.includes(i)} onChange=${e => set(e.target.checked ? [...checked, i] : checked.filter(x => x !== i))}/>
      ${pair(item, details.join(' · '))}</label>`)}`;
}

function AddToReply({ hint, disabled, onAdd }) {
  return html`<div class="kc-between kc-reply">
    ${note(hint)}
    <button type="button" class="kc-btn btn primary sm" disabled=${disabled} onClick=${onAdd}>Add to reply</button>
  </div>`;
}

function Choices({ rows, kind, add }) {
  const multi = kind === 'MultiSelect';
  const selection = i => {
    const [label, detail] = rows[i];
    return detail && rows.some(([other], j) => i !== j && label === other)
      ? label + ' (' + detail + ')' : label;
  };
  const [picked, set] = useState([]);
  const hint = picked.length ? picked.length + ' selected' : multi ? 'Choose one or more' : 'Choose one';
  return html`<div class=${'kc-options kc-pick' + (multi ? ' multi' : '')}>${rows.map(([label, detail], i) =>
    html`<button type="button" aria-pressed=${picked.includes(i)} onClick=${() =>
      set(picked.includes(i) ? picked.filter(x => x !== i) : multi ? [...picked, i] : [i])}>
      <i aria-hidden="true"></i>${pair(label, detail)}</button>`)}</div>
    <${AddToReply} hint=${hint} disabled=${!picked.length} onAdd=${() => add(picked.map(selection).join(', '))}/>`;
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
        autocomplete="off" maxLength="300" value=${value} onInput=${e => set({ ...values, [i]: e.target.value })}/>
      ${range && html`<span class="kc-between">${note(type)}${note(max)}</span>`}</label>`;
  })}
  <${AddToReply} disabled=${!complete} hint=${complete ? '' : 'All fields required'}
    onAdd=${() => add(rows.map((r, i) => r[0] + ': ' + answer(r, i) + (r[3] ? ' ' + r[3] : '')).join('\n'))}/>`;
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

function Facts({ rows, kind }) {
  return rows.map(([label, value]) => html`<div class="kc-between kc-row">
    <span>${kind === 'Facts' ? withIcon(label, factIcons) : label}</span><strong>${value}</strong></div>`);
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
  const symbol = { Places: 'pin', Stays: 'bed', Packages: 'parcel', Files: 'file' }[kind];
  return rows.map(([name, detail, more, extra]) => {
    const amount = ['Transactions', 'Bills', 'Stays'].includes(kind) ? more : kind === 'Products' ? detail : null;
    const description = kind === 'Products' ? more : detail;
    const text = pair(kind === 'Bills' ? withIcon(name, spendingIcons) : name,
      [description, amount ? extra : more].filter(Boolean).join(' · '));
    return html`<div class="kc-between kc-row">
      ${symbol ? html`<div class="kc-inline"><span class="kc-symbol">${icon(symbol)}</span>${text}</div>` : text}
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
