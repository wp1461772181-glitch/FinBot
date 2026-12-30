import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import team_lineup as lineup

OWNER = "owner-aaa"
SECRET_WORDS = ("秘密持仓", "SECRET-CHAT", "sk-live", "私有指令")


def _bot(name, *, hidden=False, model=None, owner=OWNER):
    return {"id": str(uuid.uuid4()), "name": name, "title": name + "分析师", "description": "私有指令 秘密持仓", "focus": {"companies": [{"symbol": "NVDA", "name": "英伟达"}], "theme": "算力"},
            "tool_scope": ["secret_tool"], "model": model, "reasoning_effort": None, "engine": None, "avatar": "orb:blue", "look": None, "group": None,
            "pinned": False, "hidden": hidden, "is_default": False, "template": None, "conversation_id": str(uuid.uuid4()), "daily_notify_cap": 3,
            "default_company": None, "skills": ["s"], "last_message": "SECRET-CHAT", "last_at": "2026-01-01T00:00:00+00:00", "unread": 2, "pending": 1,
            "created_at": None, "updated_at": None, "_owner": owner}


@pytest.fixture()
def world(monkeypatch):
    host, a, b = _bot("主持", model="host-model"), _bot("宏观"), _bot("技术")
    hidden, foreign = _bot("隐藏", hidden=True), _bot("别人", owner="other")
    everyone = {bot["id"]: bot for bot in (host, a, b, hidden, foreign)}
    monkeypatch.setattr("app.agent_chat_identity.owner_credential_matches", lambda value: str(value).startswith("owner-"))
    monkeypatch.setattr("app.agent_chat_store.owner_hash", lambda value: value)

    def get_bot(owner, bot_id):
        bot = everyone.get(str(bot_id))
        return dict(bot) if bot and bot["_owner"] == owner else None

    monkeypatch.setattr(lineup.bots, "get_bot", get_bot)
    monkeypatch.setattr(lineup.bots, "list_bots",
                        lambda owner, include_hidden=True: [dict(x) for x in everyone.values() if x["_owner"] == owner and (include_hidden or not x["hidden"])])
    catalog = {"host-model": "p1", "room-model": "p2"}
    monkeypatch.setattr(lineup.catalog, "exists", lambda name: name in catalog)

    def resolve(name):
        name = name or "default"
        if name != "default" and name not in catalog:
            raise lineup.catalog.CatalogError("model_not_found")
        return {"name": name, "provider": catalog.get(name, "p0"), "model": "m-" + name, "base_url": None, "api_key": "k"}

    monkeypatch.setattr(lineup.catalog, "resolve", resolve)
    calls = []
    reply = {"content": None}

    async def decision_request(provider, model, api_key, messages, schemas, base_url=None, reasoning_effort=None, catalog_name=None):
        calls.append({"provider": provider, "model": model, "messages": messages, "schemas": schemas, "catalog_name": catalog_name})
        content = reply["content"]
        if isinstance(content, Exception):
            raise content
        return {}, {"content": content}

    monkeypatch.setattr("app.agent_chat_provider.decision_request", decision_request)
    app = FastAPI()
    app.include_router(lineup.router)
    return {"host": host, "a": a, "b": b, "hidden": hidden, "foreign": foreign, "calls": calls, "reply": reply, "client": TestClient(app),
            "headers": {"X-Chat-Session": OWNER}, "bots": everyone}


def _post(world, **body):
    return world["client"].post("/agent-chat/team-suggestion", json=body, headers=world["headers"])


def _answer(world, *entries, name="算力研讨组"):
    world["reply"]["content"] = "```json\n" + json.dumps({"name": name, "members": [{"bot_id": i, "role": r} for i, r in entries]}, ensure_ascii=False) + "\n```"


def test_requires_owner(world):
    body = {"host_id": world["host"]["id"], "topic": "英伟达"}
    assert world["client"].post("/agent-chat/team-suggestion", json=body).status_code == 403
    assert world["client"].post("/agent-chat/team-suggestion", json=body, headers={"X-Chat-Session": "guest"}).status_code == 403
    assert world["calls"] == []


def test_suggestion_one_call_host_first_and_no_cache(world):
    host, a, b = world["host"]["id"], world["a"]["id"], world["b"]["id"]
    _answer(world, (host, "统筹英伟达讨论"), (a, "分析宏观与利率对估值的影响"), (b, "评估技术面与资金流"))
    got = _post(world, host_id=host, topic="  英伟达财报后还能买吗？ ")
    assert got.status_code == 200
    assert got.headers["cache-control"] == "no-store"
    assert got.json() == {"name": "算力研讨组", "members": [{"bot_id": host, "role": "统筹英伟达讨论"}, {"bot_id": a, "role": "分析宏观与利率对估值的影响"},
                                                           {"bot_id": b, "role": "评估技术面与资金流"}]}
    assert len(world["calls"]) == 1
    call = world["calls"][0]
    assert call["schemas"] == [] and call["catalog_name"] == "host-model"
    sent = json.dumps(call["messages"], ensure_ascii=False)
    assert not any(word in sent for word in SECRET_WORDS)
    assert world["hidden"]["id"] not in sent and world["foreign"]["id"] not in sent
    assert "英伟达财报后还能买吗？" in sent


def test_prompt_asks_for_peer_viewpoints_not_leadership(world):
    host = world["host"]["id"]
    _answer(world, (world["a"]["id"], "宏观视角"))
    assert _post(world, host_id=host, topic="英伟达").status_code == 200
    system, user = world["calls"][0]["messages"]
    text = system["content"]
    assert "没有组长" in text and "互补" in text and "首位成员" in text and "不要指定任何人统筹" in text
    body = json.loads(user["content"])
    assert body["first_member"]["id"] == host and "host" not in body
    assert [c["id"] for c in body["candidates"]] == [world["a"]["id"], world["b"]["id"]]


def test_default_first_member_role_is_neutral_and_not_a_leader():
    for leader_word in ("统筹", "分配任务", "汇总", "主持", "汇报"):
        assert leader_word not in lineup.HOST_ROLE
    assert "中立" in lineup.HOST_ROLE and len(lineup.HOST_ROLE) <= lineup.MAX_ROLE


def test_model_given_first_member_role_is_kept_and_host_id_stays_first(world):
    host, a = world["host"]["id"], world["a"]["id"]
    _answer(world, (a, "宏观视角"), (host, "从估值角度质疑乐观预期"))
    got = _post(world, host_id=host, topic="x").json()
    assert got["members"] == [{"bot_id": host, "role": "从估值角度质疑乐观预期"}, {"bot_id": a, "role": "宏观视角"}]


def test_model_override_used_for_the_call_only(world):
    host = world["host"]["id"]
    _answer(world, (world["a"]["id"], "宏观"))
    assert _post(world, host_id=host, topic="x", model="room-model").status_code == 200
    assert world["calls"][0]["catalog_name"] == "room-model"
    assert world["bots"][host]["model"] == "host-model"
    assert _post(world, host_id=host, topic="x", model="nope").status_code == 400
    assert len(world["calls"]) == 1


def test_unknown_foreign_or_bad_host_and_topic(world):
    assert _post(world, host_id=str(uuid.uuid4()), topic="x").status_code == 404
    assert _post(world, host_id=world["foreign"]["id"], topic="x").status_code == 404
    assert _post(world, host_id="not-a-uuid", topic="x").status_code == 422
    assert _post(world, host_id=world["host"]["id"], topic="   ").status_code == 422
    assert _post(world, host_id=world["host"]["id"], topic="x" * 1001).status_code == 422
    assert world["calls"] == []


def test_no_other_visible_bots(world, monkeypatch):
    monkeypatch.setattr(lineup.bots, "list_bots", lambda owner, include_hidden=True: [world["host"]])
    got = _post(world, host_id=world["host"]["id"], topic="x")
    assert got.status_code == 422 and got.json()["detail"] == "no_other_bots"
    assert world["calls"] == []


def test_parser_keeps_only_allowed_unique_ids_and_bounds_roles():
    host, a, b = (str(uuid.uuid4()) for _ in range(3))
    stray = str(uuid.uuid4())
    raw = json.dumps({"name": "", "members": [{"bot_id": a.upper(), "role": "r" * 500}, {"bot_id": a, "role": "重复"}, {"bot_id": stray, "role": "陌生"},
                                              {"bot_id": b, "role": ""}, "junk", {"bot_id": host, "role": "主持"}]})
    got = lineup.parse("前言 " + raw + " 后记", host, {a, b}, "英伟达")
    assert got["members"] == [{"bot_id": host, "role": "主持"}, {"bot_id": a, "role": "r" * 239 + "…"}]
    assert got["name"].startswith("投研讨论：")
    many = [str(uuid.uuid4()) for _ in range(8)]
    packed = json.dumps({"members": [{"bot_id": i, "role": "x"} for i in many]})
    got = lineup.parse(packed, host, set(many), "t")
    assert len(got["members"]) == 6 and got["members"][0] == {"bot_id": host, "role": lineup.HOST_ROLE}


@pytest.mark.parametrize("raw", [None, "", "没有 JSON", "[1]", '{"members": "x"}', '{"members": []}', '{"members": [{"bot_id": "x", "role": "y"}]}'])
def test_parser_rejects_unusable(raw):
    assert lineup.parse(raw, str(uuid.uuid4()), {str(uuid.uuid4())}, "t") is None


def test_unusable_or_failed_provider_is_502(world):
    host = world["host"]["id"]
    world["reply"]["content"] = "抱歉"
    assert _post(world, host_id=host, topic="x").status_code == 502
    world["reply"]["content"] = RuntimeError("sk-live prompt echo")
    got = _post(world, host_id=host, topic="x")
    assert got.status_code == 502 and "sk-live" not in got.text
    world["reply"]["content"] = TimeoutError()
    assert _post(world, host_id=host, topic="x").json()["detail"] == "suggestion_timeout"


def _room(*bot_ids, model=""):
    return {"model": model, "members": [{"bot_id": i, "role": "r"} for i in bot_ids]}


def test_members_public_profiles_only(world):
    got = lineup.members(OWNER, _room(world["host"]["id"], world["a"]["id"]))
    assert list(got) == [world["host"]["id"], world["a"]["id"]]
    card = got[world["a"]["id"]]
    assert card["name"] == "宏观" and card["focus"]["theme"] == "算力"
    for private in ("last_message", "last_at", "unread", "pending", "conversation_id", "tool_scope", "skills", "daily_notify_cap", "_owner"):
        assert private not in card
    assert "SECRET-CHAT" not in json.dumps(got, ensure_ascii=False)


def test_members_skip_missing_foreign_and_duplicates(world):
    room = _room(world["a"]["id"], str(uuid.uuid4()), world["foreign"]["id"], "garbage", world["a"]["id"])
    assert list(lineup.members(OWNER, room)) == [world["a"]["id"]]
    assert lineup.members(OWNER, {"members": None}) == {}


def test_members_model_override_is_temporary(world):
    a = world["a"]["id"]
    got = lineup.members(OWNER, _room(a, model="room-model"))
    assert got[a]["model"] == "room-model"
    assert world["bots"][a]["model"] is None                      # the stored bot is untouched
    assert lineup.members(OWNER, _room(a))[a]["model"] is None
    assert lineup.members(OWNER, _room(a, model="gone-model"))[a]["model"] is None   # a stale name falls back to the bot's own
    assert lineup.members(OWNER, _room(world["host"]["id"], model="room-model"))[world["host"]["id"]]["model"] == "room-model"
    assert lineup.members(OWNER, _room(world["host"]["id"]))[world["host"]["id"]]["model"] == "host-model"
