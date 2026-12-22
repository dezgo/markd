"""Email reminders: send or BCC an email to 3days@fu.appfoundry.cc and it
becomes a Markd todo that is emailed back at that time, then ticks itself off.

Flow:
  1. Resend receives the mail and posts `email.received` to /webhooks/resend.
     The webhook carries no body, so handle_received() fetches the email.
  2. The sender must be a verified Markd user, writing from the account's own
     address or another they've confirmed (UserAddress), and the mail must pass
     DKIM or DMARC, so nobody else can put things on someone's list. An unknown
     sender who passes gets one short "not set up" reply a day, because the
     usual cause is a real user on their other address. Mail that fails the
     check gets no reply: its From is probably forged, so that's backscatter.
     A work address's mail is kept as subject + link only (_create).
  3. The address says when (followup_time.py). "keep" in it (3days-keep@)
     leaves the todo open after it is emailed back instead of ticking it. snooze-<id>@ is the Reply-To of
     a reminder email, and the first line of the reply says when to bring it
     back again.
  4. send_due() runs inside the per-minute notifications cron, after the push
     has gone out, so a reminder still gets its push before it ticks itself off.
"""

import html
import re
import sys
import urllib.parse
from datetime import datetime, timedelta
from html.parser import HTMLParser

import requests
import resend

import antispam
import followup_time
import mail
import scheduling
from config import APP_URL, FOLLOWUP_DOMAIN, RESEND_API_KEY
from database import db
from models import InboundEmail, Todo, User, UserAddress, UserSettings

MAX_NOTES = 20000
LIMIT_INBOUND_PER_USER_DAY = (100, timedelta(days=1))
# "Not set up" replies: one a day to an address, and few in all, so a burst of
# spam can't turn Markd into a sender of junk.
LIMIT_REJECT_ADDRESS_DAY = (1, timedelta(days=1))
LIMIT_REJECT_ALL_DAY = (20, timedelta(days=1))
_ROBOT_RE = re.compile(r"^(mailer-daemon|postmaster|bounces?|no-?reply|do-?not-?reply|notifications?)([-+.=]|@)", re.I)
_SNOOZE_RE = re.compile(r"^snooze-(\d+)$")
# "keep" anywhere in the address as its own word: 3days-keep@, keep-fri3pm@, 2h.keep@
_KEEP_RE = re.compile(r"(^|[-_.+])keep(?=[-_.+]|$)")
_FWD_RE = re.compile(r"^\s*((fwd?|fw|re)\s*:\s*)+", re.I)


def _log(msg):
    print(f"followups: {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Receiving
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    p = _TextExtractor()
    p.feed(markup or "")
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


def _body_text(email: dict) -> str:
    text = (email.get("text") or "").strip()
    if not text and email.get("html"):
        text = html_to_text(email["html"])
    return text


def _our_addresses(email: dict) -> list:
    """Local parts of every recipient at the followup domain. BCC'd mail only
    shows us in received_for, so that is looked at first."""
    seen = []
    for key in ("received_for", "to", "cc", "bcc"):
        vals = email.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        for addr in vals:
            m = re.search(r"([^<\s@]+)@([^>\s]+)", addr or "")
            if m and m[2].lower() == FOLLOWUP_DOMAIN and m[1].lower() not in seen:
                seen.append(m[1].lower())
    return seen


def _authenticated(email: dict) -> bool:
    auth = email.get("authentication") or {}
    return auth.get("dkim") == "pass" or auth.get("dmarc") == "pass"


def _from_address(email: dict):
    m = re.search(r"[^<\s]+@[^>\s]+", email.get("from") or "")
    return m[0].lower() if m else None


def _sender(address):
    """(user, space) for a verified address, else (None, None).

    Someone's own account wins over another account's extra address.
    """
    if not address:
        return None, None
    user = User.query.filter_by(email=address, email_verified=True).first()
    if user:
        return user, "home"
    extra = UserAddress.query.filter_by(email=address, verified=True).order_by(
        UserAddress.id).first()
    return (db.session.get(User, extra.user_id), extra.space) if extra else (None, None)


def _return_address(todo, user) -> str:
    """Where a reminder goes back to: the address it came from, as long as
    that is still one of the owner's."""
    to = todo.email_followup_to
    if to and UserAddress.query.filter_by(user_id=user.id, email=to, verified=True).first():
        return to
    return user.email


def _reject_unknown(address, email) -> None:
    """Tell a genuine but unknown sender why nothing was set."""
    headers = {k.lower(): str(v) for k, v in _headers(email).items()}
    robot = (_ROBOT_RE.match(address)
             or headers.get("auto-submitted", "no").lower() != "no"
             or headers.get("precedence", "").lower() in ("bulk", "list", "junk")
             or "list-id" in headers or "list-unsubscribe" in headers)
    if (robot or not _authenticated(email)
            or antispam.rate_exceeded(f"reject:{address}"[:160], LIMIT_REJECT_ADDRESS_DAY)
            or antispam.rate_exceeded("reject:all", LIMIT_REJECT_ALL_DAY)):
        return
    antispam.record_event(f"reject:{address}"[:160])
    antispam.record_event("reject:all")
    _send(address, "Re: " + (email.get("subject") or "your reminder"), _layout(
        f"<b>No reminder was set.</b> {html.escape(address)} isn't set up with a Markd account."
        f"<br><br>If you use Markd with a different address, add this one under "
        f'<a href="{APP_URL}/settings">Settings → Email addresses</a>, then send it again.'
    ), in_reply_to=email.get("message_id"))


def _headers(email: dict) -> dict:
    h = email.get("headers") or {}
    if isinstance(h, list):  # [{"name":…, "value":…}]
        return {i.get("name", ""): i.get("value", "") for i in h}
    return h


def _forget(email_id) -> None:
    """Have Postie drop its copy now rather than in 30 days. Best effort: real
    Resend has no such call, and the reminder is already saved."""
    try:
        r = requests.delete(f"{resend.api_url}/emails/receiving/{email_id}",
                            headers={"Authorization": f"Bearer {RESEND_API_KEY}"}, timeout=10)
        if not r.ok:
            _log(f"{email_id}: mail service kept its copy ({r.status_code})")
    except requests.RequestException as e:
        _log(f"{email_id}: mail service kept its copy ({e})")


def _user_now(user_id):
    s = db.session.get(UserSettings, user_id)
    tz = scheduling.resolve_tz(s.timezone if s else None)
    return datetime.now(tz)


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith(">"):
            return line[:80]
    return ""


def _when_text(when) -> str:
    return when.strftime("%a %-d %b at %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _fetch(email_id: str) -> dict:
    return dict(resend.Emails.Receiving.get(email_id))


def handle_received(data: dict) -> str:
    """Process one `email.received` webhook. Returns a short outcome for the log."""
    email_id = data.get("email_id") or data.get("id")
    if not email_id:
        return "no-id"
    if db.session.get(InboundEmail, email_id) is not None:
        return "duplicate"
    record = InboundEmail(email_id=email_id)
    db.session.add(record)
    db.session.commit()

    record.outcome = _process(email_id, data)
    db.session.commit()
    _log(f"{email_id}: {record.outcome}")
    return record.outcome


def _process(email_id, data) -> str:
    if not RESEND_API_KEY:
        return "no-api-key"
    try:
        email = _fetch(email_id)
    except Exception as e:
        _log(f"fetch failed for {email_id}: {e}")
        return "fetch-failed"

    address = _from_address(email)
    user, space = _sender(address)
    if user is None:
        if address:
            _reject_unknown(address, email)
        return "unknown-sender"
    if not _authenticated(email):
        return "not-authenticated"
    try:
        return _accept(user, address, space, email, data)
    finally:
        if space == "work":
            _forget(email_id)


def _accept(user, address, space, email, data) -> str:
    if antispam.rate_exceeded(f"inbound:user:{user.id}", LIMIT_INBOUND_PER_USER_DAY):
        return "rate-limited"
    antispam.record_event(f"inbound:user:{user.id}")

    locals_ = _our_addresses({**data, **email})
    if not locals_:
        return "not-ours"
    local = locals_[0]
    now = _user_now(user.id)

    snooze = _SNOOZE_RE.match(local)
    if snooze:
        return _snooze(user, address, int(snooze[1]), email, now)

    keep = bool(_KEEP_RE.search(local))
    when = followup_time.parse_when(_KEEP_RE.sub(r"\1", local).strip("-_.+"), now)
    if when is None:
        _reply_cant_read(address, email, f"{local}@{FOLLOWUP_DOMAIN}")
        return "unparsed"
    _create(user, email, local, when, keep, address, space)
    return "created"


def _find_link(address, message_id):
    """A link that opens the original in Gmail, for mail that Gmail sent."""
    mid = (message_id or "").strip().strip("<>")
    if not mid.endswith("@mail.gmail.com"):
        return None
    return (f"https://mail.google.com/mail/?authuser={urllib.parse.quote(address)}"
            f"#search/rfc822msgid%3A{urllib.parse.quote(mid, safe='')}")


def _create(user, email, local, when, keep, address, space):
    subject = (email.get("subject") or "").strip()
    title = _FWD_RE.sub("", subject).strip() or "(no subject)"
    lines = [f"Email reminder ({local}@{FOLLOWUP_DOMAIN})"]
    if space == "work":
        # Work mail can hold customers' details, so none of it is copied here:
        # not the body, not who it was to. The reminder threads with the
        # original in their inbox, which is where the rest belongs.
        link = _find_link(address, email.get("message_id"))
        if link:
            lines.append(f"Open the email: {link}")
        email = {**email, "to": [], "text": "", "html": ""}
    others = [a for a in (email.get("to") or []) if FOLLOWUP_DOMAIN not in (a or "").lower()]
    if others:
        lines.append("To: " + ", ".join(others))
    body = _body_text(email)
    notes = "\n".join(lines) + ("\n\n" + body if body else "")
    if len(notes) > MAX_NOTES:
        notes = notes[:MAX_NOTES] + "\n…(cut short)"

    due_at, _ = scheduling.due_fields(when.date(), when.time().replace(second=0, microsecond=0),
                                      when.tzinfo)
    db.session.add(Todo(
        user_id=user.id, title=title[:500], notes=notes, due_at=due_at,
        email_followup=True,
        email_keep=keep,
        email_followup_to=address if address != user.email else None,
        space=space,
        email_message_id=(email.get("message_id") or "")[:998] or None,
    ))
    db.session.commit()


def _snooze(user, address, todo_id, email, now) -> str:
    todo = db.session.get(Todo, todo_id)
    if todo is None or todo.user_id != user.id:
        _send(address, "Re: " + (email.get("subject") or "your reminder"),
              _layout("That reminder no longer exists in Markd, so there was nothing to snooze."),
              in_reply_to=email.get("message_id"))
        return "snooze-missing"
    line = _first_line(_body_text(email))
    when = followup_time.parse_when(line, now)
    if when is None:
        _reply_cant_read(address, email, line or "(empty reply)")
        return "snooze-unparsed"
    todo.due_at, todo.due_on = scheduling.due_fields(
        when.date(), when.time().replace(second=0, microsecond=0), when.tzinfo)
    todo.done = False
    todo.notified_at = None
    todo.email_followup = True
    db.session.commit()
    return "snoozed"


def _reply_cant_read(address, email, what):
    _send(address, "Re: " + (email.get("subject") or "your reminder"), _layout(
        f"Markd couldn't work out what time <b>{html.escape(what)}</b> means, so no "
        f"reminder was set.<br><br>Try one of: {html.escape(followup_time.EXAMPLES)} "
        f"— for example <b>3days@{FOLLOWUP_DOMAIN}</b>."
    ), in_reply_to=email.get("message_id"))


# ---------------------------------------------------------------------------
# Sending back
# ---------------------------------------------------------------------------

def _layout(inner_html: str) -> str:
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:16px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#111827;font-size:15px;line-height:1.5;">
{inner_html}
</body></html>"""


def _send(to, subject, html_body, reply_to=None, in_reply_to=None):
    # Auto-Submitted stops out-of-office replies and loops with other robots.
    headers = {"Auto-Submitted": "auto-generated"}
    if in_reply_to:
        headers.update({"In-Reply-To": in_reply_to, "References": in_reply_to})
    return mail.send_email(to, subject, html_body, reply_to=reply_to, headers=headers)


def reminder_email(todo) -> str:
    notes = html.escape(todo.notes or "")
    return _layout(f"""
<p style="margin:0 0 4px;font-size:18px;font-weight:600;">{html.escape(todo.title)}</p>
<p style="margin:0 0 16px;color:#6b7280;font-size:13px;">Your Markd reminder. {"It's still open in Markd until you tick it." if todo.email_keep else "It's been ticked off."}</p>
<div style="white-space:pre-wrap;border-left:3px solid #6366f1;padding:4px 0 4px 12px;margin:0 0 20px;">{notes}</div>
<p style="margin:0;color:#6b7280;font-size:13px;">To bring it back later, reply with a time on the first line
(e.g. <b>2days</b>, <b>tomorrow 9am</b>, <b>fri 3pm</b>).</p>""")


def send_due(now_utc, log=_log):
    """Email every due reminder back to its owner and tick it off.

    A failed send leaves it open, so it is retried on the next run.
    """
    due = Todo.query.filter(
        Todo.email_followup == True,  # noqa: E712
        Todo.done == False,  # noqa: E712
        Todo.due_at != None,  # noqa: E711
        Todo.due_at <= now_utc,
    ).all()
    for todo in due:
        user = db.session.get(User, todo.user_id)
        if user is None:
            continue
        subject = todo.title
        if todo.email_message_id:
            subject = "Re: " + todo.title
        ok = _send(_return_address(todo, user), subject, reminder_email(todo),
                   reply_to=f"snooze-{todo.id}@{FOLLOWUP_DOMAIN}",
                   in_reply_to=todo.email_message_id)
        if ok:
            todo.notified_at = todo.notified_at or now_utc
            if todo.email_keep:
                todo.email_followup = False  # sent once; stays open as a normal task
                log(f"  email reminder {todo.id} '{todo.title}' -> user {user.id}, kept open")
            else:
                todo.done = True
                log(f"  email reminder {todo.id} '{todo.title}' -> user {user.id}, ticked off")
        else:
            log(f"  email reminder {todo.id} send failed, will retry")
    db.session.commit()
    return len(due)
