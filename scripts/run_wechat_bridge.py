"""WeChat bridge for the personal agent (ClawBot / iLink): the owner's WeChat messages reach a bot, its answer goes back.

Long-polls the iLink bot API (no webhook, no public address).  Only the WeChat id that scanned the login is answered.
A message starting with 「@名字」 goes to the bot of that name, anything else to the default bot; the turn runs through
the local agent-chat stream endpoint exactly as the Telegram bridge does, so the bot's model, memory and tools are the
same.  WeChat has no buttons: a write card is shown as text with a four-digit code, and the owner answers it by sending
exactly 「确认 1234」 or 「取消 1234」 (nothing else in the message).  The code is made by this bridge after the model has
finished, lives ten minutes in memory only (a restart forgets it) and works once; the answer then goes to the API as the
card's button press, so the server runs the same checks as for a press on the web page.  A card that needs ticking is
pointed at the web page.  One turn per bot at a time, queued; a turn that takes a while sends one short note.

    python scripts/run_wechat_bridge.py login                  # print a QR link, wait for the scan, save the login
    python scripts/run_wechat_bridge.py import-probe STATE     # reuse the login of the earlier probe script
    python scripts/run_wechat_bridge.py --dry-run              # validate and exit
    python scripts/run_wechat_bridge.py                        # run

The login (data/wechat-bridge.json) is a credential: owner-only, never printed.  Only one process may poll a login.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import agent_wechat as wx
from app import channels

LOCAL_API = os.environ.get("WECHAT_BRIDGE_API_URL", "http://127.0.0.1:8000")
CONNECT_TIMEOUT = 5.0
SLOW_NOTICE_AFTER = 8.0
PROGRESS_AFTER_SECONDS = 10  # a kernel turn still running at this mark gets one sentence
BUSY_RETRY_DELAY = 3.0
BUSY_WAIT_SECONDS = 1260  # a turn's hard cap is 1200 s
STALE_PAUSE_SECONDS = 3600
PASS_SECONDS = 60  # one delivery pass stops taking rows after this long (the rest stay pending, their claim lapses)
OUTBOX_INTERVAL = 5  # seconds between delivery passes of the proactive-message outbox
MESSAGE_MAX_CHARS = 4000
SLOW_TEXT = "收到，我在查，稍等一下。"
BACKEND_DOWN_TEXT = "后端暂时连不上，提醒不受影响。"
BUSY_WAITING_TEXT = "这条对话线正在别处回答（比如网页），你的消息已排队，那边结束后自动开始。"
BUSY_GIVEUP_TEXT = "这个对话一直在别处回答，请稍后再发一次。"
RECEIVED_TEXT = "收到。"
MERGED_TEXT = "已并入上一个回答。"
STOPPED_TEXT = "已停下。"
QUOTE_CHARS = 30
NON_TEXT_TEXT = "语音和视频我还读不了；文字、图片和文件（txt、md、csv、pdf、docx、xlsx）可以直接发给我。"
TEXT_ONLY_TEXT = "目前我只能读文字消息，请把内容打成文字发给我。"      # a bridge started without file handling
# Files (docs/finbot-files-plan-2026-11-29, step 5): what he sends is uploaded to the API as the web page uploads it; what the bot makes goes
# back as a file after the answer, under the same context token (a send long after his last message is refused: "prepare failed").
FILE_ONLY_TEXT = "看一下我发的文件"          # the web page's words for a message that is only files
NO_FILE_TEXT = "没有收到能读的文件。"
FILE_SEND_FAILED = "文件「{name}」没能发到微信，可以在网页这段对话里下载。"
CARD_TEXT = "（这一步需要你确认，请到网页或 Telegram 里点确认。）"     # a card this bridge cannot make a code for
OPTIONS_TEXT = "（这一步要勾选材料，请到网页里确认。）"
CODE_SECONDS = 600
CODE_ANSWER = re.compile(r"(确认|取消|草稿)\s*([0-9]{4})")     # the WHOLE message, nothing before or after
CODE_INSTRUCTION = "回复「确认 {code}」执行，回复「取消 {code}」放弃（10 分钟内有效）。"
DRAFT_INSTRUCTION = "回复「确认 {code}」{confirm}，回复「草稿 {code}」{draft}，回复「取消 {code}」放弃（10 分钟内有效）。"
NO_DRAFT_TEXT = "这张卡没有「草稿」这一项。"
CODE_REFUSED_TEXT = "这个确认码不对或已经过期了（10 分钟内有效，桥重启后作废）。要做的话请再说一遍，或到网页里确认。"
NO_CANCEL_TEXT = "这张卡没有「取消」这一项，请到网页里处理，或让它过期。"
NO_CONFIRM_TEXT = "这张卡没有「确认」这一项。"
FAILED_TEXT = "这次没有处理成功，稍后再发一次。"
# Fable 12-06 on #103: a press whose stream broke after it was posted may have run; asking him to send again could record a trade twice.
PRESS_UNKNOWN_TEXT = ("你的回复发出去以后连接断了，不确定这一步有没有执行。确认码已经用掉，不会自动重试；"
                      "请到网页这段对话里看结果，先别再做一次同样的操作。")
CANCEL_UNKNOWN_TEXT = "取消发出去以后连接断了，不确定有没有取消成功（这一步不会因此被执行）。请到网页这段对话里看这张卡现在的状态。"
CANCEL_SWAPPED_TEXT = "好，这张卡改成取消了：前面的回答结束后发出的是取消，不会执行。"
IN_FLIGHT_TEXT = "这个确认已经发出、正在执行，取消不了了；结果出来会告诉你。"
ALREADY_SENT_TEXT = "这张卡的回复已经在处理了，结果出来会告诉你。"
# A code stays known this long after it expires: 「确认 NNNN」 naming it is still answered as a code (never as chat), and no new card draws
# it, so a late or repeated reply can never press another card.  A number this process never issued is ordinary chat (「取消 0700」 is a
# Hong Kong ticker; Fable 12-06: refusing it was a hidden front filter).
KNOWN_SECONDS = 86400
TARGET_KEYS = ("symbol", "title", "decision", "kind")     # what a card target shows, in this order
STALE_ALERT = "微信通道的登录失效了，需要重新扫码才能继续收发。我已暂停一小时再试，登录恢复前，原本要发到微信的消息会改发 Telegram。"


class BackendUnavailable(Exception):
    """The local API did not accept the connection."""


class ConversationBusy(Exception):
    """The API answered 409; ``code`` is its detail.  Only conversation_busy is worth waiting in line for."""

    def __init__(self, code: str = "conversation_busy"):
        super().__init__(code)
        self.code = code


_monotonic = time.monotonic  # a seam for tests


def _log(event: str, **fields) -> None:
    print(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event, **fields}, ensure_ascii=False), flush=True)


class _Progress:
    """The at-most-two extra messages of one kernel turn: the checklist once, one sentence at the mark.
    WeChat cannot edit a message, so each of these is a new message.  Old-engine turns emit no such events."""

    def __init__(self, send):
        self.send = send  # async (text) -> None, never raises
        self.kernel = False  # a checklist or sentence has been seen
        self.checklist_sent = self.sentence_sent = self.mark_passed = False
        self.newest = ""
        self._timer: asyncio.Task | None = None

    def start(self) -> None:
        """Begin the turn's clock (call when the stream is actually being asked for)."""
        self.stop()
        self._timer = asyncio.create_task(self._mark())

    def stop(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None

    async def _mark(self) -> None:
        await asyncio.sleep(PROGRESS_AFTER_SECONDS)
        self.mark_passed = True
        await self._sentence()

    async def _sentence(self) -> None:
        if self.sentence_sent or not self.newest:
            return
        self.sentence_sent = True
        await self.send(self.newest)

    async def on_event(self, kind: str, data: dict) -> None:
        if kind == "checklist":
            self.kernel = True
            texts = [str(item.get("text", "")).strip() for item in data.get("items") or [] if isinstance(item, dict)]
            texts = [t for t in texts if t]
            if not self.checklist_sent and texts:
                self.checklist_sent = True
                await self.send("我分几步来做：\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1)))
        elif kind == "narration":
            self.kernel = True
            text = str(data.get("text", "")).strip()
            if text:
                self.newest = text
                if self.mark_passed:
                    await self._sentence()


class Bridge:
    """Everything that decides what happens to one inbound message, with the I/O passed in so tests can fake it."""

    def __init__(self, ilink: wx.Ilink, state: dict, *, owner: str, route, ask, save=lambda: None, take=None, made_bytes=None,
                 now=time.monotonic):
        """``take(media)`` turns one inbound picture or file (``wx.inbound_media``) into an attachment id: ``(id, None)`` or ``(None, sentence)``.
        ``made_bytes(file)`` is the content of a file the bot made, or None.  Without them files are not handled."""
        self.ilink, self.state, self.owner, self.route, self.ask, self.save = ilink, state, owner, route, ask, save
        self.take, self.made_bytes, self.now = take, made_bytes, now
        # Live card codes -> what the answer sends.  Memory only, by design: a restart forgets them (default deny).
        self.codes: dict[str, dict] = {}
        # Every code this process issued -> until when it is still recognised (live, used or expired; see KNOWN_SECONDS).
        self.issued: dict[str, float] = {}
        # Codes whose answer is dispatched but not finished -> its target: a 「取消」 while it still waits in line turns it into the cancel.
        self.inflight: dict[str, dict] = {}
        # Per bot, the files of messages still being fetched: a later message of his waits for them, so a file and the question he types
        # right after it reach the API in the order he sent them (review 11-29: the question would otherwise overtake the file).
        self.preparing: dict[str, set[asyncio.Task]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.active: dict[str, int] = {}  # turns handed to the lock path per bot (running or waiting for the old engine)
        self.tasks: set[asyncio.Task] = set()
        self.paused_until = 0.0  # time.time() until which the login is stale: the poll and the outbox both wait

    async def deliver_outbox(self) -> None:
        """One pass over the proactive messages queued for WeChat: deliver, then sweep (so a row the producer stamped
        long ago is tried once before the sweep can close it, and the sweep's claim check protects the rows just
        tried).  Never raises; a stale login only lets rows expire."""
        try:
            if time.time() >= self.paused_until:
                await self._deliver_pending()
        except Exception as exc:  # noqa: BLE001 - the bridge and the poll go on
            _log("outbox_pass_failed", error=type(exc).__name__)
        try:
            await asyncio.to_thread(channels.expire_stuck, self.owner)
        except Exception as exc:  # noqa: BLE001
            _log("outbox_sweep_failed", error=type(exc).__name__)

    async def _deliver_pending(self) -> None:
        started = _monotonic()
        for row in await asyncio.to_thread(channels.pending, self.owner, "wechat"):
            if _monotonic() - started >= PASS_SECONDS:
                _log("outbox_pass_capped")
                break
            await self._deliver_row(row)

    async def _deliver_row(self, row: dict) -> None:
        """Send one row to the login's owner (never to an id from the row).  A failure of the first chunk fails the
        row (it is retried, then moves to the next channel); once any chunk is out the row counts as sent, because
        sending it again would show the owner the same words twice."""
        reason, sent, total = None, 0, 0
        try:
            await asyncio.to_thread(channels.claim, row["id"])   # a fresh lease for this row, whatever the pass has used
        except Exception as exc:  # noqa: BLE001 - the pending() claim still stands
            _log("outbox_claim_failed", id=row["id"], error=type(exc).__name__)
        try:
            to_user = self.state["owner_user_id"]
            token = (self.state.get("context_tokens") or {}).get(to_user)
            chunks = wx.split_text(wx.plain_text(row["text"]))
            total = len(chunks)
            for chunk in chunks:
                reason = wx.send_result(await self.ilink.send_text(to_user, chunk, token))
                if reason:
                    break
                sent += 1
        except Exception as exc:  # noqa: BLE001 - one row's failure must not hold up the next
            reason = type(exc).__name__
        try:
            if reason and sent == 0:
                _log("outbox_failed", id=row["id"], reason=reason)
                await asyncio.to_thread(channels.mark_failed, row["id"], "send_failed")
            else:
                if reason:
                    _log("outbox_partial", id=row["id"], chunks_sent=sent, chunks_total=total, reason=reason)
                    await asyncio.to_thread(channels.mark_partial, row["id"])
                else:
                    _log("outbox_sent", id=row["id"])
                    await asyncio.to_thread(channels.mark_sent, row["id"])
        except Exception as exc:  # noqa: BLE001
            _log("outbox_mark_failed", id=row["id"], error=type(exc).__name__)

    async def _acknowledge(self, message: dict | None = None) -> None:
        """The owner wrote: rows sent by the time of their message count as seen.  The message's own time when it
        carries one (``create_time_ms``), else the time it was received."""
        seen = None
        try:
            millis = (message or {}).get("create_time_ms")
            seen = datetime.fromtimestamp(int(millis) / 1000, UTC) if millis else None
        except (TypeError, ValueError, OverflowError, OSError):
            seen = None
        try:
            await asyncio.to_thread(channels.acknowledge, self.owner, "wechat", None, seen or datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001 - the message is handled either way
            _log("acknowledge_failed", error=type(exc).__name__)

    async def reply(self, to_user: str, token: str | None, text: str) -> bool:
        ok = True
        for chunk in wx.split_text(wx.plain_text(text)):
            try:
                reason = wx.send_result(await self.ilink.send_text(to_user, chunk, token))
            except Exception as exc:  # noqa: BLE001 - one lost message must not stop the loop
                reason = type(exc).__name__
            if reason:
                _log("send_failed", reason=reason)
                ok = False
        return ok

    async def handle(self, message: dict) -> None:
        """One message of ``getupdates``.  Returns as soon as the turn it starts is handed to a task."""
        if message.get("message_type") != wx.USER:
            return
        if not wx.from_owner(message, self.state):
            _log("ignored_stranger")
            return
        await self._acknowledge(message)
        uid, token = str(message.get("from_user_id")), message.get("context_token")
        if token:
            self.state.setdefault("context_tokens", {})[uid] = token
        text = wx.inbound_text(message)
        answer = CODE_ANSWER.fullmatch(text.strip())
        # 「确认 NNNN」 that carries files is an ordinary message (the files must not be dropped); only a bare one answers a card, and only
        # with a number this process issued.
        if answer and (self.take is None or not wx.inbound_media(message)) and self._known(answer.group(2)):
            await self._card_answer(message, uid, token, answer.group(1), answer.group(2))
            return
        media = wx.inbound_media(message) if self.take is not None else []
        if not text and not media:
            await self.reply(uid, token, NON_TEXT_TEXT if self.take is not None else TEXT_ONLY_TEXT)
            return
        target = await asyncio.to_thread(self.route, self.owner, text, None)
        if media:
            target = {**target, "text": target.get("text") or FILE_ONLY_TEXT, "media": media}
        if not target.get("text"):
            return
        # What this message must wait for: the files of his earlier messages to this bot that are still being fetched; and its own.
        earlier = self.preparing.setdefault(target["bot_id"], set())
        target["after"] = list(earlier)
        if media:
            prep = asyncio.create_task(self._take_media(uid, token, target))
            earlier.add(prep)
            prep.add_done_callback(earlier.discard)
            target["prep"] = prep
        _log("inbound", chars=len(text), bot=target.get("bot_name"), has_context_token=bool(token), fields=sorted(str(k) for k in message)[:40])
        self._dispatch(uid, token, target)

    def _dispatch(self, uid: str, token: str | None, target: dict) -> None:
        bot = target["bot_id"]
        if self.active.get(bot):
            # 3c: the bot is answering something.  The new message goes to the API at once (no queue here); the
            # backend merges it, stops the turn or answers it on its own.  A 409 falls back to the old waiting.
            coro = self._interject(uid, token, target)
        else:
            self.active[bot] = self.active.get(bot, 0) + 1
            coro = self._turn(uid, token, target)
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _turn(self, uid: str, token: str | None, target: dict) -> None:
        """One turn on the lock path (one at a time per bot).  The caller has counted it in ``active``."""
        try:
            async with self.locks.setdefault(target["bot_id"], asyncio.Lock()):
                if not await self._prepared(target):
                    return
                progress = _Progress(lambda text: self._send_progress(uid, token, text))
                seen: dict = {}
                slow = asyncio.create_task(self._slow_note(uid, token, progress))
                try:
                    answer, cards, cid = await self._ask_waiting(target, uid, token, progress, seen)
                except BackendUnavailable:
                    self._restore_code(target)
                    answer, cards, cid = BACKEND_DOWN_TEXT, [], None
                except ConversationBusy:
                    self._restore_code(target)
                    answer, cards, cid = BUSY_GIVEUP_TEXT, [], None
                except Exception as exc:  # noqa: BLE001
                    _log("turn_failed", error=type(exc).__name__)
                    answer, cards, cid = _failed(target), [], None
                finally:
                    slow.cancel()
                    progress.stop()
                await self._send_outcome(uid, token, target, answer, cards, seen, cid)
        finally:
            self.active[target["bot_id"]] = self.active.get(target["bot_id"], 1) - 1
            self._landed(target)

    def _recorder(self, uid: str, token: str | None, seen: dict, progress: _Progress):
        async def on_event(kind: str, data: dict) -> None:
            """What the backend did with a message that arrived while another answer was running."""
            if kind in ("received", "merged", "stopped", "separate"):
                seen[kind] = True
            if kind == "file" and isinstance(data.get("file"), dict) and data["file"].get("id"):
                made = seen.setdefault("made", [])
                if all(item.get("id") != data["file"]["id"] for item in made):
                    made.append(data["file"])         # a file the turn made: sent after the answer
            if kind == "received":
                await self.reply(uid, token, RECEIVED_TEXT)
            elif kind == "queued":
                seen["queued"] = True
                await self.reply(uid, token, f"排队中（前面 {data.get('ahead', 0)} 件）")
            if kind in ("separate", "queued") and not progress._timer:
                progress.start()    # this message is its own turn now: its clock, its at-most-two extra messages
            await progress.on_event(kind, data)
        return on_event

    async def _send_outcome(self, uid: str, token: str | None, target: dict, answer: str, cards: list, seen: dict, cid: str | None = None) -> None:
        """The turn's answer; or, for a message the backend merged into a running turn or used to stop it, one line."""
        if seen.get("received") and not answer.strip() and (seen.get("merged") or seen.get("stopped")):
            await self.reply(uid, token, MERGED_TEXT if seen.get("merged") else STOPPED_TEXT)
            return
        prefix = f"【{target['bot_name']}】\n" if target.get("via") == "mention" else ""
        if seen.get("received"):
            first = " ".join(str(target.get("shown") or target["text"]).split())     # a card answer quotes his words, not the button value
            prefix += "回复：" + (first[:QUOTE_CHARS] + "…" if len(first) > QUOTE_CHARS else first) + "\n\n"
        if seen.get("stopped") and not seen.get("received") and not answer.strip():
            answer = STOPPED_TEXT       # the stopped turn said nothing before it stopped
        body = answer.strip() or ("完成。" if cards else "（这条回复没有内容。）")
        if cards:
            body += "\n\n" + self._card_texts(cards, target, cid)
        await self.reply(uid, token, prefix + body)
        for item in seen.get("made") or []:
            await self._send_made(uid, token, item)

    def _card_texts(self, cards: list, target: dict, cid: str | None) -> str:
        """What the turn's cards become in WeChat.  A write card with a confirm button is shown with a fresh code (made here, after the
        model has finished, so the model never sees it); a card that needs ticking points at the web page; a single-choice question
        lists its choices (he answers by typing one); anything else keeps the old pointer."""
        now = self.now()
        self.codes = {c: e for c, e in self.codes.items() if e["expires"] > now}
        blocks = []
        for card in cards:
            card = card if isinstance(card, dict) else {}
            choices = [c for c in card.get("choices") or [] if isinstance(c, dict)]
            values: dict = {}
            for c in choices:       # the first of a kind wins: 「确认」 is the card's primary confirm, never a later variant
                values.setdefault(str(c.get("value", "")).split(":", 1)[0], str(c.get("value", "")))
            draft = next((c for c in choices if str(c.get("value", "")).startswith("confirm:") and str(c["value"]).endswith(":draft")), None)
            primary = next((c for c in choices if str(c.get("value", "")).startswith("confirm:")), None)
            if draft is not None and draft is primary:
                draft = None
            card_id = card.get("id") or card.get("request_id")
            if card.get("options"):
                blocks.append(OPTIONS_TEXT)
            elif "confirm" in values and card_id and cid:
                code = self._new_code()
                for old in [c for c, e in self.codes.items() if e["card_id"] == str(card_id)]:
                    del self.codes[old]         # one live code per card: the newest (the old one stays known, and is refused as used)
                self.issued[code] = now + CODE_SECONDS + KNOWN_SECONDS
                self.codes[code] = {"confirm": values["confirm"], "cancel": values.get("cancel"), "draft": draft["value"] if draft else None, "card_id": str(card_id),
                                    "conversation_id": cid, "bot_id": target["bot_id"], "bot_name": target.get("bot_name"),
                                    "expires": now + CODE_SECONDS}
                _log("card_code_issued", bot=target.get("bot_name"))
                if draft is not None:
                    line = DRAFT_INSTRUCTION.format(code=code, confirm=str(primary.get("label") or "执行"), draft=str(draft.get("label") or "存为草稿"))
                else:
                    line = CODE_INSTRUCTION.format(code=code)
                blocks.append(_card_block(card) + line)
            elif "reply" in values and "confirm" not in values:
                labels = [str(c.get("label") or c["value"].removeprefix("reply:")) for c in choices if str(c.get("value", "")).startswith("reply:")]
                blocks.append("（直接回复你的选择：" + " / ".join(labels) + "）")
            else:
                blocks.append(CARD_TEXT)
        return "\n\n".join(blocks)

    def _new_code(self) -> str:
        """A code no live, waiting or recently issued card has: a late or repeated reply can only ever name its own card.  (Only if
        thousands were issued in a day does it fall back to any code that is neither live nor waiting.)"""
        self._sweep_issued()
        for _ in range(500):
            code = f"{secrets.randbelow(10000):04d}"
            if code not in self.issued and code not in self.codes and code not in self.inflight:
                return code
        while True:
            code = f"{secrets.randbelow(10000):04d}"
            if code not in self.codes and code not in self.inflight:
                return code

    def _sweep_issued(self) -> None:
        now = self.now()
        self.codes = {code: entry for code, entry in self.codes.items() if entry["expires"] > now}
        self.issued = {code: until for code, until in self.issued.items() if until > now or code in self.codes or code in self.inflight}

    def _known(self, code: str) -> bool:
        """Whether 「确认/取消/草稿 NNNN」 names a code of this process (live, waiting, used or lately expired); any other number is chat."""
        self._sweep_issued()
        return code in self.issued or code in self.codes or code in self.inflight

    async def _card_answer(self, message: dict, uid: str, token: str | None, word: str, code: str) -> None:
        """He sent exactly 「确认 NNNN」 or 「取消 NNNN」.  A code that is wrong or old forwards nothing; a right one is used up and the card's
        confirm or cancel value goes to the API as a button press (``pending_request_id``), so the server's checks are the web page's."""
        if not wx.from_owner(message, self.state):      # the poll already filtered; a write channel checks again where it acts
            _log("card_code_rejected", reason="not_owner")
            return
        entry = self.codes.get(code)
        # A reply for a card whose answer is already on its way: by this code, or by a newer code of the same card (a turn that ends with
        # the card still waiting shows it again with a fresh code; Fable 12-06).
        flight = self.inflight.get(code) or next((t for t in self.inflight.values()
                                                   if entry is not None and t["card"]["pending_request_id"] == entry["card_id"]), None)
        if flight is not None:
            await self._answer_in_flight(uid, token, word, code, flight)
            return
        if entry is None or entry["expires"] <= self.now():
            self.codes.pop(code, None)
            _log("card_code_rejected", reason="unknown_or_expired")
            await self.reply(uid, token, CODE_REFUSED_TEXT)
            return
        value = {"确认": entry["confirm"], "取消": entry["cancel"], "草稿": entry.get("draft")}[word]
        if not value:
            _log("card_code_rejected", reason="no_such_choice")
            await self.reply(uid, token, {"取消": NO_CANCEL_TEXT, "草稿": NO_DRAFT_TEXT}.get(word, NO_CONFIRM_TEXT))
            return
        del self.codes[code]
        _log("card_code_used", action={"确认": "confirm", "取消": "cancel", "草稿": "draft"}[word], bot=entry["bot_name"])
        target = {"bot_id": entry["bot_id"], "bot_name": entry["bot_name"], "text": value, "shown": f"{word} {code}", "via": "card",
                  "card": {"conversation_id": entry["conversation_id"], "pending_request_id": entry["card_id"], "display_message": word},
                  "code": (code, entry)}
        self.inflight[code] = target
        self._dispatch(uid, token, target)

    async def _answer_in_flight(self, uid: str, token: str | None, word: str, code: str, flight: dict) -> None:
        """A reply naming a card whose answer is dispatched but not finished.  「取消」 while it still waits in line (another answer is
        running) turns it into the card's cancel; once its request is on its way, or for any other word, he is told what is happening."""
        entry = flight["code"][1]
        if word != "取消" or flight["card"]["display_message"] == "取消":
            await self.reply(uid, token, ALREADY_SENT_TEXT)
            return
        if flight.get("sending"):
            _log("card_code_rejected", reason="already_sent")
            await self.reply(uid, token, IN_FLIGHT_TEXT)
            return
        if not entry.get("cancel"):
            await self.reply(uid, token, NO_CANCEL_TEXT)
            return
        flight["text"], flight["shown"] = entry["cancel"], f"取消 {code}"
        flight["card"]["display_message"] = "取消"
        _log("card_code_used", action="cancel_queued", bot=entry["bot_name"])
        await self.reply(uid, token, CANCEL_SWAPPED_TEXT)

    def _landed(self, target: dict) -> None:
        """A card answer's turn is over (answered, failed or put back): its code is no longer waiting."""
        pair = target.get("code")
        if pair and self.inflight.get(pair[0]) is target:
            del self.inflight[pair[0]]

    def _restore_code(self, target: dict) -> None:
        """The request of a card answer never reached the server's card (no connection, or the conversation stayed busy and we gave up), so
        the card is still waiting: its code comes back with its original expiry and the same reply works again.  Nothing else restores it."""
        pair = target.get("code")
        self._landed(target)
        if pair and pair[0] not in self.codes:
            self.codes[pair[0]] = pair[1]
            _log("card_code_restored", bot=pair[1].get("bot_name"))

    async def _prepared(self, target: dict) -> bool:
        """Wait for the files of his earlier messages still being fetched, then for this message's own.  False when this message was only
        files and none could be taken (he has been told)."""
        if target.get("after"):
            await asyncio.gather(*target["after"], return_exceptions=True)
        if "prep" in target:
            try:
                return bool(await target["prep"])
            except Exception as exc:  # noqa: BLE001
                _log("media_failed", error=type(exc).__name__)
                return target.get("text") != FILE_ONLY_TEXT
        return True

    async def _take_media(self, uid: str, token: str | None, target: dict) -> bool:
        """Turn his pictures and files into attachment ids (once: a message put in line after a busy answer comes here again).  The
        sentence for each one not taken is sent to him.  False when the message was only files and none could be taken."""
        media = target.get("media")
        if not media or self.take is None or "attachment_ids" in target:
            return True
        ids, notes = [], []
        from app.attachments import MAX_PER_MESSAGE
        if len(media) > MAX_PER_MESSAGE:
            notes.append(f"一条消息最多带 {MAX_PER_MESSAGE} 个文件，后面 {len(media) - MAX_PER_MESSAGE} 个没有收。")
        for item in media[:MAX_PER_MESSAGE]:
            try:
                taken, note = await self.take(item)
            except Exception as exc:  # noqa: BLE001 - one file must not cost the message
                _log("media_failed", error=type(exc).__name__)
                taken, note = None, f"{item.get('name') or '图片'}：没能取到，请再发一次。"
            if taken:
                ids.append(taken)
            if note:
                notes.append(note)
        target["attachment_ids"] = ids
        _log("media", taken=len(ids), refused=len(notes))
        if notes:
            await self.reply(uid, token, "\n".join(notes))
        if not ids and target.get("text") == FILE_ONLY_TEXT:
            if not notes:
                await self.reply(uid, token, NO_FILE_TEXT)
            return False
        return True

    async def _send_made(self, uid: str, token: str | None, item: dict) -> None:
        """A file the turn made, sent as a WeChat file; when it cannot be, a line says where it is."""
        name = str(item.get("filename") or "文件")
        reason = "no_content"
        try:
            content = await self.made_bytes(item) if self.made_bytes is not None else None
            if content:
                reason = wx.send_result(await self.ilink.send_media(uid, content, name, "file", token))
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) if isinstance(exc, wx.MediaError) else type(exc).__name__
        if reason:
            _log("made_file_failed", reason=reason)
            await self.reply(uid, token, FILE_SEND_FAILED.format(name=name))

    async def _interject(self, uid: str, token: str | None, target: dict) -> None:
        """A message sent while the bot's answer is running: posted at once, no lock, no local queue."""
        if not await self._prepared(target):
            self._landed(target)
            return
        progress = _Progress(lambda text: self._send_progress(uid, token, text))
        seen: dict = {}
        try:
            target["sending"] = True        # set with the text read, no await between: a 「取消」 from here on is told it is on its way
            answer, cards, cid = await self.ask(target["bot_id"], target["text"],
                                                on_event=self._recorder(uid, token, seen, progress), **_files(target))
        except ConversationBusy:
            target["sending"] = False       # 409: nothing reached the card; it waits in line and can still become the cancel
            # An engine that cannot take it answers 409: wait in line the old way.
            bot = target["bot_id"]
            self.active[bot] = self.active.get(bot, 0) + 1
            await self._turn(uid, token, target)
            return
        except BackendUnavailable:
            self._restore_code(target)
            answer, cards, cid = BACKEND_DOWN_TEXT, [], None
        except Exception as exc:  # noqa: BLE001
            _log("turn_failed", error=type(exc).__name__)
            answer, cards, cid = _failed(target), [], None
        finally:
            progress.stop()
        try:
            await self._send_outcome(uid, token, target, answer, cards, seen, cid)
        finally:
            self._landed(target)

    async def _send_progress(self, uid: str, token: str | None, text: str) -> None:
        try:
            await self.reply(uid, token, text)
        except Exception as exc:  # noqa: BLE001 - a lost progress message never stops the turn
            _log("progress_failed", error=type(exc).__name__)

    async def _slow_note(self, uid: str, token: str | None, progress: _Progress) -> None:
        await asyncio.sleep(SLOW_NOTICE_AFTER)
        if not progress.kernel:  # a kernel turn already speaks for itself
            progress.sentence_sent = True  # the note takes the turn's sentence slot
            await self.reply(uid, token, SLOW_TEXT)

    async def _ask_waiting(self, target: dict, uid: str, token: str | None, progress: _Progress, seen: dict):
        started, told = time.monotonic(), False
        on_event = self._recorder(uid, token, seen, progress)
        while True:
            try:
                progress.start()  # the 10 s clock runs from the stream, not from waiting in line
                target["sending"] = True    # set with the text read, no await between (see _interject)
                return await self.ask(target["bot_id"], target["text"], on_event=on_event, **_files(target))
            except ConversationBusy as busy:
                target["sending"] = False
                progress.stop()
                if busy.code != "conversation_busy" or time.monotonic() - started > BUSY_WAIT_SECONDS:
                    raise
                if not told:
                    told = True
                    await self.reply(uid, token, BUSY_WAITING_TEXT)
                await asyncio.sleep(BUSY_RETRY_DELAY)


def _failed(target: dict) -> str:
    """What he is told when a turn broke after its request went out: for a card answer the result is unknown, not 'send again'."""
    if target.get("via") != "card":
        return FAILED_TEXT
    return CANCEL_UNKNOWN_TEXT if target["card"]["display_message"] == "取消" else PRESS_UNKNOWN_TEXT


def _files(target: dict) -> dict:
    """The ``ask`` keywords of this message beyond its text: its files, and the card it answers; only when there are any."""
    return {**({"attachments": target["attachment_ids"]} if target.get("attachment_ids") else {}), **(target.get("card") or {})}


def _card_block(card: dict) -> str:
    """A write card as plain text: its title, what it is about, the cost / how to undo it.  (The card's own words; nothing is added.)"""
    display = card.get("display") if isinstance(card.get("display"), dict) else {}
    lines = [str(display.get("title") or card.get("question") or "这一步需要你确认").strip()]
    for item in display.get("targets") or []:
        if isinstance(item, dict):
            line = " ".join(str(item[k]).strip() for k in TARGET_KEYS if item.get(k))
            if line:
                lines.append("· " + line)       # the card's whole wording (Fable 12-06): reply() splits a long message
    if str(display.get("alternative") or "").strip():
        lines.append(str(display["alternative"]).strip())
    return "\n".join(lines) + "\n\n"


def parse_turn(raw: str):
    """The answer text, the cards and the conversation id of one raw stream.  Text before an ``answer_reset`` is dropped."""
    from app.agent_telegram import chat_text, sse_events

    parts, cards, cid = [], [], None
    for kind, data in sse_events(raw):
        if kind == "conversation":
            cid = data.get("conversation_id")
        elif kind == "delta":
            parts.append(str(data.get("text", "")))
        elif kind == "answer_reset":
            parts.clear()
        elif kind == "clarification":
            cards.append(data)
    return chat_text("".join(parts), None), cards, cid


async def ask_agent(http, credential: str, bot_id: str, text: str, on_event=None, attachments=None, *,
                    conversation_id: str | None = None, pending_request_id: str | None = None, display_message: str | None = None):
    """One turn of the bot through the local stream endpoint.  Returns (answer text, cards, conversation id).  A card answer sends the
    button's value as ``text`` with the card id (``pending_request_id``) and its conversation, as the Telegram bridge does."""
    import codecs

    import httpx
    from app.agent_telegram import sse_events

    raw, pending, decoder = "", "", codecs.getincrementaldecoder("utf-8")("replace")
    body = {"bot_id": bot_id, "message": text[:MESSAGE_MAX_CHARS], "via": "wechat"}
    if conversation_id:
        body["conversation_id"] = conversation_id
    if attachments:
        body["attachments"] = list(attachments)
    if pending_request_id:
        body["pending_request_id"] = pending_request_id
        if display_message:
            body["display_message"] = display_message[:120]
    try:
        async with http.stream("POST", f"{LOCAL_API}/agent-chat/stream", json=body,
                               headers={"X-Chat-Session": credential, "Accept": "text/event-stream"},
                               timeout=httpx.Timeout(300, connect=CONNECT_TIMEOUT)) as response:
            if response.status_code == 409:
                body = b"".join([piece async for piece in response.aiter_bytes()])
                try:
                    code = str(json.loads(body).get("detail") or "conversation_busy")
                except (ValueError, AttributeError):
                    code = "conversation_busy"
                raise ConversationBusy(code)
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                piece = decoder.decode(chunk)
                raw += piece
                if on_event:
                    pending += piece
                    while "\n\n" in pending:
                        block, pending = pending.split("\n\n", 1)
                        for kind, data in sse_events(block + "\n\n"):
                            await on_event(kind, data)
    except ConversationBusy:
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise BackendUnavailable() from exc
    return parse_turn(raw)


async def take_media(http, credential: str, media: dict) -> tuple[str | None, str | None]:
    """One inbound picture or file: fetched from WeChat's CDN, decrypted, uploaded to the API as the web page uploads it.  Returns
    ``(attachment id, None)`` or ``(None, the sentence for him)`` (the API's own words when it refuses the file)."""
    import httpx
    from app import attachments
    name = media.get("name") or "图片"
    if (media.get("size") or 0) > attachments.MAX_BYTES:
        return None, f"{name}：{attachments.MESSAGES['too_large']}"
    try:
        content = await wx.download(http, media["item"], attachments.MAX_BYTES)
    except wx.MediaError as exc:
        _log("media_download_failed", reason=str(exc))
        return None, f"{name}：{attachments.MESSAGES['too_large'] if str(exc) == 'too_large' else '没能从微信取到这个文件，请再发一次。'}"
    if media.get("kind") == "image":
        name = wx.picture_name(content)
    try:
        response = await http.post(f"{LOCAL_API}/agent-chat/attachments", files={"file": (name, content)},
                                   headers={"X-Chat-Session": credential}, timeout=httpx.Timeout(120, connect=CONNECT_TIMEOUT))
    except httpx.HTTPError as exc:
        _log("media_upload_failed", error=type(exc).__name__)
        return None, f"{name}：后端暂时连不上，文件没有收到。"
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code == 201 and isinstance(body, dict) and body.get("id"):
        return str(body["id"]), None
    detail = body.get("detail") if isinstance(body, dict) else None
    message = detail.get("message") if isinstance(detail, dict) else None
    return None, f"{name}：{message or '上传失败，请再发一次。'}"


async def fetch_made(http, credential: str, item: dict) -> bytes | None:
    """The bytes of a file the bot made, as the web page downloads it."""
    import httpx
    try:
        response = await http.get(f"{LOCAL_API}/agent-chat/attachments/{item['id']}", headers={"X-Chat-Session": credential},
                                  timeout=httpx.Timeout(60, connect=CONNECT_TIMEOUT))
    except httpx.HTTPError:
        return None
    return response.content if response.status_code == 200 else None


def _lock():
    import fcntl
    path = PROJECT_ROOT / "data" / "wechat-bridge.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _owner_credential() -> str:
    from app.agent_chat_identity import _load_config
    config = _load_config()
    if not config:
        raise SystemExit("no owner credential configured (data/personal-chat-login.json)")
    return config[3]


def _mark_stale(state: dict) -> None:
    """Record when the login went stale, so the outbox sees WeChat as not connected (channels.available) and a
    message with WeChat first does not wait out the sweep.  Cleared by the next good poll."""
    state["stale_since"] = time.time()
    wx.save_state(state)


def _clear_stale(state: dict) -> None:
    state.pop("stale_since", None)  # saved with the cursor at the end of the poll


def _notify_stale(owner: str) -> None:
    """Tell the owner in Telegram that the WeChat login needs a new scan.  Best effort: the log has it either way."""
    try:
        from app import agent_telegram
        from app.agent_bots import ensure_default_bot
        from app.database import SessionLocal
        default = ensure_default_bot(owner)
        with SessionLocal() as db:
            # About WeChat being down: it goes to Telegram whatever the preference says.
            agent_telegram.enqueue(db, owner, str(default.id), STALE_ALERT, source="alert", channels=["telegram"])
            db.commit()
    except Exception as exc:  # noqa: BLE001
        _log("stale_notice_failed", error=type(exc).__name__)


async def _outbox_loop(bridge: Bridge) -> None:
    """The delivery pass every OUTBOX_INTERVAL seconds, on its own task so a long poll cannot hold it up."""
    while True:
        try:
            await bridge.deliver_outbox()
        except Exception as exc:  # noqa: BLE001 - this loop never ends on its own
            try:
                _log("outbox_loop_error", error=type(exc).__name__)
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(OUTBOX_INTERVAL)


def _start_outbox(bridge: Bridge) -> asyncio.Task:
    return asyncio.create_task(_outbox_loop(bridge))


async def _enter_stale(bridge: Bridge, owner: str) -> None:
    """The login is stale: remember it, tell the owner on Telegram, and pause the poll and the outbox together."""
    _log("session_stale", pause_s=STALE_PAUSE_SECONDS)
    _mark_stale(bridge.state)
    await asyncio.to_thread(_notify_stale, owner)
    bridge.paused_until = time.time() + STALE_PAUSE_SECONDS


async def run(dry_run: bool = False) -> int:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    import httpx

    os.chdir(PROJECT_ROOT)
    state = wx.load_state()
    if not state.get("bot_token") or not state.get("owner_user_id"):
        print("WeChat bridge: no login saved.  Run: login  (or import-probe STATE)", file=sys.stderr)
        return 0 if dry_run else 1
    credential = _owner_credential()
    from app.agent_chat_store import owner_hash
    from app import agent_telegram
    owner = owner_hash(credential)
    if dry_run:
        print(f"Bot: {state.get('ilink_bot_id')}  owner id set: yes  context tokens: {len(state.get('context_tokens', {}))}")
        print(f"Local API: {LOCAL_API}")
        return 0
    lock = _lock()
    if lock is None:
        print("WeChat bridge: another bridge is already running (data/wechat-bridge.lock).", file=sys.stderr)
        return 1

    async with httpx.AsyncClient(timeout=httpx.Timeout(60)) as http:
        async def ask(bot_id, text, on_event=None, attachments=None, **card):
            return await ask_agent(http, credential, bot_id, text, on_event, attachments, **card)

        async def take(media):
            return await take_media(http, credential, media)

        async def made_bytes(item):
            return await fetch_made(http, credential, item)

        bridge = Bridge(wx.Ilink(http, state), state, owner=owner, route=agent_telegram.route, ask=ask,
                        save=lambda: wx.save_state(state), take=take, made_bytes=made_bytes)
        failures = 0
        _log("bridge_start", bot=state.get("ilink_bot_id"))
        outbox = _start_outbox(bridge)
        try:
            while True:
                if time.time() < bridge.paused_until:
                    await asyncio.sleep(30)
                    continue
                try:
                    response = await bridge.ilink.get_updates()
                    failures = 0
                except httpx.ReadTimeout:
                    continue
                except Exception as exc:  # noqa: BLE001 - keep polling
                    failures += 1
                    _log("poll_error", error=type(exc).__name__, failures=failures)
                    await asyncio.sleep(30 if failures >= 3 else 2)
                    continue
                status = wx.poll_status(response)
                if status == "stale":
                    await _enter_stale(bridge, owner)
                    continue
                if status == "rejected":
                    _log("poll_rejected", **{k: response.get(k) for k in ("ret", "errcode", "errmsg")})
                    await asyncio.sleep(5)
                    continue
                _clear_stale(state)
                if response.get("get_updates_buf"):
                    state["get_updates_buf"] = response["get_updates_buf"]
                # The cursor is saved before the messages are handled: a crash then loses one message rather than
                # answering it twice.
                for message in response.get("msgs") or []:
                    try:
                        await bridge.handle(message)
                    except Exception as exc:  # noqa: BLE001
                        _log("handle_failed", error=type(exc).__name__)
                wx.save_state(state)
        finally:
            outbox.cancel()


async def do_login() -> int:
    import httpx

    def show(link: str) -> None:
        print(f"QR link (render it as a QR code and scan with the WeChat account to connect): {link}", flush=True)

    async with httpx.AsyncClient() as http:
        state = await wx.login(http, show)
    if not state:
        print("Login failed or timed out.", file=sys.stderr)
        return 1
    wx.save_state(state)
    print(f"Login saved for bot {state.get('ilink_bot_id')}.")
    return 0


def import_probe(path: str) -> int:
    """Reuse the login the probe script saved (token, cursor, owner id, context tokens), so no new scan is needed."""
    probe = json.loads(Path(path).read_text(encoding="utf-8"))
    tokens = {uid: user["context_token"] for uid, user in (probe.get("users") or {}).items() if user.get("context_token")}
    state = wx.new_state(bot_token=probe["bot_token"], baseurl=probe.get("baseurl") or wx.ILINK_BASE,
                         bot_id=str(probe.get("ilink_bot_id") or ""), owner_user_id=str(probe["ilink_user_id"]),
                         cursor=probe.get("get_updates_buf", ""), context_tokens=tokens)
    wx.save_state(state)
    print(f"Imported the login of bot {state['ilink_bot_id']}; {len(tokens)} context token(s).")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["login"]:
        return asyncio.run(do_login())
    if argv[:1] == ["import-probe"] and len(argv) == 2:
        return import_probe(argv[1])
    return asyncio.run(run(dry_run="--dry-run" in argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
