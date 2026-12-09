#!/usr/bin/env python3
"""Cron script: run every minute to send each user's daily pushes.

Two daily pushes, each at its own local time from the user's settings:

- the overdue nag: ONE bundled push listing deadlines that have passed;
  silent if there are none — this is a nag, not a daily digest;
- the streak reminder: one push if today is still short of the daily target
  and, with something on the list today, the streak would break at midnight.

If both land in the same minute they go out as a single push. A timed task
falling due in that minute is folded in too, rather than pushed separately —
see overdue.py. Markd never sends a user more than one push at a time.
"""
import json

import cronlib
from cronlib import log

cronlib.exit_unless_push_configured()

from app import app
from database import db
import progress
from overdue import (daily_push_settings, mark_listed_as_notified, nag_due_now,
                     overdue_for_user, streak_reminder_due_now, timed_due_now, user_tz)
from push import bundle_body, send_to_user
import scheduling


def compose(overdue, due_now, at_risk):
    """(title, body) for one push. `at_risk` is (streak, minutes left) or None."""
    if not overdue and at_risk:
        streak, left = at_risk
        body = f"{left} min more today keeps it going"
        if due_now:
            body = f"Due now: {bundle_body([t.title for t in due_now])} · {body}"
        return f"🔥 Keep your {streak}-day streak", body
    title = "1 overdue task" if len(overdue) == 1 else f"{len(overdue)} overdue tasks"
    body = bundle_body([t.title for t in overdue] + [f"{t.title} (due now)" for t in due_now])
    if at_risk:
        streak, left = at_risk
        body += f" · 🔥 {left} min more today keeps your {streak}-day streak"
    return title, body


def run():
    with app.app_context():
        now_utc = scheduling.now_utc()

        all_settings = daily_push_settings()
        if not all_settings:
            return

        considered = fired = 0
        for s in all_settings:
            tz = user_tz(s)
            if tz is None:
                log(f"  user {s.user_id}: bad timezone {s.timezone!r} — skipping")
                continue

            nag_day = nag_due_now(s, now_utc)
            streak_day = streak_reminder_due_now(s, now_utc)
            if nag_day is None and streak_day is None:
                continue

            considered += 1
            today_local = nag_day or streak_day
            overdue = overdue_for_user(s.user_id, today_local, now_utc) if nag_day else []
            at_risk = None
            if streak_day:
                p = progress.summary(s.user_id, tz, s.daily_target_minutes or 30, today=streak_day)
                if p["streak_at_risk"]:
                    at_risk = (p["streak"], p["target_minutes"] - p["today_minutes"])

            # Stamp the dates either way, so the remaining ticks inside this
            # minute do not re-check the same user.
            if nag_day:
                s.last_overdue_check_date = nag_day
            if streak_day:
                s.last_streak_reminder_date = streak_day

            if not overdue and not at_risk:
                log(f"  user {s.user_id}: nothing overdue, streak not at risk — silent")
                continue

            listed = {t.id for t in overdue}
            due_now = [t for t in timed_due_now(s.user_id, now_utc) if t.id not in listed]
            title, body = compose(overdue, due_now, at_risk)
            payload = json.dumps({"title": title, "body": body,
                                  "tag": f"daily-{today_local.isoformat()}"})
            delivered, total = send_to_user(s.user_id, payload, log=log)
            if delivered > 0 or total == 0:
                mark_listed_as_notified(overdue + due_now, now_utc)
            log(f"  user {s.user_id}: {title!r} / {body!r} -> {delivered}/{total} sub(s)")
            fired += 1

        db.session.commit()
        if considered:
            log(f"run: {len(all_settings)} enabled, {considered} due-this-minute, {fired} push(es) fired")


if __name__ == "__main__":
    run()
