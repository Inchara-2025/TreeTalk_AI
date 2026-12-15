from pathlib import Path
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .database import Base, ENV_PATH, UPLOAD_DIR, engine, ensure_columns, SessionLocal
from . import models  # noqa: F401  (registers tables)
from .routes.auth import router as auth_router
from .routes.trees import router as trees_router
from .services.llm import ai_enabled, provider, active_model_info, chat
from .services.tree_video import render_tree_video
from .models import Guardian, Tree, TreeTask
from .services.care import cut_note, period_text
from .services.inactivity import run_inactivity_check

BASE_DIR = Path(__file__).resolve().parents[2]

# Uploaded media lives in database.UPLOAD_DIR (a stable per-user folder shared with every route).

Base.metadata.create_all(bind=engine)
ensure_columns()

print(f"[TreeTalk] AI provider: {provider() or 'NONE (no valid key found)'}")

def _completion_duration(guardian, tree=None):
    if tree is not None and getattr(tree, "cut_reported_at", None):
        return period_text(guardian, tree)
    if getattr(guardian, "duration_minutes", None):
        return f"{guardian.duration_minutes} minute(s)"
    months = guardian.duration_months or 0
    return {1: "1 month", 3: "3 months", 6: "6 months", 12: "1 year"}.get(months, "a short testing period")


def _fallback_completion_docs(tree, guardian, tasks):
    """Create truthful completion documents even when the configured AI is offline."""
    care_lines = []
    for task in tasks:
        when = task.completed_at.strftime("%d %b %Y") if task.completed_at else "date not recorded"
        care_lines.append(f"- {task.title} ({when})" + (f": {task.note}" if task.note else ""))
    care_text = "\n".join(care_lines) if care_lines else "No verified care activities were recorded for this adoption."
    letter = (f"Dear {guardian.guardian_name},\n\n"
              f"Thank you for adopting and caring for {tree.common_name}. Your adoption lasted {_completion_duration(guardian, tree)}. "
              f"Your guardianship began on {guardian.start_date:%d %B %Y} and ended on {guardian.end_date:%d %B %Y}.\n\n"
              f"Recorded verified care activities:\n{care_text}\n\n"
              f"{cut_note(tree) + chr(10) + chr(10) if cut_note(tree) else ''}"
              "Your participation helps build awareness and encourages continued care for trees. Thank you for being part of TreeTalk AI.\n\n"
              "With appreciation,\nTreeTalk AI")
    history = (f"Tree: {tree.common_name} ({tree.scientific_name})\n"
               f"Location: {tree.area or tree.city or 'Not recorded'}\n"
               f"Guardian: {guardian.guardian_name}\n"
               f"Adoption period: {guardian.start_date:%d %B %Y} to {guardian.end_date:%d %B %Y} ({_completion_duration(guardian, tree)})\n\n"
               f"{cut_note(tree) + chr(10) if cut_note(tree) else ''}"
               f"Verified care history:\n{care_text}")
    return letter, history


async def adoption_completion_worker():
    """Expire adoptions and generate completion documents; fall back to factual text if AI is offline."""
    last_inactivity_check = None
    while True:
        db = SessionLocal()
        try:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            expired = db.query(Guardian).filter(Guardian.end_date <= now, Guardian.adoption_status == "active").all()
            for guardian in expired:
                guardian.adoption_status = "completed"
                guardian.completed_at = now
                guardian.completion_ai_status = "pending"
            db.commit()
            # Warn / release inactive guardians (at most every INACTIVE_CHECK_SECONDS, default 300).
            interval = float(os.getenv("INACTIVE_CHECK_SECONDS", "300") or 300)
            if last_inactivity_check is None or (now - last_inactivity_check).total_seconds() >= interval:
                last_inactivity_check = now
                outcome = run_inactivity_check(db, now)
                if outcome["warned"] or outcome["released"]:
                    print(f"[TreeTalk] inactive guardians: {outcome}")
            retry_before = now - timedelta(seconds=60)
            pending = db.query(Guardian).filter(
                Guardian.adoption_status == "completed",
                Guardian.completion_ai_status.in_(["pending", "failed"]),
                (Guardian.completion_ai_last_attempt == None) | (Guardian.completion_ai_last_attempt <= retry_before)
            ).all()
            for guardian in pending:
                tree = db.query(Tree).filter(Tree.id == guardian.tree_id).first()
                if not tree:
                    guardian.completion_ai_status = "failed"
                    db.commit()
                    continue
                guardian.completion_ai_attempts = (guardian.completion_ai_attempts or 0) + 1
                guardian.completion_ai_last_attempt = now
                db.commit()
                tasks = db.query(TreeTask).filter(
                    TreeTask.guardian_id == guardian.id,
                    TreeTask.status == "done",
                    TreeTask.verify_status == "verified"
                ).order_by(TreeTask.completed_at.asc()).all()
                letter, history = _fallback_completion_docs(tree, guardian, tasks)
                facts = "\n".join(
                    f"{task.title}; completed: {task.completed_at.isoformat() if task.completed_at else 'date not recorded'}; note: {task.note or 'none'}"
                    for task in tasks[:30]
                ) or "No verified care activities were recorded."
                prompt = (
                    f"Tree: {tree.common_name} ({tree.scientific_name}); location: {tree.area or tree.city or 'not recorded'}. "
                    f"Guardian: {guardian.guardian_name}. Adoption duration: {_completion_duration(guardian, tree)}. "
                    f"Start: {guardian.start_date.isoformat()}; end: {guardian.end_date.isoformat()}. "
                    f"Verified care records only: {facts}.\n"
                    "Write a complete, heartfelt thank-you LETTER of at least 4 substantial paragraphs (about 180-250 words), "
                    "addressed personally to the guardian. Include the tree's common and scientific names, the adoption "
                    "journey dates and duration, the value of caring for this tree, and verified care activities only. "
                    "If no verified care was recorded, say so kindly without implying tasks were completed. End with "
                    "a warm sign-off from the tree. Then write a separate factual TREE HISTORY of at least 3 paragraphs "
                    "covering species background, ecological importance, local context only when supplied, and the actual "
                    "adoption/care record. " + (("Include this verified fact: " + cut_note(tree) + " ") if cut_note(tree) else "") + "Never invent facts, dates, activities, measurements or outcomes. "
                    "Use exactly these headings: THANK YOU LETTER and TREE HISTORY.")
                try:
                    generated = await asyncio.to_thread(
                        chat,
                        "You write warm, accurate tree-adoption completion documents. Use only supplied facts; do not make assumptions.",
                        [{"role": "user", "content": prompt}]
                    )
                    upper = generated.upper()
                    letter_pos = upper.find("THANK YOU LETTER")
                    history_pos = upper.find("TREE HISTORY")
                    if letter_pos >= 0 and history_pos > letter_pos:
                        ai_letter = generated[letter_pos + len("THANK YOU LETTER"):history_pos].strip(" \n:-")
                        ai_history = generated[history_pos + len("TREE HISTORY"):].strip(" \n:-")
                        # Never persist a short or malformed AI response: use the complete factual template.
                        guardian.thank_you_letter = ai_letter if len(ai_letter) >= 650 and len([p for p in ai_letter.split("\\n\\n") if p.strip()]) >= 3 else letter
                        guardian.ai_tree_history = ai_history if len(ai_history) >= 450 and len([p for p in ai_history.split("\\n\\n") if p.strip()]) >= 3 else history
                        guardian.completion_ai_status = "complete" if guardian.thank_you_letter == ai_letter and guardian.ai_tree_history == ai_history else "template"
                    else:
                        # A malformed AI response must not leave the user without a letter.
                        guardian.thank_you_letter = letter
                        guardian.ai_tree_history = history
                        guardian.completion_ai_status = "template"
                    db.commit()
                except Exception as exc:
                    print(f"[TreeTalk] completion AI unavailable for guardian {guardian.id}; using factual template: {exc!r}")
                    guardian.thank_you_letter = letter
                    guardian.ai_tree_history = history
                    guardian.completion_ai_status = "template"
                    db.commit()

                # Create a default English thank-you video automatically so it is
                # already waiting in the guardian's profile if they do not log back in.
                try:
                    if not guardian.thank_you_video_path:
                        stored = Path(tree.photo_path or "")
                        candidates = [stored] if stored.is_absolute() else [
                            UPLOAD_DIR / "tree_photos" / stored.name,
                            UPLOAD_DIR / stored,
                        ]
                        tree_photo = next((candidate for candidate in candidates if candidate.is_file()), None)
                        if tree_photo:
                            video_dir = UPLOAD_DIR / "tree_videos"
                            filename = f"tree_{tree.id}_guardian_{guardian.id}_en_friendly.mp4"
                            benefits = (
                                f"As a {tree.common_name}, I provide shade, support insects and birds, "
                                "and contribute to a healthier green space."
                            )
                            await asyncio.to_thread(
                                render_tree_video,
                                output=video_dir / filename,
                                tree_name=tree.common_name,
                                guardian_names=[item.guardian_name for item in tree.guardians if item.guardian_name],
                                start_date=guardian.start_date.strftime("%d %b %Y"),
                                end_date=guardian.end_date.strftime("%d %b %Y"),
                                duration=_completion_duration(guardian, tree),
                                care_lines=[],
                                photo_paths=[tree_photo],
                                language="en",
                                personality="friendly",
                                benefits_text=benefits,
                            )
                            guardian.thank_you_video_path = filename
                            guardian.thank_you_video_language = "en"
                            guardian.thank_you_video_personality = "friendly"
                            db.commit()
                except Exception as video_exc:
                    print(f"[TreeTalk] automatic thank-you video deferred for guardian {guardian.id}: {video_exc!r}")
        except Exception as exc:
            db.rollback()
            print(f"[TreeTalk] adoption completion worker error: {exc!r}")
        finally:
            db.close()
        await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = asyncio.create_task(adoption_completion_worker())
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="TreeTalk AI",
    description="A Multilingual Tree Communication and Adoption Platform",
    lifespan=lifespan,
)

app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "frontend" / "static"),
    name="static"
)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

templates = Jinja2Templates(
    directory=BASE_DIR / "frontend" / "templates"
)

app.include_router(auth_router)
app.include_router(trees_router)


@app.get("/")
async def home(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={}
    )


@app.get("/profile/{user_id}")
async def profile_page(request: Request, user_id: int):
    return templates.TemplateResponse(request=request, name="profile.html", context={"user_id": user_id})


@app.get("/health")
async def health():
    return {
        "status": "TreeTalk AI is running",
        "ai_enabled": ai_enabled(),
        "ai_provider": provider(),
        "ai_models": active_model_info(),
        "database": engine.dialect.name,
        "env_file": str(ENV_PATH),
        "env_file_exists": ENV_PATH.exists(),
    }
