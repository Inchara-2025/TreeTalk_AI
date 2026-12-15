"""Proof-of-care verification (Phase 3).

A care photo is only accepted when it passes four independent checks:

1. WHEN   - the photo was taken recently and after the task became due
            (EXIF capture time, falling back to the file's last-modified time).
2. WHERE  - the photo's GPS (EXIF, and the phone's position at upload) is near the tree.
3. REUSE  - the photo is not a copy of one already used as proof for any tree.
4. WHAT   - an AI vision check compares it with the tree's reference photo(s) and
            looks for evidence of the task (for watering: water, hose/can, wet soil).

Settings (all optional, in .env):
  PROOF_MAX_AGE_HOURS   default 24   photo may not be older than this
  PROOF_MAX_DISTANCE_M  default 150  max distance between photo GPS and the tree
  PROOF_REQUIRE_DATE    default 1    reject photos whose capture time cannot be determined
  PROOF_STRICT_AI       default 0    1 = reject if the AI check cannot run (no key / outage)
"""
import io
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

from .identify import _parse_json, _to_jpeg_b64
from .llm import LLMError, ai_enabled, vision_json
from .similarity import dhash_hex, hamming, haversine_m


class ProofRejected(Exception):
    """The message is safe to show to the guardian."""


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def _env_flag(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


REUSE_HASH_DISTANCE = 6  # dhash Hamming distance at or below this = "same picture"


# ---------- 1 & 2: metadata ----------
def _gps_deg(vals, ref):
    try:
        d, m, s = (float(v) for v in vals)
    except Exception:
        return None
    deg = d + m / 60 + s / 3600
    return -deg if str(ref).upper() in ("S", "W") else deg


def read_exif(data: bytes) -> dict:
    """Capture time (naive, camera-local), its UTC offset in minutes if recorded, and GPS."""
    out = {"taken_local": None, "offset_min": None, "lat": None, "lng": None}
    try:
        ex = Image.open(io.BytesIO(data)).getexif()
        sub = ex.get_ifd(0x8769)
        raw = sub.get(36867) or sub.get(36868) or ex.get(306)  # DateTimeOriginal / Digitized / DateTime
        if raw:
            out["taken_local"] = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
        off = sub.get(36880)  # OffsetTimeOriginal, e.g. "+05:30"
        m = re.match(r"^([+-])(\d{2}):(\d{2})$", str(off or ""))
        if m:
            out["offset_min"] = (1 if m.group(1) == "+" else -1) * (int(m.group(2)) * 60 + int(m.group(3)))
        gps = ex.get_ifd(0x8825)
        if gps.get(2) and gps.get(4):
            out["lat"] = _gps_deg(gps[2], gps.get(1, "N"))
            out["lng"] = _gps_deg(gps[4], gps.get(3, "E"))
    except Exception:
        pass
    return out


def capture_time(exif: dict, tz_offset_min: int, file_ts_ms: Optional[int]):
    """Returns (naive UTC datetime or None, source label)."""
    if exif["taken_local"]:
        # JS getTimezoneOffset() is "UTC minus local", so UTC = local + that offset.
        if exif["offset_min"] is not None:
            return exif["taken_local"] - timedelta(minutes=exif["offset_min"]), "camera"
        return exif["taken_local"] + timedelta(minutes=tz_offset_min), "camera"
    if file_ts_ms and file_ts_ms > 0:
        try:
            return datetime.fromtimestamp(file_ts_ms / 1000, tz=timezone.utc).replace(tzinfo=None), "file"
        except (OverflowError, OSError, ValueError):
            pass
    return None, "unknown"


def check_when(taken_at, source, now, due_date):
    max_age = timedelta(hours=_env_float("PROOF_MAX_AGE_HOURS", 24))
    if taken_at is None:
        if _env_flag("PROOF_REQUIRE_DATE", 1):
            raise ProofRejected(
                "We couldn't tell when this photo was taken. Please take the photo now with your camera "
                "(not a screenshot or a forwarded copy) and upload it straight away."
            )
        return
    if taken_at > now + timedelta(minutes=10):
        raise ProofRejected("This photo's date is in the future. Please check your phone's date and time.")
    if now - taken_at > max_age:
        raise ProofRejected(
            f"This photo was taken on {taken_at:%d %b %Y}, which is too long ago. "
            f"Please upload a photo taken within the last {int(max_age.total_seconds() // 3600)} hours."
        )
    if taken_at < due_date - timedelta(minutes=30):
        raise ProofRejected(
            f"This photo was taken on {taken_at:%d %b %Y, %H:%M}, before this task became due "
            f"({due_date:%d %b %Y}). Please take a fresh photo."
        )


def check_where(tree, exif, client_lat, client_lng, client_acc=None):
    """Returns a short note. Rejects only when a position is known and far from the tree."""
    limit = _env_float("PROOF_MAX_DISTANCE_M", 150)
    notes = []
    for label, lat, lng in (("photo", exif["lat"], exif["lng"]), ("phone", client_lat, client_lng)):
        if lat is None or lng is None:
            continue
        # A rough phone position (desktop / IP-based, e.g. +-100 km) says nothing about the tree: ignore it.
        if label == "phone" and (client_acc is None or client_acc > limit * 2):
            continue
        d = haversine_m(lat, lng, tree.latitude, tree.longitude)
        if d > limit:
            raise ProofRejected(
                f"The {label} location is about {int(d)} m from this tree. "
                f"Please take the photo next to the tree (within {int(limit)} m)."
            )
        notes.append(label)
    return notes


# ---------- 3: reuse ----------
def check_reuse(db, photo_hash: str):
    from ..models import TreeTask

    rows = db.query(TreeTask.proof_hash, TreeTask.completed_at).filter(
        TreeTask.proof_hash.isnot(None), TreeTask.status == "done"
    ).all()
    for h, done_at in rows:
        if h and hamming(photo_hash, h) <= REUSE_HASH_DISTANCE:
            when = f" on {done_at:%d %b %Y}" if done_at else ""
            raise ProofRejected(f"This photo has already been used as proof{when}. Please take a new photo.")


# ---------- 4: AI ----------
SYSTEM = (
    "You check proof photos for a tree-care app. Judge only what is visible. "
    "Be strict about whether the photo shows the SAME physical tree as the reference photos, "
    "but do not guess: say 'unsure' when the evidence is weak. Reply with ONE JSON object only."
)

EVIDENCE = {
    "water": "Is the tree being watered or just watered? Look for water being poured, a hose, can or bucket, a wet or dark patch of soil around the base, or water pooled in a basin.",
    "photo": "Is the whole tree visible?",
    "branches": "Are the tree's branches or crown clearly visible so damage could be judged?",
    "disease": "Are leaves or bark visible close enough to see their condition?",
}

PROMPT = """The first {n_ref} image(s) are REFERENCE photos of one registered tree ({name}, {sci}), taken earlier.
The LAST image is the PROOF photo a guardian just submitted for the task: "{title}".

Return JSON with exactly these keys:
- "is_real_photo": false if the proof photo is a screenshot, a photo of a screen or print, an illustration, or has no real outdoor scene; otherwise true
- "same_tree": "yes" | "no" | "unsure": is the proof photo of the same individual tree as the reference photos (trunk, bark, branching, surroundings, species)?
- "same_tree_confidence": integer 0-100
- "task_evidence": "yes" | "no" | "unclear". {evidence}
- "reason": one short plain sentence a guardian can understand, naming what you saw"""


def ai_check(tree, task, proof_img: Image.Image, reference_imgs: list):
    prompt = PROMPT.format(
        n_ref=len(reference_imgs), name=tree.common_name, sci=tree.scientific_name,
        title=task.title, evidence=EVIDENCE.get(task.kind, EVIDENCE["photo"]),
    )
    text = vision_json(SYSTEM, prompt, [_to_jpeg_b64(i) for i in reference_imgs + [proof_img]])
    return _parse_json(text)


def _load_reference(path: Path):
    try:
        return ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except Exception:
        return None


def verify_proof(*, db, data: bytes, img: Image.Image, tree, task, now, tz_offset_min=0,
                 file_ts_ms=None, client_lat=None, client_lng=None, client_acc=None, photo_dir: Path):
    """Run every check. Returns {taken_at, photo_hash, status, note} or raises ProofRejected."""
    exif = read_exif(data)
    taken_at, source = capture_time(exif, tz_offset_min, file_ts_ms)
    check_when(taken_at, source, now, task.due_date)
    where = check_where(tree, exif, client_lat, client_lng, client_acc)

    photo_hash = dhash_hex(img)
    check_reuse(db, photo_hash)

    # Reference photos: the registration photo, plus the newest earlier proof for this tree.
    from ..models import TreeTask
    refs = []
    if tree.photo_path:
        r = _load_reference(photo_dir / tree.photo_path)
        if r:
            refs.append(r)
    last = (
        db.query(TreeTask)
        .filter(TreeTask.tree_id == tree.id, TreeTask.status == "done", TreeTask.photo_path.isnot(None),
                TreeTask.verify_status == "verified")
        .order_by(TreeTask.completed_at.desc()).first()
    )
    if last:
        r = _load_reference(photo_dir / last.photo_path)
        if r:
            refs.append(r)

    status, reason = "unchecked", "AI check was not available."
    if refs and ai_enabled():
        try:
            res = ai_check(tree, task, img, refs)
        except LLMError as exc:
            if _env_flag("PROOF_STRICT_AI", 0):
                raise ProofRejected(f"Could not verify the photo right now: {exc}")
            res = None
        except Exception as exc:
            print(f"[TreeTalk] proof AI check failed: {exc!r}")
            if _env_flag("PROOF_STRICT_AI", 0):
                raise ProofRejected("Could not verify the photo right now. Please try again.")
            res = None
        if res:
            reason = str(res.get("reason") or "")[:300]
            same = str(res.get("same_tree", "unsure")).lower()
            try:
                conf = float(res.get("same_tree_confidence", 0))
            except (TypeError, ValueError):
                conf = 0
            evidence = str(res.get("task_evidence", "unclear")).lower()
            if res.get("is_real_photo") is False:
                raise ProofRejected("This looks like a screenshot or a picture of a screen. Please take a real photo at the tree.")
            if same == "no" and conf >= 60:
                raise ProofRejected(f"This doesn't look like the registered tree. {reason}".strip())
            if evidence == "no":
                what = {
                    "water": "We couldn't see any sign of watering (water, a hose or can, or wet soil at the base). "
                             "Please take the photo while or right after you water.",
                }.get(task.kind, "The photo doesn't show what this task asks for.")
                raise ProofRejected(f"{what} {reason}".strip())
            status = "verified" if (same == "yes" and conf >= 60 and evidence == "yes") else "needs_review"
    elif not refs:
        reason = "No reference photo to compare with."

    when_txt = f"taken {taken_at:%d %b %Y %H:%M} UTC ({source})" if taken_at else "capture time unknown"
    where_txt = ("location checked: " + ", ".join(where)) if where else "location not available"
    note = f"{when_txt}; {where_txt}; {reason}".strip("; ")[:500]
    return {"taken_at": taken_at, "photo_hash": photo_hash, "status": status, "note": note}
