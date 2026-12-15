import hashlib
import hmac
import re
import secrets
import time
import os
import smtplib
from email.message import EmailMessage
from datetime import timedelta
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, UploadFile, File, Form
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import UPLOAD_DIR, get_db
from ..models import AuthSession, PasswordResetCode, User, Guardian, Tree
from ..models.tree import utcnow

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE = "tt_session"
SESSION_DAYS = 30
PBKDF2_ROUNDS = 240_000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Very small in-memory brake on password guessing: 6 failures per 10 minutes per email+IP.
_FAILS: dict[str, list[float]] = {}
_WINDOW, _MAX_FAILS = 600, 6


# ---------- password + token helpers ----------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _throttled(key: str) -> bool:
    now = time.time()
    recent = [t for t in _FAILS.get(key, []) if now - t < _WINDOW]
    _FAILS[key] = recent
    return len(recent) >= _MAX_FAILS


def _fail(key: str):
    _FAILS.setdefault(key, []).append(time.time())



def _send_reset_code(email: str, code: str) -> None:
    host = os.getenv("SMTP_HOST")
    username = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASSWORD")
    sender = os.getenv("SMTP_FROM") or username
    if not (host and username and password and sender):
        raise HTTPException(503, "Password reset email is not configured. Please add SMTP_HOST, SMTP_USER, SMTP_PASSWORD and SMTP_FROM to your .env file.")
    msg = EmailMessage()
    msg["Subject"] = "TreeTalk AI password reset code"
    msg["From"] = sender
    msg["To"] = email
    msg.set_content(f"Your TreeTalk AI password reset code is {code}. It expires in 10 minutes. If you did not request this, ignore this email.")
    port = int(os.getenv("SMTP_PORT", "587"))
    try:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.starttls()
            server.login(username, password)
            server.send_message(msg)
    except Exception:
        raise HTTPException(503, "Could not send the reset email. Check your SMTP settings.")


def user_dict(u: User, private: bool = True) -> dict:
    data = {"id": u.id, "name": u.name, "display_name": u.display_name or u.name, "age": u.age,
            "profile_photo": u.profile_photo, "bio": u.bio, "location": u.location,
            "education": u.education, "occupation": u.occupation, "skills": u.skills,
            "interests": u.interests, "profile_public": bool(u.profile_public)}
    if private:
        data["email"] = u.email
    return data


def _start_session(db: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(user_id=user.id, token_hash=_hash_token(token), expires_at=utcnow() + timedelta(days=SESSION_DAYS)))
    db.commit()
    response.set_cookie(
        COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", path="/",
    )


def current_user(tt_session: Optional[str] = Cookie(None), db: Session = Depends(get_db)) -> Optional[User]:
    """The logged-in user, or None. Import this as a dependency to protect other routes later."""
    if not tt_session:
        return None
    s = db.query(AuthSession).filter(AuthSession.token_hash == _hash_token(tt_session)).first()
    if not s:
        return None
    if s.expires_at <= utcnow():
        db.delete(s)
        db.commit()
        return None
    return s.user


# ---------- routes ----------
class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


@router.post("/signup")
def signup(body: SignupIn, response: Response, db: Session = Depends(get_db)):
    name = body.name.strip()
    email = body.email.strip().lower()
    if not name:
        raise HTTPException(422, "Please enter your name.")
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid email address.")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "An account with this email already exists. Please log in instead.")
    user = User(name=name, email=email, password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    _start_session(db, user, response)
    return {"user": user_dict(user)}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    key = f"{email}|{request.client.host if request.client else ''}"
    if _throttled(key):
        raise HTTPException(429, "Too many failed attempts. Please wait a few minutes and try again.")
    user = db.query(User).filter(User.email == email).first()
    # Same message and similar work whether the email exists or not, so accounts can't be probed.
    ok = verify_password(body.password, user.password_hash if user else hash_password("x"))
    if not user or not ok:
        _fail(key)
        raise HTTPException(401, "Incorrect email or password.")
    _FAILS.pop(key, None)
    _start_session(db, user, response)
    return {"user": user_dict(user)}



class ForgotPasswordIn(BaseModel):
    email: str = Field(max_length=254)


class ResetPasswordIn(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/forgot-password")
def forgot_password(body: ForgotPasswordIn, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid email address.")
    user = db.query(User).filter(User.email == email).first()
    # Return the same response for unknown accounts to avoid revealing registered emails.
    if not user:
        return {"message": "If the account exists, a reset code has been sent."}
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.query(PasswordResetCode).filter(PasswordResetCode.user_id == user.id).delete()
    db.add(PasswordResetCode(user_id=user.id, code_hash=_hash_token(code),
                             expires_at=utcnow() + timedelta(minutes=10), attempts=0))
    db.commit()
    # If SMTP is configured, send the code by email. For local development/demo
    # without SMTP, return the one-time code so the feature can be tested.
    smtp_ready = all(os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))
    if smtp_ready:
        try:
            _send_reset_code(email, code)
        except Exception:
            db.query(PasswordResetCode).filter(PasswordResetCode.user_id == user.id).delete()
            db.commit()
            raise
        return {"message": "A reset code has been sent to your email."}
    return {"message": "Email is not configured. Use this demo reset code to continue.", "demo_code": code}


@router.post("/reset-password")
def reset_password(body: ResetPasswordIn, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    reset = db.query(PasswordResetCode).filter(PasswordResetCode.user_id == user.id).first() if user else None
    if not reset or reset.expires_at <= utcnow() or reset.attempts >= 5:
        raise HTTPException(400, "The reset code is invalid or expired. Request a new code.")
    if not hmac.compare_digest(reset.code_hash, _hash_token(body.code)):
        reset.attempts += 1
        db.commit()
        raise HTTPException(400, "Incorrect reset code.")
    user.password_hash = hash_password(body.new_password)
    db.delete(reset)
    # Revoke all existing sessions after a password change.
    db.query(AuthSession).filter(AuthSession.user_id == user.id).delete()
    db.commit()
    return {"message": "Password updated successfully. Please log in with your new password."}

@router.post("/logout")
def logout(response: Response, tt_session: Optional[str] = Cookie(None), db: Session = Depends(get_db)):
    if tt_session:
        db.query(AuthSession).filter(AuthSession.token_hash == _hash_token(tt_session)).delete()
        db.commit()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: Optional[User] = Depends(current_user)):
    return {"user": user_dict(user) if user else None}




@router.get("/my-adoption-memories")
def my_adoption_memories(user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)):
    """Private, permanent adoption documents belonging to the signed-in account."""
    if not user:
        raise HTTPException(401, "Please log in to view your adoption memories.")
    rows = (
        db.query(Guardian, Tree)
        .join(Tree, Guardian.tree_id == Tree.id)
        .filter(Guardian.user_id == user.id)
        .order_by(Guardian.start_date.desc(), Guardian.id.desc())
        .all()
    )
    memories = []
    for guardian, tree in rows:
        memories.append({
            "guardian_id": guardian.id,
            "tree_id": tree.id,
            "tree_code": tree.tree_code,
            "tree_name": tree.common_name,
            "start_date": guardian.start_date.isoformat() if guardian.start_date else None,
            "end_date": guardian.end_date.isoformat() if guardian.end_date else None,
            "status": "completed" if guardian.end_date <= utcnow() else guardian.adoption_status,
            "thank_you_letter": guardian.thank_you_letter,
            "ai_tree_history": guardian.ai_tree_history,
            "completion_ai_status": guardian.completion_ai_status or "pending",
            "video_url": f"/uploads/tree_videos/{guardian.thank_you_video_path}" if guardian.thank_you_video_path else None,
        })
    return {"memories": memories}


@router.put("/profile")
async def update_profile(
    age: Optional[int] = Form(None), bio: str = Form(""), location: str = Form(""),
    occupation: str = Form(""), profile_public: bool = Form(True),
    current_password: str = Form(""), new_password: str = Form(""),
    photo: Optional[UploadFile] = File(None),
    user: Optional[User] = Depends(current_user), db: Session = Depends(get_db)
):
    if not user:
        raise HTTPException(401, "Please log in to edit your profile.")
    if age is not None and not 1 <= age <= 120:
        raise HTTPException(422, "Please enter an age between 1 and 120.")
    if age is not None:
        user.age = age
    user.bio = bio.strip()[:500] or None
    user.location = location.strip()[:120] or None
    user.occupation = occupation.strip()[:120] or None
    user.profile_public = profile_public
    if photo and photo.filename:
        if photo.content_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(415, "Profile photo must be JPG, PNG or WEBP.")
        data = await photo.read()
        if len(data) > 5 * 1024 * 1024:
            raise HTTPException(413, "Profile photo must be 5 MB or smaller.")
        folder = UPLOAD_DIR / "profile_photos"
        folder.mkdir(parents=True, exist_ok=True)
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[photo.content_type]
        filename = f"user_{user.id}_{uuid4().hex}{ext}"
        (folder / filename).write_bytes(data)
        user.profile_photo = f"/uploads/profile_photos/{filename}"
    if new_password:
        if len(new_password) < 8 or len(new_password) > 128:
            raise HTTPException(422, "New password must contain 8 to 128 characters.")
        if not current_password or not verify_password(current_password, user.password_hash):
            raise HTTPException(400, "Enter your correct current password to change it.")
        user.password_hash = hash_password(new_password)
    db.commit()
    db.refresh(user)
    return {"user": user_dict(user)}


@router.get("/profiles/{user_id}")
def public_profile(user_id: int, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.profile_public:
        raise HTTPException(404, "This profile is not available.")
    return {"profile": user_dict(user, private=False)}
