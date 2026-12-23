# Markd

**URL:** https://markd.appfoundry.cc
**Repo:** github.com/dezgo/markd
**Stack:** Flask 3, SQLAlchemy, SQLite, vanilla JS PWA (no build step), Gunicorn, Postie (Derek's own mail service: sending since 2026-12-09, reminder mail received since 2026-12-11), Web Push
**Hosting:** do-personal (DigitalOcean), Nginx → unix socket; push to `main` auto-deploys

## What It Does

A to-do / reminders app. Tasks with due dates and times, notes, and repeats (every N days/weeks,
chosen weekdays, last or second-last weekday of the month, last day of the month). Push
notifications when a task falls due, plus an overdue nag. They're always bundled, never more than
one push at a time. Email reminders: mail sent to `3days@fu.appfoundry.cc` (any time word) becomes a
task that's emailed back when due and ticks itself off (`followups.py`). Multi-user accounts (email + password). There's also a REST API (`X-API-Key`)
for other tools to add tasks.

**AI-assistant connector (v79, 2026-12-04):** `https://markd.appfoundry.cc/mcp` lets Claude and
ChatGPT list, add, edit and tick off todos (no delete), signing in through Markd's own OAuth
(`oauth.py`, `routes/oauth.py`, consent page `templates/oauth_consent.html`). Tools in
`mcp_tools.py` take and return the owner's LOCAL date/time and convert to the API's UTC pair; writes
go through `create_for`/`update_for` in `routes/todos.py`, the same code as the REST API. A
retried add within 10 minutes returns the todo it already made. Settings → AI assistants shows the
address and disconnects. Each call logs a `mcp: user=… tool=…` line to stderr. Same design as
MealOps' and Tickd's connectors — keep the OAuth rules in step.

Used by Derek and a handful of family members.

## Current State

Live at **v91** (2026-12-23). A follow-up from Derek's work address was tested end to end that day.

The sign-up CAPTCHA (Turnstile) is on since 2026-12-23. It had never been on: both keys in the prod
`.env` were `""`. The widget is "Markd" in the "Derek" Cloudflare account. On the server, `.env`,
`markd.db` and `backups/` are readable only by `derek`.

Recent:
- v91: **Routines.** A repeat can be ticked "Routine" (`Todo.routine`): nice to do, not a must. Missed,
  it rolls over to its current occurrence by itself (`routines.py`, run whenever todos are read; the
  same row moves, so nothing piles up). It never pushes, doesn't count as "on the list" for the streak,
  and sits in its own folded section at the bottom, out of the groups and counts. Minutes still count
  when it's done. Can't also be a deadline. REST + connector take `routine`. Why: Derek's cleaning
  chores were swamping his real to-dos and putting him off opening the app.
- v90: adding an address says to check the spam folder too (Derek's first confirmation landed there,
  with SPF, DKIM and DMARC all passing).
- v89: **Home and Work.** Settings → Email addresses adds up to 5 more addresses (`UserAddress`,
  `routes/addresses.py`), each confirmed by a link and marked Home or Work; the sign-in address is
  always Home. Follow-ups work from any of them and are emailed back to the one they came from.
  A work address's follow-up stores **only the subject and a Gmail link** (Derek's call: work mail can
  hold customer details), and Markd tells Postie to drop its copy straight away
  (`DELETE /emails/receiving/{id}`) instead of after 30 days. Every task has `space` (home/work, default
  home; REST + connector). An All/Home/Work switch, a Work tag and a form field appear only once there's a
  confirmed work address or a work task. Waiting follow-ups are hidden from the list until due ("Show N
  email follow-ups waiting") and don't count as "on the list" for the streak. An unknown sender who passes
  DKIM/DMARC now gets one "not set up" reply a day (max 20 a day overall) rather than silence.
  Left out on purpose: work hours, muting work pushes, separate settings per side.
- v88: **Repeats say when they were last done** ("last done 4 days ago" on the row), so a chore
  that has come round early shows it. `Todo.last_done()` walks `spawned_from_id` back past skips;
  `updated_at` stands in for completions before v82 kept `done_at`.
- v87: **Clearing the list is a win, however quick** (Derek's call). A busy day where everything on
  the list was ticked off that day (nothing carried over, nothing skipped) counts as won for the
  streak, the week's wins and the streak reminder. `progress.list_days` returns (busy, cleared);
  `/todos/progress` adds `cleared`; the Today strip says "Today's a win ✅ List cleared".
- v86: **Rest days hold the streak + a streak reminder.** A day with nothing on the list (nothing
  due that day and nothing left over from before; Someday tasks don't count) neither breaks nor
  adds to the streak (`progress.list_days`). A task is "on the list" from its due date
  (or the day it was added, if later) to the day it was ticked off or skipped; ticked early = never
  due. Skipping doesn't make a rest day. `/todos/progress` adds `rest_day` and `streak_at_risk`; the
  Today strip says "Nothing due today, streak is safe". Settings → Streak reminder (on, 18:00 by
  default): one push at that time if `streak_at_risk`, sent by `send_overdue_check.py` alongside
  the deadline nag; same minute as the nag = one combined push, and a timed task due that minute
  is folded in (`overdue.timed_due_now`), so still never two pushes at once.
- v85: **Tick-off toast shows the time it'll count and lets you change it.** Bigger toast, 6 s
  countdown, "Done · <title>  [⏱ 15 min] [Undo]". Tapping the time pauses the countdown and opens
  chips (5/15/30/1 h, own number, Don't count); the pick is sent with the tick as
  `minutes_spent` + `remember_minutes`, which also sets the task's estimate before the next repeat
  is spawned, so the new time sticks. "Don't count" (0) doesn't touch the estimate. No time set ->
  the pill reads "Add time"; leaving it still falls back to the Today strip's "how long?" ask.
- v84: **Start timer + Skip + repeats learn their time.** In a task's edit sheet: "Start now"
  (`started_at`) and, for repeats, "Skip this one". Ticking a started task records the timer as its
  minutes (capped at 600) and the Today strip asks to confirm or correct it (`check_minutes`), since
  a timer can't tell work from procrastination. Skip = done + `skipped`, 0 minutes, next one
  spawned; untick undoes it. A repeat with no "takes about" takes the first "how long?" answer as
  its estimate, so the next one counts without asking (0 / "Don't count" teaches nothing; the
  strip's old "Skip" chip is now "Don't count"). Connector: `skip` on markd_complete_todo.
  Kept deliberately small: Derek wants Markd to stay a to-do app, not become a
  productivity/rewards app — weigh any new tally/timer feature against that.
- v83: "how long did it take?" moved out of the undo toast (its countdown read as undo, so Derek
  ignored it) into the Today strip, where it stays until answered or skipped (`needs_minutes`).
- v82: **flexible by default, deadlines opt-in, effort tally.** Every task is flexible unless its
  "Deadline" box is ticked (`Todo.deadline`). A flexible task past its date sits in a folded
  "Ready when you are · N" group, not Overdue, and never goes in the daily nag. Only deadlines
  go overdue. A flexible "every N" repeat counts from the day it was done (`_spawn_next`).
  Weekday-pinned and month-rule repeats keep their days but skip the one just done, even when it
  was done early. Ticking records `done_at` + `minutes_spent` (the estimate, or a 5/15/30/1 h
  chip in the toast). A strip at the top shows today's minutes against the daily target
  (Settings, default 30), this week's total and the streak (`progress.py`,
  `GET /todos/progress`). "Takes about" is now its own field, not tied to "Suggest when I have
  time". The connector takes `deadline` on add/edit and `minutes` on complete.
- v81: empty screen says "no tasks set up yet" when nothing is tagged in that category.
- v80: **"What can I do now?"** button on the main screen. Pick House or ComputerWhiz and 5/15/30
  min; it shows one opted-in task that fits (overdue first, then dated, then undated, then oldest).
  Done = the normal tick (undo toast, repeats spawn as usual, the next instance stays opted in);
  Something else = next in the list, every one shown before any repeats; Later = close, task untouched.
  Opt a task in from its edit screen ("Suggest when I have time" + estimate). Code: `suggest.py`,
  `GET /todos/suggestions`, columns `suggest_category` + `estimate_minutes` (added on boot).
  Not yet in the AI connector's tools.
- v78: moving a task that has already reminded you re-arms its reminder for the new time
- v77: `keep` in a reminder address (`3days-keep@`) leaves the task open after it is emailed back
- v76: email reminders (`3days@fu.appfoundry.cc`), FollowUpThen-style. Replying with a time snoozes.
- v75: web addresses in a task's title or notes are tappable links (open in a new tab)
- v74: a task due in the same minute as the overdue nag folds into the nag
- v71–v73: "last day of month" repeat; monthly repeats now actually come back after being ticked
- Signup defences (Turnstile, honeypot, rate limits in the app), bot-account cleanup, nightly purge
  of unverified signups, emailed links that don't act on a plain GET (mail scanners)
- 2026-11-09: nginx rate limit on signup/login/forgot-password/resend-verification applied on the
  live server (10 a minute per address, burst 5). The live file is Certbot-managed, so it's a hand
  merge of `Web/deploy/nginx-markd.conf`, not a copy. Backup of the old file:
  `/etc/nginx/sites-available/markd.bak-20261109`.

Deploy runbook: `Web/deploy/README.md`.

## To Do

- [ ] 6 tests (`test_flexible.py`, `test_suggest.py`) fail when run before 11am Sydney time, when the
  local and UTC dates differ. They pass with `TZ=UTC`.

- [ ] Done tasks can't be duplicated. Done rows aren't tappable, so there's no way to redo a finished
  task from it. Needs a visible way in, not a hidden tap target.
- [ ] `deploy.sh`'s "only deploy from main" guard has never been tested end to end on prod.
- [ ] Delete the two merged remote branches `restructure/monorepo` and `backend/scaffold`.

- [ ] "What can I do now?" next iterations (deferred from v80): smarter ranking from what's been
  done recently, and suggest/estimate fields in the AI connector. (Splitting big chores into small
  jobs was tried by hand and dropped: it swamped the list, hence Routines.) (Completion-based scheduling and the weekly tally shipped in v82.)
- [ ] Once answered, a done task's minutes can only be corrected through the API
  (`PATCH minutes_spent`); done rows aren't tappable (same gap as duplicating). Before the tick
  lands, the toast's time pill now covers it (v85).
- [ ] Routines (v91) have only rolled over in tests. After Sun 3 Jan 2027, check that a missed "Basic
  clean" (due 27 Dec) shows the new date, once, with nothing added to Done.
- [ ] "What can I do now?" only goes up to 30 minutes, so the hour-long cleaning routines never come up.
- [ ] On a phone-width screen the "Repeats" unit dropdown in the edit form runs off the right edge.
- [ ] Pressing Escape while the tick-off toast's time picker is open undoes the tick (keyboard only).

Deliberately left as-is:
- Signup says "an account with that email already exists". That reveals which addresses have
  accounts, but hiding it makes the form worse to use, and it's rate-limited.

## History

Session journals for 2026-08-07 and 2026-08-12 are in `docs/logs/` (retired; this file replaced them).
