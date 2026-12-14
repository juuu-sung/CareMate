"""Data lifecycle operations. Caller owns the transaction unless explicitly noted."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.guardian_link import GuardianLink
from app.models.user import User
from app.rules.code_generator import generate_link_code
from app.services.agent_session_service import session_prefix
from app.services.file_upload import UPLOAD_ROOT_DIR
from app.services.password_service import verify_password
from app.services.privacy_service import retention_days, revoke_sharing_on_disconnect


def _remove_threads(db: Session, condition: str, values: dict) -> int:
    # Only remove checkpoint IDs registered by this application, never the whole store.
    query = f"""SELECT t.thread_id FROM schedule_graph_threads t
                JOIN schedule_graph_sessions s ON s.session_id = t.session_id
                WHERE {condition}"""
    inspector = inspect(db.connection())
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        if inspector.has_table(table):
            db.execute(text(f"DELETE FROM {table} WHERE thread_id IN ({query})"), values)
    return db.execute(text(f"DELETE FROM schedule_graph_threads WHERE thread_id IN ({query})"), values).rowcount


def _remove_sessions(db: Session, condition: str, values: dict) -> int:
    query = f"SELECT s.session_id FROM schedule_graph_sessions s WHERE {condition}"
    _remove_threads(db, condition, values)
    db.execute(text(f"DELETE FROM schedule_graph_requests WHERE session_id IN ({query})"), values)
    return db.execute(text(f"DELETE FROM schedule_graph_sessions WHERE session_id IN ({query})"), values).rowcount


def purge_expired(db: Session, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    cuts = {key: now - timedelta(days=days) for key, days in retention_days().items()}
    cuts["daily"] = cuts["health"].astimezone(ZoneInfo("Asia/Seoul")).date()
    cuts["session"] = now - timedelta(minutes=settings.agent_session_ttl_minutes)
    cuts["transcript"] = max(cuts["health"], cuts["chat"])
    # Constants only. No request data is interpolated into SQL.
    statements = {
        "locations": "DELETE FROM locations WHERE captured_at < :location",
        "location_alerts": """DELETE FROM alerts WHERE type IN ('location_request', 'location_stale', 'safety_zone_exit')
                              AND created_at < :location""",
        "chats": "DELETE FROM chat_logs WHERE created_at < :chat",
        "agent_sessions": "DELETE FROM agent_sessions WHERE updated_at < :session",
        "transcripts": """UPDATE voice_utterances SET transcript = NULL
                          WHERE recorded_at < :transcript AND transcript IS NOT NULL""",
        "analyses": """DELETE FROM voice_health_analyses WHERE utterance_id IN
                       (SELECT id FROM voice_utterances WHERE recorded_at < :health)""",
        "utterances": "DELETE FROM voice_utterances WHERE recorded_at < :health",
        "daily_scores": "DELETE FROM daily_health_analyses WHERE analysis_date < :daily",
        "heart_rates": "DELETE FROM elder_heart_rates WHERE measured_at < :health",
        "access": "DELETE FROM privacy_access_events WHERE created_at < :access",
        "outbox": """DELETE FROM schedule_graph_outbox WHERE execution_id IN
                     (SELECT execution_id FROM schedule_graph_executions WHERE created_at < :chat)""",
        "executions": "DELETE FROM schedule_graph_executions WHERE created_at < :chat",
        "requests": "DELETE FROM schedule_graph_requests WHERE created_at < :chat",
    }
    result = {key: db.execute(text(sql), cuts).rowcount for key, sql in statements.items()}
    result["threads"] = _remove_threads(db, "s.thread_id <> t.thread_id AND t.created_at < :chat", cuts)
    result["graph_sessions"] = _remove_sessions(db, "s.updated_at < :chat", cuts)
    return result


def delete_account(db: Session, actor_id: str, password: str) -> None:
    user = db.scalar(select(User).where(User.id == actor_id).with_for_update())
    if not user or not verify_password(password, user.password_hash):
        raise HTTPException(403, "현재 비밀번호를 확인해 주세요.")

    values = {"id": actor_id, "prefix": session_prefix(actor_id) + "%"}
    if user.role == "elder":
        _remove_sessions(db, "s.elder_user_id = :id", values)
        db.execute(text("""INSERT INTO privacy_pending_files (image_path)
                           SELECT DISTINCT image_path FROM care_documents WHERE elder_user_id = :id
                           ON CONFLICT (image_path) DO NOTHING"""), values)
        for table in ("schedule_graph_outbox", "schedule_graph_executions", "voice_health_analyses",
                      "voice_utterances", "daily_health_analyses", "elder_heart_rates", "care_documents",
                      "letters", "push_tokens", "guardian_links"):
            db.execute(text(f"DELETE FROM {table} WHERE elder_user_id = :id"), values)
        for table in ("alerts", "locations", "safety_zones", "medication_logs", "medications",
                      "schedules", "chat_logs", "care_profiles", "check_ins"):
            db.execute(text(f"DELETE FROM {table} WHERE senior_user_id = :id"), values)
        db.execute(text("DELETE FROM agent_sessions WHERE session_id LIKE :prefix"), values)
        db.execute(text("DELETE FROM elder_profiles WHERE user_id = :id"), values)
    elif user.role == "guardian":
        # A guardian leaving must not remove the elder's account, medication or schedules.
        links = db.scalars(select(GuardianLink).filter_by(guardian_user_id=actor_id).with_for_update()).all()
        for link in links:
            revoke_sharing_on_disconnect(db, link.elder_user_id)
            _remove_sessions(db, "s.elder_user_id = :elder AND s.requester_role = 'guardian'",
                             {"elder": link.elder_user_id})
            db.execute(text("DELETE FROM chat_logs WHERE senior_user_id = :elder AND requester_role = 'guardian'"),
                       {"elder": link.elder_user_id})
            db.execute(text("DELETE FROM agent_sessions WHERE session_id LIKE :prefix"),
                       {"prefix": session_prefix(link.elder_user_id) + "guardian:%"})
            link.guardian_user_id = None
            link.is_used = False
            link.link_code = generate_link_code()
        db.flush()
        db.execute(text("DELETE FROM letters WHERE guardian_user_id = :id"), values)
    else:
        raise HTTPException(403, "탈퇴할 수 없는 계정입니다.")
    db.execute(text("DELETE FROM push_tokens WHERE user_id = :id"), values)
    # Auth sessions and consent records cascade. Guardian names are detached from prior audit records.
    db.delete(user)
    db.commit()


def process_pending_files(db: Session, limit: int = 100) -> int:
    """Only unlink generated files inside the upload tree, after the account transaction commits."""
    root = Path(UPLOAD_ROOT_DIR).resolve()
    paths = db.scalars(text("SELECT image_path FROM privacy_pending_files LIMIT :limit"), {"limit": limit}).all()
    count = 0
    for stored in paths:
        try:
            path = Path(stored)
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            if str(UUID(path.stem)) != path.stem:
                continue
            if db.scalar(text("SELECT 1 FROM care_documents WHERE image_path = :path"), {"path": stored}):
                continue
            path.unlink(missing_ok=True)
        except (ValueError, OSError, RuntimeError):
            continue
        db.execute(text("DELETE FROM privacy_pending_files WHERE image_path = :path"), {"path": stored})
        count += 1
    db.commit()
    return count
