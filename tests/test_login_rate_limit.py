import base64, hashlib, json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import agent_chat_identity as identity


def _client(peer):
    app = FastAPI(); app.include_router(identity.router)
    return TestClient(app, client=(peer, 5000))


def _setup(tmp_path, monkeypatch):
    path = tmp_path / "login.json"
    salt = b"x" * 32
    path.write_text(json.dumps({"salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(b"0" * 32).decode(),
                                "iterations": 100000, "chat_credential": "z" * 64}))
    monkeypatch.setenv("PERSONAL_CHAT_LOGIN_PATH", str(path))
    identity._attempts.clear()


def _burn(c, xff=None, n=None):
    h = {"X-Forwarded-For": xff} if xff else {}
    return [c.post("/agent-chat/personal-login", json={"code": "wrong"}, headers=h).status_code
            for _ in range(n or identity._MAX_ATTEMPTS + 1)]


def test_funnel_ip_blocked_alone(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("127.0.0.1")
    assert _burn(c, "203.0.113.5")[-1] == 429
    assert _burn(c, "203.0.113.5", 1) == [429]
    assert _burn(c, "203.0.113.6", 1) == [401]   # another Funnel source is unaffected
    assert _burn(c, None, 1) == [401]            # so is a direct local request


def test_direct_local_requests_share_local_counter(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("127.0.0.1")
    assert _burn(c)[-1] == 429
    assert _burn(c, None, 1) == [429]
    assert _burn(c, "203.0.113.5", 1) == [401]


def test_ipv6_loopback_peer_uses_forwarded(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("::1")
    assert _burn(c, "2001:db8::7")[-1] == 429
    assert _burn(c, "2001:db8::8", 1) == [401]


def test_non_loopback_peer_ignores_spoofed_forwarded(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("198.51.100.9")
    assert _burn(c, "203.0.113.1")[-1] == 429
    assert _burn(c, "203.0.113.2", 1) == [429]   # rotating the header does not escape the limit


def test_malformed_forwarded_falls_back_to_peer(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("127.0.0.1")
    assert _burn(c, "not-an-ip")[-1] == 429
    assert _burn(c, None, 1) == [429]            # counted against the local peer


def test_rightmost_forwarded_entry_is_used(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("127.0.0.1")
    assert _burn(c, "1.1.1.1, 203.0.113.5")[-1] == 429
    assert _burn(c, "9.9.9.9, 203.0.113.5", 1) == [429]


def test_attempts_dict_is_pruned(monkeypatch):
    identity._attempts.clear()
    monkeypatch.setattr(identity, "_PRUNE_ABOVE", 5)
    for i in range(10):
        identity._attempts[f"10.0.0.{i}"] = [-10_000_000.0]
    assert identity._allowed("203.0.113.1")
    assert list(identity._attempts) == ["203.0.113.1"]
