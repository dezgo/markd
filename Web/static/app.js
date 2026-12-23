'use strict';

const VERSION = '__APP_VERSION__';

let todos = [];
let filter = 'active';
let editingId = null;
let showUpcoming = false;
let formMode = 'someday';  // 'someday' | 'schedule'
const TODAY_GROUPS = new Set(['Overdue', 'Today', 'Ready']);
// The "ready when you are" list starts folded away: past-date flexible tasks
// are there when wanted, not a pile on the screen.
const READY_OPEN_KEY = 'markd_ready_open';
let readyOpen = localStorage.getItem(READY_OPEN_KEY) === '1';
const ROUTINES_OPEN_KEY = 'markd_routines_open';
let routinesOpen = localStorage.getItem(ROUTINES_OPEN_KEY) === '1';

const list = document.getElementById('todo-list');
const emptyMsg = document.getElementById('empty-msg');
const addForm = document.getElementById('add-form');
const newTitle = document.getElementById('new-title');
const newDue = document.getElementById('new-due');
const newDueTime = document.getElementById('new-due-time');
const newDueWrap = document.getElementById('new-due-wrap');
const newNotes = document.getElementById('new-notes');
const newRecurInterval = document.getElementById('new-recur-interval');
const newRecurUnit = document.getElementById('new-recur-unit');
const newDayToggles = document.getElementById('new-day-toggles');
const newDayTogglesWrap = document.getElementById('new-day-toggles-wrap');
const recurIntervalRow = document.getElementById('recur-interval-row');
const monthlyWeekdaySelect = document.getElementById('monthly-weekday-select');
const monthlyWeekdayWrap = document.getElementById('monthly-weekday-wrap');
const scheduleSection = document.getElementById('schedule-section');
const formSheet = document.getElementById('todo-form-sheet');
const formSheetTitle = document.getElementById('form-sheet-title');
const formCancelBtn = document.getElementById('form-cancel-btn');
const formDeleteBtn = document.getElementById('form-delete-btn');
const formDuplicateBtn = document.getElementById('form-duplicate-btn');
const formStartBtn = document.getElementById('form-start-btn');
const formSkipBtn = document.getElementById('form-skip-btn');
const fab = document.getElementById('fab');
const newSuggestCategory = document.getElementById('new-suggest-category');
const newEstimate = document.getElementById('new-estimate');
const newDeadline = document.getElementById('new-deadline');
const newRoutine = document.getElementById('new-routine');
const newSpace = document.getElementById('new-space');

// Home / Work. Nobody sees it until they have a confirmed work address or a
// work task, so an account with one side to its life stays as simple as it was.
const SPACE_KEY = 'markd_space';
const SPACE_LABELS = { home: 'Home', work: 'Work' };
const spaceSwitch = document.getElementById('space-switch');
const hasWorkAddress = 'hasWork' in document.body.dataset;
let space = localStorage.getItem(SPACE_KEY) || 'all';
if (!['all', 'home', 'work'].includes(space)) space = 'all';
let showWaiting = false;

const spacesOn = () => hasWorkAddress || todos.some(t => t.space === 'work');
// The switch may be hidden again (work address removed): then show everything.
const activeSpace = () => (spacesOn() ? space : 'all');

function setSpace(value) {
  space = value;
  localStorage.setItem(SPACE_KEY, value);
  render();
}
function renderSpaceSwitch() {
  spaceSwitch.hidden = !spacesOn();
  spaceSwitch.querySelectorAll('.space-btn').forEach(b => {
    const on = b.dataset.space === activeSpace();
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-checked', String(on));
  });
}
spaceSwitch.querySelectorAll('.space-btn').forEach(b =>
  b.addEventListener('click', () => setSpace(b.dataset.space)));

// An email follow-up is out of sight until it comes back: that's its point.
// Once its time has passed it shows, so a failed send can't hide it for good.
function isWaiting(t) {
  return t.followup && !t.done && dueDateTime(t) > new Date();
}

// A suggested task needs an estimate to know whether it fits the time.
function syncSuggestControls() {
  if (newSuggestCategory.value && !newEstimate.value) newEstimate.value = '15';
}
newSuggestCategory.addEventListener('change', syncSuggestControls);

// A routine is optional and a deadline isn't, so a todo is never both.
newRoutine.addEventListener('change', () => { if (newRoutine.checked) newDeadline.checked = false; });
newDeadline.addEventListener('change', () => { if (newDeadline.checked) newRoutine.checked = false; });

function setFormMode(mode) {
  formMode = mode;
  document.querySelectorAll('.mode-btn').forEach(b => {
    const on = b.dataset.mode === mode;
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-checked', String(on));
  });
  scheduleSection.hidden = mode !== 'schedule';
}
document.querySelectorAll('.mode-btn').forEach(b => {
  b.addEventListener('click', () => setFormMode(b.dataset.mode));
});

function autoExpandNotes() {
  newNotes.style.height = 'auto';
  newNotes.style.height = newNotes.scrollHeight + 'px';
}
newNotes.addEventListener('input', autoExpandNotes);

const logoutLink = document.getElementById('logout-link');
if (logoutLink) {
  logoutLink.addEventListener('click', e => {
    if (!window.confirm('Sign out of Markd?')) e.preventDefault();
  });
}

const DAY_LABELS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

function formatRecurrence(todo) {
  const unit = todo.recurrence_unit;
  if (!unit) return null;
  if (unit === 'monthly-lastday') return '↻ last day of month';
  if (unit === 'monthly-last' || unit === 'monthly-2last') {
    const day = DAY_LABELS[+((todo.recurrence_days || '0').split(',')[0])];
    const which = unit === 'monthly-last' ? 'last' : '2nd-last';
    return `↻ ${which} ${day} of month`;
  }
  if (unit === 'weeks' && todo.recurrence_days) {
    const labels = todo.recurrence_days.split(',').map(d => DAY_LABELS[+d]);
    return `↻ ${labels.join(', ')}`;
  }
  if (!todo.recurrence_interval) return null;
  return `↻ every ${todo.recurrence_interval} ${unit}`;
}

// "last done 4 days ago" on a repeat, so a chore that's come round early shows it.
function formatLastDone(iso) {
  if (!iso) return null;
  const then = new Date(iso);
  const day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((day(new Date()) - day(then)) / 86400000);
  if (days <= 0) return 'last done today';
  if (days === 1) return 'last done yesterday';
  if (days < 14) return `last done ${days} days ago`;
  return `last done ${then.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}`;
}

// Day-toggle helpers
function getSelectedDays(container) {
  return [...container.querySelectorAll('.day-toggle.is-on')]
    .map(b => +b.dataset.day).sort((a, b) => a - b);
}
function setSelectedDays(container, daysCsv) {
  const set = new Set((daysCsv || '').split(',').filter(d => d !== '').map(Number));
  container.querySelectorAll('.day-toggle').forEach(b => {
    b.classList.toggle('is-on', set.has(+b.dataset.day));
  });
}
function wireDayToggles(container) {
  container.querySelectorAll('.day-toggle').forEach(b => {
    b.addEventListener('click', () => {
      b.classList.toggle('is-on');
      syncRecurControls();
    });
  });
}
wireDayToggles(newDayToggles);

// Units that pair with an "every N" count. '' (never) and the monthly rules
// carry their own control, or need none.
const UNITS_WITH_INTERVAL = new Set(['days', 'weeks', 'months', 'years']);

function syncRecurControls() {
  const unit = newRecurUnit.value;
  const isMonthlyWeekday = unit === 'monthly-last' || unit === 'monthly-2last';
  // Weekly repeats offer the day picker; ticking any day makes the schedule
  // fully determined, so "every N" stops applying and gets out of the way
  // rather than sitting there implying an interval the server will discard.
  const isWeekly = unit === 'weeks';
  const hasDays = getSelectedDays(newDayToggles).length > 0;
  const takesInterval = UNITS_WITH_INTERVAL.has(unit) && !(isWeekly && hasDays);

  // "Last day of month" already says which day, so a date picker is only a
  // way to contradict it. The value stays (see dueDateForPayload) so editing
  // next month's instance doesn't pull it back to this month.
  newDueWrap.hidden = unit === 'monthly-lastday';
  newDayTogglesWrap.hidden = !isWeekly;
  // Only a repeat can roll over to a next one.
  document.getElementById('new-routine-wrap').hidden = !unit;
  monthlyWeekdayWrap.hidden = !isMonthlyWeekday;
  const intervalInput = recurIntervalRow.querySelector('#new-recur-interval');
  const intervalLabel = recurIntervalRow.querySelector('.form-row-label');
  intervalInput.hidden = !takesInterval;
  intervalLabel.hidden = !takesInterval;
  newRecurUnit.setCustomValidity('');
  monthlyWeekdaySelect.setCustomValidity('');
}
newRecurUnit.addEventListener('change', syncRecurControls);
monthlyWeekdaySelect.addEventListener('change', () => monthlyWeekdaySelect.setCustomValidity(''));
syncRecurControls();

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  if (res.status === 204) return null;
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(body?.error || res.statusText);
  return body;
}

async function load() {
  const fresh = await api('/todos');
  if (JSON.stringify(fresh) === JSON.stringify(todos)) return;
  todos = fresh;
  render();
}

function isDueByEndOfToday(todo) {
  if (!todo.due_date) return false;
  const endOfToday = new Date();
  endOfToday.setHours(23, 59, 59, 999);
  const [y, m, d] = todo.due_date.split('-').map(Number);
  let due;
  if (todo.due_time) {
    const [h, mn] = todo.due_time.split(':').map(Number);
    due = new Date(Date.UTC(y, m - 1, d, h, mn));
  } else {
    due = new Date(y, m - 1, d);
  }
  return due <= endOfToday;
}

function dueDateTime(t) {
  if (!t.due_date) return null;
  const [y, m, d] = t.due_date.split('-').map(Number);
  if (t.due_time) {
    const [h, mn] = t.due_time.split(':').map(Number);
    return new Date(Date.UTC(y, m - 1, d, h, mn));  // stored UTC
  }
  return new Date(y, m - 1, d);
}

function compareByDue(a, b) {
  const da = dueDateTime(a), db = dueDateTime(b);
  if (!da && !db) return 0;
  if (!da) return 1;   // undated tasks sink
  if (!db) return -1;
  return da - db;
}

function isSomeday(t) {
  return !t.due_date && !t.due_time && !t.recurrence_interval && !t.recurrence_days;
}

function filtered() {
  const inSpace = activeSpace() === 'all' ? todos : todos.filter(t => t.space === activeSpace());
  if (filter === 'done') return inSpace.filter(t => t.done);
  if (filter === 'someday') {
    return inSpace.filter(t => !t.done && isSomeday(t))
      .sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
  }
  return inSpace.filter(t => !t.done && !isSomeday(t)).sort(compareByDue);
}

function formatDue(isoDate, timeStr) {
  if (!isoDate && !timeStr) return null;
  let label = '';
  let overdue = false;

  if (isoDate && timeStr) {
    const [y, m, d] = isoDate.split('-').map(Number);
    const [h, min] = timeStr.split(':').map(Number);
    const due = new Date(Date.UTC(y, m - 1, d, h, min));
    overdue = due < new Date();
    label = due.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    const timeLabel = due.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    label = `${label} at ${timeLabel}`;
  } else if (isoDate) {
    const [y, m, d] = isoDate.split('-').map(Number);
    const due = new Date(y, m - 1, d);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    overdue = due < today;
    label = due.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  } else if (timeStr) {
    const [h, min] = timeStr.split(':').map(Number);
    const t = new Date(2000, 0, 1, h, min);
    label = t.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  }

  return { label, overdue };
}

function renderTodoItem(todo) {
  const li = document.createElement('li');
  li.className = 'todo-item' + (todo.done ? ' is-done' : '') + (todo.id === editingId ? ' is-editing' : '');
  li.dataset.id = todo.id;

  const due = formatDue(todo.due_date, todo.due_time);
  // Only a deadline is ever overdue. A flexible task past its date is just ready.
  const late = due && due.overdue && todo.deadline && !todo.done;
  const dueHtml = due
    ? `<div class="todo-due${late ? ' is-overdue' : ''}">${late ? '⚠ ' : ''}${due.label}</div>`
    : (todo.done ? '' : `<div class="todo-due is-empty">+ due</div>`);
  const recurLabel = formatRecurrence(todo);
  const recurHtml = recurLabel ? `<span class="todo-recur">${recurLabel}</span>` : '';
  const lastDone = !todo.done && formatLastDone(todo.last_done);
  const lastDoneHtml = lastDone ? `<span class="todo-recur">${lastDone}</span>` : '';
  const deadlineHtml = todo.deadline && !todo.done ? `<span class="todo-deadline">deadline</span>` : '';
  const spaceHtml = todo.space === 'work' && activeSpace() === 'all' ? '<span class="todo-space">Work</span>' : '';
  const minutesHtml = todo.done && todo.skipped ? `<span class="todo-skipped">skipped</span>`
    : todo.done && todo.minutes_spent ? `<span class="todo-recur">${formatMinutes(todo.minutes_spent)}</span>`
    : !todo.done && todo.started_at ? `<span class="todo-timer">⏱ ${formatMinutes(timerMinutes(todo))}</span>` : '';

  const showNotes = todo.notes || !todo.done;
  const notesHtml = showNotes
    ? `<div class="todo-notes${todo.notes ? '' : ' is-empty'}">${todo.notes ? linkify(todo.notes) : 'Add note…'}</div>`
    : '';

  const editHint = todo.done ? '' : `
    <span class="todo-edit-hint" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="14" height="14">
        <path d="M12 20h9"/>
        <path d="M16.5 3.5a2.121 2.121 0 013 3L7 19l-4 1 1-4L16.5 3.5z"/>
      </svg>
    </span>
  `;

  li.innerHTML = `
    <button class="todo-check" aria-label="${todo.done ? 'Mark incomplete' : 'Mark complete'}">
      <span class="todo-check-inner"></span>
    </button>
    <div class="todo-body" title="${todo.done ? '' : 'Tap to edit'}">
      <div class="todo-title">${linkify(todo.title)}${editHint}</div>
      ${notesHtml}
      <div class="todo-meta">${dueHtml}${spaceHtml}${deadlineHtml}${recurHtml}${lastDoneHtml}${minutesHtml}</div>
    </div>
    <button class="todo-delete" aria-label="Delete todo">✕</button>
  `;

  li.querySelector('.todo-check').addEventListener('click', () => toggleDone(todo));
  li.querySelector('.todo-delete').addEventListener('click', () => remove(todo));
  // A tapped link opens the page — it must not also open the edit form.
  li.querySelectorAll('.todo-link').forEach(a => a.addEventListener('click', e => e.stopPropagation()));
  if (!todo.done) {
    li.querySelector('.todo-body').addEventListener('click', () => openForm({ todo }));
  }
  return li;
}

const GROUP_ORDER = ['Overdue', 'Today', 'Ready', 'Tomorrow', 'This week', 'Later'];
const GROUP_LABELS = { Ready: 'Ready when you are' };

// Minutes on a started todo's timer, as the server will count them.
function timerMinutes(todo) {
  return Math.max(1, Math.round((Date.now() - new Date(todo.started_at)) / 60000));
}
function startedLabel(todo) {
  return new Date(todo.started_at).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

function formatMinutes(m) {
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `${h} h ${r} min` : `${h} h`;
}

function groupForTodo(t) {
  if (!t.due_date) return 'Later';  // recurring-without-date safety net
  const [y, m, d] = t.due_date.split('-').map(Number);
  let dueLocalDate;
  if (t.due_time) {
    const [h, mn] = t.due_time.split(':').map(Number);
    const dueDt = new Date(Date.UTC(y, m - 1, d, h, mn));
    dueLocalDate = new Date(dueDt.getFullYear(), dueDt.getMonth(), dueDt.getDate());
  } else {
    dueLocalDate = new Date(y, m - 1, d);
  }
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const days = Math.round((dueLocalDate - today) / 86400000);
  if (days < 0) return t.deadline ? 'Overdue' : 'Ready';
  if (days === 0) return 'Today';
  if (days === 1) return 'Tomorrow';
  if (days < 7) return 'This week';
  return 'Later';
}

function render() {
  renderSpaceSwitch();
  let visible = filtered();
  list.innerHTML = '';

  if (filter !== 'active') {
    if (visible.length === 0) {
      const msg = filter === 'someday'
        ? `<span class="empty-emoji" aria-hidden="true">📋</span><span class="empty-title">No someday items yet</span><span class="empty-sub">Add things you'd like to get to eventually.</span>`
        : `<span class="empty-emoji" aria-hidden="true">✓</span><span class="empty-title">Nothing finished yet</span><span class="empty-sub">Done tasks will show up here.</span>`;
      emptyMsg.innerHTML = msg;
      emptyMsg.hidden = false;
    } else {
      emptyMsg.hidden = true;
    }
    visible.forEach(t => list.appendChild(renderTodoItem(t)));
    return;
  }

  const waiting = visible.filter(isWaiting);
  visible = visible.filter(t => !isWaiting(t));
  // Routines never mix with to-dos: not in the groups, the counts or "all caught up".
  const routines = visible.filter(t => t.routine);
  visible = visible.filter(t => !t.routine);

  // Group active by due-date bucket
  const groups = Object.fromEntries(GROUP_ORDER.map(g => [g, []]));
  visible.forEach(t => groups[groupForTodo(t)].push(t));

  const todayCount = groups['Overdue'].length + groups['Today'].length + groups['Ready'].length;
  const upcomingCount = visible.length - todayCount;

  // Decide which groups to show
  const groupsToShow = showUpcoming ? GROUP_ORDER : GROUP_ORDER.filter(g => TODAY_GROUPS.has(g));

  let renderedItems = 0;
  for (const name of groupsToShow) {
    if (groups[name].length === 0) continue;
    const header = document.createElement('li');
    header.className = 'todo-group-header' + (name === 'Overdue' ? ' is-overdue' : '');
    if (name === 'Ready') {
      // Folded by default: a count, not a pile.
      header.classList.add('is-ready');
      header.innerHTML = `<button type="button" aria-expanded="${readyOpen}">${GROUP_LABELS.Ready} · ${groups.Ready.length} <span aria-hidden="true">${readyOpen ? '▾' : '▸'}</span></button>`;
      header.querySelector('button').addEventListener('click', () => {
        readyOpen = !readyOpen;
        localStorage.setItem(READY_OPEN_KEY, readyOpen ? '1' : '0');
        render();
      });
      list.appendChild(header);
      if (readyOpen) groups.Ready.forEach(t => list.appendChild(renderTodoItem(t)));
      renderedItems += groups.Ready.length;
      continue;
    }
    header.textContent = GROUP_LABELS[name] || name;
    list.appendChild(header);
    groups[name].forEach(t => list.appendChild(renderTodoItem(t)));
    renderedItems += groups[name].length;
  }

  // Empty state — only when default view (today) has nothing AND no upcoming hidden
  if (renderedItems === 0 && upcomingCount === 0) {
    emptyMsg.innerHTML = `
      <span class="empty-emoji" aria-hidden="true">🎉</span>
      <span class="empty-title">All caught up!</span>
      <span class="empty-sub">Nothing on your ${activeSpace() === 'all' ? '' : activeSpace() + ' '}plate today.</span>
    `;
    emptyMsg.hidden = false;
  } else {
    emptyMsg.hidden = true;
  }

  // Friendly nudge if today is empty but upcoming exist
  if (renderedItems === 0 && upcomingCount > 0 && !showUpcoming) {
    const empty = document.createElement('li');
    empty.className = 'todo-group-empty';
    empty.textContent = 'Nothing due today.';
    list.appendChild(empty);
  }

  // Toggle to expand/collapse upcoming
  if (upcomingCount > 0) {
    const toggle = document.createElement('li');
    toggle.className = 'todo-upcoming-toggle';
    toggle.innerHTML = showUpcoming
      ? `<button type="button">Hide upcoming</button>`
      : `<button type="button">Show ${upcomingCount} upcoming →</button>`;
    toggle.querySelector('button').addEventListener('click', () => {
      showUpcoming = !showUpcoming;
      render();
    });
    list.appendChild(toggle);
  }

  if (waiting.length > 0) {
    const n = `${waiting.length} email follow-up${waiting.length === 1 ? '' : 's'}`;
    const toggle = document.createElement('li');
    toggle.className = 'todo-upcoming-toggle';
    toggle.innerHTML = `<button type="button" aria-expanded="${showWaiting}">${showWaiting ? `Hide ${n}` : `Show ${n} waiting →`}</button>`;
    toggle.querySelector('button').addEventListener('click', () => {
      showWaiting = !showWaiting;
      render();
    });
    list.appendChild(toggle);
    if (showWaiting) waiting.forEach(t => list.appendChild(renderTodoItem(t)));
  }

  if (routines.length > 0) {
    const header = document.createElement('li');
    header.className = 'todo-group-header is-ready is-routines';
    header.innerHTML = `<button type="button" aria-expanded="${routinesOpen}">Routines · ${routines.length} <span aria-hidden="true">${routinesOpen ? '▾' : '▸'}</span></button>`;
    header.querySelector('button').addEventListener('click', () => {
      routinesOpen = !routinesOpen;
      localStorage.setItem(ROUTINES_OPEN_KEY, routinesOpen ? '1' : '0');
      render();
    });
    list.appendChild(header);
    if (routinesOpen) {
      const note = document.createElement('li');
      note.className = 'todo-routines-note';
      note.textContent = 'Nice to do. Miss one and it rolls over by itself.';
      list.appendChild(note);
      routines.forEach(t => list.appendChild(renderTodoItem(t)));
    }
  }
}

function escHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// Escape text and turn web addresses (http(s)://… or www.…) into links.
// Trailing punctuation and an unbalanced closing bracket stay outside the link,
// so "see https://x.com/a." links to https://x.com/a.
const URL_RE = /\b(?:https?:\/\/|www\.)[^\s<>"']+/gi;
function linkify(s) {
  let out = '';
  let last = 0;
  for (const m of s.matchAll(URL_RE)) {
    let url = m[0];
    let tail = '';
    while (url.length) {
      const c = url[url.length - 1];
      const unbalancedParen = c === ')' && (url.match(/\(/g) || []).length < (url.match(/\)/g) || []).length;
      if (!'.,;:!?]}'.includes(c) && !unbalancedParen) break;
      tail = c + tail;
      url = url.slice(0, -1);
    }
    out += escHtml(s.slice(last, m.index));
    if (url.length > 4) {
      const href = /^www\./i.test(url) ? 'https://' + url : url;
      out += `<a class="todo-link" href="${escHtml(href).replace(/"/g, '&quot;')}" target="_blank" rel="noopener noreferrer">${escHtml(url)}</a>`;
    } else {
      out += escHtml(url);
    }
    out += escHtml(tail);
    last = m.index + m[0].length;
  }
  return out + escHtml(s.slice(last));
}

// ---------------------------------------------------------------------------
// Edit mode — populates the top form with a task's data
// ---------------------------------------------------------------------------

function resetFormFields() {
  newTitle.value = '';
  newDue.value = '';
  newDueTime.value = '';
  newNotes.value = '';
  newNotes.style.height = '';
  newRecurInterval.value = '';
  setSelectedDays(newDayToggles, '');
  newRecurUnit.value = '';
  monthlyWeekdaySelect.value = '';
  syncRecurControls();
  newSuggestCategory.value = '';
  newEstimate.value = '';
  newDeadline.checked = false;
  newRoutine.checked = false;
  newSpace.value = activeSpace() === 'work' ? 'work' : 'home';
  setFormMode('someday');
}

function populateFormFromTodo(todo) {
  newTitle.value = todo.title;

  // Convert UTC date+time back to local for editing
  if (todo.due_date && todo.due_time) {
    const [y, m, d] = todo.due_date.split('-').map(Number);
    const [h, mn] = todo.due_time.split(':').map(Number);
    const local = new Date(Date.UTC(y, m - 1, d, h, mn));
    newDue.value = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, '0')}-${String(local.getDate()).padStart(2, '0')}`;
    newDueTime.value = `${String(local.getHours()).padStart(2, '0')}:${String(local.getMinutes()).padStart(2, '0')}`;
  } else if (todo.due_date) {
    newDue.value = todo.due_date;
    newDueTime.value = '';
  } else if (todo.due_time) {
    newDue.value = '';
    newDueTime.value = todo.due_time;
  } else {
    newDue.value = '';
    newDueTime.value = '';
  }

  newNotes.value = todo.notes || '';
  // A weekday recurrence stores a synthetic interval of 1 that means nothing;
  // showing it would put "every 1 weeks" next to the ticked days.
  const isWeekdayRecur = todo.recurrence_unit === 'weeks' && !!todo.recurrence_days;
  newRecurUnit.value = todo.recurrence_unit || '';
  newRecurInterval.value = isWeekdayRecur ? '' : (todo.recurrence_interval || '');
  if (todo.recurrence_unit === 'monthly-last' || todo.recurrence_unit === 'monthly-2last') {
    monthlyWeekdaySelect.value = (todo.recurrence_days || '').split(',')[0];
  } else {
    monthlyWeekdaySelect.value = '';
  }
  setSelectedDays(newDayToggles, isWeekdayRecur ? todo.recurrence_days : '');
  syncRecurControls();

  newSuggestCategory.value = todo.suggest_category || '';
  newEstimate.value = todo.estimate_minutes ? String(todo.estimate_minutes) : '';
  // An estimate that isn't one of the presets (set through the API) would
  // otherwise show blank and be lost on save.
  if (newEstimate.value === '' && todo.estimate_minutes) {
    newEstimate.add(new Option(`${todo.estimate_minutes} min`, String(todo.estimate_minutes)));
    newEstimate.value = String(todo.estimate_minutes);
  }
  newDeadline.checked = !!todo.deadline;
  newRoutine.checked = !!todo.routine;
  newSpace.value = todo.space || 'home';

  setFormMode(isSomeday(todo) ? 'someday' : 'schedule');
}

// `clone` pre-fills the form from an existing todo but leaves editingId null,
// so saving creates a new task instead of updating the original.
function openForm({ todo = null, clone = false } = {}) {
  if (todo) {
    editingId = clone ? null : todo.id;
    populateFormFromTodo(todo);
    formSheetTitle.textContent = clone ? 'Duplicate todo' : 'Edit todo';
    formDeleteBtn.hidden = clone;
    formDuplicateBtn.hidden = clone;
    formStartBtn.hidden = clone;
    formStartBtn.textContent = todo.started_at && !clone
      ? `Stop timer (started ${startedLabel(todo)})` : 'Start now';
    formSkipBtn.hidden = clone || !todo.recurrence_unit;
  } else {
    editingId = null;
    resetFormFields();
    formSheetTitle.textContent = 'New todo';
    formDeleteBtn.hidden = true;
    formDuplicateBtn.hidden = true;
    formStartBtn.hidden = true;
    formSkipBtn.hidden = true;
  }
  document.getElementById('new-space-wrap').hidden = !spacesOn();
  formSheet.hidden = false;
  formSheet.setAttribute('aria-hidden', 'false');
  document.body.classList.add('form-open');
  render();  // re-highlight the editing row if any
  setTimeout(() => {
    if (!todo) newTitle.focus();  // a clone arrives pre-filled — don't pop the keyboard
    autoExpandNotes();
  }, 50);
}

function closeForm() {
  formSheet.hidden = true;
  formSheet.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('form-open');
  editingId = null;
  resetFormFields();
  render();
}

formCancelBtn.addEventListener('click', () => closeForm());
fab.addEventListener('click', () => openForm());
formDeleteBtn.addEventListener('click', () => {
  if (editingId === null) return;
  const todo = todos.find(t => t.id === editingId);
  closeForm();
  if (todo) remove(todo);
});
// Start the timer; ticking the task off later pre-fills how long it took.
formStartBtn.addEventListener('click', async () => {
  if (editingId === null) return;
  const todo = todos.find(t => t.id === editingId);
  if (!todo) return;
  const starting = !todo.started_at;
  closeForm();
  try {
    const updated = await api(`/todos/${todo.id}`, { method: 'PATCH', body: JSON.stringify({ started: starting }) });
    const i = todos.findIndex(t => t.id === todo.id);
    if (i !== -1) todos[i] = updated;
    render();
    const t = makeToast(starting ? 'Timer started · tick it off when done' : 'Timer stopped', { undo: false, seconds: 3 });
    setTimeout(() => dismissToastEl(t), 3000);
  } catch {}
});

// Let a repeat go without doing it: the next one comes, no minutes count.
formSkipBtn.addEventListener('click', async () => {
  if (editingId === null) return;
  const todo = todos.find(t => t.id === editingId);
  if (!todo) return;
  closeForm();
  try {
    await api(`/todos/${todo.id}`, { method: 'PATCH', body: JSON.stringify({ skip: true }) });
  } catch { return; }
  todos = withPendingApplied(await api('/todos'));
  render();
  const toastEl = makeToast('Skipped · next one is on the list', { seconds: 4 });
  const tid = setTimeout(() => dismissToastEl(toastEl), 4000);
  toastEl.querySelector('.toast-undo').addEventListener('click', async () => {
    clearTimeout(tid);
    dismissToastEl(toastEl);
    await api(`/todos/${todo.id}`, { method: 'PATCH', body: JSON.stringify({ done: false }) });
    todos = withPendingApplied(await api('/todos'));
    render();
  });
});

formDuplicateBtn.addEventListener('click', () => {
  if (editingId === null) return;
  const todo = todos.find(t => t.id === editingId);
  if (todo) openForm({ todo, clone: true });
});

document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  if (!nowSheet.hidden) {
    e.preventDefault();
    closeNow();
    return;
  }
  if (!formSheet.hidden) {
    e.preventDefault();
    closeForm();
    return;
  }
  const undoBtn = document.querySelector('.toast-undo');
  if (undoBtn) {
    e.preventDefault();
    undoBtn.click();
  }
});

// ---------------------------------------------------------------------------
// "What can I do now?" — one task that fits the time I've got
// ---------------------------------------------------------------------------
// The server picks and orders (suggest.py). This walks that list so
// "Something else" shows every task once before any comes round again.
// Choosing a category or time starts a fresh pass.

const nowSheet = document.getElementById('now-sheet');
const nowCard = document.getElementById('now-card');
const nowActions = document.getElementById('now-actions');
const NOW_PREFS_KEY = 'markd_now_prefs';
const CATEGORY_LABELS = { house: 'House', computerwhiz: 'ComputerWhiz' };

let nowPrefs = { category: 'house', minutes: 15 };
try { nowPrefs = { ...nowPrefs, ...JSON.parse(localStorage.getItem(NOW_PREFS_KEY) || '{}') }; } catch {}
let nowList = [];
let nowIndex = 0;

function syncNowToggles() {
  document.querySelectorAll('#now-category .mode-btn').forEach(b => {
    const on = b.dataset.value === nowPrefs.category;
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-checked', String(on));
  });
  document.querySelectorAll('#now-minutes .mode-btn').forEach(b => {
    const on = +b.dataset.value === nowPrefs.minutes;
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-checked', String(on));
  });
}

function renderNow() {
  const t = nowList[nowIndex];
  if (!t) {
    nowActions.hidden = true;
    const label = CATEGORY_LABELS[nowPrefs.category];
    // "Try more time" is no help when nothing is tagged at all.
    const anyTagged = todos.some(t => !t.done && t.suggest_category === nowPrefs.category);
    nowCard.innerHTML = anyTagged ? `
      <span class="empty-emoji" aria-hidden="true">🌤</span>
      <span class="now-empty-title">Nothing in ${label} fits ${nowPrefs.minutes} minutes</span>
      <span class="now-empty-sub">Try more time or the other category.</span>` : `
      <span class="empty-emoji" aria-hidden="true">🏷</span>
      <span class="now-empty-title">No ${label} tasks set up yet</span>
      <span class="now-empty-sub">Open a task, set "Suggest when I have time" to ${label} and pick roughly how long it takes. It'll show up here.</span>`;
    return;
  }
  const due = formatDue(t.due_date, t.due_time);
  const late = due && due.overdue && t.deadline;
  const dueHtml = due
    ? ` · <span class="${late ? 'is-overdue' : ''}">${late ? 'was due' : (due.overdue ? 'ready since' : 'due')} ${due.label}</span>`
    : '';
  const countHtml = nowList.length > 1
    ? `<span class="now-count">${nowIndex + 1} of ${nowList.length}</span>`
    : '';
  nowCard.innerHTML = `
    <span class="now-title">${linkify(t.title)}</span>
    <span class="now-meta">about ${t.estimate_minutes} min${dueHtml}</span>
    ${countHtml}`;
  nowCard.querySelectorAll('.todo-link').forEach(a => a.addEventListener('click', e => e.stopPropagation()));
  nowActions.hidden = false;
  document.getElementById('now-next-btn').hidden = nowList.length < 2;
}

async function loadNow() {
  nowCard.innerHTML = '<span class="now-meta">Finding something…</span>';
  nowActions.hidden = true;
  try {
    const list = await api(`/todos/suggestions?category=${nowPrefs.category}&minutes=${nowPrefs.minutes}`);
    // A task ticked moments ago may still be in its undo window, so the server
    // doesn't know it's done yet.
    const doneHere = new Set(todos.filter(t => t.done).map(t => t.id));
    nowList = list.filter(t => !doneHere.has(t.id));
  } catch {
    nowList = [];
  }
  nowIndex = 0;
  renderNow();
}

function openNow() {
  syncNowToggles();
  nowSheet.hidden = false;
  nowSheet.setAttribute('aria-hidden', 'false');
  document.body.classList.add('form-open');
  loadNow();
}

function closeNow() {
  nowSheet.hidden = true;
  nowSheet.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('form-open');
  nowList = [];
}

function setNowPref(key, value) {
  nowPrefs[key] = value;
  localStorage.setItem(NOW_PREFS_KEY, JSON.stringify(nowPrefs));
  syncNowToggles();
  loadNow();
}

document.getElementById('now-btn').addEventListener('click', openNow);
document.getElementById('now-close-btn').addEventListener('click', closeNow);
document.getElementById('now-later-btn').addEventListener('click', closeNow);
document.querySelectorAll('#now-category .mode-btn').forEach(b =>
  b.addEventListener('click', () => setNowPref('category', b.dataset.value)));
document.querySelectorAll('#now-minutes .mode-btn').forEach(b =>
  b.addEventListener('click', () => setNowPref('minutes', +b.dataset.value)));
document.getElementById('now-next-btn').addEventListener('click', () => {
  if (nowList.length) nowIndex = (nowIndex + 1) % nowList.length;
  renderNow();
});
// Done goes through the list's own tick: same undo toast, same repeat handling.
document.getElementById('now-done-btn').addEventListener('click', () => {
  const picked = nowList[nowIndex];
  if (!picked) return;
  const todo = todos.find(t => t.id === picked.id) || picked;
  if (!todos.includes(todo)) todos.push(todo);
  closeNow();
  toggleDone(todo);
});

// ---------------------------------------------------------------------------
// Toast helper
// ---------------------------------------------------------------------------

const MINUTE_CHIPS = [5, 15, 30, 60];

function makeToast(message, { undo = true, seconds = 4 } = {}) {
  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.innerHTML = `<span>${message}</span>${undo ? '<button class="toast-undo">Undo</button>' : ''}<div class="toast-progress" style="animation-duration:${seconds}s"></div>`;
  document.body.appendChild(toast);
  return toast;
}

// ---------------------------------------------------------------------------
// Today's effort: the day is a win once enough minutes are done
// ---------------------------------------------------------------------------

const progressEl = document.getElementById('progress');
let progress = null;

function renderProgress() {
  if (!progress) { progressEl.hidden = true; return; }
  const { today_minutes: done, target_minutes: target, won, week_minutes: week, streak } = progress;
  const pct = Math.min(100, Math.round(done / target * 100));
  const head = won
    ? `<strong>Today's a win ✅</strong> <span>${progress.cleared && done < target ? 'List cleared' : `${formatMinutes(done)} done`}</span>`
    : `<strong>Today</strong> <span>${formatMinutes(done)} of ${formatMinutes(target)}</span>`;
  const extras = [];
  if (week) extras.push(`This week ${formatMinutes(week)}`);
  if (streak > 1) extras.push(`🔥 ${streak}-day streak`);
  if (streak > 0 && progress.rest_day && !won) extras.push('Nothing due today, streak is safe');
  // Anything ticked today without minutes stays here, asking, until answered.
  const asks = (progress.needs_minutes || []).map(t => `
    <div class="progress-ask" data-id="${t.id}">
      <span class="progress-ask-title">How long did <strong>${escHtml(t.title)}</strong> take?</span>
      <span class="progress-ask-chips">${MINUTE_CHIPS.map(m =>
        `<button type="button" data-minutes="${m}">${m === 60 ? '1 h' : m + ' min'}</button>`).join('')}
        <button type="button" data-minutes="0" class="is-skip" title="Don't count it">Don't count</button></span>
    </div>`).join('') + (progress.check_minutes || []).map(t => `
    <div class="progress-ask" data-id="${t.id}">
      <span class="progress-ask-title"><strong>${escHtml(t.title)}</strong>: ${formatMinutes(t.minutes)} on the timer. Right?</span>
      <span class="progress-ask-chips">
        <button type="button" data-minutes="${t.minutes}" class="is-timed">Yes, ${formatMinutes(t.minutes)}</button>
        ${MINUTE_CHIPS.filter(m => m !== t.minutes).map(m =>
          `<button type="button" data-minutes="${m}">${m === 60 ? '1 h' : m + ' min'}</button>`).join('')}
        <span class="progress-ask-other"><input type="number" min="0" max="600" inputmode="numeric" placeholder="min" aria-label="Minutes it took"><button type="button" class="is-skip" data-other>Set</button></span>
      </span>
    </div>`).join('');
  progressEl.className = 'progress-card' + (won ? ' is-won' : '');
  progressEl.innerHTML = `
    <div class="progress-head">${head}</div>
    <div class="progress-bar"><span style="width:${pct}%"></span></div>
    ${extras.length ? `<div class="progress-extra">${extras.join(' · ')}</div>` : ''}
    ${asks}`;
  progressEl.querySelectorAll('.progress-ask button').forEach(b => b.addEventListener('click', async () => {
    const ask = b.closest('.progress-ask');
    const id = +ask.dataset.id;
    let minutes = +b.dataset.minutes;
    if ('other' in b.dataset) {
      const v = ask.querySelector('input').value;
      minutes = Math.round(+v);
      if (v === '' || !(minutes >= 0 && minutes <= 600)) return;
    }
    ask.remove();
    try {
      await api(`/todos/${id}`, { method: 'PATCH', body: JSON.stringify({ minutes_spent: minutes }) });
    } catch {}
    loadProgress();
  }));
  progressEl.hidden = false;
}

async function loadProgress() {
  const before = progress;
  try { progress = await api('/todos/progress'); } catch { return; }
  renderProgress();
  if (before && !before.won && progress.won) {
    const t = makeToast("That's today's win 🎉", { undo: false, seconds: 3 });
    setTimeout(() => dismissToastEl(t), 3000);
  }
}

function dismissToastEl(toastEl) {
  toastEl.classList.add('toast-out');
  setTimeout(() => toastEl.remove(), 250);
}

// ---------------------------------------------------------------------------
// Mark done with undo
// ---------------------------------------------------------------------------

let pendingToggle = null;

// A fresh list from the server doesn't know about a tick or delete still
// sitting in its undo window — re-apply them so those rows don't pop back.
function withPendingApplied(all) {
  if (pendingToggle) {
    const i = all.findIndex(t => t.id === pendingToggle.todo.id);
    if (i !== -1) all[i] = { ...all[i], done: true };
  }
  if (pendingDelete) all = all.filter(t => t.id !== pendingDelete.todo.id);
  return all;
}

function commitToggle() {
  if (!pendingToggle) return;
  const { todo, timeoutId, toastEl, minutes } = pendingToggle;
  clearTimeout(timeoutId);
  dismissToastEl(toastEl);
  pendingToggle = null;
  const body = { done: true };
  // A time picked in the toast counts for this one and, for a repeat, the next.
  if (minutes !== undefined) Object.assign(body, { minutes_spent: minutes, remember_minutes: true });
  api(`/todos/${todo.id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  }).then(updated => {
    const idx = todos.findIndex(t => t.id === todo.id);
    if (idx !== -1) todos[idx] = updated;
    loadProgress();
    if (updated.recurrence_unit) {
      return api('/todos').then(all => { todos = withPendingApplied(all); });
    }
  }).then(() => render()).catch(() => {});
}

function toggleDone(todo) {
  if (pendingToggle) commitToggle();

  if (todo.done) {
    api(`/todos/${todo.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ done: false }),
    }).then(updated => {
      loadProgress();
      return api('/todos').then(all => { todos = withPendingApplied(all); });
    }).then(() => render());
    return;
  }

  const idx = todos.findIndex(t => t.id === todo.id);
  if (idx !== -1) todos[idx] = { ...todos[idx], done: true };
  render();

  // The toast says what the tick will count and lets the time be changed
  // before it lands; changing it pauses the countdown. A task with no time is
  // asked about in the Today strip afterwards, as before.
  const est = todo.started_at ? timerMinutes(todo) : todo.estimate_minutes;
  const toastEl = makeDoneToast(todo, est);
  const timeoutId = setTimeout(commitToggle, DONE_TOAST_SECONDS * 1000);
  pendingToggle = { todo, timeoutId, toastEl };

  toastEl.querySelector('.toast-undo').addEventListener('click', () => {
    clearTimeout(pendingToggle.timeoutId);
    dismissToastEl(pendingToggle.toastEl);
    const i = todos.findIndex(t => t.id === todo.id);
    if (i !== -1) todos[i] = { ...todos[i], done: false };
    pendingToggle = null;
    render();
  });
}

const DONE_TOAST_SECONDS = 6;

function makeDoneToast(todo, est) {
  const toast = document.createElement('div');
  toast.className = 'toast toast-done';
  const timeLabel = est ? `⏱ ${formatMinutes(est)}` : '⏱ Add time';
  toast.innerHTML = `
    <div class="toast-row">
      <span class="toast-msg"><strong>Done</strong> · ${escHtml(todo.title)}</span>
      <button type="button" class="toast-time" title="Change the time this counts">${timeLabel}</button>
      <button type="button" class="toast-undo">Undo</button>
    </div>
    <div class="toast-progress" style="animation-duration:${DONE_TOAST_SECONDS}s"></div>`;
  document.body.appendChild(toast);
  toast.querySelector('.toast-time').addEventListener('click', () => openDoneTime(toast, todo, est));
  return toast;
}

function openDoneTime(toast, todo, est) {
  if (!pendingToggle || pendingToggle.toastEl !== toast) return;
  clearTimeout(pendingToggle.timeoutId);
  toast.classList.add('is-editing');
  const chips = [...new Set([...MINUTE_CHIPS, ...(est ? [est] : [])])].sort((a, b) => a - b);
  const note = todo.recurrence_unit ? 'Next time it repeats, it will use this too.' : '';
  toast.insertAdjacentHTML('beforeend', `
    <div class="toast-edit">
      <span class="toast-edit-title">How long did it take?</span>
      <span class="toast-chips">${chips.map(m =>
        `<button type="button" data-minutes="${m}" class="${m === est ? 'is-on' : ''}">${formatMinutes(m)}</button>`).join('')}
        <span class="toast-other"><input type="number" min="1" max="600" inputmode="numeric" placeholder="min" aria-label="Minutes it took"><button type="button" data-other>Set</button></span>
        <button type="button" data-minutes="0" class="is-skip">Don't count</button>
      </span>
      ${note ? `<span class="toast-edit-note">${note}</span>` : ''}
    </div>`);
  const input = toast.querySelector('.toast-other input');
  const pick = minutes => {
    if (!pendingToggle || pendingToggle.toastEl !== toast) return;
    pendingToggle.minutes = minutes;
    commitToggle();
  };
  toast.querySelectorAll('.toast-chips button').forEach(b => b.addEventListener('click', () => {
    if ('other' in b.dataset) {
      const m = Math.round(+input.value);
      if (input.value === '' || !(m >= 1 && m <= 600)) { input.focus(); return; }
      pick(m);
    } else {
      pick(+b.dataset.minutes);
    }
  }));
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); toast.querySelector('[data-other]').click(); }
  });
}

// ---------------------------------------------------------------------------
// Delete with undo
// ---------------------------------------------------------------------------

let pendingDelete = null;

function commitDelete() {
  if (!pendingDelete) return;
  const { todo, timeoutId, toastEl } = pendingDelete;
  clearTimeout(timeoutId);
  dismissToastEl(toastEl);
  pendingDelete = null;
  api(`/todos/${todo.id}`, { method: 'DELETE' }).catch(() => {});
}

function remove(todo) {
  if (pendingDelete) commitDelete();
  if (todo.id === editingId) closeForm();

  todos = todos.filter(t => t.id !== todo.id);
  render();

  const toastEl = makeToast('Task deleted');
  const timeoutId = setTimeout(commitDelete, 4000);
  pendingDelete = { todo, timeoutId, toastEl };

  toastEl.querySelector('.toast-undo').addEventListener('click', () => {
    clearTimeout(pendingDelete.timeoutId);
    dismissToastEl(pendingDelete.toastEl);
    todos = [todo, ...todos];
    todos.sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
    pendingDelete = null;
    render();
  });
}

// ---------------------------------------------------------------------------
// Form submit — add or edit
// ---------------------------------------------------------------------------

// The form's date, except that "last day of month" snaps it to the end of its
// month: the field is hidden then, so whatever it holds was never chosen as
// a day. Empty stays empty and the server seeds this month's end.
function dueDateForPayload() {
  if (!newDue.value || newRecurUnit.value !== 'monthly-lastday') return newDue.value;
  const [y, m] = newDue.value.split('-').map(Number);
  const last = new Date(y, m, 0).getDate();
  return `${y}-${String(m).padStart(2, '0')}-${String(last).padStart(2, '0')}`;
}

function buildPayload({ forUpdate }) {
  const payload = { title: newTitle.value.trim() };

  // Someday mode: explicitly clear all scheduling fields
  if (formMode === 'someday') {
    if (forUpdate) {
      payload.due_date = null;
      payload.due_time = null;
      payload.recurrence_interval = null;
      payload.recurrence_unit = null;
      payload.recurrence_days = null;
    }
  } else {
    // Schedule mode — read whatever's filled in
    const dueDate = dueDateForPayload();
    if (dueDate && newDueTime.value) {
      const [y, m, d] = dueDate.split('-').map(Number);
      const [h, min] = newDueTime.value.split(':').map(Number);
      const local = new Date(y, m - 1, d, h, min);
      payload.due_date = local.toISOString().slice(0, 10);
      payload.due_time = local.toISOString().slice(11, 16);
    } else if (dueDate) {
      payload.due_date = dueDate;
      if (forUpdate) payload.due_time = null;
    } else if (newDueTime.value) {
      payload.due_time = newDueTime.value;
      if (forUpdate) payload.due_date = null;
    } else if (forUpdate) {
      payload.due_date = null;
      payload.due_time = null;
    }

    const unit = newRecurUnit.value;
    if (unit === 'monthly-lastday') {
      payload.recurrence_unit = unit;
      if (forUpdate) {
        payload.recurrence_interval = null;
        payload.recurrence_days = null;
      }
    } else if (unit === 'monthly-last' || unit === 'monthly-2last') {
      payload.recurrence_unit = unit;
      payload.recurrence_days = monthlyWeekdaySelect.value;
      if (forUpdate) payload.recurrence_interval = null;
    } else if (unit === 'weeks' && getSelectedDays(newDayToggles).length > 0) {
      payload.recurrence_unit = 'weeks';
      payload.recurrence_days = getSelectedDays(newDayToggles).join(',');
      if (forUpdate) payload.recurrence_interval = null;
    } else if (unit && newRecurInterval.value) {
      payload.recurrence_interval = parseInt(newRecurInterval.value, 10);
      payload.recurrence_unit = unit;
      if (forUpdate) payload.recurrence_days = null;
    } else if (forUpdate) {
      payload.recurrence_interval = null;
      payload.recurrence_unit = null;
      payload.recurrence_days = null;
    }
  }

  if (newNotes.value.trim()) {
    payload.notes = newNotes.value.trim();
  } else if (forUpdate) {
    payload.notes = null;
  }

  if (newEstimate.value) {
    payload.estimate_minutes = parseInt(newEstimate.value, 10);
  } else if (forUpdate) {
    payload.estimate_minutes = null;
  }
  if (newSuggestCategory.value) {
    payload.suggest_category = newSuggestCategory.value;
  } else if (forUpdate) {
    payload.suggest_category = null;
  }

  // A deadline needs a date to be a deadline; someday tasks never are.
  payload.deadline = formMode === 'schedule' && newDeadline.checked;
  payload.routine = formMode === 'schedule' && !!newRecurUnit.value && newRoutine.checked;
  payload.space = newSpace.value;

  return payload;
}

addForm.addEventListener('submit', async e => {
  e.preventDefault();
  if (!newTitle.value.trim()) return;

  // A repeat unit with neither a count nor any day ticked would silently save
  // as "does not repeat"; say so instead of dropping it on the floor.
  const unitPicked = newRecurUnit.value;
  // "last <day> of month" used to default to Monday with no prompt, so a task
  // titled "last friday of month" quietly saved as last Monday. Make the
  // choice explicit rather than guessing one.
  if (formMode === 'schedule'
      && (unitPicked === 'monthly-last' || unitPicked === 'monthly-2last')
      && !monthlyWeekdaySelect.value) {
    monthlyWeekdaySelect.setCustomValidity('Pick which day of the month this repeats on.');
    monthlyWeekdaySelect.reportValidity();
    return;
  }
  if (formMode === 'schedule' && UNITS_WITH_INTERVAL.has(unitPicked)
      && !newRecurInterval.value
      && !(unitPicked === 'weeks' && getSelectedDays(newDayToggles).length > 0)) {
    newRecurUnit.setCustomValidity(
      unitPicked === 'weeks'
        ? 'Tick the days it repeats on, or enter a number of weeks.'
        : `Enter how many ${unitPicked} between repeats, or set Repeats to never.`);
    newRecurUnit.reportValidity();
    return;
  }

  // Any API rejection below used to leave the form open with no feedback at
  // all, which is how a bad payload looks identical to "nothing happened".
  try {
    if (editingId !== null) {
      const payload = buildPayload({ forUpdate: true });
      const updated = await api(`/todos/${editingId}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
      });
      const idx = todos.findIndex(t => t.id === editingId);
      if (idx !== -1) todos[idx] = updated;
      closeForm();
      return;
    }

    const payload = buildPayload({ forUpdate: false });
    const created = await api('/todos', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    todos.unshift(created);
    // Saved to the other side: go there, so it doesn't look like it vanished.
    if (activeSpace() !== 'all' && created.space !== activeSpace()) setSpace(created.space);

    const targetFilter = isSomeday(created) ? 'someday' : 'active';
    if (filter !== targetFilter) {
      filter = targetFilter;
      document.querySelector('.tab.active').classList.remove('active');
      document.querySelector(`[data-filter="${targetFilter}"]`).classList.add('active');
    }
    closeForm();
  } catch (err) {
    newRecurUnit.setCustomValidity('');
    newTitle.setCustomValidity(err.message || 'Could not save. Please try again.');
    newTitle.reportValidity();
    newTitle.setCustomValidity('');
  }
});

// ---------------------------------------------------------------------------
// Push notifications
// ---------------------------------------------------------------------------

function urlBase64ToUint8Array(b64) {
  const padding = '='.repeat((4 - b64.length % 4) % 4);
  const base64 = (b64 + padding).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(base64);
  return Uint8Array.from([...raw].map(c => c.charCodeAt(0)));
}

const notifBanner = document.getElementById('notif-banner');

const isStandalone = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent);
const isAndroid = /Android/.test(navigator.userAgent);
const isIOSSafari = isIOS && !/CriOS|FxiOS|EdgiOS|OPiOS|YaBrowser/i.test(navigator.userAgent);

// ---------------------------------------------------------------------------
// Install guide overlay
// ---------------------------------------------------------------------------

const installGuide = document.getElementById('install-guide');
const INSTALL_DISMISS_KEY = 'markd_install_dismissed';

let deferredInstallPrompt = null;
let installGuideShown = false;

window.addEventListener('beforeinstallprompt', e => {
  e.preventDefault();
  deferredInstallPrompt = e;
  // If overlay isn't shown yet and we're on a mobile platform, show the native variant now
  if (!installGuideShown && !isStandalone && !localStorage.getItem(INSTALL_DISMISS_KEY) && (isAndroid || sessionStorage.getItem('install_force'))) {
    showInstallGuide('native');
  }
});

window.addEventListener('appinstalled', () => {
  hideInstallGuide();
  localStorage.setItem(INSTALL_DISMISS_KEY, '1');
});

function showInstallGuide(variant) {
  if (!installGuide) return;
  installGuide.querySelectorAll('.install-variant').forEach(v => {
    v.hidden = v.dataset.variant !== variant;
  });
  installGuide.hidden = false;
  installGuide.setAttribute('aria-hidden', 'false');
  installGuideShown = true;
}

function hideInstallGuide() {
  if (!installGuide) return;
  installGuide.hidden = true;
  installGuide.setAttribute('aria-hidden', 'true');
  installGuideShown = false;
}

if (installGuide) {
  installGuide.addEventListener('click', async e => {
    const action = e.target.closest('[data-action]')?.dataset.action;
    if (!action) return;
    if (action === 'dismiss') {
      localStorage.setItem(INSTALL_DISMISS_KEY, '1');
      sessionStorage.removeItem('install_force');
      hideInstallGuide();
    } else if (action === 'install-native') {
      if (!deferredInstallPrompt) return;
      const evt = deferredInstallPrompt;
      deferredInstallPrompt = null;
      try {
        await evt.prompt();
        await evt.userChoice;
      } catch {}
      hideInstallGuide();
    }
  });
}

function maybeShowInstallGuide() {
  if (!installGuide || isStandalone || installGuideShown) return;
  const forced = sessionStorage.getItem('install_force');
  if (!forced && localStorage.getItem(INSTALL_DISMISS_KEY)) return;

  if (isIOSSafari) {
    showInstallGuide('safari');
  } else if (isIOS) {
    showInstallGuide('not-safari');
  } else if (isAndroid) {
    // Wait briefly for beforeinstallprompt; if it fires, the listener shows 'native'. Otherwise fall back to manual.
    setTimeout(() => {
      if (!installGuideShown && !isStandalone) showInstallGuide('android-manual');
    }, 1500);
  }
  // Desktop: don't auto-show unless beforeinstallprompt fires AND user forced it via settings
}

maybeShowInstallGuide();

function hideBanner() {
  notifBanner.hidden = true;
  notifBanner.innerHTML = '';
}

function showInstallBanner() {
  notifBanner.hidden = false;
  notifBanner.className = 'notif-banner is-install';
  notifBanner.innerHTML = `
    <div class="notif-banner-text">
      <strong>Install to get reminders</strong>
      <span>iOS only sends notifications from installed apps. Tap the <b>Share</b> icon below, then <b>Add to Home Screen</b>.</span>
    </div>
  `;
}

function showEnableBanner(onEnable) {
  notifBanner.hidden = false;
  notifBanner.className = 'notif-banner';
  notifBanner.innerHTML = `
    <div class="notif-banner-text">
      <strong>Turn on reminders</strong>
      <span>Get pushed when your tasks are due, even when the app is closed.</span>
    </div>
    <button type="button" class="notif-banner-cta">Enable</button>
  `;
  notifBanner.querySelector('.notif-banner-cta').addEventListener('click', onEnable);
}

async function setupPush() {
  // iOS Safari (not installed) — has no Notification API at all. Push the install path.
  if (isIOS && !isStandalone) {
    // If the install overlay is showing or about to show, it covers this — don't double up.
    if (installGuideShown || !localStorage.getItem(INSTALL_DISMISS_KEY)) {
      hideBanner();
    } else {
      showInstallBanner();
    }
    return;
  }

  if (!('Notification' in window) || !('serviceWorker' in navigator)) return;
  if (Notification.permission === 'denied') { hideBanner(); return; }

  let reg;
  try { reg = await navigator.serviceWorker.ready; } catch { return; }
  if (!reg.pushManager) return;

  let { publicKey } = await api('/push/vapid-public-key').catch(() => ({}));
  if (!publicKey) return;

  const keyBytes = urlBase64ToUint8Array(publicKey);

  if (Notification.permission === 'granted') {
    try {
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes });
      await api('/push/subscribe', { method: 'POST', body: JSON.stringify(sub.toJSON()) }).catch(() => {});
      hideBanner();
      return;
    } catch {
      const stale = await reg.pushManager.getSubscription().catch(() => null);
      if (stale) await stale.unsubscribe().catch(() => {});
    }
  }

  showEnableBanner(async () => {
    const perm = await Notification.requestPermission();
    if (perm !== 'granted') { hideBanner(); return; }
    try {
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes });
      await api('/push/subscribe', { method: 'POST', body: JSON.stringify(sub.toJSON()) });
      hideBanner();
    } catch (e) {
      console.error('Push subscribe failed', e);
    }
  });
}

document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    filter = btn.dataset.filter;
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    render();
  });
});

const versionEl = document.getElementById('version');
if (versionEl) versionEl.textContent = VERSION;

// ---------------------------------------------------------------------------
// Polling — keep the list fresh across devices
// ---------------------------------------------------------------------------

const POLL_MS = 10000;
let pollTimer = null;

function isUserBusy() {
  return !formSheet.hidden || !nowSheet.hidden || !!document.querySelector('.toast');
}

async function poll() {
  if (document.hidden || isUserBusy() || pendingToggle || pendingDelete) return;
  try { await load(); } catch {}
  loadProgress();
}

function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(poll, POLL_MS);
}

// Auto-update: detect when a new SW takes over and reload immediately
// (or defer until the user is no longer mid-edit / has no pending undo)
let pendingReload = false;
function maybeReloadForUpdate() {
  if (!pendingReload) return;
  if (isUserBusy()) return;
  location.reload();
}
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    pendingReload = true;
    maybeReloadForUpdate();
  });
}

// Belt-and-braces: explicit /version check. iOS Safari sometimes refuses
// to honor SW lifecycle updates; if we see a server version mismatch we
// unregister all SWs and force a hard reload.
async function checkServerVersion() {
  try {
    const res = await fetch('/version?_=' + Date.now(), { cache: 'no-store' });
    if (!res.ok) return;
    const { version } = await res.json();
    if (!version || version === VERSION) return;
    if (isUserBusy()) { pendingReload = true; return; }
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map(r => r.unregister()));
    }
    location.reload();
  } catch {}
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    return;
  }
  // If a new SW took over since we last looked, reload now (unless mid-edit)
  maybeReloadForUpdate();
  if (pendingReload) return;
  // Also do an explicit server-version check (covers iOS Safari)
  checkServerVersion();
  // Otherwise, kick the SW to check for updates and resume polling
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.ready.then(reg => reg.update().catch(() => {})).catch(() => {});
  }
  poll();
  startPolling();
});

load();
loadProgress();
setupPush();
startPolling();
checkServerVersion();  // also check on startup
syncTimezone();        // tell the server our IANA TZ for the daily overdue check

async function syncTimezone() {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (!tz) return;
    const current = await api('/api/settings');
    if (current && current.timezone === tz) return;
    await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ timezone: tz }) });
  } catch {}
}

// Keep running timers on the list current.
setInterval(() => {
  if (todos.some(t => t.started_at && !t.done) && formSheet.hidden) render();
}, 60000);
