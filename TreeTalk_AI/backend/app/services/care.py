"""Care plans for adopted trees (Phase 3).

Design rule: tasks come from a fixed, general care plan plus facts we actually
have. They are phrased as things to *check*, never as claims about what this
particular tree needs. We do not diagnose disease or health from the plan.
"""
from datetime import datetime, timedelta
from typing import Optional

# Every task is completed by uploading a photograph as proof (needs_photo).
CARE_PLAN = [
    {
        "kind": "water",
        "title": "Water the tree",
        "description": "Feel the soil around the base. Water only if it is dry; skip it if the soil is already moist or the weather has been rainy.",
        "every_days": 7,
        "needs_photo": True,
    },
    {
        "kind": "photo",
        "title": "Upload a recent photograph",
        "description": "Take a clear photo of the whole tree so its condition can be tracked over time.",
        "every_days": 30,
        "needs_photo": True,
    },
    {
        "kind": "branches",
        "title": "Check for damaged branches",
        "description": "Look for broken, hanging or cracked branches. Record what you see; keep clear of anything that could fall.",
        "every_days": 30,
        "needs_photo": True,
    },
    {
        "kind": "disease",
        "title": "Inspect visible signs of disease",
        "description": "Look at leaves and bark for spots, discolouration, oozing or unusual growth. Note only what is visible; this is an observation, not a diagnosis.",
        "every_days": 30,
        "needs_photo": True,
    },
]

PLAN_BY_KIND = {p["kind"]: p for p in CARE_PLAN}
PLAN_LABEL = "General care plan: the same checklist for every tree, not tailored to this tree's actual condition."


def initial_tasks(now: datetime, guardian_end: datetime) -> list[dict]:
    """All tasks are due at the start of a guardianship."""
    if guardian_end <= now:
        return []
    return [
        {"kind": p["kind"], "title": p["title"], "description": p["description"], "due_date": now}
        for p in CARE_PLAN
    ]


def next_occurrence(kind: str, completed_at: datetime, guardian_end: datetime) -> Optional[dict]:
    """The follow-up task after one is completed, or None if the guardianship ends first."""
    plan = PLAN_BY_KIND.get(kind)
    if not plan:
        return None
    due = completed_at + timedelta(days=plan["every_days"])
    if due >= guardian_end:
        return None
    return {"kind": kind, "title": plan["title"], "description": plan["description"], "due_date": due}


def needs_photo(kind: str) -> bool:
    """Every care task is completed with a photograph as proof."""
    return kind in PLAN_BY_KIND


def period_text(g, tree=None) -> str:
    """Human text for how long an adoption lasted (shortened when the tree was reported cut)."""
    if tree is not None and getattr(tree, "cut_reported_at", None):
        days = max((g.end_date - g.start_date).days, 0)
        return f"{days} day(s); the adoption ended early because the tree was cut"
    if getattr(g, "duration_minutes", None):
        return f"{g.duration_minutes} minute(s)"
    months = g.duration_months or 0
    return f"{months} month(s)"


def cut_note(tree) -> str:
    """One factual sentence added to completion documents when the tree was cut down."""
    when = getattr(tree, "cut_reported_at", None)
    if not when:
        return ""
    return (f"This tree was reported cut on {when:%d %B %Y}, so every guardianship ended on that date. "
            "The care you gave while it stood is remembered, and the record of its life stays in TreeTalk AI.")
