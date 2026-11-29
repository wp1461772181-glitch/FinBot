"""How many chat turns are working right now (agent_work rows running or queued, started in the last hour): the release script asks
this before it restarts the API, so a release does not cut a turn in the middle (11-29: one did, a 14-minute research turn lost).

    python -m scripts.running_turns        # prints the count, then one line per turn (its start, Beijing time); reads only
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

RECENT = timedelta(hours=1)        # older rows are ones a crash left behind (``work.sweep_interrupted`` ends them)


def running(now: datetime | None = None) -> list[datetime]:
    from app.database import SessionLocal
    from app.work import QUEUED, RUNNING, AgentWork as Work
    now = now or datetime.now(UTC)
    with SessionLocal() as db:
        return list(db.scalars(select(Work.started_at).where(Work.kind == "chat_turn", Work.status.in_((RUNNING, QUEUED)),
                                                             Work.started_at >= now - RECENT).order_by(Work.started_at)))


def main() -> int:
    found = running()
    print(len(found))
    for at in found:
        print(f"  started {at.astimezone(ZoneInfo('Asia/Shanghai')):%H:%M:%S}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
