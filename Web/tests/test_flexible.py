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
            db.session.add(Todo(user_id=1, title=f"d{days_ago}", done=True, minutes_spent=mins,
                                done_at=datetime.combine(today - timedelta(days=days_ago),
                                                         datetime.min.time()) + timedelta(hours=12)))
        db.session.commit()
    p = _progress(api)
    # Today not won yet: the streak still stands on yesterday and the day before.
    assert p["streak"] == 2 and p["won"] is False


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
