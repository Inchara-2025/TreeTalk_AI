"""Guardian Trust Score: a 0-100 reliability score built from a guardian's care-task record.

Unlike points/levels (which only ever go up), the trust score rises with verified, on-time
care and falls when tasks are missed, so it reflects how dependable a guardian actually is.

Each task that has reached its due date counts once, with a weight:
  verified proof, on time ........ 1.0
  verified proof, late ........... 0.6
  completed, proof not verified .. 0.4
  overdue, guardian said they were
  unable to complete it .......... 0.2   (honest notice beats silence)
  overdue and untouched .......... 0.0

The score is the weighted average x 100, blended with a neutral prior of 50 worth
PRIOR_TASKS tasks, so a brand-new guardian starts at 50 and one lucky task cannot give 100.
"""
from datetime import datetime, timedelta

GRACE = timedelta(hours=24)   # a task is "on time" / not yet "missed" within 24 h of its due date
PRIOR_TASKS = 3
PRIOR_SCORE = 0.5

TIERS = [
    (85, "Trusted Guardian", "🌳"),
    (65, "Reliable Guardian", "🌿"),
    (40, "Building Trust", "🌱"),
    (0, "Needs Attention", "⚠️"),
]


def _weight(task, now: datetime):
    """Weight for one task, or None if it should not count yet."""
    if task.status == "done":
        on_time = task.completed_at is None or task.completed_at <= task.due_date + GRACE
        if task.verify_status == "verified":
            return 1.0 if on_time else 0.6
        return 0.4
    # pending: only counts once it is overdue beyond the grace period
    if task.due_date + GRACE < now:
        return 0.2 if getattr(task, "unable_to_complete_at", None) else 0.0
    return None


def trust_score(tasks, now: datetime) -> dict:
    counted = on_time = late = unverified = missed = 0
    total = 0.0
    for k in tasks:
        w = _weight(k, now)
        if w is None:
            continue
        counted += 1
        total += w
        if k.status == "done":
            if k.verify_status != "verified":
                unverified += 1
            elif w == 1.0:
                on_time += 1
            else:
                late += 1
        else:
            missed += 1
    score = round(100 * (total + PRIOR_TASKS * PRIOR_SCORE) / (counted + PRIOR_TASKS))
    tier, icon = next((name, ic) for floor, name, ic in TIERS if score >= floor)
    if counted == 0:
        tip = "Complete your first care task with a verified photo to start building your trust score."
    elif missed:
        tip = f"{missed} overdue task{'s' if missed != 1 else ''} lowered your score. Complete them, or tell us if you can't."
    elif late or unverified:
        tip = "Finish tasks on time with a clear, verified photo to raise your score."
    else:
        tip = "Great work. Keep completing tasks on time with verified photos."
    return {
        "score": score, "tier": tier, "icon": icon, "tip": tip,
        "tasks_counted": counted, "on_time": on_time, "late": late,
        "unverified": unverified, "missed": missed,
    }
