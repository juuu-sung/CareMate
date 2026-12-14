"""Explicit opt-in and minimal records of authenticated guardian access decisions."""
from datetime import timezone

from fastapi import HTTPException, Request
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.privacy import AccessEvent, ConsentEvent
from app.models.user import User
from app.schemas.privacy import OPTIONAL_SCOPES, POLICY_VERSION, SharingScope


def retention_days() -> dict[str, int]:
    return {
        "location": settings.LOCATION_RETENTION_DAYS,
        "chat": settings.CHAT_RETENTION_DAYS,
        "health": settings.HEALTH_RETENTION_DAYS,
        "access": settings.ACCESS_RETENTION_DAYS,
    }


def record_consent(db: Session, user_id: str, scope: str, granted: bool) -> None:
    db.add(ConsentEvent(user_id=user_id, scope=scope, granted=granted, policy_version=POLICY_VERSION))
    db.flush()


def latest_consent(db: Session, user_id: str, scope: str) -> ConsentEvent | None:
    return db.scalar(select(ConsentEvent).filter_by(user_id=user_id, scope=scope)
                     .order_by(ConsentEvent.id.desc()).limit(1))


def has_consent(db: Session, user_id: str, scope: SharingScope) -> bool:
    event = latest_consent(db, user_id, scope)
    return bool(event and event.granted and event.policy_version == POLICY_VERSION)


def require_consent(db: Session, user_id: str, scope: SharingScope) -> None:
    if not has_consent(db, user_id, scope):
        raise HTTPException(403, "부모님이 개인정보 설정에서 해당 항목에 동의해야 합니다.")


def consent_state(db: Session, user_id: str) -> dict:
    return {
        "policy_version": POLICY_VERSION,
        "consents": {s: has_consent(db, user_id, s) for s in OPTIONAL_SCOPES},
        "retention_days": retention_days(),
    }


def _stop_location(db: Session, user_id: str) -> None:
    db.execute(text("""UPDATE care_profiles SET always_on_location_enabled = FALSE
                       WHERE senior_user_id = :id"""), {"id": user_id})
    db.execute(text("""UPDATE alerts SET status = 'resolved'
                       WHERE senior_user_id = :id AND type IN ('location_request', 'location_stale')"""),
               {"id": user_id})


def revoke_sharing_on_disconnect(db: Session, user_id: str) -> None:
    """Run in the unlink transaction so a new guardian cannot inherit sharing."""
    db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()
    for scope in OPTIONAL_SCOPES:
        if has_consent(db, user_id, scope):
            record_consent(db, user_id, scope, False)
    _stop_location(db, user_id)


def change_consent(db: Session, user_id: str, scope: SharingScope, granted: bool) -> dict:
    # Serialize changes to a person's choices. Never silently renew old versions.
    db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()
    old = latest_consent(db, user_id, scope)
    if not old or old.granted != granted or old.policy_version != POLICY_VERSION:
        record_consent(db, user_id, scope, granted)
    if scope == "location" and granted and (not old or not old.granted or old.policy_version != POLICY_VERSION):
        db.execute(text("""UPDATE care_profiles SET always_on_location_enabled = TRUE
                           WHERE senior_user_id = :id"""), {"id": user_id})
    if scope == "location" and not granted:
        _stop_location(db, user_id)
    db.commit()
    return consent_state(db, user_id)


def sharing_required(scope: SharingScope):
    """Attach the required scope to the endpoint before FastAPI registers it."""
    def mark(endpoint):
        endpoint.sharing_scope = scope
        return endpoint
    return mark


def check_guardian_request(db: Session, request: Request, guardian) -> None:
    endpoint = request.scope["endpoint"]
    resource = endpoint.__name__
    if resource in {"guardian_logout", "delete_own_account", "register_device_push_token", "disable_device_push_token"}:
        return
    scope = getattr(endpoint, "sharing_scope", None)
    targets = [request.path_params.get("elder_user_id"), request.path_params.get("parent_user_id"),
               request.query_params.get("elder_user_id"), request.query_params.get("senior_user_id")]
    allowed = all(not target or target == guardian.elder_user_id for target in targets) and (
        not scope or has_consent(db, guardian.elder_user_id, scope)
    )
    # Only store a server-defined action name, never URLs, request bodies or tokens.
    db.add(AccessEvent(guardian_user_id=guardian.guardian_user_id, elder_user_id=guardian.elder_user_id,
                       resource=resource, allowed=allowed))
    db.commit()
    if not allowed:
        raise HTTPException(403, "해당 정보에 접근할 권한이나 부모님의 동의가 없습니다.")


def access_history(db: Session, elder_user_id: str, limit: int) -> list[dict]:
    rows = db.execute(select(AccessEvent, User.name).outerjoin(User, User.id == AccessEvent.guardian_user_id)
                      .where(AccessEvent.elder_user_id == elder_user_id)
                      .order_by(AccessEvent.id.desc()).limit(limit))
    return [{"resource": event.resource, "allowed": event.allowed, "guardian_name": name or "연결 해제",
             "created_at": event.created_at if event.created_at.tzinfo else event.created_at.replace(tzinfo=timezone.utc)}
            for event, name in rows]
