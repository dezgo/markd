"""The todo API.

The wire format still speaks due_date + due_time, because the PWA and the
mobile clients do. Storage does not: everything below converts that pair into
the unambiguous due_at / due_on columns as early as possible, and back only in
Todo.to_dict. See scheduling.py for why the pair was a trap.
"""

from datetime import date, datetime, timezone

from flask import Blueprint, abort, jsonify, request

import progress
import routines
import scheduling
import suggest
from accounts import current_user_id, require_api_key
from database import db
from models import SPACES, Todo, UserSettings
from recurrence import needs_seed_date, seed_due_date, next_due_date, \
    parse_recurrence, valid_time

bp = Blueprint("todos", __name__)


def _user_tz(user_id: int):
    """The owner's timezone, for anything that reasons about their calendar."""
    s = db.session.get(UserSettings, user_id)
    return scheduling.resolve_tz(s.timezone if s else None)


class _BadRequest(Exception):
    def __init__(self, message):
        self.message = message


def _read_suggest(data, current_category=None, current_minutes=None):
    """The suggest fields a payload sets, checked against the end state.

    A category with no estimate can never be suggested, so it is refused
    rather than saved as a silent no-op.
    """
    fields, err = suggest.parse_fields(data)
    if err:
        raise _BadRequest(err)
    category = fields.get("suggest_category", current_category)
    minutes = fields.get("estimate_minutes", current_minutes)
    if category and minutes is None:
        raise _BadRequest("estimate_minutes is required when suggest_category is set")
    return fields


def _read_space(data) -> str:
    space = data.get("space") or "home"
    if space not in SPACES:
        raise _BadRequest(f"space must be one of: {', '.join(SPACES)}")
    return space


#: The most minutes one ticked-off task can add to the day's tally.
MAX_MINUTES_SPENT = 600


def _read_minutes_spent(data):
    """The minutes_spent a payload sets: None for absent or cleared. Raises _BadRequest."""
    raw = data.get("minutes_spent")
    if raw in (None, ""):
        return None
    try:
        mins = int(raw)
    except (TypeError, ValueError):
        raise _BadRequest("minutes_spent must be a whole number")
    if isinstance(raw, bool) or not 0 <= mins <= MAX_MINUTES_SPENT:
        raise _BadRequest(f"minutes_spent must be between 0 and {MAX_MINUTES_SPENT}")
    return mins


def _timer_minutes(started_at, ended_at) -> int:
    """Whole minutes on the timer, at least 1 and at most MAX_MINUTES_SPENT.

    A timer forgotten overnight caps rather than refusing the tick; the owner
    is asked to confirm it anyway.
    """
    mins = round((ended_at - started_at).total_seconds() / 60)
    return max(1, min(mins, MAX_MINUTES_SPENT))


def _check_routine(routine: bool, unit, deadline: bool):
    if routine and not unit:
        raise _BadRequest("a routine has to repeat")
    if routine and deadline:
        raise _BadRequest("a todo can be a routine or a deadline, not both")


def _read_due(data, key_date="due_date", key_time="due_time"):
    """Pull and validate the due pair out of a payload.

    Returns (date | None, time | None). Raises _BadRequest on malformed input.
    """
    due_date = None
    if data.get(key_date):
        try:
            due_date = date.fromisoformat(data[key_date])
        except (TypeError, ValueError):
            raise _BadRequest("due_date must be YYYY-MM-DD")

    raw_time = data.get(key_time) or None
    if raw_time and not valid_time(raw_time):
        raise _BadRequest("due_time must be HH:MM")
    return due_date, scheduling.parse_hhmm(raw_time)


def _due_from_api(due_date, due_time, tz):
    """(due_at, due_on) for the pair a client sent.

    The client's three shapes mean three different things:
      date + time  the client already converted to UTC, so it is an instant
      date only    an all-day todo on that local date
      time only    a floating time, resolved to its next occurrence
    """
    if due_date and due_time:
        return datetime.combine(due_date, due_time), None
    if due_date:
        return None, due_date
    if due_time:
        return scheduling.due_fields(scheduling.next_occurrence_of(due_time, tz),
                                     due_time, tz)
    return None, None


def _resolve_due(due_date, due_time, unit, days_csv, tz):
    """(due_at, due_on) for a payload, with a weekday recurrence snapped onto a
    day the user actually ticked.

    An explicit date always wins — the user picked it. Otherwise a weekday
    recurrence has to supply the date, because both alternatives put the todo
    on a day that was never chosen: with no date it sits undated and invisible,
    and a bare time resolves to "today or tomorrow", which is a chosen weekday
    only by luck. That second case is the one that bit — it is what the UI
    sends for the natural "07:00 on Mon/Wed/Fri" task.
    """
    if due_date is None and needs_seed_date(unit, days_csv):
        base = (scheduling.next_occurrence_of(due_time, tz) if due_time
                else scheduling.today_in(tz))
        return scheduling.due_fields(seed_due_date(base, unit, days_csv), due_time, tz)
    return _due_from_api(due_date, due_time, tz)


@bp.route("/todos", methods=["GET"])
@require_api_key
def get_todos():
    uid = current_user_id()
    routines.roll_over(uid, _user_tz(uid))
    todos = Todo.query.filter_by(user_id=uid).order_by(Todo.created_at.desc()).all()
    return jsonify([t.to_dict() for t in todos])


@bp.route("/todos/suggestions", methods=["GET"])
@require_api_key
def get_suggestions():
    """Open, opted-in todos for a category that fit the time budget, best first.

    ?category=house|computerwhiz&minutes=5|15|30. The client steps through the
    list for "Something else".
    """
    category = request.args.get("category", "")
    if category not in suggest.CATEGORIES:
        return jsonify({"error": f"category must be one of: {', '.join(suggest.CATEGORIES)}"}), 400
    try:
        minutes = int(request.args.get("minutes", ""))
    except ValueError:
        return jsonify({"error": "minutes must be a whole number"}), 400
    if not 1 <= minutes <= suggest.MAX_ESTIMATE:
        return jsonify({"error": f"minutes must be between 1 and {suggest.MAX_ESTIMATE}"}), 400

    uid = current_user_id()
    routines.roll_over(uid, _user_tz(uid))
    todos = Todo.query.filter_by(user_id=uid, done=False,
                                 suggest_category=category).all()
    return jsonify([t.to_dict() for t in suggest.eligible(todos, category, minutes)])


@bp.route("/todos/progress", methods=["GET"])
@require_api_key
def get_progress():
    """Today's effort against the daily target, this week's total and the streak."""
    uid = current_user_id()
    s = db.session.get(UserSettings, uid)
    target = (s.daily_target_minutes if s else None) or 30
    return jsonify(progress.summary(uid, _user_tz(uid), target))


def create_for(uid: int, data: dict) -> Todo:
    """Create a todo for `uid` from an API-shaped payload. Raises _BadRequest.

    Shared by POST /todos and the AI-assistant connector (mcp_tools.py).
    """
    title = (data.get("title") or "").strip()
    if not title:
        raise _BadRequest("title is required")
    due_date, due_time = _read_due(data)
    interval, unit, days_csv, err = parse_recurrence(data)
    if err:
        raise _BadRequest(err)

    suggest_fields = _read_suggest(data)
    _check_routine(bool(data.get("routine")), unit, bool(data.get("deadline")))

    tz = _user_tz(uid)
    due_at, due_on = _resolve_due(due_date, due_time, unit, days_csv, tz)
    todo = Todo(
        user_id=uid, title=title, due_at=due_at, due_on=due_on,
        notes=data.get("notes") or None,
        recurrence_interval=interval, recurrence_unit=unit, recurrence_days=days_csv,
        deadline=bool(data.get("deadline")),
        routine=bool(data.get("routine")),
        space=_read_space(data),
        **suggest_fields,
    )
    db.session.add(todo)
    db.session.commit()
    return todo


@bp.route("/todos", methods=["POST"])
@require_api_key
def create_todo():
    try:
        todo = create_for(current_user_id(), request.get_json(silent=True) or {})
    except _BadRequest as e:
        return jsonify({"error": e.message}), 400
    return jsonify(todo.to_dict()), 201


def _spawn_next(todo, tz):
    """The follow-up instance for a recurring todo that was just completed.

    Advances in the owner's calendar rather than UTC: "every Mon, Wed, Fri" is
    a statement about their week, and a timed todo's stored instant can fall on
    the previous UTC day.
    """
    today_local = scheduling.today_in(tz)
    local_time = scheduling.local_time_of(todo.due_at, tz)
    due_local = scheduling.local_date_of(todo.due_at, todo.due_on, tz)
    # A flexible todo's date was only ever a suggestion, so an "every N" repeat
    # counts from the day it was actually done: a weekly chore done four weeks
    # late is next due a week from now, not in two days' time. Repeats pinned
    # to calendar days (Mon/Wed/Fri, last Friday of the month) stay on those
    # days, but skip the occurrence just done even when it was done early. A
    # deadline keeps its calendar.
    if todo.deadline:
        base = due_local or today_local
    elif todo.recurrence_days or todo.recurrence_unit == "monthly-lastday":
        base = max(due_local or today_local, today_local)
    else:
        base = today_local

    nxt = next_due_date(base, todo.recurrence_interval, todo.recurrence_unit,
                        todo.recurrence_days)
    # Fast-forward past any missed occurrences so the new one is in the future.
    while nxt <= today_local:
        nxt = next_due_date(nxt, todo.recurrence_interval, todo.recurrence_unit,
                            todo.recurrence_days)

    due_at, due_on = scheduling.due_fields(nxt, local_time, tz)
    return Todo(
        user_id=todo.user_id, title=todo.title, notes=todo.notes,
        due_at=due_at, due_on=due_on,
        recurrence_interval=todo.recurrence_interval,
        recurrence_unit=todo.recurrence_unit,
        recurrence_days=todo.recurrence_days,
        deadline=todo.deadline,
        routine=todo.routine,
        space=todo.space,
        # The next instance of an opted-in chore stays opted in.
        suggest_category=todo.suggest_category,
        estimate_minutes=todo.estimate_minutes,
        spawned_from_id=todo.id,
    )


def update_for(uid: int, todo_id: int, data: dict):
    """Partly update one of `uid`'s todos. Returns it, or None if it isn't theirs.

    Raises _BadRequest. Shared by PATCH /todos/<id> and the connector. Nothing
    is committed when it raises.
    """
    todo = Todo.query.filter_by(id=todo_id, user_id=uid).first()
    if todo is None:
        return None
    tz = _user_tz(todo.user_id)
    # Validated before anything changes, so a bad value leaves the todo as it was.
    suggest_fields = _read_suggest(data, todo.suggest_category, todo.estimate_minutes)
    minutes_spent = _read_minutes_spent(data) if "minutes_spent" in data else None
    space = _read_space(data) if "space" in data else todo.space

    if "title" in data:
        title = (data["title"] or "").strip()
        if not title:
            raise _BadRequest("title cannot be empty")
        todo.title = title

    if data.get("skip"):
        # Let a repeat go: the next one comes as usual, and nothing counts.
        if not todo.recurrence_unit:
            raise _BadRequest("only a repeating todo can be skipped")
        if todo.done:
            raise _BadRequest("that todo is already done")
        db.session.add(_spawn_next(todo, tz))
        todo.done, todo.skipped = True, True
        todo.done_at = scheduling.now_utc()
        todo.minutes_spent, todo.started_at = 0, None
    elif "done" in data:
        new_done = bool(data["done"])
        # The time picked while ticking becomes the task's "takes about", set
        # before the next repeat is spawned so that one inherits it.
        if (new_done and not todo.done and data.get("remember_minutes")
                and minutes_spent):
            todo.estimate_minutes = minutes_spent
        # Gate on the unit alone: the monthly rules carry no interval, and
        # gating on one meant ticking them off never produced a next instance.
        if new_done and not todo.done and todo.recurrence_unit:
            db.session.add(_spawn_next(todo, tz))
        elif not new_done and todo.done and todo.recurrence_unit:
            child = Todo.query.filter_by(spawned_from_id=todo.id, done=False,
                                         user_id=todo.user_id).first()
            if child:
                db.session.delete(child)
        if new_done and not todo.done:
            todo.done_at = scheduling.now_utc()
            # Effort for the daily tally: what the client says it took, else
            # the timer, else the estimate. Unknown counts as nothing rather
            # than a guess. A timed tick keeps started_at so it gets confirmed.
            if "minutes_spent" in data:
                todo.minutes_spent, todo.started_at = minutes_spent, None
            elif todo.started_at:
                todo.minutes_spent = _timer_minutes(todo.started_at, todo.done_at)
            else:
                todo.minutes_spent = todo.estimate_minutes
        elif not new_done:
            todo.done_at = None
            todo.minutes_spent = None
            todo.started_at = None
            todo.skipped = False
        todo.done = new_done
    elif "minutes_spent" in data and todo.done:
        # Correcting (or confirming) a finished task's minutes after the fact.
        todo.minutes_spent = minutes_spent
        todo.started_at = None
        # A repeat with no "takes about" learns it from the first answer, so
        # the next one counts on its own instead of asking every time.
        if todo.recurrence_unit and minutes_spent and todo.estimate_minutes is None:
            todo.estimate_minutes = minutes_spent
            child = Todo.query.filter_by(spawned_from_id=todo.id, done=False,
                                         user_id=todo.user_id).first()
            if child and child.estimate_minutes is None:
                child.estimate_minutes = minutes_spent

    if "started" in data and not todo.done:
        todo.started_at = scheduling.now_utc() if data["started"] else None

    if "deadline" in data:
        todo.deadline = bool(data["deadline"])

    todo.space = space

    if "recurrence_interval" in data or "recurrence_unit" in data or "recurrence_days" in data:
        interval, unit, days_csv, err = parse_recurrence(data)
        if err:
            raise _BadRequest(err)
        todo.recurrence_interval = interval
        todo.recurrence_unit = unit
        todo.recurrence_days = days_csv

    if "routine" in data:
        routine = bool(data["routine"])
        # Back to an ordinary todo: a time that has already gone by isn't news.
        if todo.routine and not routine and todo.due_at and todo.due_at <= scheduling.now_utc():
            todo.notified_at = scheduling.now_utc()
        todo.routine = routine
        _check_routine(routine, todo.recurrence_unit, todo.deadline)
    elif todo.routine:
        # Something else changed that a routine can't be: it becomes an ordinary todo.
        todo.routine = bool(todo.recurrence_unit) and not todo.deadline

    if "notes" in data:
        todo.notes = data["notes"] or None

    for key, value in suggest_fields.items():
        setattr(todo, key, value)

    # The due pair is resolved as a unit. Clients send both keys together, and
    # a half-applied update — a new date against yesterday's time — is exactly
    # the sort of state the old field-at-a-time handling could produce.
    if "due_date" in data or "due_time" in data:
        due_date, due_time = _read_due(data)
        old_due_at = todo.due_at
        todo.due_at, todo.due_on = _resolve_due(
            due_date, due_time, todo.recurrence_unit, todo.recurrence_days, tz)
        # A moved task gets a fresh reminder. Without this, a task whose push
        # had already gone out stayed silent at its new time forever. Clients
        # resend the unchanged pair on every edit, so only reset on a real move.
        if todo.due_at != old_due_at:
            todo.notified_at = None

    # Also reachable when the recurrence itself was what changed, so the
    # block above never ran.
    if todo.due_at is None and todo.due_on is None \
            and needs_seed_date(todo.recurrence_unit, todo.recurrence_days):
        todo.due_at, todo.due_on = _resolve_due(
            None, scheduling.parse_hhmm(data.get("due_time")),
            todo.recurrence_unit, todo.recurrence_days, tz)

    todo.updated_at = datetime.now(timezone.utc)
    db.session.commit()
    return todo


@bp.route("/todos/<int:todo_id>", methods=["PATCH"])
@require_api_key
def update_todo(todo_id):
    try:
        todo = update_for(current_user_id(), todo_id, request.get_json(silent=True) or {})
    except _BadRequest as e:
        db.session.rollback()
        return jsonify({"error": e.message}), 400
    if todo is None:
        abort(404)
    return jsonify(todo.to_dict())


@bp.route("/todos/<int:todo_id>", methods=["DELETE"])
@require_api_key
def delete_todo(todo_id):
    todo = Todo.query.filter_by(id=todo_id, user_id=current_user_id()).first()
    if todo is None:
        abort(404)
    db.session.delete(todo)
    db.session.commit()
    return "", 204
