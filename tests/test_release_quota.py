"""A model that cannot be used at all (no credit, rejected key, no access) must stop release_figures from calling it,
instead of retrying the same releases every cycle.  Covers: Anthropic's "credit balance is too low" 400 as its own code,
the batch stop, the model-wide cooldown (growing, one probe, reset on success or on another model), its survival over a
restart through the model_calls ledger, and that ordinary per-release failures behave as before.

Nothing here touches the network or the app's database: the Anthropic SDK is real over an httpx2 MockTransport, the
releases and the store are stubs, and the ledger is a throwaway in-memory SQLite holding only the model_calls table.
"""
import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.agent_chat_provider as provider
import app.anthropic_native as native
import app.database as database
from app import earnings_reader as reader
from app import model_usage, release_figures
from app.agent_chat_models import ModelCall

KEY = "sk-ant-api03-QUOTATEST-0123456789abcdefghijklmnopqrstuvwxyz"
BALANCE = "provider_insufficient_balance"
PHRASE = "Your credit balance is too low to access the Anthropic API."
PROVIDER_TEXT = "Please go to Plans & Billing to upgrade or purchase credits. org-MARKER-7731"
NOT_A_RELEASE = json.dumps({"is_earnings_release": False})
HOUR = 3600.0
REAL_LEDGER = release_figures._ledger_faults

MODEL_A = {"provider": "anthropic", "model": "claude-haiku-5-5", "name": "haiku", "api_key": KEY}
MODEL_B = {"provider": "openai", "model": "gpt-other", "name": "gpt", "api_key": "sk-other-key-000"}


def fault(code=BALANCE, status=400):
    return provider.ProviderFailure(code, stage="classification", provider_status=status)


def candidate(n):
    return {"id": f"id-{n}", "symbol": f"S{n}", "accession_number": f"0000000000-26-00000{n}", "filed_at": date(2026, 11, 17),
            "content_source_url": ""}


# --- harness --------------------------------------------------------------------------------------------------------

@pytest.fixture
def env(monkeypatch):
    """Three unread releases, a controllable clock, a recording store, and no ledger.  The model is not stubbed here."""
    monkeypatch.delenv("FINBOT_RELEASE_FIGURES", raising=False)
    release_figures._FAILED.clear()
    state = {"key": None, "failures": 0, "until": 0.0}
    release_figures._MODEL.update(state)
    native._CAPS.clear()
    world = SimpleNamespace(now=1_000_000.0, candidates=[candidate(1), candidate(2), candidate(3)], stored=[], rows=[], calls=[],
                            behaviour=lambda model: NOT_A_RELEASE)
    monkeypatch.setattr(release_figures, "_clock", lambda: world.now)
    monkeypatch.setattr(release_figures, "find_candidates", lambda symbol=None: list(world.candidates))
    monkeypatch.setattr(release_figures, "_text_of", lambda row_id: "text")
    monkeypatch.setattr(release_figures, "_store", lambda row_id, figures: world.stored.append((row_id, figures)) or True)
    monkeypatch.setattr(release_figures, "_ledger_faults", lambda model: None)
    monkeypatch.setattr(model_usage, "_submit", world.rows.append)    # what the ledger would be given; never written
    yield world
    release_figures._MODEL.update(state)
    release_figures._FAILED.clear()
    native._CAPS.clear()


@pytest.fixture
def scripted(env, monkeypatch):
    """The model call is ``env.behaviour(model)``: a reply string, or an exception to raise."""
    async def call(model, system, user):
        env.calls.append(model["model"])
        result = env.behaviour(model)
        if isinstance(result, BaseException):
            raise result
        return result
    monkeypatch.setattr(reader, "_call_model", call)
    return env


def run(env, model=MODEL_A):
    return release_figures.run_once(model=model)


def restart():
    release_figures._MODEL.update({"key": None, "failures": 0, "until": 0.0})


def serve(monkeypatch, make_reply):
    posts = []

    def handler(request):
        if request.url.path.startswith("/v1/models/"):
            return httpx2.Response(404, json={"type": "error", "error": {"type": "not_found_error", "message": "x"}})
        posts.append(request)
        return make_reply()
    monkeypatch.setattr(native, "_http_client", lambda: anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)))
    return posts


def reply_400(message):
    return lambda: httpx2.Response(400, headers={"request-id": "req_q"}, json={"type": "error", "error": {"type": "invalid_request_error", "message": message}})


def decide():
    return asyncio.run(provider.decision_request("anthropic", "claude-haiku-5-5", KEY, [{"role": "user", "content": "hi"}], [], None, None))


# --- the Anthropic 400 --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("message", [PHRASE, PHRASE.upper(), PHRASE.lower(), f"{PHRASE} {PROVIDER_TEXT}",
                                     "Your credit  balance is too low\nto access the Anthropic API."])
def test_the_credit_balance_400_is_its_own_code(monkeypatch, message):
    posts = serve(monkeypatch, reply_400(message))
    with pytest.raises(HTTPException) as error:
        decide()
    assert error.value.detail == BALANCE and error.value.status_code == 502
    assert error.value.provider_status == 400 and error.value.retryable is False and error.value.request_id == "req_q"
    assert len(posts) == 1                                   # the SDK did not retry it either


@pytest.mark.parametrize("message", ["max_tokens: 999999 > 128000, which is the maximum allowed number of output tokens",
                                     "messages: text content blocks must be non-empty",
                                     "Your credit is fine; the balance of the request is too low",
                                     "credit balance"])
def test_every_other_400_keeps_its_code(monkeypatch, message):
    serve(monkeypatch, reply_400(message))
    with pytest.raises(HTTPException) as error:
        decide()
    assert error.value.detail == "provider_model_unavailable_or_invalid_request"


def test_the_workspace_and_protocol_400s_are_untouched(monkeypatch):
    serve(monkeypatch, reply_400("this request must include the anthropic-workspace-id header"))
    with pytest.raises(HTTPException) as error:
        decide()
    assert error.value.detail == "provider_workspace_required"
    serve(monkeypatch, reply_400("thinking block is bound to a different conversation"))
    with pytest.raises(HTTPException) as error:
        decide()
    assert error.value.detail == "provider_protocol_incompatible"


@pytest.mark.parametrize("status,code", [(401, "provider_invalid_key"), (403, "provider_model_access_denied"), (404, "provider_model_unavailable_or_invalid_request"),
                                         (429, "provider_rate_or_quota_error"), (500, "provider_error")])
def test_the_phrase_on_any_other_status_is_not_a_balance_fault(monkeypatch, status, code):
    serve(monkeypatch, lambda: httpx2.Response(status, json={"type": "error", "error": {"type": "e", "message": PHRASE}}))
    with pytest.raises(HTTPException) as error:
        decide()
    assert error.value.detail == code


def test_the_user_never_gets_the_providers_text_or_the_key(monkeypatch):
    serve(monkeypatch, reply_400(f"{PHRASE} {PROVIDER_TEXT}"))
    with pytest.raises(HTTPException) as error:
        decide()
    shown = " ".join([repr(error.value), str(error.value.detail), str(error.value), repr(vars(error.value))])
    assert "MARKER" not in shown and "Billing" not in shown and KEY not in shown and "credit balance" not in shown


# --- the original symptom -------------------------------------------------------------------------------------------

def test_the_original_symptom_one_call_then_silence(env, monkeypatch, caplog):
    """release_figures -> earnings_reader -> Anthropic native answering 400 "credit balance too low": one call for three
    releases, nothing stored or marked, the ledger row says why, and the next cycles make no call at all."""
    posts = serve(monkeypatch, reply_400(f"{PHRASE} {PROVIDER_TEXT}"))
    caplog.set_level(logging.DEBUG)

    first = run(env)

    assert len(posts) == 1                                                    # not one per release
    assert first == {"candidates": 3, "written": 0, "no_figures": 0, "failed": 1, "provider_blocked": BALANCE}
    assert env.stored == [] and release_figures._FAILED == {}                  # unset and unmarked: read once the model works
    ledger = [row for row in env.rows if row["provider"] == "anthropic"]
    assert len(ledger) == 1 and ledger[0]["job"] == "release-figures" and ledger[0]["purpose"] == "earnings"
    assert ledger[0]["ok"] is False and ledger[0]["error"] == BALANCE and ledger[0]["catalog_name"] == "haiku"

    for minutes in (10, 30, 59):                                              # the cycles that used to call again
        env.now = 1_000_000.0 + minutes * 60
        again = run(env)
        assert again == {"candidates": 3, "written": 0, "no_figures": 0, "failed": 0, "provider_blocked": "cooldown"}
    assert len(posts) == 1

    visible = caplog.text + repr(first) + repr(env.rows)
    assert BALANCE in caplog.text                                               # a safe reason is logged
    for secret in (KEY, "MARKER", "Billing", "credit balance"):
        assert secret not in visible


# --- the cooldown ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", sorted(release_figures.PROVIDER_FAULTS))
def test_every_provider_level_fault_stops_the_batch(scripted, code):
    scripted.behaviour = lambda model: fault(code)
    stats = run(scripted)
    assert scripted.calls == ["claude-haiku-5-5"] and stats["provider_blocked"] == code and stats["failed"] == 1
    assert scripted.stored == [] and release_figures._FAILED == {}


def test_new_candidates_do_not_get_through_a_cooling_model(scripted):
    scripted.behaviour = lambda model: fault()
    run(scripted)
    scripted.now += 30 * 60
    scripted.candidates += [candidate(4), candidate(5)]                         # releases that appeared meanwhile
    assert run(scripted)["provider_blocked"] == "cooldown"
    scripted.now += 29 * 60
    scripted.candidates += [candidate(6)]
    assert run(scripted)["provider_blocked"] == "cooldown" and len(scripted.calls) == 1


def test_a_day_of_ten_minute_cycles_makes_a_handful_of_probes_not_144(scripted):
    scripted.behaviour = lambda model: fault()
    start, times = scripted.now, []
    for cycle in range(24 * 6):
        scripted.now = start + cycle * 600
        before = len(scripted.calls)
        run(scripted)
        if len(scripted.calls) > before:
            assert len(scripted.calls) == before + 1                            # a probe is one call, however many candidates wait
            times.append(scripted.now)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert 2 <= len(times) <= 8
    assert gaps == sorted(gaps) and gaps[0] >= release_figures.MODEL_BACKOFF_SECONDS      # exponential, never shorter than before
    assert gaps[-1] == release_figures.MODEL_BACKOFF_MAX_SECONDS                          # up to hours, then flat


def test_the_cooldown_doubles_up_to_its_cap():
    cooldowns = [release_figures._cooldown(n) for n in range(1, 8)]
    assert cooldowns[:3] == [HOUR, 2 * HOUR, 4 * HOUR]
    assert max(cooldowns) == release_figures.MODEL_BACKOFF_MAX_SECONDS and cooldowns == sorted(cooldowns)
    assert release_figures._cooldown(10_000) == release_figures.MODEL_BACKOFF_MAX_SECONDS


def test_another_model_is_called_at_once_and_does_not_inherit_the_cooldown(scripted):
    scripted.behaviour = lambda model: fault() if model is MODEL_A else NOT_A_RELEASE
    run(scripted)
    scripted.now += 60
    assert run(scripted)["provider_blocked"] == "cooldown"
    other = run(scripted, MODEL_B)                                              # the operator switched the earnings role
    assert other == {"candidates": 3, "written": 0, "no_figures": 3, "failed": 0}
    assert scripted.calls == ["claude-haiku-5-5"] + ["gpt-other"] * 3
    assert len(scripted.stored) == 3


@pytest.mark.parametrize("changed", [{"model": "claude-sonnet-5-5"}, {"name": "sonnet"}, {"api_key": "sk-ant-api03-NEWKEY-aaaa"},
                                     {"base_url": "https://proxy.example/v1"}, {"provider": "custom"}])
def test_any_change_to_the_model_resets_the_cooldown(scripted, changed):
    scripted.behaviour = lambda model: fault("provider_invalid_key") if model is MODEL_A else NOT_A_RELEASE
    run(scripted)
    assert run(scripted)["provider_blocked"] == "cooldown"
    stats = run(scripted, {**MODEL_A, **changed})
    assert "provider_blocked" not in stats and stats["no_figures"] == 3


def test_a_failure_of_a_new_model_starts_its_own_count(scripted):
    scripted.behaviour = lambda model: fault()
    for _ in range(3):                                                          # model A: 1 h, 2 h, 4 h
        run(scripted)
        scripted.now += 4 * HOUR + 1
    assert release_figures._MODEL["failures"] == 3
    run(scripted, MODEL_B)
    assert release_figures._MODEL["failures"] == 1
    assert release_figures._MODEL["until"] - scripted.now == release_figures.MODEL_BACKOFF_SECONDS


def test_after_the_cooldown_one_probe_decides_and_success_clears_everything(scripted):
    broken = [True]
    scripted.behaviour = lambda model: fault() if broken[0] else NOT_A_RELEASE
    run(scripted)
    scripted.now += release_figures.MODEL_BACKOFF_SECONDS - 1
    assert run(scripted)["provider_blocked"] == "cooldown"

    scripted.now += 1
    run(scripted)                                                               # the probe fails: longer cooldown
    assert len(scripted.calls) == 2 and release_figures._MODEL["until"] - scripted.now == 2 * HOUR

    broken[0] = False                                                           # credit is back
    scripted.now += 2 * HOUR
    stats = run(scripted)
    assert stats == {"candidates": 3, "written": 0, "no_figures": 3, "failed": 0}      # the probe succeeded and the batch went on
    assert len(scripted.stored) == 3 and release_figures._MODEL["failures"] == 0

    broken[0] = True                                                            # a new outage starts from the first step again
    scripted.calls.clear()
    run(scripted)
    assert release_figures._MODEL["failures"] == 1 and release_figures._MODEL["until"] - scripted.now == HOUR


def test_nothing_is_lost_the_same_releases_are_read_when_the_model_works(scripted):
    broken = [True]
    scripted.behaviour = lambda model: fault() if broken[0] else NOT_A_RELEASE
    run(scripted)
    assert scripted.stored == []
    broken[0] = False
    scripted.now += HOUR
    run(scripted)
    assert [row_id for row_id, _ in scripted.stored] == ["id-1", "id-2", "id-3"]


# --- everything that is not a provider fault is as before -----------------------------------------------------------

@pytest.mark.parametrize("failure", [RuntimeError("boom"), TimeoutError(), fault("provider_timeout"), fault("provider_error", 500),
                                     fault("provider_rate_or_quota_error", 429), fault("provider_network_error"),
                                     fault("provider_model_unavailable_or_invalid_request")])
def test_an_ordinary_failure_is_per_release_and_the_batch_goes_on(scripted, failure):
    scripted.behaviour = lambda model: failure
    stats = run(scripted)
    assert stats == {"candidates": 3, "written": 0, "no_figures": 0, "failed": 3} and len(scripted.calls) == 3
    assert sorted(release_figures._FAILED) == sorted(c["accession_number"] for c in scripted.candidates)
    assert release_figures._MODEL["failures"] == 0 and release_figures._model_wait(MODEL_A) == 0
    scripted.now += 60                                                          # per accession, not per model
    scripted.candidates.append(candidate(4))
    assert run(scripted) == {"candidates": 1, "written": 0, "no_figures": 0, "failed": 1} and len(scripted.calls) == 4
    scripted.now += release_figures.BACKOFF_SECONDS
    assert run(scripted)["candidates"] == 4


def test_a_reply_that_is_not_json_is_not_a_provider_fault(scripted):
    scripted.behaviour = lambda model: "I cannot do that"
    assert run(scripted)["failed"] == 3 and len(scripted.calls) == 3


def test_a_fault_code_in_the_text_of_an_ordinary_error_is_not_a_fault(scripted):
    scripted.behaviour = lambda model: RuntimeError(BALANCE)
    stats = run(scripted)
    assert stats["failed"] == 3 and "provider_blocked" not in stats


def test_provider_fault_reads_only_the_cause_of_a_release_model_error(scripted):
    def wrapped(cause):
        try:
            try:
                raise cause
            except Exception as exc:
                raise release_figures.ReleaseModelError("model call failed") from exc
        except release_figures.ReleaseModelError as error:
            return error
    assert release_figures.provider_fault(wrapped(fault())) == BALANCE
    assert release_figures.provider_fault(wrapped(fault("provider_invalid_key", 401))) == "provider_invalid_key"
    assert release_figures.provider_fault(wrapped(fault("provider_error", 500))) is None
    assert release_figures.provider_fault(wrapped(RuntimeError("x"))) is None
    assert release_figures.provider_fault(release_figures.ReleaseModelError("model reply was not a JSON object")) is None
    assert release_figures.provider_fault(fault()) is None                      # not wrapped: the caller's own error


def test_a_clean_pass_has_the_same_stats_as_before(scripted):
    assert run(scripted) == {"candidates": 3, "written": 0, "no_figures": 3, "failed": 0}
    scripted.candidates.clear()
    assert run(scripted) == {"candidates": 0, "written": 0, "no_figures": 0, "failed": 0}


def test_the_switch_still_turns_the_pass_off(scripted, monkeypatch):
    monkeypatch.setenv("FINBOT_RELEASE_FIGURES", "off")
    assert run(scripted) == {"candidates": 0, "written": 0, "no_figures": 0, "failed": 0} and scripted.calls == []


# --- surviving a restart: the model_calls ledger --------------------------------------------------------------------

NOW = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)


@pytest.fixture
def ledger(env, monkeypatch):
    """A real query over a throwaway SQLite holding only model_calls."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    ModelCall.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(release_figures, "_ledger_faults", REAL_LEDGER)
    monkeypatch.setattr(release_figures, "_now", lambda: NOW)
    counter = iter(range(1, 1000))

    def add(minutes_ago, *, ok=False, error=BALANCE, job="release-figures", provider="anthropic", model="claude-haiku-5-5", catalog="haiku"):
        with factory() as db:
            db.add(ModelCall(id=next(counter), created_at=NOW - timedelta(minutes=minutes_ago), purpose="earnings", provider=provider,
                             model=model, catalog_name=catalog, job=job, ok=ok, error=None if ok else error))
            db.commit()
    return SimpleNamespace(add=add, factory=factory, engine=engine)


def test_a_restart_finds_the_cooldown_in_the_ledger(scripted, ledger):
    ledger.add(20)
    ledger.add(10)                                                              # two faults in a row: the cooldown is 2 h, 10 min gone
    restart()
    scripted.behaviour = lambda model: fault()
    assert run(scripted)["provider_blocked"] == "cooldown" and scripted.calls == []

    scripted.now += 2 * HOUR - 10 * 60 - 1
    assert run(scripted)["provider_blocked"] == "cooldown" and scripted.calls == []
    scripted.now += 1
    run(scripted)                                                               # one probe; it counts on from the ledger's two faults
    assert len(scripted.calls) == 1 and release_figures._MODEL["failures"] == 3
    assert release_figures._MODEL["until"] - scripted.now == 4 * HOUR


def test_a_restart_after_the_cooldown_goes_straight_to_a_probe_that_can_clear_it(scripted, ledger):
    ledger.add(5 * 60)
    restart()
    stats = run(scripted)
    assert stats == {"candidates": 3, "written": 0, "no_figures": 3, "failed": 0} and release_figures._MODEL["failures"] == 0


@pytest.mark.parametrize("rows", [
    [dict(minutes_ago=5, model="claude-sonnet-5-5")],                           # another model
    [dict(minutes_ago=5, catalog="sonnet")],                                    # another catalog entry
    [dict(minutes_ago=5, catalog=None)],                                        # the same model called outside a catalog entry
    [dict(minutes_ago=5, provider="openai")],
    [dict(minutes_ago=5, job=None)],                                            # the same model, another job (and the rows from before this fix)
    [dict(minutes_ago=5, job="chat")],
    [dict(minutes_ago=5, error="provider_timeout")],                            # not a provider fault
    [dict(minutes_ago=5, error="provider_error")],
    [dict(minutes_ago=1, ok=True), dict(minutes_ago=5)],                        # a success since
    [dict(minutes_ago=1, error="provider_timeout"), dict(minutes_ago=5)],       # an ordinary failure since
])
def test_the_ledger_never_lends_another_models_or_jobs_faults(scripted, ledger, rows):
    for row in rows:
        ledger.add(**row)
    restart()
    assert run(scripted)["failed"] == 0 and len(scripted.calls) == 3


def test_a_new_model_after_a_restart_does_not_see_the_old_models_faults(scripted, ledger):
    ledger.add(5)
    restart()
    assert run(scripted)["provider_blocked"] == "cooldown"
    assert run(scripted, MODEL_B)["no_figures"] == 3


def test_a_ledger_without_its_table_is_no_obstacle(scripted, ledger):
    ModelCall.__table__.drop(ledger.engine)
    restart()
    assert run(scripted)["no_figures"] == 3
    scripted.behaviour = lambda model: fault()
    scripted.now += 1
    scripted.calls.clear()
    release_figures._MODEL.update({"failures": 0, "until": 0.0})
    assert run(scripted)["provider_blocked"] == BALANCE and run(scripted)["provider_blocked"] == "cooldown"   # memory alone still holds


def test_an_unreachable_database_is_no_obstacle(scripted, monkeypatch):
    def down():
        raise RuntimeError("no database")
    monkeypatch.setattr(release_figures, "_ledger_faults", REAL_LEDGER)
    monkeypatch.setattr(database, "SessionLocal", down)
    assert run(scripted)["no_figures"] == 3


def test_the_calls_carry_the_job_the_ledger_is_read_by(scripted):
    seen = []
    scripted.behaviour = lambda model: seen.append((model_usage._TAGS.get() or {}).copy()) or NOT_A_RELEASE
    run(scripted)
    assert seen and all(tags.get("job") == release_figures.JOB == "release-figures" and tags.get("purpose") == "earnings" for tags in seen)
