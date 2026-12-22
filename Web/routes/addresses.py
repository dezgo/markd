"""A person's other email addresses, so follow-ups work from each of them.

Adding one sends a confirmation to it. Nothing is accepted from it, and nothing
is sent to it, until someone who can read that inbox confirms.
"""

import secrets
from datetime import timedelta

from flask import Blueprint, jsonify, render_template, request, url_for

import antispam
import scheduling
from accounts import current_user, current_user_id, require_session
from database import db
from mail import VERIFY_TOKEN_HOURS, send_address_email
from models import SPACES, User, UserAddress

bp = Blueprint("addresses", __name__)

MAX_ADDRESSES = 5
#: Confirmation emails one account can cause in a day, resends included.
LIMIT_CONFIRM_DAY = (10, timedelta(days=1))


def _mine(address_id):
    return UserAddress.query.filter_by(id=address_id, user_id=current_user_id()).first()


@bp.route("/api/addresses", methods=["GET"])
@require_session
def list_addresses():
    rows = UserAddress.query.filter_by(user_id=current_user_id()).order_by(UserAddress.id).all()
    return jsonify([a.to_dict() for a in rows])


@bp.route("/api/addresses", methods=["POST"])
@require_session
def add_address():
    """Add an address, or send its confirmation again if it's still waiting."""
    data = request.get_json(silent=True) or {}
    user = current_user()
    email = str(data.get("email") or "").strip().lower()
    space = data.get("space") or "work"
    if space not in SPACES:
        return jsonify({"error": f"space must be one of: {', '.join(SPACES)}"}), 400

    row = UserAddress.query.filter_by(user_id=user.id, email=email).first()
    if email == user.email or (row and row.verified):
        return jsonify({"error": "That address is already on your account."}), 400
    if row is None and UserAddress.query.filter_by(user_id=user.id).count() >= MAX_ADDRESSES:
        return jsonify({"error": f"You can add up to {MAX_ADDRESSES} addresses."}), 400
    # Before the DNS check, so this can't be used as a free DNS prober.
    key = f"address:user:{user.id}"
    if antispam.rate_exceeded(key, LIMIT_CONFIRM_DAY):
        return jsonify({"error": "Too many confirmation emails today. Try again tomorrow."}), 429
    antispam.record_event(key)
    if antispam.validate_email_address(email):
        return jsonify({"error": "That address doesn't look like it can receive mail."}), 400
    if User.query.filter_by(email=email, email_verified=True).first():
        return jsonify({"error": "That address has its own Markd account."}), 400

    if row is None:
        row = UserAddress(user_id=user.id, email=email)
        db.session.add(row)
    row.space = space
    row.token = secrets.token_urlsafe(32)
    row.token_expires_at = scheduling.now_utc() + timedelta(hours=VERIFY_TOKEN_HOURS)
    db.session.commit()
    if not send_address_email(row, user):
        return jsonify({"error": "The confirmation email couldn't be sent. Try again later.",
                        "address": row.to_dict()}), 502
    return jsonify(row.to_dict()), 201


@bp.route("/api/addresses/<int:address_id>", methods=["PATCH"])
@require_session
def update_address(address_id):
    row = _mine(address_id)
    if row is None:
        return jsonify({"error": "No such address."}), 404
    space = (request.get_json(silent=True) or {}).get("space")
    if space not in SPACES:
        return jsonify({"error": f"space must be one of: {', '.join(SPACES)}"}), 400
    row.space = space
    db.session.commit()
    return jsonify(row.to_dict())


@bp.route("/api/addresses/<int:address_id>", methods=["DELETE"])
@require_session
def delete_address(address_id):
    """Reminders still waiting from it go to the account's own address."""
    row = _mine(address_id)
    if row is None:
        return jsonify({"error": "No such address."}), 404
    db.session.delete(row)
    db.session.commit()
    return "", 204


@bp.route("/addresses/confirm/<token>", methods=["GET", "POST"])
def confirm_address(token):
    """GET only shows a button: mail scanners fetch every link (see auth.py).

    No sign-in needed. Holding the token proves the inbox, and the page names
    the account it's being added to.
    """
    row = UserAddress.query.filter_by(token=token).first()
    if row is None or row.token_expires_at < scheduling.now_utc():
        return render_template("auth_message.html", title="Link invalid",
                               message="This link has been used or has expired. You can send a "
                                       "new one from Settings.",
                               link_text="Open settings", link_href=url_for("settings.settings_page"))
    if request.method == "GET":
        owner = db.session.get(User, row.user_id)
        return render_template("address_confirm.html", token=token, email=row.email,
                               owner=owner.email)
    row.verified, row.token, row.token_expires_at = True, None, None
    db.session.commit()
    return render_template("auth_message.html", title="Address added",
                           message=f"Email reminders now work from {row.email}.",
                           link_text="Open Markd", link_href=url_for("pages.app_home"))
