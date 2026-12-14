"""HTTP contract and destructive paths always run against disposable synthetic data."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import deps
from app.api.routers import privacy
from app.core import database
from app.core.rate_limit import reset_rate_limits_for_tests
from app.db.base import Base
from app.main import app
from app.models import AccessEvent, AgentSession, ConsentEvent, ElderProfile, ElderSession, GuardianLink, GuardianSession, User
from app.schemas.privacy import POLICY_VERSION
from app.services import retention_service
from app.services.agent_session_service import private_session_key

PASSWORD = "test-password-only"
BASE = "/api/v1"
ACCEPT = {"policy_version": POLICY_VERSION, "account_consent": True}
PARENT = {"name": "테스트", "phone": "01011112222", "gender": "여성", "address": "테스트 주소",
          "birth": "1950-01-01", "password": PASSWORD}


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys = ON")
        Base.metadata.create_all(conn, tables=[cls.__table__ for cls in (
            User, ElderProfile, GuardianLink, ElderSession, GuardianSession, ConsentEvent, AccessEvent, AgentSession,
        )])
        # Projection of the PostgreSQL-only tables used by the retention queries.
        for definition in (
            "locations(senior_user_id, latitude, longitude, source, captured_at)",
            "alerts(senior_user_id, type, status, created_at)",
            "care_profiles(senior_user_id, always_on_location_enabled)",
            "chat_logs(senior_user_id, requester_role, created_at)",
            "schedules(senior_user_id)", "medications(senior_user_id)", "medication_logs(senior_user_id)",
            "check_ins(senior_user_id)", "safety_zones(senior_user_id)", "letters(elder_user_id, guardian_user_id)",
            "push_tokens(user_id, elder_user_id)", "care_documents(elder_user_id, image_path)",
            "privacy_pending_files(image_path PRIMARY KEY)", "elder_heart_rates(elder_user_id, measured_at)",
            "voice_utterances(id PRIMARY KEY, elder_user_id, transcript, recorded_at, session_id)",
            """voice_health_analyses(utterance_id REFERENCES voice_utterances(id), elder_user_id,
               depression_wav_probability, insomnia_wav_probability, cognitive_wav_probability,
               cognitive_text_probability, cognitive_wav_status, cognitive_text_status,
               depression_wav_status, insomnia_wav_status)""",
            "daily_health_analyses(elder_user_id, analysis_date)",
            "schedule_graph_sessions(session_id PRIMARY KEY, elder_user_id, thread_id, updated_at, requester_role)",
            "schedule_graph_threads(thread_id PRIMARY KEY, session_id REFERENCES schedule_graph_sessions(session_id), created_at)",
            "schedule_graph_requests(session_id REFERENCES schedule_graph_sessions(session_id), created_at)",
            "schedule_graph_executions(execution_id PRIMARY KEY, elder_user_id, created_at)",
            "schedule_graph_outbox(execution_id REFERENCES schedule_graph_executions(execution_id), elder_user_id)",
            "checkpoint_blobs(thread_id)", "checkpoint_writes(thread_id)", "checkpoints(thread_id)",
        ):
            conn.exec_driver_sql("CREATE TABLE " + definition)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(privacy, "SessionLocal", factory)
    monkeypatch.setattr(retention_service, "UPLOAD_ROOT_DIR", tmp_path / "uploads")

    def dependency():
        with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, deps.get_db, dependency)
    monkeypatch.setitem(app.dependency_overrides, database.get_db, dependency)
    reset_rate_limits_for_tests()
    client = TestClient(app)
    yield client, factory
    client.close()
    reset_rate_limits_for_tests()
    engine.dispose()


@pytest.fixture
def pair(env):
    client, factory = env
    elder = client.post(BASE + "/parents/signup", json={**PARENT, **ACCEPT})
    assert elder.status_code == 200, elder.text
    data = elder.json()
    guardian = client.post(BASE + "/guardians/signup", json={
        **ACCEPT, "name": "보호자", "phone": "01033334444", "birth": "1990-01-01",
        "password": PASSWORD, "link_code": data["link_code"],
    })
    assert guardian.status_code == 200, guardian.text
    return (client, factory, {"Authorization": "Bearer " + data["access_token"]},
            {"Authorization": "Bearer " + guardian.json()["access_token"]}, data["parent_id"])


def change(client, headers, scope, granted, **extra):
    return client.patch(BASE + "/privacy/consents", headers=headers, json={
        "policy_version": POLICY_VERSION, "scope": scope, "granted": granted, **extra,
    })


@pytest.mark.parametrize("consent", [{}, {**ACCEPT, "account_consent": False},
                                      {**ACCEPT, "policy_version": "old"}, {**ACCEPT, "account_consent": "true"}])
def test_signup_requires_explicit_current_version(env, consent):
    client, _ = env
    assert client.post(BASE + "/parents/signup", json={**PARENT, **consent}).status_code == 422


def test_sharing_off_by_default_and_bound_to_elder(pair):
    client, factory, elder, guardian, uid = pair
    path = BASE + "/privacy/consents"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=guardian).status_code == 401
    assert not any(client.get(path, headers=elder).json()["consents"].values())
    assert change(client, guardian, "location", True).status_code == 401
    assert change(client, elder, "location", True, user_id="other").status_code == 422
    assert change(client, elder, "location", True, policy_version="old").status_code == 422
    assert change(client, elder, "account", False).status_code == 422
    for route in ["/guardians/conversations", "/guardians/safety-zones", "/guardian-link/latest-location", "/locations/request",
                  f"/guardians/elders/{uid}/health-analysis/daily",
                  f"/guardians/elders/{uid}/health-analysis/utterances"]:
        assert client.get(BASE + route, headers=guardian).status_code == 403, route
    assert client.post(BASE + "/locations", headers=elder, json={"latitude": 37, "longitude": 127}).status_code == 403
    for _ in range(2):
        assert change(client, elder, "location", True).json()["consents"]["location"]
    assert client.get(BASE + "/guardian-link/latest-location", headers=guardian).status_code == 200
    assert not change(client, elder, "location", False).json()["consents"]["location"]
    assert client.get(BASE + "/guardian-link/latest-location", headers=guardian).status_code == 403
    with factory() as db:
        events = db.query(ConsentEvent).filter_by(user_id=uid, scope="location").order_by(ConsentEvent.id).all()
        assert [row.granted for row in events] == [True, False]
        assert all(row.created_at and row.policy_version == POLICY_VERSION for row in events)
    audit = BASE + "/privacy/access-history"
    assert client.get(audit, headers=guardian).status_code == 401
    entries = client.get(audit, headers=elder).json()["items"]
    assert [e["allowed"] for e in entries[:2]] == [False, True]
    assert all(set(e) == {"guardian_name", "resource", "allowed", "created_at"} for e in entries)
    assert all(e["guardian_name"] == "보호자" for e in entries)


def test_guardian_deletion_cannot_delete_elder(pair):
    client, factory, elder, guardian, uid = pair
    path = BASE + "/privacy/delete-account"
    for scope in ("location", "conversation_sharing", "voice_health"):
        assert change(client, elder, scope, True).status_code == 200
    with factory() as db:
        db.execute(text("INSERT INTO schedules VALUES (:id)"), {"id": uid})
        db.commit()
    for payload, expected in [
        ({"password": PASSWORD}, 422), ({"password": PASSWORD, "confirm": "DELETE", "user_id": uid}, 422),
        ({"password": "wrong-pass", "confirm": "DELETE"}, 403), ({"password": PASSWORD, "confirm": "DELETE"}, 204),
    ]:
        assert client.post(path, headers=guardian, json=payload).status_code == expected
    assert client.get(BASE + "/guardians/dashboard", headers=guardian).status_code == 401
    assert not any(client.get(BASE + "/privacy/consents", headers=elder).json()["consents"].values())
    with factory() as db:
        assert db.query(User).one().id == uid
        assert db.query(GuardianLink).one().guardian_user_id is None
        assert db.scalar(text("SELECT count(*) FROM schedules")) == 1


def test_delete_elder_cleans_only_their_records_and_safe_uploads(pair, tmp_path):
    client, factory, elder, guardian, uid = pair
    root = tmp_path / "uploads"
    root.mkdir()
    owned = root / f"{uuid4()}.jpg"
    outside = tmp_path / f"{uuid4()}.jpg"
    for path in [owned, outside]:
        path.write_bytes(b"synthetic")
    with factory() as db:
        db.execute(text("INSERT INTO care_documents VALUES (:id, :file)"),
                   [{"id": uid, "file": str(path)} for path in [owned, outside]])
        db.execute(text("INSERT INTO schedules VALUES (:id), ('other')"), {"id": uid})
        db.execute(text("INSERT INTO schedule_graph_sessions VALUES ('s',:id,'t',CURRENT_TIMESTAMP,'parent')"), {"id": uid})
        db.execute(text("INSERT INTO schedule_graph_threads VALUES ('t','s',CURRENT_TIMESTAMP)"))
        db.execute(text("INSERT INTO checkpoints VALUES ('t'), ('unrelated')"))
        db.commit()
    response = client.post(BASE + "/privacy/delete-account", headers=elder, json={"password": PASSWORD, "confirm": "DELETE"})
    assert response.status_code == 204
    assert not owned.exists() and outside.exists()
    assert client.get(BASE + "/privacy/consents", headers=elder).status_code == 401
    assert client.get(BASE + "/guardians/dashboard", headers=guardian).status_code == 401
    with factory() as db:
        assert db.get(User, uid) is None
        assert db.query(User).one().role == "guardian"
        assert db.query(AccessEvent).count() == 0
        assert db.scalars(text("SELECT * FROM schedules")).all() == ["other"]
        assert db.scalars(text("SELECT * FROM checkpoints")).all() == ["unrelated"]


def test_expiry_respects_boundaries_and_does_not_drop_unrelated_threads(env, monkeypatch):
    _, factory = env
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for field, days in {"CHAT": 30, "LOCATION": 30, "HEALTH": 90, "ACCESS": 180}.items():
        monkeypatch.setattr(retention_service.settings, field + "_RETENTION_DAYS", days)
    with factory() as db:
        for date in ["2026-01-01", "2026-10-10", "2026-11-20"]:
            db.execute(text("INSERT INTO voice_utterances(id,elder_user_id,transcript,recorded_at) VALUES (:d,'elder','sample',:d)"), {"d": date})
            db.execute(text("INSERT INTO voice_health_analyses(utterance_id,elder_user_id) VALUES (:d,'elder')"), {"d": date})
            db.execute(text("INSERT INTO locations(captured_at) VALUES (:d)"), {"d": date})
        db.execute(text("INSERT INTO schedule_graph_sessions VALUES ('s','elder','t','2026-11-30','parent')"))
        db.execute(text("INSERT INTO schedule_graph_threads VALUES ('old','s','2026-01-01'), ('t','s','2026-11-30')"))
        db.execute(text("INSERT INTO checkpoint_writes VALUES ('old'), ('t'), ('other')"))
        db.commit()
        preview = retention_service.purge_expired(db, now)
        db.rollback()
        assert db.scalar(text("SELECT count(*) FROM voice_utterances")) == 3
        assert preview == retention_service.purge_expired(db, now)
        db.commit()
        assert db.scalar(text("SELECT count(*) FROM locations")) == 1
        assert db.scalar(text("SELECT count(*) FROM voice_health_analyses")) == 2
        assert db.scalars(text("SELECT transcript FROM voice_utterances ORDER BY id")).all() == [None, "sample"]
        assert db.scalars(text("SELECT thread_id FROM checkpoint_writes ORDER BY thread_id")).all() == ["other", "t"]
        assert not any(retention_service.purge_expired(db, now).values())


def test_same_client_session_does_not_share_confirmations():
    keys = {private_session_key(user, role, link, "same") for user, role, link in
            [("a", "parent", None), ("b", "parent", None), ("a", "guardian", "1"), ("a", "guardian", "2")]}
    assert len(keys) == 4


def test_authenticated_schedule_requests_keep_the_graph_contract(pair, monkeypatch):
    from app.api.routers import chat
    from app.schemas.chat import ChatMessageResponse, ChatSpeechResponse
    from app.services.schedule_graph_service import ScheduleRequestConflict

    client, _, elder, guardian, uid = pair
    received = []

    def capture(payload, db):
        received.append(payload)
        if payload.text == "충돌":
            raise ScheduleRequestConflict("이전 요청 확인")
        return ChatMessageResponse(transcript="네", intent="general_support", mode="basic",
                                   answer="확인", proposal_id=payload.proposal_id, proposal_version=payload.proposal_version)

    def capture_speech(db, payload, **kwargs):
        received.append(payload)
        return ChatSpeechResponse(transcript="네", intent="general_support", mode="basic", answer="확인",
                                  proposal_id=payload.proposal_id, proposal_version=payload.proposal_version,
                                  stt_confidence=0.9)

    monkeypatch.setattr(chat, "build_chat_response", capture)
    monkeypatch.setattr(chat, "build_speech_response", capture_speech)
    monkeypatch.setattr(chat, "_queue_schedule_notifications", lambda _: None)
    body = {"session_id": "conversation", "proposal_id": "proposal", "proposal_version": 3,
            "elder_user_id": "unrelated", "link_code": "wrong", "requester_role": "guardian",
            "latitude": 37.0, "longitude": 127.0}
    text_result = client.post(BASE + "/chat/message", json={**body, "text": "네"}, headers=elder)
    assert text_result.status_code == 200
    assert received[0].requester_role == "parent"
    speech = client.post(BASE + "/chat/speech", data={**body, "requester_role": "parent"}, headers=guardian,
                         files={"audio_file": ("sample.wav", b"synthetic", "audio/wav")})
    assert speech.status_code == 200
    assert received[1].requester_role == "guardian"
    for p in received:
        assert p.elder_user_id == uid and p.link_code != "wrong"
        assert p.proposal_id == "proposal" and p.proposal_version == 3
        assert p.latitude is None and p.longitude is None
    assert client.post(BASE + "/chat/message", json={"text": "충돌"}, headers=elder).status_code == 409


def test_inference_only_analyzes_consented_elder_speech(pair, monkeypatch):
    from app.services import llm_service
    from app.core.config import settings
    client, _, elder, guardian, uid = pair
    monkeypatch.setattr(settings, "LANGGRAPH_SCHEDULE_ENABLED", False)
    monkeypatch.setattr(llm_service, "_build_transcript", lambda **kw: "음성 전사 대기 중입니다.")
    monkeypatch.setattr(llm_service, "_load_recent_messages", lambda **kw: [])
    monkeypatch.setattr(llm_service, "append_chat_log", lambda *args, **kw: None)
    jobs = []
    monkeypatch.setattr(llm_service, "_enqueue_wav_inference", lambda **kw: jobs.append(kw["elder_user_id"]))

    def speak(headers):
        result = client.post(BASE + "/chat/speech", files={"audio_file": ("voice.wav", b"sample", "audio/wav")},
                             headers=headers, data={"requester_role": "parent"})
        assert result.status_code == 200, result.text

    speak(elder)
    assert not jobs
    assert change(client, elder, "voice_health", True).status_code == 200
    speak(guardian)
    assert not jobs
    speak(elder)
    assert change(client, elder, "voice_health", False).status_code == 200
    speak(elder)
    assert jobs == [uid]


def test_revocation_prevents_location_use_through_chat(pair):
    from fastapi import HTTPException
    from app.services.guardian_location_service import get_latest_elder_location
    from app.services.location_service import request_location_refresh

    client, factory, elder, _, uid = pair
    assert change(client, elder, "location", True).status_code == 200
    assert change(client, elder, "location", False).status_code == 200
    with factory() as db:
        link = db.query(GuardianLink).one()
        with pytest.raises(HTTPException) as denied:
            get_latest_elder_location(db, uid, link.link_code)
        assert denied.value.status_code == 403
        with pytest.raises(HTTPException) as denied:
            request_location_refresh(db, elder_user_id=uid)
        assert denied.value.status_code == 403


def test_unlinked_guardian_can_reconnect_only_with_password_and_fresh_code(pair):
    client, _, elder, guardian, uid = pair
    response = client.post(BASE + "/privacy/delete-account", headers=elder,
                           json={"password": PASSWORD, "confirm": "DELETE"})
    assert response.status_code == 204
    parent = client.post(BASE + "/parents/signup", json={**PARENT, **ACCEPT}).json()
    login = {"phone": "01033334444", "birth": "1990-01-01", "password": PASSWORD}
    link = {"link_code": parent["link_code"]}
    path = BASE + "/guardians/login"
    assert client.post(path, json=login).status_code == 401
    assert client.post(path, json={**login, **link, "password": "invalid-password"}).status_code == 401
    result = client.post(path, json={**login, **link})
    assert result.status_code == 200, result.text
    assert uid != result.json()["parent_id"] == parent["parent_id"]
    assert client.get(BASE + "/guardian-link/latest-location", headers=guardian).status_code == 401
    headers = {"Authorization": "Bearer " + result.json()["access_token"]}
    assert client.get(BASE + "/guardian-link/latest-location", headers=headers).status_code == 403


def test_health_consent_does_not_disclose_transcripts(pair):
    client, factory, elder, guardian, uid = pair
    with factory() as db:
        db.execute(text("INSERT INTO voice_utterances(id,elder_user_id,transcript) VALUES ('u',:id,'sample')"),
                   {"id": uid})
        db.execute(text("""INSERT INTO voice_health_analyses(utterance_id,elder_user_id,
                           depression_wav_probability, depression_wav_status) VALUES ('u',:id,0.1,'ok')"""),
                   {"id": uid})
        db.commit()
    route = BASE + f"/guardians/elders/{uid}/health-analysis/utterances"
    assert change(client, elder, "voice_health", True).status_code == 200
    for consent, preview in [(False, None), (True, "sample"), (False, None)]:
        assert change(client, elder, "conversation_sharing", consent).status_code == 200
        response = client.get(route, headers=guardian)
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["transcript_preview"] == preview
