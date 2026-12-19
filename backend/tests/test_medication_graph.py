from datetime import datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.services.medication_graph import medication_slots
from app.services.schedule_graph import build_schedule_graph, state_to_plan


class MedicationChat:
    def __init__(self, text):
        self.saved = []
        self.now = datetime(2026, 12, 20, tzinfo=timezone.utc)
        self.saver = InMemorySaver()
        self.config = {"configurable": {"thread_id": "medication"}}
        self.graph = self.compile()
        self.graph.invoke({"action": "create_medication", "slots": medication_slots(text),
                           "proposal_id": "first", "proposal_version": 0}, self.config)

    def compile(self):
        def execute(proposal, key, expiry):
            self.saved.append((proposal, key))
            return {"id": "created"}
        return build_schedule_graph(self.saver, execute, now=lambda: self.now)

    @property
    def plan(self):
        return state_to_plan(self.graph.get_state(self.config).values)

    def reply(self, value, **overrides):
        payload = {"text": value, "request_id": value, "proposal_id": self.plan.proposal_id,
                   "proposal_version": self.plan.proposal_version, **overrides}
        self.graph.invoke(Command(resume=payload), self.config)
        return self.plan


def test_broad_time_then_edit_resume_and_reject_old_approval():
    chat = MedicationChat("혈압약 매일 아침에 먹는 거 등록해 줘")
    assert chat.plan.missing_slots == ["time"]
    assert chat.reply("네").missing_slots == ["time"]
    draft = chat.reply("여덟 시 반")
    assert draft.awaiting_confirmation and "매일 08:30" in draft.clarification_question
    edited = chat.reply("네, 저녁 7시로 바꿔줘")
    assert edited.proposal_version > draft.proposal_version and "19:00" in edited.clarification_question
    chat.graph = chat.compile()
    assert chat.reply("네", proposal_version=draft.proposal_version).awaiting_confirmation
    assert chat.reply("네", proposal_id=None).awaiting_confirmation
    assert not chat.saved
    assert chat.reply("네").executed_action == "create_medication"
    assert chat.saved == [({"action": "create_medication", "medication_name": "혈압약",
                            "time": "19:00"}, f"first:{edited.proposal_version}")]


def test_missing_name_and_ambiguous_hour():
    chat = MedicationChat("매일 8시에 복약 등록해줘")
    assert chat.plan.missing_slots == ["medication_name", "time"]
    assert chat.reply("혈압약").missing_slots == ["time"]
    assert chat.reply("오후 8시").slots.time == "20:00"
    assert chat.reply("당뇨약으로 바꿔줘").slots.medication_name == "당뇨약"
    assert chat.reply("네, 취소해줘").pending_action is None
    assert not chat.saved


def test_invalid_correction_does_not_confirm_previous_time():
    chat = MedicationChat("매일 오전 8시 혈압약 등록")
    assert chat.reply("오후 25시").missing_slots == ["time"]
    assert chat.reply("네").missing_slots == ["time"]
    assert not chat.saved


def test_expired_and_multi_time_edits_never_write():
    for expired in (True, False):
        chat = MedicationChat("혈압약 매일 09:00 등록")
        if expired:
            chat.now += timedelta(minutes=16)
        plan = chat.reply("네" if expired else "아침 8시와 저녁 7시")
        assert plan.pending_action is None and not chat.saved


@pytest.mark.parametrize("text", ["내일 오전 9시", "매주 월요일", "아침 저녁", "08:00 또는 09:00",
                                  "혈압약과 감기약", "약 2알", "식후 30분", "격일 복약"])
def test_unsupported_patterns_do_not_become_daily_registrations(text):
    assert medication_slots(text) is None


@pytest.mark.parametrize(("text", "expected"), [
    ("아침 8시", "08:00"), ("밤 아홉 시", "21:00"), ("오후 열두 시", "12:00"),
    ("08:05", "08:05"), ("저녁", None), ("8시", None), ("오후 8시 60분", None),
])
def test_medication_clock(text, expected):
    assert medication_slots(text).get("time") == expected


def test_concatenated_speech_and_malformed_minutes():
    assert medication_slots("매일오전8시혈압약등록해줘")["medication_name"] == "혈압약"
    assert medication_slots("아침 8시 100분 혈압약 등록해줘")["time"] is None
    assert not medication_slots("매일 아침약 9시 알림 등록").get("medication_name")


def test_period_only_clarification_and_stale_cancel():
    chat = MedicationChat("매일 혈압약 8시 반에 등록해줘")
    before = chat.plan
    assert "오전" in before.clarification_question
    edited = chat.reply("오후")
    assert edited.slots.time == "20:30"
    assert chat.reply("취소", proposal_version=before.proposal_version).awaiting_confirmation
    assert chat.reply("취소").intent == "general_support"
    assert not chat.saved


@pytest.mark.parametrize("statement,action", [
    ("혈압약 안 먹었어요", "mark_medication_missed"),
    ("혈압약 먹지 못했어", "mark_medication_missed"),
    ("오늘 아침 혈압약 미복약으로 기록해 줘", "mark_medication_missed"),
    ("혈압약 복용 안 함", "mark_medication_missed"),
    ("감기약 복용 완료", "mark_medication_taken"),
    ("아침 약 먹었는지 알려줘", "lookup_medication"),
    ("혈압약 먹었어?", "lookup_medication"),
    ("내일 약 복용 완료", "unsupported"),
    ("혈압약 시간 바꾸지 말고 삭제해줘", "unsupported"),
    ("혈압약 2알 먹었어", "unsupported"),
    ("혈압약 삭제하지 마", "unsupported"),
    ("병원 예약 삭제해줘", None),
    ("약속 시간 변경해줘", None),
])
def test_existing_dose_intent(statement, action):
    from app.services.medication_actions import detect_action
    assert detect_action(statement) == action
