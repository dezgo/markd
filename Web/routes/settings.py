"""User settings: the daily overdue check, daily effort target, timezone, and theme."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, current_app, jsonify, render_template, request, url_for

import oauth
from accounts import current_user, current_user_id, get_or_create_settings, require_session
from config import FOLLOWUP_DOMAIN, THEMES
from database import db
from recurrence import valid_time

bp = Blueprint("settings", __name__)


@bp.route("/settings")
@require_session
def settings_page():
    s = get_or_create_settings(current_user_id())
    return render_template("settings.html", settings=s,
                           account_email=current_user().email, followup_domain=FOLLOWUP_DOMAIN,
                           version=current_app.config["APP_VERSION"],
                           mcp_url=url_for("mcp.mcp", _external=True),
                           assistants=oauth.connected_assistants(current_user_id()))


@bp.route("/api/settings", methods=["GET"])
@require_session
def get_settings():
    s = get_or_create_settings(current_user_id())
    return jsonify(s.to_dict())


@bp.route("/api/settings", methods=["PATCH"])
@require_session
def update_settings():
    data = request.get_json(silent=True) or {}
    s = get_or_create_settings(current_user_id())

    if "overdue_check_enabled" in data:
        s.overdue_check_enabled = bool(data["overdue_check_enabled"])

    if "overdue_check_time" in data:
        t = data["overdue_check_time"]
        if not isinstance(t, str) or not valid_time(t):
            return jsonify({"error": "overdue_check_time must be HH:MM"}), 400
        s.overdue_check_time = t

    if "streak_reminder_enabled" in data:
        s.streak_reminder_enabled = bool(data["streak_reminder_enabled"])

    if "streak_reminder_time" in data:
        t = data["streak_reminder_time"]
        if not isinstance(t, str) or not valid_time(t):
            return jsonify({"error": "streak_reminder_time must be HH:MM"}), 400
        s.streak_reminder_time = t

    if "timezone" in data:
        tz = data["timezone"]
        if not isinstance(tz, str) or not tz:
            return jsonify({"error": "timezone must be a non-empty IANA name"}), 400
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError:
            return jsonify({"error": f"unknown timezone: {tz}"}), 400
        s.timezone = tz

    if "theme" in data:
        theme = data["theme"]
        if theme not in THEMES:
            return jsonify({"error": f"theme must be one of: {', '.join(sorted(THEMES))}"}), 400
        s.theme = theme

    if "daily_target_minutes" in data:
        raw = data["daily_target_minutes"]
        if isinstance(raw, bool) or not isinstance(raw, int) or not 5 <= raw <= 480:
            return jsonify({"error": "daily_target_minutes must be a whole number from 5 to 480"}), 400
        s.daily_target_minutes = raw

    db.session.commit()
    return jsonify(s.to_dict())
