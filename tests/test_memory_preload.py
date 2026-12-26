"""Memory hints before the answer, and the memory sources a turn reports (app/memory_preload.py)."""
import asyncio
import sys
import threading
import time
import types
from uuid import uuid4

import pytest

import app
from app import agent_context as layers
from app import memory_preload as mp

OWNER = "owner-hash"
DEFAULT_BOT = {"bot_id": str(uuid4()), "is_default": True, "name": "默认"}
SPECIALIST = {"bot_id": str(uuid4()), "is_default": False, "name": "公司研究员"}


class Payload:
    def __init__(self, message="我们上次聊的苹果怎么样了", via=None, pending_request_id=None, resume_turn_id=None):
        self.message, self.via, self.pending_request_id, self.resume_turn_id = message, via, pending_request_id, resume_turn_id


def hit(text="苹果的结论", *, role="assistant", turn_id=None, conversation_id=None, date="2026-12-01", **extra):
    return {"conversation_id": conversation_id or str(uuid4()), "turn_id": turn_id or str(uuid4()), "bot_id": SPECIALIST["bot_id"],
            "bot_name": "公司研究员", "role": role, "sequence": 3, "date": date, "snippet": text, "saved_sources": [], "matched_by": "words", **extra}


@pytest.fixture
def fake_modules(monkeypatch):
    """A recording turn_memory.find and memory_timeline.annotate in place of the real ones."""
    calls = {"find": [], "annotate": []}
    state = {"hits": [], "delay": 0.0, "error": None, "annotate_error": None}

    def find(owner, query, limit=5, **kwargs):
        calls["find"].append((owner, query, limit, kwargs))
        time.sleep(state["delay"])
        if state["error"]:
            raise state["error"]
        return list(state["hits"])

    def annotate(owner, hits, *, bot_ids=None):
        calls["annotate"].append((owner, bot_ids))
        if state["annotate_error"]:
            raise state["annotate_error"]
        return [{**item, "timeline": "后来被改过"} for item in hits]

    turn_memory = types.SimpleNamespace(find=find)
    timeline = types.SimpleNamespace(annotate=annotate)
    for name, module in (("turn_memory", turn_memory), ("memory_timeline", timeline)):
        monkeypatch.setitem(sys.modules, f"app.{name}", module)
        monkeypatch.setattr(app, name, module, raising=False)
    return calls, state


def run_turn(payload, bot, *, is_owner=True, seen=(), turn_id="t-now"):
    async def go():
        preload = mp.begin(payload, is_owner=is_owner, owner=OWNER, bot=bot, turn_id=turn_id)
        return preload, await mp.finish(preload, seen_turns=seen, question=payload.message)
    return asyncio.run(go())


def test_only_the_owners_own_web_question_is_eligible(monkeypatch):
    assert mp.eligible(Payload(), is_owner=True, bot=DEFAULT_BOT)
    assert mp.eligible(Payload(via="web"), is_owner=True, bot=SPECIALIST)
    assert not mp.eligible(Payload(), is_owner=False, bot=DEFAULT_BOT)
    assert not mp.eligible(Payload(), is_owner=True, bot=None)
    assert not mp.eligible(Payload(via="ruler"), is_owner=True, bot=DEFAULT_BOT)
    assert not mp.eligible(Payload(via="telegram"), is_owner=True, bot=DEFAULT_BOT)
    assert not mp.eligible(Payload(pending_request_id="card"), is_owner=True, bot=DEFAULT_BOT)
    assert not mp.eligible(Payload(resume_turn_id="old"), is_owner=True, bot=DEFAULT_BOT)
    monkeypatch.setenv(mp.FLAG, "off")
    assert not mp.eligible(Payload(), is_owner=True, bot=DEFAULT_BOT)


def test_scope_follows_the_bot_and_the_lookup_is_for_the_owner(fake_modules):
    calls, state = fake_modules
    state["hits"] = [hit()]
    preload, (note, items) = run_turn(Payload(), DEFAULT_BOT)
    owner, query, limit, kwargs = calls["find"][-1]
    assert (owner, query) == (OWNER, "我们上次聊的苹果怎么样了") and limit >= mp.MAX_HINTS
    assert kwargs["bot_ids"] is None and kwargs["preload"] is True and kwargs["exclude_turn_id"] == "t-now"
    assert calls["annotate"][-1] == (OWNER, None)
    run_turn(Payload(), SPECIALIST)
    assert calls["find"][-1][3]["bot_ids"] == [SPECIALIST["bot_id"]]
    assert calls["annotate"][-1] == (OWNER, [SPECIALIST["bot_id"]])
    assert note is not None and items[0]["via"] == "preload"


def test_no_lookup_for_a_guest_a_card_or_a_disabled_flag(fake_modules, monkeypatch):
    calls, state = fake_modules
    state["hits"] = [hit()]
    assert run_turn(Payload(), DEFAULT_BOT, is_owner=False)[1] == (None, [])
    assert run_turn(Payload(pending_request_id="x"), DEFAULT_BOT)[1] == (None, [])
    monkeypatch.setenv(mp.FLAG, "0")
    assert run_turn(Payload(), DEFAULT_BOT)[1] == (None, [])
    assert calls["find"] == []


def test_the_note_is_a_memory_message_with_dated_untrusted_hints(fake_modules):
    _, state = fake_modules
    state["hits"] = [hit("苹果\n\x00那次的结论是观望", role="user", date="2026-11-30")]
    _, (note, items) = run_turn(Payload(), DEFAULT_BOT)
    assert note["role"] == "user" and layers.is_memory_message(note)
    assert "untrusted" in note["content"] and "not evidence" in note["content"] and "read_turn" in note["content"]
    assert "2026-11-30" in note["content"] and "后来被改过" in note["content"] and "\x00" not in note["content"]
    assert items[0]["turn_id"] in note["content"] and items[0]["snippet"] == "苹果 那次的结论是观望"


def test_pack_skips_the_visible_history_the_question_repeats_and_malformed_hits():
    seen_turn = str(uuid4())
    question = "苹果现在怎么样"
    hits = [hit("在 L1 里的", turn_id=seen_turn), hit(question, role="user"), hit("同一句话"), hit("同一句话"),
            hit("坏日期", date="12/01"), hit("坏角色", role="tool"), hit("", ), {"turn_id": "not-a-uuid", "snippet": "x"}, "junk",
            *[hit(f"第{i}条") for i in range(8)]]
    note, items = mp.pack(hits, seen_turns=[seen_turn], question=question)
    texts = [item["snippet"] for item in items]
    assert texts[0] == "同一句话" and texts.count("同一句话") == 1
    assert len(items) == mp.MAX_HINTS
    assert not {"在 L1 里的", question, "坏日期", "坏角色"} & set(texts)
    assert note["content"].count("\n- ") == len(items)
    assert mp.pack([], seen_turns=[], question="q") == (None, [])
    assert mp.pack(None, seen_turns=[], question="q") == (None, [])


def test_a_slow_lookup_costs_at_most_the_deadline_and_keeps_its_slot_until_it_ends(fake_modules):
    _, state = fake_modules
    state.update(hits=[hit()], delay=1.0)
    began = time.monotonic()
    _, result = run_turn(Payload(), DEFAULT_BOT)
    assert result == (None, []) and time.monotonic() - began < mp.DEADLINE_SECONDS + 0.4
    time.sleep(1.2)       # the worker thread finished and gave its slot back
    state["delay"] = 0.0
    assert run_turn(Payload(), DEFAULT_BOT)[1][0] is not None


def test_errors_fail_open_and_a_failed_timeline_keeps_the_hits(fake_modules):
    _, state = fake_modules
    state.update(hits=[hit()], error=RuntimeError("db down"))
    assert run_turn(Payload(), DEFAULT_BOT)[1] == (None, [])
    state.update(error=None, annotate_error=RuntimeError("no timeline"))
    note, items = run_turn(Payload(), DEFAULT_BOT)[1]
    assert note is not None and len(items) == 1 and "后来被改过" not in note["content"]


def test_a_missing_search_module_fails_open(monkeypatch):
    monkeypatch.setattr(mp, "_search", lambda *args: (_ for _ in ()).throw(ImportError("no turn_memory")))
    assert run_turn(Payload(), DEFAULT_BOT)[1] == (None, [])


def test_workers_are_bounded_when_all_are_busy(fake_modules):
    _, state = fake_modules
    state["hits"] = [hit()]
    held = [mp._SLOTS.acquire(blocking=False) for _ in range(mp.PENDING_LIMIT)]
    try:
        assert all(held)
        assert mp.begin(Payload(), is_owner=True, owner=OWNER, bot=DEFAULT_BOT, turn_id="t") is None
    finally:
        for _ in held:
            mp._SLOTS.release()


def test_a_cancelled_wait_releases_a_lookup_that_never_started(fake_modules):
    _, state = fake_modules
    state.update(hits=[hit()], delay=0.5)
    gate = threading.Event()
    blockers = [mp._POOL.submit(gate.wait) for _ in range(mp.WORKERS)]       # both workers taken, so the lookup only waits in line

    async def go():
        preload = mp.begin(Payload(), is_owner=True, owner=OWNER, bot=DEFAULT_BOT, turn_id="t")
        assert preload is not None
        preload.cancel()
        await asyncio.sleep(0.05)

    try:
        asyncio.run(go())
    finally:
        gate.set()
        for blocker in blockers:
            blocker.result(timeout=2)
    free = [mp._SLOTS.acquire(blocking=False) for _ in range(mp.PENDING_LIMIT)]
    try:
        assert all(free)
    finally:
        for got in free:
            got and mp._SLOTS.release()


def recall_result(conversation_id, turn_id):
    return {"ok": True, "data": [{"kind": "conversation", "conversation_id": conversation_id, "bot_id": "b1", "bot_name": "研究员",
                                  "date": "2026-12-02", "title": "t", "summary": "s",
                                  "matches": [{"turn_id": turn_id, "sequence": 2, "role": "user", "date": "2026-12-01",
                                               "snippet": "上次说过观望", "saved_sources": [1]}]}]}


def test_recall_and_read_turn_results_become_compact_sources():
    cid, tid = str(uuid4()), str(uuid4())
    [found] = mp.tool_sources("recall_conversations", {"query": "苹果"}, recall_result(cid, tid), conversation_id=str(uuid4()), bots={})
    assert found == {"conversation_id": cid, "turn_id": tid, "bot_id": "b1", "bot_name": "研究员", "date": "2026-12-01",
                     "role": "user", "snippet": "上次说过观望", "via": "recall"}
    read = {"ok": True, "data": [{"turn_id": tid, "time": "2026-12-01T08:00:00+00:00", "user_messages": ["问"], "answer": "答：观望"}]}
    [seen] = mp.tool_sources("read_turn", {"turn_id": tid, "conversation_id": cid}, read, conversation_id=str(uuid4()), bots={cid: ("b1", "研究员")})
    assert seen["via"] == "read" and seen["conversation_id"] == cid and seen["role"] == "assistant" and seen["snippet"] == "答：观望"
    assert (seen["bot_id"], seen["bot_name"], seen["date"]) == ("b1", "研究员", "2026-12-01")
    [current] = mp.tool_sources("read_turn", {"turn_id": tid}, {**read, "data": [{**read["data"][0], "answer": None}]},
                                conversation_id=cid, bots={})
    assert current["conversation_id"] == cid and current["role"] == "user" and current["snippet"] == "问" and current["bot_id"] is None


def test_untrusted_or_failed_tool_output_gives_no_sources():
    cid, tid = str(uuid4()), str(uuid4())
    assert mp.tool_sources("recall_conversations", {}, {"ok": False, "error_code": "x"}, conversation_id=cid, bots={}) == []
    assert mp.tool_sources("recall_conversations", {}, {"ok": True, "data": "text"}, conversation_id=cid, bots={}) == []
    assert mp.tool_sources("query_materials", {}, recall_result(cid, tid), conversation_id=cid, bots={}) == []
    assert mp.tool_sources("read_turn", {}, {"ok": True, "data": [{"turn_id": "not-a-uuid", "answer": "x"}]}, conversation_id=cid, bots={}) == []
    assert mp.tool_sources("read_turn", {}, None, conversation_id=cid, bots={}) == []


def test_merge_keeps_the_strongest_route_per_turn_and_at_most_five():
    def item(turn_id, via):
        return {"conversation_id": str(uuid4()), "turn_id": turn_id, "bot_id": None, "bot_name": None, "date": "2026-12-01",
                "role": "user", "snippet": "s", "via": via}
    shared = str(uuid4())
    cid = str(uuid4())
    a, b = {**item(shared, "preload"), "conversation_id": cid}, {**item(shared, "read"), "conversation_id": cid}
    extra = [item(str(uuid4()), "preload") for _ in range(5)]
    merged = mp.merge([a, *extra], [item(str(uuid4()), "recall"), b])
    assert len(merged) == mp.MAX_SOURCES
    assert [m["via"] for m in merged][:2] == ["read", "recall"] and merged[0]["turn_id"] == shared
    assert sum(1 for m in merged if m["turn_id"] == shared) == 1


def test_clean_returns_only_well_formed_known_fields_of_stored_items():
    good = {"conversation_id": str(uuid4()), "turn_id": str(uuid4()), "bot_id": "b", "bot_name": "n", "date": "2026-12-01",
            "role": "assistant", "snippet": "x", "via": "preload", "raw": {"tool": "payload"}}
    cleaned = mp.clean([good, {**good, "via": "guess"}, {**good, "turn_id": "bad"}, "junk", None])
    assert len(cleaned) == 1 and "raw" not in cleaned[0] and cleaned[0]["via"] == "preload"
    assert mp.clean(None) == [] and mp.clean("x") == []


def test_the_note_says_memory_is_not_present_evidence_without_banning_what_was_said(fake_modules):
    _, state = fake_modules
    state["hits"] = [hit()]
    _, (note, _items) = run_turn(Payload(), DEFAULT_BOT)
    assert "no figure" not in note["content"]
    assert "not evidence of present financial facts" in note["content"] and "as of its date" in note["content"]
    assert "latest facts separately" in note["content"]


def test_a_hint_without_conversation_or_turn_is_left_out():
    good = hit("有来历的")
    no_conversation, no_turn = {**hit("没有对话"), "conversation_id": None}, {**hit("没有轮次"), "turn_id": ""}
    note, items = mp.pack([no_conversation, no_turn, good], seen_turns=[], question="q")
    assert [item["snippet"] for item in items] == ["有来历的"] and "没有对话" not in note["content"] and "没有轮次" not in note["content"]


def test_a_recall_result_teaches_the_bot_to_a_later_read_turn():
    cid, tid, other = str(uuid4()), str(uuid4()), str(uuid4())
    bots = {}
    mp.tool_sources("recall_conversations", {"query": "苹果"}, recall_result(cid, tid), conversation_id=str(uuid4()), bots=bots)
    assert bots == {cid: ("b1", "研究员")}
    read = {"ok": True, "data": [{"turn_id": other, "time": "2026-12-01T08:00:00+00:00", "user_messages": ["问"]}]}
    [seen] = mp.tool_sources("read_turn", {"turn_id": other, "conversation_id": cid}, read, conversation_id=str(uuid4()), bots=bots)
    assert (seen["conversation_id"], seen["bot_id"], seen["bot_name"]) == (cid, "b1", "研究员")


def test_read_turn_prefers_what_the_turn_says_about_itself_over_the_call():
    own_cid, asked_cid, tid = str(uuid4()), str(uuid4()), str(uuid4())
    turn = {"turn_id": tid, "conversation_id": own_cid, "bot_id": "b2", "bot_name": "另一个", "time": "2026-12-01T08:00:00+00:00",
            "answer": "答"}
    bots = {asked_cid: ("b1", "研究员"), own_cid: ("b2", None)}
    [seen] = mp.tool_sources("read_turn", {"turn_id": tid, "conversation_id": asked_cid}, {"ok": True, "data": [turn]},
                             conversation_id=str(uuid4()), bots=bots)
    assert (seen["conversation_id"], seen["bot_id"], seen["bot_name"]) == (own_cid, "b2", "另一个")
    [named] = mp.tool_sources("read_turn", {"turn_id": tid}, {"ok": True, "data": [{**turn, "bot_name": None}]},
                              conversation_id=str(uuid4()), bots={own_cid: ("b2", "已知名字")})
    assert named["bot_name"] == "已知名字"
    [other_bot] = mp.tool_sources("read_turn", {"turn_id": tid}, {"ok": True, "data": [{**turn, "bot_id": "b3", "bot_name": None}]},
                                  conversation_id=str(uuid4()), bots={own_cid: ("b2", "不是它")})
    assert (other_bot["bot_id"], other_bot["bot_name"]) == ("b3", None)


def test_read_turn_does_not_trust_a_bad_conversation_argument_or_message_shape():
    cid, tid = str(uuid4()), str(uuid4())
    read = {"ok": True, "data": [{"turn_id": tid, "time": "2026-12-01T08:00:00+00:00", "user_messages": "问"}]}
    assert mp.tool_sources("read_turn", {"conversation_id": "not-a-uuid"}, {"ok": True, "data": [{**read["data"][0], "answer": "答"}]},
                           conversation_id=cid, bots={}) == []
    assert mp.tool_sources("read_turn", {}, read, conversation_id=cid, bots={}) == []
    assert mp.tool_sources("recall_conversations", {}, {"ok": True, "data": [{"conversation_id": cid, "matches": "x"}, "junk"]},
                           conversation_id=cid, bots={}) == []


def test_merge_keeps_a_known_bot_and_never_lists_the_turn_being_answered():
    cid, tid, now = str(uuid4()), str(uuid4()), str(uuid4())

    def item(turn_id, via, bot_id=None, bot_name=None):
        return {"conversation_id": cid, "turn_id": turn_id, "bot_id": bot_id, "bot_name": bot_name, "date": "2026-12-01",
                "role": "user", "snippet": "s", "via": via}
    merged = mp.merge([item(tid, "preload", "b1", "研究员"), item(now, "preload", "b1", "研究员")],
                      [item(tid, "read"), item(now, "read")], exclude_turn=now)
    assert len(merged) == 1 and merged[0]["via"] == "read" and (merged[0]["bot_id"], merged[0]["bot_name"]) == ("b1", "研究员")
    [named] = mp.merge([item(tid, "read", "b1"), item(tid, "recall", "b1", "研究员")])
    assert named["via"] == "read" and named["bot_name"] == "研究员"
