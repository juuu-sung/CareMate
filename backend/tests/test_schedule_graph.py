from datetime import datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.services.schedule_graph import build_schedule_graph, is_schedule_approval


class Conversation:
    def __init__(self, slots=None):
        self.time = datetime(2026, 10, 18, 0, tzinfo=timezone.utc)
        self.saved = []
        self.saver = InMemorySaver()
        self.config = {"configurable": {"thread_id": "schedule"}, "recursion_limit": 12}
        self.graph = self.build()
        self.graph.invoke({"slots": slots or {"title": "병원", "date": "내일"},
                           "proposal_id": "proposal", "proposal_version": 0,
                           "last_request_id": "first"}, self.config)

    def build(self):
        return build_schedule_graph(self.saver, self.execute, now=lambda: self.time)

    def execute(self, proposal, execution_id, expiry):
        self.saved.append((proposal.copy(), execution_id))
        return {"id": "created"}

    @property
    def state(self):
        return self.graph.get_state(self.config).values

    def reply(self, text, **extra):
        payload = {"text": text, "request_id": str(len(self.graph.get_state(self.config).values)) + text,
                   "proposal_id": self.state["proposal_id"],
                   "proposal_version": self.state["proposal_version"], **extra}
        self.graph.invoke(Command(resume=payload), self.config)
        return self.state


def test_clarify_edit_confirm_exact_proposal():
    c = Conversation()
    assert c.state["missing_slots"] == ["time"]
    c.reply("오후 3시")
    assert c.state["slots"]["date"] == "2026-10-19"
    assert c.state["phase"] == "confirming"
    old_version = c.state["proposal_version"]
    c.reply("네, 오후 4시로 바꿔줘")
    assert not c.saved
    assert c.state["proposal_version"] > old_version
    assert c.state["proposal"]["time"] == "16:00:00"
    assert c.state["proposal"]["title"] == "병원"
    expected = c.state["proposal"].copy()
    c.reply("네")
    assert c.state["phase"] == "completed"
    assert c.saved[0][0] == expected


@pytest.mark.parametrize("reply", ["네, 취소해줘", "취소", "하지마", "안할래"])
def test_cancel_has_no_side_effect(reply):
    c = Conversation({"title": "병원", "date": "내일", "time": "오후 3시"})
    c.reply(reply)
    assert c.state["phase"] == "cancelled"
    assert not c.saved


@pytest.mark.parametrize("reply", ["네, 오후 4시로 바꿔줘", "네, 취소해줘", "네 근데 왜", "응급실", "취소하지 마"])
def test_only_exact_approval(reply):
    assert not is_schedule_approval(reply)


def test_reject_stale_or_missing_proposal():
    c = Conversation({"title": "병원", "date": "내일", "time": "오후 3시"})
    c.reply("네", proposal_version=999)
    assert not c.saved
    c.reply("네", proposal_id=None, proposal_version=None)
    assert not c.saved
    assert c.state["phase"] == "confirming"


def test_expiry_and_new_topic_never_execute():
    c = Conversation({"title": "병원", "date": "내일", "time": "오후 3시"})
    original = c.state["proposal"].copy()
    c.reply("오늘 날씨 어때?")
    assert not c.saved
    assert c.state["proposal"] == original
    c.time += timedelta(minutes=16)
    c.reply("네")
    assert c.state["phase"] == "expired"
    assert not c.saved


def test_recompile_resumes_and_relative_date_is_frozen():
    c = Conversation()
    c.graph = c.build()
    c.reply("오후 3시")
    assert c.state["proposal"]["date"] == "2026-10-19"
    c.reply("아니, 오후 4시로 바꿔줘")
    assert c.state["proposal"]["time"] == "16:00:00"
    c.reply("네")
    assert len(c.saved) == 1


def test_invalid_date_does_not_execute():
    c = Conversation({"title": "병원", "date": "2026-02-31", "time": "오후 3시"})
    assert "date" in c.state["missing_slots"]
    c.reply("네")
    assert not c.saved


def test_invalid_edit_remains_recoverable():
    c = Conversation({"title": "병원", "date": "내일", "time": "오후 3시"})
    c.reply("2월 31일로 바꿔줘")
    assert not c.saved
    c.reply("모레 오후 4시로 바꿔줘")
    assert c.state["proposal"]["date"] == "2026-10-20"
    c.reply("네")
    assert len(c.saved) == 1


def test_expiry_between_approval_and_commit():
    c = Conversation({"title": "병원", "date": "내일", "time": "오후 3시"})
    c.graph = build_schedule_graph(c.saver, lambda *args: {"expired": True}, now=lambda: c.time)
    c.reply("네")
    assert c.state["phase"] == "expired"
    assert not c.saved
