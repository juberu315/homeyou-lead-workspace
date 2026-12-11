const find = (selector) => document.querySelector(selector);
const operationForms = document.querySelectorAll('form[data-action]');
const shortLink = find('#short-link');
const dialog = find('#account-dialog');
const accountForm = find('#account-form');
const accountFilter = find('#schedule-account');
const statusFilter = find('#schedule-filter');
const accountSearch = find('#account-search');
const storageKey = 'homeyou.account-shortcuts';
const timeZone = 'America/Los_Angeles';
const pacificDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit'
});
const calendarDay = new Intl.DateTimeFormat('en-US', {
  timeZone: 'UTC', month: 'short', day: 'numeric', year: 'numeric'
});
const checkTime = new Intl.DateTimeFormat('en-US', {
  timeZone, month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short'
});

let savedAccounts = readAccounts();
let jobs = [];
let received = false;
let editing = null;
let workerSnapshot = '';
let fleet = [];
let centralPage = 'overview';
let centralActivity = null;
let historyPage = 1;
const historyPageSize = 10;
const historyFields = ['date', 'station', 'worker', 'state', 'search'];
let remoteTarget = null;

const remoteActions = {
  save: { label: 'Save to Google Sheets now', icon: 'sheet' },
  start: { label: 'Start daily saves', icon: 'start' },
  stop: { label: 'Stop daily saves', icon: 'stop' }
};

function accountCode(link) {
  return /^https:\/\/(?:homeyou\.com|www\.homeyou\.com|pro\.homeyou\.com)\/r\/([a-zA-Z0-9]+)\/?$/.exec(link.trim())?.[1];
}

function readAccounts() {
  try {
    const accounts = JSON.parse(localStorage.getItem(storageKey) || '[]');
    return accounts.filter(account => typeof account?.link === 'string' && accountCode(account.link));
  } catch {
    return [];
  }
}

function persistAccounts(accounts) {
  localStorage.setItem(storageKey, JSON.stringify(accounts));
  savedAccounts = accounts;
  renderAccounts();
  renderJobs();
}

function accountsByCode() {
  const accounts = new Map(jobs.map(({ code }) => [code, { code, link: 'https://homeyou.com/r/' + code, label: '' }]));
  for (const account of savedAccounts) {
    const code = accountCode(account.link);
    accounts.set(code, { ...account, code });
  }
  return accounts;
}

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function renderAccounts() {
  const accounts = [...accountsByCode().values()].sort((a, b) =>
    (a.label || a.code).localeCompare(b.label || b.code)
  );
  const selected = accountCode(shortLink.value);
  const search = accountSearch.value.trim().toLowerCase();
  const active = new Set(jobs.filter(isActive).map(job => job.code));
  const shown = accounts.filter(({ code, label }) => (code + ' ' + label).toLowerCase().includes(search));

  find('#account-count').textContent = accounts.length;
  renderShortcut(selected);
  find('#account-empty').textContent = shown.length ? '' : accounts.length
    ? 'No matching accounts.' : 'Add a shortcut to switch accounts quickly.';
  find('#accounts').replaceChildren(...shown.map(account => {
    const item = element('li');
    const radio = element('input', '', 'sr-only');
    radio.type = 'radio';
    radio.name = 'active-account';
    radio.value = account.code;
    radio.id = 'account-' + account.code;
    radio.checked = account.code === selected;
    const entry = element('label', '', 'account-entry');
    entry.htmlFor = radio.id;
    const label = account.label || account.code;
    const avatar = element('span', label.slice(0, 2).toUpperCase(), 'account-avatar');
    avatar.setAttribute('aria-hidden', 'true');
    const text = element('span', '', 'account-entry-text');
    text.append(element('strong', label));
    if (account.label) text.append(element('small', account.code));
    entry.append(avatar, text);
    if (active.has(account.code)) {
      entry.append(element('span', '', 'account-live'), element('span', 'Active schedule', 'sr-only'));
    }
    radio.addEventListener('change', () => selectAccount(account));
    item.append(radio, entry);
    return item;
  }));

  const currentFilter = accountFilter.value;
  accountFilter.replaceChildren(new Option('All accounts', ''), ...accounts.map(
    ({ code, label }) => new Option(label ? label + ' (' + code + ')' : code, code)
  ));
  if (accounts.some(({ code }) => code === currentFilter)) accountFilter.value = currentFilter;
}

function renderShortcut(code) {
  const button = find('#edit-account');
  const saved = savedAccounts.some(account => accountCode(account.link) === code);
  const label = saved ? 'Edit account shortcut' : 'Save account shortcut';
  button.hidden = !code;
  button.title = label;
  button.setAttribute('aria-label', label);
  button.firstElementChild.className = saved ? 'icon icon-edit' : 'icon icon-bookmark';
}

function selectAccount(account) {
  shortLink.value = account.link;
  setMessage(find('#account-status'), '');
  renderShortcut(account.code);
  const radio = document.getElementById('account-' + account.code);
  if (radio) radio.checked = true;
  accountFilter.value = account.code;
  renderJobs();
}

function openAccountDialog(prefill = false) {
  const code = prefill ? accountCode(shortLink.value) : null;
  editing = savedAccounts.find(account => accountCode(account.link) === code) || null;
  accountForm.elements.link.value = prefill ? shortLink.value : '';
  accountForm.elements.link.readOnly = Boolean(editing);
  accountForm.elements.label.value = editing?.label || '';
  find('#dialog-heading').textContent = editing ? 'Edit account' : 'Add account';
  find('#remove-account').hidden = !editing;
  find('#account-error').textContent = '';
  dialog.showModal();
  (editing ? accountForm.elements.label : accountForm.elements.link).focus();
}

find('#add-account').addEventListener('click', () => openAccountDialog());
find('#edit-account').addEventListener('click', () => openAccountDialog(true));
find('#close-dialog').addEventListener('click', () => dialog.close());
accountSearch.addEventListener('input', renderAccounts);
shortLink.addEventListener('input', renderAccounts);

accountForm.addEventListener('submit', event => {
  event.preventDefault();
  const link = accountForm.elements.link.value.trim();
  const code = accountCode(link);
  if (!code) {
    find('#account-error').textContent = 'Enter a valid HTTPS Homeyou short link.';
    return;
  }
  if (!editing && savedAccounts.some(account => accountCode(account.link) === code)) {
    find('#account-error').textContent = 'This account is already saved. Select it from the account list.';
    return;
  }
  const account = { code, link, label: accountForm.elements.label.value.trim() };
  try {
    persistAccounts([...savedAccounts.filter(item => accountCode(item.link) !== code), account]);
    dialog.close();
    selectAccount(account);
  } catch {
    find('#account-error').textContent = 'This browser could not save the account shortcut.';
  }
});

find('#remove-account').addEventListener('click', () => {
  try {
    persistAccounts(savedAccounts.filter(account => account !== editing));
    dialog.close();
    setMessage(find('#account-status'), 'Account shortcut removed. Any scheduled saves remain in the activity table.');
  } catch {
    find('#account-error').textContent = 'This browser could not remove the account shortcut.';
  }
});

function formatDay(value) {
  return calendarDay.format(new Date(value + 'T00:00:00Z'));
}

function clockTime(value) {
  return Number(value.slice(0, 2)) + ':' + value.slice(3) + ' a.m.';
}

function isActive(job) {
  return ['Scheduled', 'Running'].includes(job.status);
}

function renderJobs() {
  const accounts = accountsByCode();
  const account = accountFilter.value;
  const status = statusFilter.value;
  const filtered = jobs.filter(job => (!account || job.code === account) &&
    (!status || (status === 'active' ? isActive(job) : job.status.toLowerCase() === status || (
      status === 'failed' && job.detail.includes('Failed:')
    ))));

  find('#schedules').replaceChildren(...filtered.map(job => {
    const accountName = accounts.get(job.code)?.label;
    const time = clockTime(job.daily_time || '04:00');
    const leadDates = job.start === job.end ? formatDay(job.start) : formatDay(job.start) + ' – ' + formatDay(job.end);
    const row = element('tr');
    const accountCell = element('td');
    accountCell.append(element('strong', accountName || job.code));
    if (accountName) accountCell.append(element('span', job.code, 'cell-note'));

    const runCell = element('td', formatDay(job.run_date));
    runCell.append(element('span', job.daily_time ? time + ' daily' : time, 'cell-note'));
    const statusCell = element('td');
    const badge = element('span', job.status, 'badge');
    badge.dataset.state = job.status.toLowerCase();
    statusCell.append(badge);
    if (job.detail) statusCell.append(element('span', job.detail, 'cell-note'));

    const action = element('td');
    if (job.daily_time && isActive(job)) {
      const stop = element('button', '', 'icon-button danger');
      stop.type = 'button';
      stop.title = 'Stop daily saves for ' + (accountName || job.code) + ' at ' + time;
      stop.setAttribute('aria-label', stop.title);
      const icon = element('span', '', 'icon icon-stop');
      icon.setAttribute('aria-hidden', 'true');
      stop.append(icon);
      stop.addEventListener('click', () => stopSchedule(job.id, stop));
      action.append(stop);
    }
    row.append(accountCell, runCell, element('td', leadDates), statusCell, action);
    return row;
  }));

  find('#schedule-status').textContent = filtered.length ? '' : jobs.length
    ? 'No schedules match these filters.' : received ? 'No scheduled saves yet.' : 'Loading schedules…';
}

accountFilter.addEventListener('change', renderJobs);
statusFilter.addEventListener('change', renderJobs);

function renderWorker(lastCheck) {
  const activeDaily = jobs.filter(job => job.daily_time && isActive(job));
  const next = [...activeDaily].reverse().find(job => job.status === 'Scheduled');
  find('#active-count').textContent = activeDaily.length;
  find('#next-run').textContent = next
    ? 'Next run ' + formatDay(next.run_date) + ' · ' + clockTime(next.daily_time) + ' PT'
    : activeDaily.length ? 'A daily save is in progress' : 'No daily saves scheduled';

  const now = Date.now() / 1000;
  const running = jobs.find(job => job.status === 'Running' && now - job.claimed < 3600);
  const ready = lastCheck && now - lastCheck < 180;
  find('#worker-dot').dataset.state = running ? 'running' : ready ? 'ready' : 'waiting';
  find('#worker-state').textContent = running ? 'Running ' + running.code
    : ready ? 'Ready' : lastCheck ? 'Check-in overdue' : 'Waiting for first check-in';
  find('#worker-detail').textContent = running ? 'Started ' + checkTime.format(running.claimed * 1000)
    : lastCheck ? 'Last checked ' + checkTime.format(lastCheck * 1000) : 'Windows background worker';
}

async function refreshSchedules() {
  try {
    const response = await fetch('/api/schedules');
    if (!response.ok) throw new Error();
    const update = await response.json();
    const changed = !received || JSON.stringify(jobs) !== JSON.stringify(update.jobs);
    jobs = update.jobs;
    received = true;
    if (changed) {
      renderAccounts();
      renderJobs();
    }
    renderWorker(update.last_check);
  } catch {
    find('#worker-dot').dataset.state = 'waiting';
    find('#worker-state').textContent = 'Status unavailable';
    find('#worker-detail').textContent = 'The dashboard will retry automatically.';
    if (!received) find('#schedule-status').textContent = 'Could not load schedules.';
  }
}

async function refreshWorkers() {
  const section = find('#vps-monitor');
  try {
    const response = await fetch('/api/workers');
    if (!response.ok) throw new Error();
    const snapshot = await response.text();
    const recovering = find('#remote-status').classList.contains('error');
    setMessage(find('#remote-status'), '');
    if (snapshot === workerSnapshot && !recovering) return;
    const { workers } = JSON.parse(snapshot);
    workerSnapshot = snapshot;
    fleet = workers;
    const stationFilter = find('#remote-station-filter');
    const selectedStation = stationFilter.value;
    const stations = [...new Set(workers.map(worker => worker.station).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    stationFilter.replaceChildren(new Option('All stations', ''), ...stations.map(station => new Option(station, station)));
    if (stations.includes(selectedStation)) stationFilter.value = selectedStation;
    const central = document.body.dataset.mode === 'central';
    section.hidden = central ? centralPage !== 'overview' : !workers.length;
    find('#monitor-link').hidden = central || section.hidden;
    find('#remote-total').textContent = workers.length;
    for (const state of ['Online', 'Waiting', 'Offline']) {
      find('#remote-' + state.toLowerCase()).textContent = workers.filter(worker => worker.state === state).length;
    }
    find('#remote-scheduled').textContent = workers.flatMap(worker => worker.accounts).filter(hasSchedule).length;
    renderFleet();
    if (centralPage === 'analytics' && centralActivity) renderAnalytics();
    if (centralPage === 'history' && centralActivity) renderHistory();
  } catch {
    if (!section.hidden) {
      setMessage(find('#remote-status'), 'Connection lost. Showing the last known status. Controls will return after the next successful refresh.', true);
      renderFleet();
    }
  }
}

const analyticsFields = ['commands', 'completed', 'issues', 'leads_added'];
const shortAnalyticsDate = new Intl.DateTimeFormat('en-US', {month: 'short', day: 'numeric', timeZone: 'UTC'});
const analyticsNumber = new Intl.NumberFormat('en-US');

function analyticsCounts(records) {
  return Object.fromEntries(analyticsFields.map(key => [key, records.reduce((sum, record) => sum + record[key], 0)]));
}

function analyticsGroups(records, key) {
  const groups = new Map();
  for (const record of records) {
    const name = key(record);
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(record);
  }
  return [...groups].map(([name, group]) => ({name, ...analyticsCounts(group)}))
    .sort((a, b) => b.commands - a.commands || a.name.localeCompare(b.name));
}

function analyticsSelection() {
  const count = Number(find('#analytics-range').value);
  const days = Array.from({length: count}, (_, index) => {
    const day = new Date(centralActivity.today + 'T00:00:00Z');
    day.setUTCDate(day.getUTCDate() - count + index + 1);
    return day.toISOString().slice(0, 10);
  });
  return {days, records: centralActivity.daily.filter(record => record.day >= days[0] && record.day <= days.at(-1))};
}

function renderAnalytics() {
  const { days, records } = analyticsSelection();
  const totals = analyticsCounts(records);
  const percentage = (amount) => totals.commands ? (100 * amount / totals.commands).toFixed(1) + '%' : '—';
  const figures = [
    ['Commands requested', totals.commands, '▤'],
    ['Completed', totals.completed, '✓'],
    ['Need attention', totals.issues, '!'],
    ['Completion rate', percentage(totals.completed), '◷'],
    ['Leads added', totals.leads_added, '▦'],
  ];
  find('#analytics-metrics').replaceChildren(...figures.map(([label, total, symbol]) => {
    const card = element('div', '', 'card history-metric');
    const icon = element('span', symbol, 'metric-symbol');
    icon.setAttribute('aria-hidden', 'true');
    card.append(icon, element('span', label), element('strong', typeof total === 'number' ? analyticsNumber.format(total) : total));
    return card;
  }));
  find('#analytics-export').disabled = !records.length;
  const outcomes = [
    ['Completed', totals.completed, 'completed'],
    ['Awaiting a result', totals.commands - totals.completed - totals.issues, 'queued'],
    ['Need attention', totals.issues, 'failed'],
  ];
  find('#analytics-outcomes').replaceChildren(...outcomes.map(([label, count, state]) => {
    const item = element('li');
    const marker = element('span', '', 'outcome-marker');
    marker.dataset.state = state;
    marker.setAttribute('aria-hidden', 'true');
    item.append(marker, element('span', label), element('strong', analyticsNumber.format(count)), element('small', percentage(count)));
    return item;
  }));
  find('#analytics-ring-total').textContent = analyticsNumber.format(totals.commands);
  const ring = find('#analytics-ring');
  ring.style.setProperty('--completed', totals.commands ? percentage(totals.completed) : '0%');
  ring.style.setProperty('--issues-end', totals.commands ? percentage(totals.completed + totals.issues) : '0%');
  ring.classList.toggle('empty-ring', !totals.commands);

  const byDay = new Map(analyticsGroups(records, record => record.day).map(group => [group.name, group]));
  const max = Math.max(1, ...Array.from(byDay.values(), group => group.commands));
  const chart = find('#analytics-days');
  chart.style.setProperty('--day-count', days.length);
  chart.replaceChildren(...(records.length ? days.map(day => {
    const { commands = 0, completed = 0 } = byDay.get(day) || {};
    const label = shortAnalyticsDate.format(new Date(day + 'T00:00:00Z'));
    const item = element('li');
    item.setAttribute('aria-label', `${label}: ${commands} requested, ${completed} completed`);
    const bars = element('span', '', 'analytics-day-bars');
    bars.setAttribute('aria-hidden', 'true');
    bars.title = `${label} · ${commands} requested · ${completed} completed`;
    for (const count of [commands, completed]) {
      const bar = element('span');
      bar.style.height = (100 * count / max) + '%';
      bars.append(bar);
    }
    item.append(bars, element('small', label));
    return item;
  }) : [element('li', 'No commands in this date range.', 'analytics-empty')]));

  const stations = new Map(fleet.map(worker => [worker.worker, worker.station || 'Unassigned']));
  const grouped = analyticsGroups(records, record => stations.get(record.worker) || 'Unassigned');
  find('#analytics-stations').replaceChildren(...(grouped.length ? grouped.map(station => {
    const item = element('li');
    const bar = element('span', '', 'analytics-bar');
    const fill = element('span');
    fill.style.width = percentage(station.commands);
    bar.setAttribute('aria-hidden', 'true');
    bar.append(fill);
    item.append(element('span', station.name), bar, element('strong', analyticsNumber.format(station.commands)));
    return item;
  }) : [element('li', 'No station activity in this date range.', 'analytics-empty')]));

  const workers = analyticsGroups(records, record => record.worker);
  const rows = workers.map(worker => {
    const row = element('tr');
    row.append(element('th', worker.name), ...analyticsFields.map(key => element('td', analyticsNumber.format(worker[key]))));
    row.firstElementChild.scope = 'row';
    return row;
  });
  if (!rows.length) {
    const row = element('tr');
    const cell = element('td', 'No worker activity in this date range.');
    cell.colSpan = 5;
    row.append(cell);
    rows.push(row);
  }
  find('#analytics-workers').replaceChildren(...rows);
}

function exportAnalytics() {
  const { records } = analyticsSelection();
  const rows = [['Pacific date', 'Worker', 'Commands requested', 'Completed', 'Need attention', 'Leads added']];
  for (const record of [...records].sort((a, b) => a.day.localeCompare(b.day) || a.worker.localeCompare(b.worker))) {
    rows.push([record.day, record.worker, ...analyticsFields.map(key => record[key])]);
  }
  downloadCsv(rows, 'homeyou-command-analytics.csv');
}

function historyRecords() {
  const [days, station, worker, state, query] = historyFields.map(field => find('#history-' + field).value);
  const search = query.trim().toLowerCase();
  const firstDay = new Date(pacificDate.format(new Date()) + 'T00:00:00Z');
  if (days) firstDay.setUTCDate(firstDay.getUTCDate() - Number(days) + 1);
  const since = days ? firstDay.toISOString().slice(0, 10) : '';
  const stations = new Map(fleet.map(item => [item.worker, item.station || '']));
  return centralActivity.history.map(command => ({...command, station: stations.get(command.worker) || ''})).filter(command =>
    (!station || command.station === station) && (!worker || command.worker === worker) &&
    (!state || command.state === state) && (!since || pacificDate.format(new Date(command.created * 1000)) >= since) &&
    [command.worker, command.account, command.station, remoteActions[command.action].label].join(' ').toLowerCase().includes(search)
  );
}

function historyOptions(selector, label, values) {
  const select = find(selector);
  const current = select.value;
  const choices = [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b));
  if (choices.join('\n') === [...select.options].slice(1).map(option => option.value).join('\n')) return;
  select.replaceChildren(new Option(label, ''), ...choices.map(value => new Option(value, value)));
  if (choices.includes(current)) select.value = current;
}

function historyDetails(command) {
  const params = command.params;
  if (command.action === 'save' && params?.start && params?.end) {
    return params.start === params.end ? formatDay(params.start) : formatDay(params.start) + ' – ' + formatDay(params.end);
  }
  if (command.action === 'start' && params?.time) return 'Daily at ' + clockTime(params.time) + ' PT';
  return '';
}

function renderHistory() {
  if (!centralActivity) return;
  const list = find('#command-history');
  historyOptions('#history-station', 'All stations', fleet.map(worker => worker.station));
  historyOptions('#history-worker', 'All workers', centralActivity.history.map(command => command.worker));
  const totals = centralActivity.totals;
  const metrics = [['Commands', totals.commands, '▤'], ['Completed', totals.completed, '✓'],
    ['Need attention', totals.issues, '!'], ['Leads added', totals.leads_added, '▦']];
  find('#history-metrics').replaceChildren(...metrics.map(([label, total, symbol]) => {
    const card = element('div', '', 'card history-metric');
    const icon = element('span', symbol, 'metric-symbol');
    icon.setAttribute('aria-hidden', 'true');
    card.append(icon, element('span', label), element('strong', String(total)));
    return card;
  }));
  const records = historyRecords();
  const pages = Math.ceil(records.length / historyPageSize) || 1;
  historyPage = Math.min(historyPage, pages);
  const start = (historyPage - 1) * historyPageSize;
  const visible = records.slice(start, start + historyPageSize);
  find('#history-clear').hidden = !historyFields.some(field => find('#history-' + field).value);
  find('#history-count').textContent = records.length ? `Showing ${start + 1}–${start + visible.length} of ${records.length} commands` : '0 commands shown';
  find('#history-page-number').textContent = `${historyPage} / ${pages}`;
  find('#history-prev').disabled = historyPage === 1;
  find('#history-next').disabled = historyPage === pages;
  find('#history-export').disabled = !records.length;
  list.replaceChildren(...visible.map(command => {
    const row = element('tr');
    const requested = element('td');
    const time = element('time', checkTime.format(command.created * 1000));
    time.dateTime = new Date(command.created * 1000).toISOString();
    requested.append(time);
    const target = element('td');
    target.append(element('strong', remoteActions[command.action].label), element('small', command.account));
    const details = historyDetails(command);
    if (details) target.append(element('small', details));
    const state = element('td');
    state.append(statusBadge(command.state));
    row.append(requested, target, element('td', command.station || '—'), element('td', command.worker), state,
      element('td', String(command.result?.added ?? '—')), element('td', command.result ? commandDescription(command) : '—'));
    return row;
  }));
  if (!records.length) {
    const row = element('tr');
    const empty = element('td', centralActivity.history.length ? 'No commands match these filters.' : 'No dashboard commands recorded yet.', 'fleet-empty');
    empty.colSpan = find('.history-table thead tr').cells.length;
    row.append(empty);
    list.append(row);
  }
}

function exportHistory() {
  const rows = [['Requested (PT)', 'Command', 'Account', 'Schedule or lead dates', 'Station', 'Worker', 'Status', 'Leads added', 'Result']];
  for (const command of historyRecords()) {
    rows.push([checkTime.format(command.created * 1000), remoteActions[command.action].label, command.account,
      historyDetails(command), command.station, command.worker, command.state, command.result?.added ?? '',
      command.result ? commandDescription(command) : '']);
  }
  downloadCsv(rows, 'homeyou-command-history.csv');
}

function downloadCsv(rows, filename) {
  const csv = rows.map(row => row.map(value => {
    const text = String(value);
    const safe = /^[\s]*[=+@-]/.test(text) || /^[\t\r\n]/.test(text) ? "'" + text : text;
    return '"' + safe.replaceAll('"', '""') + '"';
  }).join(',')).join('\r\n');
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv], {type: 'text/csv;charset=utf-8'}));
  const link = element('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function refreshActivity() {
  const page = centralPage;
  if (page === 'overview') return;
  const feedback = find('#' + page + '-feedback');
  try {
    const response = await fetch('/api/worker-activity');
    if (!response.ok) throw new Error();
    centralActivity = await response.json();
    if (!centralActivity) throw new Error();
    setMessage(feedback, '');
    if (centralPage === 'analytics') renderAnalytics();
    if (centralPage === 'history') renderHistory();
  } catch {
    setMessage(feedback, 'Could not load command records. The dashboard will retry.', true);
  }
}

function showCentralPage() {
  const page = location.hash.slice(1);
  centralPage = ['analytics', 'history'].includes(page) ? page : 'overview';
  find('#workspace-title').textContent = {overview: 'VPS workers', analytics: 'Analytics', history: 'History'}[centralPage];
  find('#workspace-description').textContent = {
    overview: 'Monitor your workers and manage Homeyou saves.',
    analytics: 'Review worker health and command activity.',
    history: 'Find recent commands and review their results.'
  }[centralPage];
  document.querySelectorAll('#central-pages a').forEach(link => {
    if (link.dataset.page === centralPage) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  find('#vps-monitor').hidden = centralPage !== 'overview';
  find('#analytics-page').hidden = centralPage !== 'analytics';
  find('#history-page').hidden = centralPage !== 'history';
  if (centralPage !== 'overview') {
    if (!centralActivity) setMessage(find('#' + centralPage + '-feedback'), 'Loading command records…');
    refreshActivity();
  }
}

function needsAttention(worker) {
  return worker.state === 'Offline' || worker.accounts.some(account =>
    account.last_result === 'Failed' || ['Failed', 'Expired', 'Unconfirmed'].includes(account.command?.state)
  );
}

function statusBadge(state) {
  const badge = element('span', state, 'badge');
  badge.dataset.state = state.toLowerCase();
  return badge;
}

function hasSchedule(account) {
  return account?.next_run != null || ['Scheduled', 'Running'].includes(account?.state);
}

function renderFleet() {
  const filter = find('#remote-filter').value;
  const station = find('#remote-station-filter').value;
  const scheduleFilter = find('#remote-schedule-filter').value;
  const query = find('#remote-search').value.trim().toLowerCase();
  const workers = fleet.filter(worker =>
    (!filter || (filter === 'attention' ? needsAttention(worker) : worker.state === filter)) &&
    (!station || worker.station === station) &&
    [worker.worker, worker.address, worker.station, ...worker.accounts.map(account => account.name)]
      .some(value => value?.toLowerCase().includes(query))
  ).sort((a, b) => Number(needsAttention(b)) - Number(needsAttention(a)));
  const rows = workers.flatMap(worker => (worker.accounts.length ? worker.accounts : [null])
    .filter(account => !scheduleFilter || (hasSchedule(account) ? 'scheduled' : 'unscheduled') === scheduleFilter)
    .map(account => renderFleetAccount(worker, account)));
  find('#remote-summary').textContent = rows.length + (rows.length === 1 ? ' row' : ' rows') + ' · Refreshes every 5 seconds';
  const list = find('#remote-workers');
  if (!rows.length) {
    const empty = element('td', fleet.length ? 'No workers match these filters.' : 'No workers are registered.', 'fleet-empty');
    empty.colSpan = find('.fleet-table thead tr').cells.length;
    const row = element('tr');
    row.append(empty);
    rows.push(row);
  }
  list.replaceChildren(...rows);
}

function renderFleetAccount(worker, account) {
  const row = element('tr', '', 'fleet-worker');
  row.dataset.state = worker.state.toLowerCase();
  const identity = element('th');
  identity.scope = 'row';
  identity.append(element('strong', worker.worker));
  if (worker.address) identity.append(element('small', worker.address));
  const status = element('td');
  const check = worker.last_check ? checkTime.format(worker.last_check * 1000) : 'No check-in yet';
  status.append(statusBadge(worker.state), element('small', check));
  const schedule = element('td');
  if (account) schedule.append(statusBadge(account.state));
  else schedule.textContent = '—';
  const result = element('td');
  if (account?.last_result) result.append(statusBadge(account.last_result));
  else result.textContent = '—';
  const command = element('td');
  if (account?.command) command.append(statusBadge(account.command.state), element('small', commandDescription(account.command)));
  else command.textContent = '—';
  row.append(identity, element('td', worker.station || '—', 'fleet-station'), element('td', account?.name || '—'), status, schedule,
    element('td', account?.next_run ? checkTime.format(account.next_run * 1000) : '—'),
    result, command, remoteControls(worker, account));
  return row;
}

find('#remote-search').addEventListener('input', renderFleet);
find('#remote-filter').addEventListener('change', renderFleet);
find('#remote-station-filter').addEventListener('change', renderFleet);
find('#remote-schedule-filter').addEventListener('change', renderFleet);

function commandDescription(command) {
  const action = remoteActions[command.action].label;
  const result = command.result;
  if (!result) return action;
  if (result.outcome === 'saved') return result.added + ' added · ' + result.existing + ' already saved';
  if (result.outcome === 'started') return 'First run ' + formatDay(result.run_date);
  if (result.outcome === 'already_scheduled') return 'Daily saves are already active';
  if (result.outcome === 'unknown_account') return 'Account is no longer available on this VPS';
  return result.outcome === 'stopped' ? 'Daily saves stopped' : action + ' could not be completed';
}

function remoteControls(worker, account) {
  const cell = element('td', '', 'fleet-controls');
  if (!account?.key) {
    cell.append(element('span', account ? 'View only' : '—', 'cell-note'));
    return cell;
  }
  const controls = element('div', '', 'remote-actions');
  const reason = find('#remote-status').classList.contains('error') ? 'Status unavailable'
    : worker.state !== 'Online' ? 'Worker is not online'
      : ['Queued', 'Sent'].includes(account.command?.state) ? 'Command in progress' : '';
  for (const [action, config] of Object.entries(remoteActions)) {
    const button = element('button', '', 'icon-button ' + (action === 'stop' ? 'danger' : 'secondary'));
    button.type = 'button';
    button.title = config.label + ' for ' + account.name + ' on ' + worker.worker;
    button.setAttribute('aria-label', button.title);
    button.disabled = Boolean(reason);
    const icon = element('span', '', 'icon icon-' + config.icon);
    icon.setAttribute('aria-hidden', 'true');
    button.append(icon);
    button.addEventListener('click', () => openRemoteCommand(worker, account, action));
    controls.append(button);
  }
  cell.append(controls);
  if (reason) cell.append(element('small', reason));
  return cell;
}

function openRemoteCommand(worker, account, action) {
  remoteTarget = { worker: worker.worker, account: account.key, action };
  const remoteForm = find('#remote-form');
  remoteForm.reset();
  const yesterday = new Date(pacificDate.format(new Date()) + 'T00:00:00Z');
  yesterday.setUTCDate(yesterday.getUTCDate() - 1);
  remoteForm.elements.start.value = remoteForm.elements.end.value = yesterday.toISOString().slice(0, 10);
  find('#remote-heading').textContent = remoteActions[action].label;
  const submit = find('#remote-submit');
  submit.setAttribute('aria-label', remoteActions[action].label);
  submit.title = remoteActions[action].label;
  submit.firstElementChild.className = 'icon icon-' + remoteActions[action].icon;
  submit.classList.toggle('danger', action === 'stop');
  submit.classList.toggle('primary', action !== 'stop');
  find('#remote-target').textContent = account.name + ' · ' + worker.worker;
  find('#remote-dates').hidden = action !== 'save';
  remoteForm.elements.start.disabled = remoteForm.elements.end.disabled = action !== 'save';
  find('#remote-time').hidden = remoteForm.elements.time.disabled = action !== 'start';
  find('#remote-stop-note').hidden = action !== 'stop';
  setMessage(find('#remote-error'), '');
  find('#remote-dialog').showModal();
}

find('#close-remote').addEventListener('click', () => find('#remote-dialog').close());
find('#remote-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = find('#remote-submit');
  if (button.disabled) return;
  button.disabled = true;
  try {
    const params = Object.fromEntries(new FormData(event.currentTarget));
    await post('worker-command', { ...remoteTarget, ...params });
    find('#remote-dialog').close();
    await refreshWorkers();
  } catch (error) {
    setMessage(find('#remote-error'), error.message, true);
  } finally {
    button.disabled = false;
  }
});

function setMessage(target, message, error = false) {
  target.classList.toggle('error', error);
  target.textContent = message;
  return target;
}

async function post(action, values) {
  const response = await fetch('/api/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(values)
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || 'The request could not be completed.');
  }
  return response;
}

async function stopSchedule(id, button) {
  button.disabled = true;
  try {
    await post('stop', { id });
    setMessage(find('#activity-status'), 'Daily saves stopped. A save already in progress may finish.');
    await refreshSchedules();
  } catch (error) {
    setMessage(find('#activity-status'), error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function runOperation(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const action = form.dataset.action;
  const status = form.querySelector('[role="status"]');
  const button = form.querySelector('button[type="submit"]');
  if (button.disabled) return;
  const values = Object.fromEntries(new FormData(form));
  values.short_link = shortLink.value.trim();
  const code = accountCode(values.short_link);
  if (!code) {
    setMessage(status, 'Enter a valid HTTPS Homeyou short link.', true);
    shortLink.focus();
    return;
  }
  if (action !== 'schedule' && values.start > values.end) {
    setMessage(status, 'The start date must be on or before the end date.', true);
    return;
  }

  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  const progress = { save: 'Saving leads', export: 'Preparing CSV', schedule: 'Starting daily saves' };
  setMessage(status, progress[action] + ' for ' + code + '…');
  try {
    const response = await post(action, values);
    if (action === 'schedule') {
      const result = await response.json();
      setMessage(status, code + ' starts ' + formatDay(result.run_date) + ' at ' + clockTime(values.daily_time) + ' Pacific.');
      await refreshSchedules();
    } else if (action === 'save') {
      const result = await response.json();
      const tab = element('a', result.tab);
      tab.href = result.url;
      tab.target = '_blank';
      tab.rel = 'noopener';
      setMessage(status, 'Added ' + result.added + ' · Already saved ' + result.existing + ' · Open tab ').append(tab);
    } else {
      const url = URL.createObjectURL(await response.blob());
      const filename = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/);
      const download = element('a');
      download.href = url;
      download.download = filename?.[1] || 'homeyou-leads.csv';
      document.body.append(download);
      download.click();
      download.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      setMessage(status, 'CSV download started for ' + code + '.');
    }
  } catch (error) {
    setMessage(status, code + ' · ' + error.message, true);
  } finally {
    button.disabled = false;
    button.removeAttribute('aria-busy');
  }
}

const today = pacificDate.format(new Date());
const twoDaysAgo = new Date(today + 'T00:00:00Z');
twoDaysAgo.setUTCDate(twoDaysAgo.getUTCDate() - 2);
for (const form of operationForms) {
  if (form.elements.start) {
    form.elements.start.value = twoDaysAgo.toISOString().slice(0, 10);
    form.elements.end.value = today;
  }
  form.addEventListener('submit', runOperation);
}
if (document.body.dataset.mode === 'central') {
  document.title = 'Central Lead Workspace · Homeyou';
  find('#workspace-title').textContent = 'Central lead workspace';
  find('#workspace-description').textContent = 'Monitor your VPS workers and manage account saves from one dashboard.';
  find('#central-pages').hidden = false;
  find('#remote-summary').textContent = 'Checking workers…';
  const resetHistoryPage = () => { historyPage = 1; renderHistory(); };
  for (const field of historyFields) {
    find('#history-' + field).addEventListener(field === 'search' ? 'input' : 'change', resetHistoryPage);
  }
  find('#history-clear').addEventListener('click', () => {
    for (const field of historyFields) find('#history-' + field).value = '';
    resetHistoryPage();
    find('#history-search').focus();
  });
  find('#history-prev').addEventListener('click', () => { historyPage--; renderHistory(); });
  find('#history-next').addEventListener('click', () => { historyPage++; renderHistory(); });
  find('#history-export').addEventListener('click', exportHistory);
  find('#analytics-range').addEventListener('change', () => { if (centralActivity) renderAnalytics(); });
  find('#analytics-export').addEventListener('click', exportAnalytics);
  window.addEventListener('hashchange', showCentralPage);
  showCentralPage();
  setInterval(refreshActivity, 5000);
} else {
  renderAccounts();
  refreshSchedules();
  setInterval(refreshSchedules, 5000);
}
refreshWorkers();
setInterval(refreshWorkers, 5000);
