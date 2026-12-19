import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.schemas.agent import AgentPlan, AgentSlots
from app.services import schedule_graph_service as service

pytestmark = pytest.mark.postgres


@pytest.fixture
def context(monkeypatch):
    url = os.environ.get("CAREMATE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set CAREMATE_TEST_DATABASE_URL to a migrated, dedicated *_test database")
    assert make_url(url).database.endswith("_test"), "Refuse to use a non-test database"
    engine = create_engine(url)
    service.setup_schedule_checkpoints(engine)
    user = "test-" + uuid4().hex
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, role, name, phone) VALUES (:id, 'elder', '테스트', :phone)"), {"id": user, "phone": user[:29]})
    monkeypatch.setattr(settings, "LANGGRAPH_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGGRAPH_SCHEDULE_ACCEPT_NEW", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "stub")
    yield engine, user, "test-session-" + uuid4().hex
    engine.dispose()


def send(context, value, request_id, prior=None, **overrides):
    engine, user, session = context
    args = dict(session_id=session, text_value=value, mode="basic", elder_user_id=user,
                requester_role="parent", link_code=None, request_id=request_id,
                proposal_id=prior.proposal_id if prior else None,
                proposal_version=prior.proposal_version if prior else None,
                make_plan=lambda: AgentPlan(action="create_schedule", intent="general_support",
                    slots=AgentSlots(title="병원", date="2099-10-19", time="오후 3시")))
    args.update(overrides)
    with Session(engine) as db:
        return service.handle_schedule_graph(db, **args)


def count_schedules(context):
    with context[0].connect() as conn:
        return conn.scalar(text("SELECT count(*) FROM schedules WHERE senior_user_id = :id"), {"id": context[1]})


def test_persistent_edit_replay_and_stale_approval(context):
    first = send(context, "내일 병원 일정", "start")
    edited = send(context, "네, 오후 4시로 바꿔줘", "edit", first)
    assert edited.proposal_version > first.proposal_version
    assert count_schedules(context) == 0
    stale = send(context, "네", "stale", first)
    assert stale.awaiting_confirmation
    completed = send(context, "네", "approve", edited)
    assert completed.executed_action == "create_schedule"
    assert send(context, "네", "approve", edited) == completed
    assert send(context, "네", "approve-again", edited).executed_action == "create_schedule"
    assert count_schedules(context) == 1
    with context[0].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM schedule_graph_outbox WHERE elder_user_id = :id"), {"id": context[1]}) == 1


def test_owner_and_request_hash_are_checked(context):
    first = send(context, "일정", "start")
    with pytest.raises(ValueError, match="권한"):
        send(context, "네", "other", first, requester_role="guardian", link_code="other")
    with pytest.raises(ValueError, match="다른 내용"):
        send(context, "바뀐 내용", "start")
    assert count_schedules(context) == 0


def test_crash_after_business_commit_recovers_once(context, monkeypatch):
    first = send(context, "일정", "start")
    original = service.execute_schedule_once
    def crash(*args):
        original(*args)
        raise RuntimeError("simulated crash after commit")
    monkeypatch.setattr(service, "execute_schedule_once", crash)
    with pytest.raises(RuntimeError, match="simulated crash"):
        send(context, "네", "approve", first)
    assert count_schedules(context) == 1
    monkeypatch.setattr(service, "execute_schedule_once", original)
    assert send(context, "네", "approve", first).executed_action == "create_schedule"
    assert count_schedules(context) == 1


def test_crash_after_checkpoint_before_response_receipt(context):
    first = send(context, "일정", "start")
    done = send(context, "네", "approve", first)
    with context[0].begin() as conn:
        conn.execute(text("UPDATE schedule_graph_requests SET response = NULL WHERE session_id = :id AND request_id = 'approve'"), {"id": context[2]})
    assert send(context, "네", "approve", first) == done
    assert count_schedules(context) == 1


def test_simultaneous_approvals(context):
    first = send(context, "일정", "start")
    def approve(i):
        try:
            return send(context, "네", "approve-" + str(i), first)
        except ValueError as error:
            assert "처리 중" in str(error)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(approve, range(2)))
    send(context, "네", "approve-1", first)
    assert count_schedules(context) == 1


def test_cancel_and_drain(context, monkeypatch):
    first = send(context, "일정", "start")
    monkeypatch.setattr(settings, "LANGGRAPH_SCHEDULE_ACCEPT_NEW", False)
    result = send(context, "네, 취소해줘", "cancel", first)
    assert result.pending_action is None
    assert result.executed_action != "create_schedule"
    assert count_schedules(context) == 0
    assert send(context, "새 일정", "new") is None


def test_failed_transaction_rolls_back_and_can_retry(context, monkeypatch):
    first = send(context, "일정", "start")
    original = service.create_schedule_from_slots
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("failure before commit")
    monkeypatch.setattr(service, "create_schedule_from_slots", fail)
    with pytest.raises(RuntimeError, match="before commit"):
        send(context, "네", "approve", first)
    assert count_schedules(context) == 0
    with context[0].connect() as conn:
        for table in ("schedule_graph_executions", "schedule_graph_outbox"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table} WHERE elder_user_id = :id"), {"id": context[1]}) == 0
    monkeypatch.setattr(service, "create_schedule_from_slots", original)
    assert send(context, "네", "approve", first).executed_action == "create_schedule"
    assert count_schedules(context) == 1


def test_push_failure_retries_outbox_without_repeating_schedule(context, monkeypatch):
    from app.services import schedule_outbox_service as outbox
    first = send(context, "일정", "start")
    send(context, "네", "approve", first)
    def fail(*args, **kwargs):
        raise RuntimeError("push unavailable")
    monkeypatch.setattr(outbox, "dispatch_alert_push", fail)
    outbox.deliver_schedule_notifications(context[0], limit=200)
    with context[0].begin() as conn:
        row = conn.execute(text("SELECT * FROM schedule_graph_outbox WHERE elder_user_id = :id"), {"id": context[1]}).mappings().one()
        assert row["delivered_at"] is None and row["attempts"] == 1
        conn.execute(text("UPDATE schedule_graph_outbox SET next_attempt_at = NOW() WHERE elder_user_id = :id"), {"id": context[1]})
    events = []
    monkeypatch.setattr(outbox, "dispatch_alert_push", lambda *args, **kwargs: events.append(kwargs["event_id"]))
    outbox.deliver_schedule_notifications(context[0], limit=200)
    outbox.deliver_schedule_notifications(context[0], limit=200)
    assert events.count(row["execution_id"]) == 1
    assert count_schedules(context) == 1


@pytest.fixture
def client(context, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.routers import chat
    from app.core.database import get_db
    from app.services import llm_service
    app = FastAPI()
    app.include_router(chat.router, prefix="/chat")
    def database():
        with Session(context[0]) as db:
            yield db
    from app.api.deps import get_db as auth_db
    from app.models.user import User
    from app.services.elder_auth_service import issue_elder_session
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[auth_db] = database
    with Session(context[0]) as db:
        token = issue_elder_session(db, db.get(User, context[1])).access_token
    monkeypatch.setattr(chat, "_queue_schedule_notifications", lambda *args: None)
    monkeypatch.setattr(llm_service, "_enqueue_wav_inference", lambda **kwargs: None)
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as test_client:
        yield test_client


def test_text_api_uses_real_classifier_and_confirmation_contract(context, client):
    base = {"elder_user_id": context[1], "session_id": context[2], "mode": "basic"}
    first = client.post("/chat/message", json={**base, "text": "2099년 10월 19일 오후 3시에 병원 일정 등록해줘", "client_message_id": "start"})
    assert first.status_code == 200, first.text
    first = first.json()
    assert first["proposal_version"] == 1 and first["awaiting_confirmation"]
    assert count_schedules(context) == 0
    edited = client.post("/chat/message", json={**base, "text": "네, 오후 4시로 바꿔줘", "client_message_id": "edit",
        "proposal_id": first["proposal_id"], "proposal_version": first["proposal_version"]}).json()
    assert edited["awaiting_confirmation"] and "16:00" in edited["clarification_question"]
    assert count_schedules(context) == 0
    approved = {**base, "text": "네", "client_message_id": "approve", "proposal_id": edited["proposal_id"], "proposal_version": edited["proposal_version"]}
    for _ in range(2):
        response = client.post("/chat/message", json=approved)
        assert response.status_code == 200, response.text
        assert response.json()["executed_action"] == "create_schedule"
        assert not response.json()["confirmation_needed"]
    assert count_schedules(context) == 1


def test_speech_api_resume_reuses_original_transcript(context, client, monkeypatch):
    from app.services import llm_service
    base = {"elder_user_id": context[1], "session_id": context[2], "audio_duration_ms": "3000", "mode": "basic"}
    transcript = iter(["2099년 10월 19일 오후 3시에 병원 일정 등록해줘", "네"])
    monkeypatch.setattr(llm_service, "_build_transcript", lambda **kwargs: next(transcript))
    first = client.post("/chat/speech", data={**base, "client_message_id": "start"}, files={"audio_file": ("start.m4a", b"start audio", "audio/m4a")})
    assert first.status_code == 200, first.text
    first = first.json()
    assert first["awaiting_confirmation"] and first["proposal_id"]
    approval = {**base, "client_message_id": "approve", "proposal_id": first["proposal_id"], "proposal_version": str(first["proposal_version"])}
    for _ in range(2):
        result = client.post("/chat/speech", data=approval, files={"audio_file": ("yes.m4a", b"yes audio", "audio/m4a")})
        assert result.status_code == 200, result.text
        assert result.json()["transcript"] == "네"
        assert result.json()["executed_action"] == "create_schedule"
    # A different recording cannot reuse the completed request ID.
    mismatch = client.post("/chat/speech", data=approval, files={"audio_file": ("different.m4a", b"different", "audio/m4a")})
    assert mismatch.status_code == 400
    assert count_schedules(context) == 1


def test_medication_text_api_replays_exact_approval_without_calendar_event(context, client, monkeypatch):
    monkeypatch.setattr(settings, "LANGGRAPH_MEDICATION_ENABLED", True)
    def turn(value, request, prior=None):
        data = {"text": value, "session_id": context[2], "client_message_id": request}
        if prior:
            data.update(proposal_id=prior["proposal_id"], proposal_version=prior["proposal_version"])
        response = client.post("/chat/message", json=data)
        assert response.status_code == 200, response.text
        return response.json()

    initial = turn("혈압약 매일 아침에 먹는 거 등록해 줘", "start")
    assert initial["missing_slots"] == ["time"] and initial["proposal_id"]
    draft = turn("8시", "time", initial)
    assert draft["awaiting_confirmation"] and "08:00" in draft["clarification_question"]
    edit = turn("저녁 7시로 변경해줘", "edit", draft)
    assert edit["proposal_version"] > draft["proposal_version"]
    assert turn("네", "old", draft)["awaiting_confirmation"]
    with context[0].connect() as db:
        assert db.scalar(text("SELECT count(*) FROM medications WHERE senior_user_id=:u"), {"u": context[1]}) == 0
    for _ in range(2):
        assert turn("네", "approve", edit)["executed_action"] == "create_medication"
    with context[0].connect() as db:
        assert db.execute(text("""SELECT name, to_char(scheduled_time,'HH24:MI'), dosage_note, repeat_daily
            FROM medications WHERE senior_user_id=:u"""), {"u": context[1]}).all() == [("혈압약", "19:00", None, True)]
        for table in ("schedule_graph_outbox", "medication_logs"):
            column = "elder_user_id" if table == "schedule_graph_outbox" else "senior_user_id"
            assert db.scalar(text(f"SELECT count(*) FROM {table} WHERE {column}=:u"), {"u": context[1]}) == 0
    assert count_schedules(context) == 0


def test_medication_confirmations_across_sessions_preserve_existing_record(context, monkeypatch):
    monkeypatch.setattr(settings, "LANGGRAPH_MEDICATION_ENABLED", True)
    def make_plan():
        return AgentPlan(action="create_medication", intent="medication_lookup")
    def register(i):
        other = (*context[:2], context[2] + str(i))
        draft = send(other, "혈압약 매일 오전 8시 등록해줘", "start", make_plan=make_plan)
        return send(other, "네", "approve", draft, make_plan=make_plan)
    with ThreadPoolExecutor(max_workers=2) as pool:
        plans = list(pool.map(register, range(2)))
    assert sorted(p.executed_action for p in plans) == ["create_medication", "general_support"]
    with context[0].begin() as db:
        assert db.execute(text("""UPDATE medications SET active=false, dosage_note='keep'
                                  WHERE senior_user_id=:u"""), {"u": context[1]}).rowcount == 1
    assert register(3).executed_action == "general_support"
    with context[0].connect() as db:
        assert db.execute(text("SELECT active, dosage_note FROM medications WHERE senior_user_id=:u"),
                          {"u": context[1]}).all() == [(False, "keep")]


def test_medication_speech_reuses_transcript_and_recovers_after_commit(context, client, monkeypatch):
    from app.services import llm_service
    monkeypatch.setattr(settings, "LANGGRAPH_MEDICATION_ENABLED", True)
    transcript = iter(["매일 저녁 8시 혈압약 등록해줘", "네"])
    monkeypatch.setattr(llm_service, "_build_transcript", lambda **kwargs: next(transcript))

    def speech(key, prior=None):
        data = {"session_id": context[2], "client_message_id": key, "audio_duration_ms": "3000"}
        if prior:
            data.update(proposal_id=prior["proposal_id"], proposal_version=prior["proposal_version"])
        response = client.post("/chat/speech", data=data, files={"audio_file": ("clip.m4a", key.encode(), "audio/m4a")})
        assert response.status_code == 200, response.text
        return response.json()

    draft = speech("start")
    assert "20:00" in draft["clarification_question"]
    original = service.execute_schedule_once
    def crash(*args):
        original(*args)
        raise RuntimeError("lost medication response")
    monkeypatch.setattr(service, "execute_schedule_once", crash)
    with pytest.raises(RuntimeError, match="lost medication response"):
        speech("approve", draft)
    monkeypatch.setattr(service, "execute_schedule_once", original)
    assert speech("approve", draft)["executed_action"] == "create_medication"
    with context[0].connect() as db:
        assert db.scalar(text("SELECT count(*) FROM medications WHERE senior_user_id=:u"), {"u": context[1]}) == 1


def test_medication_pilot_off_preserves_legacy_plan(context, monkeypatch):
    monkeypatch.setattr(settings, "LANGGRAPH_MEDICATION_ENABLED", False)
    plan = AgentPlan(action="create_medication", intent="medication_lookup", pending_action="create_medication")
    assert send(context, "혈압약 등록", "start", make_plan=lambda: plan) == plan
