"""The tools an AI assistant (Claude, ChatGPT) sees when Markd is connected.

Writes go through routes/todos.py's create_for / update_for, the same code as
the REST API, so recurrence, reminders and "ticking a repeat makes the next
one" all behave exactly as they do in the app.

Dates and times here are the owner's LOCAL wall time (their timezone in
settings). The REST API's due_date + due_time pair means UTC; this module is
the one place that converts, so an assistant saying "5pm" gets 5pm.

There is deliberately no delete tool.
"""

from datetime import date, timedelta
from typing import Any

import progress
import routines
import scheduling
from database import db
from models import SPACES, Todo, UserSettings
from routes.todos import _BadRequest, _user_tz, create_for, update_for

WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]  # JS numbering, as stored
UNITS = ["days", "weeks", "months", "years"]
#: A retried add inside this window returns the todo it already made.
DUPLICATE_WINDOW = timedelta(minutes=10)


class ToolError(Exception):
    """A problem the assistant should see and explain, rather than a crash."""


_REPEAT = {
    "type": ["object", "null"],
    "description": (
        "How it repeats. One of: {every: N, unit: days|weeks|months|years}; "
        "{weekdays: [mon, wed, fri]}; {rule: last_day_of_month}; "
        "{rule: last_weekday_of_month | second_last_weekday_of_month, weekday: fri}. "
        "null stops it repeating (update only)."
    ),
    "properties": {
        "every": {"type": "integer", "minimum": 1},
        "unit": {"type": "string", "enum": UNITS},
        "weekdays": {"type": "array", "items": {"type": "string", "enum": WEEKDAYS}},
        "rule": {"type": "string", "enum": ["last_day_of_month", "last_weekday_of_month",
                                            "second_last_weekday_of_month"]},
        "weekday": {"type": "string", "enum": WEEKDAYS},
    },
    "additionalProperties": False,
}

_FIELDS = {
    "title": {"type": "string", "maxLength": 500},
    "notes": {"type": "string", "maxLength": 5000},
    "due_date": {"type": ["string", "null"], "format": "date",
                 "description": "YYYY-MM-DD in the person's own timezone. Omit for no date."},
    "due_time": {"type": ["string", "null"], "pattern": "^([01]?\\d|2[0-3]):[0-5]\\d$",
                 "description": "HH:MM, 24-hour, the person's LOCAL time. A time gets a push "
                                "reminder; a date without one is all-day and doesn't."},
    "repeat": _REPEAT,
    "deadline": {"type": "boolean",
                 "description": "True only for a real cut-off (a bill, a renewal). Default false: the date "
                                "is a suggestion, a missed one is 'ready' rather than overdue, and a repeat "
                                "counts from the day it was done. Only deadlines go overdue and nag."},
    "routine": {"type": "boolean",
                "description": "For a repeating chore that matters less than a to-do, such as cleaning. If "
                               "missed it rolls over to the next occurrence by itself, it never reminds or "
                               "nags, and it sits in its own section. Needs repeat; can't also be a deadline. "
                               "Default false."},
    "space": {"type": "string", "enum": list(SPACES),
              "description": "Whether it belongs to the person's home or work life. Default home."},
}

_READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "markd_list_todos",
        "title": "List todos",
        "description": (
            "The person's todos in Markd, soonest first, undated last. Open ones only unless "
            "include_done. Dates and times are in their local timezone."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Matched against title and notes."},
                "due_by": {"type": "string", "format": "date",
                           "description": "Only todos due on or before this local date (includes overdue)."},
                "include_done": {"type": "boolean"},
                "space": {"type": "string", "enum": list(SPACES),
                          "description": "Only home or only work todos. Omit for both."},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "List todos", **_READ},
    },
    {
        "name": "markd_add_todo",
        "title": "Add a todo",
        "description": (
            "Add a todo. If an identical open todo was added in the last 10 minutes it is "
            "returned instead, so retrying is safe."
        ),
        "inputSchema": {"type": "object", "properties": _FIELDS, "required": ["title"],
                        "additionalProperties": False},
        "annotations": {"title": "Add a todo", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "markd_complete_todo",
        "title": "Tick off a todo",
        "description": (
            "Tick a todo off (done=true, the default) or untick it. Ticking a repeating todo "
            "creates its next occurrence. minutes is how long it took, for the person's daily "
            "effort tally (defaults to the timer if they started one, else the todo's estimate); "
            "the result includes today's tally. skip=true lets a repeating todo go without doing "
            "it: the next occurrence comes as usual and no minutes count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"todo_id": {"type": "integer"}, "done": {"type": "boolean"},
                           "minutes": {"type": "integer", "minimum": 0, "maximum": 600},
                           "skip": {"type": "boolean"}},
            "required": ["todo_id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Tick off a todo", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "markd_update_todo",
        "title": "Update a todo",
        "description": (
            "Change a todo's title, notes, due date/time, repeat, deadline or routine flag. Only the fields sent change; "
            "notes replaces the whole note. Send due_date null to clear the date and time."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"todo_id": {"type": "integer"}, **_FIELDS},
            "required": ["todo_id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Update a todo", "readOnlyHint": False, "destructiveHint": True,
                        "idempotentHint": True, "openWorldHint": False},
    },
]


# ------------------------------------------------------------------- helpers


def _repeat_text(t: Todo) -> str | None:
    unit = t.recurrence_unit
    if not unit:
        return None
    if unit == "monthly-lastday":
        return "last day of each month"
    if unit in ("monthly-last", "monthly-2last"):
        nth = "last" if unit == "monthly-last" else "second-last"
        return f"{nth} {WEEKDAYS[int(t.recurrence_days)]} of each month"
    if unit == "weeks" and t.recurrence_days:
        return "every " + ", ".join(WEEKDAYS[int(d)] for d in t.recurrence_days.split(",") if d)
    n = t.recurrence_interval or 1
    return f"every {unit[:-1]}" if n == 1 else f"every {n} {unit}"


def _todo_dict(t: Todo, tz) -> dict:
    local_day = scheduling.local_date_of(t.due_at, t.due_on, tz)
    local_time = scheduling.local_time_of(t.due_at, tz)
    return {
        "id": t.id,
        "title": t.title,
        "done": bool(t.done),
        "due_date": local_day.isoformat() if local_day else None,
        "due_time": local_time.strftime("%H:%M") if local_time else None,
        "deadline": bool(t.deadline),
        # Only a deadline can be overdue; a flexible todo past its date is ready.
        "overdue": (not t.done) and bool(t.deadline) and scheduling.is_overdue(t.due_at, t.due_on, tz),
        "ready": (not t.done) and not t.deadline and scheduling.is_overdue(t.due_at, t.due_on, tz),
        "routine": bool(t.routine),
        "repeat": _repeat_text(t),
        "skipped": bool(t.skipped),
        "space": t.space or "home",
        # Emailed back to the person at its due time; hidden in the app until then.
        "waiting_followup": bool(t.email_followup) and not t.done,
        "notes": t.notes or "",
    }


def _parse_date(value) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ToolError("due_date must be YYYY-MM-DD.")


def _parse_time(value):
    if value in (None, ""):
        return None
    t = scheduling.parse_hhmm(str(value))
    if t is None:
        raise ToolError("due_time must be HH:MM (24-hour).")
    return t


def _wire_due(local_day, local_time, tz) -> dict:
    """The REST payload for a LOCAL date/time: date + time there means UTC."""
    if local_day is None and local_time is None:
        return {"due_date": None, "due_time": None}
    if local_day is None:
        return {"due_date": None, "due_time": local_time.strftime("%H:%M")}  # floating: next occurrence
    if local_time is None:
        return {"due_date": local_day.isoformat(), "due_time": None}
    due_at, _ = scheduling.due_fields(local_day, local_time, tz)
    return {"due_date": due_at.date().isoformat(), "due_time": due_at.strftime("%H:%M")}


def _wire_repeat(repeat) -> dict:
    if repeat is None:
        return {"recurrence_interval": None, "recurrence_unit": None, "recurrence_days": None}
    if not isinstance(repeat, dict):
        raise ToolError("repeat must be an object or null.")

    def day(name):
        try:
            return WEEKDAYS.index(str(name).lower()[:3])
        except ValueError:
            raise ToolError(f"Unknown weekday {name!r}.")

    if repeat.get("rule") == "last_day_of_month":
        return {"recurrence_interval": None, "recurrence_unit": "monthly-lastday", "recurrence_days": None}
    if repeat.get("rule") in ("last_weekday_of_month", "second_last_weekday_of_month"):
        if not repeat.get("weekday"):
            raise ToolError("That rule needs a weekday.")
        unit = "monthly-last" if repeat["rule"] == "last_weekday_of_month" else "monthly-2last"
        return {"recurrence_interval": None, "recurrence_unit": unit, "recurrence_days": str(day(repeat["weekday"]))}
    if repeat.get("weekdays"):
        days = sorted({day(d) for d in repeat["weekdays"]})
        return {"recurrence_interval": 1, "recurrence_unit": "weeks", "recurrence_days": ",".join(map(str, days))}
    if repeat.get("unit"):
        return {"recurrence_interval": repeat.get("every", 1), "recurrence_unit": repeat["unit"],
                "recurrence_days": None}
    raise ToolError("repeat needs every+unit, weekdays, or a rule.")


# --------------------------------------------------------------------- tools


def list_todos(uid: int, args: dict) -> dict:
    tz = _user_tz(uid)
    routines.roll_over(uid, tz)
    q = Todo.query.filter_by(user_id=uid)
    if not args.get("include_done"):
        q = q.filter(Todo.done.is_(False))
    if args.get("space"):
        q = q.filter(Todo.space == args["space"])
    todos = q.all()

    needle = str(args.get("search") or "").strip().lower()
    if needle:
        todos = [t for t in todos if needle in t.title.lower() or needle in (t.notes or "").lower()]
    due_by = _parse_date(args.get("due_by"))
    if due_by:
        todos = [t for t in todos if (d := scheduling.local_date_of(t.due_at, t.due_on, tz)) and d <= due_by]

    rows = [_todo_dict(t, tz) for t in todos]
    rows.sort(key=lambda r: (r["due_date"] is None, r["due_date"] or "", r["due_time"] or "", r["id"]))
    return {"today": scheduling.today_in(tz).isoformat(), "count": len(rows), "todos": rows[:300]}


def add_todo(uid: int, args: dict) -> dict:
    tz = _user_tz(uid)
    title = str(args.get("title") or "").strip()
    since = scheduling.now_utc() - DUPLICATE_WINDOW
    recent = Todo.query.filter(Todo.user_id == uid, Todo.done.is_(False), Todo.created_at >= since).all()
    for t in recent:
        if title and t.title.strip().lower() == title.lower():
            return {"created": False, "message": "An identical todo was just added, so nothing new was saved.",
                    **_todo_dict(t, tz)}

    data = {"title": title, "notes": args.get("notes"), "deadline": bool(args.get("deadline")),
            "routine": bool(args.get("routine")), "space": args.get("space")}
    data.update(_wire_due(_parse_date(args.get("due_date")), _parse_time(args.get("due_time")), tz))
    if args.get("repeat") is not None:
        data.update(_wire_repeat(args["repeat"]))
    todo = create_for(uid, data)
    return {"created": True, **_todo_dict(todo, tz)}


def complete_todo(uid: int, args: dict) -> dict:
    tz = _user_tz(uid)
    data = {"done": args.get("done", True) is not False}
    if args.get("skip"):
        data = {"skip": True}
    elif args.get("minutes") is not None:
        data["minutes_spent"] = args["minutes"]
    todo = update_for(uid, int(args["todo_id"]), data)
    if todo is None:
        raise ToolError("No todo with that id.")
    result = _todo_dict(todo, tz)
    s = db.session.get(UserSettings, uid)
    result["today_progress"] = progress.summary(uid, tz, (s.daily_target_minutes if s else None) or 30)
    nxt = Todo.query.filter_by(spawned_from_id=todo.id, done=False, user_id=uid).first() if todo.done else None
    if nxt is not None:
        result["next_occurrence"] = _todo_dict(nxt, tz)
    return result


def update_todo(uid: int, args: dict) -> dict:
    tz = _user_tz(uid)
    todo = Todo.query.filter_by(id=int(args["todo_id"]), user_id=uid).first()
    if todo is None:
        raise ToolError("No todo with that id.")

    data: dict = {}
    for key in ("title", "notes", "deadline", "routine", "space"):
        if key in args:
            data[key] = args[key]
    if "due_date" in args or "due_time" in args:
        if "due_date" in args and args["due_date"] is None:
            data.update(_wire_due(None, None, tz))
        else:
            # A half-given pair keeps the other half from the todo as it is now.
            cur_day = scheduling.local_date_of(todo.due_at, todo.due_on, tz)
            cur_time = scheduling.local_time_of(todo.due_at, tz)
            day = _parse_date(args["due_date"]) if "due_date" in args else cur_day
            time_ = _parse_time(args["due_time"]) if "due_time" in args else cur_time
            data.update(_wire_due(day, time_, tz))
    if "repeat" in args:
        data.update(_wire_repeat(args["repeat"]))
    if not data:
        raise ToolError("Nothing to change: send at least one field besides todo_id.")

    updated = update_for(uid, todo.id, data)
    return _todo_dict(updated, tz)


HANDLERS = {
    "markd_list_todos": list_todos,
    "markd_add_todo": add_todo,
    "markd_complete_todo": complete_todo,
    "markd_update_todo": update_todo,
}


def call(uid: int, name: str, args) -> tuple[dict | None, str | None]:
    """Run a tool as user `uid`. Returns (result, None) or (None, error message)."""
    handler = HANDLERS.get(name)
    if handler is None:
        return None, f"Unknown tool {name!r}."
    if not isinstance(args, dict):
        return None, "Arguments must be an object."
    try:
        return handler(uid, args), None
    except ToolError as e:
        db.session.rollback()
        return None, str(e)
    except _BadRequest as e:
        db.session.rollback()
        return None, e.message
    except (KeyError, TypeError, ValueError) as e:
        db.session.rollback()
        return None, f"Bad arguments: {e}"
