// Дашборд владельца: только чтение `/api/admin/stats` и отрисовка.
//
// Никаких зависимостей и CDN: страница живёт на VPS, который отдаёт музыку,
// и не должна тянуть чужой код. Если данных нет — так и говорим, а не рисуем
// нули, которые неотличимы от «слушали ноль минут».

const REFRESH_MS = 60_000;
const $ = (id) => document.getElementById(id);

let lastGood = null;
let lastGoodAt = null;

/** Минуты в человеческое «12 мин» / «1,4 ч» / «—». */
function fmtMinutes(value) {
  const minutes = Number(value) || 0;
  if (minutes <= 0) return '—';
  if (minutes < 1) return '<1 мин';
  if (minutes < 60) return `${Math.round(minutes)} мин`;
  return `${(minutes / 60).toFixed(1).replace('.', ',')} ч`;
}

/** Серверное UTC-время (`YYYY-MM-DD HH:MM:SS`) → «сегодня 19:46». */
function fmtWhen(stamp) {
  if (!stamp) return '—';
  const moment = new Date(`${stamp.replace(' ', 'T')}Z`);
  if (Number.isNaN(moment.getTime())) return stamp.slice(0, 16);
  const now = new Date();
  const sameDay = moment.toDateString() === now.toDateString();
  const time = moment.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  if (sameDay) return `сегодня ${time}`;
  return `${moment.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit' })} ${time}`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function notice(message, kind = 'warn') {
  const box = $('notice');
  if (!message) {
    box.hidden = true;
    box.textContent = '';
    return;
  }
  box.hidden = false;
  box.className = `notice${kind === 'bad' ? ' bad' : ''}`;
  box.textContent = message;
}

function renderKpis(data) {
  const totals = data.totals || {};
  const now = data.now || {};
  const cards = [
    ['сегодня', fmtMinutes(totals.seconds_today / 60), 'минут в плеере'],
    ['за 7 дней', fmtMinutes(totals.seconds_7 / 60), `${totals.listens_30 || 0} замеров за месяц`],
    ['за 30 дней', fmtMinutes(totals.seconds_30 / 60), 'всего по всем'],
    [
      'люди',
      `${now.online_count || 0} / ${now.people || 0}`,
      `${now.logins_24h || 0} заходили за сутки`,
    ],
  ];
  const host = $('kpis');
  host.replaceChildren();
  for (const [label, value, hint] of cards) {
    const card = el('div', 'kpi');
    card.append(el('small', '', label), el('b', '', String(value)), el('small', '', hint));
    host.append(card);
  }
}

function bars(host, values, max, tooltip) {
  host.replaceChildren();
  const peak = max > 0 ? max : 1;
  values.forEach((value, index) => {
    const bar = el('div', 'bar');
    const fill = el('i');
    fill.style.height = `${Math.max(value > 0 ? 3 : 1, (value / peak) * 100)}%`;
    bar.append(fill);
    bar.title = tooltip(index, value);
    host.append(bar);
  });
}

function renderDays(data) {
  const days = data.days || [];
  const max = Math.max(0, ...days.map((day) => day.seconds || 0));
  bars(
    $('days'),
    days.map((day) => day.seconds || 0),
    max,
    (index, seconds) => `${days[index].date}: ${fmtMinutes(seconds / 60)}`,
  );

  const axis = $('days-axis');
  axis.replaceChildren();
  days.forEach((day, index) => {
    const label = index === days.length - 1 ? 'сегодня' : day.date.slice(8, 10);
    axis.append(el('span', '', index % 5 === 0 || index === days.length - 1 ? label : ''));
  });
}

function renderHours(data) {
  const hours = data.hours || [];
  const max = Math.max(0, ...hours.map((hour) => hour.minutes || 0));
  bars(
    $('hours'),
    hours.map((hour) => hour.minutes || 0),
    max,
    (index, minutes) => `${String(index).padStart(2, '0')}:00 — ${fmtMinutes(minutes / 60)}`,
  );

  const axis = $('hours-axis');
  axis.replaceChildren();
  hours.forEach((hour) => {
    axis.append(el('span', '', hour.hour % 3 === 0 ? String(hour.hour).padStart(2, '0') : ''));
  });
}

function renderPeople(data) {
  const body = $('people');
  body.replaceChildren();
  for (const person of data.users || []) {
    const row = el('tr');

    const who = el('td');
    const dot = el('span', person.online ? 'dot on' : 'dot');
    const name = el('span', '', person.username);
    who.append(dot, name);
    if (person.role === 'owner') who.append(el('span', 'role', 'владелец'));

    row.append(
      who,
      el('td', '', fmtWhen(person.last_login)),
      el('td', '', person.last_listen ? fmtWhen(person.last_listen) : '—'),
      el('td', 'num', fmtMinutes(person.minutes_today)),
      el('td', 'num', fmtMinutes(person.minutes_7)),
      el('td', 'num', fmtMinutes(person.minutes_30)),
      el('td', 'num', String(person.listens_30 || 0)),
      el('td', 'num', String(person.likes || 0)),
    );
    body.append(row);
  }
  if (!(data.users || []).length) {
    const row = el('tr');
    row.append(el('td', 'empty', 'пользователей нет'));
    body.append(row);
  }
}

function renderTops(hostId, items, line) {
  const host = $(hostId);
  host.replaceChildren();
  if (!items.length) {
    const item = el('li', 'empty', 'пока пусто');
    host.append(item);
    return;
  }
  for (const entry of items) {
    const item = el('li', '', line(entry));
    item.append(el('em', '', fmtMinutes(entry.minutes)));
    host.append(item);
  }
}

function renderSources(data) {
  const host = $('sources');
  host.replaceChildren();
  const sources = data.sources || {};
  const minutesOf = (entry) => Number(entry?.minutes ?? (Number(entry?.seconds) || 0) / 60);
  const web = sources.web || {};
  const phone = sources.phone || {};
  const app = sources.app || {};
  const blocks = [
    ['браузер', fmtMinutes(minutesOf(web)), `${web.listens || 0} замеров`],
    ['телефон (Subsonic)', fmtMinutes(minutesOf(phone)), `${phone.listens || 0} замеров`],
    ['приложение', fmtMinutes(minutesOf(app)), `${app.listens || 0} замеров`],
  ];
  for (const device of data.devices || []) {
    blocks.push([device.device, fmtMinutes(device.minutes), `${device.listens || 0} замеров`]);
  }
  for (const [label, value, hint] of blocks) {
    const block = el('div', 'src');
    block.append(el('small', '', label), el('b', '', value), el('small', '', hint));
    host.append(block);
  }
}

function render(data) {
  renderKpis(data);
  renderDays(data);
  renderHours(data);
  renderPeople(data);
  renderTops('artists', data.top_artists || [], (entry) =>
    entry.artist === 'без артиста' ? 'без артиста' : entry.artist,
  );
  renderTops('tracks', data.top_tracks || [], (entry) =>
    entry.artist ? `${entry.title} — ${entry.artist}` : entry.title,
  );
  renderSources(data);

  const empty = !(data.totals || {}).seconds_30;
  notice(
    empty
      ? 'данных пока нет: включи трек в вебе или доиграй трек в телефоне — замер появится здесь.'
      : '',
  );
  $('stamp').textContent = `обновлено ${fmtWhen(data.generated_at)}`;
}

/** 403/401 и Subsonic-конверт с ошибкой — это «войди», а не «сервер умер». */
function loginNotice() {
  const box = $('notice');
  box.hidden = false;
  box.className = 'notice bad';
  box.replaceChildren(
    document.createTextNode('нужен вход владельца: '),
    Object.assign(document.createElement('a'), { href: '/', textContent: 'войти в Dmu' }),
  );
}

async function load() {
  try {
    const response = await fetch('/api/admin/stats', {
      credentials: 'same-origin',
      headers: { accept: 'application/json' },
    });
    if (response.status === 401 || response.status === 403) {
      loginNotice();
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const body = await response.json();
    if (body['subsonic-response'] && body['subsonic-response'].status === 'failed') {
      loginNotice();
      return;
    }
    lastGood = body;
    lastGoodAt = new Date();
    render(body);
  } catch (error) {
    if (lastGood) {
      const at = lastGoodAt.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
      notice(`сервер не отвечает (${error.message}); на экране данные от ${at}.`);
      return;
    }
    notice(`не удалось загрузить статистику: ${error.message}`, 'bad');
  }
}

$('refresh').addEventListener('click', load);
load();
setInterval(load, REFRESH_MS);
