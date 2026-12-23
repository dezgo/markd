from datetime import datetime, timezone
from database import db


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    email_verified = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


#: The two halves of someone's life a todo can belong to. Home is the default,
#: so an account that never adds a work address never has to think about it.
SPACES = ("home", "work")


class UserAddress(db.Model):
    """Another address of the same person's, e.g. their work one.

    Follow-ups (followups.py) are accepted from it once it is verified, land in
    its space, and are emailed back to it. The account's own address is
    User.email and always means Home. It is not a way to sign in.
    """
    __tablename__ = "user_addresses"
    __table_args__ = (db.UniqueConstraint("user_id", "email"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=False, index=True)
    space = db.Column(db.String(8), default="work", nullable=False)
    verified = db.Column(db.Boolean, default=False, nullable=False)
    token = db.Column(db.String(64), unique=True, nullable=True)
    token_expires_at = db.Column(db.DateTime, nullable=True)  # naive UTC
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def to_dict(self):
        return {"id": self.id, "email": self.email, "space": self.space,
                "verified": bool(self.verified)}


class EmailToken(db.Model):
    __tablename__ = "email_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    purpose = db.Column(db.String(10), nullable=False)  # 'verify' | 'reset'
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class RateEvent(db.Model):
    """One row per rate-limited action. Counted over a sliding window.

    `key` is a namespaced bucket, e.g. "signup:ip:203.0.113.4", "signup:global",
    "forgot:ip:...". Rows older than the longest window are pruned opportunistically.
    DB-backed rather than in-process because gunicorn runs 2 workers, which would
    otherwise let every limit through at twice the intended rate.
    """
    __tablename__ = "rate_events"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(160), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           nullable=False, index=True)


class SuppressedEmail(db.Model):
    """Addresses we must never mail again — hard bounces and spam complaints.

    Fed by the Resend webhook. Checked before every send, so one bounce can't
    turn into repeated sends against the same dead mailbox.
    """
    __tablename__ = "suppressed_emails"

    email = db.Column(db.String(255), primary_key=True)
    reason = db.Column(db.String(32), nullable=False)  # 'bounced' | 'complained' | 'manual'
    detail = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class SchemaMigration(db.Model):
    """One row per data migration that has run.

    _ensure_columns handles adding columns, but a backfill must run exactly
    once: re-running one that reads a legacy column would resurrect values the
    user has since cleared. There was no record of what had run before this.
    """
    __tablename__ = "schema_migrations"

    name = db.Column(db.String(100), primary_key=True)
    applied_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class Todo(db.Model):
    __tablename__ = "todos"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    title = db.Column(db.String(500), nullable=False)
    done = db.Column(db.Boolean, default=False, nullable=False)

    # When a todo is due. At most one of these is ever set:
    #   due_at  — a UTC instant, for a todo with a time of day.
    #   due_on  — a plain local calendar date, for an all-day todo.
    # They replace the old due_date + due_time pair, where a single column
    # meant a *local* date on its own but a *UTC* date once a time was present.
    # That ambiguity is what put weekday recurrences on the wrong day.
    due_at = db.Column(db.DateTime, nullable=True, index=True)
    due_on = db.Column(db.Date, nullable=True, index=True)

    # Legacy. Frozen at the point of the due_at/due_on migration and no longer
    # read or written, so redeploying an older build still finds valid data.
    # Safe to drop once this release has bedded in.
    due_date = db.Column(db.Date, nullable=True)
    due_time = db.Column(db.String(5), nullable=True)

    notes = db.Column(db.Text, nullable=True)
    spawned_from_id = db.Column(db.Integer, nullable=True)
    recurrence_interval = db.Column(db.Integer, nullable=True)
    recurrence_unit = db.Column(db.String(20), nullable=True)
    recurrence_days = db.Column(db.String(15), nullable=True)  # CSV of JS weekday nums (Sun=0..Sat=6)
    notified_at = db.Column(db.DateTime, nullable=True)
    # Email reminders (followups.py). An email_followup todo is mailed back to
    # its owner when due and then ticks itself off. email_message_id is the
    # original email's Message-ID, so the reminder threads with it.
    email_followup = db.Column(db.Boolean, default=False, nullable=False)
    # Sent to a "-keep" address: emailed back but left open rather than ticked.
    # email_followup is cleared once it has been sent, so it goes out only once.
    email_keep = db.Column(db.Boolean, default=False, nullable=False)
    email_message_id = db.Column(db.String(998), nullable=True)
    # Which of the owner's addresses it came from, so it goes back there.
    # Null means the account's own address.
    email_followup_to = db.Column(db.String(255), nullable=True)
    # "home" or "work" (SPACES). The app's switch filters on it.
    space = db.Column(db.String(8), default="home", nullable=False)
    # "What can I do now?" (suggest.py). A todo is offered there only when both
    # are set; null means it hasn't been opted in.
    suggest_category = db.Column(db.String(20), nullable=True)
    estimate_minutes = db.Column(db.Integer, nullable=True)
    # Most todos are flexible: the date is a suggestion. A missed flexible todo
    # is "ready when you are", never overdue, and its repeat counts from the
    # day it was actually done. Only a deadline todo goes overdue and nags.
    deadline = db.Column(db.Boolean, default=False, nullable=False)
    # A repeat that matters less than a to-do (cleaning, say). If it isn't done
    # by the time the next one comes round, it rolls over to that one instead of
    # waiting (routines.py). It never pushes, never counts as "on the list" for
    # the streak, and has its own section. Never set together with deadline.
    routine = db.Column(db.Boolean, default=False, nullable=False)
    # When it was ticked off (UTC) and the minutes of effort it earned, for
    # the daily effort tally (progress.py). Both cleared on untick.
    done_at = db.Column(db.DateTime, nullable=True, index=True)
    minutes_spent = db.Column(db.Integer, nullable=True)
    # The timer. Set when the owner taps Start; ticking off then records the
    # elapsed minutes as minutes_spent. It stays set on the done todo until the
    # owner confirms or corrects those minutes (the Today strip asks), because
    # a timer left running while they procrastinated is only a first guess.
    started_at = db.Column(db.DateTime, nullable=True)
    # Skipped rather than done: a repeat the owner let go. Counts no minutes.
    skipped = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def last_done(self):
        """When a repeat was last actually done (UTC, ISO + Z): walks back past
        skipped ones. Before v82 done_at wasn't kept, so updated_at stands in."""
        if self.done or not self.spawned_from_id:
            return None
        prev, hops = db.session.get(Todo, self.spawned_from_id), 0
        while prev is not None and hops < 50:
            if prev.done and not prev.skipped:
                return (prev.done_at or prev.updated_at).isoformat() + "Z"
            if not prev.spawned_from_id:
                return None
            prev, hops = db.session.get(Todo, prev.spawned_from_id), hops + 1
        return None

    def to_dict(self):
        # The API keeps the due_date + due_time shape the clients already speak.
        # Only the storage changed; splitting the instant back out here means
        # the PWA and the mobile apps need no coordinated release.
        if self.due_at is not None:
            due_date, due_time = self.due_at.date().isoformat(), self.due_at.strftime("%H:%M")
        elif self.due_on is not None:
            due_date, due_time = self.due_on.isoformat(), None
        else:
            due_date, due_time = None, None

        return {
            "id": self.id,
            "title": self.title,
            "done": self.done,
            "due_date": due_date,
            "due_time": due_time,
            "notes": self.notes,
            "spawned_from_id": self.spawned_from_id,
            "recurrence_interval": self.recurrence_interval,
            "recurrence_unit": self.recurrence_unit,
            "recurrence_days": self.recurrence_days,
            "suggest_category": self.suggest_category,
            "estimate_minutes": self.estimate_minutes,
            "deadline": bool(self.deadline),
            "routine": bool(self.routine),
            "space": self.space or "home",
            # Waiting to be emailed back. The app keeps it out of the list until then.
            "followup": bool(self.email_followup) and not self.done,
            "done_at": self.done_at.isoformat() if self.done_at else None,
            "minutes_spent": self.minutes_spent,
            "started_at": self.started_at.isoformat() + "Z" if self.started_at else None,
            "skipped": bool(self.skipped),
            "last_done": self.last_done(),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class InboundEmail(db.Model):
    """One row per received email already handled, keyed by Resend's id.

    Resend retries a webhook it thinks failed, so without this one email could
    become two reminders.
    """
    __tablename__ = "inbound_emails"

    email_id = db.Column(db.String(64), primary_key=True)
    outcome = db.Column(db.String(32), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class PushSubscription(db.Model):
    __tablename__ = "push_subscriptions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    endpoint = db.Column(db.Text, nullable=False, unique=True)
    p256dh = db.Column(db.Text, nullable=False)
    auth = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class UserSettings(db.Model):
    __tablename__ = "user_settings"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    overdue_check_enabled = db.Column(db.Boolean, default=True, nullable=False)
    overdue_check_time = db.Column(db.String(5), default="07:00", nullable=False)  # "HH:MM" in user's local TZ
    timezone = db.Column(db.String(64), default="UTC", nullable=False)  # IANA name
    last_overdue_check_date = db.Column(db.Date, nullable=True)  # last day a nag fired, in user's local TZ
    theme = db.Column(db.String(16), default="indigo", nullable=False)
    # Minutes of to-do effort that make a day a win.
    daily_target_minutes = db.Column(db.Integer, default=30, nullable=False)
    # One push at this local time when today's still short and the streak would break.
    streak_reminder_enabled = db.Column(db.Boolean, default=True, nullable=False)
    streak_reminder_time = db.Column(db.String(5), default="18:00", nullable=False)
    last_streak_reminder_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self):
        return {
            "overdue_check_enabled": self.overdue_check_enabled,
            "overdue_check_time": self.overdue_check_time,
            "timezone": self.timezone,
            "theme": self.theme,
            "daily_target_minutes": self.daily_target_minutes,
            "streak_reminder_enabled": self.streak_reminder_enabled,
            "streak_reminder_time": self.streak_reminder_time,
        }


class OAuthClient(db.Model):
    """An AI assistant (Claude, ChatGPT) that registered itself to connect to Markd.

    Markd is its own small OAuth server for the connector at /mcp (oauth.py).
    Codes and tokens are stored only as SHA-256 hashes.
    """
    __tablename__ = "oauth_clients"

    client_id = db.Column(db.String(64), primary_key=True)
    client_name = db.Column(db.String(100), nullable=False, default="")
    redirect_uris = db.Column(db.Text, nullable=False)  # JSON array
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class OAuthCode(db.Model):
    __tablename__ = "oauth_codes"

    code_hash = db.Column(db.String(64), primary_key=True)
    client_id = db.Column(db.String(64), db.ForeignKey("oauth_clients.client_id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    redirect_uri = db.Column(db.Text, nullable=False)
    code_challenge = db.Column(db.String(128), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)  # naive UTC


class OAuthToken(db.Model):
    __tablename__ = "oauth_tokens"

    token_hash = db.Column(db.String(64), primary_key=True)
    kind = db.Column(db.String(10), nullable=False)  # "access" or "refresh"
    client_id = db.Column(db.String(64), db.ForeignKey("oauth_clients.client_id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)  # naive UTC
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    client = db.relationship("OAuthClient")
