from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import CarePrincipal, get_current_care_principal, get_current_elder, get_db
from app.core.database import SessionLocal
from app.core.rate_limit import enforce_rate_limit
from app.schemas.privacy import AccountDeletion, ConsentChange
from app.services.elder_auth_service import ElderPrincipal
from app.services.privacy_service import access_history, change_consent, consent_state
from app.services.retention_service import delete_account, process_pending_files

router = APIRouter(prefix="/privacy", tags=["privacy"])


@router.get("/consents")
def read_consents(principal: ElderPrincipal = Depends(get_current_elder), db: Session = Depends(get_db)):
    return consent_state(db, principal.elder_user_id)


@router.patch("/consents")
def update_consent(payload: ConsentChange, principal: ElderPrincipal = Depends(get_current_elder),
                   db: Session = Depends(get_db)):
    return change_consent(db, principal.elder_user_id, payload.scope, payload.granted)


@router.get("/access-history")
def read_access_history(limit: int = Query(30, ge=1, le=100),
                        principal: ElderPrincipal = Depends(get_current_elder), db: Session = Depends(get_db)):
    return {"items": access_history(db, principal.elder_user_id, limit)}


def _cleanup_documents():
    with SessionLocal() as db:
        process_pending_files(db)


@router.post("/delete-account", status_code=204)
def delete_own_account(request: Request, payload: AccountDeletion, background_tasks: BackgroundTasks,
                       principal: CarePrincipal = Depends(get_current_care_principal),
                       db: Session = Depends(get_db)) -> Response:
    enforce_rate_limit(request, scope="account-deletion", max_requests=5, window_seconds=300,
                       actor_id=principal.actor_user_id)
    delete_account(db, principal.actor_user_id, payload.password.get_secret_value())
    if principal.role == "elder":
        background_tasks.add_task(_cleanup_documents)
    return Response(status_code=204)
