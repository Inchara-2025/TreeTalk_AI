import calendar
import os
import base64
import io
import json
import re
import secrets
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import UPLOAD_DIR, get_db
from .auth import current_user
from ..models import (Guardian, HealthObservation, Tree, TreeCutReport, TreePhoto, TreeTask,
                      TaskHelpRequest, TaskSwapRequest, User)
from ..services.care import PLAN_LABEL, cut_note, initial_tasks, needs_photo, next_occurrence, period_text
from ..services.identify import NotATree, identify_tree, new_tree_code
from ..services.geo import reverse_geocode
from ..services.llm import LLMError, ai_enabled, vision_json, chat
from ..services.similarity import bbox, dhash_hex, find_duplicates, haversine_m
from ..services import photomatch
from ..services.talk import LANGUAGES, tree_reply
from ..services.verify import ProofRejected, verify_proof
from ..services.inactivity import inactivity_status
from ..services.trust import trust_score
from ..services import rota

router = APIRouter(prefix="/api", tags=["trees"])

# Must be the SAME folder the app serves at /uploads (see database.UPLOAD_DIR).
PHOTO_DIR = UPLOAD_DIR / "tree_photos"
VIDEO_DIR = UPLOAD_DIR / "tree_videos"
MAX_UPLOAD = 15 * 1024 * 1024
CODE_RE = re.compile(r"^TT-[A-Z0-9]{8}$")


# ---------- helpers ----------
def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def read_upload(upload: UploadFile) -> bytes:
    data = upload.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Image is too large (max 15 MB).")
    return data


def load_image(upload: UploadFile, data: Optional[bytes] = None) -> Image.Image:
    if data is None:
        data = read_upload(upload)
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return ImageOps.exif_transpose(img).convert("RGB")
    except Exception:
        raise HTTPException(400, "The file is not a valid image.")


def proof_url(k: TreeTask):
    return f"/uploads/tree_photos/{k.photo_path}" if k.photo_path else None


def photo_url(t: Tree):
    return f"/uploads/tree_photos/{t.photo_path}" if t.photo_path else None


ANON = "Anonymous guardian"


def public_name(g: Guardian) -> str:
    """Privacy rule: other people only ever see a first name, and only if the guardian allows it."""
    if g.show_name is False:
        return ANON
    parts = (g.guardian_name or "").split()
    return parts[0] if parts else ANON


def active_guardians(t: Tree, now: Optional[datetime] = None) -> list[Guardian]:
    """Guardians whose guardianship is still running, oldest first."""
    now = now or _now()
    return sorted((g for g in t.guardians if g.end_date > now), key=lambda g: (g.start_date, g.id))


def main_guardian_of(t: Tree, now: Optional[datetime] = None) -> Optional[Guardian]:
    """The tree's current main guardian.

    This is the active guardian marked "main". If the main guardian's period has ended but
    co-guardians remain, the longest-serving active co-guardian takes over as main.
    """
    active = active_guardians(t, now)
    for g in active:
        if g.role == "main":
            return g
    return active[0] if active else None


def role_of(g: Guardian, main: Optional[Guardian]) -> str:
    if main is not None and g.id == main.id:
        return "main"
    return g.role if g.end_date <= _now() else "co"


def guardian_dict(g: Guardian, main: Optional[Guardian] = None):
    """Public view of a guardian. Never includes the owner token or a surname."""
    shown = g.show_name is not False
    return {
        "id": g.id,
        "guardian_name": public_name(g),
        "role": role_of(g, main),
        "duration_months": g.duration_months,
        "duration_minutes": getattr(g, "duration_minutes", None),
        "watering_day": getattr(g, "watering_day", None),
        "adoption_status": ("released" if getattr(g, "adoption_status", None) == "released"
                            else getattr(g, "adoption_status", "active") if g.end_date > _now() else "completed"),
        "completion_ai_status": getattr(g, "completion_ai_status", "pending"),
        "message": g.message if shown else None,
        "start_date": g.start_date.isoformat(),
        "end_date": g.end_date.isoformat(),
        "active": g.end_date > _now(),
    }


def guardian_summary(t: Tree) -> dict:
    """Minimal guardian info shown when someone photographs an existing tree."""
    now = _now()
    active = active_guardians(t, now)
    main = main_guardian_of(t, now)
    ordered = ([main] if main else []) + [g for g in active if not main or g.id != main.id]
    return {
        "has_guardian": bool(active),
        "guardian_count": len(active),
        "guardians": [
            {"name": public_name(g), "role": role_of(g, main), "until": g.end_date.isoformat()} for g in ordered[:3]
        ],
    }


def tree_dict(t: Tree, with_guardians=False, db: Optional[Session] = None):
    now = _now()
    active = active_guardians(t, now)
    main = main_guardian_of(t, now)
    d = {
        "id": t.id,
        "tree_code": t.tree_code,
        "common_name": t.common_name,
        "scientific_name": t.scientific_name,
        "confidence": t.confidence,
        "height_m": t.height_m,
        "age_years": t.age_years,
        "age_basis": t.age_basis,
        "latitude": t.latitude,
        "longitude": t.longitude,
        "area": t.area,
        "city": t.city,
        "photo_url": photo_url(t),
        "created_at": t.created_at.isoformat(),
        "guardian_count": len(active),
        "co_guardian_count": max(len(active) - 1, 0),
        # "available" = nobody is guarding it; "adopted" = has a main guardian (others may still join as co-guardians)
        "adoption_status": "removed" if t.cut_reported_at else ("adopted" if main else "available"),
        "cut_reported_at": t.cut_reported_at.isoformat() if t.cut_reported_at else None,
        "main_guardian": public_name(main) if main else None,
        # True for 30 days after a guardian was released for inactivity and the slot is open again.
        "slot_reopened": bool(len(active) < 3 and not t.cut_reported_at and any(
            g.release_reason == "inactive" and g.completed_at and (now - g.completed_at).days < 30 for g in t.guardians)),
    }
    if with_guardians:
        ordered = ([main] if main else []) + [g for g in t.guardians if not main or g.id != main.id]
        d["guardians"] = [guardian_dict(g, main) for g in ordered]
        d["watering_schedule"] = watering_schedule(t, db)
        # After a swap Guardian.watering_day is stale: report the live day from the schedule.
        live_day = {w["guardian_id"]: w["day"] for w in d["watering_schedule"] if "task_id" in w}
        for gd in d["guardians"]:
            if gd["id"] in live_day:
                gd["watering_day"] = live_day[gd["id"]]
    return d


def add_months(d: datetime, months: int) -> datetime:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def get_tree_or_404(db: Session, tree_id: int) -> Tree:
    t = db.get(Tree, tree_id)
    if not t:
        raise HTTPException(404, "Tree not found.")
    return t


# ---------- location ----------
@router.get("/geocode")
def geocode(lat: float = Query(..., ge=-90, le=90), lng: float = Query(..., ge=-180, le=180)):
    """Area and city for a GPS position."""
    return reverse_geocode(lat, lng)


# ---------- identification ----------
@router.post("/trees/identify")
def identify(
    photo: UploadFile = File(...),
    latitude: float = Form(..., ge=-90, le=90),
    longitude: float = Form(..., ge=-180, le=180),
    extra_photos: list[UploadFile] = File(default=[]),
    extra_labels: str = Form("[]"),
    answers: str = Form("{}"),
    db: Session = Depends(get_db),
):
    img = load_image(photo)
    extras = [load_image(f) for f in extra_photos[:6] if f and f.filename]
    try:
        labels = [str(x) for x in json.loads(extra_labels)][:6]
        ans = {str(k)[:40]: str(v)[:200] for k, v in json.loads(answers).items()}
    except Exception:
        labels, ans = [], {}
    geo = reverse_geocode(latitude, longitude)
    try:
        result, demo = identify_tree([img] + extras, latitude, longitude, place=geo.get("display") or "", answers=ans, labels=labels)
    except NotATree:
        raise HTTPException(422, "No clear tree was found in this photograph. Please retake it with the whole tree and leaves visible.")
    except LLMError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:
        print(f"[TreeTalk] identification failed: {exc!r}")
        raise HTTPException(502, "The AI gave an unexpected answer. Please try again.")

    dups = find_duplicates(db, latitude, longitude, dhash_hex(img), result["scientific_name"])
    return {
        "demo": demo,
        "place": geo,
        "tree_code": new_tree_code(),
        "identification": result,
        "duplicates": [
            {
                "id": d["tree"].id,
                "tree_code": d["tree"].tree_code,
                "common_name": d["tree"].common_name,
                "scientific_name": d["tree"].scientific_name,
                "photo_url": photo_url(d["tree"]),
                "distance_m": d["distance_m"],
                "same_species": d["same_species"],
                "match": d["match"],
                "guardian": guardian_summary(d["tree"]),
            }
            for d in dups
        ],
    }


# ---------- registration ----------
def save_reference_photo(db: Session, tree: Tree, img: Image.Image, raw: bytes, *, kind: str, slot: int = 1,
                         phase: str = "registration", report_id: Optional[int] = None,
                         user_id: Optional[int] = None) -> TreePhoto:
    """Store one reference/evidence photo: the file under uploads, its fingerprints in the database.

    The file name carries a random token and is never returned by any API, so registration
    photos cannot simply be copied from the site and re-uploaded as "proof".
    """
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"ref-{tree.tree_code}-{phase}-{kind}{slot}-{secrets.token_hex(6)}.jpg"
    saved = img.copy()
    saved.thumbnail((1600, 1600))
    saved.save(PHOTO_DIR / fname, "JPEG", quality=85)
    row = TreePhoto(tree_id=tree.id, phase=phase, kind=kind, slot=slot, file_path=fname,
                    sha256=photomatch.sha256_bytes(raw), dhash=photomatch.dhash256(img),
                    report_id=report_id, uploaded_by_user_id=user_id)
    db.add(row)
    return row


@router.post("/trees")
def register_tree(
    photo: UploadFile = File(...),
    side_photo: UploadFile = File(...),
    full_photo: UploadFile = File(...),
    surrounding_photos: list[UploadFile] = File(...),
    latitude: float = Form(..., ge=-90, le=90),
    longitude: float = Form(..., ge=-180, le=180),
    common_name: str = Form(..., min_length=1, max_length=120),
    scientific_name: str = Form(..., min_length=1, max_length=160),
    confidence: float = Form(0, ge=0, le=100),
    height_m: Optional[float] = Form(None, gt=0, lt=150),
    age_years: Optional[int] = Form(None, gt=0, lt=5000),
    age_basis: Optional[str] = Form(None, max_length=250),
    area: Optional[str] = Form(None, max_length=120),
    city: Optional[str] = Form(None, max_length=120),
    tree_code: Optional[str] = Form(None),
    user: Optional[User] = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Register a tree with its identification photo plus the reference photos used later to
    confirm a cut-tree report: a side view, a full-tree view and TWO photos of the surroundings."""
    surroundings = [f for f in surrounding_photos if f and f.filename]
    if len(surroundings) != 2:
        raise HTTPException(422, "Please add exactly 2 photos of the tree's surroundings.")
    raw_main = read_upload(photo); img = load_image(photo, raw_main)
    extras = []  # validate every photo before anything is written
    for kind, slot, up in [("side", 1, side_photo), ("full", 1, full_photo),
                           ("surrounding", 1, surroundings[0]), ("surrounding", 2, surroundings[1])]:
        raw = read_upload(up)
        extras.append((kind, slot, raw, load_image(up, raw)))
    code = tree_code if tree_code and CODE_RE.match(tree_code) else new_tree_code()
    while db.query(Tree).filter(Tree.tree_code == code).first():
        code = new_tree_code()

    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"{code}.jpg"
    saved = img.copy()
    saved.thumbnail((1600, 1600))
    saved.save(PHOTO_DIR / fname, "JPEG", quality=85)

    t = Tree(
        tree_code=code, common_name=common_name.strip(), scientific_name=scientific_name.strip(),
        confidence=confidence, height_m=height_m, age_years=age_years,
        age_basis=(age_basis or None) if age_years else None,
        latitude=latitude, longitude=longitude, area=(area or None), city=(city or None), photo_path=fname, image_hash=dhash_hex(img),
        created_by_user_id=user.id if user else None,
    )
    db.add(t)
    db.flush()
    uid = user.id if user else None
    db.add(TreePhoto(tree_id=t.id, phase="registration", kind="main", slot=1, file_path=fname,
                     sha256=photomatch.sha256_bytes(raw_main), dhash=photomatch.dhash256(img), uploaded_by_user_id=uid))
    for kind, slot, raw, im in extras:
        save_reference_photo(db, t, im, raw, kind=kind, slot=slot, user_id=uid)
    db.commit()
    db.refresh(t)
    return tree_dict(t, with_guardians=True, db=db)


# ---------- "this tree was cut" report ----------
CUT_MAX_DISTANCE_M = float(os.getenv("CUT_REPORT_MAX_DISTANCE_M", "250"))
CUT_MAX_FAILED_PER_DAY = 5
CUT_LABELS = {"cut": "Cut tree / stump", "surrounding1": "Surroundings (photo 1)",
              "surrounding2": "Surroundings (photo 2)", "full": "Full view of the cut tree"}


def end_guardianships_for_cut_tree(db: Session, tree: Tree, now: datetime) -> int:
    """A verified cut report ends every running guardianship now.

    The background completion worker (main.py) then completes each one and generates that
    guardian's thank-you letter, AI tree history and thank-you video; the certificate and
    letter are available on the guardian's dashboard/profile.
    """
    tree.cut_reported_at = now
    count = 0
    for g in db.query(Guardian).filter(Guardian.tree_id == tree.id).all():
        if g.end_date > now and g.adoption_status == "active":
            g.end_date = max(now, g.start_date + timedelta(seconds=1))
            count += 1
    for req in db.query(TaskSwapRequest).filter(TaskSwapRequest.tree_id == tree.id, TaskSwapRequest.status == "pending").all():
        req.status = "cancelled"; req.responded_at = now
    for req in db.query(TaskHelpRequest).filter(TaskHelpRequest.tree_id == tree.id, TaskHelpRequest.status == "pending").all():
        req.status = "cancelled"; req.responded_at = now
    return count


@router.post("/tree-cut-reports")
def report_cut_tree(
    tree_code: str = Form(..., min_length=3, max_length=20),
    latitude: float = Form(..., ge=-90, le=90),
    longitude: float = Form(..., ge=-180, le=180),
    cut_photo: UploadFile = File(...),
    full_photo: UploadFile = File(...),
    surrounding_photos: list[UploadFile] = File(...),
    user: Optional[User] = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Report a tree as cut. Only if the photos match the ones taken at registration are all
    guardians' adoptions completed and their thank-you documents created."""
    if not user:
        raise HTTPException(401, "Please log in to report a cut tree.")
    tree = db.query(Tree).filter(Tree.tree_code == tree_code.strip().upper()).first()
    if not tree:
        raise HTTPException(404, "No tree with that code was found.")
    if tree.cut_reported_at:
        raise HTTPException(409, "This tree has already been reported as cut and its adoptions are complete.")
    surroundings = [f for f in surrounding_photos if f and f.filename]
    if len(surroundings) != 2:
        raise HTTPException(422, "Please add exactly 2 photos of the surroundings.")
    now = _now()
    failed = db.query(TreeCutReport).filter(
        TreeCutReport.user_id == user.id, TreeCutReport.tree_id == tree.id, TreeCutReport.status == "rejected",
        TreeCutReport.created_at > now - timedelta(days=1)).count()
    if failed >= CUT_MAX_FAILED_PER_DAY:
        raise HTTPException(429, "Too many unverified reports for this tree today. Please try again tomorrow.")

    uploads = []  # (key, raw, image)
    for key, up in [("cut", cut_photo), ("surrounding1", surroundings[0]),
                    ("surrounding2", surroundings[1]), ("full", full_photo)]:
        raw = read_upload(up)
        uploads.append((key, raw, load_image(up, raw)))

    distance = haversine_m(latitude, longitude, tree.latitude, tree.longitude)
    refs_rows = db.query(TreePhoto).filter(TreePhoto.tree_id == tree.id, TreePhoto.phase == "registration").all()
    refs, ref_meta = [], []
    for row in refs_rows:
        path = PHOTO_DIR / row.file_path
        if path.is_file():
            with Image.open(path) as im:
                refs.append(photomatch.Reference(im.convert("RGB"), f"{row.kind}{row.slot}"))
            ref_meta.append(row)
    if not refs and tree.photo_path and (PHOTO_DIR / tree.photo_path).is_file():  # tree registered before reference photos existed
        with Image.open(PHOTO_DIR / tree.photo_path) as im:
            refs.append(photomatch.Reference(im.convert("RGB"), "main"))

    results, reused = [], False
    for key, raw, img in uploads:
        sha, dh = photomatch.sha256_bytes(raw), photomatch.dhash256(img)
        copied = any(photomatch.is_reuse(sha, dh, r.sha256, r.dhash) for r in ref_meta)
        reused = reused or copied
        m = photomatch.best_match(img, refs) if refs else {"score": 0.0, "matched": False, "method": "none"}
        results.append({"key": key, "label": CUT_LABELS[key], "matched": bool(m["matched"]) and not copied,
                        "score": m["score"], "reused": copied})
    matched = sum(1 for r in results if r["matched"])
    both_surroundings = all(r["matched"] for r in results if r["key"].startswith("surrounding"))
    near = distance <= CUT_MAX_DISTANCE_M
    verified = bool(refs) and not reused and near and both_surroundings and matched >= 3

    report = TreeCutReport(tree_id=tree.id, user_id=user.id, status="verified" if verified else "rejected",
                           matched_count=matched, detail_json=json.dumps(results), latitude=latitude,
                           longitude=longitude, distance_m=round(distance, 1))
    db.add(report); db.flush()
    for key, raw, img in uploads:
        save_reference_photo(db, tree, img, raw, kind="cut" if key == "cut" else ("full" if key == "full" else "surrounding"),
                             slot=2 if key == "surrounding2" else 1, phase="cut_report", report_id=report.id, user_id=user.id)
    notified = end_guardianships_for_cut_tree(db, tree, now) if verified else 0
    db.commit()

    public = [{k: r[k] for k in ("key", "label", "matched", "score", "reused")} for r in results]
    if verified:
        msg = (f"Verified: your photos match this tree's registration photos. {notified} guardian(s) of "
               f"{tree.common_name} ({tree.tree_code}) have had their adoption completed; each one's thank-you letter, "
               "certificate, AI tree history and thank-you video are being prepared and appear on their dashboard and profile within a minute or two.")
    elif reused:
        msg = "One of the photos is the same picture that was uploaded when the tree was registered. Please take fresh photographs at the tree."
    elif not near:
        msg = (f"You appear to be {round(distance)} m from this tree. Please take the photographs at the tree "
               f"(within {round(CUT_MAX_DISTANCE_M)} m) with location turned on.")
    elif not refs:
        msg = "This tree has no registration photos to compare with, so the report could not be verified."
    else:
        msg = ("The photos could not be matched with the ones taken when this tree was registered. Both surroundings "
               "photos and at least 3 of the 4 photos must match. Take them from where the tree stood, showing the same background.")
    return {"verified": verified, "message": msg, "results": public, "matched": matched,
            "distance_m": round(distance, 1), "guardians_completed": notified,
            "tree": {"id": tree.id, "tree_code": tree.tree_code, "common_name": tree.common_name}}


# ---------- listing ----------
@router.get("/trees/nearby")
def nearby(lat: float, lng: float, radius_m: float = 3000, db: Session = Depends(get_db)):
    radius_m = max(50, min(radius_m, 20000))
    s, n, w, e = bbox(lat, lng, radius_m)
    rows = db.query(Tree).filter(Tree.latitude.between(s, n), Tree.longitude.between(w, e), Tree.cut_reported_at.is_(None)).all()
    out = []
    for t in rows:
        dist = haversine_m(lat, lng, t.latitude, t.longitude)
        if dist <= radius_m:
            d = tree_dict(t, db=db)
            d["distance_m"] = round(dist, 1)
            out.append(d)
    out.sort(key=lambda x: x["distance_m"])
    return out[:50]


@router.get("/trees/available")
def available_for_adoption(
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lng: Optional[float] = Query(None, ge=-180, le=180),
    radius_m: float = 20000,
    db: Session = Depends(get_db),
):
    """Trees with at least one open guardian slot, ordered by guardian count then GPS distance.

    Trees with no guardians appear first, followed by trees with one and then two active guardians.
    A tree with fewer than three active guardians can accept another co-guardian.
    """
    now = _now()
    out = []
    if lat is not None and lng is not None:
        radius_m = max(50, min(radius_m, 50000))
        s_, n_, w_, e_ = bbox(lat, lng, radius_m)
        rows = db.query(Tree).filter(Tree.latitude.between(s_, n_), Tree.longitude.between(w_, e_), Tree.cut_reported_at.is_(None)).all()
    else:
        rows = db.query(Tree).filter(Tree.cut_reported_at.is_(None)).order_by(Tree.created_at.desc()).limit(300).all()
    for t in rows:
        d = tree_dict(t, db=db)
        # The app supports up to three active guardians per tree. Include trees
        # with 0, 1, or 2 guardians so users can adopt or join as co-guardians.
        if d["guardian_count"] >= 3:
            continue
        if lat is not None and lng is not None:
            dist = haversine_m(lat, lng, t.latitude, t.longitude)
            if dist > radius_m:
                continue
            d["distance_m"] = round(dist, 1)
        out.append(d)
    if lat is not None and lng is not None:
        # Primary order: fewer guardians first. Within each group: nearest first.
        out.sort(key=lambda x: (x["guardian_count"], x.get("distance_m", float("inf")), x["id"]))
    else:
        out.sort(key=lambda x: (x["guardian_count"], x["id"]))
    return out[:50]


@router.get("/trees/mine")
def my_trees(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Return only trees registered by or adopted by the signed-in account."""
    if not user:
        raise HTTPException(401, "Please log in to view your trees.")
    # Include only trees this account registered, plus trees where this account
    # has an active, account-linked guardianship. Never use the public tree list
    # or browser-local remembered tree IDs for this page.
    now = _now()
    registered = db.query(Tree).filter(Tree.created_by_user_id == user.id).all()
    adopted_ids = [row[0] for row in (
        db.query(Guardian.tree_id)
        .filter(Guardian.user_id == user.id, Guardian.adoption_status == "active", Guardian.end_date > now)
        .distinct().all()
    )]
    adopted = db.query(Tree).filter(Tree.id.in_(adopted_ids)).all() if adopted_ids else []
    combined = {tree.id: tree for tree in registered + adopted}
    return [tree_dict(tree, with_guardians=True, db=db) for tree in sorted(combined.values(), key=lambda x: x.created_at, reverse=True)]


@router.get("/trees/mine/registered")
def my_registered_trees(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Trees created/registered by the signed-in account."""
    if not user:
        raise HTTPException(401, "Please log in to view your registered trees.")
    rows = db.query(Tree).filter(Tree.created_by_user_id == user.id).order_by(Tree.created_at.desc()).all()
    return [tree_dict(tree, with_guardians=True, db=db) for tree in rows]


@router.get("/trees/mine/completed")
def my_completed_adoptions(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Trees whose adoption period for this account has completed."""
    if not user:
        raise HTTPException(401, "Please log in to view completed adoptions.")
    now = _now()
    rows = (db.query(Guardian).filter(Guardian.user_id == user.id)
            .filter((Guardian.adoption_status == "completed") | (Guardian.end_date <= now))
            .order_by(Guardian.end_date.desc()).all())
    seen, result = set(), []
    for guardian in rows:
        if guardian.tree_id not in seen:
            seen.add(guardian.tree_id)
            result.append(tree_dict(guardian.tree, with_guardians=True, db=db))
    return result


@router.get("/trees/mine/current")
def my_current_adoptions(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Trees for which this account is currently an active guardian."""
    if not user:
        raise HTTPException(401, "Please log in to view current adoptions.")
    now = _now()
    rows = (db.query(Guardian).filter(Guardian.user_id == user.id, Guardian.adoption_status == "active", Guardian.end_date > now)
            .order_by(Guardian.end_date.asc()).all())
    seen, result = set(), []
    for guardian in rows:
        if guardian.tree_id not in seen:
            seen.add(guardian.tree_id)
            result.append(tree_dict(guardian.tree, with_guardians=True, db=db))
    return result


@router.get("/trees")
def list_by_ids(ids: str = "", db: Session = Depends(get_db)):
    wanted = []
    for part in ids.split(",")[:50]:
        if part.strip().isdigit():
            wanted.append(int(part))
    if not wanted:
        return []
    rows = {t.id: t for t in db.query(Tree).filter(Tree.id.in_(wanted)).all()}
    return [tree_dict(rows[i], db=db) for i in wanted if i in rows]


@router.get("/trees/{tree_id}")
def get_tree(tree_id: int, db: Session = Depends(get_db)):
    t = get_tree_or_404(db, tree_id)
    d = tree_dict(t, with_guardians=True, db=db)
    d["history"] = tree_history(db, t.id)
    # Health checks are intentionally session-only: never expose another guardian's
    # prior observations or restore results after a fresh page/login.
    d["health_observations"] = []
    return d


@router.get("/trees/{tree_id}/history")
def get_history(tree_id: int, db: Session = Depends(get_db)):
    """The tree's care history: every completed task with its completion date and proof photo."""
    get_tree_or_404(db, tree_id)
    return tree_history(db, tree_id)


# ---------- AI tree health monitoring ----------
def health_observation_dict(row: HealthObservation):
    try:
        signs = json.loads(row.signs_json or "[]")
        suggestions = json.loads(row.suggestions_json or "[]")
    except (TypeError, ValueError):
        signs, suggestions = [], []
    return {"id": row.id, "observed_at": row.observed_at.isoformat(),
            "photo_url": f"/uploads/tree_photos/{row.photo_path}", "summary": row.summary,
            "visible_signs": signs, "care_suggestions": suggestions, "confidence": row.confidence}


def health_history(db: Session, tree_id: int, limit: int = 12):
    rows = (db.query(HealthObservation).filter(HealthObservation.tree_id == tree_id)
            .order_by(HealthObservation.observed_at.desc(), HealthObservation.id.desc()).limit(limit).all())
    return [health_observation_dict(row) for row in rows]


@router.post("/trees/{tree_id}/health-check")
def health_check(tree_id: int, photo: UploadFile = File(...),
                 x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """Guardian photo upload with AI observations; this is not a disease diagnosis."""
    tree = get_tree_or_404(db, tree_id)
    guardian = require_guardian(db, tree_id, x_guardian_token)
    raw = read_upload(photo)
    img = load_image(photo, raw)
    if not ai_enabled():
        raise HTTPException(503, "AI is not configured. Add GEMINI_API_KEY to the .env file (AI_PROVIDER=gemini), then restart the server.")
    buf = io.BytesIO()
    img.thumbnail((1568, 1568))
    img.save(buf, format="JPEG", quality=85)
    encoded = base64.standard_b64encode(buf.getvalue()).decode("ascii")
    system = ("You are a cautious arborist assistant. Assess only visible features in the supplied tree photo. "
              "Do not diagnose disease or infer hidden conditions. Return only valid JSON.")
    prompt = (f"Review this recent photograph of a {tree.common_name} ({tree.scientific_name}). "
              "Identify visible observations such as yellow leaves, brown edges, spots, holes, wilting, "
              "broken branches, bark damage, or healthy-looking foliage. Return JSON with exactly these keys: "
              "summary (short plain-language observation), visible_signs (array of objects with sign and "
              "severity: low/medium/high/uncertain), care_suggestions (array of safe practical suggestions), "
              "confidence (low/medium/high). If no clear issue is visible, say so. Do not claim a diagnosis. "
              "Mention that photo-based observations are not a professional diagnosis.")
    try:
        answer = vision_json(system, prompt, encoded)
        start, end = answer.find("{"), answer.rfind("}")
        data = json.loads(answer[start:end + 1])
    except LLMError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:
        print(f"[TreeTalk] health analysis failed: {exc!r}")
        raise HTTPException(502, "Could not analyse this photo. Please try a clearer image.")
    summary = str(data.get("summary") or "No clear health signs could be confirmed from this photo.")[:1200]
    signs_raw = data.get("visible_signs") if isinstance(data.get("visible_signs"), list) else []
    suggestions_raw = data.get("care_suggestions") if isinstance(data.get("care_suggestions"), list) else []
    signs = [{"sign": str(x.get("sign", ""))[:180], "severity": str(x.get("severity", "uncertain"))[:20]}
             for x in signs_raw[:12] if isinstance(x, dict) and x.get("sign")]
    suggestions = [str(x)[:300] for x in suggestions_raw[:8] if isinstance(x, str) and x.strip()]
    # Do not persist health-monitoring photos or observations. The result is returned
    # only to the requesting guardian's current page; a reload/new login starts fresh.
    return {
        "id": secrets.token_hex(8),
        "observed_at": _now().isoformat(),
        "photo_url": "",
        "summary": summary,
        "visible_signs": signs,
        "care_suggestions": suggestions,
        "confidence": str(data.get("confidence") or "uncertain")[:30],
    }


# ---------- Tree Talks ----------
class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=1000)


class TalkIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    language: str = "en"
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)


@router.post("/trees/{tree_id}/talk")
def talk(tree_id: int, body: TalkIn, db: Session = Depends(get_db)):
    if body.language not in LANGUAGES:
        raise HTTPException(400, "Unsupported language.")
    t = get_tree_or_404(db, tree_id)
    try:
        reply, demo = tree_reply(t, body.message.strip(), body.language, [h.model_dump() for h in body.history])
    except LLMError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:
        print(f"[TreeTalk] talk failed: {exc!r}")
        raise HTTPException(502, "The tree could not answer right now. Please try again.")
    return {"reply": reply, "language": body.language, "demo": demo}


# Each active guardian receives one fixed weekly watering day, in joining order.
# Assign watering days relative to each guardian's adoption date.
# This means a Thursday adoption starts on Thursday (not the previous Monday).
WATERING_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

def _schedule_weekday(start: datetime) -> int:
    # TreeTalk's current demo audience is in India; use the local calendar day
    # so a Thursday adoption in India starts on Thursday even when UTC is Wednesday.
    return (start + timedelta(hours=5, minutes=30)).weekday()


def next_weekday(start: datetime, weekday_name: str) -> datetime:
    target = WATERING_DAYS.index(weekday_name) if weekday_name in WATERING_DAYS else _schedule_weekday(start)
    days = (target - _schedule_weekday(start)) % 7
    return start + timedelta(days=days)

def watering_schedule(t: Tree, db: Optional[Session] = None) -> list[dict]:
    """Show the owner of each pending watering task, not the guardian's original slot.

    A swap changes TreeTask.guardian_id while deliberately preserving due_date.  The
    schedule must therefore be built from task records; using Guardian.watering_day
    would keep showing the old names after an accepted swap.
    """
    now = _now()
    if db is not None:
        # Query task ownership directly from the database. Relationship collections
        # (guardian.tasks / task.guardian) can remain cached after a foreign-key swap,
        # which would otherwise render the previous guardian name in the schedule.
        db.flush()
        db.expire_all()
        pending_rows = (db.query(TreeTask, Guardian)
                        .join(Guardian, Guardian.id == TreeTask.guardian_id)
                        .filter(TreeTask.tree_id == t.id, TreeTask.kind == "water",
                                TreeTask.status == "pending", Guardian.tree_id == t.id)
                        .order_by(TreeTask.due_date.asc(), TreeTask.id.asc()).all())
        pending = [(task, owner) for task, owner in pending_rows]
    else:
        pending = [task for guardian in t.guardians for task in guardian.tasks
                   if task.tree_id == t.id and task.kind == "water" and task.status == "pending"]
    if pending:
        pending.sort(key=lambda item: ((item[0] if db is not None else item).due_date,
                                       (item[0] if db is not None else item).id))
        result = []
        for item in pending:
            if db is not None:
                task, owner = item
            else:
                task = item
                owner = task.guardian
            if owner is None or owner.end_date <= now:
                continue
            local_due = task.due_date + timedelta(hours=5, minutes=30)
            day_text = rota.day_label(task.due_date)
            result.append({
                "guardian_id": owner.id,
                "guardian_name": public_name(owner),
                "day": day_text,
                "task": task.title or "Water the tree",
                "task_id": task.id,
                "due_date": task.due_date.isoformat(),
                "is_overdue": task.due_date <= _now(),
            })
        return result

    # Legacy fallback for trees whose watering tasks have not been generated yet.
    active = active_guardians(t)
    return [
        {"guardian_id": g.id, "guardian_name": public_name(g),
         "day": getattr(g, "watering_day", None) or WATERING_DAYS[index % len(WATERING_DAYS)],
         "task": "Water the tree"}
        for index, g in enumerate(active)
    ]

def pending_task_of_kind(db: Session, guardian_id: int, kind: str) -> Optional[TreeTask]:
    """The guardian's earliest pending task of one kind (the one a swap would move)."""
    return (db.query(TreeTask).filter(TreeTask.guardian_id == guardian_id, TreeTask.kind == kind,
                                      TreeTask.status == "pending")
            .order_by(TreeTask.due_date.asc(), TreeTask.id.asc()).first())


def current_watering_day(db: Session, g: Guardian) -> Optional[str]:
    """The weekday this guardian waters on NOW, read from their pending watering task.

    Guardian.watering_day is only the day given at adoption; swaps move tasks, not that
    column, so it must never be shown as the live schedule.
    """
    task = pending_task_of_kind(db, g.id, "water")
    if task is not None:
        return rota.day_label(task.due_date)
    return getattr(g, "watering_day", None)


def swappable_guardians(db: Session, t: Tree, me: Guardian) -> list[Guardian]:
    """Other ACTIVE guardians of this tree, excluding every guardianship of the same account."""
    now = _now()
    return [x for x in sorted(t.guardians, key=lambda item: (item.start_date, item.id))
            if x.id != me.id and x.end_date > now and x.adoption_status == "active"
            and not (me.user_id and x.user_id == me.user_id)]


# ---------- adoption ----------
class AdoptIn(BaseModel):
    guardian_name: str = Field(min_length=1, max_length=80)
    duration_months: Optional[Literal[1, 3, 6, 12]] = None
    duration_minutes: Optional[Literal[1]] = None
    message: Optional[str] = Field(default=None, max_length=500)
    show_name: bool = True


@router.post("/trees/{tree_id}/adopt")
def adopt(tree_id: int, body: AdoptIn, user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Adopt a tree.

    The first person to adopt a tree becomes its MAIN guardian. Anyone who adopts it
    while a main guardian is active joins as a CO-guardian.
    """
    t = get_tree_or_404(db, tree_id)
    if t.cut_reported_at:
        raise HTTPException(409, "This tree has been reported as cut, so it can no longer be adopted.")
    name = body.guardian_name.strip()
    if not name:
        raise HTTPException(422, "Please enter your name.")
    if (body.duration_minutes == 1) == (body.duration_months is not None):
        raise HTTPException(422, "Choose either a one-minute test duration or a month-based duration.")
    start = _now()
    active_now = active_guardians(t, start)
    if len(active_now) >= 3:
        raise HTTPException(409, "This tree already has 3 active guardians. Please try again when a slot becomes available.")

    main = main_guardian_of(t, start)
    if main is not None and main.role != "main":
        main.role = "main"  # the previous main guardian's period ended: promote the longest-serving co-guardian
    role = "co" if main is not None else "main"
    # Watering is a 3-day rota shared by the guardians; the turn day is set below once the guardian exists.
    watering_day = None

    g = Guardian(
        tree_id=t.id, user_id=user.id if user else None, guardian_name=name, role=role, duration_months=(body.duration_months or 0),
        duration_minutes=body.duration_minutes,
        message=(body.message or "").strip() or None,
        show_name=body.show_name, owner_token=secrets.token_urlsafe(24),
        start_date=start,
        end_date=(start + timedelta(minutes=1) if body.duration_minutes == 1
                  else add_months(start, body.duration_months)),
        adoption_status="active", completion_ai_status="pending", watering_day=watering_day,
    )
    db.add(g)
    db.flush()
    for spec in initial_tasks(start, g.end_date):
        db.add(TreeTask(tree_id=t.id, guardian_id=g.id, **spec))
    db.flush()
    rota.resync_water(db, t, start)  # seats this guardian's watering turn (and re-balances the others)
    water = pending_task_of_kind(db, g.id, "water")
    if water is not None:
        g.watering_day = rota.day_label(water.due_date)
    db.commit()
    db.refresh(t)
    # The token is returned once, to the adopting device only. It unlocks the care dashboard.
    return {
        "role": role,
        "guardian": guardian_dict(g, main_guardian_of(t)),
        "owner_token": g.owner_token,
        "tree": tree_dict(t, with_guardians=True, db=db),
        "watering_schedule": watering_schedule(t, db),
    }


# ---------- Phase 3: care dashboard ----------
def task_dict(k: TreeTask, now: datetime) -> dict:
    return {
        "id": k.id,
        "kind": k.kind,
        "title": k.title,
        "description": k.description,
        "status": k.status,
        "unable_to_complete_at": k.unable_to_complete_at.isoformat() if getattr(k, "unable_to_complete_at", None) else None,
        "due_date": k.due_date.isoformat(),
        "is_due": k.due_date <= now,
        "needs_photo": needs_photo(k.kind),
        "completed_at": k.completed_at.isoformat() if k.completed_at else None,
        "note": k.note,
        "flagged": bool(k.flagged),
        "photo_url": proof_url(k),
        "taken_at": k.taken_at.isoformat() if k.taken_at else None,
        "verify_status": k.verify_status,
        "verify_note": k.verify_note,
    }


def history_dict(k: TreeTask) -> dict:
    """Public history entry. Never includes the guardian's private note or concern flag."""
    return {
        "id": k.id,
        "kind": k.kind,
        "title": k.title,
        "completed_at": k.completed_at.isoformat() if k.completed_at else None,
        "taken_at": k.taken_at.isoformat() if k.taken_at else None,
        "verify_status": k.verify_status,
        "photo_url": proof_url(k),
        "guardian_name": public_name(k.guardian),
    }


def tree_history(db: Session, tree_id: int, limit: int = 50) -> list[dict]:
    rows = (
        db.query(TreeTask)
        .filter(TreeTask.tree_id == tree_id, TreeTask.status == "done")
        .order_by(TreeTask.completed_at.desc(), TreeTask.id.desc())
        .limit(limit)
        .all()
    )
    return [history_dict(k) for k in rows]


def require_guardian(db: Session, tree_id: int, token: Optional[str]) -> Guardian:
    """The care dashboard is private to the guardian whose device holds the token."""
    if not token:
        raise HTTPException(401, "Open the dashboard from the device you used to adopt this tree.")
    g = (
        db.query(Guardian)
        .filter(Guardian.tree_id == tree_id, Guardian.owner_token == token)
        .first()
    )
    if not g:
        raise HTTPException(403, "You are not a guardian of this tree.")
    if g.end_date <= _now():
        raise HTTPException(403, "Your guardianship of this tree has ended.")
    return g


@router.get("/trees/{tree_id}/completion")
def completion_documents(tree_id: int, x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """The adopting device can retrieve its completion documents even after expiry."""
    if not x_guardian_token:
        raise HTTPException(401, "Open this from the device used to adopt the tree.")
    g = db.query(Guardian).filter(Guardian.tree_id == tree_id, Guardian.owner_token == x_guardian_token).first()
    if not g:
        raise HTTPException(403, "This device is not linked to this guardianship.")
    if g.end_date > _now():
        raise HTTPException(409, "Your adoption is still active. Completion documents will be available when it ends.")
    # Upgrade legacy short completion text on read so every existing adoption uses
    # the same complete letter/history format as newly completed adoptions.
    tree = db.query(Tree).filter(Tree.id == g.tree_id).first()
    if tree:
        verified = (db.query(TreeTask).filter(
            TreeTask.guardian_id == g.id, TreeTask.status == "done",
            TreeTask.verify_status == "verified"
        ).order_by(TreeTask.completed_at.asc()).all())
        duration = period_text(g, tree)
        care_items = [
            f"{task.title} on {task.completed_at:%d %B %Y}" +
            (f" ({task.note})" if task.note else "")
            for task in verified
        ]
        care_text = ("Verified care activities recorded during your adoption include: " +
                     "; ".join(care_items) + ".") if care_items else (
                     "No verified care activities were recorded during this adoption period. "
                     "Your decision to become a guardian still helped raise awareness of the importance of protecting trees.")
        if not g.thank_you_letter or len(g.thank_you_letter.strip()) < 650 or len(
            [p for p in g.thank_you_letter.split("\n\n") if p.strip()]
        ) < 3:
            g.thank_you_letter = (
                f"Dear {g.guardian_name},\n\n"
                f"Thank you for choosing to become the guardian of our {tree.common_name} "
                f"({tree.scientific_name}). Your willingness to care for a living tree is a meaningful "
                f"contribution to a greener and healthier environment.\n\n"
                f"Your adoption journey began on {g.start_date:%d %B %Y} and concluded on "
                f"{g.end_date:%d %B %Y}, lasting {duration}. Throughout this period, your guardianship "
                f"represented a commitment to protecting urban greenery and encouraging others to value "
                f"the trees around them.\n\n"
                f"{(cut_note(tree) + ' ') if cut_note(tree) else ''}{care_text} Every tree benefits from thoughtful attention and from a community that "
                f"recognises its place in the local environment. We appreciate the time and intention "
                f"you gave to this adoption.\n\n"
                f"Thank you again for being part of TreeTalk AI and for helping make tree conservation "
                f"a shared responsibility. We hope this experience inspires you to continue supporting "
                f"trees and nature wherever you go.\n\n"
                f"With heartfelt gratitude,\nYour adopted tree, {tree.common_name}\nTreeTalk AI"
            )
        if not g.ai_tree_history or len(g.ai_tree_history.strip()) < 400 or len(
            [p for p in g.ai_tree_history.split("\n\n") if p.strip()]
        ) < 3:
            g.ai_tree_history = (
                f"{tree.common_name} ({tree.scientific_name}) is the tree recorded in this TreeTalk AI profile. "
                f"Its registered location is {tree.area or tree.city or 'not recorded'}. The species name and "
                f"registered profile identify the tree associated with this adoption.\n\n"
                f"Trees contribute to healthier surroundings by providing shade, supporting biodiversity, "
                f"storing carbon as they grow and helping improve the quality of green spaces. The precise "
                f"benefits depend on the species, its condition and its local environment.\n\n"
                f"This tree was adopted by {g.guardian_name}. The adoption period ran from "
                f"{g.start_date:%d %B %Y} to {g.end_date:%d %B %Y} ({duration}).\n\n"
                f"{(cut_note(tree) + ' ') if cut_note(tree) else ''}{care_text} This history reflects the records currently stored in TreeTalk AI; "
                f"unrecorded activities are not assumed."
            )
        db.commit()
    return {"status": g.adoption_status, "completion_ai_status": g.completion_ai_status,
            "thank_you_letter": g.thank_you_letter, "ai_tree_history": g.ai_tree_history,
            "completed_at": g.completed_at.isoformat() if g.completed_at else None,
            "retrying": g.completion_ai_status in ("pending", "failed")}


@router.get("/trees/{tree_id}/dashboard")
def dashboard(tree_id: int, x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    t = get_tree_or_404(db, tree_id)
    if not x_guardian_token:
        raise HTTPException(401, "Open the dashboard from the device you used to adopt this tree.")
    g = db.query(Guardian).filter(Guardian.tree_id == tree_id, Guardian.owner_token == x_guardian_token).first()
    if not g:
        raise HTTPException(403, "You are not a guardian of this tree.")
    now = _now()
    rows = (
        db.query(TreeTask).filter(TreeTask.guardian_id == g.id)
        .order_by(TreeTask.due_date.asc(), TreeTask.id.asc()).all()
    )
    pending = [task_dict(k, now) for k in rows if k.status == "pending"]
    done = [k for k in rows if k.status == "done"]
    done.sort(key=lambda k: k.completed_at or k.created_at, reverse=True)

    # Guardian Trust Score: across all of this account's adoptions when signed in, else this adoption only.
    if g.user_id:
        trust_tasks = (db.query(TreeTask).join(Guardian, TreeTask.guardian_id == Guardian.id)
                       .filter(Guardian.user_id == g.user_id).all())
    else:
        trust_tasks = rows
    # Reward only tasks whose photographic proof passed verification.
    point_values = {"water": 10, "photo": 5, "branches": 15, "disease": 10}
    verified = [k for k in done if k.verify_status == "verified"]
    total_points = sum(point_values.get(k.kind, 5) for k in verified)
    verified_count = len(verified)
    level = 1 + total_points // 50
    level_floor = (level - 1) * 50
    level_progress = total_points - level_floor
    badge_specs = [
        (1, "First Green Step", "🌱", "Completed your first verified care task"),
        (5, "Green Helper", "🌿", "Completed 5 verified care tasks"),
        (10, "Tree Champion", "🌳", "Completed 10 verified care tasks"),
        (25, "Guardian Hero", "🏆", "Completed 25 verified care tasks"),
    ]
    badges = [
        {"name": name, "icon": icon, "description": desc, "earned": verified_count >= threshold}
        for threshold, name, icon, desc in badge_specs
    ]
    contribution_history = [
        {
            "id": k.id, "title": k.title, "kind": k.kind,
            "completed_at": k.completed_at.isoformat() if k.completed_at else None,
            "verify_status": k.verify_status or "needs_review",
            "points": point_values.get(k.kind, 5) if k.verify_status == "verified" else 0,
        }
        for k in done
    ]
    return {
        "tree": tree_dict(t, with_guardians=True, db=db),
        "watering_schedule": watering_schedule(t, db),
        "guardian": {
            "id": g.id, "guardian_name": g.guardian_name, "show_name": g.show_name is not False,
            "role": role_of(g, main_guardian_of(t, now)),
            "start_date": g.start_date.isoformat(), "end_date": g.end_date.isoformat(),
            "duration_months": g.duration_months,
            "duration_minutes": getattr(g, "duration_minutes", None),
            "watering_day": current_watering_day(db, g),
            # Required by the frontend to reveal completion documents after expiry.
            "adoption_status": ("released" if g.adoption_status == "released"
                                else "completed" if g.end_date <= now else g.adoption_status),
            "release_reason": g.release_reason,
            "completed_at": g.completed_at.isoformat() if g.completed_at else None,
            "completion_ai_status": g.completion_ai_status or "pending",
        },
        "plan_label": PLAN_LABEL,
        "due": [k for k in pending if k["is_due"]],
        "upcoming": [k for k in pending if not k["is_due"]],
        "tree_unable_today": [task_dict(k, now) | {"guardian_name": public_name(k.guardian)} for k in db.query(TreeTask).filter(TreeTask.tree_id == t.id, TreeTask.status == "pending", TreeTask.unable_to_complete_at.isnot(None)).order_by(TreeTask.unable_to_complete_at.desc()).all()],
        "recent": [task_dict(k, now) for k in done[:6]],
        "completed_count": len(done),
        "verified_count": verified_count,
        "points": total_points,
        "trust": trust_score(trust_tasks, now),
        "inactivity": inactivity_status(db, g, now),
        "level": level,
        "level_progress": level_progress,
        "points_to_next_level": 50 - level_progress,
        "badges": badges,
        "contribution_history": contribution_history,
    }


@router.post("/trees/{tree_id}/tasks/{task_id}/complete")
def complete_task(
    tree_id: int,
    task_id: int,
    note: Optional[str] = Form(None, max_length=500),
    flagged: bool = Form(False),
    photo: Optional[UploadFile] = File(None),
    tz_offset_min: int = Form(0, ge=-900, le=900),
    file_last_modified: Optional[int] = Form(None),
    client_lat: Optional[float] = Form(None, ge=-90, le=90),
    client_lng: Optional[float] = Form(None, ge=-180, le=180),
    client_acc: Optional[float] = Form(None, ge=0),
    x_guardian_token: Optional[str] = Header(None),
    db: Session = Depends(get_db),
):
    t = get_tree_or_404(db, tree_id)
    g = require_guardian(db, tree_id, x_guardian_token)
    k = db.get(TreeTask, task_id)
    if not k or k.guardian_id != g.id or k.tree_id != t.id:
        raise HTTPException(404, "Task not found.")
    if k.status == "done":
        raise HTTPException(409, "This task is already completed.")
    now = _now()
    if k.due_date > now:
        raise HTTPException(409, "This task is not due yet.")

    # Proof of completion: every task needs a photograph.
    if photo is None:
        raise HTTPException(422, "Please attach a photograph as proof to complete this task.")
    raw = read_upload(photo)
    img = load_image(photo, raw)
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)

    # Verify the photo really shows this tree, taken now, at the tree, and not reused.
    try:
        proof = verify_proof(
            db=db, data=raw, img=img, tree=t, task=k, now=now, tz_offset_min=tz_offset_min,
            file_ts_ms=file_last_modified, client_lat=client_lat, client_lng=client_lng, client_acc=client_acc,
            photo_dir=PHOTO_DIR,
        )
    except ProofRejected as exc:
        raise HTTPException(422, str(exc))

    fname = f"{t.tree_code}-g{g.id}-t{k.id}-{now.strftime('%Y%m%d%H%M%S')}.jpg"
    saved = img.copy()
    saved.thumbnail((1600, 1600))
    saved.save(PHOTO_DIR / fname, "JPEG", quality=85)

    k.photo_path = fname
    k.status = "done"
    k.completed_at = now  # when the guardian submitted it
    k.taken_at = proof["taken_at"] or now  # when the photo was actually taken (the care date)
    k.proof_hash = proof["photo_hash"]
    k.verify_status = proof["status"]
    k.verify_note = proof["note"]
    k.note = (note or "").strip() or None
    k.flagged = bool(flagged)
    nxt = next_occurrence(k.kind, now, g.end_date)
    if k.kind == "water":
        # Watering follows the 3-day rota: the guardian's next turn, never earlier than the one just done.
        turn = rota.next_turn(db, t, g, now, after=k.due_date)
        nxt = ({"kind": "water", "title": nxt["title"] if nxt else "Water the tree",
                "description": nxt["description"] if nxt else "", "due_date": turn} if turn < g.end_date else None)
    if nxt:
        db.add(TreeTask(tree_id=t.id, guardian_id=g.id, **nxt))
    try:
        db.commit()
    except Exception:
        db.rollback()
        (PHOTO_DIR / fname).unlink(missing_ok=True)  # don't leave an orphan proof photo
        raise HTTPException(500, "Could not save the task. Please try again.")
    return {"task": task_dict(k, now), "next_due": nxt["due_date"].isoformat() if nxt else None}

@router.post("/trees/{tree_id}/tasks/{task_id}/unable-to-complete-today")
def mark_unable_to_complete_today(
    tree_id: int, task_id: int,
    x_guardian_token: Optional[str] = Header(None),
    db: Session = Depends(get_db),
):
    """Record that the assigned guardian cannot complete this task today.

    This is informational only: it does not reassign the task, change its due date,
    mark it complete, or create a swap/help request. The timestamp is exposed to
    every guardian dashboard for the same tree.
    """
    t = get_tree_or_404(db, tree_id)
    guardian = require_guardian(db, tree_id, x_guardian_token)
    task = db.get(TreeTask, task_id)
    if not task or task.tree_id != t.id or task.guardian_id != guardian.id:
        raise HTTPException(404, "Task not found in your assignments.")
    if task.status == "done":
        raise HTTPException(409, "A completed task cannot be marked unable to complete.")
    if task.unable_to_complete_at is None:
        task.unable_to_complete_at = _now()
        db.commit()
    return {
        "status": "unable_to_complete_today",
        "message": "Marked Unable to Complete Today. All guardians of this tree can see this status.",
        "task": task_dict(task, _now()),
    }


# ---------- guardian task exchange ----------
class TaskSwapRequestIn(BaseModel):
    target_guardian_id: int = Field(..., gt=0)


def _day_of(task: TreeTask) -> str:
    return rota.day_label(task.due_date)


def _finish_swap(db: Session, req: TaskSwapRequest, accept: bool, requester: Guardian,
                 target: Guardian, offered: TreeTask, theirs: TreeTask, now: datetime) -> dict:
    """Apply the target guardian's answer. Tasks move only on acceptance.

    The requester is told the outcome through the notices endpoint (shown until dismissed);
    the responder gets the same facts in this response.
    """
    requester_name = public_name(requester)
    if accept and (requester.end_date <= now or target.end_date <= now):
        req.status = "cancelled"; req.responded_at = now; db.commit()
        raise HTTPException(409, "One of the guardianships has ended. No tasks were exchanged.")
    req.responded_at = now
    req.requester_notice_seen = False
    if not accept:
        req.status = "rejected"; db.commit()
        return {"status": "rejected",
                "message": f"You declined the swap. “{offered.title}” stays with {requester_name} "
                           f"and “{theirs.title}” stays with you. {requester_name} has been told."}
    offered_day, theirs_day = _day_of(offered), _day_of(theirs)
    offered.guardian_id = target.id
    theirs.guardian_id = requester.id
    if offered.kind == "water" and theirs.kind == "water":
        # Keep the adoption-time weekday label in step with the tasks that actually moved.
        requester.watering_day, target.watering_day = target.watering_day, requester.watering_day
    req.status = "accepted"
    db.flush()
    db.commit()
    db.expire_all()
    if offered.kind == "water":
        detail = (f"You now water on {offered_day} and {requester_name} now waters on {theirs_day}.")
    else:
        detail = f"You now have “{offered.title}” and {requester_name} now has “{theirs.title}”."
    return {"status": "accepted",
            "message": f"Swap accepted. {detail} Both task lists and the watering schedule have been updated "
                       f"and {requester_name} has been told."}


@router.post("/trees/{tree_id}/tasks/{task_id}/swap")
def request_task_swap(
    tree_id: int, task_id: int, body: TaskSwapRequestIn,
    x_guardian_token: Optional[str] = Header(None),
    user: Optional[User] = Depends(current_user), db: Session = Depends(get_db),
):
    """Create a swap request. No task ownership changes until the target accepts."""
    current = require_guardian(db, tree_id, x_guardian_token)
    tree = get_tree_or_404(db, tree_id)
    target = next((x for x in swappable_guardians(db, tree, current) if x.id == body.target_guardian_id), None)
    if not target:
        raise HTTPException(404, "Choose another active guardian for this tree.")
    selected = db.query(TreeTask).filter(
        TreeTask.id == task_id, TreeTask.tree_id == tree_id,
        TreeTask.guardian_id == current.id, TreeTask.status == "pending"
    ).first()
    if not selected:
        raise HTTPException(404, "Only your pending tasks can be offered for a swap.")
    # Like-for-like: a watering day is swapped for the other guardian's watering day, a photo
    # task for their photo task, and so on. (Previously the other guardian's earliest task of
    # ANY kind was taken, so a watering day was swapped for e.g. a photo task and the names on
    # the weekly schedule did not exchange.)
    other = pending_task_of_kind(db, target.id, selected.kind)
    if not other:
        raise HTTPException(409, f"{public_name(target)} has no pending “{selected.title}” task to exchange.")
    existing = db.query(TaskSwapRequest).filter(
        TaskSwapRequest.status == "pending",
        ((TaskSwapRequest.requester_task_id == selected.id) | (TaskSwapRequest.target_task_id == selected.id) |
         (TaskSwapRequest.requester_task_id == other.id) | (TaskSwapRequest.target_task_id == other.id))
    ).first()
    if existing:
        raise HTTPException(409, "One of these tasks already has a pending swap request.")
    req = TaskSwapRequest(tree_id=tree_id, requester_guardian_id=current.id,
        target_guardian_id=target.id, requester_task_id=selected.id, target_task_id=other.id)
    db.add(req); db.commit(); db.refresh(req)
    return {"id": req.id, "status": req.status,
        "message": f"Swap request sent to {public_name(target)}. Tasks will change only if they accept."}


class TaskSwapResponse(BaseModel):
    accept: bool


@router.get("/task-swap-requests/inbox/account")
def task_swap_inbox_account(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Account-level inbox: show requests for every active guardianship owned by this user."""
    if not user:
        raise HTTPException(401, "Please sign in to view swap requests.")
    guardian_ids = [row[0] for row in db.query(Guardian.id).filter(
        Guardian.user_id == user.id).all()]
    if not guardian_ids:
        return []
    rows = db.query(TaskSwapRequest).filter(
        TaskSwapRequest.target_guardian_id.in_(guardian_ids),
        TaskSwapRequest.status == "pending"
    ).order_by(TaskSwapRequest.created_at.desc()).all()
    result = []
    for req in rows:
        requester = db.get(Guardian, req.requester_guardian_id)
        offered = db.get(TreeTask, req.requester_task_id)
        theirs = db.get(TreeTask, req.target_task_id)
        tree = db.get(Tree, req.tree_id)
        if requester and offered and theirs and tree and offered.status == "pending" and theirs.status == "pending":
            result.append({
                "id": req.id, "tree_id": req.tree_id, "tree_name": tree.common_name,
                "tree_code": tree.tree_code, "requester_name": public_name(requester),
                "offered_task": offered.title, "your_task": theirs.title,
                "created_at": req.created_at.isoformat()
            })
    return result


@router.post("/task-swap-requests/{request_id}/respond/account")
def respond_task_swap_account(request_id: int, body: TaskSwapResponse,
        user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Respond as the authenticated account, regardless of which guardian dashboard is open."""
    if not user:
        raise HTTPException(401, "Please sign in to respond to this swap request.")
    req = db.get(TaskSwapRequest, request_id)
    if not req or req.status != "pending":
        raise HTTPException(404, "This swap request is no longer available.")
    target = db.get(Guardian, req.target_guardian_id)
    if not target or target.user_id != user.id:
        raise HTTPException(403, "This request is not addressed to your active guardian account.")
    now = _now()
    requester = db.get(Guardian, req.requester_guardian_id)
    offered = db.get(TreeTask, req.requester_task_id)
    theirs = db.get(TreeTask, req.target_task_id)
    if (not requester or not offered or not theirs or offered.status != "pending" or theirs.status != "pending"
        or offered.guardian_id != requester.id or theirs.guardian_id != target.id):
        req.status = "cancelled"; req.responded_at = now; db.commit()
        raise HTTPException(409, "One of the tasks is no longer available. No tasks were exchanged.")
    return _finish_swap(db, req, body.accept, requester, target, offered, theirs, now)



@router.get("/trees/{tree_id}/task-swap-requests/sent")
def task_swap_sent(tree_id: int, x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    requester = require_guardian(db, tree_id, x_guardian_token)
    rows = db.query(TaskSwapRequest).filter(TaskSwapRequest.tree_id == tree_id,
        TaskSwapRequest.requester_guardian_id == requester.id).order_by(TaskSwapRequest.created_at.desc()).limit(30).all()
    result = []
    for r in rows:
        target = db.get(Guardian, r.target_guardian_id)
        task = db.get(TreeTask, r.requester_task_id)
        if target and task:
            result.append({"id": r.id, "task_id": r.requester_task_id,
                "target_guardian_id": r.target_guardian_id, "target_name": public_name(target),
                "task_title": task.title, "status": r.status, "created_at": r.created_at.isoformat()})
    return result


@router.get("/trees/{tree_id}/my-guardian-token")
def my_guardian_token(tree_id: int, user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """The signed-in account's own guardianship token for this tree.

    Browsers keep one saved token per tree, shared by every account used in that browser.
    The dashboard asks here so it always opens the signed-in user's own guardianship.
    """
    if not user:
        raise HTTPException(401, "Please sign in.")
    # Resolve the signed-in account's registered guardianship without applying
    # adoption-status or expiry filters to the task-swap workflow.
    g = (db.query(Guardian).filter(Guardian.tree_id == tree_id, Guardian.user_id == user.id)
         .order_by(Guardian.id.desc()).first())
    if not g:
        raise HTTPException(404, "No guardian profile for this account and tree was found.")
    if not g.owner_token:
        g.owner_token = secrets.token_urlsafe(24); db.commit()
    return {"owner_token": g.owner_token, "guardian_id": g.id}


@router.get("/trees/{tree_id}/task-swap-requests/notices")
def task_swap_notices(tree_id: int, x_guardian_token: Optional[str] = Header(None),
                      user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Answers (accepted / declined) to swap requests this guardian sent, until dismissed.

    A declined notice also carries nearby-adopter suggestions for the same task.
    """
    g = require_guardian(db, tree_id, x_guardian_token)
    tree = db.get(Tree, tree_id)
    rows = db.query(TaskSwapRequest).filter(
        TaskSwapRequest.tree_id == tree_id, TaskSwapRequest.requester_guardian_id == g.id,
        TaskSwapRequest.status.in_(["accepted", "rejected"]),
        TaskSwapRequest.requester_notice_seen.is_(False)
    ).order_by(TaskSwapRequest.responded_at.desc()).limit(10).all()
    out = []
    for r in rows:
        target = db.get(Guardian, r.target_guardian_id)
        mine, theirs = db.get(TreeTask, r.requester_task_id), db.get(TreeTask, r.target_task_id)
        if not (target and mine and theirs):
            continue
        tname = public_name(target)
        item = {"id": r.id, "status": r.status, "target_name": tname,
                "responded_at": r.responded_at.isoformat() if r.responded_at else None,
                "task_id": mine.id, "tree_name": tree.common_name if tree else ""}
        if r.status == "accepted":
            if mine.kind == "water" and theirs.kind == "water":
                item["message"] = (f"{tname} accepted your swap. You now water on {_day_of(theirs)} "
                                   f"and {tname} waters on {_day_of(mine)}.")
            else:
                item["message"] = (f"{tname} accepted your swap. “{mine.title}” is now {tname}’s task "
                                   f"and “{theirs.title}” is now yours.")
        else:
            item["message"] = f"{tname} declined your swap request for “{mine.title}”. The task is still yours."
            item["task_still_yours"] = mine.status == "pending" and mine.guardian_id == g.id
            item["nearby_suggestions"] = []
            item["same_tree_suggestions"] = []
            if item["task_still_yours"]:
                item["same_tree_suggestions"] = [
                    {"name": public_name(candidate), "role": candidate.role}
                    for candidate in swappable_guardians(db, tree, g)
                    if candidate.id != target.id][:10]
                try:
                    choices = nearby_task_helpers(tree_id=tree_id, task_id=mine.id,
                                                  x_guardian_token=x_guardian_token, user=user, db=db)
                    item["nearby_suggestions"] = choices.get("nearby_guardians", [])[:3]
                    item["location"] = choices.get("location")
                except HTTPException:
                    pass
        out.append(item)
    return out


@router.post("/trees/{tree_id}/task-swap-requests/{request_id}/notice/dismiss")
def dismiss_task_swap_notice(tree_id: int, request_id: int,
        x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    g = require_guardian(db, tree_id, x_guardian_token)
    req = db.query(TaskSwapRequest).filter(TaskSwapRequest.id == request_id,
        TaskSwapRequest.tree_id == tree_id, TaskSwapRequest.requester_guardian_id == g.id).first()
    if not req:
        raise HTTPException(404, "Swap request not found.")
    req.requester_notice_seen = True
    db.commit()
    return {"ok": True}


@router.get("/trees/{tree_id}/task-swap-requests/inbox")
def task_swap_inbox(tree_id: int, x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    target = require_guardian(db, tree_id, x_guardian_token)
    rows = db.query(TaskSwapRequest).filter(TaskSwapRequest.tree_id == tree_id,
        TaskSwapRequest.target_guardian_id == target.id, TaskSwapRequest.status == "pending").order_by(TaskSwapRequest.created_at.desc()).all()
    result = []
    for r in rows:
        requester = db.get(Guardian, r.requester_guardian_id)
        offered, requested = db.get(TreeTask, r.requester_task_id), db.get(TreeTask, r.target_task_id)
        if requester and offered and requested and offered.status == "pending" and requested.status == "pending":
            tree = db.get(Tree, tree_id)
            result.append({"id": r.id, "tree_id": tree_id,
                "tree": {"name": tree.common_name if tree else "Tree",
                    "species": tree.scientific_name if tree else "",
                    "code": tree.tree_code if tree else "",
                    "location": ", ".join(x for x in [tree.area, tree.city] if x) if tree else "",
                    "photo_url": photo_url(tree) if tree else None},
                "requester": {"name": public_name(requester), "role": requester.role,
                    "start_date": requester.start_date.isoformat() if requester.start_date else None,
                    "end_date": requester.end_date.isoformat() if requester.end_date else None},
                "recipient": {"name": public_name(target), "role": target.role,
                    "start_date": target.start_date.isoformat() if target.start_date else None,
                    "end_date": target.end_date.isoformat() if target.end_date else None},
                "requester_name": public_name(requester),
                "offered_task": offered.title, "offered_description": offered.description or "",
                "offered_due": offered.due_date.isoformat() if offered.due_date else None,
                "your_task": requested.title, "your_description": requested.description or "",
                "your_due": requested.due_date.isoformat() if requested.due_date else None,
                "created_at": r.created_at.isoformat()})
    return result


@router.post("/trees/{tree_id}/task-swap-requests/{request_id}/respond")
def respond_task_swap(tree_id: int, request_id: int, body: TaskSwapResponse,
        x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    target = require_guardian(db, tree_id, x_guardian_token)
    req = db.query(TaskSwapRequest).filter(TaskSwapRequest.id == request_id,
        TaskSwapRequest.tree_id == tree_id, TaskSwapRequest.target_guardian_id == target.id).first()
    if not req or req.status != "pending":
        raise HTTPException(404, "This swap request is no longer available.")
    now = _now()
    requester = db.get(Guardian, req.requester_guardian_id)
    offered = db.get(TreeTask, req.requester_task_id)
    theirs = db.get(TreeTask, req.target_task_id)
    if not requester or not offered or not theirs or offered.status != "pending" or theirs.status != "pending" or offered.guardian_id != requester.id or theirs.guardian_id != target.id:
        req.status = "cancelled"; req.responded_at = now; db.commit()
        raise HTTPException(409, "One of the tasks is no longer available. No tasks were exchanged.")
    return _finish_swap(db, req, body.accept, requester, target, offered, theirs, now)


@router.post("/trees/{tree_id}/tasks/{task_id}/assign")
def assign_pending_task(tree_id: int, task_id: int):
    """Disabled: handing a task to someone without their consent bypasses the swap workflow."""
    raise HTTPException(410, "Direct task assignment is disabled. Use a swap request; the other guardian must accept.")


# ---------- AI tree thank-you video ----------
class TreeVideoRequest(BaseModel):
    language: Literal["en", "kn", "hi", "ta", "te", "ml", "mr", "bn"] = "en"
    personality: Literal["friendly", "cheerful", "wise", "playful"] = "friendly"


@router.post("/trees/{tree_id}/thank-you-video")
def generate_thank_you_video(
    tree_id: int,
    body: TreeVideoRequest,
    x_guardian_token: Optional[str] = Header(None),
    db: Session = Depends(get_db),
):
    """Render a real MP4 from this guardian's adoption facts and verified care photos."""
    from pathlib import Path
    from ..services.tree_video import render_tree_video, LANGS
    if not x_guardian_token:
        raise HTTPException(401, "Open this from the device used to adopt the tree.")
    g = db.query(Guardian).filter(Guardian.tree_id == tree_id, Guardian.owner_token == x_guardian_token).first()
    if not g:
        raise HTTPException(403, "This device is not linked to this guardianship.")
    if g.end_date > _now():
        raise HTTPException(409, "The video is available after the adoption is completed.")
    if not g.thank_you_letter:
        raise HTTPException(409, "The thank-you letter is not ready yet. Please try again shortly.")
    t = db.query(Tree).filter(Tree.id == tree_id).first()
    verified_tasks = db.query(TreeTask).filter(
        TreeTask.guardian_id == g.id, TreeTask.status == "done", TreeTask.verify_status == "verified"
    ).order_by(TreeTask.completed_at.asc()).all()
    care_lines = [f"{k.title} on {k.completed_at:%d %b %Y}" for k in verified_tasks if k.completed_at]
    photo_paths = []
    if t.photo_path:
        # Always resolve the original registration photograph from the Tree record
        # first. Support legacy absolute paths, URL-style stored paths, and the
        # current uploads/tree_photos/<tree-code>.jpg layout.
        stored_text = str(t.photo_path).replace("\\", "/").split("?", 1)[0]
        stored = Path(stored_text)
        candidates = []
        if stored.is_absolute():
            candidates.append(stored)
        candidates.extend([
            PHOTO_DIR / stored.name,
            UPLOAD_DIR / stored,
        ])
        # Last-resort lookup by the registered tree's unique code, never by
        # another guardian's care-proof photo.
        candidates.append(PHOTO_DIR / f"{t.tree_code}.jpg")
        seen = set()
        for candidate in candidates:
            candidate = candidate.resolve()
            if candidate not in seen and candidate.is_file():
                photo_paths.append(candidate)
                seen.add(candidate)
                break
    for k in verified_tasks:
        if k.photo_path:
            stored = Path(k.photo_path)
            candidates = [stored] if stored.is_absolute() else [PHOTO_DIR / stored.name]
            photo_paths.extend(path for path in candidates if path.is_file())
    # Keep video generation scoped to the adoption's real data; no unrelated account details.
    guardians = [public_name(item) for item in sorted(t.guardians, key=lambda item: item.start_date)
                 if item.show_name and item.guardian_name]
    if not guardians:
        guardians = ["my TreeTalk AI guardians"]
    # Build a short, species-aware introduction before the adoption story.
    benefits_text = (
        f"As a {t.common_name}, I contribute to the environment by providing shade, "
        "supporting insects and birds, and helping keep the local green space healthy. "
        "The exact benefits depend on my species and the place where I grow."
    )
    if ai_enabled():
        try:
            benefits_text = chat(
                "Write 2 short first-person sentences for a tree introducing itself and explaining "
                "well-established ecological and practical benefits of this tree species. "
                "Use only reliable general knowledge, avoid unsupported medicinal claims, and "
                "do not invent local wildlife or measurements. Return only the sentences.",
                [{"role":"user","content":f"Tree species: {t.common_name} ({t.scientific_name})."}]
            ).strip() or benefits_text
        except Exception:
            pass
    out_dir = VIDEO_DIR
    filename = f"tree_{tree_id}_guardian_{g.id}_{body.language}_{body.personality}.mp4"
    out = out_dir / filename
    try:
        translated_script = None
        if body.language != "en":
            if not ai_enabled():
                raise ValueError("Select English or configure Gemini or Ollama to translate narration into the selected language.")
            personality_openers = {
                "friendly": "Hello", "cheerful": "Hi", "wise": "Greetings", "playful": "Hey"
            }
            verified_summary = (
                "The care activities recorded and verified for my journey are: " + "; ".join(care_lines[:6]) + ". "
                if care_lines else
                "No verified care activities were recorded during this adoption. I will not invent any. "
            )
            adoption_period = period_text(g, t)
            source_script = (
                f"{personality_openers[body.personality]} {g.guardian_name}! I am {t.common_name}, "
                "and this is my tree adoption story. Thank you for becoming my guardian. "
                f" I am a {t.common_name} ({t.scientific_name}). {benefits_text} "
                f"My guardians during this adoption journey were {', '.join(guardians)}. "
                f"My adoption journey began on {g.start_date:%d %b %Y} and reached its completion "
                f"on {g.end_date:%d %b %Y}. The adoption period was {adoption_period}. "
            )
            source_script += ". " + verified_summary + (
                "Thank you for being part of this journey and for choosing to care for a tree. "
                "Your time and attention make this adoption meaningful. "
                "I hope this experience inspires you to continue protecting trees and nature. "
                f"With gratitude, your tree, {t.common_name}."
            )
            script_ranges = {
                "kn": (0x0C80, 0x0CFF), "hi": (0x0900, 0x097F),
                "ta": (0x0B80, 0x0BFF), "te": (0x0C00, 0x0C7F),
                "ml": (0x0D00, 0x0D7F), "mr": (0x0900, 0x097F),
                "bn": (0x0980, 0x09FF),
            }
            lo, hi = script_ranges[body.language]

            def clean_translation(value: str) -> str:
                value = (value or "").strip()
                value = re.sub(r"^```(?:[a-zA-Z]+)?\s*|\s*```$", "", value).strip()
                value = re.sub(r"^(?:translation|translated narration|\w+ translation)\s*:\s*", "", value, flags=re.I)
                return value.strip().strip('"\'')

            def is_valid_translation(value: str) -> bool:
                native_letters = sum(1 for ch in value if lo <= ord(ch) <= hi and ch.isalpha())
                all_letters = sum(1 for ch in value if ch.isalpha())
                # Names may remain in Latin script, but the narration itself must be in the selected script.
                return native_letters >= 35 and all_letters > 0 and native_letters / all_letters >= 0.30

            personality_style = {
                "friendly": "warm, welcoming and conversational",
                "cheerful": "bright, upbeat and enthusiastic",
                "wise": "calm, thoughtful and gently reflective",
                "playful": "light-hearted, lively and gently playful",
            }[body.personality]
            translation_system = (
                f"You are a professional {LANGS[body.language]} translator and narration writer. Translate every sentence into "
                f"natural, fluent {LANGS[body.language]} using its native writing system. "
                f"Keep the delivery {personality_style}, matching the selected {body.personality} personality. "
                f"Every spoken sentence must be in {LANGS[body.language]}; only proper names, tree species names, and dates may remain unchanged. "
                "Do not answer in English, do not transliterate, and do not summarize. "
                "Preserve all facts, names and dates. Return only the complete translated narration, with no heading or explanation."
            )
            translation_turn = [{"role":"user", "content":
                f"Translate this complete narration into {LANGS[body.language]} ({body.language}). "
                f"The output must contain substantial text in the native {LANGS[body.language]} script.\n\n{source_script}"}]
            translated_script = ""
            last_translation_error = None
            for attempt in range(4):
                try:
                    prompt_system = translation_system
                    if attempt:
                        prompt_system += (
                            f" Your previous response was not written in {LANGS[body.language]}. "
                            f"This attempt MUST be in {LANGS[body.language]} native script; translate the entire text."
                        )
                    candidate = chat(prompt_system, translation_turn)
                    candidate = clean_translation(candidate)
                    if is_valid_translation(candidate):
                        translated_script = candidate
                        break
                    last_translation_error = "The model response did not contain enough native-script text."
                except Exception as translation_exc:
                    last_translation_error = str(translation_exc)
            if not translated_script:
                raise ValueError(
                    f"Could not create a valid {LANGS[body.language]} narration after 4 attempts. "
                    "Please try again. " + (last_translation_error or "")
                )
        result = render_tree_video(
            output=out, tree_name=t.common_name, guardian_names=guardians,
            start_date=g.start_date.strftime("%d %b %Y"), end_date=g.end_date.strftime("%d %b %Y"),
            duration=period_text(g, t),
            care_lines=care_lines, photo_paths=photo_paths, language=body.language, personality=body.personality,
            translated_script=translated_script, benefits_text=benefits_text,
        )
        g.thank_you_video_path = filename
        g.thank_you_video_language = body.language
        g.thank_you_video_personality = body.personality
        db.commit()
        return {"status":"complete", "video_url":f"/uploads/tree_videos/{filename}",
                "download_url":f"/uploads/tree_videos/{filename}", "duration_seconds":result["duration_seconds"],
                "narration_available":result["narration_available"], "language":result["language"],
                "personality":result["personality"],
                "message":("Video created with narration." if result["narration_available"] else "Photo video created, but narration could not be generated. Check internet/TTS and regenerate.")}
    except Exception as exc:
        db.rollback()
        raise HTTPException(500, f"Video generation failed: {str(exc)[:240]}")


# ---------- Tree Voice Diary + explainable adoption matching ----------
DIARY_TEXT = {
    "en": {"hello":"Hello {name}! I am your {tree} tree.",
           "adopted":"My adoption journey began on {date}.",
           "care":"My guardian completed {count} recorded care activities.",
           "health":"My latest recorded health observation says: {summary}",
           "empty":"My journey is just beginning. Add verified care activities to grow my diary."},
    "kn": {"hello":"ನಮಸ್ಕಾರ {name}! ನಾನು ನಿಮ್ಮ {tree} ಮರ.",
           "adopted":"ನನ್ನ ದತ್ತು ಪ್ರಯಾಣ {date} ರಂದು ಪ್ರಾರಂಭವಾಯಿತು.",
           "care":"ನನ್ನ ಪೋಷಕರು {count} ದಾಖಲಾದ ಆರೈಕೆ ಚಟುವಟಿಕೆಗಳನ್ನು ಪೂರ್ಣಗೊಳಿಸಿದ್ದಾರೆ.",
           "health":"ನನ್ನ ಇತ್ತೀಚಿನ ಆರೋಗ್ಯ ವೀಕ್ಷಣೆ: {summary}",
           "empty":"ನನ್ನ ಪ್ರಯಾಣ ಈಗಷ್ಟೇ ಆರಂಭವಾಗಿದೆ. ನನ್ನ ದಿನಚರಿಯನ್ನು ಬೆಳೆಸಲು ಪರಿಶೀಲಿತ ಆರೈಕೆ ಚಟುವಟಿಕೆಗಳನ್ನು ಸೇರಿಸಿ."},
    "hi": {"hello":"नमस्ते {name}! मैं आपका {tree} पेड़ हूँ।",
           "adopted":"मेरी गोद लेने की यात्रा {date} को शुरू हुई।",
           "care":"मेरे संरक्षक ने {count} दर्ज की गई देखभाल गतिविधियाँ पूरी की हैं।",
           "health":"मेरी नवीनतम दर्ज स्वास्थ्य टिप्पणी: {summary}",
           "empty":"मेरी यात्रा अभी शुरू हुई है। मेरी डायरी बढ़ाने के लिए सत्यापित देखभाल गतिविधियाँ जोड़ें।"},
    "ta": {"hello":"வணக்கம் {name}! நான் உங்கள் {tree} மரம்.",
           "adopted":"எனது தத்தெடுப்பு பயணம் {date} அன்று தொடங்கியது.",
           "care":"எனது பாதுகாவலர் {count} பதிவு செய்யப்பட்ட பராமரிப்பு செயல்களை முடித்துள்ளார்.",
           "health":"எனது சமீபத்திய பதிவு செய்யப்பட்ட ஆரோக்கியக் குறிப்பு: {summary}",
           "empty":"எனது பயணம் இப்போதுதான் தொடங்குகிறது. சரிபார்க்கப்பட்ட பராமரிப்பு செயல்களைச் சேர்க்கவும்."},
    "te": {"hello":"నమస్కారం {name}! నేను మీ {tree} చెట్టును.",
           "adopted":"నా దత్తత ప్రయాణం {date}న ప్రారంభమైంది.",
           "care":"నా సంరక్షకుడు {count} నమోదు చేసిన సంరక్షణ పనులను పూర్తి చేశారు.",
           "health":"నా తాజా నమోదు చేసిన ఆరోగ్య పరిశీలన: {summary}",
           "empty":"నా ప్రయాణం ఇప్పుడే ప్రారంభమైంది. ధృవీకరించిన సంరక్షణ పనులను జోడించండి."},
    "ml": {"hello":"നമസ്കാരം {name}! ഞാൻ നിങ്ങളുടെ {tree} മരമാണ്.",
           "adopted":"എന്റെ ദത്തെടുക്കൽ യാത്ര {date}-ന് ആരംഭിച്ചു.",
           "care":"എന്റെ രക്ഷാധികാരി രേഖപ്പെടുത്തിയ {count} പരിചരണ പ്രവർത്തനങ്ങൾ പൂർത്തിയാക്കി.",
           "health":"എന്റെ ഏറ്റവും പുതിയ ആരോഗ്യ നിരീക്ഷണം: {summary}",
           "empty":"എന്റെ യാത്ര ഇപ്പോൾ ആരംഭിക്കുന്നു. സ്ഥിരീകരിച്ച പരിചരണ പ്രവർത്തനങ്ങൾ ചേർക്കുക."},
    "mr": {"hello":"नमस्कार {name}! मी तुमचे {tree} झाड आहे.",
           "adopted":"माझा दत्तक प्रवास {date} रोजी सुरू झाला.",
           "care":"माझ्या पालकाने {count} नोंदवलेल्या देखभाल कृती पूर्ण केल्या आहेत.",
           "health":"माझे नवीनतम नोंदवलेले आरोग्य निरीक्षण: {summary}",
           "empty":"माझा प्रवास नुकताच सुरू झाला आहे. माझी डायरी वाढवण्यासाठी सत्यापित देखभाल कृती जोडा."},
    "bn": {"hello":"নমস্কার {name}! আমি আপনার {tree} গাছ।",
           "adopted":"আমার দত্তক যাত্রা {date} তারিখে শুরু হয়েছিল।",
           "care":"আমার অভিভাবক {count}টি নথিভুক্ত পরিচর্যা কাজ সম্পন্ন করেছেন।",
           "health":"আমার সর্বশেষ নথিভুক্ত স্বাস্থ্য পর্যবেক্ষণ: {summary}",
           "empty":"আমার যাত্রা সবে শুরু হয়েছে। আমার ডায়েরি বাড়াতে যাচাইকৃত পরিচর্যা কাজ যোগ করুন।"}
}

@router.get("/trees/{tree_id}/voice-diary")
def tree_voice_diary(tree_id: int, language: str = Query("en"), db: Session = Depends(get_db)):
    """Build a multilingual diary strictly from stored adoption, verified-care and health records."""
    if language not in DIARY_TEXT:
        raise HTTPException(400, "Unsupported diary language.")
    tree = get_tree_or_404(db, tree_id)
    words = DIARY_TEXT[language]
    guardians = sorted(tree.guardians, key=lambda g: g.start_date)
    lines = []
    if guardians:
        g = guardians[-1]
        name = (g.guardian_name or "guardian").split()[0] if g.show_name else "guardian"
        lines.append(words["hello"].format(name=name, tree=tree.common_name))
        lines.append(words["adopted"].format(date=g.start_date.strftime("%d %b %Y")))
        verified = (db.query(TreeTask).filter(TreeTask.tree_id == tree_id,
                    TreeTask.guardian_id == g.id, TreeTask.status == "done",
                    TreeTask.verify_status == "verified").count())
        if verified:
            lines.append(words["care"].format(count=verified))
        obs = (db.query(HealthObservation).filter(HealthObservation.tree_id == tree_id)
               .order_by(HealthObservation.observed_at.desc()).first())
        if obs:
            # Stored observation is factual content; do not generate a diagnosis.
            lines.append(words["health"].format(summary=obs.summary))
        if verified == 0 and not obs:
            lines.append(words["empty"])
    else:
        lines.append(words["hello"].format(name="friend", tree=tree.common_name))
        lines.append(words["empty"])
    return {"tree_id": tree.id, "tree_name": tree.common_name, "language": language,
            "script": " ".join(lines), "facts_only": True,
            "verified_care_count": verified if guardians else 0}

@router.get("/recommendations/trees")
def recommend_trees(lat: Optional[float] = Query(None, ge=-90, le=90),
                    lng: Optional[float] = Query(None, ge=-180, le=180),
                    radius_m: float = Query(20000, ge=50, le=50000),
                    species: Optional[str] = None, care_day: Optional[str] = None,
                    duration_months: int = Query(3, ge=0, le=12),
                    db: Session = Depends(get_db)):
    """Explainable matching over available trees; no AI-generated or invented attributes."""
    rows = db.query(Tree).order_by(Tree.created_at.desc()).limit(500).all()
    now = _now()
    results = []
    for tree in rows:
        active = active_guardians(tree, now)
        if len(active) >= 3 or main_guardian_of(tree, now) is not None:
            continue
        distance = None
        if lat is not None and lng is not None:
            distance = haversine_m(lat, lng, tree.latitude, tree.longitude)
            if distance > radius_m:
                continue
        score = 0
        reasons = []
        if distance is not None:
            score += max(0, 40 - int(distance / max(radius_m, 1) * 40))
            reasons.append(f"{round(distance/1000,1)} km from your selected location")
        if species and species.lower() in (tree.common_name or "").lower():
            score += 30
            reasons.append("matches your preferred tree species")
        if care_day:
            score += 10
            reasons.append("you can review the care schedule before adopting")
        if duration_months in (1,3,6,12):
            score += 10
            reasons.append(f"supports your selected {duration_months}-month adoption preference")
        if not reasons:
            reasons.append("available for adoption")
        item = tree_dict(tree, db=db)
        item.update({"match_score": min(score, 100), "match_reasons": reasons,
                     "distance_m": round(distance,1) if distance is not None else None,
                     "available_guardian_slots": max(0, 3-len(active))})
        results.append(item)
    results.sort(key=lambda x: (x["match_score"], -(x["distance_m"] or 0)), reverse=True)
    return results[:30]




@router.post("/trees/{tree_id}/task-swap-requests/{request_id}/cancel")
def cancel_task_swap(tree_id: int, request_id: int,
        x_guardian_token: Optional[str] = Header(None), db: Session = Depends(get_db)):
    """Only the sender may cancel a still-pending swap request."""
    requester = require_guardian(db, tree_id, x_guardian_token)
    req = db.query(TaskSwapRequest).filter(
        TaskSwapRequest.id == request_id, TaskSwapRequest.tree_id == tree_id,
        TaskSwapRequest.requester_guardian_id == requester.id).first()
    if not req:
        raise HTTPException(404, "Swap request not found.")
    if req.status != "pending":
        raise HTTPException(409, "Only a pending request can be cancelled.")
    req.status = "cancelled"
    req.responded_at = _now()
    db.commit()
    return {"status": "cancelled", "message": "Swap request cancelled. Tasks were not changed."}


@router.post("/task-help-requests/{request_id}/cancel")
def cancel_task_help(request_id: int, user: Optional[User] = Depends(current_user),
        db: Session = Depends(get_db)):
    """Only the original requester may cancel before the helper accepts."""
    if not user:
        raise HTTPException(401, "Please sign in to cancel this request.")
    req = db.get(TaskHelpRequest, request_id)
    if not req or req.requester_user_id != user.id:
        raise HTTPException(404, "Help request not found.")
    if req.status != "pending":
        raise HTTPException(409, "Only a pending help request can be cancelled.")
    req.status = "cancelled"
    req.responded_at = _now()
    db.commit()
    return {"status": "cancelled", "message": "Help request cancelled. No task was assigned."}


@router.get("/task-help-requests/sent")
def task_help_sent(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    if not user:
        raise HTTPException(401, "Please sign in to view sent requests.")
    rows = db.query(TaskHelpRequest).filter(
        TaskHelpRequest.requester_user_id == user.id
    ).order_by(TaskHelpRequest.created_at.desc()).limit(50).all()
    result = []
    for req in rows:
        tree, task, recipient = db.get(Tree, req.tree_id), db.get(TreeTask, req.task_id), db.get(User, req.recipient_user_id)
        if tree and task and recipient:
            result.append({"id": req.id, "tree_id": tree.id, "tree_name": tree.common_name,
                "task_title": task.title, "recipient_name": recipient.display_name or recipient.name,
                "status": req.status, "created_at": req.created_at.isoformat()})
    return result


# ---------- nearby task help for single-guardian trees ----------
class TaskHelpCreate(BaseModel):
    task_id: int = Field(..., gt=0)
    recipient_user_id: int = Field(..., gt=0)

@router.get("/trees/{tree_id}/task-helpers")
def nearby_task_helpers(tree_id: int, task_id: int = Query(..., gt=0), x_guardian_token: Optional[str] = Header(None),
                        user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Return full public cards for other active guardians and nearby guardians of other trees."""
    t = get_tree_or_404(db, tree_id)
    g = require_guardian(db, tree_id, x_guardian_token)
    # The per-guardianship token is the dashboard's authorization credential.
    # Do not additionally require the browser's account cookie: this broke the chooser
    # when a valid saved guardian token existed but the auth cookie had expired.
    authenticated_user = user
    user = db.get(User, g.user_id) if g.user_id else authenticated_user
    requester_user_id = g.user_id or (authenticated_user.id if authenticated_user else None)
    requester_names = {" ".join((g.guardian_name or "").casefold().split())}
    if user:  # the account linked to this guardianship (falls back to the logged-in user for legacy rows)
        requester_names.update({" ".join((user.name or "").casefold().split()),
                                " ".join((user.display_name or "").casefold().split())})
    requester_names.discard("")
    task = db.query(TreeTask).filter(TreeTask.id == task_id, TreeTask.tree_id == tree_id,
        TreeTask.guardian_id == g.id, TreeTask.status == "pending").first()
    if not task:
        raise HTTPException(404, "Choose one of your pending tasks first.")

    now = _now()
    registered_guardians = sorted(list(t.guardians), key=lambda item: (item.start_date, item.id))
    # Exclude both this guardianship and every guardianship linked to the
    # same signed-in account. A user can have duplicate/legacy guardian rows;
    # those must never be offered as swap recipients for themselves.
    other_guardians = swappable_guardians(db, t, g)
    sent = db.query(TaskSwapRequest).filter(
        TaskSwapRequest.requester_guardian_id == g.id,
        TaskSwapRequest.requester_task_id == task.id).all()
    rejected_ids = {r.target_guardian_id for r in sent if r.status == "rejected"}
    # Assistance is always an independent fallback; it does not depend on swap outcomes.
    nearby_allowed = True

    def profile_card(person, guardian=None, tree=None):
        return {
            "user_id": person.id if person else None,
            "guardian_id": guardian.id if guardian else None,
            "name": ((person.display_name or person.name) if person and person.profile_public else public_name(guardian)),
            "role": role_of(guardian, main_guardian_of(tree or t, now)) if guardian else "Tree guardian",
            "bio": person.bio if person and person.profile_public else None,
            "location": (person.location if person and person.location else ((tree.city or tree.area) if tree else (t.city or t.area))),
            "education": person.education if person and person.profile_public else None,
            "occupation": person.occupation if person and person.profile_public else None,
            "skills": person.skills if person and person.profile_public else None,
            "interests": person.interests if person and person.profile_public else None,
            "profile_photo": person.profile_photo if person and person.profile_public else None,
            "tree_name": tree.common_name if tree else t.common_name,
            "tree_code": tree.tree_code if tree else t.tree_code,
            "has_pending_task": bool(guardian and db.query(TreeTask.id).filter(
                TreeTask.guardian_id == guardian.id, TreeTask.status == "pending").first()),
        }

    same_tree = []
    for other in other_guardians:
        person = db.get(User, other.user_id) if other.user_id else None
        card = profile_card(person, other, t)
        prior = [r for r in sent if r.target_guardian_id == other.id]
        latest = max(prior, key=lambda r: r.id) if prior else None
        # Same kind as the task being offered: this is exactly the task the swap will hand over.
        their_task = pending_task_of_kind(db, other.id, task.kind)
        card.update({
            # Every guardian (main or co) is offered the same details about every other guardian.
            "swap_state": latest.status if latest else None,   # pending / rejected / accepted / cancelled
            "has_pending_task": their_task is not None,
            "watering_day": current_watering_day(db, other),
            "guardian_until": other.end_date.isoformat(),
            "their_task": their_task.title if their_task else None,
            "their_task_day": _day_of(their_task) if their_task is not None and their_task.kind == "water" else None,
        })
        same_tree.append(card)

    def norm_place(value):
        return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (value or "").casefold()).split())
    place_values = {norm_place(v) for v in (t.city, t.area, user.location if user else None) if norm_place(v)}
    def same_locality(value):
        candidate = norm_place(value)
        return bool(candidate and any(candidate == p or candidate in p or p in candidate for p in place_values))
    place = t.city or t.area or (user.location if user else "")
    existing_user_ids = {x.user_id for x in registered_guardians if x.user_id}
    nearby_by_user = {}
    if place_values:
        # Nearby guardian discovery is not restricted by adoption "active" status
        # or public-profile visibility. Private profile fields remain masked by
        # profile_card(); only basic guardian/tree context is shown.
        nearby_query = (db.query(Guardian, User, Tree)
            .join(User, User.id == Guardian.user_id)
            .join(Tree, Tree.id == Guardian.tree_id)
            .filter(Guardian.tree_id != tree_id))
        if requester_user_id:
            nearby_query = nearby_query.filter(User.id != requester_user_id)
        rows = nearby_query.all()
        for other_g, person, other_tree in rows:
            if person.id in existing_user_ids or not (same_locality(person.location) or same_locality(other_tree.city) or same_locality(other_tree.area)):
                continue
            if person.id not in nearby_by_user:
                nearby_by_user[person.id] = profile_card(person, other_g, other_tree)
    return {
        "current_guardian_id": g.id,
        "current_user_id": requester_user_id,
        "offered_task_kind": task.kind,
        "offered_task_day": _day_of(task) if task.kind == "water" else None,
        "same_tree_guardians": same_tree,
        "nearby_guardians": list(nearby_by_user.values()),
        "nearby_allowed": nearby_allowed,
        "nearby_message": ("Another guardian of this tree declined your swap. These nearby adopters of other trees can take this task instead; they must accept first."
                           if rejected_ids else
                           "Request temporary care help from an active guardian of another tree. This does not change either adoption or exchange tasks."),
        "any_rejected": bool(rejected_ids),
        "location": t.city or t.area or place or None,
    }

@router.post("/trees/{tree_id}/task-help-requests")
def create_task_help_request(tree_id: int, body: TaskHelpCreate,
        x_guardian_token: Optional[str] = Header(None), user: Optional[User] = Depends(current_user),
        db: Session = Depends(get_db)):
    t = get_tree_or_404(db, tree_id)
    g = require_guardian(db, tree_id, x_guardian_token)
    user = db.get(User, g.user_id) if g.user_id else None
    if not user:
        raise HTTPException(403, "This guardianship is not linked to a registered user account.")
    task = db.query(TreeTask).filter(TreeTask.id == body.task_id, TreeTask.tree_id == tree_id,
              TreeTask.guardian_id == g.id, TreeTask.status == "pending").first()
    if not task:
        raise HTTPException(404, "Pending task not found.")
    # Nearby care assistance is an independent fallback. A requester may use it
    # when same-tree guardians are unavailable, without waiting for every guardian
    # to reject a swap request. The help request never exchanges tasks or ownership.
    recipient = db.get(User, body.recipient_user_id)
    def norm_place(value):
        return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (value or "").casefold()).split())
    allowed_places = {norm_place(v) for v in (t.city, t.area, user.location) if norm_place(v)}
    recipient_place = norm_place(recipient.location if recipient else "")
    same_locality = bool(recipient_place and any(recipient_place == p or recipient_place in p or p in recipient_place for p in allowed_places))
    is_other_tree_guardian = bool(recipient and db.query(Guardian.id).filter(
        Guardian.user_id == recipient.id, Guardian.tree_id != tree_id,
        Guardian.end_date > _now(), Guardian.adoption_status == "active").first())
    if (not recipient or recipient.id == user.id or not recipient.profile_public or
            not same_locality or
            not is_other_tree_guardian):
        raise HTTPException(404, "Choose a public-profile guardian of another tree in the same or matching locality.")
    prior = db.query(TaskHelpRequest).filter(TaskHelpRequest.task_id == task.id, TaskHelpRequest.status == "pending").first()
    if prior:
        raise HTTPException(409, "This task already has a pending help request.")
    req = TaskHelpRequest(tree_id=tree_id, task_id=task.id, requester_guardian_id=g.id,
          requester_user_id=user.id, recipient_user_id=recipient.id)
    db.add(req); db.commit(); db.refresh(req)
    return {"id": req.id, "status": req.status, "message": "Help request sent. The task stays with you until the other person accepts."}

@router.get("/task-help-requests/inbox")
def task_help_inbox(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    if not user:
        raise HTTPException(401, "Please sign in to view task requests.")
    rows = db.query(TaskHelpRequest).filter(TaskHelpRequest.recipient_user_id == user.id,
             TaskHelpRequest.status == "pending").order_by(TaskHelpRequest.created_at.desc()).all()
    result = []
    for r in rows:
        task, tree, requester = db.get(TreeTask, r.task_id), db.get(Tree, r.tree_id), db.get(User, r.requester_user_id)
        if task and tree and requester:
            result.append({
              "id": r.id, "tree_id": tree.id, "tree_name": tree.common_name,
              "tree_code": tree.tree_code, "task_id": task.id, "task_title": task.title,
              "task_description": task.description or task.note or "Please follow the guardian's care instructions.",
              "due_date": task.due_date.isoformat() if task.due_date else None,
              "requester_name": requester.display_name or requester.name,
              "location": tree.city or tree.area,
              "latitude": tree.latitude, "longitude": tree.longitude,
              "map_url": f"https://www.google.com/maps?q={tree.latitude},{tree.longitude}",
              "tree_photo_url": ("/uploads/tree_photos/" + Path(tree.photo_path).name) if tree.photo_path else None
            })
    return result

class TaskHelpResponse(BaseModel):
    accept: bool

@router.post("/task-help-requests/{request_id}/respond")
def respond_task_help(request_id: int, body: TaskHelpResponse,
        user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    if not user:
        raise HTTPException(401, "Please sign in to respond.")
    req = db.get(TaskHelpRequest, request_id)
    if not req or req.recipient_user_id != user.id:
        raise HTTPException(404, "Task request not found.")
    if req.status != "pending":
        raise HTTPException(409, "This request has already been answered.")
    now = _now()
    req.responded_at = now
    if not body.accept:
        req.status = "declined"; db.commit()
        return {"status": "declined", "message": "You declined the task request."}
    tree, task, original = db.get(Tree, req.tree_id), db.get(TreeTask, req.task_id), db.get(Guardian, req.requester_guardian_id)
    if not tree or not task or task.status != "pending" or not original or original.end_date <= now:
        req.status = "declined"; db.commit()
        raise HTTPException(409, "The task is no longer available.")
    # Acceptance creates a linked helper guardianship through the original guardian's remaining term.
    helper = Guardian(tree_id=tree.id, user_id=user.id, guardian_name=user.display_name or user.name,
        role="co", duration_months=original.duration_months, duration_minutes=original.duration_minutes,
        message="Accepted a nearby tree-care task request", show_name=True, owner_token=secrets.token_hex(32),
        start_date=now, end_date=original.end_date, adoption_status="active", watering_day=None)
    db.add(helper); db.flush()
    task.guardian_id = helper.id
    req.helper_guardian_id = helper.id
    req.status = "accepted"
    db.commit()
    return {"status": "accepted", "tree_id": tree.id, "tree_name": tree.common_name,
            "owner_token": helper.owner_token,
            "message": "Help accepted. This task is now in your temporary care-task list. Tree ownership and your own tree tasks are unchanged."}
