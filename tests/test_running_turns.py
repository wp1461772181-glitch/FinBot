"""scripts/running_turns.py: what the release script waits for (11-29: a release cut a research turn in the middle)."""
import uuid
from datetime import UTC, datetime, timedelta

from app.database import Base, SessionLocal, engine
from app.work import AgentWork
from scripts import running_turns


def test_only_recent_working_chat_turns_count(disposable_database):
    Base.metadata.create_all(engine, tables=[AgentWork.__table__])
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.query(AgentWork).delete()
        for kind, status, age in (("chat_turn", "running", 5), ("chat_turn", "queued", 1), ("chat_turn", "done", 2),
                                  ("chat_turn", "running", 90), ("routine", "running", 3)):
            db.add(AgentWork(kind=kind, ref=str(uuid.uuid4()), owner_hash="o" * 64, status=status, started_at=now - timedelta(minutes=age)))
        db.commit()
    assert len(running_turns.running(now)) == 2          # a done one, one a crash left behind 90 minutes ago, and a routine do not count
    with SessionLocal() as db:
        db.query(AgentWork).delete()
        db.commit()
    assert running_turns.running(now) == []
