# Markd

**URL:** https://markd.appfoundry.cc
**Repo:** github.com/dezgo/markd
**Stack:** Flask 3, SQLAlchemy, SQLite, vanilla JS PWA (no build step), Gunicorn, Resend, Web Push
**Hosting:** do-personal (DigitalOcean), Nginx → unix socket; push to `main` auto-deploys

## What It Does

A to-do / reminders app. Tasks with due dates and times, notes, and repeats (every N days/weeks,
chosen weekdays, last or second-last weekday of the month, last day of the month). Push
notifications when a task falls due, plus an overdue nag. They're always bundled, never more than
one push at a time. Email reminders: mail sent to `3days@fu.appfoundry.cc` (any time word) becomes a
task that's emailed back when due and ticks itself off (`followups.py`). Multi-user accounts (email + password). There's also a REST API (`X-API-Key`)
for other tools to add tasks.

Used by Derek and a handful of family members.

## Current State

Live and stable at **v76** (2026-11-28).

Recent:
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

- [ ] Email reminders need the one-off Resend receiving setup (`Web/deploy/README.md`, "Email
  reminders"): add `fu.appfoundry.cc` in Resend with receiving on, its MX in Cloudflare, and
  `email.received` on the existing webhook. Then send a real test to `1min@`.
- [ ] Done tasks can't be duplicated. Done rows aren't tappable, so there's no way to redo a finished
  task from it. Needs a visible way in, not a hidden tap target.
- [ ] `deploy.sh`'s "only deploy from main" guard has never been tested end to end on prod.
- [ ] Delete the two merged remote branches `restructure/monorepo` and `backend/scaffold`.

Deliberately left as-is:
- Signup says "an account with that email already exists". That reveals which addresses have
  accounts, but hiding it makes the form worse to use, and it's rate-limited.

## History

Session journals for 2026-08-07 and 2026-08-12 are in `docs/logs/` (retired; this file replaced them).
