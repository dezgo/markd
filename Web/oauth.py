"""OAuth rules for letting an AI assistant (Claude, ChatGPT) act as a Markd user.

Markd is its own small authorization server for the MCP connector at /mcp:
Dynamic Client Registration, S256 PKCE, public clients (no secret), refresh
tokens rotated on every use, codes and tokens stored only as SHA-256 hashes.
Ported from MealOps (app/services/oauth.py) and Tickd — keep them in step.

Nothing here touches Flask's request: the routes in routes/oauth.py own
the HTTP side.
"""

import base64
import hashlib
import json
import re
import secrets
from datetime import timedelta
from urllib.parse import urlparse

from database import db
from models import OAuthClient, OAuthCode, OAuthToken, User
from scheduling import now_utc

SCOPE = "todos"
CODE_TTL = timedelta(minutes=10)
ACCESS_TTL = timedelta(hours=1)
# Long, because expiry means the assistant quietly loses access until it's
# reconnected. Rotation means a stolen one dies the next time it's refreshed.
REFRESH_TTL = timedelta(days=180)

#: Where an approval may be sent. Only the assistants' own callbacks: anything
#: else would let a stranger register a look-alike client and harvest a code
#: from someone who clicks "Allow" on a link they were sent.
HOSTED_CALLBACKS = frozenset({
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    # ChatGPT's stable callback, used because we return `iss` (RFC 9207).
    "https://chatgpt.com/connector_platform_oauth_redirect",
})
#: ChatGPT's per-connection callback, used if it ever skips the stable one.
CHATGPT_CALLBACK = re.compile(r"^https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{1,128}$")
#: Claude Code uses a loopback callback on a different port every session.
LOOPBACK = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?/callback$")


class OAuthError(Exception):
    """An error in RFC 6749's vocabulary: `error` is the machine code."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redirect_allowed(uri: str) -> bool:
    return uri in HOSTED_CALLBACKS or bool(CHATGPT_CALLBACK.match(uri)) or bool(LOOPBACK.match(uri))


def redirect_matches(registered: list[str], uri: str) -> bool:
    """Exact match, except loopback callbacks match whatever their port (RFC 8252 7.3)."""
    if uri in registered:
        return True
    if not LOOPBACK.match(uri):
        return False
    wanted = urlparse(uri)
    for r in registered:
        p = urlparse(r)
        if LOOPBACK.match(r) and (p.hostname, p.path) == (wanted.hostname, wanted.path):
            return True
    return False


# ---------------------------------------------------------------- registration


def register_client(body: dict) -> OAuthClient:
    uris = body.get("redirect_uris") if isinstance(body, dict) else None
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise OAuthError("invalid_redirect_uri", "redirect_uris must be a non-empty list.")
    bad = [u for u in uris if not redirect_allowed(u)]
    if bad:
        raise OAuthError(
            "invalid_redirect_uri",
            f"Markd only connects to Claude and ChatGPT. Not allowed: {', '.join(bad)}",
        )
    client = OAuthClient(
        client_id=secrets.token_urlsafe(24),
        client_name=str(body.get("client_name") or "")[:100],
        redirect_uris=json.dumps(uris),
    )
    db.session.add(client)
    db.session.commit()
    return client


def client_dict(client: OAuthClient) -> dict:
    return {
        "client_id": client.client_id,
        "client_name": client.client_name,
        "redirect_uris": json.loads(client.redirect_uris),
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "client_id_issued_at": int(client.created_at.timestamp()),
    }


# ---------------------------------------------------------------- authorisation


def check_authorise_request(params: dict[str, str]) -> OAuthClient:
    """Validate an /oauth/authorize request before showing the approval page.

    Problems with the client or redirect are shown to the person, never
    redirected: sending an error to an unverified redirect URI is itself an
    open redirect.
    """
    client = db.session.get(OAuthClient, params.get("client_id", "")) if params.get("client_id") else None
    if client is None:
        raise OAuthError("invalid_client", "This app isn't registered with Markd.")
    if not redirect_matches(json.loads(client.redirect_uris), params.get("redirect_uri", "")):
        raise OAuthError("invalid_request", "The return address doesn't match this app.")
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "Only response_type=code is supported.")
    if not params.get("code_challenge") or params.get("code_challenge_method") != "S256":
        raise OAuthError("invalid_request", "PKCE with S256 is required.")
    return client


def issue_code(client: OAuthClient, user: User, redirect_uri: str, code_challenge: str) -> str:
    code = secrets.token_urlsafe(32)
    db.session.add(OAuthCode(
        code_hash=_hash(code),
        client_id=client.client_id,
        user_id=user.id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        expires_at=now_utc() + CODE_TTL,
    ))
    db.session.commit()
    return code


# ----------------------------------------------------------------------- tokens


def _issue_tokens(client_id: str, user_id: int) -> dict:
    access = secrets.token_urlsafe(32)
    refresh_token = secrets.token_urlsafe(32)
    now = now_utc()
    for value, kind, ttl in ((access, "access", ACCESS_TTL), (refresh_token, "refresh", REFRESH_TTL)):
        db.session.add(OAuthToken(
            token_hash=_hash(value), kind=kind, client_id=client_id, user_id=user_id, expires_at=now + ttl,
        ))
    # Expired rows are only ever read to be refused, so sweep them here.
    db.session.query(OAuthToken).filter(OAuthToken.expires_at < now).delete()
    db.session.query(OAuthCode).filter(OAuthCode.expires_at < now).delete()
    db.session.commit()
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": refresh_token,
        "scope": SCOPE,
    }


def _pkce_ok(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode()).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return secrets.compare_digest(computed, challenge)


def exchange_code(form: dict[str, str]) -> dict:
    row = db.session.get(OAuthCode, _hash(form.get("code", "")))
    # A code is single-use: it's deleted whatever happens next.
    if row is not None:
        db.session.delete(row)
        db.session.commit()
    if row is None or row.expires_at < now_utc():
        raise OAuthError("invalid_grant", "That code is invalid or has expired.")
    if form.get("client_id") and form["client_id"] != row.client_id:
        raise OAuthError("invalid_grant", "That code was issued to a different app.")
    if form.get("redirect_uri", "") != row.redirect_uri:
        raise OAuthError("invalid_grant", "The return address doesn't match.")
    if not _pkce_ok(form.get("code_verifier", ""), row.code_challenge):
        raise OAuthError("invalid_grant", "PKCE verification failed.")
    return _issue_tokens(row.client_id, row.user_id)


def refresh(form: dict[str, str]) -> dict:
    row = db.session.get(OAuthToken, _hash(form.get("refresh_token", "")))
    if row is None or row.kind != "refresh" or row.expires_at < now_utc():
        raise OAuthError("invalid_grant", "That refresh token is invalid or has expired.")
    if form.get("client_id") and form["client_id"] != row.client_id:
        raise OAuthError("invalid_grant", "That refresh token belongs to a different app.")
    client_id, user_id = row.client_id, row.user_id
    db.session.delete(row)  # rotation: the old one stops working now
    db.session.commit()
    return _issue_tokens(client_id, user_id)


def user_for_access_token(token: str) -> User | None:
    if not token:
        return None
    row = db.session.get(OAuthToken, _hash(token))
    if row is None or row.kind != "access" or row.expires_at < now_utc():
        return None
    return db.session.get(User, row.user_id)


# ------------------------------------------------------------ account page


def connected_assistants(user_id: int) -> list[dict]:
    """The assistants holding a live refresh token for this person, newest first."""
    rows = (
        db.session.query(OAuthToken)
        .filter(OAuthToken.user_id == user_id, OAuthToken.kind == "refresh",
                OAuthToken.expires_at >= now_utc())
        .order_by(OAuthToken.created_at.desc())
        .all()
    )
    seen: dict[str, dict] = {}
    for row in rows:
        if row.client_id not in seen:
            seen[row.client_id] = {
                "client_id": row.client_id,
                "name": (row.client.client_name if row.client else "") or "An AI assistant",
                "since": row.created_at,
            }
    return list(seen.values())


def disconnect(user_id: int, client_id: str | None = None) -> int:
    """Revoke this person's tokens (for one assistant, or all). It will need reconnecting."""
    q = db.session.query(OAuthToken).filter(OAuthToken.user_id == user_id)
    if client_id:
        q = q.filter(OAuthToken.client_id == client_id)
    count = q.delete()
    db.session.commit()
    return count
