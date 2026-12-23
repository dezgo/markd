"""Routines roll over when missed, stay quiet and don't touch the to-do list."""

from datetime import date, datetime, timedelta

import pytest

from routines import current_occurrence


def _add(api, days_ago, **extra):
    body = {"title": "basic clean", "recurrence_interval": 1, "recurrence_unit": "weeks", "routine": True,
            "due_date": (date.today() - timedelta(days=days_ago)).isoformat(), **extra}
    r = api.post("/todos", body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


@pytest.fixture(autouse=True)
def _utc(client, set_timezone):
    set_timezone("UTC")


@pytest.mark.parametrize("days_ago,expected_ago", [(0, 0), (6, 6), (7, 0), (24, 3), (-3, -3)])
def test_a_missed_routine_moves_to_its_current_occurrence(api, days_ago, expected_ago):
    t = _add(api, days_ago)
    rows = api.get("/todos").get_json()
    assert [r["id"] for r in rows] == [t["id"]]  # moved, not duplicated
    assert rows[0]["due_date"] == (date.today() - timedelta(days=expected_ago)).isoformat()
    assert rows[0]["done"] is False


def test_an_ordinary_repeat_still_waits(api):
    t = _add(api, 24, routine=False)
    assert api.get("/todos").get_json()[0]["due_date"] == t["due_date"]


def test_a_routine_keeps_its_time_and_weekday(api):
    _add(api, 14, due_time="05:30")
    row = api.get("/todos").get_json()[0]
    assert (row["due_date"], row["due_time"]) == (date.today().isoformat(), "05:30")
    assert current_occurrence(date(2026, 12, 21), date(2026, 12, 31), 1, "weeks", "1,3") == date(2026, 12, 30)
    assert current_occurrence(date(2026, 10, 31), date(2027, 1, 5), None, "monthly-lastday", None) == date(2026, 12, 31)


def test_one_being_done_now_is_left_alone(api):
    t = _add(api, 14)
    api.patch(f"/todos/{t['id']}", {"started": True})
    row = api.get("/todos").get_json()[0]
    assert row["due_date"] == t["due_date"] and row["started_at"]


def test_done_routine_comes_back_as_a_routine(api):
    t = _add(api, 3)
    api.patch(f"/todos/{t['id']}", {"done": True})
    child = next(r for r in api.get("/todos").get_json() if r["spawned_from_id"] == t["id"])
    assert child["routine"] and child["due_date"] == (date.today() + timedelta(days=7)).isoformat()


def test_must_repeat_and_cannot_be_a_deadline(api):
    assert api.post("/todos", {"title": "x", "routine": True}).status_code == 400
    t = _add(api, 0)
    url = f"/todos/{t['id']}"
    assert api.patch(url, {"routine": True, "deadline": True}).status_code == 400
    assert api.get("/todos").get_json()[0]["deadline"] is False  # nothing half-saved
    assert api.patch(url, {"deadline": True}).get_json()["routine"] is False


def test_routines_never_push(flask_app, api):
    from overdue import timed_due_now
    _add(api, 1, due_time="00:01")
    with flask_app.app_context():
        assert timed_due_now(1, datetime.utcnow()) == []
    _add(api, 1, due_time="00:01", routine=False, title="real one")
    with flask_app.app_context():
        assert [t.title for t in timed_due_now(1, datetime.utcnow())] == ["real one"]


def test_an_unfinished_routine_leaves_the_day_alone(api):
    _add(api, 0)
    p = api.get("/todos/progress").get_json()
    assert p["rest_day"] is True and p["streak_at_risk"] is False
    t = api.post("/todos", {"title": "post parcel", "due_date": date.today().isoformat()}).get_json()
    api.patch(f"/todos/{t['id']}", {"done": True, "minutes_spent": 1})
    assert api.get("/todos/progress").get_json()["cleared"] is True


def test_connector_adds_and_rolls_routines(flask_app, client):
    import mcp_tools
    with flask_app.test_request_context():
        due = (date.today() - timedelta(days=8)).isoformat()
        made, err = mcp_tools.call(1, "markd_add_todo", {
            "title": "deep clean", "due_date": due, "routine": True, "repeat": {"every": 1, "unit": "weeks"}})
        assert err is None and made["routine"] is True
        out, _ = mcp_tools.call(1, "markd_list_todos", {})
        assert out["todos"][0]["due_date"] == (date.today() - timedelta(days=1)).isoformat()
