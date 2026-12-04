"""OAuth endpoints the AI assistants' connectors talk to, plus the approval page.

Discovery runs: the assistant calls /mcp without a token, gets a 401 pointing
at the protected-resource document, which names this site as the authorization
server, whose metadata lists the endpoints below.
"""

import secrets
import sys
import time
from collections import defaultdict, deque
from urllib.parse import urlencode, urlparse

from flask import Blueprint, abort, jsonify, redirect, render_template, request, session, url_for

import antispam
import oauth
from accounts import current_user

bp = Blueprint("oauth", __name__)

AUTHORISE_PARAMS = (
    "client_id", "redirect_uri", "response_type", "code_challenge",
    "code_challenge_method", "state", "scope", "resource",
)

_hits: dict[str, deque] = defaultdict(deque)


def rate_ok(bucket: str, limit: int, window_seconds: int) -> bool:
    """A per-process sliding window, keyed by bucket + client IP."""
    key = f"{bucket}:{antispam.client_ip()}"
    now = time.monotonic()
    q = _hits[key]
    while q and q[0] < now - window_seconds:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def base_url() -> str:
    """This site's origin as the client sees it (ProxyFix makes it https behind nginx)."""
    return request.url_root.rstrip("/")


def resource_metadata_url() -> str:
    return f"{base_url()}/.well-known/oauth-protected-resource"


def _no_store(body: dict, status: int = 200):
    resp = jsonify(body)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ discovery


@bp.get("/.well-known/oauth-protected-resource")
@bp.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource():
    return jsonify({
        # Must equal the URL as typed into the assistant, path included.
        "resource": f"{base_url()}/mcp",
        "authorization_servers": [base_url()],
        "scopes_supported": [oauth.SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "Markd",
    })


@bp.get("/.well-known/oauth-authorization-server")
@bp.get("/.well-known/oauth-authorization-server/mcp")
def authorisation_server():
    base = base_url()
    return jsonify({
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [oauth.SCOPE],
        # We put iss on every redirect back (RFC 9207); ChatGPT then uses its stable callback.
        "authorization_response_iss_parameter_supported": True,
    })


# --------------------------------------------------------------- registration


@bp.post("/oauth/register")
def register():
    # Unauthenticated by design (that's what DCR is), so capped.
    if not rate_ok("oauth-register", 20, 3600):
        return _no_store({"error": "slow_down", "error_description": "Too many registrations."}, 429)
    try:
        client = oauth.register_client(request.get_json(silent=True) or {})
    except oauth.OAuthError as exc:
        return _no_store({"error": exc.error, "error_description": exc.description}, 400)
    log(f"oauth: registered client {client.client_id} ({client.client_name})")
    return _no_store(oauth.client_dict(client), 201)


# -------------------------------------------------------------- authorisation


def _message(title: str, message: str, status: int):
    return render_template("auth_message.html", title=title, message=message,
                           link_href=url_for("pages.app_home"), link_text="Open Markd"), status


def _redirect_back(params: dict[str, str], answer: dict[str, str]):
    answer = {**answer, "iss": base_url()}
    if params.get("state"):
        answer["state"] = params["state"]
    sep = "&" if "?" in params["redirect_uri"] else "?"
    return redirect(f"{params['redirect_uri']}{sep}{urlencode(answer)}")


@bp.route("/oauth/authorize", methods=["GET", "POST"])
def authorise():
    source = request.form if request.method == "POST" else request.args
    params = {k: source.get(k, "") for k in AUTHORISE_PARAMS}

    user = current_user()
    if user is None:
        if request.method == "POST":
            abort(401)
        # The whole query string has to survive sign-in, so build `next` ourselves.
        return redirect(url_for("auth.login", next=f"/oauth/authorize?{urlencode(params)}"))

    try:
        client = oauth.check_authorise_request(params)
    except oauth.OAuthError as exc:
        return _message("Can't connect", exc.description, 400)

    if request.method == "POST":
        # A per-session token, so another site can't forge a click on "Allow".
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("oauth_csrf", "")):
            return _message("Can't connect", "That approval expired. Start again from the assistant.", 400)
        if request.form.get("decision") != "allow":
            return _redirect_back(params, {"error": "access_denied"})
        code = oauth.issue_code(client, user, params["redirect_uri"], params["code_challenge"])
        log(f"oauth: user {user.id} connected client {client.client_id} ({client.client_name})")
        return _redirect_back(params, {"code": code})

    session["oauth_csrf"] = session.get("oauth_csrf") or secrets.token_urlsafe(32)
    return render_template(
        "oauth_consent.html",
        params=params,
        csrf_token=session["oauth_csrf"],
        client_name=client.client_name or "An AI assistant",
        redirect_host=urlparse(params["redirect_uri"]).hostname,
        email=user.email,
    )


# ---------------------------------------------------------------------- token


@bp.post("/oauth/token")
def token():
    if not rate_ok("oauth-token", 60, 60):
        return _no_store({"error": "slow_down", "error_description": "Too many requests."}, 429)
    f = request.form
    form = {k: f.get(k, "") for k in ("code", "redirect_uri", "code_verifier", "refresh_token", "client_id")}
    grant_type = f.get("grant_type", "")
    try:
        if grant_type == "authorization_code":
            return _no_store(oauth.exchange_code(form))
        if grant_type == "refresh_token":
            return _no_store(oauth.refresh(form))
        raise oauth.OAuthError("unsupported_grant_type", f"Unsupported grant_type {grant_type!r}.")
    except oauth.OAuthError as exc:
        return _no_store({"error": exc.error, "error_description": exc.description}, exc.status)


# ------------------------------------------------------------ settings page


@bp.get("/api/assistants")
def list_assistants():
    user = current_user()
    if user is None:
        abort(401)
    return jsonify([
        {"client_id": a["client_id"], "name": a["name"], "since": a["since"].isoformat() + "Z"}
        for a in oauth.connected_assistants(user.id)
    ])


@bp.post("/api/assistants/<client_id>/disconnect")
def disconnect(client_id: str):
    """JSON call from the settings page. SameSite=Lax keeps the session cookie
    off cross-site POSTs, and a JSON body can't be sent cross-site without a
    CORS preflight we never answer."""
    user = current_user()
    if user is None:
        abort(401)
    if not request.is_json:
        abort(415)
    return jsonify({"revoked": oauth.disconnect(user.id, client_id)})
