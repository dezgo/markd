"""The daily effort tally: did today count as a win?

A day is judged by the minutes of to-do effort put in, not by how many tasks
are left. Each ticked-off task carries the minutes it earned (Todo.minutes_spent,
from the client or the task's estimate) and when it was done (Todo.done_at, UTC).
Days are the owner's local days; weeks start on Monday.

A day with nothing on the list (nothing due that day and nothing left over
from before) is a rest day: it neither breaks the streak nor adds to it.
A day whose list was cleared (everything on it ticked off that day, none
skipped) is a win however few minutes it took.
"""

from datetime import UTC, date, datetime, timedelta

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


def _local_day(dt, tz):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(tz).date()


def list_days(user_id: int, tz, since_local: date, today: date):
    """(busy, cleared): local days from `since_local` to `today` when the list
    had something due, and the busy days whose list was cleared.

    A task was on the list each day from its due date (or the day it was added,
    if later) up to and including the day it was ticked off or skipped, or up
    to today if it's still open. Ticked off before its date: never due. Tasks
    with no date (Someday) and routines never count; a deleted task is forgotten.

    A day isn't cleared if anything on it was carried into the next day, is
    still open, or was skipped that day.
    """
    since_utc = scheduling.due_fields(since_local, datetime.min.time(), tz)[0]
    rows = Todo.query.filter(
        Todo.user_id == user_id,
        (Todo.due_at != None) | (Todo.due_on != None),  # noqa: E711
        # Routines are optional, so they can't make a day busy or stop it being cleared.
        Todo.routine == False,  # noqa: E712
        # An email follow-up still waiting is hidden from the list, so it can't
        # be what stops the day being cleared.
        (Todo.done == True) | (Todo.email_followup == False),  # noqa: E712
        (Todo.done == False) | (Todo.done_at >= since_utc),  # noqa: E712
    ).with_entities(Todo.due_at, Todo.due_on, Todo.created_at, Todo.done, Todo.done_at,
                    Todo.skipped).all()
    days: set = set()
    carried: set = set()
    for due_at, due_on, created_at, done, done_at, skipped in rows:
        start = scheduling.local_date_of(due_at, due_on, tz)
        if created_at is not None:
            start = max(start, _local_day(created_at, tz))
        start = max(start, since_local)
        finished = done and done_at is not None
        end = min(_local_day(done_at, tz) if finished else today, today)
        d = start
        while d <= end:
            days.add(d)
            if d < end or not finished or skipped:
                carried.add(d)
            d += timedelta(days=1)
    return days, days - carried


def summary(user_id: int, tz, target: int, today: date | None = None) -> dict:
    today = today or scheduling.today_in(tz)
    since = today - timedelta(days=STREAK_LOOKBACK_DAYS)
    by_day = minutes_by_day(user_id, tz, since)
    busy, cleared = list_days(user_id, tz, since, today)

    def won(day):
        return by_day.get(day, 0) >= target or day in cleared

    week_start = today - timedelta(days=today.weekday())

    # Today still in progress doesn't break a streak; it only extends it once
    # won. A rest day before it holds the streak without adding to it.
    streak = 0
    day = today if won(today) else today - timedelta(days=1)
    while day >= since:
        if won(day):
            streak += 1
        elif day in busy:
            break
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
        "won": won(today),
        "cleared": today in cleared,
        "week_minutes": sum(m for d, m in by_day.items() if d >= week_start),
        "week_wins": sum(1 for i in range((today - week_start).days + 1)
                         if won(week_start + timedelta(days=i))),
        "streak": streak,
        # Nothing on the list today: the streak is safe whatever happens.
        "rest_day": today not in busy,
        "streak_at_risk": streak > 0 and not won(today) and today in busy,
    }
