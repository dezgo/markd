""""What can I do now?" — the suggestion endpoint and the opt-in fields."""

from datetime import date, timedelta


def _add(api, title, category="house", minutes=10, **extra):
    payload = {"title": title, "suggest_category": category, "estimate_minutes": minutes, **extra}
    r = api.post("/todos", payload)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _suggest(api, category="house", minutes=15):
    r = api.get(f"/todos/suggestions?category={category}&minutes={minutes}")
    assert r.status_code == 200, r.get_json()
    return [t["title"] for t in r.get_json()]


def test_plain_todos_are_unaffected_and_never_suggested(api):
    t = api.post("/todos", {"title": "buy milk"}).get_json()
    assert t["suggest_category"] is None and t["estimate_minutes"] is None
    assert _suggest(api) == []


def test_only_tasks_that_fit_the_time_are_suggested(api):
    _add(api, "wipe benches", minutes=5)
    _add(api, "clean fridge", minutes=20)
    _add(api, "mop floors", minutes=30)
    assert _suggest(api, minutes=5) == ["wipe benches"]
    assert _suggest(api, minutes=15) == ["wipe benches"]
    assert sorted(_suggest(api, minutes=30)) == ["clean fridge", "mop floors", "wipe benches"]


def test_category_is_respected(api):
    _add(api, "wipe benches")
    _add(api, "send the demo to one person", category="computerwhiz")
    assert _suggest(api, "house") == ["wipe benches"]
    assert _suggest(api, "computerwhiz") == ["send the demo to one person"]


def test_done_tasks_drop_out(api):
    t = _add(api, "wipe benches")
    api.patch(f"/todos/{t['id']}", {"done": True})
    assert _suggest(api) == []


def test_order_is_overdue_first_then_dated_then_undated_then_oldest(api):
    today = date.today()
    _add(api, "undated A")
    _add(api, "next week", due_date=(today + timedelta(days=7)).isoformat())
    _add(api, "undated B")
    _add(api, "overdue", due_date=(today - timedelta(days=3)).isoformat())
    assert _suggest(api) == ["overdue", "next week", "undated A", "undated B"]


def test_opting_in_and_out_from_the_editor(api):
    t = api.post("/todos", {"title": "vacuum"}).get_json()
    r = api.patch(f"/todos/{t['id']}", {"suggest_category": "house", "estimate_minutes": 15})
    assert r.status_code == 200
    assert _suggest(api) == ["vacuum"]
    # A title-only edit leaves the opt-in alone.
    api.patch(f"/todos/{t['id']}", {"title": "vacuum lounge"})
    assert _suggest(api) == ["vacuum lounge"]
    api.patch(f"/todos/{t['id']}", {"suggest_category": None, "estimate_minutes": None})
    assert _suggest(api) == []


def test_a_category_without_an_estimate_is_refused(api):
    r = api.post("/todos", {"title": "x", "suggest_category": "house"})
    assert r.status_code == 400
    t = _add(api, "y")
    r = api.patch(f"/todos/{t['id']}", {"estimate_minutes": None, "title": "changed"})
    assert r.status_code == 400
    # Refused as a whole: the title didn't change either.
    assert [x["title"] for x in api.get("/todos").get_json()] == ["y"]


def test_bad_values_are_refused(api):
    assert api.post("/todos", {"title": "x", "suggest_category": "garden",
                               "estimate_minutes": 5}).status_code == 400
    for bad in (0, -5, 999, "ten", True):
        assert api.post("/todos", {"title": "x", "suggest_category": "house",
                                   "estimate_minutes": bad}).status_code == 400
    assert api.get("/todos/suggestions?category=garden&minutes=5").status_code == 400
    assert api.get("/todos/suggestions?category=house&minutes=lots").status_code == 400


def test_completing_a_recurring_chore_keeps_the_next_one_opted_in(api, set_timezone):
    set_timezone("UTC")
    today = date.today()
    t = _add(api, "clean fridge", minutes=15, due_date=today.isoformat(),
             recurrence_interval=4, recurrence_unit="weeks")
    api.patch(f"/todos/{t['id']}", {"done": True})

    todos = api.get("/todos").get_json()
    child = next(x for x in todos if x["spawned_from_id"] == t["id"])
    assert child["done"] is False
    assert child["due_date"] == (today + timedelta(weeks=4)).isoformat()
    assert child["suggest_category"] == "house" and child["estimate_minutes"] == 15
    # The new instance is the one suggested now.
    r = api.get("/todos/suggestions?category=house&minutes=15").get_json()
    assert [x["id"] for x in r] == [child["id"]]


def test_suggestions_need_the_api_key(client):
    assert client.get("/todos/suggestions?category=house&minutes=5").status_code in (401, 403)
