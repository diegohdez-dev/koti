"""The job queue in PostgreSQL (stage 6).

The API only stores the job and answers at once; the worker (app.worker) does the slow part.
If the service restarts, queued jobs are still in the table: nothing is lost.

Idempotency comes from the unique `key`: inserting a job whose key exists does nothing, even
when two notices arrive at the same instant (the database decides, not our code).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import Job
from app.tenant import require_company_id

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=15)  # a "running" job this old belonged to a worker that died


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(session: Session, kind: str, key: str, payload: dict, company_id: int | None = None) -> tuple[Job, bool]:
    """Returns (job, created). A repeated notice returns the existing job, created=False.

    The exception: a job that failed for good is queued again, so the person can retry
    by attaching the PDF again or clicking again.
    """
    new_id = session.execute(
        insert(Job).values(company_id=company_id or require_company_id(), kind=kind, key=key, payload=payload,
                           status="queued", attempts=0)
        .on_conflict_do_nothing(index_elements=["key"]).returning(Job.id)
    ).scalar()
    session.commit()
    if new_id is not None:
        return session.get(Job, new_id), True

    job = session.scalars(select(Job).where(Job.key == key)).one()
    if job.status == "failed":
        job.status, job.attempts, job.error, job.run_after = "queued", 0, None, _now()
        session.commit()
        return job, True
    return job, False


def claim_next(session: Session) -> Job | None:
    """Take the oldest queued job. SKIP LOCKED lets several workers run without taking the same one."""
    job = session.scalars(
        select(Job).where(Job.status == "queued", Job.run_after <= _now())
        .order_by(Job.id).limit(1).with_for_update(skip_locked=True)
    ).first()
    if job:
        job.status, job.attempts = "running", job.attempts + 1
        session.commit()
    return job


def finish(session: Session, job: Job, result: dict) -> None:
    job.status, job.result, job.error = "done", result, None
    session.commit()


def defer(session: Session, job: Job, seconds: int, reason: str) -> None:
    """Not ready yet (for example, a comparison waiting for its PDFs): try later, without counting an attempt."""
    job.status, job.attempts, job.error = "queued", job.attempts - 1, reason
    job.run_after = _now() + timedelta(seconds=seconds)
    session.commit()


def fail(session: Session, job: Job, error: str, retry: bool) -> bool:
    """Returns True if the job will be tried again, False if it failed for good."""
    job.error = error
    if retry and job.attempts < MAX_ATTEMPTS:
        job.status, job.run_after = "queued", _now() + timedelta(seconds=60 * job.attempts)
        session.commit()
        return True
    job.status = "failed"
    session.commit()
    return False


def release_stale(session: Session) -> int:
    """At start-up: jobs left "running" by a worker that stopped go back to the queue."""
    count = session.execute(
        update(Job).where(Job.status == "running", Job.updated_at < _now() - STALE_AFTER)
        .values(status="queued", run_after=_now())
    ).rowcount
    session.commit()
    return count


def find(session: Session, key: str) -> Job | None:
    return session.scalars(select(Job).where(Job.key == key)).first()


def extract_key(db: str, attachment_id: int, checksum: str) -> str:
    # The checksum is part of the key: the same attachment with other content is other work.
    # The database name is too: two companies' Odoos can both have attachment #41.
    return f"extract:{db}:{attachment_id}:{checksum}"
