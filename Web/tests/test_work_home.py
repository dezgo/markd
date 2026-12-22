"""Home and work: extra addresses, what a work follow-up keeps, and the
label's path through the API, repeats and the AI connector."""

from datetime import datetime, timedelta

import pytest

from tests.test_followups import USER_EMAIL, _run_cron, _todos, inbox  # noqa: F401

WORK = "derek@work-example.com"
TO = "3days@fu.appfoundry.cc"


@pytest.fixture(autouse=True)
def clean(flask_app, monkeypatch):
    import followups
    from database import db
    from models import RateEvent, UserAddress
    with flask_app.app_context():
        UserAddress.query.delete()
        RateEvent.query.delete()
        db.session.commit()
    gone = []
    monkeypatch.setattr(followups, "_forget", gone.append)
    return gone


@pytest.fixture
def add_address(flask_app):
    def _add(email=WORK, space="work", verified=True, user_id=1):
        from database import db
        from models import UserAddress
        with flask_app.app_context():
            row = UserAddress(user_id=user_id, email=email, space=space, verified=verified)
            db.session.add(row)
            db.session.commit()
            return row.id
    return _add


@pytest.fixture
def signed_in(client):
    with client.session_transaction(base_url="https://localhost") as s:
        s["user_id"] = 1

    class C:
        def __getattr__(self, name):
            return lambda path, **kw: getattr(client, name)(path, base_url="https://localhost", **kw)
    return C()


def _row(flask_app):
    from models import Todo
    with flask_app.app_context():
        t = Todo.query.one()
        return t.space, t.email_followup_to, t.notes


# ---------------------------------------------------------------- follow-ups


def test_work_follow_up_keeps_only_subject_and_link(inbox, flask_app, add_address, clean):  # noqa: F811
    add_address()
    assert inbox.receive("w1", TO, sender=WORK, extra_to=["customer@example.org"]) == "created"
    space, to, notes = _row(flask_app)
    assert (space, to) == ("work", WORK)
    assert "Ring Bob" not in notes and "customer@example.org" not in notes
    assert "https://mail.google.com/mail/?authuser=derek%40work-example.com#search/rfc822msgid%3Aw1%40mail.gmail.com" in notes
    assert clean == ["w1"]  # and the mail service is told to drop its copy


def test_home_follow_up_is_unchanged(inbox, flask_app, clean):  # noqa: F811
    inbox.receive("h1", TO)
    space, to, notes = _row(flask_app)
    assert (space, to) == ("home", None) and "Ring Bob" in notes and clean == []


def test_work_mail_is_forgotten_even_when_it_cannot_be_read(inbox, add_address, clean):  # noqa: F811
    add_address()
    assert inbox.receive("w1", "someday@fu.appfoundry.cc", sender=WORK) == "unparsed"
    assert clean == ["w1"] and inbox.sent[0]["to"] == WORK


def test_reminder_goes_back_where_it_came_from(inbox, flask_app, add_address, monkeypatch):  # noqa: F811
    add_address()
    inbox.receive("w1", TO, sender=WORK)
    _run_cron(flask_app, monkeypatch, datetime.utcnow() + timedelta(days=4))
    [out] = inbox.sent
    assert out["to"] == WORK and "Ring Bob" not in out["html"]
    assert _todos(flask_app)[0]["done"]


def test_reminder_goes_to_main_address_once_the_other_is_removed(
        inbox, flask_app, add_address, signed_in, monkeypatch):  # noqa: F811
    address_id = add_address()
    inbox.receive("w1", TO, sender=WORK)
    assert signed_in.delete(f"/api/addresses/{address_id}").status_code == 204
    _run_cron(flask_app, monkeypatch, datetime.utcnow() + timedelta(days=4))
    assert inbox.sent[0]["to"] == USER_EMAIL


def test_unconfirmed_address_is_still_a_stranger(inbox, flask_app, add_address):  # noqa: F811
    add_address(verified=False)
    assert inbox.receive("w1", TO, sender=WORK) == "unknown-sender"
    assert _todos(flask_app) == []


def test_unknown_sender_is_told_once_a_day(inbox, flask_app):  # noqa: F811
    for eid in ("a", "b"):
        assert inbox.receive(eid, TO, sender="me@other.com") == "unknown-sender"
    [reply] = inbox.sent
    assert reply["to"] == "me@other.com" and "No reminder was set" in reply["html"]
    assert reply["headers"]["Auto-Submitted"] == "auto-generated"


def test_no_reply_to_forged_or_robot_senders(inbox):  # noqa: F811
    inbox.receive("a", TO, sender="me@other.com", auth="fail")
    inbox.receive("b", TO, sender="no-reply@other.com")
    inbox.receive("c", TO, sender="mailer-daemon@other.com")
    assert inbox.sent == []


@pytest.mark.parametrize("headers", [{"auto-submitted": "auto-replied"}, {"precedence": "bulk"},
                                     {"list-id": "<x.y>"}])
def test_no_reply_to_automatic_mail(inbox, flask_app, headers):  # noqa: F811
    import followups
    with flask_app.app_context():
        followups._reject_unknown("me@other.com", {
            "headers": headers, "authentication": {"dkim": "pass"}})
    assert inbox.sent == []


def test_waiting_follow_up_does_not_stop_the_day_being_cleared(api, flask_app, set_timezone):
    from database import db
    from models import Todo
    set_timezone("UTC")
    with flask_app.app_context():
        db.session.add(Todo(user_id=1, title="x", email_followup=True,
                            due_at=datetime.utcnow()))
        db.session.commit()
    assert api.get("/todos/progress").get_json()["rest_day"] is True
    assert api.get("/todos").get_json()[0]["followup"] is True


# ----------------------------------------------------------------- addresses


@pytest.fixture
def outbox(monkeypatch):
    import antispam
    import mail
    sent = []
    monkeypatch.setattr(antispam, "domain_has_mail_exchanger", lambda d: True)
    monkeypatch.setattr(mail, "send_email",
                        lambda to, subject, html, **kw: sent.append((to, html)) or True)
    return sent


def test_adding_an_address_needs_its_inbox(signed_in, flask_app, outbox):
    r = signed_in.post("/api/addresses", json={"email": WORK.upper(), "space": "work"})
    assert r.status_code == 201 and r.get_json()["verified"] is False
    from models import UserAddress
    with flask_app.app_context():
        token = UserAddress.query.one().token
    [(to, html)] = outbox
    assert to == WORK and token in html and USER_EMAIL in html

    url = f"/addresses/confirm/{token}"
    page = signed_in.get(url)
    assert page.status_code == 200 and USER_EMAIL in page.text
    assert signed_in.get("/api/addresses").get_json()[0]["verified"] is False  # GET changes nothing
    assert "Address added" in signed_in.post(url).text
    assert signed_in.get("/api/addresses").get_json()[0]["verified"] is True
    assert "Link invalid" in signed_in.post(url).text  # once only
    assert "data-has-work" in signed_in.get("/app").text


def test_address_refusals(signed_in, outbox, add_address):
    def post(email, **kw):
        return signed_in.post("/api/addresses", json={"email": email, **kw}).status_code
    assert post(USER_EMAIL) == 400
    assert post("nonsense") == 400
    assert post(WORK, space="gym") == 400
    add_address()
    assert post(WORK) == 400
    assert outbox == []


def test_confirmation_emails_are_capped(signed_in, outbox):
    codes = [signed_in.post("/api/addresses", json={"email": WORK}).status_code for _ in range(12)]
    assert codes.count(201) == 10 and codes[-1] == 429


def test_cannot_touch_someone_elses_address(signed_in, add_address):
    other = add_address(user_id=999)
    assert signed_in.delete(f"/api/addresses/{other}").status_code == 404
    assert signed_in.patch(f"/api/addresses/{other}", json={"space": "home"}).status_code == 404
    assert signed_in.get("/api/addresses").get_json() == []


def test_addresses_need_a_sign_in(client):
    assert client.get("/api/addresses").status_code == 302


# --------------------------------------------------------------------- label


def test_space_through_the_api_and_repeats(api):
    assert api.post("/todos", {"title": "a"}).get_json()["space"] == "home"
    t = api.post("/todos", {"title": "b", "space": "work", "recurrence_interval": 1,
                            "recurrence_unit": "weeks"}).get_json()
    assert t["space"] == "work"
    api.patch(f"/todos/{t['id']}", {"done": True})
    nxt = [x for x in api.get("/todos").get_json() if x["spawned_from_id"] == t["id"]]
    assert nxt[0]["space"] == "work"
    api.patch(f"/todos/{nxt[0]['id']}", {"title": "c"})
    assert api.patch(f"/todos/{nxt[0]['id']}", {"notes": "n"}).get_json()["space"] == "work"
    assert api.post("/todos", {"title": "d", "space": "gym"}).status_code == 400


def test_space_through_the_assistant(client, flask_app):
    import mcp_tools
    with flask_app.app_context():
        made, err = mcp_tools.call(1, "markd_add_todo", {"title": "Quote", "space": "work"})
        assert err is None and made["space"] == "work"
        mcp_tools.call(1, "markd_add_todo", {"title": "Milk"})
        rows, _ = mcp_tools.call(1, "markd_list_todos", {"space": "work"})
        assert [t["title"] for t in rows["todos"]] == ["Quote"]
        moved, _ = mcp_tools.call(1, "markd_update_todo", {"todo_id": made["id"], "space": "home"})
        assert moved["space"] == "home"
