"""Flexible todos vs deadlines, and the daily effort tally."""

from datetime import date, datetime, timedelta

import pytest


def _child(api, parent_id):
    return next(t for t in api.get("/todos").get_json() if t["spawned_from_id"] == parent_id)


def _tick(api, todo_id, **extra):
    r = api.patch(f"/todos/{todo_id}", {"done": True, **extra})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_todos_are_flexible_by_default(api):
    t = api.post("/todos", {"title": "clean toilet"}).get_json()
    assert t["deadline"] is False


def test_late_flexible_repeat_counts_from_the_day_it_was_done(api, set_timezone):
    set_timezone("UTC")
    four_weeks_ago = date.today() - timedelta(weeks=4) + timedelta(days=2)
    t = api.post("/todos", {"title": "clean toilet", "due_date": four_weeks_ago.isoformat(),
                            "recurrence_interval": 1, "recurrence_unit": "weeks"}).get_json()
    _tick(api, t["id"])
    assert _child(api, t["id"])["due_date"] == (date.today() + timedelta(weeks=1)).isoformat()


def test_early_flexible_repeat_also_counts_from_the_day_it_was_done(api, set_timezone):
    set_timezone("UTC")
    in_three_days = date.today() + timedelta(days=3)
    t = api.post("/todos", {"title": "mow", "due_date": in_three_days.isoformat(),
                            "recurrence_interval": 2, "recurrence_unit": "weeks"}).get_json()
    _tick(api, t["id"])
    assert _child(api, t["id"])["due_date"] == (date.today() + timedelta(weeks=2)).isoformat()


def test_deadline_repeat_keeps_its_calendar(api, set_timezone):
    set_timezone("UTC")
    due = date.today() - timedelta(days=10)
    t = api.post("/todos", {"title": "pay rent", "due_date": due.isoformat(), "deadline": True,
                            "recurrence_interval": 1, "recurrence_unit": "weeks"}).get_json()
    _tick(api, t["id"])
    child = _child(api, t["id"])
    assert child["deadline"] is True
    # Next on the original weekly cadence, not a week from today.
    assert child["due_date"] == (due + timedelta(weeks=2)).isoformat()


def test_weekday_repeat_done_early_skips_the_day_it_was_due(api, set_timezone):
    set_timezone("UTC")
    tomorrow = date.today() + timedelta(days=1)
    js_day = (tomorrow.weekday() + 1) % 7
    t = api.post("/todos", {"title": "gym", "due_date": tomorrow.isoformat(),
                            "recurrence_unit": "weeks", "recurrence_days": str(js_day)}).get_json()
    _tick(api, t["id"])
    assert _child(api, t["id"])["due_date"] == (tomorrow + timedelta(weeks=1)).isoformat()


def test_deadline_can_be_switched_on_and_off(api):
    t = api.post("/todos", {"title": "rego"}).get_json()
    assert api.patch(f"/todos/{t['id']}", {"deadline": True}).get_json()["deadline"] is True
    assert api.patch(f"/todos/{t['id']}", {"deadline": False}).get_json()["deadline"] is False


def test_only_deadlines_are_overdue(flask_app, api, set_timezone):
    set_timezone("UTC")
    past = (date.today() - timedelta(days=3)).isoformat()
    api.post("/todos", {"title": "clean toilet", "due_date": past})
    api.post("/todos", {"title": "pay rego", "due_date": past, "deadline": True})
    from overdue import overdue_for_user
    import scheduling
    with flask_app.app_context():
        titles = [t.title for t in overdue_for_user(1, date.today(), scheduling.now_utc())]
    assert titles == ["pay rego"]


# ------------------------------------------------------------ effort tally


def _progress(api):
    r = api.get("/todos/progress")
    assert r.status_code == 200
    return r.get_json()


def test_ticking_credits_the_estimate(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "mow", "suggest_category": "house",
                            "estimate_minutes": 60}).get_json()
    done = _tick(api, t["id"])
    assert done["minutes_spent"] == 60 and done["done_at"]
    p = _progress(api)
    assert p["today_minutes"] == 60 and p["target_minutes"] == 30
    assert p["won"] is True and p["streak"] == 1


def test_minutes_sent_with_the_tick_win_over_the_estimate(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "vacuum"}).get_json()
    assert _tick(api, t["id"], minutes_spent=15)["minutes_spent"] == 15
    p = _progress(api)
    assert p["today_minutes"] == 15 and p["won"] is False and p["streak"] == 0


def test_no_estimate_and_no_minutes_counts_nothing(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "buy milk"}).get_json()
    assert _tick(api, t["id"])["minutes_spent"] is None
    assert _progress(api)["today_minutes"] == 0


def test_minutes_can_be_corrected_after_ticking(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "garden"}).get_json()
    _tick(api, t["id"])
    assert api.patch(f"/todos/{t['id']}", {"minutes_spent": 45}).get_json()["minutes_spent"] == 45
    assert _progress(api)["today_minutes"] == 45


def test_unticking_removes_the_minutes(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "mow"}).get_json()
    _tick(api, t["id"], minutes_spent=60)
    undone = api.patch(f"/todos/{t['id']}", {"done": False}).get_json()
    assert undone["minutes_spent"] is None and undone["done_at"] is None
    assert _progress(api)["today_minutes"] == 0


@pytest.mark.parametrize("bad", [-1, 601, "lots", True])
def test_bad_minutes_are_refused(api, bad):
    t = api.post("/todos", {"title": "x"}).get_json()
    assert api.patch(f"/todos/{t['id']}", {"done": True, "minutes_spent": bad}).status_code == 400


def test_streak_counts_back_through_won_days(flask_app, api, set_timezone):
    set_timezone("UTC")
    from database import db
    from models import Todo
    today = date.today()
    with flask_app.app_context():
        for days_ago, mins in [(1, 30), (2, 45), (3, 10), (4, 60)]:
            day = today - timedelta(days=days_ago)
            db.session.add(Todo(user_id=1, title=f"d{days_ago}", done=True, minutes_spent=mins,
                                due_on=day, created_at=datetime.combine(day, datetime.min.time()),
                                done_at=datetime.combine(day, datetime.min.time()) + timedelta(hours=12)))
        # Still open since 3 days ago, so that day's 10 minutes didn't clear the list.
        day3 = today - timedelta(days=3)
        db.session.add(Todo(user_id=1, title="left", due_on=day3,
                            created_at=datetime.combine(day3, datetime.min.time())))
        db.session.commit()
    p = _progress(api)
    # Today not won yet: the streak still stands on yesterday and the day before.
    assert p["streak"] == 2 and p["won"] is False


def _day_todo(today, done_days_ago=None, due_days_ago=0, mins=None, created_days_ago=None):
    from models import Todo
    created = today - timedelta(days=created_days_ago if created_days_ago is not None else due_days_ago)
    t = Todo(user_id=1, title="t", due_on=today - timedelta(days=due_days_ago),
             created_at=datetime.combine(created, datetime.min.time()))
    if done_days_ago is not None:
        t.done, t.minutes_spent = True, mins
        t.done_at = datetime.combine(today - timedelta(days=done_days_ago),
                                     datetime.min.time()) + timedelta(hours=12)
    return t


def _add(flask_app, *todos):
    from database import db
    with flask_app.app_context():
        db.session.add_all(todos)
        db.session.commit()


def test_a_day_with_nothing_due_holds_the_streak(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    # Won 1 and 3 days ago; 2 days ago nothing was on the list at all.
    _add(flask_app, _day_todo(today, done_days_ago=1, due_days_ago=1, mins=30),
         _day_todo(today, done_days_ago=3, due_days_ago=3, mins=30))
    p = _progress(api)
    assert p["streak"] == 2


def test_a_task_left_over_from_before_makes_it_a_busy_day(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    # Due 3 days ago, not done until yesterday: 2 days ago it was still waiting.
    _add(flask_app, _day_todo(today, done_days_ago=1, due_days_ago=3, mins=30),
         _day_todo(today, done_days_ago=3, due_days_ago=3, mins=30))
    assert _progress(api)["streak"] == 1


def test_a_task_done_early_doesnt_make_its_day_busy(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    # Due 2 days ago but ticked off 3 days ago (early): 2 days ago was a rest day.
    _add(flask_app, _day_todo(today, done_days_ago=1, due_days_ago=1, mins=30),
         _day_todo(today, done_days_ago=3, due_days_ago=2, mins=30, created_days_ago=4))
    assert _progress(api)["streak"] == 2


def test_streak_at_risk_only_when_something_is_on_the_list(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    _add(flask_app, _day_todo(today, done_days_ago=1, due_days_ago=1, mins=30))
    p = _progress(api)
    assert p["streak"] == 1 and p["rest_day"] is True and p["streak_at_risk"] is False
    _add(flask_app, _day_todo(today, due_days_ago=0))
    p = _progress(api)
    assert p["rest_day"] is False and p["streak_at_risk"] is True


def test_daily_target_setting(flask_app):
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = 1
    r = client.patch("/api/settings", json={"daily_target_minutes": 60})
    assert r.status_code == 200 and r.get_json()["daily_target_minutes"] == 60
    assert client.patch("/api/settings", json={"daily_target_minutes": 0}).status_code == 400
    client.patch("/api/settings", json={"daily_target_minutes": 30})


def test_ticks_without_minutes_stay_asked_until_answered(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "mow"}).get_json()
    est = api.post("/todos", {"title": "toilet", "estimate_minutes": 15}).get_json()
    _tick(api, t["id"])
    _tick(api, est["id"])
    assert _progress(api)["needs_minutes"] == [{"id": t["id"], "title": "mow"}]
    api.patch(f"/todos/{t['id']}", {"minutes_spent": 60})
    p = _progress(api)
    assert p["needs_minutes"] == [] and p["today_minutes"] == 75


def _start(flask_app, todo_id, minutes_ago):
    """Start a todo's timer `minutes_ago` minutes in the past."""
    from database import db
    from models import Todo
    import scheduling
    with flask_app.app_context():
        t = db.session.get(Todo, todo_id)
        t.started_at = scheduling.now_utc() - timedelta(minutes=minutes_ago)
        db.session.commit()


def test_start_sets_and_clears_the_timer(api):
    t = api.post("/todos", {"title": "movement"}).get_json()
    assert api.patch(f"/todos/{t['id']}", {"started": True}).get_json()["started_at"].endswith("Z")
    assert api.patch(f"/todos/{t['id']}", {"started": False}).get_json()["started_at"] is None


def test_ticking_a_started_todo_records_the_timer_and_asks_to_confirm(flask_app, api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "movement", "estimate_minutes": 10}).get_json()
    _start(flask_app, t["id"], 47)
    assert _tick(api, t["id"])["minutes_spent"] == 47  # the timer beats the estimate
    p = _progress(api)
    assert p["today_minutes"] == 47
    assert p["check_minutes"] == [{"id": t["id"], "title": "movement", "minutes": 47}]
    assert p["needs_minutes"] == []
    # Correcting it (procrastinated) settles it.
    api.patch(f"/todos/{t['id']}", {"minutes_spent": 20})
    p = _progress(api)
    assert p["today_minutes"] == 20 and p["check_minutes"] == []


def test_a_forgotten_timer_caps(flask_app, api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "x"}).get_json()
    _start(flask_app, t["id"], 60 * 30)
    assert _tick(api, t["id"])["minutes_spent"] == 600


def test_minutes_sent_with_the_tick_beat_the_timer(flask_app, api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "x"}).get_json()
    _start(flask_app, t["id"], 47)
    done = _tick(api, t["id"], minutes_spent=5)
    assert done["minutes_spent"] == 5 and done["started_at"] is None


def test_skip_brings_the_next_one_and_counts_nothing(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "movement", "estimate_minutes": 20,
                            "recurrence_interval": 1, "recurrence_unit": "days"}).get_json()
    r = api.patch(f"/todos/{t['id']}", {"skip": True})
    assert r.status_code == 200
    s = r.get_json()
    assert s["done"] and s["skipped"] and s["minutes_spent"] == 0
    assert _child(api, t["id"])["done"] is False
    p = _progress(api)
    assert p["today_minutes"] == 0 and p["needs_minutes"] == []
    # Unskipping removes the next one again.
    u = api.patch(f"/todos/{t['id']}", {"done": False}).get_json()
    assert u["skipped"] is False and u["done"] is False
    assert not [x for x in api.get("/todos").get_json() if x["spawned_from_id"] == t["id"]]


def test_only_repeats_can_be_skipped(api):
    t = api.post("/todos", {"title": "one-off"}).get_json()
    assert api.patch(f"/todos/{t['id']}", {"skip": True}).status_code == 400


def test_a_repeat_remembers_the_first_answer(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "strength day", "recurrence_interval": 1,
                            "recurrence_unit": "days"}).get_json()
    _tick(api, t["id"])
    assert _progress(api)["needs_minutes"] == [{"id": t["id"], "title": "strength day"}]
    api.patch(f"/todos/{t['id']}", {"minutes_spent": 10})
    nxt = _child(api, t["id"])
    assert nxt["estimate_minutes"] == 10
    # So the next one counts on its own, without asking.
    assert _tick(api, nxt["id"])["minutes_spent"] == 10
    assert _progress(api)["needs_minutes"] == []


def test_dont_count_teaches_nothing(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "car wash", "recurrence_interval": 1,
                            "recurrence_unit": "weeks"}).get_json()
    _tick(api, t["id"])
    api.patch(f"/todos/{t['id']}", {"minutes_spent": 0})
    assert _child(api, t["id"])["estimate_minutes"] is None


def test_time_changed_while_ticking_sticks_for_the_next_repeat(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "fridge shelf", "estimate_minutes": 15,
                            "recurrence_interval": 4, "recurrence_unit": "weeks"}).get_json()
    done = _tick(api, t["id"], minutes_spent=25, remember_minutes=True)
    assert done["minutes_spent"] == 25 and done["estimate_minutes"] == 25
    assert _child(api, t["id"])["estimate_minutes"] == 25


def test_time_sent_without_remember_leaves_the_estimate(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "fridge shelf", "estimate_minutes": 15,
                            "recurrence_interval": 4, "recurrence_unit": "weeks"}).get_json()
    _tick(api, t["id"], minutes_spent=25)
    assert _child(api, t["id"])["estimate_minutes"] == 15


def test_dont_count_while_ticking_keeps_the_estimate(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "fridge shelf", "estimate_minutes": 15,
                            "recurrence_interval": 4, "recurrence_unit": "weeks"}).get_json()
    assert _tick(api, t["id"], minutes_spent=0, remember_minutes=True)["minutes_spent"] == 0
    assert _child(api, t["id"])["estimate_minutes"] == 15


def test_clearing_the_list_is_a_win_however_quick(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    # 2 days ago: one 5-minute task, done that day. Yesterday: 30 min.
    _add(flask_app, _day_todo(today, done_days_ago=2, due_days_ago=2, mins=5),
         _day_todo(today, done_days_ago=1, due_days_ago=1, mins=30))
    assert _progress(api)["streak"] == 2


def test_a_day_isnt_cleared_while_something_is_left(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    # 2 days ago: one task done (5 min), another not done until yesterday.
    _add(flask_app, _day_todo(today, done_days_ago=2, due_days_ago=2, mins=5),
         _day_todo(today, done_days_ago=1, due_days_ago=2, mins=30))
    assert _progress(api)["streak"] == 1


def test_skipping_doesnt_clear_the_list(flask_app, api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    skipped = _day_todo(today, done_days_ago=2, due_days_ago=2, mins=0)
    skipped.skipped = True
    _add(flask_app, skipped, _day_todo(today, done_days_ago=1, due_days_ago=1, mins=30))
    assert _progress(api)["streak"] == 1


def test_clearing_today_wins_today(flask_app, api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "bins", "due_date": date.today().isoformat()}).get_json()
    p = _progress(api)
    assert p["won"] is False and p["cleared"] is False
    _tick(api, t["id"], minutes_spent=2)
    p = _progress(api)
    assert p["won"] is True and p["cleared"] is True and p["streak"] == 1


def test_a_repeat_says_when_it_was_last_done(api, set_timezone):
    set_timezone("UTC")
    t = api.post("/todos", {"title": "wash bed linen",
                            "recurrence_interval": 1, "recurrence_unit": "days"}).get_json()
    assert t["last_done"] is None  # never done yet
    done = _tick(api, t["id"])
    child = _child(api, t["id"])
    assert child["last_done"] == done["done_at"] + "Z"
    # A skip doesn't count as doing it: the one after still shows the real one.
    api.patch(f"/todos/{child['id']}", {"skip": True})
    grandchild = _child(api, child["id"])
    assert grandchild["last_done"] == done["done_at"] + "Z"
