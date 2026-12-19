"""Schedule and daily medication workflow. Model interpretation happens before this graph.

The wait node has no side effects; execution is a separate, idempotent service.
Only JSON values are checkpointed. Request-local resources live in closures.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.schemas.agent import AgentPlan, AgentSlots
from app.services.agent_confirmation_service import build_missing_slot_question
from app.services import medication_actions as doses
from app.services.medication_graph import LIMIT, medication_result, medication_slots, prepare_medication
from app.services.schedule_service import (
    SEOUL_TZ, extract_date_from_text, extract_time_from_text, extract_title_from_text,
)


class ScheduleState(TypedDict, total=False):
    action: str  # Absent on legacy schedule checkpoints.
    slots: dict
    proposal_id: str
    proposal_version: int
    proposal: dict
    phase: str
    question: str
    missing_slots: list[str]
    expires_at: str
    reply: dict
    last_request_id: str
    result: dict


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_reply(value: str) -> str:
    return re.sub(r"[\s.,!?~…]+", "", value.strip().lower())


def is_schedule_approval(value: str) -> bool:
    # Exact acknowledgements only. A leading '네' can precede an edit/cancel.
    return normalize_reply(value) in {
        "네", "예", "응", "넵", "넹", "맞아", "맞아요", "맞습니다",
        "그래", "그래요", "좋아", "좋아요", "좋습니다", "오케이", "ok",
        "등록해줘", "등록해주세요", "진행해줘", "진행해주세요", "해줘", "해주세요",
    }


def is_schedule_cancel(value: str) -> bool:
    compact = normalize_reply(value)
    # Quoted/negated cancellation is ambiguous, so ask again instead of executing.
    if any(word in compact for word in ("취소하지", "취소말", "취소말고", "취소는아니")):
        return False
    return bool(re.search(r"취소|하지마|안할래|그만", compact)) or compact in {
        "아니", "아니오", "아니야", "됐어", "안해",
    }


def schedule_updates(value: str, current: dict, now: datetime) -> dict:
    """Extract explicit edits; never overwrite the title with '오후 4시'."""
    updates = {}
    title_edit = re.search(r"(?:제목|일정\s*이름)(?:은|을|를)?\s*(.+?)(?:으로|로)?\s*(?:바꿔|변경|수정)", value)
    if not title_edit and re.search(r"날씨|복약|메시지|보호자|위치|어디|알려|몇|뭐|왜|어떻게|취소|먹", value):
        return {}
    # Multiple alternatives need another question, not a guess at which to use.
    if len(re.findall(r"\d{1,2}\s*시|\d{1,2}:\d{2}", value)) > 1:
        return {}
    try:
        day = extract_date_from_text(value, now=now.astimezone(SEOUL_TZ))
    except ValueError:
        # Invalid spoken edits should ask again, never poison the retry receipt.
        return {}
    hour = extract_time_from_text(value)
    if day:
        updates["date"] = day
    if hour:
        updates["time"] = hour
    if title_edit:
        updates["title"] = title_edit.group(1).strip()
    elif not current.get("title") and not day and not hour and not is_schedule_approval(value):
        updates["title"] = extract_title_from_text(value)
    return {key: val for key, val in updates.items() if val != current.get(key)}


def build_schedule_graph(checkpointer, execute: Callable, *, now=utc_now, ttl_minutes=15):
    def prepare(state: ScheduleState):
        slots = dict(state["slots"])
        if state.get("action") in doses.ACTIONS:
            expiry = (now() + timedelta(minutes=ttl_minutes)).isoformat()
            return doses.prepare_action(state["action"], slots, state["proposal_version"] + 1, expiry)
        if state.get("action") == "create_medication":
            expiry = (now() + timedelta(minutes=ttl_minutes)).isoformat()
            return prepare_medication(slots, state["proposal_version"] + 1, expiry)
        missing = []
        date_value = slots.get("date")
        try:
            date_value = extract_date_from_text(date_value or "", now=now().astimezone(SEOUL_TZ))
            if date_value:
                datetime.fromisoformat(date_value)
        except ValueError:
            date_value = None
        time_value = extract_time_from_text(slots.get("time") or "")
        try:
            if time_value:
                datetime.strptime(time_value, "%H:%M:%S")
        except ValueError:
            time_value = None
        if not slots.get("title"):
            missing.append("title")
        if not date_value:
            missing.append("date")
        if not time_value:
            missing.append("time")
        slots.update(date=date_value, time=time_value)
        version = state.get("proposal_version", 0) + 1
        if missing:
            return {"slots": slots, "missing_slots": missing, "phase": "clarifying",
                    "proposal_version": version, "proposal": {},
                    "question": build_missing_slot_question("create_schedule", missing),
                    "expires_at": (now() + timedelta(minutes=ttl_minutes)).isoformat()}
        proposal = {"title": slots["title"], "date": date_value, "time": time_value,
                    "description": slots.get("content") or ""}
        return {"slots": slots, "missing_slots": [], "phase": "confirming",
                "proposal": proposal, "proposal_version": version,
                "question": f"{date_value} {time_value[:5]}에 {slots['title']} 일정으로 등록할까요?",
                "expires_at": (now() + timedelta(minutes=ttl_minutes)).isoformat()}

    def wait_for_reply(state: ScheduleState):
        reply = interrupt({"question": state["question"], "phase": state["phase"],
                           "proposal_id": state["proposal_id"],
                           "proposal_version": state["proposal_version"]})
        return {"reply": reply, "last_request_id": reply["request_id"]}

    def interpret(state: ScheduleState):
        reply = state["reply"]
        value = reply["text"].strip()
        if now() >= datetime.fromisoformat(state["expires_at"]):
            return {"phase": "expired", "question": "확인 시간이 지나 이번 요청은 종료했어요. 일정을 다시 말씀해 주세요."}
        action = state.get("action")
        if action in doses.ACTIONS:
            if (reply.get("proposal_id") != state["proposal_id"] or
                    reply.get("proposal_version") != state["proposal_version"]):
                return {"question": doses.prepare_action(action, state["slots"], state["proposal_version"],
                                                          state["expires_at"])["question"]}
            if is_schedule_cancel(value):
                return {"phase": "cancelled", "question": "취소했어요. 일정과 복약 기록은 그대로예요."}
            if is_schedule_approval(value) and "?" not in value and "등록" not in value:
                return {"phase": "approved"} if state["phase"] == "confirming" else {}
            slots = doses.edit_action(action, state["slots"], value)
            if slots is None:
                return {"phase": "cancelled", "question": "처리하지 않았어요. 약 이름과 요청을 다시 말씀해 주세요."}
            return {"slots": slots, "phase": "editing"} if slots != state["slots"] else {}
        if action == "create_medication":
            if (reply.get("proposal_id") != state["proposal_id"] or
                    reply.get("proposal_version") != state["proposal_version"]):
                return {"question": "최신 내용을 다시 확인해 주세요. " + prepare_medication(
                    state["slots"], state["proposal_version"], state["expires_at"])["question"]}
            if is_schedule_cancel(value):
                return {"phase": "cancelled", "question": "알겠어요. 복약 일정 등록을 취소했어요."}
            if is_schedule_approval(value):
                if state["phase"] == "confirming":
                    return {"phase": "approved"}
                return {}
            slots = medication_slots(value, state["slots"])
            if slots is None:
                return {"phase": "cancelled", "question": LIMIT}
            if slots != state["slots"]:
                return {"slots": slots, "phase": "editing"}
            return {}
        if is_schedule_cancel(value):
            return {"phase": "cancelled", "question": "알겠어요. 일정 등록을 취소했어요."}
        updates = schedule_updates(value, state["slots"], now())
        # Conflicting or ambiguous edits never approve the previous proposal.
        if updates:
            return {"slots": {**state["slots"], **updates}, "phase": "editing"}
        if is_schedule_approval(value) and state["phase"] == "confirming":
            if (reply.get("proposal_id") != state["proposal_id"] or
                    reply.get("proposal_version") != state["proposal_version"]):
                return {"question": "일정 내용이 바뀌었어요. " + state["question"]}
            return {"phase": "approved"}
        return {"question": (
            "일정 등록을 계속할게요. 다른 요청을 하려면 먼저 취소라고 말씀해 주세요. "
            + (build_missing_slot_question("create_schedule", state["missing_slots"])
               if state["missing_slots"] else
               f"{state['proposal']['date']} {state['proposal']['time'][:5]}에 {state['proposal']['title']} 일정으로 등록할까요?")
        )}

    def execute_schedule(state: ScheduleState):
        result = execute(state["proposal"], f"{state['proposal_id']}:{state['proposal_version']}", state["expires_at"])
        if result.get("expired"):
            return {"phase": "expired", "question": "확인 시간이 지나 이번 요청은 종료했어요. 일정을 다시 말씀해 주세요."}
        if state.get("action") == "create_medication":
            return medication_result(state["proposal"], result)
        if state.get("action") in doses.ACTIONS:
            if result.get("blocked"):
                return {"phase": "duplicate", "question": result["blocked"]}
            return {"phase": "completed", "question": result["message"]}
        return {"phase": "completed", "result": result,
                "question": f"{state['proposal']['date']} {state['proposal']['time'][:5]}에 {state['proposal']['title']} 일정으로 등록했어요."}

    def route(state):
        return {"editing": "prepare", "approved": "execute",
                "cancelled": END, "expired": END}.get(state["phase"], "wait")

    builder = StateGraph(ScheduleState)
    builder.add_node("prepare", prepare)
    builder.add_node("wait", wait_for_reply)
    builder.add_node("interpret", interpret)
    builder.add_node("execute", execute_schedule)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "wait")
    builder.add_edge("wait", "interpret")
    builder.add_conditional_edges("interpret", route, ["prepare", "wait", "execute", END])
    builder.add_edge("execute", END)
    return builder.compile(checkpointer=checkpointer)


def state_to_plan(state: dict) -> AgentPlan:
    active = state["phase"] in {"clarifying", "confirming"}
    action = state.get("action", "create_schedule")
    medication = (action in doses.ACTIONS or action == "create_medication") and (active or state["phase"] in {"completed", "duplicate"})
    return AgentPlan(
        action=action, intent="medication_lookup" if medication else "general_support",
        slots=AgentSlots(**state["slots"]),
        missing_slots=state.get("missing_slots", []) if active else [],
        requires_confirmation=True,
        awaiting_confirmation=state["phase"] == "confirming",
        clarification_question=state["question"],
        pending_action=action if active else None,
        executed_action=action if state["phase"] == "completed" else (None if active else "general_support"),
        proposal_id=state["proposal_id"] if active else None,
        proposal_version=state["proposal_version"] if active else None,
    )
