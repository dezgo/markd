"""The MCP endpoint AI assistants' connectors talk to: Streamable HTTP, stateless.

Connect with https://markd.appfoundry.cc/mcp in Claude (Settings → Connectors) or
ChatGPT (Plugins → Add → Add custom MCP server). Sign-in is OAuth against Markd
itself (routes/oauth.py). Same design as MealOps' and Tickd's connectors.

Written directly against the protocol rather than with the MCP Python SDK: the
surface is a handful of JSON-RPC methods answered with plain JSON (the spec lets
a server reply with application/json and never open an SSE stream). No
sessions are kept: every call carries its own bearer token.
"""

import json

from flask import Blueprint, Response, current_app, jsonify, request

import mcp_tools
from oauth import SCOPE, user_for_access_token
from routes.oauth import base_url, log, rate_ok, resource_metadata_url

bp = Blueprint("mcp", __name__)

#: Newest first. An initialize asking for one of these gets it back; anything
#: else gets the newest, and the client decides whether it can cope.
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")

INSTRUCTIONS = (
    "Markd is the person's todo and reminder list. Dates and times are in their own "
    "timezone. A todo with a time gets a push reminder at that time; a date on its own "
    "is all-day with no reminder on the day, so give a time when they want reminding."
)


def _bearer() -> str:
    auth = request.headers.get("Authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def _rpc_error(msg_id, code: int, message: str, status: int = 200):
    resp = jsonify({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})
    resp.status_code = status
    return resp


def _unauthorised():
    # Assistants only start sign-in on a 401 that points at the metadata document.
    resp = jsonify({"error": "invalid_token", "error_description": "Sign in to Markd first."})
    resp.status_code = 401
    resp.headers["WWW-Authenticate"] = (
        f'Bearer resource_metadata="{resource_metadata_url()}", scope="{SCOPE}"'
    )
    return resp


def _origin_ok() -> bool:
    """The spec requires checking Origin, against DNS rebinding from a web page.
    Assistants call from their servers and send no Origin; a browser always does."""
    origin = request.headers.get("Origin")
    return origin is None or origin.rstrip("/") == base_url()


@bp.get("/mcp")
def no_stream():
    # No server-initiated messages, so no SSE stream: 405 is the spec's answer.
    return Response(status=405, headers={"Allow": "POST"})


@bp.post("/mcp")
def mcp():
    if not _origin_ok():
        return Response(status=403)

    user = user_for_access_token(_bearer())
    if user is None:
        return _unauthorised()
    if not rate_ok(f"mcp-{user.id}", 120, 60):
        return _rpc_error(None, -32000, "Rate limit exceeded; slow down.", 429)

    version = request.headers.get("MCP-Protocol-Version")
    if version and version not in SUPPORTED_VERSIONS:
        return _rpc_error(None, -32600, f"Unsupported protocol version {version}.", 400)

    message = request.get_json(silent=True)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Expected a single JSON-RPC 2.0 message.", 400)

    method = message.get("method")
    msg_id = message.get("id")
    if "id" not in message:
        # A notification (e.g. notifications/initialized) or a stray response.
        return Response(status=202)

    params = message.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "markd", "title": "Markd",
                           "version": current_app.config.get("APP_VERSION", "")},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": mcp_tools.TOOLS}
    elif method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        data, error = mcp_tools.call(user.id, name, args)
        # The audit trail: one line per call (who, what, outcome).
        log(f"mcp: user={user.id} tool={name} args={json.dumps(args, ensure_ascii=False)[:500]} -> "
            + (f"refused {error}" if error else f"ok todo_id={(data or {}).get('id', '')}"))
        if error:
            result = {"content": [{"type": "text", "text": error}], "isError": True}
        else:
            result = {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}],
                "structuredContent": data,
                "isError": False,
            }
    else:
        return _rpc_error(msg_id, -32601, f"Method not found: {method}")

    return jsonify({"jsonrpc": "2.0", "id": msg_id, "result": result})
