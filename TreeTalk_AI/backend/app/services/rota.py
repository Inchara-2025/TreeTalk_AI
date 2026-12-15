"""Watering rota: the tree is watered once every 3rd day (2 days' gap) and its guardians take turns.

With 3 guardians:  day 1 -> guardian 1, day 4 -> guardian 2, day 7 -> guardian 3, day 10 -> guardian 1 ...
With 2 guardians:  day 1 -> guardian 1, day 4 -> guardian 2, day 7 -> guardian 1 ...
With 1 guardian:   every 3rd day -> that guardian.

Turn days sit on a 3-day grid whose day 1 is the day the longest-serving guardian started (India time).
A turn is due from 12:00 am (India time) on its day. Guardians are ordered by when they joined, so
a late completion never moves a guardian's turn, and the next turn is always the next grid day that is theirs.
"""
from datetime import datetime, timedelta
import math

from sqlalchemy.orm import Session

from ..models import Guardian, Tree, TreeTask

IST = timedelta(hours=5, minutes=30)
GAP_DAYS = 3  # one watering every 3rd day
HELPER_MESSAGE = "Accepted a nearby tree-care task request"  # one-off helpers are not part of the rota


def local_midnight(dt: datetime) -> datetime:
    """12:00 am India time on dt's local date, as naive UTC (the form stored in the database)."""
    return (dt + IST).replace(hour=0, minute=0, second=0, microsecond=0) - IST


def day_label(dt: datetime) -> str:
    local = dt + IST
    return f"{local:%a} {local.day} {local:%b}"


def members(db: Session, tree_id: int, now: datetime) -> list[Guardian]:
    rows = (db.query(Guardian).filter(Guardian.tree_id == tree_id, Guardian.adoption_status == "active",
                                      Guardian.end_date > now).all())
    return sorted((g for g in rows if g.message != HELPER_MESSAGE), key=lambda g: (g.start_date, g.id))


def next_turn(db: Session, tree: Tree, guardian: Guardian, now: datetime, after: datetime | None = None) -> datetime:
    """The guardian's next turn: the first grid day (today or later) that is theirs, and later than `after`."""
    team = members(db, tree.id, now)
    ids = [g.id for g in team]
    n, p = (len(team), ids.index(guardian.id)) if guardian.id in ids else (1, 0)
    anchor = local_midnight(team[0].start_date if team else tree.created_at)  # day 1 = first guardian's turn
    k = max(0, math.ceil((local_midnight(now) - anchor) / timedelta(days=GAP_DAYS)))
    while True:
        day = anchor + timedelta(days=GAP_DAYS * k)
        if k % n == p and (after is None or day > after):
            return day
        k += 1


def resync_water(db: Session, tree: Tree, now: datetime) -> None:
    """Re-seat every rota guardian's pending watering turn after the team changes. Caller commits.
    Turns that are already overdue are left alone; they stay overdue until completed."""
    today = local_midnight(now)
    for g in members(db, tree.id, now):
        task = (db.query(TreeTask).filter(TreeTask.guardian_id == g.id, TreeTask.kind == "water", TreeTask.status == "pending")
                .order_by(TreeTask.due_date.asc(), TreeTask.id.asc()).first())
        if task is None or task.due_date < today:
            continue
        task.due_date = next_turn(db, tree, g, now)
