"""Email reminders: send or BCC an email to 3days@fu.appfoundry.cc and it
becomes a Markd todo that is emailed back at that time, then ticks itself off.

Flow:
  1. Resend receives the mail and posts `email.received` to /webhooks/resend.
     The webhook carries no body, so handle_received() fetches the email.
  2. The sender must be a verified Markd user and the mail must pass DKIM or
     DMARC, so nobody else can put things on someone's list. Mail from anyone
     else is dropped without a reply: answering unknown senders is backscatter.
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
from datetime import datetime, timedelta
from html.parser import HTMLParser

import resend

import antispam
import followup_time
import mail
import scheduling
from config import FOLLOWUP_DOMAIN, RESEND_API_KEY
from database import db
from models import InboundEmail, Todo, User, UserSettings

MAX_NOTES = 20000
LIMIT_INBOUND_PER_USER_DAY = (100, timedelta(days=1))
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


def _sender(email: dict):
    m = re.search(r"[^<\s]+@[^>\s]+", email.get("from") or "")
    if not m:
        return None
    user = User.query.filter_by(email=m[0].lower()).first()
    return user if user and user.email_verified else None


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

    user = _sender(email)
    if user is None:
        return "unknown-sender"
    if not _authenticated(email):
        return "not-authenticated"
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
        return _snooze(user, int(snooze[1]), email, now)

    keep = bool(_KEEP_RE.search(local))
    when = followup_time.parse_when(_KEEP_RE.sub(r"\1", local).strip("-_.+"), now)
    if when is None:
        _reply_cant_read(user, email, f"{local}@{FOLLOWUP_DOMAIN}")
        return "unparsed"
    _create(user, email, local, when, keep)
    return "created"


def _create(user, email, local, when, keep=False):
    subject = (email.get("subject") or "").strip()
    title = _FWD_RE.sub("", subject).strip() or "(no subject)"
    lines = [f"Email reminder ({local}@{FOLLOWUP_DOMAIN})"]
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
        email_message_id=(email.get("message_id") or "")[:998] or None,
    ))
    db.session.commit()


def _snooze(user, todo_id, email, now) -> str:
    todo = db.session.get(Todo, todo_id)
    if todo is None or todo.user_id != user.id:
        _send(user.email, "Re: " + (email.get("subject") or "your reminder"),
              _layout("That reminder no longer exists in Markd, so there was nothing to snooze."),
              in_reply_to=email.get("message_id"))
        return "snooze-missing"
    line = _first_line(_body_text(email))
    when = followup_time.parse_when(line, now)
    if when is None:
        _reply_cant_read(user, email, line or "(empty reply)")
        return "snooze-unparsed"
    todo.due_at, todo.due_on = scheduling.due_fields(
        when.date(), when.time().replace(second=0, microsecond=0), when.tzinfo)
    todo.done = False
    todo.notified_at = None
    todo.email_followup = True
    db.session.commit()
    return "snoozed"


def _reply_cant_read(user, email, what):
    _send(user.email, "Re: " + (email.get("subject") or "your reminder"), _layout(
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
    headers = None
    if in_reply_to:
        headers = {"In-Reply-To": in_reply_to, "References": in_reply_to}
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
        ok = _send(user.email, subject, reminder_email(todo),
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
