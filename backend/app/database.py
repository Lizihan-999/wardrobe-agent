from __future__ import annotations

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from .config import settings
from .models import Base

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False, "timeout": 5},
    poolclass=NullPool,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragmas(dbapi_conn, _connection_record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

_PARTIAL_INDEXES = [
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_rule_key ON pitfall_rules(user_id, rule_key)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_session_candidate ON wardrobe_items(user_id, source_session_id, candidate_id) WHERE source_session_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_request_id ON consult_sessions(user_id, request_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_bacao_session ON saving_records(user_id, session_id) WHERE record_type = 'bacao' AND session_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_return_session ON saving_records(user_id, session_id) WHERE record_type = 'return' AND session_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_return_item ON saving_records(user_id, wardrobe_item_id) WHERE record_type = 'return' AND wardrobe_item_id IS NOT NULL AND voided_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_idempotency ON idempotency_records(user_id, idempotency_key)",
]


def init_db() -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for ddl in _PARTIAL_INDEXES:
            conn.execute(text(ddl))
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(model_calls)")).all()}
        if "latency_ms" not in cols:
            conn.execute(text("ALTER TABLE model_calls ADD COLUMN latency_ms INTEGER"))
        if "error_code" not in cols:
            conn.execute(text("ALTER TABLE model_calls ADD COLUMN error_code VARCHAR(64)"))
        if "retry_count" not in cols:
            conn.execute(text("ALTER TABLE model_calls ADD COLUMN retry_count INTEGER DEFAULT 0"))
        if "telemetry_json" not in cols:
            conn.execute(text("ALTER TABLE model_calls ADD COLUMN telemetry_json JSON"))
        profile_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(user_profiles)")).all()}
        if "sizing_updated_at" not in profile_cols:
            conn.execute(text("ALTER TABLE user_profiles ADD COLUMN sizing_updated_at DATETIME"))
