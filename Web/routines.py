"""Routines: repeats that roll over instead of waiting to be done.

A missed routine is let go when its next occurrence comes round. The same row
moves to that date, so there is only ever one of each and nothing piles up in
Done. Its calendar is kept (a Sunday chore stays on Sundays) until it's
actually done, which counts from that day like any flexible repeat.

Runs whenever todos are read rather than from cron: routines never push, so
nothing needs them moved until someone looks.
"""

import scheduling
from database import db
from models import Todo
from recurrence import next_due_date


def current_occurrence(due, today, interval, unit, days_csv):
    """The latest occurrence on or before `today`, or `due` if none has passed."""
    while True:
        nxt = next_due_date(due, interval, unit, days_csv)
        if nxt > today or nxt <= due:
            return due
        due = nxt


def roll_over(user_id: int, tz) -> int:
    """Move the user's missed routines on to their current occurrence."""
    today = scheduling.today_in(tz)
    moved = 0
    for t in Todo.query.filter_by(user_id=user_id, done=False, routine=True).all():
        due = scheduling.local_date_of(t.due_at, t.due_on, tz)
        if due is None or due >= today or not t.recurrence_unit:
            continue
        # Being done right now: don't move it from under them.
        if t.started_at and scheduling.local_date_of(t.started_at, None, tz) == today:
            continue
        current = current_occurrence(due, today, t.recurrence_interval,
                                     t.recurrence_unit, t.recurrence_days)
        if current == due:
            continue
        t.due_at, t.due_on = scheduling.due_fields(
            current, scheduling.local_time_of(t.due_at, tz), tz)
        t.started_at = None
        moved += 1
    if moved:
        db.session.commit()
    return moved
