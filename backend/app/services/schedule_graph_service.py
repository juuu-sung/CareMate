"""Postgres-backed adapter for the existing chat contract (schedules and daily medication)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.schemas.agent import AgentPlan, AgentSlots
from app.services import medication_actions as doses
from app.services.medication_graph import LIMIT, medication_slots
from app.services.medication_service import create_medication_from_slots
from app.services.schedule_graph import build_schedule_graph, is_schedule_approval, is_schedule_cancel, state_to_plan
from app.services.schedule_service import ParsedScheduleIntent, create_schedule_from_slots


class ScheduleRequestConflict(ValueError):
    """The same request must be retried, rather than starting another write."""


def postgres_dsn(engine) -> str:
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _owner_key(elder_user_id, requester_role, link_code):
    return _digest([elder_user_id, requester_role, link_code if requester_role == "guardian" else None])


def _request_hash(text_value, mode, proposal_id, proposal_version, source_fingerprint=None):
    source = ["audio", source_fingerprint] if source_fingerprint else ["text", text_value]
    return _digest([source, mode, proposal_id, proposal_version])


def saved_schedule_transcript(db, payload, session_id, source_fingerprint):
    """Replay the original interpretation of an identical audio request."""
    row = db.execute(text("""SELECT s.owner_key, r.input_hash, r.input_text
        FROM schedule_graph_requests r JOIN schedule_graph_sessions s USING (session_id)
        WHERE r.session_id = :session AND r.request_id = :request"""),
        {"session": session_id, "request": payload.client_message_id}).mappings().first()
    if not row:
        return None
    if row["owner_key"] != _owner_key(payload.elder_user_id, payload.requester_role, payload.link_code):
        raise ValueError("이 대화를 이어갈 권한이 없습니다.")
    if row["input_hash"] != _request_hash("", payload.mode, payload.proposal_id,
                                          payload.proposal_version, source_fingerprint):
        raise ValueError("같은 요청 ID에 다른 내용을 보낼 수 없습니다.")
    return row["input_text"]


def execute_schedule_once(engine, elder_user_id: str, mode: str, proposal: dict,
                          execution_id: str, expires_at: str) -> dict:
    with Session(engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": "schedule-execution:" + execution_id})
        previous = db.execute(text("""
            SELECT elder_user_id, proposal, result FROM schedule_graph_executions
            WHERE execution_id = :id
        """), {"id": execution_id}).mappings().first()
        if previous:
            if previous["elder_user_id"] != elder_user_id or previous["proposal"] != proposal:
                raise ValueError("일정 실행 정보가 일치하지 않습니다.")
            return previous["result"]
        if datetime.now(timezone.utc) >= datetime.fromisoformat(expires_at):
            return {"expired": True}
        action = proposal.get("action")
        if action in doses.ACTIONS:
            result = doses.execute_action(db, elder_user_id, proposal)
        elif action == "create_medication":
            result = create_medication_from_slots(
                db, AgentSlots(medication_name=proposal["medication_name"], time=proposal["time"]),
                elder_user_id, commit=False, preserve_existing=True,
            )
        else:
            result = create_schedule_from_slots(
                db, AgentSlots(), mode, elder_user_id,
                prepared=ParsedScheduleIntent(raw_text="", missing_slots=[], **proposal),
                commit=False, send_push=False,
            )
        db.execute(text("""
            INSERT INTO schedule_graph_executions (execution_id, elder_user_id, proposal, result)
            VALUES (:id, :elder, CAST(:proposal AS jsonb), CAST(:result AS jsonb))
        """), {"id": execution_id, "elder": elder_user_id,
               "proposal": json.dumps(proposal, ensure_ascii=False),
               "result": json.dumps(result, ensure_ascii=False, default=str)})
        if action in doses.ACTIONS or action == "create_medication":
            # Only calendar events enter the schedule outbox.
            return result
        db.execute(text("""
            INSERT INTO schedule_graph_outbox (execution_id, elder_user_id, message)
            VALUES (:id, :elder, :message)
        """), {"id": execution_id, "elder": elder_user_id,
               "message": f"새 일정이 등록되었어요: {proposal['title']} ({proposal['date']} {proposal['time'][:5]})"})
        return json.loads(json.dumps(result, default=str))


def handle_schedule_graph(db: Session, *, session_id: str, text_value: str, mode: str,
                          elder_user_id: str | None, requester_role: str, link_code: str | None,
                          request_id: str | None, proposal_id: str | None,
                          proposal_version: int | None, make_plan,
                          source_fingerprint: str | None = None) -> AgentPlan | None:
    """Return None only for a request that belongs to the legacy implementation.

    No fallback after a graph failure: execution may already have committed.
    Advisory lock spans this short invocation, never the user's waiting time.
    """
    engine = db.get_bind()
    owner = _owner_key(elder_user_id, requester_role, link_code)
    # Connect per invocation: no live connection is retained while waiting for a user.
    with psycopg.connect(postgres_dsn(engine), autocommit=True, row_factory=dict_row) as conn:
        lock_key = "schedule-session:" + session_id
        locked = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (lock_key,)).fetchone()["locked"]
        if not locked:
            raise ScheduleRequestConflict("이 대화의 이전 요청을 처리 중입니다. 잠시 후 같은 요청을 다시 시도해 주세요.")
        try:
            return _handle_locked(conn, engine, owner, session_id, text_value, mode,
                                  elder_user_id, requester_role, request_id,
                                  proposal_id, proposal_version, make_plan, source_fingerprint)
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (lock_key,))


def _no_change(message):
    return AgentPlan(action="general_support", intent="general_support", executed_action="general_support",
                     clarification_question=message)


def _handle_locked(conn, engine, owner, session_id, text_value, mode, elder_user_id,
                   requester_role, request_id, proposal_id, proposal_version, make_plan, source_fingerprint):
    meta = conn.execute("SELECT * FROM schedule_graph_sessions WHERE session_id = %s", (session_id,)).fetchone()
    if meta and (meta["owner_key"] != owner or meta["graph_version"] != 1):
        raise ValueError("이 대화를 이어갈 권한이 없거나 지원하지 않는 대화 버전입니다.")
    request_hash = _request_hash(text_value, mode, proposal_id, proposal_version, source_fingerprint)
    receipt = None
    if meta:
        receipt = conn.execute("""SELECT * FROM schedule_graph_requests
            WHERE session_id = %s AND request_id = %s""", (session_id, request_id)).fetchone()
        if receipt:
            if receipt["input_hash"] != request_hash:
                raise ValueError("같은 요청 ID에 다른 내용을 보낼 수 없습니다.")
            if receipt["response"] is not None:
                return AgentPlan(**receipt["response"])
        unfinished = conn.execute("""SELECT request_id FROM schedule_graph_requests
            WHERE session_id = %s AND response IS NULL""", (session_id,)).fetchone()
        if unfinished and unfinished["request_id"] != request_id:
            raise ScheduleRequestConflict("이전 요청의 결과를 복구해야 합니다. 이전 요청을 다시 시도해 주세요.")

    saver = PostgresSaver(conn)
    graph = build_schedule_graph(
        saver, lambda proposal, execution_id, expiry: execute_schedule_once(
            engine, elder_user_id, mode, proposal, execution_id, expiry),
        ttl_minutes=settings.agent_session_ttl_minutes,
    )
    config = {"configurable": {"thread_id": meta["thread_id"] if meta else str(uuid4())}, "recursion_limit": 12}
    snapshot = graph.get_state(config) if meta else None
    active = snapshot and bool(snapshot.next)
    if receipt:
        graph_input = receipt["graph_input"]
    elif active:
        graph_input = {"kind": "resume", "data": {"text": text_value, "request_id": request_id,
            "proposal_id": proposal_id, "proposal_version": proposal_version}}
    else:
        # Repeated spoken approval after completion must not become a new schedule.
        if snapshot and snapshot.values and is_schedule_approval(text_value):
            return state_to_plan(snapshot.values)
        if not settings.LANGGRAPH_SCHEDULE_ACCEPT_NEW:
            return None
        enabled = settings.LANGGRAPH_MEDICATION_ENABLED
        action = doses.detect_action(text_value, conn, elder_user_id) if enabled else None
        if action == "lookup_medication":
            return AgentPlan(action="lookup_medication", intent="medication_lookup")
        candidate = None if action else make_plan()
        if action:
            if action not in doses.ACTIONS or requester_role != "parent" or not elder_user_id:
                return _no_change(doses.LIMIT)
            slots = doses.start_action(conn, elder_user_id, action, text_value)
            if not slots:
                return _no_change("일치하는 복약 일정이 없어요. 등록된 이름과 기존 시각을 확인해 주세요.")
        elif enabled and candidate.action in doses.ACTIONS:
            # A classifier alone may not authorize a medication mutation.
            return _no_change(doses.LIMIT)
        elif candidate.action == "create_medication" and enabled:
            slots = medication_slots(text_value)
            if is_schedule_cancel(text_value):
                return AgentPlan(action="general_support", intent="general_support",
                                 executed_action="general_support", clarification_question="복약 일정을 등록하지 않았어요.")
            if slots is None:
                return AgentPlan(action="general_support", intent="general_support",
                                 executed_action="general_support", clarification_question=LIMIT)
        elif candidate.action == "create_schedule":
            slots = candidate.slots.model_dump()
        else:
            return candidate
        if not elder_user_id:
            raise ValueError("등록할 대상자 정보가 필요합니다.")
        config["configurable"]["thread_id"] = str(uuid4())
        graph_input = {"kind": "start", "data": {
            "action": action or candidate.action, "slots": slots, "proposal_id": str(uuid4()),
            "proposal_version": 0, "last_request_id": request_id,
            "result": {}, "reply": {},
        }}
    if not request_id:
        raise ValueError("등록 요청을 안전하게 처리하려면 client_message_id가 필요합니다.")
    if not receipt:
        with conn.transaction():
            conn.execute("""INSERT INTO schedule_graph_sessions
                (session_id, owner_key, elder_user_id, requester_role, thread_id)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (session_id) DO UPDATE SET thread_id = EXCLUDED.thread_id, updated_at = NOW()
                """, (session_id, owner, elder_user_id, requester_role, config["configurable"]["thread_id"]))
            conn.execute("""INSERT INTO schedule_graph_threads (thread_id, session_id)
                VALUES (%s, %s) ON CONFLICT (thread_id) DO NOTHING""",
                (config["configurable"]["thread_id"], session_id))
            conn.execute("""INSERT INTO schedule_graph_requests
                (session_id, request_id, input_hash, input_text, graph_input) VALUES (%s, %s, %s, %s, %s)""",
                (session_id, request_id, request_hash, text_value, Jsonb(graph_input)))

    snapshot = graph.get_state(config)
    already_consumed = snapshot.values.get("last_request_id") == request_id
    interrupted = any(task.interrupts for task in snapshot.tasks)
    if already_consumed and (interrupted or not snapshot.next):
        # Checkpoint succeeded but recording the HTTP response failed.
        result_state = snapshot.values
    else:
        if snapshot.next and not interrupted:
            graph.invoke(None, config, durability="sync")
        elif graph_input["kind"] == "start":
            graph.invoke(graph_input["data"], config, durability="sync")
        else:
            graph.invoke(Command(resume=graph_input["data"]), config, durability="sync")
        result_state = graph.get_state(config).values
    result = state_to_plan(result_state)
    conn.execute("""UPDATE schedule_graph_requests SET response = %s
        WHERE session_id = %s AND request_id = %s""",
        (Jsonb(result.model_dump()), session_id, request_id))
    return result


def setup_schedule_checkpoints(engine):
    """Explicit deployment step; never run DDL on each chat request."""
    with PostgresSaver.from_conn_string(postgres_dsn(engine)) as saver:
        saver.setup()
