import base64, json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import agent_chat_identity as identity


def _client(peer):
    app = FastAPI(); app.include_router(identity.router)
    return TestClient(app, client=(peer, 5000))


def _setup(tmp_path, monkeypatch):
    path = tmp_path / "login.json"
    path.write_text(json.dumps({"salt": base64.b64encode(b"x" * 32).decode(), "hash": base64.b64encode(b"0" * 32).decode(),
                                "iterations": 100000, "chat_credential": "z" * 64}))
    monkeypatch.setenv("PERSONAL_CHAT_LOGIN_PATH", str(path))
    identity._attempts.clear()


def _burn(c, n=None):
    return [c.post("/agent-chat/personal-login", json={"code": "wrong"}).status_code for _ in range(n or identity._MAX_ATTEMPTS + 1)]


def test_eight_wrong_codes_from_one_host_block_the_ninth(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert _burn(_client("203.0.113.5"), identity._MAX_ATTEMPTS) == [401] * identity._MAX_ATTEMPTS
    assert _burn(_client("203.0.113.5"), 1) == [429]
    assert _burn(_client("203.0.113.6"), 1) == [401]      # another IPv4 source is separate
    assert _burn(_client("127.0.0.1"), 1) == [401]        # so are the local bridges


def test_one_ipv6_64_shares_a_counter_and_another_64_does_not(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert _burn(_client("2001:db8:1:2::1"))[-1] == 429
    assert _burn(_client("2001:db8:1:2:ffff:aaaa:bbbb:cccc"), 1) == [429]   # rotating inside the /64 gains nothing
    assert _burn(_client("2001:db8:1:3::1"), 1) == [401]


def test_unparsable_host_is_used_as_is(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert _burn(_client("testclient"))[-1] == 429
    assert _burn(_client("testclient"), 1) == [429]


def test_x_forwarded_for_is_not_read_here(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    c = _client("203.0.113.5")
    for i in range(identity._MAX_ATTEMPTS + 1):
        status = c.post("/agent-chat/personal-login", json={"code": "wrong"}, headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code
    assert status == 429                                   # uvicorn decides who the client is, not a header the limiter parses


def test_uvicorn_defaults_still_make_client_host_the_real_source(monkeypatch):
    # The limiter relies on this: behind Funnel (proxy on 127.0.0.1) uvicorn rewrites client.host from X-Forwarded-For.
    import uvicorn
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    config = uvicorn.Config(app=FastAPI())
    assert config.proxy_headers is True
    allowed = {h.strip() for h in str(config.forwarded_allow_ips).split(",")}
    # Only the local proxy may be trusted: with "*" uvicorn would take the first X-Forwarded-For entry, which anyone can write (Fable 12-06).
    assert "127.0.0.1" in allowed and "*" not in allowed


def test_stale_keys_go_from_the_front_and_the_table_is_bounded_inside_the_window(monkeypatch):
    identity._attempts.clear()
    for i in range(10):
        identity._attempts[f"10.0.0.{i}"] = [-10_000_000.0]       # all outside the window
    assert identity._allowed("203.0.113.1")
    assert list(identity._attempts) == ["203.0.113.1"]
    monkeypatch.setattr(identity, "_KEYS_MAX", 5)
    for i in range(20):                                           # twenty sources inside the window: the oldest go, the newest stay
        assert identity._allowed(f"198.51.100.{i}")
    assert list(identity._attempts) == [f"198.51.100.{i}" for i in range(15, 20)]


def test_a_key_tried_again_moves_to_the_back_and_keeps_its_count(monkeypatch):
    identity._attempts.clear()
    monkeypatch.setattr(identity, "_KEYS_MAX", 3)
    for host in ("a", "b", "c"):
        identity._allowed(host)
    identity._allowed("a")
    identity._allowed("d")                                        # over the bound: b is the least recently tried
    assert list(identity._attempts) == ["c", "a", "d"] and len(identity._attempts["a"]) == 2


def test_an_ipv4_mapped_source_is_keyed_as_its_ipv4_address(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert _burn(_client("::ffff:203.0.113.5"))[-1] == 429
    assert _burn(_client("::ffff:198.51.100.77"), 1) == [401]     # another IPv4 source behind the same listener is separate
    assert _burn(_client("203.0.113.5"), 1) == [429]               # and the mapped form is the same source as the plain one


def test_at_most_two_hashes_run_at_once(tmp_path, monkeypatch):
    import asyncio, hashlib, threading, time as _time
    _setup(tmp_path, monkeypatch)
    running, peak, lock = [0], [0], threading.Lock()

    def slow(*args, **kwargs):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        _time.sleep(0.05)
        with lock:
            running[0] -= 1
        return b"1" * 32

    monkeypatch.setattr(hashlib, "pbkdf2_hmac", slow)

    class Req:
        def __init__(self, i):
            self.client = type("C", (), {"host": f"192.0.2.{i}"})()

    async def go():
        await asyncio.gather(*(identity.personal_login(identity.LoginBody(code="x"), Req(i)) for i in range(6)))

    asyncio.run(go())
    assert peak[0] == identity._HASH_SLOTS
