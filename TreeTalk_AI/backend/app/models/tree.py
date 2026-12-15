from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from ..database import Base


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Tree(Base):
    __tablename__ = "trees"

    id = Column(Integer, primary_key=True, index=True)
    tree_code = Column(String(20), unique=True, index=True, nullable=False)
    common_name = Column(String(120), nullable=False)
    scientific_name = Column(String(160), nullable=False)
    confidence = Column(Float, nullable=False, default=0)
    height_m = Column(Float, nullable=True)
    age_years = Column(Integer, nullable=True)
    age_basis = Column(String(255), nullable=True)
    latitude = Column(Float, index=True, nullable=False)
    longitude = Column(Float, index=True, nullable=False)
    area = Column(String(120), nullable=True)
    city = Column(String(120), nullable=True)
    photo_path = Column(String(255), nullable=True)
    image_hash = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    # Nullable for legacy/imported trees; newly registered trees link to their account.
    created_by_user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    # Set when a verified "tree was cut" report ends every guardianship of this tree.
    cut_reported_at = Column(DateTime, nullable=True)

    creator = relationship("User", back_populates="registered_trees", foreign_keys=[created_by_user_id])
    guardians = relationship(
        "Guardian",
        back_populates="tree",
        cascade="all, delete-orphan",
        order_by="Guardian.created_at.desc()",
    )


class Guardian(Base):
    __tablename__ = "guardians"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    # Nullable for adoptions made before login/account linking was introduced.
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    guardian_name = Column(String(80), nullable=False)
    # "main" = the lead guardian of the tree; "co" = additional co-guardian.
    # A tree has at most one active main guardian at a time.
    role = Column(String(10), nullable=False, default="co")
    duration_months = Column(Integer, nullable=False)  # 0 means a short testing adoption
    duration_minutes = Column(Integer, nullable=True)
    message = Column(Text, nullable=True)
    # Privacy: when False the guardian appears publicly as "Anonymous guardian".
    show_name = Column(Boolean, nullable=False, default=True)
    # Secret held by the guardian's device; required to open the care dashboard.
    owner_token = Column(String(64), index=True, nullable=True)
    start_date = Column(DateTime, default=utcnow, nullable=False)
    end_date = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    adoption_status = Column(String(20), nullable=False, default="active")
    completed_at = Column(DateTime, nullable=True)
    thank_you_letter = Column(Text, nullable=True)
    ai_tree_history = Column(Text, nullable=True)
    completion_ai_status = Column(String(20), nullable=False, default="pending")
    completion_ai_attempts = Column(Integer, nullable=False, default=0)
    completion_ai_last_attempt = Column(DateTime, nullable=True)
    thank_you_video_path = Column(String(255), nullable=True)
    thank_you_video_language = Column(String(8), nullable=True)
    thank_you_video_personality = Column(String(20), nullable=True)
    watering_day = Column(String(12), nullable=True)
    # Inactive-guardian handling: when the warning was issued, and why a guardianship ended early.
    inactive_warned_at = Column(DateTime, nullable=True)
    release_reason = Column(String(20), nullable=True)  # "inactive" when released for neglecting tasks

    tree = relationship("Tree", back_populates="guardians")
    user = relationship("User", back_populates="adoptions", foreign_keys=[user_id])
    tasks = relationship("TreeTask", back_populates="guardian", cascade="all, delete-orphan")


class TreeTask(Base):
    __tablename__ = "tree_tasks"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    guardian_id = Column(Integer, ForeignKey("guardians.id"), index=True, nullable=False)
    kind = Column(String(20), nullable=False)  # water | photo | branches | disease
    title = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String(10), nullable=False, default="pending")  # pending | done
    unable_to_complete_at = Column(DateTime, nullable=True)  # guardian self-reported inability; does not change assignment or due date
    due_date = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    note = Column(String(500), nullable=True)
    flagged = Column(Boolean, nullable=False, default=False)  # guardian reported something worrying
    photo_path = Column(String(255), nullable=True)
    # Proof verification: when the photo was really taken, its fingerprint (to catch reuse),
    # and the outcome: verified | needs_review | unchecked.
    taken_at = Column(DateTime, nullable=True)
    proof_hash = Column(String(32), index=True, nullable=True)
    verify_status = Column(String(20), nullable=True)
    verify_note = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    guardian = relationship("Guardian", back_populates="tasks")


class User(Base):
    """A registered account (sign up / log in)."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(80), nullable=False)
    email = Column(String(254), unique=True, index=True, nullable=False)
    age = Column(Integer, nullable=True)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    display_name = Column(String(80), nullable=True)
    bio = Column(String(500), nullable=True)
    location = Column(String(120), nullable=True)
    education = Column(String(160), nullable=True)
    occupation = Column(String(120), nullable=True)
    skills = Column(String(300), nullable=True)
    interests = Column(String(300), nullable=True)
    profile_photo = Column(String(255), nullable=True)
    profile_public = Column(Boolean, nullable=False, default=True)

    sessions = relationship("AuthSession", back_populates="user", cascade="all, delete-orphan")
    registered_trees = relationship("Tree", back_populates="creator", foreign_keys="Tree.created_by_user_id")
    adoptions = relationship("Guardian", back_populates="user", foreign_keys="Guardian.user_id")


class AuthSession(Base):
    """A logged-in browser. Only a hash of the session token is stored."""
    __tablename__ = "auth_sessions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)

    user = relationship("User", back_populates="sessions")


class HealthObservation(Base):
    """AI-assisted visible health observations from periodic guardian photographs."""
    __tablename__ = "health_observations"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    guardian_id = Column(Integer, ForeignKey("guardians.id"), index=True, nullable=False)
    photo_path = Column(String(255), nullable=False)
    summary = Column(Text, nullable=False)
    signs_json = Column(Text, nullable=False, default="[]")
    suggestions_json = Column(Text, nullable=False, default="[]")
    confidence = Column(String(30), nullable=True)
    observed_at = Column(DateTime, default=utcnow, nullable=False)


class PasswordResetCode(Base):
    """Short-lived, single-use password reset verification code."""
    __tablename__ = "password_reset_codes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    code_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class TaskHelpRequest(Base):
    """A nearby registered user can accept a one-off tree-care task request."""
    __tablename__ = "task_help_requests"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    task_id = Column(Integer, ForeignKey("tree_tasks.id"), index=True, nullable=False)
    requester_guardian_id = Column(Integer, ForeignKey("guardians.id"), index=True, nullable=False)
    requester_user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    recipient_user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    status = Column(String(20), nullable=False, default="pending")  # pending/accepted/declined/cancelled/cancelled
    created_at = Column(DateTime, default=utcnow, nullable=False)
    responded_at = Column(DateTime, nullable=True)
    helper_guardian_id = Column(Integer, ForeignKey("guardians.id"), nullable=True)


class TaskSwapRequest(Base):
    """A two-guardian task exchange that only takes effect after acceptance."""
    __tablename__ = "task_swap_requests"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    requester_guardian_id = Column(Integer, ForeignKey("guardians.id"), index=True, nullable=False)
    target_guardian_id = Column(Integer, ForeignKey("guardians.id"), index=True, nullable=False)
    requester_task_id = Column(Integer, ForeignKey("tree_tasks.id"), index=True, nullable=False)
    target_task_id = Column(Integer, ForeignKey("tree_tasks.id"), index=True, nullable=False)
    status = Column(String(20), nullable=False, default="pending")  # pending/accepted/rejected/cancelled
    created_at = Column(DateTime, default=utcnow, nullable=False)
    responded_at = Column(DateTime, nullable=True)
    # False until the requester has dismissed the "accepted / declined" notice.
    requester_notice_seen = Column(Boolean, nullable=False, default=True)


class TreePhoto(Base):
    """Reference photographs of a tree (taken at registration) and evidence photos from a cut report.

    The image file lives in the uploads folder (like every other photo in the app); this row keeps
    its path, a SHA-256 and a perceptual hash so later photos can be compared with it.
    """
    __tablename__ = "tree_reference_photos"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    phase = Column(String(20), nullable=False, default="registration")  # registration | cut_report
    kind = Column(String(20), nullable=False)  # main | side | full | surrounding | cut
    slot = Column(Integer, nullable=False, default=1)  # 1 or 2 for the two surroundings photos
    file_path = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    dhash = Column(String(64), nullable=False)
    report_id = Column(Integer, ForeignKey("tree_cut_reports.id"), index=True, nullable=True)
    uploaded_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class TreeCutReport(Base):
    """A "this tree has been cut" report and the outcome of comparing its photos with registration."""
    __tablename__ = "tree_cut_reports"

    id = Column(Integer, primary_key=True, index=True)
    tree_id = Column(Integer, ForeignKey("trees.id"), index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    status = Column(String(20), nullable=False)  # verified | rejected
    matched_count = Column(Integer, nullable=False, default=0)
    detail_json = Column(Text, nullable=False, default="[]")
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    distance_m = Column(Float, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
