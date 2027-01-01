"""Integration tests: eBPF client fallback and the WebSocket auth/ownership protocol."""

from __future__ import annotations

import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from axiom.core.config import get_settings
from axiom.core.security import create_access_token, create_refresh_token
from axiom.services.ebpf_service import EbpfTracerClient


@pytest.mark.asyncio
async def test_ebpf_client_returns_empty_when_disabled():
    client = EbpfTracerClient(get_settings().model_copy(update={"ebpf_enabled": False}))
    assert await client.fetch_events() == []
    assert await client.summarize() == {}


@pytest.mark.asyncio
async def test_ebpf_client_static_only_when_daemon_down():
    s = get_settings().model_copy(update={"ebpf_enabled": True, "ebpf_tracer_port": 59999})
    assert await EbpfTracerClient(s).fetch_events(timeout=0.5) == []


def _auth(ws, token: str) -> None:
    ws.send_json({"type": "auth", "token": token})


def _closed_code(ws) -> int:
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_json()
    return int(exc.value.code)


@pytest.fixture
def owner(make_user, make_project):
    uid, headers = make_user()
    return uid, headers, make_project(headers)


def _token(headers):
    return headers["Authorization"].split()[1]


def test_ws_rejects_bad_token(client, owner):
    _, _, pid = owner
    with client.websocket_connect(f"/ws/{pid}") as ws:
        _auth(ws, "not-a-jwt")
        assert _closed_code(ws) == 4401


def test_ws_rejects_refresh_token(client, owner):
    uid, _, pid = owner
    with client.websocket_connect(f"/ws/{pid}") as ws:
        _auth(ws, create_refresh_token(f"user:{uid}"))
        assert _closed_code(ws) == 4401


def test_ws_first_frame_auth_ping_pong_and_malformed(client, owner):
    _, headers, pid = owner
    with client.websocket_connect(f"/ws/{pid}") as ws:
        ws.send_json({"type": "auth", "token": _token(headers)})
        assert ws.receive_json() == {"type": "ready", "version": 0}
        ws.send_text("{not json")
        ws.send_json({"type": "whatever"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_ws_query_token_ignored(client, owner):
    """A `?token=` URL param (leaks into access logs) no longer authenticates."""
    _, headers, pid = owner
    with client.websocket_connect(f"/ws/{pid}?token={_token(headers)}") as ws:
        ws.send_json({"type": "ping"})  # not an auth frame
        assert _closed_code(ws) == 4401


def test_ws_bad_first_frame(client, owner):
    _, _, pid = owner
    with client.websocket_connect(f"/ws/{pid}") as ws:
        ws.send_text("garbage")
        assert _closed_code(ws) == 4401


def test_ws_foreign_project_404_code(client, owner, make_user):
    _, _, pid = owner
    _, other = make_user()
    with client.websocket_connect(f"/ws/{pid}") as ws:
        _auth(ws, _token(other))
        assert _closed_code(ws) == 4404


def test_ws_api_key(client, owner):
    _, headers, pid = owner
    key = client.post("/api/v1/auth/apikeys", json={"name": "ci"}, headers=headers).json()[
        "api_key"
    ]
    with client.websocket_connect(f"/ws/{pid}") as ws:
        ws.send_json({"type": "auth", "token": key})
        assert ws.receive_json()["type"] == "ready"


def test_ws_local_mode_needs_no_token(client, set_env, make_project, make_user):
    set_env(
        AXIOM_AUTH_REQUIRED="false", AXIOM_ALLOW_INSECURE="true"
    )  # TestClient ws server is "testserver"
    pid = make_project({})
    with client.websocket_connect(f"/ws/{pid}") as ws:
        assert ws.receive_json() == {"type": "ready", "version": 0}


def test_expired_access_token_rejected_on_ws(client, owner):
    from datetime import UTC, datetime, timedelta

    uid, _, pid = owner
    s = get_settings()
    tok = jwt.encode(
        {"sub": f"user:{uid}", "type": "access", "exp": datetime.now(UTC) - timedelta(hours=1)},
        s.jwt_dev_secret,
        algorithm="HS256",
    )
    with client.websocket_connect(f"/ws/{pid}") as ws:
        _auth(ws, tok)
        assert _closed_code(ws) == 4401
    assert create_access_token("user:x")[1] > 0
