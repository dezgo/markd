"""The AI-assistant connector: OAuth sign-in plus the MCP endpoint at /mcp."""

import base64
import hashlib
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

CHATGPT = "https://chatgpt.com/connector_platform_oauth_redirect"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "a-long-enough-pkce-verifier-for-testing-purposes-1234567890"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture(autouse=True)
def _clean(flask_app):
    from database import db
    from models import OAuthClient, OAuthCode, OAuthToken
    from routes import oauth as oauth_routes
    oauth_routes._hits.clear()
    with flask_app.app_context():
        for model in (OAuthToken, OAuthCode, OAuthClient):
            model.query.delete()
        db.session.commit()


@pytest.fixture
def browser(flask_app, client):
    """Signed in as the initial admin (user 1)."""
    r = client.post("/login", data={"email": "admin@example.com", "password": "test-password-123"})
    assert r.status_code == 302
    return client


def _register(flask_app, redirect=CHATGPT):
    r = flask_app.test_client().post("/oauth/register", json={"client_name": "ChatGPT", "redirect_uris": [redirect]})
    assert r.status_code == 201, r.json
    return r.json["client_id"]


def _params(client_id, redirect=CHATGPT):
    return {"client_id": client_id, "redirect_uri": redirect, "response_type": "code",
            "code_challenge": CHALLENGE, "code_challenge_method": "S256", "state": "xyz",
            "scope": "todos", "resource": "http://localhost/mcp"}


def _csrf(browser, params):
    page = browser.get("/oauth/authorize", query_string=params)
    assert page.status_code == 200 and b"Allow" in page.data
    with browser.session_transaction() as s:
        return s["oauth_csrf"]


def _connect(flask_app, browser):
    client_id = _register(flask_app)
    params = _params(client_id)
    token = _csrf(browser, params)
    r = browser.post("/oauth/authorize", data={**params, "csrf_token": token, "decision": "allow"})
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["Location"]).query)
    assert r.headers["Location"].startswith(CHATGPT + "?")
    assert q["state"] == ["xyz"] and q["iss"] == ["http://localhost"]
    t = flask_app.test_client().post("/oauth/token", data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": CHATGPT,
        "code_verifier": VERIFIER, "client_id": client_id})
    assert t.status_code == 200, t.json
    return {**t.json, "client_id": client_id}


def _rpc(flask_app, token, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return flask_app.test_client().post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"})


def _call(flask_app, token, name, args):
    r = _rpc(flask_app, token, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200, r.data
    return r.json["result"]


@pytest.fixture
def token(flask_app, browser, set_timezone):
    set_timezone("Australia/Sydney")
    return _connect(flask_app, browser)["access_token"]


# ------------------------------------------------------------------ sign-in


def test_unauthenticated_mcp_points_at_metadata(flask_app):
    r = flask_app.test_client().post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert "/.well-known/oauth-protected-resource" in r.headers["WWW-Authenticate"]
    assert _rpc(flask_app, "nonsense", "tools/list").status_code == 401


def test_metadata(flask_app):
    c = flask_app.test_client()
    assert c.get("/.well-known/oauth-protected-resource").json["resource"] == "http://localhost/mcp"
    asm = c.get("/.well-known/oauth-authorization-server").json
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["authorization_response_iss_parameter_supported"] is True


@pytest.mark.parametrize("uri", ["https://evil.example/cb", "https://chatgpt.com/connector/oauth/../x"])
def test_foreign_callbacks_refused(flask_app, uri):
    r = flask_app.test_client().post("/oauth/register", json={"redirect_uris": [uri]})
    assert r.status_code == 400


def test_claude_callback_accepted(flask_app):
    _register(flask_app, CLAUDE)


def test_authorise_keeps_the_query_through_login(flask_app):
    client_id = _register(flask_app)
    r = flask_app.test_client().get("/oauth/authorize", query_string=_params(client_id))
    assert r.status_code == 302
    nxt = parse_qs(urlparse(r.headers["Location"]).query)["next"][0]
    assert nxt.startswith("/oauth/authorize?") and f"client_id={client_id}" in nxt


def test_allow_without_csrf_refused(flask_app, browser):
    params = _params(_register(flask_app))
    r = browser.post("/oauth/authorize", data={**params, "decision": "allow"})
    assert r.status_code == 400


def test_deny(flask_app, browser):
    params = _params(_register(flask_app))
    token = _csrf(browser, params)
    r = browser.post("/oauth/authorize", data={**params, "csrf_token": token, "decision": "deny"})
    assert "error=access_denied" in r.headers["Location"]


def test_refresh_rotates_and_disconnect_revokes(flask_app, browser):
    t = _connect(flask_app, browser)
    c = flask_app.test_client()
    fresh = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"]})
    assert fresh.status_code == 200
    assert c.post("/oauth/token", data={"grant_type": "refresh_token",
                                        "refresh_token": t["refresh_token"]}).json["error"] == "invalid_grant"
    assert b"ChatGPT" in browser.get("/settings").data
    r = browser.post(f"/api/assistants/{t['client_id']}/disconnect", json={})
    assert r.status_code == 200
    assert _rpc(flask_app, fresh.json["access_token"], "tools/list").status_code == 401


# ---------------------------------------------------------------------- MCP


def test_tools_listed_without_delete(flask_app, token):
    names = {t["name"] for t in _rpc(flask_app, token, "tools/list").json["result"]["tools"]}
    assert names == {"markd_list_todos", "markd_add_todo", "markd_complete_todo", "markd_update_todo"}


def test_add_uses_local_time(flask_app, token, api):
    day = (date.today() + timedelta(days=30)).isoformat()
    r = _call(flask_app, token, "markd_add_todo", {"title": "Call the dentist", "due_date": day, "due_time": "17:00"})
    todo = r["structuredContent"]
    assert r["isError"] is False and todo["created"] is True
    assert todo["due_date"] == day and todo["due_time"] == "17:00"
    # The REST API still speaks UTC: 5pm in Sydney is 06:00 or 07:00 UTC.
    stored = next(t for t in api.get("/todos").json if t["id"] == todo["id"])
    assert stored["due_time"] in ("06:00", "07:00")


def test_retried_add_does_not_duplicate(flask_app, token, api):
    first = _call(flask_app, token, "markd_add_todo", {"title": "Buy stamps"})["structuredContent"]
    again = _call(flask_app, token, "markd_add_todo", {"title": "buy stamps"})["structuredContent"]
    assert again["created"] is False and again["id"] == first["id"]
    assert len(api.get("/todos").json) == 1


def test_list_search_and_due_by(flask_app, token):
    soon = (date.today() + timedelta(days=1)).isoformat()
    later = (date.today() + timedelta(days=60)).isoformat()
    _call(flask_app, token, "markd_add_todo", {"title": "Renew rego", "due_date": soon})
    _call(flask_app, token, "markd_add_todo", {"title": "Book flights", "due_date": later, "notes": "Bali"})
    _call(flask_app, token, "markd_add_todo", {"title": "Someday thing"})
    all_ = _call(flask_app, token, "markd_list_todos", {})["structuredContent"]
    assert [t["title"] for t in all_["todos"]] == ["Renew rego", "Book flights", "Someday thing"]
    by = _call(flask_app, token, "markd_list_todos", {"due_by": soon})["structuredContent"]
    assert [t["title"] for t in by["todos"]] == ["Renew rego"]
    found = _call(flask_app, token, "markd_list_todos", {"search": "bali"})["structuredContent"]
    assert [t["title"] for t in found["todos"]] == ["Book flights"]


def test_complete_repeating_makes_next(flask_app, token):
    day = date.today().isoformat()
    todo = _call(flask_app, token, "markd_add_todo", {
        "title": "Bins out", "due_date": day, "due_time": "19:00", "repeat": {"weekdays": ["mon", "thu"]}})["structuredContent"]
    assert todo["repeat"] == "every mon, thu"
    done = _call(flask_app, token, "markd_complete_todo", {"todo_id": todo["id"]})["structuredContent"]
    assert done["done"] is True
    nxt = done["next_occurrence"]
    assert nxt["due_time"] == "19:00" and nxt["due_date"] > day
    assert date.fromisoformat(nxt["due_date"]).strftime("%a").lower()[:3] in ("mon", "thu")


def test_update_changes_only_what_is_sent(flask_app, token):
    day = (date.today() + timedelta(days=10)).isoformat()
    todo = _call(flask_app, token, "markd_add_todo", {"title": "Pay rates", "due_date": day, "due_time": "09:00",
                                                      "notes": "Council"})["structuredContent"]
    moved = _call(flask_app, token, "markd_update_todo", {"todo_id": todo["id"], "due_time": "15:30"})["structuredContent"]
    assert moved["due_date"] == day and moved["due_time"] == "15:30" and moved["notes"] == "Council"
    cleared = _call(flask_app, token, "markd_update_todo", {"todo_id": todo["id"], "due_date": None})["structuredContent"]
    assert cleared["due_date"] is None and cleared["due_time"] is None


def test_errors_reported_and_other_users_invisible(flask_app, token):
    from database import db
    from models import Todo, User
    with flask_app.app_context():
        other = User.query.filter_by(email="other@example.com").first()
        if other is None:
            other = User(email="other@example.com", password_hash="x", email_verified=True)
            db.session.add(other)
            db.session.commit()
        secret = Todo(user_id=other.id, title="Secret")
        db.session.add(secret)
        db.session.commit()
        secret_id = secret.id
    assert _call(flask_app, token, "markd_list_todos", {})["structuredContent"]["count"] == 0
    assert _call(flask_app, token, "markd_complete_todo", {"todo_id": secret_id})["isError"] is True
    assert _call(flask_app, token, "markd_update_todo", {"todo_id": secret_id, "title": "x"})["isError"] is True
    bad = _call(flask_app, token, "markd_add_todo", {"title": "x", "due_time": "25:99"})
    assert bad["isError"] is True and "HH:MM" in bad["content"][0]["text"]
    assert _call(flask_app, token, "markd_delete_everything", {})["isError"] is True
