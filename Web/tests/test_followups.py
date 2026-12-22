"""Email reminders: 3days@fu.appfoundry.cc -> a todo -> emailed back, ticked off.

The time words are tested directly against a fixed clock; the receive/send
path goes through the real signed webhook with Resend's fetch and send faked.
"""

import base64
import hashlib
import hmac
import json
import time as _time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from followup_time import parse_when

SYD = ZoneInfo("Australia/Sydney")
# Saturday 28 Nov 2026, 10:30 in Sydney.
NOW = datetime(2026, 11, 28, 10, 30, tzinfo=SYD)


@pytest.mark.parametrize("text, expected", [
    ("1min", "2026-11-28 10:31"),
    ("2h", "2026-11-28 12:30"),
    ("3days", "2026-12-01 10:30"),
    ("1d12h", "2026-11-29 22:30"),
    ("2days9am", "2026-11-30 09:00"),
    ("2weeks", "2026-12-12 10:30"),
    ("3months", "2027-02-28 10:30"),
    ("tomorrow", "2026-11-29 08:00"),
    ("tomorrow-9am", "2026-11-29 09:00"),
    ("tomorrow 9am", "2026-11-29 09:00"),
    ("today", "2026-11-28 17:00"),
    ("tonight", "2026-11-28 20:00"),
    ("fri", "2026-12-04 08:00"),
    ("fri3pm", "2026-12-04 15:00"),
    ("monday-9.30am", "2026-11-30 09:30"),
    ("sat", "2026-12-05 08:00"),        # said on a Saturday: next Saturday
    ("sat3pm", "2026-11-28 15:00"),     # ...unless a later time today is asked for
    ("nextweek", "2026-11-30 08:00"),
    ("next week", "2026-11-30 08:00"),
    ("nextmonth", "2026-12-01 08:00"),
    ("weekend", "2026-12-05 08:00"),
    ("dec15", "2026-12-15 08:00"),
    ("15dec", "2026-12-15 08:00"),
    ("december15-2pm", "2026-12-15 14:00"),
    ("dec159am", "2026-12-15 09:00"),
    ("dec19am", "2026-12-01 09:00"),
    ("3mar", "2027-03-03 08:00"),       # 3 March, not 3 minutes + "ar"
    ("1st", "2026-12-01 08:00"),
    ("15th", "2026-12-15 08:00"),
    ("9am", "2026-11-29 09:00"),        # already past today: tomorrow
    ("930pm", "2026-11-28 21:30"),
    ("1530", "2026-11-28 15:30"),
    ("noon", "2026-11-28 12:00"),
    ("in 2 days", "2026-11-30 10:30"),
    ("2days+tag", "2026-11-30 10:30"),
    ("3DAYS", "2026-12-01 10:30"),
])
def test_parse_when(text, expected):
    got = parse_when(text, NOW)
    assert got is not None, text
    assert got.strftime("%Y-%m-%d %H:%M") == expected


@pytest.mark.parametrize("text", ["", "bogus", "9", "3mon", "2h9am", "0min", "feb30", "25pm"])
def test_parse_when_rejects(text):
    assert parse_when(text, NOW) is None


# ---------------------------------------------------------------------------
# Receive -> todo -> send back
# ---------------------------------------------------------------------------

SECRET = base64.b64encode(b"test-webhook-secret").decode()
USER_EMAIL = "admin@example.com"  # the bootstrap admin, user 1, verified


def _post(client, event):
    body = json.dumps(event).encode()
    msg_id, ts = "msg_1", str(int(_time.time()))
    sig = base64.b64encode(hmac.new(base64.b64decode(SECRET),
                                    f"{msg_id}.{ts}.".encode() + body,
                                    hashlib.sha256).digest()).decode()
    return client.post("/webhooks/resend", data=body, headers={
        "svix-id": msg_id, "svix-timestamp": ts, "svix-signature": f"v1,{sig}",
        "Content-Type": "application/json",
    })


@pytest.fixture
def inbox(client, flask_app, monkeypatch, set_timezone):
    """Fake Resend: `emails` is what a fetch returns, `sent` what was mailed."""
    import followups
    import mail
    import routes.webhooks as wh
    from database import db
    from models import InboundEmail

    monkeypatch.setattr(wh, "RESEND_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(followups, "RESEND_API_KEY", "re_test")
    set_timezone("Australia/Sydney")
    with flask_app.app_context():
        InboundEmail.query.delete()
        db.session.commit()

    emails, sent = {}, []
    monkeypatch.setattr(followups, "_fetch", lambda eid: emails[eid])

    def fake_send(to, subject, html, reply_to=None, headers=None, text=None):
        sent.append({"to": to, "subject": subject, "html": html,
                     "reply_to": reply_to, "headers": headers})
        return True
    monkeypatch.setattr(mail, "send_email", fake_send)

    class Inbox:
        def receive(self, eid, to, subject="Call the plumber", text="Ring Bob on 0400 000 000",
                    sender=USER_EMAIL, auth="pass", extra_to=()):
            emails[eid] = {
                "id": eid, "from": f"Derek <{sender}>", "to": list(extra_to) + [to],
                "received_for": [to], "subject": subject, "text": text, "html": None,
                "message_id": f"<{eid}@mail.gmail.com>",
                "authentication": {"spf": auth, "dkim": auth, "dmarc": auth},
            }
            r = _post(client, {"type": "email.received",
                               "data": {"email_id": eid, "to": [to], "from": sender}})
            assert r.status_code == 200
            return r.get_json()["action"]

    inbox = Inbox()
    inbox.sent = sent
    return inbox


def _todos(flask_app):
    from models import Todo
    with flask_app.app_context():
        return [dict(t.to_dict(), email_followup=t.email_followup,
                     due_at=t.due_at, message_id=t.email_message_id)
                for t in Todo.query.order_by(Todo.id).all()]


def test_email_becomes_a_reminder(inbox, flask_app):
    assert inbox.receive("e1", "3days@fu.appfoundry.cc", subject="Fwd: Call the plumber") == "created"
    [t] = _todos(flask_app)
    assert t["title"] == "Call the plumber"
    assert t["email_followup"] and not t["done"]
    assert "Ring Bob" in t["notes"]
    assert t["message_id"] == "<e1@mail.gmail.com>"
    # Three days from now, to the minute.
    expected = datetime.now(SYD) + timedelta(days=3)
    got = t["due_at"].replace(tzinfo=ZoneInfo("UTC")).astimezone(SYD)
    assert abs((got - expected).total_seconds()) < 120
    assert inbox.sent == []  # no confirmation mail


def test_bcc_keeps_who_it_was_to(inbox, flask_app):
    inbox.receive("e1", "2days@fu.appfoundry.cc", extra_to=["client@example.org"])
    assert "To: client@example.org" in _todos(flask_app)[0]["notes"]


def test_same_email_twice_is_one_reminder(inbox, flask_app):
    inbox.receive("e1", "3days@fu.appfoundry.cc")
    assert inbox.receive("e1", "3days@fu.appfoundry.cc") == "duplicate"
    assert len(_todos(flask_app)) == 1


def test_stranger_sets_nothing(inbox, flask_app):
    """What they're told, and who isn't told: test_work_home.py."""
    assert inbox.receive("e1", "3days@fu.appfoundry.cc", sender="who@else.com") == "unknown-sender"
    assert _todos(flask_app) == []


def test_spoofed_sender_is_ignored(inbox, flask_app):
    assert inbox.receive("e1", "3days@fu.appfoundry.cc", auth="fail") == "not-authenticated"
    assert _todos(flask_app) == [] and inbox.sent == []


def test_unreadable_time_gets_a_reply(inbox, flask_app):
    assert inbox.receive("e1", "someday@fu.appfoundry.cc") == "unparsed"
    assert _todos(flask_app) == []
    [reply] = inbox.sent
    assert reply["to"] == USER_EMAIL and "someday@fu.appfoundry.cc" in reply["html"]


def _run_cron(flask_app, monkeypatch, at_utc):
    import followups
    import scheduling
    monkeypatch.setattr(scheduling, "now_utc", lambda: at_utc)
    with flask_app.app_context():
        followups.send_due(at_utc, log=lambda m: None)


def test_due_reminder_is_emailed_back_and_ticked(inbox, flask_app, monkeypatch):
    inbox.receive("e1", "1min@fu.appfoundry.cc")
    due = _todos(flask_app)[0]["due_at"]

    _run_cron(flask_app, monkeypatch, due - timedelta(seconds=30))
    assert inbox.sent == []

    _run_cron(flask_app, monkeypatch, due + timedelta(seconds=5))
    [out] = inbox.sent
    tid = _todos(flask_app)[0]["id"]
    assert out["to"] == USER_EMAIL
    assert out["subject"] == "Re: Call the plumber"
    assert out["reply_to"] == f"snooze-{tid}@fu.appfoundry.cc"
    assert out["headers"]["In-Reply-To"] == "<e1@mail.gmail.com>"
    assert "Ring Bob" in out["html"]
    assert _todos(flask_app)[0]["done"] is True

    # Ticked, so the next minute sends nothing more.
    _run_cron(flask_app, monkeypatch, due + timedelta(minutes=1))
    assert len(inbox.sent) == 1


def test_failed_send_is_retried(inbox, flask_app, monkeypatch):
    import mail
    inbox.receive("e1", "1min@fu.appfoundry.cc")
    due = _todos(flask_app)[0]["due_at"]
    monkeypatch.setattr(mail, "send_email", lambda *a, **k: False)
    _run_cron(flask_app, monkeypatch, due + timedelta(seconds=5))
    assert _todos(flask_app)[0]["done"] is False


def test_ticked_in_app_first_is_not_sent(inbox, flask_app, monkeypatch, api):
    inbox.receive("e1", "1min@fu.appfoundry.cc")
    t = _todos(flask_app)[0]
    api.patch(f"/todos/{t['id']}", {"done": True})
    _run_cron(flask_app, monkeypatch, t["due_at"] + timedelta(seconds=5))
    assert inbox.sent == []


def test_reply_snoozes(inbox, flask_app, monkeypatch):
    inbox.receive("e1", "1min@fu.appfoundry.cc")
    t = _todos(flask_app)[0]
    _run_cron(flask_app, monkeypatch, t["due_at"] + timedelta(seconds=5))
    assert _todos(flask_app)[0]["done"] is True

    assert inbox.receive("e2", f"snooze-{t['id']}@fu.appfoundry.cc",
                         subject="Re: Call the plumber",
                         text="tomorrow 9am\n\nOn Sat, Markd wrote:\n> Ring Bob") == "snoozed"
    after = _todos(flask_app)[0]
    assert after["done"] is False
    local = after["due_at"].replace(tzinfo=ZoneInfo("UTC")).astimezone(SYD)
    assert local.strftime("%H:%M") == "09:00"
    assert local.date() == (datetime.now(SYD) + timedelta(days=1)).date()


def test_snooze_of_someone_elses_todo_is_refused(inbox, flask_app):
    from database import db
    from models import Todo
    with flask_app.app_context():
        other = Todo(user_id=999, title="not yours")
        db.session.add(other)
        db.session.commit()
        oid = other.id
    assert inbox.receive("e1", f"snooze-{oid}@fu.appfoundry.cc", text="2days") == "snooze-missing"


def test_html_only_email_is_read_as_text():
    from followups import html_to_text
    assert html_to_text("<style>x{}</style><p>Hello</p><p>Bob &amp; Sue</p>") == "Hello\nBob & Sue"


def test_keep_address_stays_open_and_sends_once(inbox, flask_app, monkeypatch):
    from models import Todo
    assert inbox.receive("e1", "1min-keep@fu.appfoundry.cc") == "created"
    t = _todos(flask_app)[0]
    with flask_app.app_context():
        assert Todo.query.get(t["id"]).email_keep is True

    _run_cron(flask_app, monkeypatch, t["due_at"] + timedelta(seconds=5))
    assert len(inbox.sent) == 1
    assert "still open" in inbox.sent[0]["html"]
    assert _todos(flask_app)[0]["done"] is False

    # Left open, but not mailed again every minute.
    _run_cron(flask_app, monkeypatch, t["due_at"] + timedelta(minutes=1))
    assert len(inbox.sent) == 1


@pytest.mark.parametrize("addr", ["keep-3days", "3days.keep", "tomorrow9am-keep"])
def test_keep_works_in_any_position(inbox, flask_app, addr):
    assert inbox.receive("e1", f"{addr}@fu.appfoundry.cc") == "created"


def test_keep_reminder_can_be_snoozed_and_stays_keep(inbox, flask_app, monkeypatch):
    from models import Todo
    inbox.receive("e1", "1min-keep@fu.appfoundry.cc")
    t = _todos(flask_app)[0]
    _run_cron(flask_app, monkeypatch, t["due_at"] + timedelta(seconds=5))
    assert inbox.receive("e2", f"snooze-{t['id']}@fu.appfoundry.cc", text="2days") == "snoozed"
    with flask_app.app_context():
        todo = Todo.query.get(t["id"])
        assert todo.email_followup and todo.email_keep and not todo.done
