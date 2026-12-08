"""The daily effort tally: did today count as a win?

A day is judged by the minutes of to-do effort put in, not by how many tasks
are left. Each ticked-off task carries the minutes it earned (Todo.minutes_spent,
from the client or the task's estimate) and when it was done (Todo.done_at, UTC).
Days are the owner's local days; weeks start on Monday.
"""

from datetime import date, datetime, timedelta

import scheduling
from models import Todo

#: How far back a streak is counted. Older wins don't change today's screen.
STREAK_LOOKBACK_DAYS = 120


def minutes_by_day(user_id: int, tz, since_local: date) -> dict:
    """{local date: minutes} for tasks ticked off on or after `since_local`."""
    since_utc = scheduling.due_fields(since_local, datetime.min.time(), tz)[0]
    rows = Todo.query.filter(
        Todo.user_id == user_id,
        Todo.done == True,  # noqa: E712
        Todo.done_at != None,  # noqa: E711
        Todo.done_at >= since_utc,
    ).with_entities(Todo.done_at, Todo.minutes_spent).all()
    out: dict = {}
    for done_at, minutes in rows:
        day = scheduling.local_date_of(done_at, None, tz)
        out[day] = out.get(day, 0) + (minutes or 0)
    return out


def summary(user_id: int, tz, target: int, today: date | None = None) -> dict:
    today = today or scheduling.today_in(tz)
    by_day = minutes_by_day(user_id, tz, today - timedelta(days=STREAK_LOOKBACK_DAYS))
    week_start = today - timedelta(days=today.weekday())

    # Today still in progress doesn't break a streak; it only extends it once won.
    streak = 0
    day = today if by_day.get(today, 0) >= target else today - timedelta(days=1)
    while by_day.get(day, 0) >= target:
        streak += 1
        day -= timedelta(days=1)

    today_minutes = by_day.get(today, 0)
    since_utc = scheduling.due_fields(today, datetime.min.time(), tz)[0]
    # Ticked off today with no minutes: the strip keeps asking until answered,
    # rather than a toast that disappears unnoticed.
    unanswered = Todo.query.filter(
        Todo.user_id == user_id,
        Todo.done == True,  # noqa: E712
        Todo.done_at >= since_utc,
        Todo.minutes_spent == None,  # noqa: E711
    ).order_by(Todo.done_at).all()
    # Ticked off today on a running timer: counted already, but the owner
    # confirms or corrects the time, since the timer can't tell work from
    # procrastination.
    timed = Todo.query.filter(
        Todo.user_id == user_id,
        Todo.done == True,  # noqa: E712
        Todo.done_at >= since_utc,
        Todo.started_at != None,  # noqa: E711
    ).order_by(Todo.done_at).all()
    return {
        "needs_minutes": [{"id": t.id, "title": t.title} for t in unanswered],
        "check_minutes": [{"id": t.id, "title": t.title, "minutes": t.minutes_spent} for t in timed],
        "today": today.isoformat(),
        "today_minutes": today_minutes,
        "target_minutes": target,
        "won": today_minutes >= target,
        "week_minutes": sum(m for d, m in by_day.items() if d >= week_start),
        "week_wins": sum(1 for d, m in by_day.items() if d >= week_start and m >= target),
        "streak": streak,
    }
