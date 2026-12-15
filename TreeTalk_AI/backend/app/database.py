import os
import shutil
from pathlib import Path

from sqlalchemy import URL, create_engine, event, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

BASE_DIR = Path(__file__).resolve().parents[2]
ENV_PATH = BASE_DIR / ".env"


def _load_env():
    """Read .env robustly: any encoding Notepad may use, and override empty system variables."""
    if not ENV_PATH.exists():
        alt = list(BASE_DIR.glob(".env*"))
        print(f"[TreeTalk] .env NOT FOUND at {ENV_PATH}. Files starting with .env here: {[a.name for a in alt]}")
        return
    raw = ENV_PATH.read_bytes()
    # UTF-16 is only plausible when the file starts with a BOM; otherwise a normal UTF-8
    # file whose length happens to be even could be "successfully" mis-decoded as UTF-16.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16", "utf-8-sig", "cp1252")
    else:
        encodings = ("utf-8-sig", "cp1252")
    content = None
    for enc in encodings:
        try:
            content = raw.decode(enc)
            break
        except UnicodeError:
            continue
    if content is None:
        content = raw.decode("utf-8", errors="ignore")
    from io import StringIO
    from dotenv import dotenv_values
    for k, v in dotenv_values(stream=StringIO(content)).items():
        k = (k or "").strip().lstrip("\ufeff")
        v = (v or "").strip().strip("\"'")
        if k and v:
            os.environ[k] = v
    print(f"[TreeTalk] Loaded {ENV_PATH}")


_load_env()


def _data_dir() -> Path:
    """One stable per-user folder for BOTH the SQLite database and uploaded media.

    Keeping it outside the extracted project means a new ZIP reuses the same accounts and
    photos. Override with TREETALK_DATA_DIR.
    """
    override = os.getenv("TREETALK_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return root / "TreeTalkAI"


DATA_DIR = _data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)
# Every route that saves media and the /uploads static mount MUST use this same folder.
UPLOAD_DIR = DATA_DIR / "uploads"
for _folder in ("tree_photos", "profile_photos", "tree_videos"):
    (UPLOAD_DIR / _folder).mkdir(parents=True, exist_ok=True)

# Copy media that older versions kept inside the project folder (never overwrites).
_PROJECT_UPLOAD_DIR = BASE_DIR / "uploads"
if _PROJECT_UPLOAD_DIR.is_dir():
    for _src in _PROJECT_UPLOAD_DIR.rglob("*"):
        if _src.is_file():
            _dst = UPLOAD_DIR / _src.relative_to(_PROJECT_UPLOAD_DIR)
            if not _dst.exists():
                _dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(_src, _dst)


def _make_engine():
    """Use MySQL when it is configured and reachable, otherwise fall back to SQLite."""
    if os.getenv("DB_HOST") and os.getenv("DB_NAME"):
        url = URL.create(
            drivername="mysql+pymysql",
            username=os.getenv("DB_USER"),
            password=os.getenv("DB_PASSWORD"),
            host=os.getenv("DB_HOST"),
            port=int(os.getenv("DB_PORT", 3306)),
            database=os.getenv("DB_NAME"),
        )
        try:
            eng = create_engine(url, pool_pre_ping=True)
            with eng.connect():
                pass
            print("[TreeTalk] Database: MySQL")
            return eng
        except Exception as exc:
            print(f"[TreeTalk] MySQL unavailable ({exc.__class__.__name__}). Falling back to SQLite.")
    stable_db = DATA_DIR / "treetalk.db"

    # One-time migration from the older project-local database, if present.
    legacy_db = BASE_DIR / "treetalk.db"
    if not stable_db.exists() and legacy_db.exists():
        shutil.copy2(legacy_db, stable_db)
        print(f"[TreeTalk] Migrated existing SQLite database to {stable_db}")

    print(f"[TreeTalk] Database: SQLite ({stable_db})")
    eng = create_engine(
        f"sqlite:///{stable_db.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(eng, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        # WAL lets the background completion worker and web requests use the file together
        # without "database is locked" errors; busy_timeout waits instead of failing at once.
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return eng


engine = _make_engine()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Columns added after the first release. create_all() creates new tables but never
# alters existing ones, so add any missing columns to databases made by older versions.
_NEW_COLUMNS = {
    "users": [
        ("age", "INTEGER"),
        ("display_name", "VARCHAR(80)"),
        ("bio", "VARCHAR(500)"),
        ("location", "VARCHAR(120)"),
        ("education", "VARCHAR(160)"),
        ("occupation", "VARCHAR(120)"),
        ("skills", "VARCHAR(300)"),
        ("interests", "VARCHAR(300)"),
        ("profile_photo", "VARCHAR(255)"),
        ("profile_public", "BOOLEAN NOT NULL DEFAULT 1"),
    ],
    "trees": [
        ("area", "VARCHAR(120)"),
        ("created_by_user_id", "INTEGER"),
        ("city", "VARCHAR(120)"),
        ("cut_reported_at", "DATETIME"),
    ],
    "guardians": [
        ("user_id", "INTEGER"),
        ("show_name", "BOOLEAN NOT NULL DEFAULT 1"),
        ("role", "VARCHAR(10) NOT NULL DEFAULT 'co'"),
        ("owner_token", "VARCHAR(64)"),
        ("adoption_status", "VARCHAR(20) NOT NULL DEFAULT 'active'"),
        ("completed_at", "DATETIME"),
        ("thank_you_letter", "TEXT"),
        ("ai_tree_history", "TEXT"),
        ("completion_ai_status", "VARCHAR(20) NOT NULL DEFAULT 'pending'"),
        ("duration_minutes", "INTEGER"),
        ("completion_ai_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("completion_ai_last_attempt", "DATETIME"),
        ("thank_you_video_path", "VARCHAR(255)"),
        ("thank_you_video_language", "VARCHAR(8)"),
        ("thank_you_video_personality", "VARCHAR(20)"),
        ("watering_day", "VARCHAR(12)"),
        ("inactive_warned_at", "DATETIME"),
        ("release_reason", "VARCHAR(20)"),
    ],
    "task_swap_requests": [
        # Existing rows default to "seen" so old answers do not pop up after the upgrade.
        ("requester_notice_seen", "BOOLEAN NOT NULL DEFAULT 1"),
    ],
    "tree_tasks": [
        ("taken_at", "DATETIME"),
        ("proof_hash", "VARCHAR(32)"),
        ("verify_status", "VARCHAR(20)"),
        ("verify_note", "VARCHAR(500)"),
        ("unable_to_complete_at", "DATETIME"),
    ],
}


def _column_ddl(col) -> str:
    """CREATE-style type for a model column, for ALTER TABLE on databases made by older versions."""
    from sqlalchemy import Boolean, Text
    ddl = col.type.compile(dialect=engine.dialect)
    # SQLite and MySQL cannot add a NOT NULL column without a constant default, and MySQL
    # TEXT columns cannot have a default at all: fall back to a nullable column there.
    default = col.default.arg if (col.default is not None and getattr(col.default, "is_scalar", False)) else None
    if col.nullable or default is None or isinstance(col.type, Text):
        return ddl
    if isinstance(default, bool) or isinstance(col.type, Boolean):
        return f"{ddl} NOT NULL DEFAULT {1 if default else 0}"
    if isinstance(default, (int, float)):
        return f"{ddl} NOT NULL DEFAULT {default}"
    return f"{ddl} NOT NULL DEFAULT '{str(default).replace(chr(39), chr(39) * 2)}'"


def _ensure_model_columns():
    """Safety net: add ANY column the models define but an older database lacks.

    create_all() never alters existing tables, so a column added to a model in a later
    release (and forgotten in _NEW_COLUMNS) would make every query on that table fail.
    """
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or col.primary_key:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {_column_ddl(col)}"))
            print(f"[TreeTalk] Migrated: added {table.name}.{col.name}")


def ensure_columns():
    insp = inspect(engine)
    for table, cols in _NEW_COLUMNS.items():
        if not insp.has_table(table):
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        for name, ddl in cols:
            if name not in have:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                print(f"[TreeTalk] Migrated: added {table}.{name}")
                if name in {"user_id", "created_by_user_id"}:
                    # Add an index on the new nullable relationship column for legacy databases.
                    index_name = f"ix_{table}_{name}"
                    existing_indexes = {idx["name"] for idx in inspect(engine).get_indexes(table)}
                    if index_name not in existing_indexes:
                        with engine.begin() as conn:
                            conn.execute(text(f"CREATE INDEX {index_name} ON {table} ({name})"))
                if (table, name) == ("guardians", "role"):
                    # Older databases had equal guardians: the first one on each tree becomes its main guardian.
                    with engine.begin() as conn:
                        conn.execute(text(
                            "UPDATE guardians SET role = 'main' WHERE id IN "
                            "(SELECT m FROM (SELECT MIN(id) AS m FROM guardians GROUP BY tree_id) x)"
                        ))
    _ensure_model_columns()
