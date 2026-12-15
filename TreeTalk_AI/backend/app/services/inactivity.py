"""Inactive-guardian handling: warn a guardian who has stopped caring for a tree, then release the
guardianship so the slot reopens for other adopters (and appears on the Nearby / adoption lists).

Policy (all thresholds can be changed with environment variables):
  1. A guardian is "inactive" when they have a pending task that is overdue by more than
     INACTIVE_WARN_DAYS (default 7).
  2. They are warned and given INACTIVE_GRACE_DAYS (default 3) to complete the overdue tasks.
     Completing them (or having none overdue) clears the warning.
  3. If they are still inactive when the grace period ends, the guardianship is released:
     the adoption ends, their unfinished tasks are cancelled, and a remaining co-guardian is
     promoted to main. Completed work and the missed tasks stay on their record (Trust Score).
"""
import os
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from . import rota
from ..models import Guardian, TaskHelpRequest, TaskSwapRequest, Tree, TreeTask


def _days(name: str, default: float) -> timedelta:
    try:
        return timedelta(days=float(os.getenv(name, default)))
    except ValueError:
        return timedelta(days=default)


def warn_after() -> timedelta:
    return _days("INACTIVE_WARN_DAYS", 7)


def grace_period() -> timedelta:
    return _days("INACTIVE_GRACE_DAYS", 3)


def overdue_tasks(db: Session, guardian: Guardian, now: datetime) -> list:
    """Pending tasks of this guardian that are overdue by more than the warning threshold."""
    cutoff = now - warn_after()
    return (db.query(TreeTask)
            .filter(TreeTask.guardian_id == guardian.id, TreeTask.status == "pending", TreeTask.due_date <= cutoff)
            .order_by(TreeTask.due_date.asc()).all())


def inactivity_status(db: Session, guardian: Guardian, now: datetime) -> dict | None:
    """Warning details for the guardian's dashboard, or None when they are in good standing."""
    if guardian.adoption_status != "active" or guardian.end_date <= now:
        return None
    late = overdue_tasks(db, guardian, now)
    if not late:
        return None
    warned = guardian.inactive_warned_at
    release_at = (warned if warned else now) + grace_period()
    return {
        "overdue_count": len(late),
        "oldest_due": late[0].due_date.isoformat(),
        "warned_at": warned.isoformat() if warned else None,
        "release_at": release_at.isoformat(),
        "grace_days": grace_period().total_seconds() / 86400,
    }


def release_guardian(db: Session, guardian: Guardian, now: datetime) -> None:
    """End an inactive guardianship and reopen its slot. Caller commits."""
    tree = db.get(Tree, guardian.tree_id)
    was_main = guardian.role == "main"
    guardian.adoption_status = "released"
    guardian.release_reason = "inactive"
    guardian.completion_ai_status = "skipped"  # no thank-you letter/video for a released guardianship
    guardian.completed_at = now
    guardian.end_date = max(now, guardian.start_date + timedelta(seconds=1))
    guardian.inactive_warned_at = guardian.inactive_warned_at or now

    task_ids = []
    for k in db.query(TreeTask).filter(TreeTask.guardian_id == guardian.id, TreeTask.status == "pending").all():
        k.status = "cancelled"
        task_ids.append(k.id)
    if task_ids:
        for r in db.query(TaskSwapRequest).filter(TaskSwapRequest.status == "pending").filter(
                (TaskSwapRequest.requester_guardian_id == guardian.id) | (TaskSwapRequest.target_guardian_id == guardian.id)).all():
            r.status, r.responded_at = "cancelled", now
        for r in db.query(TaskHelpRequest).filter(TaskHelpRequest.status == "pending",
                                                  TaskHelpRequest.requester_guardian_id == guardian.id).all():
            r.status, r.responded_at = "cancelled", now

    if was_main and tree is not None:
        # The longest-serving remaining active co-guardian takes over as main.
        rest = sorted((g for g in tree.guardians if g.id != guardian.id and g.end_date > now
                       and g.adoption_status == "active"), key=lambda g: (g.start_date, g.id))
        if rest:
            rest[0].role = "main"
        guardian.role = "co"
    if tree is not None:
        db.flush()
        rota.resync_water(db, tree, now)  # the remaining guardians share the turns


def run_inactivity_check(db: Session, now: datetime) -> dict:
    """Warn newly inactive guardians and release those whose grace period has ended."""
    warned = released = cleared = 0
    active = (db.query(Guardian).join(Tree, Tree.id == Guardian.tree_id)
              .filter(Guardian.adoption_status == "active", Guardian.end_date > now, Tree.cut_reported_at.is_(None)).all())
    for g in active:
        late = overdue_tasks(db, g, now)
        if not late:
            if g.inactive_warned_at is not None:
                g.inactive_warned_at = None  # caught up: warning withdrawn
                cleared += 1
            continue
        if g.inactive_warned_at is None:
            g.inactive_warned_at = now
            warned += 1
        elif now >= g.inactive_warned_at + grace_period():
            release_guardian(db, g, now)
            released += 1
    db.commit()
    return {"warned": warned, "released": released, "cleared": cleared}
