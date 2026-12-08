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
    setMessage(find('#remote-status'), '');
    if (snapshot === workerSnapshot) return;
    const { workers } = JSON.parse(snapshot);
    workerSnapshot = snapshot;
    section.hidden = !workers.length;
    find('#monitor-link').hidden = section.hidden;
    const accounts = workers.reduce((count, worker) => count + worker.accounts.length, 0);
    const online = workers.filter(worker => worker.state === 'Online').length;
    find('#remote-summary').textContent = online + ' of ' + workers.length + ' workers online · ' + accounts
      + (accounts === 1 ? ' account' : ' accounts');
    find('#remote-workers').replaceChildren(...workers.flatMap(worker => {
      const reports = worker.accounts.length ? worker.accounts : [null];
      return reports.map(account => {
        const row = element('tr');
        const server = element('td');
        server.append(element('strong', worker.worker), element('span', worker.last_check
          ? checkTime.format(worker.last_check * 1000) : 'No check-in yet', 'cell-note'));
        const status = element('td');
        const badge = element('span', worker.state, 'badge');
        badge.dataset.state = worker.state.toLowerCase();
        status.append(badge);
        const save = element('td', account?.state || '—');
        if (worker.state === 'Offline' && account) save.append(element('span', 'Last reported', 'cell-note'));
        const result = element('td');
        const resultBadge = element('span', account?.last_result || '—', account?.last_result ? 'badge' : '');
        if (account?.last_result) resultBadge.dataset.state = account.last_result.toLowerCase();
        result.append(resultBadge);
        const command = account?.command;
        if (command) {
          const commandLine = element('div', '', 'result-command');
          const commandBadge = element('span', command.state, 'badge');
          commandBadge.dataset.state = command.state.toLowerCase();
          commandLine.append(commandBadge, element('span', commandDescription(command), 'cell-note'));
          result.append(commandLine);
        }
        row.append(server, element('td', account?.name || '—'), status, save,
          element('td', account?.next_run ? checkTime.format(account.next_run * 1000) : '—'), result,
          remoteControls(worker, account));
        return row;
      });
    }));
  } catch {
    if (!section.hidden) setMessage(find('#remote-status'), 'Could not refresh VPS status. The dashboard will retry.', true);
  }
}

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
  const cell = element('td');
  if (!account?.key) {
    cell.append(element('span', account ? 'View only' : '—', 'cell-note'));
    return cell;
  }
  const controls = element('div', '', 'remote-actions');
  for (const [action, config] of Object.entries(remoteActions)) {
    const button = element('button', '', 'icon-button ' + (action === 'stop' ? 'danger' : 'secondary'));
    button.type = 'button';
    button.title = config.label + ' for ' + account.name + ' on ' + worker.worker;
    button.setAttribute('aria-label', button.title);
    button.disabled = worker.state !== 'Online' || ['Queued', 'Sent'].includes(account.command?.state);
    const icon = element('span', '', 'icon icon-' + config.icon);
    icon.setAttribute('aria-hidden', 'true');
    button.append(icon);
    button.addEventListener('click', () => openRemoteCommand(worker, account, action));
    controls.append(button);
  }
  cell.append(controls);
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
  find('#vps-monitor').hidden = false;
  find('#remote-summary').textContent = 'Checking workers…';
} else {
  renderAccounts();
  refreshSchedules();
  setInterval(refreshSchedules, 5000);
}
refreshWorkers();
setInterval(refreshWorkers, 5000);
